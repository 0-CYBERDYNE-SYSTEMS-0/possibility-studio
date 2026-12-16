"""Inert source and observation comparison for immutable revisions."""
import json
from difflib import SequenceMatcher
from html.parser import HTMLParser
from importlib import import_module

from fastapi import FastAPI, HTTPException, Query, Request

from .formatter import format_html
from .store import connect, json_load

MAX_LINES = 10_000
MAX_LINE_PAIRS = 2_000_000
MAX_FORMATTED_LINE_PAIRS = 10_000_000
MAX_HUNK_BYTES = 200 * 1024


class _Sections(HTMLParser):
    def __init__(self, source: str):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.line_offsets = [0]
        self.line_offsets.extend(i + 1 for i, char in enumerate(source) if char == "\n")
        self.blocks = {"style": [], "script": []}
        self.spans = []
        self.active = None

    def _offset(self):
        line, column = self.getpos()
        return self.line_offsets[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag in self.blocks and self.active is None:
            self.active = (tag, self._offset())

    def handle_endtag(self, tag):
        if self.active is not None and self.active[0] == tag:
            end = self.source.index(">", self._offset()) + 1
            self._finish(end)

    def _finish(self, end):
        tag, start = self.active
        self.blocks[tag].append(self.source[start:end])
        self.spans.append((start, end))
        self.active = None

    def sections(self):
        self.feed(self.source)
        self.close()
        if self.active:
            self._finish(len(self.source))
        markup = []
        offset = 0
        for start, end in self.spans:
            markup.append(self.source[offset:start])
            offset = end
        markup.append(self.source[offset:])
        return {"markup": ["".join(markup)], **self.blocks}


def _section_changes(before, after):
    old, new = _Sections(before).sections(), _Sections(after).sections()
    return [
        {"section": key, "change": (
            "same" if old[key] == new[key] else
            "added" if not old[key] else "removed" if not new[key] else "modified"
        )}
        for key in old
    ]


def _tokens(source):
    # Theme registers routes through app.py and imports its shared helpers.
    import_module(".app", __package__)
    from .theme import parse_theme

    parsed = parse_theme(source)
    return {
        **{
            ("variable", item["name"]): " | ".join(item.get("values", [item["value"]]))
            for item in parsed["vars"]
        },
        **{("literal", item["value"]): str(item["uses"]) for item in parsed["literals"]},
    }


def _metrics(checks, review):
    return {
        "checks.status": checks.get("status"),
        "checks.errors": len(checks["errors"]) if isinstance(checks.get("errors"), list) else None,
        **{
            f"checks.{view}.horizontal_overflow": (checks.get(view) or {}).get("horizontal_overflow")
            for view in ("desktop", "narrow")
        },
        "review.score": review.get("score"),
        "review.verdict": review.get("verdict"),
    }


def _hunks(matcher, before, after, context):
    hunks, used = [], 2
    for group in matcher.get_grouped_opcodes(context):
        _, i1, _, j1, _ = group[0]
        _, _, i2, _, j2 = group[-1]
        lines = []
        hunk = {
            "old_start": i1 + int(i2 > i1), "old_count": i2 - i1,
            "new_start": j1 + int(j2 > j1), "new_count": j2 - j1, "lines": lines,
        }
        size = len(json.dumps(hunk, ensure_ascii=False, separators=(",", ":")).encode())
        for op, start, end, new_start, new_end in group:
            segments = {
                "equal": [("context", before, start, end)],
                "delete": [("remove", before, start, end)],
                "insert": [("add", after, new_start, new_end)],
                "replace": [("remove", before, start, end), ("add", after, new_start, new_end)],
            }[op]
            for label, source, first, last in segments:
                for index in range(first, last):
                    line = {"op": label, "text": source[index]}
                    size += len(json.dumps(line, ensure_ascii=False, separators=(",", ":")).encode()) + bool(lines)
                    if used + size + bool(hunks) > MAX_HUNK_BYTES:
                        return hunks, True
                    lines.append(line)
        hunks.append(hunk)
        used += size + int(len(hunks) > 1)
    return hunks, False


def compare_revisions(
    before: dict,
    after: dict,
    *,
    context: int = 3,
    format_source: bool = False,
) -> dict:
    """Compare revision records with optional decoded checks and latest review observations."""
    if not 0 <= context <= 10:
        raise ValueError("Diff context must be between zero and ten.")
    raw_old, raw_new = before["source_html"], after["source_html"]
    old = format_html(raw_old) if format_source else raw_old
    new = format_html(raw_new) if format_source else raw_new
    identical = old == new
    old_lines, new_lines = old.splitlines(keepends=True), new.splitlines(keepends=True)
    hunks, added, removed = [], 0, 0
    truncated = False
    if not identical:
        pair_limit = MAX_FORMATTED_LINE_PAIRS if format_source else MAX_LINE_PAIRS
        if (max(len(old_lines), len(new_lines)) > MAX_LINES
                or len(old_lines) * len(new_lines) > pair_limit):
            truncated, added, removed = True, None, None
        else:
            matcher = SequenceMatcher(None, old_lines, new_lines, autojunk=False)
            added = sum(j2 - j1 for op, _, _, j1, j2 in matcher.get_opcodes() if op != "equal")
            removed = sum(i2 - i1 for op, i1, i2, _, _ in matcher.get_opcodes() if op != "equal")
            hunks, truncated = _hunks(matcher, old_lines, new_lines, context)
    old_tokens, new_tokens = _tokens(raw_old), _tokens(raw_new)
    old_metrics = _metrics(before.get("checks") or {}, before.get("review") or {})
    new_metrics = _metrics(after.get("checks") or {}, after.get("review") or {})
    return {
        "from_revision_id": before["id"], "to_revision_id": after["id"],
        "identical": identical, "truncated": truncated, "formatted": bool(format_source),
        "stats": {"bytes_before": len(raw_old.encode()), "bytes_after": len(raw_new.encode()),
                  "added_lines": added, "removed_lines": removed},
        "hunks": hunks,
        "sections": _section_changes(raw_old, raw_new),
        "tokens": [
            {"kind": kind, "key": key, "before": old_tokens.get((kind, key)),
             "after": new_tokens.get((kind, key))}
            for kind, key in sorted(old_tokens.keys() | new_tokens.keys())
            if old_tokens.get((kind, key)) != new_tokens.get((kind, key))
        ],
        "metrics": [
            {"key": key, "before": value, "after": new_metrics[key]}
            for key, value in old_metrics.items() if value != new_metrics[key]
        ],
    }


def register_routes(app: FastAPI) -> None:
    @app.get("/api/revisions/{revision_id}/diff")
    def revision_diff(
        revision_id: str,
        request: Request,
        against: str,
        context: int = Query(3, ge=0, le=10),
        format: bool = Query(False),
    ):
        def load(db, identifier):
            row = db.execute(
                "SELECT id, source_html, checks_json FROM revisions WHERE id=?", (identifier,),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Revision not found.")
            review = db.execute(
                """SELECT score, verdict FROM reviews WHERE revision_id=?
                   ORDER BY created_at DESC, id DESC LIMIT 1""",
                (identifier,),
            ).fetchone()
            return {**dict(row), "checks": json_load(row["checks_json"]),
                    "review": dict(review) if review else None}

        with connect(request.app.state.data_dir) as db:
            db.execute("BEGIN")
            before, after = load(db, against), load(db, revision_id)
        return compare_revisions(before, after, context=context, format_source=format)
