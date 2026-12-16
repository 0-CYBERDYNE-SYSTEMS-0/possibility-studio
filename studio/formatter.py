"""Zero-dependency deterministic HTML/CSS/JS pretty-formatter for diffs and live editing."""
from __future__ import annotations

import re

from fastapi import Body, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from .artifact import MAX_ARTIFACT_BYTES
from .store import connect

VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
PRESERVE_TAGS = frozenset({"pre", "textarea"})
RAW_TAGS = frozenset({"style", "script"})

_TAG_TOKEN_RE = re.compile(
    r"(?is)"
    r"(<!--.*?-->)"
    r"|(<!doctype\b[^>]*>)"
    r"|(</\s*[a-zA-Z][a-zA-Z0-9:-]*\s*>)"
    r"|(<[a-zA-Z][a-zA-Z0-9:-]*(?:\s+(?:[^\"'>]+|\"[^\"]*\"|'[^']*'))*\s*/?>)"
)


class FormatInput(BaseModel):
    source_html: str | None = Field(default=None, max_length=MAX_ARTIFACT_BYTES)


def _format_css(css: str, base_indent: int) -> str:
    text = css.strip()
    if not text:
        return ""
    out: list[str] = []
    buf: list[str] = []
    level = base_indent
    i = 0
    n = len(text)
    in_quote: str | None = None
    in_comment = False
    paren_depth = 0

    def flush_line() -> None:
        line = "".join(buf).strip()
        buf.clear()
        if line:
            out.append("  " * level + line)

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_comment:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append("/")
                i += 2
                in_comment = False
                flush_line()
                continue
            i += 1
            continue
        if in_quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(nxt)
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch == "/" and nxt == "*":
            flush_line()
            buf.append("/*")
            in_comment = True
            i += 2
            continue
        if ch in {"'", '"'}:
            in_quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "(":
            paren_depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            paren_depth = max(0, paren_depth - 1)
            buf.append(ch)
            i += 1
            continue
        if paren_depth == 0 and ch == "{":
            while buf and buf[-1] == " ":
                buf.pop()
            buf.append(" {")
            flush_line()
            level += 1
            i += 1
            continue
        if paren_depth == 0 and ch == "}":
            flush_line()
            level = max(base_indent, level - 1)
            out.append("  " * level + "}")
            i += 1
            continue
        if paren_depth == 0 and ch == ";":
            buf.append(";")
            flush_line()
            i += 1
            continue
        if ch in {"\n", "\r", "\t"}:
            if buf and buf[-1] != " ":
                buf.append(" ")
            i += 1
            continue
        if ch == " " and (not buf or buf[-1] == " "):
            i += 1
            continue
        buf.append(ch)
        i += 1

    flush_line()
    return "\n".join(out)


_REGEX_PRECEDERS = frozenset("=(,[!:&|?;{}~+-*/%^<>")
_REGEX_KEYWORDS = frozenset({"return", "case", "throw", "in", "of", "typeof", "void", "delete", "new", "else", "do"})


def _prev_ident_or_char(buf: list[str]) -> str:
    joined = "".join(buf).rstrip()
    if not joined:
        return ""
    m = re.search(r"([A-Za-z_$][A-Za-z0-9_$]*)$", joined)
    if m:
        return m.group(1)
    return joined[-1]


def _format_js(js: str, base_indent: int) -> str:
    text = js.strip()
    if not text:
        return ""
    out: list[str] = []
    buf: list[str] = []
    level = base_indent
    i = 0
    n = len(text)
    in_quote: str | None = None
    in_line_comment = False
    in_block_comment = False
    in_regex = False
    regex_class = False
    frames: list[str] = []
    template_braces: list[int] = []

    def flush_line() -> None:
        line = "".join(buf).strip()
        buf.clear()
        if line:
            out.append("  " * level + line)

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                flush_line()
            elif ch != "\r":
                buf.append(ch)
            i += 1
            continue

        if in_block_comment:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append("/")
                i += 2
                in_block_comment = False
                flush_line()
                continue
            i += 1
            continue

        if in_regex:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(nxt)
                i += 2
                continue
            if ch == "[":
                regex_class = True
            elif ch == "]":
                regex_class = False
            elif ch == "/" and not regex_class:
                in_regex = False
            i += 1
            continue

        if in_quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(nxt)
                i += 2
                continue
            if in_quote == "`" and ch == "$" and nxt == "{":
                buf.append("{")
                template_braces.append(1)
                in_quote = None
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue

        if ch == "/" and nxt == "/":
            buf.append("//")
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            buf.append("/*")
            in_block_comment = True
            i += 2
            continue
        if ch in {"'", '"', "`"}:
            in_quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "/":
            prev = _prev_ident_or_char(buf)
            if not prev or prev in _REGEX_PRECEDERS or prev in _REGEX_KEYWORDS:
                in_regex = True
                regex_class = False
                buf.append(ch)
                i += 1
                continue

        if template_braces:
            if ch == "{":
                template_braces[-1] += 1
                buf.append(ch)
                i += 1
                continue
            if ch == "}":
                template_braces[-1] -= 1
                buf.append(ch)
                if template_braces[-1] == 0:
                    template_braces.pop()
                    in_quote = "`"
                i += 1
                continue

        if ch == "(":
            frames.append("(")
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            if frames and frames[-1] == "(":
                frames.pop()
            buf.append(ch)
            i += 1
            continue

        in_paren_top = bool(frames and frames[-1] == "(")
        if not template_braces:
            if ch == "{":
                frames.append("{")
                buf.append("{")
                flush_line()
                level += 1
                i += 1
                continue
            if ch == "}":
                if frames and frames[-1] == "{":
                    frames.pop()
                flush_line()
                level = max(base_indent, level - 1)
                j = i + 1
                suffix = "}"
                while j < n and text[j] in {" ", "\t"}:
                    j += 1
                if j < n and text[j] in {",", ";", ")"}:
                    if text[j] == ")" and frames and frames[-1] == "(":
                        frames.pop()
                    suffix += text[j]
                    i = j + 1
                else:
                    i += 1
                out.append("  " * level + suffix)
                continue
            if not in_paren_top and ch == ";":
                buf.append(";")
                flush_line()
                i += 1
                continue
            if not in_paren_top and ch == "\n":
                flush_line()
                i += 1
                continue

        if ch == "\r":
            i += 1
            continue
        if ch == "\t":
            if buf and buf[-1] != " ":
                buf.append(" ")
            i += 1
            continue
        if ch == " " and (not buf or buf[-1] == " "):
            i += 1
            continue
        buf.append(ch)
        i += 1

    flush_line()
    return "\n".join(out)


def _tag_name(token: str) -> str:
    m = re.match(r"^</?\s*([a-zA-Z][a-zA-Z0-9:-]*)", token)
    return m.group(1).lower() if m else ""


def format_html(source: str) -> str:
    """Deterministically pretty-format standalone HTML, CSS, and JS with 2-space indentation."""
    if not source:
        return ""
    lines: list[str] = []
    indent = 0
    pos = 0
    n = len(source)

    while pos < n:
        match = _TAG_TOKEN_RE.search(source, pos)
        if not match:
            tail = source[pos:].strip()
            if tail:
                lines.append("  " * indent + re.sub(r"\s+", " ", tail))
            break

        if match.start() > pos:
            text_chunk = source[pos : match.start()].strip()
            if text_chunk:
                lines.append("  " * indent + re.sub(r"\s+", " ", text_chunk))

        token = match.group(0)
        pos = match.end()

        if match.group(1) or match.group(2):
            # Comment or doctype
            lines.append("  " * indent + token.strip())
            continue

        if match.group(3):
            # Closing tag
            indent = max(0, indent - 1)
            lines.append("  " * indent + token.strip())
            continue

        # Opening or self-closing tag
        tag = _tag_name(token)
        self_closing = token.rstrip().endswith("/>") or tag in VOID_TAGS

        if not self_closing and tag in RAW_TAGS:
            close_re = re.compile(rf"(?is)</\s*{re.escape(tag)}\s*>")
            close_match = close_re.search(source, pos)
            if close_match:
                raw_inner = source[pos : close_match.start()]
                close_tok = close_match.group(0).strip()
                pos = close_match.end()
                lines.append("  " * indent + token.strip())
                formatted_inner = (
                    _format_css(raw_inner, indent + 1)
                    if tag == "style"
                    else _format_js(raw_inner, indent + 1)
                )
                if formatted_inner:
                    lines.append(formatted_inner)
                lines.append("  " * indent + close_tok)
                continue

        if not self_closing and tag in PRESERVE_TAGS:
            close_re = re.compile(rf"(?is)</\s*{re.escape(tag)}\s*>")
            close_match = close_re.search(source, pos)
            if close_match:
                preserved = source[pos : close_match.start()]
                close_tok = close_match.group(0).strip()
                pos = close_match.end()
                lines.append("  " * indent + token.strip() + preserved + close_tok)
                continue

        if self_closing:
            lines.append("  " * indent + token.strip())
            continue

        # Collapse short pure-text leaf elements onto one clean line (e.g. <h1>Title</h1>)
        next_match = _TAG_TOKEN_RE.search(source, pos)
        if next_match and next_match.group(3) and _tag_name(next_match.group(0)) == tag:
            inner = source[pos : next_match.start()].strip()
            if "\n" not in inner and len(inner) <= 120:
                lines.append("  " * indent + token.strip() + inner + next_match.group(0).strip())
                pos = next_match.end()
                continue

        lines.append("  " * indent + token.strip())
        indent += 1

    return "\n".join(lines) + "\n"


def register_routes(app: FastAPI) -> None:
    @app.post("/api/revisions/{revision_id}/format")
    def format_revision_source(
        revision_id: str,
        request: Request,
        body: FormatInput | None = Body(default=None),
    ):
        with connect(request.app.state.data_dir) as db:
            row = db.execute(
                "SELECT id, source_html FROM revisions WHERE id=?",
                (revision_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "Revision not found.")
        source = body.source_html if (body is not None and body.source_html is not None) else row["source_html"]
        if len(source.encode("utf-8")) > MAX_ARTIFACT_BYTES:
            raise HTTPException(413, "The HTML source exceeds the 600 KB limit.")
        formatted = format_html(source)
        return {
            "formatted_html": formatted,
            "lines_before": len(source.splitlines()) if source else 0,
            "lines_after": len(formatted.splitlines()) if formatted else 0,
        }
