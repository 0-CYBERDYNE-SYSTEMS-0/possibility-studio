"""Direct visual element manipulation ($0 LLM) publishing immutable child revisions."""
from __future__ import annotations

import html
import re
import uuid
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from . import app as core
from .artifact import validate_html
from .assets import render_assets
from .store import connect, json_load
from .theme import _COLOR as THEME_COLOR_RE

VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
NON_TEXT_TAGS = VOID_TAGS | frozenset({
    "script", "style", "svg", "canvas", "video", "audio", "textarea", "select",
})

_SEGMENT_RE = re.compile(
    r"^(?P<tag>[a-z][a-z0-9-]{0,31})"
    r"(?:#(?P<id>[A-Za-z_][A-Za-z0-9_:-]{0,63})|:nth-of-type\((?P<nth>[1-9][0-9]{0,3})\))?$"
)
_LENGTH_SINGLE_RE = re.compile(r"^(?:0|\d+(?:\.\d+)?(?:px|rem|em|%))$", re.IGNORECASE)
_SPACING_TOKEN_RE = re.compile(r"^(?:0|auto|-?\d+(?:\.\d+)?(?:px|rem|em|%))$", re.IGNORECASE)
_RADIUS_TOKEN_RE = re.compile(r"^(?:0|\d+(?:\.\d+)?(?:px|rem|em|%))$", re.IGNORECASE)
_TWEAK_STYLE_BLOCK_RE = re.compile(
    r'(?is)<style\b[^>]*data-studio-tweaks\s*=\s*["\']1["\'][^>]*>(.*?)</style\s*>'
)
_CSS_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")

CSS_PROP_MAP = {
    "font_size": "font-size",
    "padding": "padding",
    "margin": "margin",
    "border_radius": "border-radius",
    "color": "color",
    "background_color": "background-color",
    "opacity": "opacity",
}


class TweakChanges(BaseModel):
    text: str | None = Field(default=None, max_length=400)
    font_size: str | None = Field(default=None, max_length=32)
    padding: str | None = Field(default=None, max_length=64)
    margin: str | None = Field(default=None, max_length=64)
    border_radius: str | None = Field(default=None, max_length=64)
    color: str | None = Field(default=None, max_length=64)
    background_color: str | None = Field(default=None, max_length=64)
    opacity: str | None = Field(default=None, max_length=16)


class VisualTweakInput(BaseModel):
    selector_path: str = Field(min_length=1, max_length=300)
    component_name: str = Field(default="", max_length=80)
    tag: str = Field(default="", max_length=32)
    text_before: str | None = Field(default=None, max_length=400)
    changes: TweakChanges
    instruction: str = Field(default="", max_length=600)
    browser_check: bool = False
    idempotency_key: str | None = Field(default=None, max_length=120)


def _fail(message: str) -> None:
    raise HTTPException(422, message)


def validate_selector_path(selector_path: str) -> list[dict[str, Any]]:
    raw = selector_path.strip()
    if not raw or len(raw) > 300:
        _fail("Pick a valid element before saving a tweak.")
    if any(ch in raw for ch in ("{", "}", ";", '"', "'", "@", "/", "<", "\n", "\r", "\t")):
        _fail("The selected element path contains invalid CSS characters.")
    parts = [part.strip() for part in raw.split(">")]
    if not parts or len(parts) > 24:
        _fail("The selected element path is not valid.")
    parsed: list[dict[str, Any]] = []
    for part in parts:
        match = _SEGMENT_RE.fullmatch(part)
        if not match:
            _fail("The selected element path is not a supported selector.")
        parsed.append({
            "tag": match.group("tag"),
            "id": match.group("id"),
            "nth": int(match.group("nth")) if match.group("nth") else None,
        })
    return parsed


def _clean_color(value: str) -> str:
    cleaned = value.strip()
    if cleaned.lower() == "transparent":
        return "transparent"
    if not THEME_COLOR_RE.fullmatch(cleaned):
        _fail("Use a hex, rgb(), hsl(), oklch(), or transparent color value.")
    return cleaned


def _clean_spacing(value: str, label: str, *, allow_negative: bool) -> str:
    tokens = value.strip().split()
    pattern = _SPACING_TOKEN_RE if allow_negative else _RADIUS_TOKEN_RE
    if not 1 <= len(tokens) <= 4 or not all(pattern.fullmatch(tok) for tok in tokens):
        _fail(f"The {label} value must use 1 to 4 valid CSS lengths.")
    return " ".join(tokens)


def clean_tweak_changes(changes: TweakChanges) -> dict[str, str]:
    out: dict[str, str] = {}
    if changes.text is not None:
        out["text"] = changes.text
    if changes.font_size is not None and changes.font_size.strip():
        val = changes.font_size.strip()
        if not _LENGTH_SINGLE_RE.fullmatch(val):
            _fail("Font size must be a CSS length such as 24px or 1.5rem.")
        out["font_size"] = val
    if changes.padding is not None and changes.padding.strip():
        out["padding"] = _clean_spacing(changes.padding, "padding", allow_negative=True)
    if changes.margin is not None and changes.margin.strip():
        out["margin"] = _clean_spacing(changes.margin, "margin", allow_negative=True)
    if changes.border_radius is not None and changes.border_radius.strip():
        out["border_radius"] = _clean_spacing(changes.border_radius, "border radius", allow_negative=False)
    if changes.color is not None and changes.color.strip():
        out["color"] = _clean_color(changes.color)
    if changes.background_color is not None and changes.background_color.strip():
        out["background_color"] = _clean_color(changes.background_color)
    if changes.opacity is not None and changes.opacity.strip():
        try:
            num = float(changes.opacity.strip())
        except ValueError:
            _fail("Opacity must be a number between 0 and 1.")
        if not 0.0 <= num <= 1.0:
            _fail("Opacity must be between 0 and 1.")
        formatted = f"{num:.3f}".rstrip("0").rstrip(".") or "0"
        out["opacity"] = formatted
    if not out:
        _fail("Change at least one style or text value before saving.")
    return out


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str]
    open_end: int
    close_start: int | None = None
    children: list[_Node] = field(default_factory=list)


class _DOMLocator(HTMLParser):
    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=False)
        self.source = source
        self.line_offsets = [0]
        self.line_offsets.extend(idx + 1 for idx, ch in enumerate(source) if ch == "\n")
        self.root = _Node(tag="__root__", attrs={}, open_end=0, close_start=len(source))
        self.stack: list[_Node] = [self.root]

    def _offset(self) -> int:
        line, col = self.getpos()
        return self.line_offsets[line - 1] + col

    def _tag_end(self, start: int) -> int:
        # Advance past quotes to the closing '>' of the current start tag
        i = start
        n = len(self.source)
        quote: str | None = None
        while i < n:
            ch = self.source[i]
            if quote:
                if ch == quote:
                    quote = None
            else:
                if ch in {"'", '"'}:
                    quote = ch
                elif ch == ">":
                    return i + 1
            i += 1
        return n

    def handle_starttag(self, tag: str, attrs) -> None:
        low = tag.lower()
        start = self._offset()
        end = self._tag_end(start)
        attr_map = {(k or "").lower(): (v or "") for k, v in attrs}
        node = _Node(tag=low, attrs=attr_map, open_end=end)
        self.stack[-1].children.append(node)
        if low not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs) -> None:
        low = tag.lower()
        start = self._offset()
        end = self._tag_end(start)
        attr_map = {(k or "").lower(): (v or "") for k, v in attrs}
        node = _Node(tag=low, attrs=attr_map, open_end=end, close_start=start)
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        pos = self._offset()
        for idx in range(len(self.stack) - 1, 0, -1):
            if self.stack[idx].tag == low:
                self.stack[idx].close_start = pos
                del self.stack[idx:]
                break


def _walk_nodes(node: _Node):
    yield node
    for child in node.children:
        yield from _walk_nodes(child)


def _locate_node(source: str, segments: list[dict[str, Any]]) -> _Node | None:
    locator = _DOMLocator(source)
    locator.feed(source)
    locator.close()

    first = segments[0]
    current: _Node | None = None
    if first["tag"] == "body" and first["id"] is None:
        for node in _walk_nodes(locator.root):
            if node.tag == "body":
                current = node
                break
    elif first["id"]:
        for node in _walk_nodes(locator.root):
            if node.tag == first["tag"] and node.attrs.get("id") == first["id"]:
                current = node
                break
    else:
        for node in _walk_nodes(locator.root):
            if node.tag == first["tag"]:
                current = node
                break

    if current is None:
        return None

    for seg in segments[1:]:
        tag = seg["tag"]
        if seg["id"]:
            matched = next(
                (child for child in current.children if child.tag == tag and child.attrs.get("id") == seg["id"]),
                None,
            )
        else:
            same_tag = [child for child in current.children if child.tag == tag]
            index = (seg["nth"] or 1) - 1
            matched = same_tag[index] if 0 <= index < len(same_tag) else None
        if matched is None:
            return None
        current = matched
    return current


def _patch_tweak_css(source: str, selector_path: str, css_changes: dict[str, str]) -> str:
    if not css_changes:
        return source
    canonical_selector = " > ".join(part.strip() for part in selector_path.split(">"))
    rules: dict[str, dict[str, str]] = {}
    existing = _TWEAK_STYLE_BLOCK_RE.search(source)
    if existing:
        for rule_match in _CSS_RULE_RE.finditer(existing.group(1)):
            sel = " ".join(rule_match.group(1).strip().split())
            decls: dict[str, str] = {}
            for chunk in rule_match.group(2).split(";"):
                if ":" not in chunk:
                    continue
                prop, val = chunk.split(":", 1)
                prop = prop.strip().lower()
                val = val.strip()
                if prop and val:
                    decls[prop] = val
            if sel and decls:
                rules[sel] = decls

    target_decls = rules.setdefault(canonical_selector, {})
    for key, val in css_changes.items():
        css_prop = CSS_PROP_MAP[key]
        target_decls[css_prop] = f"{val} !important"

    rendered_rules = []
    for sel, decls in rules.items():
        body = " ".join(f"{prop}: {val};" for prop, val in decls.items())
        rendered_rules.append(f"  {sel} {{ {body} }}")
    style_block = '<style data-studio-tweaks="1">\n' + "\n".join(rendered_rules) + "\n</style>"

    if existing:
        return source[: existing.start()] + style_block + source[existing.end() :]
    if re.search(r"(?is)</head\s*>", source):
        return re.sub(r"(?is)(</head\s*>)", lambda m: style_block + "\n" + m.group(1), source, count=1)
    if re.search(r"(?is)</body\s*>", source):
        return re.sub(r"(?is)(</body\s*>)", lambda m: style_block + "\n" + m.group(1), source, count=1)
    return source + "\n" + style_block


def apply_visual_tweak(
    source: str,
    *,
    selector_path: str,
    changes: dict[str, str],
    text_before: str | None = None,
) -> str:
    segments = validate_selector_path(selector_path)
    updated = source

    if "text" in changes:
        node = _locate_node(updated, segments)
        if node is None or node.close_start is None:
            _fail(
                "This element is generated dynamically by script; save style tweaks only or use an AI edit to rewrite its text."
            )
        if node.tag in NON_TEXT_TAGS or node.children:
            _fail("Only single text elements without nested tags can be rewritten directly.")
        existing_inner = updated[node.open_end : node.close_start]
        if text_before and not existing_inner.strip() and text_before.strip():
            _fail(
                "This element's text is populated dynamically by script; save style tweaks only or use an AI edit to rewrite it."
            )
        escaped = html.escape(changes["text"], quote=False)
        updated = updated[: node.open_end] + escaped + updated[node.close_start :]

    css_changes = {k: v for k, v in changes.items() if k in CSS_PROP_MAP}
    updated = _patch_tweak_css(updated, selector_path, css_changes)
    return updated


def describe_tweak(
    selector_path: str,
    component_name: str,
    tag: str,
    changes: dict[str, str],
    instruction: str = "",
) -> str:
    if instruction.strip():
        return instruction.strip()[: core.MAX_INSTRUCTION_LENGTH]
    label = component_name.strip() or (f"<{tag.strip()}>" if tag.strip() else selector_path)
    parts = []
    for key, val in changes.items():
        if key == "text":
            preview = val.strip().replace("\n", " ")[:48]
            parts.append(f'text → "{preview}"')
        else:
            parts.append(f"{CSS_PROP_MAP[key]}: {val}")
    return f"Tweak {label}: {'; '.join(parts)}"[: core.MAX_INSTRUCTION_LENGTH]


def build_tweaked_source(
    revision: dict[str, Any],
    *,
    selector_path: str,
    changes: dict[str, str],
    text_before: str | None = None,
) -> str:
    patched = apply_visual_tweak(
        revision["source_html"],
        selector_path=selector_path,
        changes=changes,
        text_before=text_before,
    )
    assets = json_load(revision["assets_json"]) or []
    try:
        return validate_html(patched, allowed_asset_ids={str(item["id"]).lower() for item in assets})
    except ValueError as exc:
        _fail(f"The tweaked page did not pass source validation: {exc}")


async def run_tweak(app: FastAPI, operation_id: str) -> None:
    root: Path = app.state.data_dir
    try:
        with connect(root, immediate=True) as db:
            operation = db.execute("SELECT * FROM operations WHERE id = ?", (operation_id,)).fetchone()
            if not operation or operation["status"] != "queued":
                return
            db.execute(
                "UPDATE operations SET status='running', stage='checking', updated_at=? WHERE id=?",
                (core._now_stamp(), operation_id),
            )
            request_data = json_load(operation["request_json"]) or {}

        parent = core._get_revision(root, request_data["parent_revision_id"])
        if not parent:
            raise RuntimeError("The saved version could not be found.")
        source = build_tweaked_source(
            parent,
            selector_path=request_data["selector_path"],
            changes=request_data["changes"],
            text_before=request_data.get("text_before"),
        )
        assets = json_load(parent["assets_json"]) or []
        rendered = render_assets(
            root,
            source,
            assets,
            vendor_path=core.STATIC_DIR / "vendor" / "studio-three.js",
            needs_asset=core._video_notice(json_load(parent["requirements_json"]) or []),
        )
        if request_data.get("browser_check"):
            checks = await core.browser_check(rendered)
        else:
            checks = {
                "status": "skipped",
                "errors": [],
                "desktop": None,
                "narrow": None,
                "repair_attempted": False,
            }
        core._set_operation_stage(root, operation_id, "saving")
        instruction = describe_tweak(
            request_data["selector_path"],
            request_data.get("component_name", ""),
            request_data.get("tag", ""),
            request_data["changes"],
            request_data.get("instruction", ""),
        )
        revision_id = core._publish_revision(
            root,
            operation_id=operation_id,
            project_id=parent["project_id"],
            alternative_id=parent["alternative_id"],
            parent_revision_id=parent["id"],
            instruction=instruction,
            model=None,
            provider_url=None,
            reference=core._reference_snapshot(parent),
            assets=assets,
            requirements=json_load(parent["requirements_json"]) or [],
            assumptions=json_load(parent["assumptions_json"]) or [],
            checks=checks,
            source_html=source,
        )
        core._after_publish(app, revision_id, copy_suggestions_from=parent["id"])
    except Exception as exc:
        message = "The visual tweak failed unexpectedly."
        if isinstance(exc, (HTTPException, ValueError)):
            message = str(getattr(exc, "detail", exc))
        with connect(root, immediate=True) as db:
            db.execute(
                "UPDATE operations SET status='failed', stage=NULL, error=?, updated_at=? "
                "WHERE id=? AND status IN ('queued','running')",
                (message[:600], core._now_stamp(), operation_id),
            )


def register_routes(app: FastAPI) -> None:
    @app.post("/api/revisions/{revision_id}/tweak", status_code=202)
    async def tweak_revision(
        revision_id: str,
        body: VisualTweakInput,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root = request.app.state.data_dir
        revision = core._get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        key = core._validate_idempotency_key(body.idempotency_key or idempotency_key or str(uuid.uuid4()))
        validate_selector_path(body.selector_path)
        changes = clean_tweak_changes(body.changes)
        patched = build_tweaked_source(
            revision,
            selector_path=body.selector_path,
            changes=changes,
            text_before=body.text_before,
        )
        # Validate asset rendering up front too
        assets = json_load(revision["assets_json"]) or []
        try:
            render_assets(
                root,
                patched,
                assets,
                vendor_path=core.STATIC_DIR / "vendor" / "studio-three.js",
                needs_asset=core._video_notice(json_load(revision["requirements_json"]) or []),
            )
        except ValueError as exc:
            _fail(str(exc))

        request_data = {
            "parent_revision_id": revision_id,
            "selector_path": body.selector_path.strip(),
            "component_name": body.component_name.strip(),
            "tag": body.tag.strip(),
            "text_before": body.text_before,
            "changes": changes,
            "instruction": body.instruction.strip(),
            "browser_check": bool(body.browser_check),
            "_reference": core._reference_snapshot(revision),
            "_assets": assets,
        }
        fingerprint = core._fingerprint(revision["project_id"], "visual_tweak", request_data)
        with connect(root, immediate=True) as db:
            operation_id, duplicate = core._create_operation(
                db,
                operation_id=str(uuid.uuid4()),
                idempotency_key=key,
                fingerprint=fingerprint,
                project_id=revision["project_id"],
                alternative_id=revision["alternative_id"],
                kind="visual_tweak",
                request_data=request_data,
            )
        if not duplicate:
            task = core.asyncio.create_task(run_tweak(request.app, operation_id))
            request.app.state.tasks.add(task)
            task.add_done_callback(request.app.state.tasks.discard)
        return {"operation_id": operation_id, "status": "existing" if duplicate else "queued"}
