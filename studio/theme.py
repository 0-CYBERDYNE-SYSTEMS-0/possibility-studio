from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from . import app as core
from .artifact import validate_html
from .assets import render_assets
from .store import connect, json_dump, json_load

MAX_CHANGES = 24
MAX_LITERALS = 24
_HEX = r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})"
_FUNC = r"(?:rgba?|hsla?|oklch)\(\s*[0-9A-Za-z.%,/+\s-]{1,60}\)"
_COLOR = re.compile(rf"(?:{_HEX}|{_FUNC})")
_HEX_ONLY = re.compile(_HEX)
_VAR_NAME = re.compile(r"--[A-Za-z0-9_-]{1,64}")
_DECLARATION = re.compile(r"(?P<name>--[A-Za-z0-9_-]+)(?P<sep>\s*:\s*)(?P<value>[^;{}\"'<]*)")
_IMPORTANT = re.compile(r"\s*!important\s*$", re.IGNORECASE)
_LITERAL = re.compile(
    rf"(?<![0-9A-Za-z_&#-])(?P<hex>{_HEX})(?![0-9A-Za-z_-])"
    r"|(?<![0-9A-Za-z_])0x(?P<js>[0-9a-fA-F]{6})(?![0-9A-Za-z_])"
)


class ThemeChange(BaseModel):
    kind: Literal["var", "literal"]
    name: str | None = Field(default=None, max_length=80)
    from_: str | None = Field(default=None, alias="from", max_length=16)
    value: str = Field(max_length=80)


class ThemeInput(BaseModel):
    changes: list[ThemeChange] = Field(min_length=1, max_length=MAX_CHANGES)
    idempotency_key: str | None = Field(default=None, max_length=120)


def normalize_hex(value: str) -> str:
    digits = value[1:].lower()
    if len(digits) in (3, 4):
        digits = "".join(char * 2 for char in digits)
    return "#" + digits


def _declarations(source: str) -> list[tuple[re.Match, str, str]]:
    found = []
    for match in _DECLARATION.finditer(source):
        value = _IMPORTANT.sub("", match.group("value")).strip()
        if _COLOR.fullmatch(value):
            found.append((match, match.group("name"), value))
    return found


def parse_theme(source: str) -> dict[str, Any]:
    grouped: dict[str, list[str]] = {}
    spans: list[tuple[int, int]] = []
    for match, name, value in _declarations(source):
        grouped.setdefault(name, []).append(value)
        spans.append(match.span("value"))
    variables = []
    for name, values in grouped.items():
        item: dict[str, Any] = {"name": name, "value": values[0], "declarations": len(values)}
        distinct = list(dict.fromkeys(values))
        if len(distinct) > 1:
            item["values"] = distinct
        variables.append(item)
    var_colors: dict[str, list[str]] = {}
    for item in variables:
        if _HEX_ONLY.fullmatch(item["value"]):
            var_colors.setdefault(normalize_hex(item["value"]), []).append(item["name"])
    counts: dict[str, int] = {}
    for match in _LITERAL.finditer(source):
        if any(start <= match.start() < end for start, end in spans):
            continue
        color = normalize_hex(match.group("hex")) if match.group("hex") else "#" + match.group("js").lower()
        counts[color] = counts.get(color, 0) + 1
    ranked = sorted(counts.items(), key=lambda pair: -pair[1])[:MAX_LITERALS]
    literals = [
        {"value": color, "uses": uses, "var_names": var_colors.get(color, [])} for color, uses in ranked
    ]
    return {"vars": variables, "literals": literals}


def _fail(message: str) -> None:
    raise HTTPException(422, message)


def clean_changes(changes: list[ThemeChange]) -> list[dict[str, str]]:
    cleaned = []
    for change in changes:
        value = change.value.strip()
        if change.kind == "var":
            if not change.name or not _VAR_NAME.fullmatch(change.name):
                _fail("A variable name is invalid.")
            if not _COLOR.fullmatch(value):
                _fail("A variable value must be a single color.")
            cleaned.append({"kind": "var", "name": change.name, "value": value})
        else:
            origin = (change.from_ or "").strip()
            if not _HEX_ONLY.fullmatch(origin):
                _fail("A literal color to replace must be a hex color.")
            if not _HEX_ONLY.fullmatch(value):
                _fail("A literal replacement must be a hex color.")
            cleaned.append({"kind": "literal", "from": normalize_hex(origin), "value": normalize_hex(value)})
    return cleaned


def apply_changes(source: str, changes: list[dict[str, str]]) -> str:
    for change in changes:
        if change["kind"] == "var":
            matches = [m for m, name, _ in _declarations(source) if name == change["name"]]
            if not matches:
                _fail("A variable name was not found in this version.")
            for match in reversed(matches):
                start, end = match.span("value")
                raw = match.group("value")
                tail = _IMPORTANT.search(raw)
                keep = len(raw) - len(raw.rstrip())
                suffix = tail.group(0) if tail else raw[len(raw) - keep:]
                source = source[:start] + change["value"] + suffix + source[end:]
            continue
        spans = [m.span("value") for m, _, _ in _declarations(source)]
        new = change["value"]
        hits = []
        for match in _LITERAL.finditer(source):
            if any(start <= match.start() < end for start, end in spans):
                continue
            if match.group("hex"):
                found = normalize_hex(match.group("hex")) == change["from"]
                replacement = new
            else:
                found = len(change["from"]) == 7 and "#" + match.group("js").lower() == change["from"]
                replacement = "0x" + new[1:7]
            if found:
                hits.append((match.start(), match.end(), replacement))
        if not hits:
            _fail("A color to replace was not found in this version.")
        for start, end, replacement in reversed(hits):
            source = source[:start] + replacement + source[end:]
    return source


def describe(changes: list[dict[str, str]], before: str) -> str:
    olds = {name: values[0] for name, values in _group(before).items()}
    parts = []
    for change in changes:
        if change["kind"] == "var":
            parts.append(f"{change['name']} {olds.get(change['name'], '')} → {change['value']}".replace("  ", " "))
        else:
            parts.append(f"{change['from']} → {change['value']}")
    return ("Colors: " + "; ".join(parts))[: core.MAX_INSTRUCTION_LENGTH]


def _group(source: str) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for _, name, value in _declarations(source):
        grouped.setdefault(name, []).append(value)
    return grouped


def build_source(revision: dict, changes: list[dict[str, str]]) -> str:
    result = apply_changes(revision["source_html"], changes)
    assets = json_load(revision["assets_json"]) or []
    try:
        return validate_html(result, allowed_asset_ids={item["id"] for item in assets})
    except ValueError:
        _fail("The recolored page did not pass source validation.")


async def run_theme(app: FastAPI, operation_id: str) -> None:
    root: Path = app.state.data_dir
    try:
        with connect(root, immediate=True) as db:
            operation = db.execute("SELECT * FROM operations WHERE id = ?", (operation_id,)).fetchone()
            if not operation or operation["status"] != "queued":
                return
            db.execute(
                "UPDATE operations SET status='running',stage='checking',updated_at=? WHERE id=?",
                (core._now_stamp(), operation_id),
            )
            request_data = json_load(operation["request_json"])
        parent = core._get_revision(root, request_data["parent_revision_id"])
        if not parent:
            raise RuntimeError("The saved version could not be found.")
        changes = request_data["changes"]
        source = build_source(parent, changes)
        assets = json_load(parent["assets_json"]) or []
        rendered = render_assets(
            root,
            source,
            assets,
            vendor_path=core.STATIC_DIR / "vendor" / "studio-three.js",
            needs_asset=core._video_notice(json_load(parent["requirements_json"]) or []),
        )
        checks = await core.browser_check(rendered)
        core._set_operation_stage(root, operation_id, "saving")
        revision_id = core._publish_revision(
            root,
            operation_id=operation_id,
            project_id=parent["project_id"],
            alternative_id=parent["alternative_id"],
            parent_revision_id=parent["id"],
            instruction=describe(changes, parent["source_html"]),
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
        message = "The color change failed unexpectedly."
        if isinstance(exc, (HTTPException, ValueError)):
            message = str(getattr(exc, "detail", exc))
        with connect(root, immediate=True) as db:
            db.execute(
                "UPDATE operations SET status='failed',stage=NULL,error=?,updated_at=? "
                "WHERE id=? AND status IN ('queued','running')",
                (message[:600], core._now_stamp(), operation_id),
            )


def register_routes(app: FastAPI) -> None:
    @app.get("/api/revisions/{revision_id}/theme")
    async def get_theme(revision_id: str, request: Request):
        revision = core._get_revision(request.app.state.data_dir, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        return parse_theme(revision["source_html"])

    @app.post("/api/revisions/{revision_id}/theme", status_code=202)
    async def change_theme(
        revision_id: str,
        body: ThemeInput,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root = request.app.state.data_dir
        revision = core._get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        key = core._validate_idempotency_key(body.idempotency_key or idempotency_key or str(uuid.uuid4()))
        changes = clean_changes(body.changes)
        build_source(revision, changes)
        request_data = {
            "parent_revision_id": revision_id,
            "changes": changes,
            "_reference": core._reference_snapshot(revision),
            "_assets": json_load(revision["assets_json"]) or [],
        }
        fingerprint = core._fingerprint(revision["project_id"], "theme", request_data)
        with connect(root, immediate=True) as db:
            operation_id, duplicate = core._create_operation(
                db,
                operation_id=str(uuid.uuid4()),
                idempotency_key=key,
                fingerprint=fingerprint,
                project_id=revision["project_id"],
                alternative_id=revision["alternative_id"],
                kind="theme",
                request_data=request_data,
            )
        if not duplicate:
            task = core.asyncio.create_task(run_theme(request.app, operation_id))
            request.app.state.tasks.add(task)
            task.add_done_callback(request.app.state.tasks.discard)
        return {"operation_id": operation_id, "status": "existing" if duplicate else "queued"}
