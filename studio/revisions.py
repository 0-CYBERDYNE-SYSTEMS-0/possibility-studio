from __future__ import annotations

import json
import re
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import app as core
from . import profiles as profile_store
from . import telemetry
from .artifact import MAX_ARTIFACT_BYTES, PREVIEW_CSP, preview_html, validate_html
from .assets import render_assets
from .provider import ProviderError
from .store import connect, json_dump, json_load, now

DRAFT_TTL_SECONDS = 600
MAX_CACHED_DRAFTS = 24
Drafts = OrderedDict[str, tuple[float, str, str]]


class PreviewDraftInput(BaseModel):
    source_html: str = Field(min_length=1, max_length=MAX_ARTIFACT_BYTES)


class SourceEditInput(BaseModel):
    source_html: str = Field(min_length=1, max_length=MAX_ARTIFACT_BYTES)
    instruction: str = Field(default="", max_length=2000)
    browser_check: bool = True
    idempotency_key: str | None = Field(default=None, max_length=120)


class ForkRevisionInput(BaseModel):
    steer: str = Field(default="", max_length=2000)
    title: str = Field(default="", max_length=100)
    browser_check: bool = False
    screenshot: bool = False
    idempotency_key: str | None = Field(default=None, max_length=120)


class DirectionRemixInput(BaseModel):
    left_alternative_id: str | None = Field(default=None, max_length=80)
    right_alternative_id: str | None = Field(default=None, max_length=80)
    left_direction: dict[str, Any] | None = None
    right_direction: dict[str, Any] | None = None
    steer: str = Field(default="", max_length=1000)
    left_weight: int = Field(default=50, ge=0, le=100)
    idempotency_key: str | None = Field(default=None, max_length=120)


REMIX_FORMAT = {
    "name": "remixed_direction",
    "schema": {
        "type": "object",
        "properties": {
            "direction": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "maxLength": 50},
                    "title": {"type": "string", "maxLength": 200},
                    "thesis": {"type": "string", "maxLength": 600},
                    "axis": {"type": "string", "maxLength": 300},
                    "benefit": {"type": "string", "maxLength": 600},
                    "tradeoff": {"type": "string", "maxLength": 600},
                    "behavior_assumption": {"type": "string", "maxLength": 600},
                    "signature": {"type": "string", "maxLength": 400},
                    "techniques": {
                        "type": "array",
                        "maxItems": 5,
                        "items": {"type": "string", "maxLength": 200},
                    },
                    "palette": {
                        "type": "array",
                        "minItems": 4,
                        "maxItems": 6,
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "maxLength": 40},
                                "hex": {"type": "string", "maxLength": 9},
                            },
                            "required": ["name", "hex"],
                            "additionalProperties": False,
                        },
                    },
                    "type": {
                        "type": "object",
                        "properties": {
                            "display": {"type": "string", "maxLength": 240},
                            "body": {"type": "string", "maxLength": 240},
                        },
                        "required": ["display", "body"],
                        "additionalProperties": False,
                    },
                },
                "required": ["id", "title", "thesis", "axis", "benefit", "tradeoff", "behavior_assumption"],
                "additionalProperties": False,
            }
        },
        "required": ["direction"],
        "additionalProperties": False,
    },
}


def _prune_drafts(drafts: Drafts) -> None:
    cutoff = time.monotonic() - DRAFT_TTL_SECONDS
    for token in [token for token, (stamp, _, _) in drafts.items() if stamp < cutoff]:
        drafts.pop(token)
    while len(drafts) > MAX_CACHED_DRAFTS:
        drafts.popitem(last=False)


def _render_revision_html(root: Path, revision: dict[str, Any], source_html: str) -> tuple[str, str]:
    assets = json_load(revision.get("assets_json")) or []
    allowed_ids = {str(item["id"]).lower() for item in assets}
    cleaned = validate_html(source_html, allowed_asset_ids=allowed_ids)
    rendered = render_assets(
        root,
        cleaned,
        assets,
        vendor_path=core.STATIC_DIR / "vendor" / "studio-three.js",
        needs_asset=core._video_notice(json_load(revision.get("requirements_json")) or []),
    )
    return cleaned, rendered


async def run_source_edit(app: FastAPI, operation_id: str) -> None:
    root: Path = app.state.data_dir
    try:
        with connect(root, immediate=True) as db:
            op = db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
            if not op or op["status"] != "queued":
                return
            db.execute(
                "UPDATE operations SET status='running', stage='checking', updated_at=? WHERE id=?",
                (now(), operation_id),
            )
            request_data = json_load(op["request_json"]) or {}

        parent = core._get_revision(root, request_data["parent_revision_id"])
        if not parent:
            raise RuntimeError("The saved version could not be found.")
        source_html = str(request_data["source_html"])
        instruction = str(request_data.get("instruction") or "").strip() or "Direct code edit"
        do_check = bool(request_data.get("browser_check", True))

        cleaned, rendered = _render_revision_html(root, parent, source_html)
        if do_check:
            checks = await core.browser_check(rendered)
        else:
            checks = {"status": "skipped", "errors": [], "desktop": None, "narrow": None, "repair_attempted": False}

        assets = json_load(parent.get("assets_json")) or []
        project = core._get_project(root, parent["project_id"]) or {"brief": ""}
        requested_3d, requested_video = core._feature_requests(project.get("brief", ""), instruction)
        requirements = core._feature_report(
            [],
            cleaned,
            assets,
            checks,
            requested_3d=requested_3d,
            requested_video=requested_video,
        )

        core._set_operation_stage(root, operation_id, "saving")
        revision_id = core._publish_revision(
            root,
            operation_id=operation_id,
            project_id=parent["project_id"],
            alternative_id=parent["alternative_id"],
            parent_revision_id=parent["id"],
            instruction=instruction[: core.MAX_INSTRUCTION_LENGTH],
            model=None,
            provider_url=None,
            reference=core._reference_snapshot(parent),
            assets=assets,
            requirements=requirements,
            assumptions=[],
            checks=checks,
            source_html=cleaned,
        )
        core._after_publish(app, revision_id, copy_suggestions_from=parent["id"])
    except Exception as exc:
        message = "The direct code edit failed unexpectedly."
        if isinstance(exc, (HTTPException, ValueError, RuntimeError)):
            message = str(getattr(exc, "detail", exc))
        with connect(root, immediate=True) as db:
            db.execute(
                "UPDATE operations SET status='failed', stage=NULL, error=?, updated_at=? "
                "WHERE id=? AND status IN ('queued','running')",
                (message[:600], now(), operation_id),
            )


def _fork_direction_payload(
    parent_direction: dict[str, Any],
    *,
    custom_title: str,
    steer: str,
) -> dict[str, Any]:
    direction = dict(parent_direction or {})
    base_title = str(direction.get("title") or "Untitled direction").strip()
    if custom_title:
        direction["title"] = custom_title[:100]
    else:
        direction["title"] = (f"{base_title} (Fork)")[:100]
    if steer:
        thesis = str(direction.get("thesis") or "").strip()
        direction["thesis"] = (f"{thesis} Fork steer: {steer}" if thesis else steer)[:600]
    slug = re.sub(r"[^a-z0-9]+", "-", direction["title"].lower()).strip("-")[:40] or "fork"
    direction["id"] = f"{slug}-{uuid.uuid4().hex[:6]}"
    direction.setdefault("axis", "Forked exploration")
    direction.setdefault("benefit", "Explores a separate branch without overwriting the parent line.")
    direction.setdefault("tradeoff", "Diverges from the parent lineage.")
    direction.setdefault("behavior_assumption", "Preserves parent behaviors unless steered.")
    direction["layout"] = "generated"
    return direction


async def run_fork(app: FastAPI, operation_id: str) -> None:
    root: Path = app.state.data_dir
    try:
        with connect(root, immediate=True) as db:
            op = db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
            if not op or op["status"] != "queued":
                return
            db.execute(
                "UPDATE operations SET status='running', stage='generating', updated_at=? WHERE id=?",
                (now(), operation_id),
            )
            request_data = json_load(op["request_json"]) or {}

        source_rev = core._get_revision(root, request_data["source_revision_id"])
        if not source_rev:
            raise RuntimeError("The source version could not be found.")
        project = core._get_project(root, source_rev["project_id"])
        if not project:
            raise RuntimeError("Project not found.")

        with connect(root) as db:
            parent_alt = db.execute(
                "SELECT direction_json FROM alternatives WHERE id=?",
                (source_rev["alternative_id"],),
            ).fetchone()
        parent_direction = json_load(parent_alt["direction_json"]) if parent_alt else {}
        steer = str(request_data.get("steer") or "").strip()
        custom_title = str(request_data.get("title") or "").strip()
        do_check = bool(request_data.get("browser_check", False))
        new_direction = _fork_direction_payload(parent_direction, custom_title=custom_title, steer=steer)
        assets = json_load(source_rev.get("assets_json")) or []
        reference = core._reference_snapshot(source_rev)

        origin: dict[str, Any] = {"kind": "fork", "source_revision_id": source_rev["id"]}
        if steer:
            origin["steer"] = steer

        if not steer:
            # Zero-LLM instant fork!
            core._set_operation_stage(root, operation_id, "checking" if do_check else "saving")
            cleaned, rendered = _render_revision_html(root, source_rev, source_rev["source_html"])
            if do_check:
                checks = await core.browser_check(rendered)
            else:
                checks = json_load(source_rev.get("checks_json")) or {}
            requirements = json_load(source_rev.get("requirements_json")) or []
            assumptions = json_load(source_rev.get("assumptions_json")) or []
            model_used = None
            provider_url_used = None
            instruction = f"Forked from {parent_direction.get('title') or 'version'}"
        else:
            # Steered LLM fork using the refine generation pipeline
            resolved = profile_store.resolve_role(root, "main")
            config = resolved.settings
            if not config.ready:
                raise ProviderError("Configure a provider and model in Settings before creating a steered fork.")
            lineage_rows = core._revision_lineage(root, source_rev)
            prior_instructions = [
                item["instruction"].strip()
                for item in lineage_rows
                if item.get("instruction") and item["instruction"].strip()
            ]
            project_with_ref = core._with_reference_snapshot(project, reference)
            view_images = None
            view_error = None
            if request_data.get("screenshot", False) and config.vision_supported:
                view_images, view_error = await core.capture_views(core._export_document(root, source_rev), [])
            outcome, model_used = await core._generate_artifact(
                root,
                config,
                project_with_ref,
                new_direction,
                steer,
                mode="refine",
                targets=[],
                parent_html=source_rev["source_html"],
                prior_instructions=prior_instructions,
                view_images=view_images,
                view_error=view_error,
                assets=assets,
                operation_id=operation_id,
                resolved_profile=resolved,
            )
            cleaned = outcome["source_html"]
            checks = outcome["checks"]
            requirements = outcome["requirements"]
            assumptions = outcome["assumptions"]
            provider_url_used = config.provider_url
            instruction = steer

        core._set_operation_stage(root, operation_id, "saving")
        new_alt_id = str(uuid.uuid4())
        new_rev_id = str(uuid.uuid4())
        stamp = now()
        with connect(root, immediate=True) as db:
            if not db.execute(
                "SELECT 1 FROM operations WHERE id=? AND status='running'", (operation_id,),
            ).fetchone():
                return
            db.execute(
                "INSERT INTO alternatives(id, project_id, direction_json, status, origin_json, created_at) VALUES(?,?,?,?,?,?)",
                (new_alt_id, project["id"], json_dump(new_direction), "ready", json_dump(origin), stamp),
            )
            db.execute(
                """
                INSERT INTO revisions (
                    id, project_id, alternative_id, parent_revision_id, source_html,
                    instruction, model, provider_url, reference_path, reference_type, reference_sha256,
                    assets_json, requirements_json, assumptions_json, checks_json,
                    operation_id, created_at
                ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_rev_id,
                    project["id"],
                    new_alt_id,
                    cleaned,
                    instruction[: core.MAX_INSTRUCTION_LENGTH],
                    model_used,
                    provider_url_used,
                    reference.get("reference_path"),
                    reference.get("reference_type"),
                    reference.get("reference_sha256"),
                    json_dump(assets),
                    json_dump(requirements),
                    json_dump(assumptions),
                    json_dump(checks),
                    operation_id,
                    stamp,
                ),
            )
            telemetry.bind_operation_attempts_to_revision(db, operation_id, new_rev_id)
            db.execute(
                """
                UPDATE operations
                SET status='succeeded', stage=NULL, alternative_id=?, model=?, provider_url=?,
                    result_json=?, updated_at=?
                WHERE id=?
                """,
                (
                    new_alt_id,
                    model_used,
                    provider_url_used,
                    json_dump({"revision_id": new_rev_id, "alternative_id": new_alt_id}),
                    stamp,
                    operation_id,
                ),
            )
            db.execute("UPDATE projects SET updated_at=? WHERE id=?", (stamp, project["id"]))

        if steer:
            core._after_publish(app, new_rev_id)
        else:
            core._after_publish(app, new_rev_id, copy_suggestions_from=source_rev["id"])
    except telemetry.BudgetExceededError as exc:
        with connect(root, immediate=True) as db:
            db.execute(
                "UPDATE operations SET status='failed', stage=NULL, error=?, result_json=?, updated_at=? "
                "WHERE id=? AND status IN ('queued','running')",
                (
                    exc.detail[:600],
                    json_dump({
                        "error_code": exc.code,
                        "scope": exc.scope,
                        "limit_usd_micros": exc.limit_usd_micros,
                        "available_usd_micros": exc.available_usd_micros,
                    }),
                    now(),
                    operation_id,
                ),
            )
    except Exception as exc:
        message = "Forking this version failed unexpectedly."
        if isinstance(exc, (HTTPException, ValueError, RuntimeError, ProviderError)):
            message = str(getattr(exc, "detail", exc))
        with connect(root, immediate=True) as db:
            db.execute(
                "UPDATE operations SET status='failed', stage=NULL, error=?, updated_at=? "
                "WHERE id=? AND status IN ('queued','running')",
                (message[:600], now(), operation_id),
            )


def _extract_json_object(raw: str) -> dict[str, Any]:
    text = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object.")
    return parsed


async def run_direction_remix(app: FastAPI, operation_id: str) -> None:
    root: Path = app.state.data_dir
    try:
        with connect(root, immediate=True) as db:
            op = db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
            if not op or op["status"] != "queued":
                return
            db.execute(
                "UPDATE operations SET status='running', stage='generating', updated_at=? WHERE id=?",
                (now(), operation_id),
            )
            request_data = json_load(op["request_json"]) or {}

        project = core._get_project(root, request_data["project_id"])
        if not project:
            raise RuntimeError("Project not found.")

        resolved = profile_store.resolve_role(root, "auxiliary")
        config = resolved.settings
        if not config.ready:
            raise ProviderError("Configure a provider and model in Settings before remixing directions.")

        left_dir = request_data["left_direction"]
        right_dir = request_data["right_direction"]
        left_weight = int(request_data.get("left_weight", 50))
        right_weight = 100 - left_weight
        steer = str(request_data.get("steer") or "").strip()

        system_prompt = (
            "You are a creative director synthesizing ONE extraordinary, cohesive hybrid creative direction "
            "by fusing two existing directions for the same project.\n"
            "Do not make a muddy compromise. Invent a genuine third synthesis that inherits the structural "
            "strengths weighted as requested and resolves their tension into one singular vision.\n"
            "Return strict JSON matching the schema with a single `direction` object containing id (lowercase kebab), "
            "title, thesis, axis, benefit, tradeoff, behavior_assumption, signature, techniques (up to 5), "
            "palette (4-6 {name, hex} colors), and type ({display, body} system font stacks)."
        )
        user_parts = [
            f"Project title: {project['title']}",
            f"Project brief:\n{project['brief']}",
            f"Direction A (weight {left_weight}%):\n{json.dumps(left_dir, ensure_ascii=False)}",
            f"Direction B (weight {right_weight}%):\n{json.dumps(right_dir, ensure_ascii=False)}",
        ]
        if steer:
            user_parts.append(f"Additional synthesis guidance:\n{steer}")
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ]

        max_tokens = min(config.code_max_tokens, 16000)
        response = await core._call_metered_chat(
            root,
            resolved,
            messages,
            purpose="remix",
            project_id=project["id"],
            operation_id=operation_id,
            max_tokens=max_tokens,
            json_schema=REMIX_FORMAT,
        )
        raw = response["content"]
        parsed = _extract_json_object(raw)
        card = parsed.get("direction") if isinstance(parsed.get("direction"), dict) else parsed
        cleaned_dir = core._clean_direction(card, raw)

        origin: dict[str, Any] = {
            "kind": "remix",
            "left_weight": left_weight,
            "source_titles": [
                str(left_dir.get("title") or "Direction A"),
                str(right_dir.get("title") or "Direction B"),
            ],
        }
        if request_data.get("left_alternative_id") and request_data.get("right_alternative_id"):
            origin["source_alternative_ids"] = [
                request_data["left_alternative_id"],
                request_data["right_alternative_id"],
            ]
        if steer:
            origin["steer"] = steer

        new_alt_id = str(uuid.uuid4())
        stamp = now()
        with connect(root, immediate=True) as db:
            if not db.execute(
                "SELECT 1 FROM operations WHERE id=? AND status='running'", (operation_id,),
            ).fetchone():
                return
            db.execute(
                "INSERT INTO alternatives(id, project_id, direction_json, status, origin_json, created_at) VALUES(?,?,?,?,?,?)",
                (new_alt_id, project["id"], json_dump(cleaned_dir), "pending", json_dump(origin), stamp),
            )
            db.execute(
                """
                UPDATE operations
                SET status='succeeded', stage=NULL, alternative_id=?, model=?, provider_url=?,
                    result_json=?, updated_at=?
                WHERE id=?
                """,
                (
                    new_alt_id,
                    response.get("model") or config.model,
                    config.provider_url,
                    json_dump({"alternative_id": new_alt_id, "direction": cleaned_dir, "origin": origin}),
                    stamp,
                    operation_id,
                ),
            )
            db.execute("UPDATE projects SET updated_at=? WHERE id=?", (stamp, project["id"]))
    except telemetry.BudgetExceededError as exc:
        with connect(root, immediate=True) as db:
            db.execute(
                "UPDATE operations SET status='failed', stage=NULL, error=?, result_json=?, updated_at=? "
                "WHERE id=? AND status IN ('queued','running')",
                (
                    exc.detail[:600],
                    json_dump({
                        "error_code": exc.code,
                        "scope": exc.scope,
                        "limit_usd_micros": exc.limit_usd_micros,
                        "available_usd_micros": exc.available_usd_micros,
                    }),
                    now(),
                    operation_id,
                ),
            )
    except Exception as exc:
        message = "Direction remix failed unexpectedly."
        if isinstance(exc, (HTTPException, ValueError, RuntimeError, ProviderError)):
            message = str(getattr(exc, "detail", exc))
        with connect(root, immediate=True) as db:
            db.execute(
                "UPDATE operations SET status='failed', stage=NULL, error=?, updated_at=? "
                "WHERE id=? AND status IN ('queued','running')",
                (message[:600], now(), operation_id),
            )


def register_routes(app: FastAPI) -> None:
    drafts: Drafts = OrderedDict()

    @app.post("/api/revisions/{revision_id}/preview-draft")
    async def create_preview_draft(revision_id: str, body: PreviewDraftInput, request: Request):
        root: Path = request.app.state.data_dir
        revision = core._get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        try:
            cleaned, _ = _render_revision_html(root, revision, body.source_html)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        token = uuid.uuid4().hex
        drafts[token] = (time.monotonic(), revision_id, cleaned)
        _prune_drafts(drafts)
        return {
            "valid": True,
            "token": token,
            "preview_url": f"/api/preview-draft/{token}",
            "byte_length": len(cleaned.encode("utf-8")),
        }

    @app.get("/api/preview-draft/{token}")
    async def serve_preview_draft(token: str, request: Request):
        _prune_drafts(drafts)
        entry = drafts.get(token)
        if entry is None:
            raise HTTPException(404, "Preview draft expired or not found.")
        _, revision_id, source_html = entry
        root: Path = request.app.state.data_dir
        revision = core._get_revision(root, revision_id)
        if revision is None:
            raise HTTPException(404, "Preview draft expired or not found.")
        try:
            _, rendered = _render_revision_html(root, revision, source_html)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        drafts.move_to_end(token)
        return HTMLResponse(
            preview_html(rendered),
            headers={
                "Content-Security-Policy": PREVIEW_CSP,
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.post("/api/revisions/{revision_id}/edit", status_code=202)
    async def edit_revision_source(
        revision_id: str,
        body: SourceEditInput,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root: Path = request.app.state.data_dir
        revision = core._get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        key = core._validate_idempotency_key(body.idempotency_key or idempotency_key or str(uuid.uuid4()))
        try:
            cleaned, _ = _render_revision_html(root, revision, body.source_html)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        request_data = {
            "parent_revision_id": revision_id,
            "source_html": cleaned,
            "instruction": body.instruction.strip(),
            "browser_check": body.browser_check,
            "_reference": core._reference_snapshot(revision),
            "_assets": json_load(revision.get("assets_json")) or [],
        }
        fingerprint = core._fingerprint(revision["project_id"], "source_edit", request_data)
        with connect(root, immediate=True) as db:
            operation_id, duplicate = core._create_operation(
                db,
                operation_id=str(uuid.uuid4()),
                idempotency_key=key,
                fingerprint=fingerprint,
                project_id=revision["project_id"],
                alternative_id=revision["alternative_id"],
                kind="source_edit",
                request_data=request_data,
            )
        if not duplicate:
            core._launch(request.app, operation_id, runner=run_source_edit)
        return {"operation_id": operation_id, "status": "existing" if duplicate else "queued"}

    @app.post("/api/revisions/{revision_id}/fork", status_code=202)
    async def fork_revision(
        revision_id: str,
        body: ForkRevisionInput,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root: Path = request.app.state.data_dir
        revision = core._get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        key = core._validate_idempotency_key(body.idempotency_key or idempotency_key or str(uuid.uuid4()))
        request_data = {
            "source_revision_id": revision_id,
            "steer": body.steer.strip(),
            "title": body.title.strip(),
            "browser_check": body.browser_check,
            "screenshot": body.screenshot,
            "_reference": core._reference_snapshot(revision),
            "_assets": json_load(revision.get("assets_json")) or [],
        }
        fingerprint = core._fingerprint(revision["project_id"], "fork", request_data)
        with connect(root, immediate=True) as db:
            operation_id, duplicate = core._create_operation(
                db,
                operation_id=str(uuid.uuid4()),
                idempotency_key=key,
                fingerprint=fingerprint,
                project_id=revision["project_id"],
                alternative_id=None,
                kind="fork",
                request_data=request_data,
            )
        if not duplicate:
            core._launch(request.app, operation_id, runner=run_fork, serialize=bool(body.steer.strip()))
        return {"operation_id": operation_id, "status": "existing" if duplicate else "queued"}

    @app.post("/api/projects/{project_id}/directions/remix", status_code=202)
    async def remix_directions(
        project_id: str,
        body: DirectionRemixInput,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root: Path = request.app.state.data_dir
        project = core._get_project(root, project_id)
        if not project:
            raise HTTPException(404, "Project not found.")
        key = core._validate_idempotency_key(body.idempotency_key or idempotency_key or str(uuid.uuid4()))

        left_dir = body.left_direction
        right_dir = body.right_direction
        if body.left_alternative_id or body.right_alternative_id:
            if not body.left_alternative_id or not body.right_alternative_id:
                raise HTTPException(422, "Provide two directions to remix.")
            if body.left_alternative_id == body.right_alternative_id:
                raise HTTPException(422, "Choose two distinct directions to remix.")
            with connect(root) as db:
                left_row = db.execute(
                    "SELECT direction_json FROM alternatives WHERE id=? AND project_id=?",
                    (body.left_alternative_id, project_id),
                ).fetchone()
                right_row = db.execute(
                    "SELECT direction_json FROM alternatives WHERE id=? AND project_id=?",
                    (body.right_alternative_id, project_id),
                ).fetchone()
            if not left_row or not right_row:
                raise HTTPException(404, "One of the selected directions could not be found in this study.")
            left_dir = json_load(left_row["direction_json"])
            right_dir = json_load(right_row["direction_json"])

        if not isinstance(left_dir, dict) or not isinstance(right_dir, dict):
            raise HTTPException(422, "Provide two directions to remix.")
        if left_dir.get("id") and right_dir.get("id") and left_dir.get("id") == right_dir.get("id") and left_dir.get("title") == right_dir.get("title"):
            raise HTTPException(422, "Choose two distinct directions to remix.")

        request_data = {
            "project_id": project_id,
            "left_alternative_id": body.left_alternative_id,
            "right_alternative_id": body.right_alternative_id,
            "left_direction": left_dir,
            "right_direction": right_dir,
            "steer": body.steer.strip(),
            "left_weight": body.left_weight,
        }
        fingerprint = core._fingerprint(project_id, "remix", request_data)
        with connect(root, immediate=True) as db:
            operation_id, duplicate = core._create_operation(
                db,
                operation_id=str(uuid.uuid4()),
                idempotency_key=key,
                fingerprint=fingerprint,
                project_id=project_id,
                alternative_id=None,
                kind="remix",
                request_data=request_data,
            )
        if not duplicate:
            core._launch(request.app, operation_id, runner=run_direction_remix, serialize=True)
        return {"operation_id": operation_id, "status": "existing" if duplicate else "queued"}
