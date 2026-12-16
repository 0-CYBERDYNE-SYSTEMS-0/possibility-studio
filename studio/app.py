from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import inspect
import json
import os
import re
import shutil
import uuid
from dataclasses import replace as dc_replace
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import progress as live
from .artifact import PREVIEW_CSP, preview_html, validate_html
from .assets import (
    MAX_ASSET_BYTES,
    MAX_PROJECT_ASSETS_BYTES,
    ASSET_TYPES,
    SUPPORTED_ASSET_MESSAGE,
    asset_snapshot,
    canonicalize_media_type,
    clean_asset_name,
    public_assets,
    render_assets,
    validate_asset,
)
from .checks import browser_check, capture_views, screenshot_page
from .provider import (
    CONTINUE_PROMPT,
    PROVIDER_PRESETS,
    ProviderError,
    ProviderSettings,
    _stitch_continuation,
    chat_completion,
    list_models,
    normalize_provider_url,
    settings as provider_settings,
    test_connection,
    validate_settings,
)
from . import enhance as enhance_tools
from . import handoff as handoff_tools
from . import model_meta
from . import profiles as profile_store
from . import skills as skill_tools
from . import telemetry
from .store import connect, data_path, init_db, json_dump, json_load, mark_unfinished_interrupted, now


MAX_REFERENCE_BYTES = 10 * 1024 * 1024
MAX_ACTIVE_OPERATIONS = 8
DEFAULT_MAX_CONCURRENT_BUILDS = 3
MAX_BRIEF_LENGTH = 5000
MAX_STEER_LENGTH = 1000
MAX_INSTRUCTION_LENGTH = 2000
VIDEO_ROW_REQUEST = "Uploaded video playback"
STATIC_DIR = Path(__file__).parent / "static"

_DIRECTION_FIELDS = ("title", "thesis", "axis", "benefit", "tradeoff", "behavior_assumption")
DIRECTIONS_FORMAT = {
    "name": "directions",
    "schema": {
        "type": "object",
        "properties": {
            "directions": {
                "type": "array",
                "minItems": 3,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        **{f: {"type": "string"} for f in _DIRECTION_FIELDS},
                        "palette": {
                            "type": "array",
                            "minItems": 4,
                            "maxItems": 6,
                            "items": {
                                "type": "object",
                                "properties": {"name": {"type": "string"}, "hex": {"type": "string"}},
                                "required": ["name", "hex"],
                                "additionalProperties": False,
                            },
                        },
                        "signature": {"type": "string"},
                        "techniques": {"type": "array", "minItems": 2, "maxItems": 5, "items": {"type": "string"}},
                        "type": {
                            "type": "object",
                            "properties": {"display": {"type": "string"}, "body": {"type": "string"}},
                            "required": ["display", "body"],
                            "additionalProperties": False,
                        },
                    },
                    "required": ["id", *_DIRECTION_FIELDS, "signature", "techniques", "palette", "type"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["directions"],
        "additionalProperties": False,
    },
}
ARTIFACT_FORMAT = {
    "name": "prototype",
    "schema": {
        "type": "object",
        "properties": {
            "html": {"type": "string"},
            "requirements": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "request": {"type": "string"},
                        "status": {"type": "string", "enum": ["implemented", "needs_asset", "unsupported"]},
                        "detail": {"type": "string"},
                    },
                    "required": ["request", "status", "detail"],
                    "additionalProperties": False,
                },
            },
            "assumptions": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["html", "requirements", "assumptions"],
        "additionalProperties": False,
    },
}
SUGGESTION_KINDS = ("refine", "expand", "twist")
MAX_SUGGEST_SOURCE = 120_000
SUGGESTIONS_FORMAT = {
    "name": "next_steps",
    "schema": {
        "type": "object",
        "properties": {
            "suggestions": {
                "type": "array",
                "minItems": 3,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": list(SUGGESTION_KINDS)},
                        "title": {"type": "string", "maxLength": 80},
                        "change": {"type": "string", "maxLength": 600},
                    },
                    "required": ["kind", "title", "change"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["suggestions"],
        "additionalProperties": False,
    },
}
IMAGE_TYPES = {
    "image/png": (".png", b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": (".jpg", b"\xff\xd8\xff"),
    "image/webp": (".webp", b"RIFF"),
}


class ProjectInput(BaseModel):
    brief: str = Field(min_length=1, max_length=MAX_BRIEF_LENGTH)
    title: str | None = Field(default=None, max_length=100)
    reference_intent: Literal["inspire", "reconstruct"] = "inspire"


class ProjectUpdateInput(BaseModel):
    title: str | None = Field(default=None, max_length=100)
    brief: str | None = Field(default=None, max_length=MAX_BRIEF_LENGTH)
    reference_intent: Literal["inspire", "reconstruct"] | None = None


class ProviderModelsInput(BaseModel):
    provider_url: str = Field(default="", max_length=1000)
    api_key: str | None = Field(default=None, max_length=4096)
    profile_id: str | None = Field(default=None, max_length=100)
    refresh: bool = False


class TestSettingsInput(BaseModel):
    provider_url: str = Field(default="", max_length=1000)
    model: str = Field(default="", max_length=200)
    api_key: str | None = Field(default=None, max_length=4096)
    profile_id: str | None = Field(default=None, max_length=100)
    clear_api_key: bool = False
    request_timeout: int = Field(default=30, ge=5, le=3600)


class DirectionsInput(BaseModel):
    steer: str = Field(default="", max_length=MAX_STEER_LENGTH)


class SelectionInput(BaseModel):
    direction_operation_id: str = Field(min_length=1, max_length=100)
    direction_id: str = Field(min_length=1, max_length=100)
    additional_instruction: str = Field(default="", max_length=MAX_INSTRUCTION_LENGTH)
    palette: list[dict[str, str]] | None = Field(default=None, max_length=6)


class BatchSelectionInput(BaseModel):
    direction_operation_id: str = Field(min_length=1, max_length=100)
    direction_ids: list[str] = Field(min_length=1, max_length=3)
    additional_instruction: str = Field(default="", max_length=MAX_INSTRUCTION_LENGTH)
    palettes: dict[str, list[dict[str, str]]] | None = None


class RefinementTarget(BaseModel):
    name: str = Field(default="", max_length=100)
    tag: str = Field(default="", max_length=30)
    path: str = Field(min_length=1, max_length=300)
    text: str = Field(default="", max_length=120)


class RefinementInput(BaseModel):
    instruction: str = Field(min_length=1, max_length=MAX_INSTRUCTION_LENGTH)
    targets: list[RefinementTarget] = Field(default_factory=list, max_length=5)
    screenshot: bool = True


class SkillInput(BaseModel):
    include_reference: bool = False
    include_screenshot: bool = False
    include_lineage: bool = False
    focus: str = Field(default="", max_length=MAX_STEER_LENGTH)


class SkillEditInput(BaseModel):
    skill_md: str = Field(min_length=1, max_length=60000)


class ContinueOperationInput(BaseModel):
    mode: Literal["auto", "continue_draft", "retry_safe"] = "auto"
    reasoning_effort: Literal["", "none", "low"] | None = None
    boost_tokens: bool = True


class EnhanceInput(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    mode: Literal["brief", "edit"]
    level: Literal["subtle", "bold", "extreme"]
    revision_id: str | None = Field(default=None, max_length=100)
    project_id: str | None = Field(default=None, max_length=100)


class SettingsInput(BaseModel):
    provider_url: str = Field(max_length=1000)
    model: str = Field(max_length=200)
    vision_supported: bool
    api_key: str | None = Field(default=None, max_length=4096)
    clear_api_key: bool = False
    code_max_tokens: int = Field(default=12000, ge=2000, le=128000)
    reasoning_effort: Literal["", "none", "low", "medium", "high", "max"] = ""
    auto_repair: bool = True
    request_timeout: int = Field(default=180, ge=30, le=3600)
    review_model: str | None = Field(default=None, max_length=200)
    review_enabled: bool | None = None
    auto_improve: bool | None = None
    auto_suggestions: bool | None = None
    max_concurrent_builds: int | None = Field(default=None, ge=1, le=4)


def _max_concurrent_builds(root: Path) -> int:
    raw = os.environ.get("STUDIO_MAX_CONCURRENT_BUILDS", "").strip()
    try:
        with connect(root) as db:
            row = db.execute("SELECT value FROM settings WHERE key='max_concurrent_builds'").fetchone()
            if row and str(row["value"]).strip():
                raw = str(row["value"]).strip()
    except Exception:
        pass
    try:
        value = int(raw) if raw else DEFAULT_MAX_CONCURRENT_BUILDS
    except ValueError:
        value = DEFAULT_MAX_CONCURRENT_BUILDS
    return max(1, min(4, value))


def _review_setting_rows(body: SettingsInput) -> list[tuple[str, str]]:
    rows = []
    if body.review_model is not None:
        rows.append(("review_model", body.review_model.strip()))
    for name in ("review_enabled", "auto_improve", "auto_suggestions"):
        value = getattr(body, name)
        if value is not None:
            rows.append((name, "true" if value else "false"))
    if body.max_concurrent_builds is not None:
        rows.append(("max_concurrent_builds", str(max(1, min(4, body.max_concurrent_builds)))))
    return rows


def _same_origin(origin: str, request: Request) -> bool:
    try:
        parsed = urlsplit(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        if parsed.path or parsed.query or parsed.fragment:
            return False
        target = urlsplit(str(request.base_url))
        origin_port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        target_port = target.port or (443 if target.scheme == "https" else 80)
        return (
            origin == f"{parsed.scheme}://{parsed.netloc}"
            and parsed.scheme.lower() == target.scheme.lower()
            and parsed.hostname.lower() == (target.hostname or "").lower()
            and origin_port == target_port
        )
    except ValueError:
        return False


def _reuse_probe_key(config: ProviderSettings, target: str) -> str:
    if not config.provider_url:
        return ""
    saved, url = urlsplit(config.provider_url), urlsplit(target)
    defaults = {"http": 80, "https": 443}
    try:
        same_origin = (
            saved.scheme == url.scheme and saved.hostname == url.hostname
            and (saved.port if saved.port is not None else defaults.get(saved.scheme))
            == (url.port if url.port is not None else defaults.get(url.scheme))
        )
    except ValueError:
        return ""
    return config.api_key if same_origin else ""


def _response_headers(response: Response) -> None:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if "Content-Security-Policy" not in response.headers:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; frame-src 'self'; "
            "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
        )
        response.headers["X-Frame-Options"] = "DENY"


def _now_stamp() -> str:
    return now()


def _brief_title(brief: str) -> str:
    line = next((part.strip() for part in brief.splitlines() if part.strip()), "")
    return (line[:100] or "Untitled exploration")


def _get_project(root: Path, project_id: str) -> dict[str, Any] | None:
    with connect(root) as db:
        row = db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    return dict(row) if row else None


def _get_revision(root: Path, revision_id: str) -> dict[str, Any] | None:
    with connect(root) as db:
        row = db.execute("SELECT * FROM revisions WHERE id = ?", (revision_id,)).fetchone()
    return dict(row) if row else None


def _estimate_prompt_tokens(payload: dict) -> int:
    # Count the full serialized request, including schema, image data and fallback messages.
    # This is a conservative admission estimate, not a provider tokenizer or billing quote.
    return len(json_dump(payload).encode("utf-8")) + 256


def _refinement_assets(root: Path, parent: dict) -> list[dict]:
    active = asset_snapshot(root, parent["project_id"])
    frozen = json_load(parent.get("assets_json")) or []
    return list({item["id"]: item for item in (*active, *frozen)}.values())


class _MeteredObserver:
    def __init__(
        self,
        root: Path,
        profile: profile_store.ResolvedProfile,
        *,
        purpose: str,
        project_id: str | None = None,
        operation_id: str | None = None,
        revision_id: str | None = None,
        review_id: str | None = None,
    ) -> None:
        self.root = root
        self.profile = profile
        self.purpose = purpose
        self.project_id = project_id
        self.operation_id = operation_id
        self.revision_id = revision_id
        self.review_id = review_id
        self.call_id = str(uuid.uuid4())

    def before_attempt(self, attempt_no: int, payload: dict) -> str:
        max_tokens = int(payload.get("max_tokens") or 0)
        return telemetry.reserve_attempt(
            self.root,
            self.profile,
            call_id=self.call_id,
            attempt_no=attempt_no,
            purpose=self.purpose,
            prompt_token_bound=_estimate_prompt_tokens(payload),
            completion_token_bound=max_tokens,
            project_id=self.project_id,
            operation_id=self.operation_id,
            revision_id=self.revision_id,
            review_id=self.review_id,
        )

    def after_attempt(
        self,
        attempt_id: str | None,
        *,
        status: int,
        usage: dict | None,
        reported_model: str | None,
        outcome: str,
    ) -> None:
        if not attempt_id:
            return
        if outcome == "rejected":
            telemetry.release_attempt(self.root, attempt_id)
        elif usage is not None:
            telemetry.complete_attempt(self.root, attempt_id, usage, reported_model=reported_model)
        else:
            telemetry.mark_attempt_unknown(self.root, attempt_id)


async def _call_metered_chat(
    root: Path,
    profile: profile_store.ResolvedProfile,
    messages: list[dict],
    *,
    purpose: str,
    max_tokens: int,
    json_schema: dict | None = None,
    on_delta=None,
    reasoning_limit: int | None = None,
    project_id: str | None = None,
    operation_id: str | None = None,
    revision_id: str | None = None,
    review_id: str | None = None,
    auto_continue: int = 0,
    drop_json_schema: bool = False,
) -> dict:
    observer = _MeteredObserver(
        root,
        profile,
        purpose=purpose,
        project_id=project_id,
        operation_id=operation_id,
        revision_id=revision_id,
        review_id=review_id,
    )
    kwargs: dict[str, Any] = {"max_tokens": max_tokens}
    if json_schema is not None and not drop_json_schema:
        kwargs["json_schema"] = json_schema
    if on_delta is not None:
        kwargs["on_delta"] = on_delta
    if reasoning_limit is not None:
        kwargs["reasoning_limit"] = reasoning_limit
    sig = inspect.signature(chat_completion)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    accepts_observer = "attempt_observer" in sig.parameters or has_var_kw
    accepts_resilience = "compat" in sig.parameters or has_var_kw
    if accepts_resilience:
        compat = model_meta.load_compat(root, profile.settings.provider_url, profile.settings.model)
        rec = model_meta.recommend_model_settings(
            profile.settings.provider_url,
            profile.settings.model,
            compat=compat,
        )
        kwargs["auto_continue"] = auto_continue
        kwargs["compat"] = compat
        kwargs["recommended_cap"] = rec["reasoning_cap_tokens"]
        kwargs["reasoning_wire_style"] = (rec.get("compat") or {}).get("reasoning_wire_style", "")
        kwargs["on_compat_learned"] = lambda patch: model_meta.save_compat(
            root, profile.settings.provider_url, profile.settings.model, **patch
        )
    if accepts_observer:
        kwargs["attempt_observer"] = observer
        return await chat_completion(profile.settings, messages, **kwargs)
    # Fallback wrapper for tests that monkeypatch chat_completion without **kwargs
    attempt_id = observer.before_attempt(1, {"messages": messages, "max_tokens": max_tokens})
    try:
        response = await chat_completion(profile.settings, messages, **kwargs)
    except Exception:
        observer.after_attempt(attempt_id, status=0, usage=None, reported_model=None, outcome="unknown")
        raise
    usage = response.get("usage") if isinstance(response, dict) else None
    reported_model = response.get("reported_model") if isinstance(response, dict) else None
    observer.after_attempt(
        attempt_id,
        status=200,
        usage=usage,
        reported_model=reported_model,
        outcome="reported" if usage is not None else "unknown",
    )
    return response


def _operation_public(row, root: Path | None = None) -> dict[str, Any]:
    result = json_load(row["result_json"])
    error_code = result.get("error_code") if isinstance(result, dict) else None
    has_partial = bool(row["partial_output"])
    can_continue = (
        row["status"] in {"failed", "interrupted"}
        and row["kind"] in {"prototype", "refine", "directions", "skill"}
    )
    partial_is_truncation = error_code in {"output_limit", "timeout", "connection"}
    continue_mode = (
        "continue_draft"
        if (can_continue and has_partial and partial_is_truncation and row["kind"] in {"prototype", "refine"})
        else ("retry_safe" if can_continue else None)
    )
    payload: dict[str, Any] = {
        "id": row["id"],
        "kind": row["kind"],
        "alternative_id": row["alternative_id"],
        "status": row["status"],
        "stage": row["stage"],
        "error": row["error"],
        "error_code": error_code,
        "model": row["model"],
        "provider_url": row["provider_url"],
        "result": result,
        "has_partial": has_partial,
        "can_continue": can_continue,
        "continue_mode": continue_mode,
        "progress": live.snapshot(row["id"]) if row["status"] == "running" else None,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if root is not None:
        usage = telemetry.summarize_usage(root, operation_id=row["id"])["total"]
        payload["usage"] = usage if usage["attempts"] > 0 else None
    return payload


def _set_operation_stage(root: Path, operation_id: str, stage: str | None) -> None:
    with connect(root, immediate=True) as db:
        db.execute(
            "UPDATE operations SET stage=?,updated_at=? WHERE id=? AND status='running'",
            (stage, _now_stamp(), operation_id),
        )


def _fingerprint(project_id: str, kind: str, request_data: dict[str, Any]) -> str:
    public_request = {key: value for key, value in request_data.items() if not key.startswith("_")}
    packed = json.dumps(
        {"project_id": project_id, "kind": kind, "request": public_request},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(packed.encode("utf-8")).hexdigest()


def _reference_snapshot(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "reference_path": record.get("reference_path"),
        "reference_type": record.get("reference_type"),
        "reference_sha256": record.get("reference_sha256"),
    }


def _with_reference_snapshot(
    project: dict[str, Any], snapshot: dict[str, Any] | None
) -> dict[str, Any]:
    result = dict(project)
    for field, value in (snapshot or {}).items():
        if field in {"reference_path", "reference_type", "reference_sha256"}:
            result[field] = value
    return result


def _validate_idempotency_key(value: str | None) -> str:
    if not value or len(value) > 120 or not re.fullmatch(r"[A-Za-z0-9._:-]+", value):
        raise HTTPException(400, "Send a valid Idempotency-Key header for this operation.")
    return value


def _create_operation(
    db,
    *,
    operation_id: str,
    idempotency_key: str,
    fingerprint: str,
    project_id: str,
    alternative_id: str | None,
    kind: str,
    request_data: dict[str, Any],
) -> tuple[str, bool]:
    previous = db.execute(
        "SELECT id, fingerprint FROM operations WHERE idempotency_key = ?",
        (idempotency_key,),
    ).fetchone()
    if previous:
        if previous["fingerprint"] != fingerprint:
            raise HTTPException(409, "This Idempotency-Key was already used for a different request.")
        return previous["id"], True
    pending = db.execute(
        "SELECT COUNT(*) FROM operations WHERE status IN ('queued', 'running')"
    ).fetchone()[0]
    if pending >= MAX_ACTIVE_OPERATIONS:
        raise HTTPException(429, "The studio already has several operations in progress. Try again shortly.")
    stamp = _now_stamp()
    db.execute(
        """
        INSERT INTO operations (
            id, idempotency_key, fingerprint, project_id, alternative_id, kind,
            status, request_json, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)
        """,
        (
            operation_id,
            idempotency_key,
            fingerprint,
            project_id,
            alternative_id,
            kind,
            json_dump(request_data),
            stamp,
            stamp,
        ),
    )
    return operation_id, False


def _launch(app: FastAPI, operation_id: str, *, runner=None, serialize: bool = False) -> None:
    async def run() -> None:
        if serialize:
            async with app.state.generation_lock:
                await runner(app, operation_id)
        else:
            await (runner or _run_operation)(app, operation_id)

    task = asyncio.create_task(run())
    app.state.tasks.add(task)
    app.state.operation_tasks[operation_id] = task

    def cleanup(done_task: asyncio.Task) -> None:
        app.state.tasks.discard(done_task)
        if app.state.operation_tasks.get(operation_id) is done_task:
            app.state.operation_tasks.pop(operation_id, None)

    task.add_done_callback(cleanup)


async def _run_operation(app: FastAPI, operation_id: str) -> None:
    root: Path = app.state.data_dir
    try:
        async with app.state.generation_lock:
            with connect(root, immediate=True) as db:
                operation = db.execute(
                    "SELECT * FROM operations WHERE id = ?", (operation_id,)
                ).fetchone()
                if not operation or operation["status"] != "queued":
                    return
                stamp = _now_stamp()
                request_data = json_load(operation["request_json"])
                kind = operation["kind"]
                project_id = operation["project_id"]
                alternative_id = operation["alternative_id"]
                role = "auxiliary" if kind == "directions" else "main"
                resolved = profile_store.resolve_role(root, role)
                config = resolved.settings
                override_effort = request_data.get("_override_reasoning_effort")
                boost_tokens = request_data.get("_boost_max_tokens")
                if override_effort is not None or boost_tokens:
                    config = dc_replace(
                        config,
                        reasoning_effort=(
                            str(override_effort) if override_effort is not None else config.reasoning_effort
                        ),
                        code_max_tokens=(
                            max(config.code_max_tokens, min(128000, int(boost_tokens)))
                            if boost_tokens
                            else config.code_max_tokens
                        ),
                    )
                    resolved = dc_replace(resolved, settings=config)
                model = config.model
                provider_url = config.provider_url
                db.execute(
                    "UPDATE operations SET status='running',stage='generating',model=?,provider_url=?,updated_at=? WHERE id=?",
                    (model, provider_url, stamp, operation_id),
                )

            if not config.ready:
                raise ProviderError(
                    "No provider is configured. Open Provider settings, choose a provider and model, then try again."
                )

            if kind == "directions":
                result, model_name = await _generate_directions(
                    root, config, request_data, operation_id, resolved_profile=resolved
                )
                with connect(root, immediate=True) as db:
                    db.execute(
                        """
                        UPDATE operations
                        SET status = 'succeeded', stage=NULL, result_json = ?, model = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (json_dump(result), model_name, _now_stamp(), operation_id),
                    )
                return

            if kind == "prototype":
                project = _get_project(root, project_id)
                alternative = None
                with connect(root) as db:
                    row = db.execute(
                        "SELECT * FROM alternatives WHERE id = ?", (alternative_id,)
                    ).fetchone()
                    alternative = dict(row) if row else None
                if not project or not alternative:
                    raise RuntimeError("The saved project or direction could not be found.")
                project = _with_reference_snapshot(project, request_data.get("_reference"))
                direction = json_load(alternative["direction_json"])
                instruction = request_data.get("additional_instruction", "")
                with connect(root) as db:
                    has_root = db.execute(
                        "SELECT 1 FROM revisions WHERE alternative_id=? AND parent_revision_id IS NULL LIMIT 1",
                        (alternative_id,),
                    ).fetchone()
                if has_root:
                    raise RuntimeError("This alternative already has a saved prototype.")
                outcome, model_name = await _generate_artifact(
                    root,
                    config,
                    project,
                    direction,
                    instruction,
                    mode="prototype",
                    assets=request_data["_assets"] if "_assets" in request_data else asset_snapshot(root, project_id),
                    operation_id=operation_id,
                    resolved_profile=resolved,
                    continue_from_partial=request_data.get("_continue_from_partial"),
                    drop_json_schema=bool(request_data.get("_drop_json_schema")),
                )
                _set_operation_stage(root, operation_id, "saving")
                revision_id = _publish_revision(
                    root,
                    operation_id=operation_id,
                    project_id=project_id,
                    alternative_id=alternative_id,
                    parent_revision_id=None,
                    instruction=instruction,
                    model=model_name,
                    provider_url=provider_url,
                    reference=_reference_snapshot(project),
                    assets=outcome["assets"],
                    requirements=outcome["requirements"],
                    assumptions=outcome["assumptions"],
                    checks=outcome["checks"],
                    source_html=outcome["source_html"],
                )
                _after_publish(app, revision_id)
                return

            if kind == "refine":
                parent_id = request_data["parent_revision_id"]
                project = _get_project(root, project_id)
                parent = _get_revision(root, parent_id)
                if not project or not parent:
                    raise RuntimeError("The saved project or parent revision could not be found.")
                project = _with_reference_snapshot(project, _reference_snapshot(parent))
                alternative = json_load(
                    _alternative_direction(root, parent["alternative_id"])
                )
                instruction = request_data["instruction"]
                targets = request_data.get("targets") or []
                lineage = _revision_lineage(root, parent)
                prior_instructions = [
                    item["instruction"].strip()
                    for item in lineage
                    if item.get("instruction") and item["instruction"].strip()
                ]
                parent_checks = json_load(parent["checks_json"]) or {}
                narrow_obs = parent_checks.get("narrow") or {}
                wants_narrow = bool(
                    request_data.get("_improve_from_review")
                    or narrow_obs.get("horizontal_overflow")
                    or (narrow_obs.get("visual") or {}).get("blank_canvases")
                    or re.search(r"(?i)\b(mobile|phone|narrow|responsive|small screen|viewport|portrait|stack)\b", instruction)
                )
                view_images: list[dict] | None = None
                view_error: str | None = None
                if request_data.get("screenshot", True) and config.vision_supported:
                    doc = _export_document(root, parent)
                    if wants_narrow:
                        try:
                            view_images, view_error = await capture_views(doc, targets, include_narrow=True)
                        except TypeError:
                            view_images, view_error = await capture_views(doc, targets)
                    else:
                        view_images, view_error = await capture_views(doc, targets)
                outcome, model_name = await _generate_artifact(
                    root,
                    config,
                    project,
                    alternative,
                    instruction,
                    mode="refine",
                    targets=targets,
                    parent_html=parent["source_html"],
                    prior_instructions=prior_instructions,
                    view_images=view_images,
                    view_error=view_error,
                    assets=request_data["_assets"] if "_assets" in request_data else _refinement_assets(root, parent),
                    operation_id=operation_id,
                    resolved_profile=resolved,
                    continue_from_partial=request_data.get("_continue_from_partial"),
                    drop_json_schema=bool(request_data.get("_drop_json_schema")),
                )
                _set_operation_stage(root, operation_id, "saving")
                revision_id = _publish_revision(
                    root,
                    operation_id=operation_id,
                    project_id=project_id,
                    alternative_id=parent["alternative_id"],
                    parent_revision_id=parent_id,
                    instruction=instruction,
                    model=model_name,
                    provider_url=provider_url,
                    reference=_reference_snapshot(parent),
                    assets=outcome["assets"],
                    requirements=outcome["requirements"],
                    assumptions=outcome["assumptions"],
                    checks=outcome["checks"],
                    source_html=outcome["source_html"],
                )
                _after_publish(app, revision_id)
                return
            if kind == "skill":
                skill_id, model_name = await _generate_skill(
                    root, config, operation_id, request_data, resolved_profile=resolved
                )
                with connect(root, immediate=True) as db:
                    db.execute(
                        """
                        UPDATE operations
                        SET status = 'succeeded', stage=NULL, result_json = ?, model = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (json_dump({"skill_id": skill_id}), model_name, _now_stamp(), operation_id),
                    )
                return
            raise RuntimeError("Unknown operation type.")
    except asyncio.CancelledError:
        raise
    except telemetry.BudgetExceededError as exc:
        with connect(root, immediate=True) as db:
            row = db.execute(
                "SELECT alternative_id, status FROM operations WHERE id = ?", (operation_id,)
            ).fetchone()
            if row and row["status"] in {"queued", "running"}:
                db.execute(
                    "UPDATE operations SET status = 'failed', stage=NULL, error = ?, result_json = ?, updated_at = ? WHERE id = ?",
                    (
                        exc.detail[:600],
                        json_dump({
                            "error_code": exc.code,
                            "scope": exc.scope,
                            "limit_usd_micros": exc.limit_usd_micros,
                            "available_usd_micros": exc.available_usd_micros,
                        }),
                        _now_stamp(),
                        operation_id,
                    ),
                )
                if row["alternative_id"]:
                    has_revisions = db.execute(
                        "SELECT 1 FROM revisions WHERE alternative_id = ? LIMIT 1",
                        (row["alternative_id"],),
                    ).fetchone()
                    db.execute(
                        "UPDATE alternatives SET status = ? WHERE id = ?",
                        ("ready" if has_revisions else "failed", row["alternative_id"]),
                    )
    except Exception as exc:
        message = str(exc) if isinstance(exc, (ProviderError, ValueError)) else "The operation failed unexpectedly."
        with connect(root, immediate=True) as db:
            row = db.execute(
                "SELECT alternative_id, status FROM operations WHERE id = ?", (operation_id,)
            ).fetchone()
            if row and row["status"] in {"queued", "running"}:
                partial = getattr(exc, "partial", None)
                err_code = getattr(exc, "error_code", None)
                res_json = json_dump({"error_code": err_code}) if err_code else None
                db.execute(
                    "UPDATE operations SET status = 'failed', stage=NULL, error = ?, partial_output = ?, "
                    "result_json = COALESCE(?, result_json), updated_at = ? WHERE id = ?",
                    (
                        message[:600],
                        partial[:400_000] if isinstance(partial, str) and partial.strip() else None,
                        res_json,
                        _now_stamp(),
                        operation_id,
                    ),
                )
                if row["alternative_id"]:
                    has_revisions = db.execute(
                        "SELECT 1 FROM revisions WHERE alternative_id = ? LIMIT 1",
                        (row["alternative_id"],),
                    ).fetchone()
                    db.execute(
                        "UPDATE alternatives SET status = ? WHERE id = ?",
                        ("ready" if has_revisions else "failed", row["alternative_id"]),
                    )
    finally:
        live.finish(operation_id)


def _alternative_direction(root: Path, alternative_id: str) -> str | None:
    with connect(root) as db:
        row = db.execute(
            "SELECT direction_json FROM alternatives WHERE id = ?", (alternative_id,)
        ).fetchone()
    return row["direction_json"] if row else None


def _publish_revision(
    root: Path,
    *,
    operation_id: str,
    project_id: str,
    alternative_id: str,
    parent_revision_id: str | None,
    source_html: str,
    instruction: str,
    model: str,
    provider_url: str,
    reference: dict[str, Any] | None = None,
    assets: list[dict[str, Any]] | None = None,
    requirements: list[dict[str, Any]] | None = None,
    assumptions: list[str] | None = None,
    checks: dict[str, Any] | None = None,
) -> str:
    revision_id = str(uuid.uuid4())
    stamp = _now_stamp()
    with connect(root, immediate=True) as db:
        if not db.execute(
            "SELECT 1 FROM operations WHERE id=? AND status='running'", (operation_id,),
        ).fetchone():
            raise RuntimeError("This operation is no longer running.")
        if parent_revision_id is None:
            existing = db.execute(
                "SELECT 1 FROM revisions WHERE alternative_id=? AND parent_revision_id IS NULL LIMIT 1",
                (alternative_id,),
            ).fetchone()
            if existing:
                raise RuntimeError("This alternative already has a saved prototype.")
        db.execute(
            """
            INSERT INTO revisions (
                id, project_id, alternative_id, parent_revision_id, source_html,
                instruction, model, provider_url, reference_path, reference_type, reference_sha256,
                assets_json, requirements_json, assumptions_json, checks_json,
                operation_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                revision_id,
                project_id,
                alternative_id,
                parent_revision_id,
                source_html,
                instruction,
                model,
                provider_url,
                (reference or {}).get("reference_path"),
                (reference or {}).get("reference_type"),
                (reference or {}).get("reference_sha256"),
                json_dump(assets or []),
                json_dump(requirements or []),
                json_dump(assumptions or []),
                json_dump(checks or {}),
                operation_id,
                stamp,
            ),
        )
        db.execute(
            """
            UPDATE operations
                SET status='succeeded',stage=NULL,result_json=?,model=?,provider_url=?,updated_at=?
            WHERE id = ?
            """,
            (json_dump({"revision_id": revision_id}), model, provider_url, stamp, operation_id),
        )
        db.execute(
            "UPDATE alternatives SET status = 'ready' WHERE id = ?",
            (alternative_id,),
        )
        db.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (stamp, project_id))
        db.execute("UPDATE revisions SET suggestions_status = 'pending' WHERE id = ?", (revision_id,))
        telemetry.bind_operation_attempts_to_revision(db, operation_id, revision_id)
    return revision_id


async def _generate_suggestions(
    root: Path, config, revision: dict, *, resolved_profile: profile_store.ResolvedProfile | None = None
) -> list[dict[str, str]]:
    project = _get_project(root, revision["project_id"])
    if not project:
        raise RuntimeError("The saved project could not be found.")
    direction = json_load(_alternative_direction(root, revision["alternative_id"])) or {}
    source = revision["source_html"]
    if len(source) > MAX_SUGGEST_SOURCE:
        source = source[:80_000] + "\n<!-- middle of the source omitted -->\n" + source[-40_000:]
    checks = json_load(revision["checks_json"]) or {}
    lineage = _revision_lineage(root, revision)
    recent_edits = [
        item["instruction"].strip()
        for item in lineage
        if item.get("instruction") and item["instruction"].strip()
    ][-5:]
    direction_summary = {
        key: direction[key]
        for key in ("title", "thesis", "axis", "signature", "techniques")
        if direction.get(key)
    }
    visual_notes = {}
    for vp in ("desktop", "narrow"):
        vis = (checks.get(vp) or {}).get("visual") or {}
        if vis:
            visual_notes[vp] = {
                "blank_canvases": vis.get("blank_canvases", 0),
                "clipped_text_count": len(vis.get("clipped_text") or []),
                "low_contrast_count": len(vis.get("low_contrast") or []),
            }
    user_text = (
        "Project title: " + project["title"] + "\n"
        + "Brief: " + project["brief"] + "\n"
        + "Chosen direction: " + json.dumps(direction_summary, ensure_ascii=False) + "\n"
        + "Edit history (oldest to newest): " + (json.dumps(recent_edits, ensure_ascii=False) if recent_edits else "(starting prototype)") + "\n"
        + "Requirement report: " + json.dumps(json_load(revision["requirements_json"]) or [], ensure_ascii=False) + "\n"
        + "Assumptions: " + json.dumps(json_load(revision["assumptions_json"]) or [], ensure_ascii=False) + "\n"
        + "Browser observations: "
        + json.dumps({"status": checks.get("status"), "errors": (checks.get("errors") or [])[:5], "visual": visual_notes}, ensure_ascii=False)
        + "\nCurrent source:\n" + source
    )
    prompt = (
        "You are the creative director for a browser prototype that was just built. Read the current "
        "source, the project's established visual world, and what the creator has already shaped, then propose "
        "the three most compelling, tasteful next moves. Write exactly three next steps, one of each kind "
        "(refine, expand, twist). Return only one JSON object shaped as "
        '{"suggestions":[{"kind":"refine","title":"...","change":"..."}]}. '
        "refine: elevate visual craft, polish, legibility, or fix a flaw visible in the current piece. "
        "expand: deepen the experience with a feature, state, or sensory detail native to this world. "
        "twist: a bold, tasteful creative leap (a fresh perspective, material shift, or surprising interaction) "
        "that still honors the brief and established soul of the project. "
        "Write in crisp, human creative-direction language — describe what the viewer sees, feels, or interacts "
        "with while naming visible parts or data-component names, NEVER raw JavaScript formulas, variable names, "
        "or CSS code snippets. "
        "title is at most 8 words (under 80 characters). change is 1 to 3 concise sentences (under 550 characters) "
        "that a designer-developer can execute cleanly without asking questions. Do not ask for external resources "
        "or invented media. Do not repeat earlier instructions."
    )
    resolved = resolved_profile or profile_store.ResolvedProfile(config, None, None, "auxiliary", None, None)
    response = await _call_metered_chat(
        root,
        resolved,
        [{"role": "system", "content": prompt}, {"role": "user", "content": user_text}],
        purpose="suggestions",
        project_id=revision["project_id"],
        revision_id=revision["id"],
        max_tokens=min(config.code_max_tokens, 16000),
        json_schema=SUGGESTIONS_FORMAT,
        on_delta=lambda _text, reasoning=False: None,
    )
    raw = response["content"]
    payload = next((item for item in _json_objects(raw) if isinstance(item.get("suggestions"), list)), None)
    if payload is None or len(payload["suggestions"]) != 3:
        raise ProviderError("The provider did not return exactly three suggestions.", raw)
    cleaned = []
    seen_kinds: set[str] = set()
    for item in payload["suggestions"]:
        if not isinstance(item, dict) or item.get("kind") not in SUGGESTION_KINDS:
            raise ProviderError("A suggestion had an invalid kind.", raw)
        title, change = item.get("title"), item.get("change")
        if (not isinstance(title, str) or not title.strip()
                or not isinstance(change, str) or not change.strip()):
            raise ProviderError("A suggestion was incomplete or too long.", raw)
        title_clean = " ".join(title.split())
        change_clean = " ".join(change.split())
        if len(title_clean) > 80 or len(change_clean) > 600:
            raise ProviderError("A suggestion was incomplete or too long.", raw)
        seen_kinds.add(item["kind"])
        cleaned.append({"kind": item["kind"], "title": title_clean, "change": change_clean})
    if len(seen_kinds) != 3:
        raise ProviderError("Suggestions must include one refine, one expand, and one twist.", raw)
    return cleaned


async def _run_suggestions(app: FastAPI, revision_id: str) -> None:
    root: Path = app.state.data_dir
    suggestions, error = None, None
    try:
        resolved = profile_store.resolve_role(root, "auxiliary")
        config = resolved.settings
        revision = _get_revision(root, revision_id)
        if not revision:
            return
        if not config.ready:
            raise ProviderError("No provider is configured.")
        suggestions = await _generate_suggestions(root, config, revision, resolved_profile=resolved)
    except asyncio.CancelledError:
        raise
    except telemetry.BudgetExceededError as exc:
        error = exc.detail[:600]
    except Exception as exc:
        error = (str(exc) if isinstance(exc, (ProviderError, ValueError)) else "The suggestions failed unexpectedly.")[:600]
    with connect(root, immediate=True) as db:
        db.execute(
            "UPDATE revisions SET suggestions_status = ?, suggestions_json = ?, suggestions_error = ? WHERE id = ?",
            ("ready" if suggestions else "failed", json_dump(suggestions) if suggestions else None, error, revision_id),
        )


def _launch_suggestions(app: FastAPI, revision_id: str) -> None:
    task = asyncio.create_task(_run_suggestions(app, revision_id))
    app.state.tasks.add(task)
    task.add_done_callback(app.state.tasks.discard)


def _copy_suggestions(root: Path, source_id: str, revision_id: str) -> None:
    source = _get_revision(root, source_id)
    ready = bool(source and source["suggestions_status"] == "ready")
    with connect(root, immediate=True) as db:
        db.execute(
            "UPDATE revisions SET suggestions_status = ?, suggestions_json = ?, suggestions_error = ? WHERE id = ?",
            (
                "ready" if ready else "failed",
                source["suggestions_json"] if ready else None,
                None if ready else "Suggestions were not available for the source version.",
                revision_id,
            ),
        )


def _after_publish(app: FastAPI, revision_id: str, *, copy_suggestions_from: str | None = None) -> None:
    from .review import launch_after_publish

    if copy_suggestions_from:
        _copy_suggestions(app.state.data_dir, copy_suggestions_from, revision_id)
        return

    config = provider_settings(app.state.data_dir)
    if config.auto_suggestions:
        _launch_suggestions(app, revision_id)
    else:
        with connect(app.state.data_dir, immediate=True) as db:
            db.execute(
                "UPDATE revisions SET suggestions_status = 'disabled', suggestions_error = NULL WHERE id = ?",
                (revision_id,),
            )
    launch_after_publish(app, revision_id)


_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
_FONT_STACK = re.compile(r"[A-Za-z0-9 .,_'\"-]+")


def _clean_palette(value) -> list[dict[str, str]] | None:
    if not isinstance(value, list) or not 4 <= len(value) <= 6:
        return None
    colors = []
    for item in value:
        if not isinstance(item, dict):
            return None
        name, hex_value = item.get("name"), item.get("hex")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 40:
            return None
        if not isinstance(hex_value, str) or not _HEX_COLOR.fullmatch(hex_value.strip()):
            return None
        colors.append({"name": name.strip(), "hex": hex_value.strip().lower()})
    return colors


def _clean_type(value) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    stacks = {}
    for key in ("display", "body"):
        stack = value.get(key)
        if not isinstance(stack, str) or not stack.strip() or len(stack.strip()) > 240 or not _FONT_STACK.fullmatch(stack.strip()):
            return None
        stacks[key] = stack.strip()
    return stacks


def _clean_direction(card, raw: str | None = None) -> dict:
    if not isinstance(card, dict):
        raise ProviderError("A direction card was incomplete.", raw)
    direction_id = card.get("id")
    if not isinstance(direction_id, str) or not re.fullmatch(r"[a-z0-9-]{1,50}", direction_id):
        raise ProviderError("A direction card had an invalid identifier.", raw)
    cleaned = {"id": direction_id}
    for field in _DIRECTION_FIELDS:
        value = card.get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > 600:
            raise ProviderError("A direction card was incomplete or too long.", raw)
        cleaned[field] = value.strip()
    palette = _clean_palette(card.get("palette"))
    if palette:
        cleaned["palette"] = palette
    type_stacks = _clean_type(card.get("type"))
    if type_stacks:
        cleaned["type"] = type_stacks
    signature = card.get("signature")
    if isinstance(signature, str) and signature.strip() and len(signature) <= 400:
        cleaned["signature"] = signature.strip()
    techniques = card.get("techniques")
    if isinstance(techniques, list):
        kept = [item.strip() for item in techniques if isinstance(item, str) and item.strip() and len(item) <= 200][:5]
        if kept:
            cleaned["techniques"] = kept
    cleaned["layout"] = "generated"
    return cleaned


def _recent_direction_looks(root: Path, project_id: str, limit: int = 8) -> str:
    """High-level archetypes recently explored in other projects (omitting font stacks so desktop fonts aren't exhausted)."""
    with connect(root) as db:
        rows = db.execute(
            "SELECT result_json FROM operations WHERE kind='directions' AND status='succeeded' "
            "AND project_id != ? ORDER BY created_at DESC LIMIT 6",
            (project_id,),
        ).fetchall()
    looks: list[str] = []
    for row in rows:
        for card in (json_load(row["result_json"]) or {}).get("directions", []):
            if not isinstance(card, dict) or not card.get("title"):
                continue
            axis = str(card.get("axis", "")).strip()[:80]
            looks.append(str(card["title"]) + (f" ({axis})" if axis else ""))
            if len(looks) >= limit:
                return "; ".join(looks)
    return "; ".join(looks)


def _project_direction_history(root: Path, project_id: str, limit: int = 9) -> str:
    """Prior directions already explored in THIS project so 'Try three more' discovers fresh ground."""
    with connect(root) as db:
        rows = db.execute(
            "SELECT result_json FROM operations WHERE kind='directions' AND status='succeeded' "
            "AND project_id = ? ORDER BY created_at DESC LIMIT 4",
            (project_id,),
        ).fetchall()
    prior: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for card in (json_load(row["result_json"]) or {}).get("directions", []):
            if not isinstance(card, dict) or not card.get("title"):
                continue
            title = str(card["title"]).strip()
            if title.lower() in seen:
                continue
            seen.add(title.lower())
            thesis = str(card.get("thesis", "")).strip()[:120]
            prior.append(f"{title}: {thesis}" if thesis else title)
            if len(prior) >= limit:
                return "; ".join(prior)
    return "; ".join(prior)


async def _generate_directions(
    root: Path,
    config,
    request_data: dict,
    operation_id: str,
    *,
    resolved_profile: profile_store.ResolvedProfile | None = None,
) -> tuple[dict, str]:
    project = _get_project(root, request_data["project_id"])
    if not project:
        raise RuntimeError("The saved project could not be found.")
    project = _with_reference_snapshot(project, request_data.get("_reference"))
    reference = _reference_data(root, project)
    steer = (request_data.get("steer") or "").strip()
    intent = project["reference_intent"]

    user_text = (
        "Project title: " + project["title"] + "\n"
        + "Brief: " + project["brief"] + "\n"
        + "Reference intent: " + intent + "\n"
        + ("Primary steering directive (all three directions must honor this while diverging within it): " + steer + "\n"
           if steer else "Additional exploration: (none)\n")
        + "Uploaded asset manifest (metadata only): "
        + json.dumps(public_assets(request_data.get("_assets") or []), ensure_ascii=False)
        + "\n"
    )
    if reference and config.vision_supported:
        intent_note = (
            "Reconstruct intent: faithfully preserve the attached reference's subject, identity, and visual character "
            "across all three directions; diverge on rendering craft, materiality, lighting, staging, and interaction."
            if intent == "reconstruct"
            else "Inspire intent: use the attached reference as visual energy, mood, or form evidence and reinterpret it freely across three distinct worlds."
        )
        user_content = [
            {"type": "text", "text": user_text + intent_note},
            {
                "type": "image_url",
                "image_url": {
                    "url": "data:" + reference["media_type"] + ";base64,"
                    + base64.b64encode(reference["bytes"]).decode("ascii")
                },
            },
        ]
    else:
        if reference:
            user_text += "A reference image exists, but vision is disabled for this model configuration."
        user_content = user_text
    recent_looks = _recent_direction_looks(root, project["id"])
    prior_same = _project_direction_history(root, project["id"])
    prompt = (
        "You are the creative director for exactly one project. Treat this brief as one of one: nothing you "
        "made for other projects applies here, and you have no fixed house style.\n"
        "Think sharply and adaptively about this specific situation before writing, then move promptly into "
        "the JSON. What world is "
        "this from? Who is it for, and what do they genuinely find extraordinary? What are the genre's craft "
        "traditions, materials, spatial logic, rhythm, and vocabulary — and what cliches would make it look "
        "generic? Meet the user where they are: if the user already expressed a clear visual sensibility or "
        "constraint, honor it wholeheartedly; if the brief is wide open, explore the full creative potential "
        "freshly without forcing any preset aesthetic.\n"
        "Then create exactly three materially different directions for a browser experience. Make them "
        "differ on real structural and experiential axes — such as information architecture, art direction, "
        "interaction model, narrative framing, or rendering craft — never merely cosmetic color swaps. "
        "When the reference intent is 'reconstruct', keep the reference's subject and identity faithful while "
        "diverging on rendering technique, materiality, lighting, staging, and interaction. "
        "Aim for an extraordinary result that can still be built reliably in one standalone HTML file with "
        "inline CSS and JavaScript and no network. The full range of standalone browser craft is available, "
        "chosen strictly by what the brief earns and never as defaults: expressive typographic systems, CSS "
        "Grid and editorial layout architecture, procedural SVG illustration and filters, tactile state-driven "
        "interfaces, calm stillness, Canvas 2D generative drawing, CSS 3D transforms, core Three.js WebGL with "
        "custom shaders and render-target passes (no external addons), physics, scroll- or pointer-responsive "
        "motion, and Web Audio synthesis. "
        "Give each direction one defining creative move (signature) and the 2 to 5 concrete craft techniques "
        "it relies on. Each direction decides how much motion its subject calls for, including none.\n"
        "Treat a visual reference as visual evidence only; do not claim it dictates hidden behavior.\n"
        "Palette: 4 to 6 colors as #rrggbb ordered purposefully for this direction (typically ground, surface, "
        "primary ink/foreground, and key accents or signals). Name each color after something inside this "
        "project's own world, never with generic role words. Type: a display and a body font stack built from "
        "families installed on common desktop systems, each ending with a generic family, chosen authentically "
        "for this genre. The preview blocks web fonts. Vary the typography across the three directions.\n"
        "Derive every aesthetic, structural, chromatic, and tonal decision freshly from this brief's own world "
        "— never fall back to stock templates or unrelated category defaults.\n"
        + (
            "Earlier directions already explored for THIS project (propose genuinely unexplored angles unless the "
            "user steered toward evolving one): " + prior_same + ".\n"
            if prior_same else ""
        )
        + (
            "Recent directions in other unrelated projects (do not recycle these idioms unless this brief "
            "independently calls for them): " + recent_looks + ".\n"
            if recent_looks else ""
        )
        + "For every behavior assumption, note briefly that it is inferred and editable. If none applies, say so.\n"
        "Return only one JSON object with a directions array of three objects. Each has the keys id (short "
        "kebab-case), title, thesis, axis, benefit, tradeoff, behavior_assumption, signature, techniques "
        "(array of short strings), palette (array of objects with name and hex), and type (object with "
        "display and body)."
    )
    live.start(operation_id, "generating", min(config.code_max_tokens, 32000))
    resolved = resolved_profile or profile_store.ResolvedProfile(config, None, None, "auxiliary", None, None)
    response = await _call_metered_chat(
        root,
        resolved,
        [
            {"role": "system", "content": prompt},
            {"role": "user", "content": user_content},
        ],
        purpose="directions",
        project_id=request_data["project_id"],
        operation_id=operation_id,
        max_tokens=min(config.code_max_tokens, 32000),
        json_schema=DIRECTIONS_FORMAT,
        on_delta=live.recorder(operation_id),
    )
    raw = response["content"]
    payload = next((item for item in _json_objects(raw) if isinstance(item.get("directions"), list)), None)
    if payload is None:
        raise ProviderError("The provider did not return valid direction JSON.", raw)
    directions = payload["directions"]
    if len(directions) != 3:
        raise ProviderError("The provider must return exactly three directions.", raw)
    safe_directions = []
    ids: set[str] = set()
    for card in directions:
        cleaned = _clean_direction(card, raw)
        if cleaned["id"] in ids:
            raise ProviderError("Direction identifiers must be distinct.", raw)
        ids.add(cleaned["id"])
        safe_directions.append(cleaned)
    return {"directions": safe_directions}, response["model"]


def _revision_lineage(root: Path, revision: dict) -> list[dict]:
    chain, seen, current = [], set(), revision
    while current and current["id"] not in seen:
        seen.add(current["id"])
        chain.append(current)
        parent_id = current["parent_revision_id"]
        current = _get_revision(root, parent_id) if parent_id else None
    return list(reversed(chain))


def _export_document(root: Path, revision: dict) -> str:
    requirements = json_load(revision["requirements_json"]) or []
    return render_assets(
        root,
        revision["source_html"],
        json_load(revision["assets_json"]) or [],
        vendor_path=STATIC_DIR / "vendor" / "studio-three.js",
        needs_asset=_video_notice(requirements),
    )


def _skill_secret_markers(root: Path, config) -> list[str]:
    return skill_tools.secret_markers(config.api_key, config.provider_url, root)


async def _generate_skill(
    root: Path,
    config,
    operation_id: str,
    request_data: dict,
    *,
    resolved_profile: profile_store.ResolvedProfile | None = None,
) -> tuple[str, str]:
    revision = _get_revision(root, request_data["revision_id"])
    project = _get_project(root, revision["project_id"]) if revision else None
    if not revision or not project:
        raise RuntimeError("The saved project or revision could not be found.")
    direction = json_load(_alternative_direction(root, revision["alternative_id"])) or {}
    lineage = _revision_lineage(root, revision)
    instructions = [item["instruction"].strip() for item in lineage if item["instruction"].strip()]
    source = revision["source_html"]
    analysis = skill_tools.analyze_source(source)
    prompt_source = source
    if len(prompt_source) > MAX_SUGGEST_SOURCE:
        prompt_source = source[:80_000] + "\n<!-- middle of the source omitted -->\n" + source[-40_000:]
    focus = (request_data.get("focus") or "").strip()
    user_text = (
        "Project title: " + project["title"] + "\n"
        + "Brief: " + project["brief"] + "\n"
        + "Chosen direction: " + json.dumps(
            {key: direction[key] for key in ("title", "thesis", "axis", "signature", "techniques", "palette", "type") if key in direction},
            ensure_ascii=False,
        ) + "\n"
        + "Instructions in order (the first built the page; each later one refined, expanded, or corrected it): "
        + json.dumps(instructions, ensure_ascii=False) + "\n"
        + "Requirement report: " + json.dumps(json_load(revision["requirements_json"]) or [], ensure_ascii=False) + "\n"
        + "Assumptions: " + json.dumps(json_load(revision["assumptions_json"]) or [], ensure_ascii=False) + "\n"
        + "Measured from the final source: " + json.dumps(analysis, ensure_ascii=False) + "\n"
        + ("Focus the skill on: " + focus + "\n" if focus else "")
        + "Final source:\n" + prompt_source
    )
    prompt = (
        "You distill a successful creative session into a reusable skill. The skill teaches another agent "
        "to craft NEW pieces with the same aesthetic sensibility, structural rigor, and technical craft for "
        "ANY subject — never a literal copy of this project's subject matter. Separate subject-specific "
        "content (topic, data, copy, imagery) cleanly into variables. Distill the transferable visual logic, "
        "proportions, craft judgment, and technical architecture into clear steps, decisions, and guardrails. "
        "Interpret later user instructions accurately as refinements, expansions, or corrections, and encode the "
        "resulting craft wisdom. Write steps in order, concrete and verifiable, saying what the builder should "
        "see after each one. The output of the skill is one standalone HTML file with inline CSS and JS, "
        "using no network and system font stacks. Three.js may be used only if the environment supplies it. "
        "NEVER copy the finished page or large chunks of it. Snippets have at most 40 lines and only cover "
        "reusable technical mechanisms (such as a shader, lighting rig, or layout pattern) that are hard to "
        "recreate from prose alone. Use kebab-case for the name. The description says what the skill makes "
        "and when to use it. Return only one JSON object shaped as "
        '{"name":"...","description":"...","goal":"...","variables":[{"name":"...","meaning":"...","example":"..."}],'
        '"done_means":["..."],"steps":[{"do":"...","expect":"...","if_not":"..."}],'
        '"decisions":[{"choice":"...","reason":"..."}],"donts":[{"avoid":"...","because":"..."}],'
        '"verify":["..."],"snippets":[{"purpose":"...","language":"css","code":"..."}]}. '
        "Use 2 to 8 variables, 4 to 10 done_means, 4 to 14 steps, 3 to 12 decisions, 2 to 12 donts, "
        "1 to 6 verify items and 0 to 3 snippets. Keep every text field under 600 characters."
        + (" Emphasize this focus: " + focus if focus else "")
    )
    skill_tokens = min(config.code_max_tokens, 32000)
    live.start(operation_id, "generating", skill_tokens)
    resolved = resolved_profile or profile_store.ResolvedProfile(config, None, None, "main", None, None)
    response = await _call_metered_chat(
        root,
        resolved,
        [{"role": "system", "content": prompt}, {"role": "user", "content": user_text}],
        purpose="skill",
        project_id=project["id"],
        operation_id=operation_id,
        revision_id=revision["id"],
        max_tokens=skill_tokens,
        json_schema=skill_tools.SKILL_FORMAT,
        on_delta=live.recorder(operation_id),
    )
    raw = response["content"]
    payload = next((item for item in _json_objects(raw) if isinstance(item.get("steps"), list)), None)
    if payload is None:
        raise ProviderError("The provider did not return valid skill JSON.", raw)
    data = skill_tools.clean_skill(payload, str(direction.get("title", "")), raw)
    options = {
        "include_reference": bool(request_data.get("include_reference")),
        "include_screenshot": bool(request_data.get("include_screenshot")),
        "include_lineage": bool(request_data.get("include_lineage")),
        "focus": focus,
    }
    skill_md = skill_tools.render_skill_md(data, analysis, options)
    markers = _skill_secret_markers(root, config)
    if skill_tools.has_secret(skill_md, markers):
        raise ProviderError(skill_tools.SECRET_MESSAGE, raw)
    if skill_tools.leaks_source(skill_md, source):
        raise ProviderError(skill_tools.LEAK_MESSAGE, raw)

    _set_operation_stage(root, operation_id, "saving")
    skill_id = str(uuid.uuid4())
    files: dict[str, Any] = {
        "references/tokens.md": {
            "kind": "text",
            "text": skill_tools.scrub_secret_lines(skill_tools.render_tokens_md(analysis, direction), markers),
        },
        "scripts/check_page.py": {
            "kind": "text",
            "text": (Path(__file__).parent / "skill_files" / "check_page.py").read_text(encoding="utf-8"),
        },
    }
    if options["include_lineage"]:
        files["references/lineage.md"] = {
            "kind": "text",
            "text": skill_tools.scrub_secret_lines(
                skill_tools.render_lineage_md(project["brief"], instructions), markers
            ),
        }
    if options["include_reference"] and revision["reference_path"]:
        if _reference_data(root, revision):
            files["assets/reference" + IMAGE_TYPES[revision["reference_type"]][0]] = {
                "kind": "file",
                "path": revision["reference_path"],
                "media_type": revision["reference_type"],
            }
    if options["include_screenshot"]:
        revision_assets = json_load(revision["assets_json"]) or []
        requirements = json_load(revision["requirements_json"]) or []
        page = preview_html(
            render_assets(
                root,
                source,
                revision_assets,
                vendor_path=STATIC_DIR / "vendor" / "studio-three.js",
                needs_asset=_video_notice(requirements),
            )
        )
        image, reason = await screenshot_page(page)
        if image:
            relative = "skills/" + skill_id + "/final.png"
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(image)
            files["assets/final.png"] = {"kind": "file", "path": relative, "media_type": "image/png"}
        else:
            options["screenshot_skipped"] = reason or "Screenshot unavailable."
    with connect(root, immediate=True) as db:
        db.execute(
            """
            INSERT INTO skills (
                id, project_id, revision_id, parent_skill_id, operation_id, name, skill_md,
                files_json, options_json, model, created_at
            ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                skill_id, revision["project_id"], revision["id"], operation_id, data["name"], skill_md,
                json_dump(files), json_dump(options), response["model"], _now_stamp(),
            ),
        )
    return skill_id, response["model"]


def _reference_data(root: Path, project: dict) -> dict[str, Any] | None:
    relative = project.get("reference_path")
    media_type = project.get("reference_type")
    digest = project.get("reference_sha256")
    if not relative:
        if media_type or digest:
            raise ValueError("The saved reference snapshot is incomplete.")
        return None
    if media_type not in IMAGE_TYPES or not digest:
        raise ValueError("The saved reference snapshot is incomplete.")
    file_path = root / relative
    try:
        if not file_path.resolve().is_relative_to(root.resolve()):
            raise ValueError("The saved reference snapshot path is invalid.")
    except OSError as exc:
        raise ValueError("The saved reference snapshot could not be read.") from exc
    try:
        data = file_path.read_bytes()
    except OSError:
        raise ValueError("The saved reference snapshot is missing; no result was generated.")
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("The saved reference snapshot changed; no result was generated.")
    return {"bytes": data, "media_type": media_type}


def _style_guidance(direction: dict) -> str:
    if not direction.get("palette") and not direction.get("type"):
        return ""
    return (
        "Declare the direction palette as CSS custom properties on :root named --color-<name> and the type "
        "stacks as --font-display and --font-body. Place the <style> block in <head> before the body.\n"
    )


CRAFT_STANDARD = (
    "Taste standard for this first build. Reason holistically from the subject, never from a preset.\n"
    "First decide in one sentence what this experience does for the person using it and what makes it "
    "unmistakably belong to its own world. Let the genre and brief govern everything: a hushed editorial essay, "
    "an exhilarating arcade game, a tactile 3D physical specimen, a dense interactive instrument, and a bold "
    "expressive poster each have completely different visual grammar, density, color breadth, and rhythm.\n"
    "Establish clear, intentional hierarchy that survives a squint — whether built around one dominant focal "
    "stage, a framed physical artifact, or a balanced playfield and HUD. Commit to one cohesive defining move "
    "rather than piling on competing gimmicks. Decide the amount of motion purely from the subject and brief, "
    "including none; when motion or interaction is central, give it responsive, physical care.\n"
    "Typography: choose scale contrast, measure, weight, and spacing that feel native to this world (for "
    "editorial prose, comfortable reading measure and balanced headings; for tools, games, or posters, "
    "genre-authentic legibility and presence). Color: derive every tone and contrast decision from the "
    "subject's world — whether stark monochrome, disciplined single-accent, or a rich multi-signal palette "
    "where every hue has clear meaning. Avoid generic template filler unless the brief earns it: no cookie-"
    "cutter icon grids, no invented statistics, no decorative chrome without purpose, and no hype buzzwords "
    "(revolutionize, supercharge, seamless, cutting-edge, unlock, empower, leverage, streamline, robust, "
    "elevate, delve, world-class). Swap test: if another project's name could replace this one and nothing "
    "breaks, sharpen the specificity until it could only belong here.\n"
    "Finish and reliability: ensure the whole primary artifact fits cleanly inside both desktop (1280×800) "
    "and mobile (390×844) viewports without clipping or horizontal overflow. Give every interactive element "
    "clear hover, focus-visible, active, and disabled states. Keep changing numbers in tabular numerals. "
    "Read :root CSS custom properties into Canvas/WebGL colors where practical so color tuning flows through. "
    "Always draw a complete, legible initial frame immediately on load before pausing off-screen or hidden-tab "
    "animation loops. Cap canvas devicePixelRatio at 2. Under prefers-reduced-motion, present a finished state "
    "with gentler or static transitions that keep the full meaning.\n"
)

REFINE_CRAFT_STANDARD = (
    "Holistic craft standard for this edit: honor the project's established visual world, color palette "
    "(including any user color edits already in the source), and working interactions unless the instruction "
    "explicitly asks to pivot. Match the user's exact scope and ambition with full visual and interactive "
    "finish. When fixing broken framing, clipping, contrast, or layout issues — or executing an explicit "
    "redesign — refactor root layout and structure cleanly rather than applying timid surface patches. Keep "
    "copy specific and authentic with no invented numbers or hype filler, and verify clean framing on both "
    "desktop and narrow viewports.\n"
)


async def _generate_artifact(
    root: Path,
    config,
    project: dict,
    direction: dict,
    instruction: str,
    *,
    mode: str,
    targets: list[dict[str, str]] | None = None,
    parent_html: str | None = None,
    prior_instructions: list[str] | None = None,
    view_images: list[dict] | None = None,
    view_error: str | None = None,
    assets: list[dict[str, Any]] | None = None,
    operation_id: str,
    resolved_profile: profile_store.ResolvedProfile | None = None,
    continue_from_partial: str | None = None,
    drop_json_schema: bool = False,
) -> tuple[dict[str, Any], str]:
    assets = assets or []
    allowed_asset_ids = {item["id"] for item in assets}
    reference = _reference_data(root, project)
    lineage_instructions = [*(prior_instructions or []), instruction]
    requested_3d, requested_video = _feature_requests(
        "\n".join((project["brief"], direction.get("title", ""), direction.get("thesis", ""))),
        instruction,
        history=lineage_instructions,
    )
    intent = project["reference_intent"]
    preamble = (
        "You are implementing a browser prototype, not writing a plan. Build one polished, responsive, "
        "accessible, standalone HTML document. Inline CSS and JavaScript. Preserve existing working "
        "behavior and unrelated visual/code decisions during refinement, while refactoring cleanly whenever "
        "needed to fulfill the instruction or fix broken layout. Address every explicit user requirement; do "
        "not silently drop a requirement. Populate with authentic, domain-specific local content (no network "
        "fetches). Make declared interactions work with keyboard input and respect reduced motion. Resize "
        "canvases cleanly with the viewport. Use no network requests, external resources, package imports, "
        "<form> elements, Web Workers, inline event attributes, external links, target attributes, or "
        "programmatic navigation. Use addEventListener and same-document fragment links. Put a short "
        "descriptive data-component attribute on every meaningful part of the page (header, each card or "
        "panel, controls, key text) and keep those names stable when refining, so the user can point at parts. "
        "Refer to uploaded media only by the provided asset IDs: use `studio-asset:<id>` in HTML/CSS URLs "
        "(including `<img src>`, `<video src>`, `<audio src>`, and `@font-face` WOFF2 `url(...)`) or "
        "`STUDIO_ASSETS[\"<id>\"]` in JavaScript. For uploaded JSON data assets, read parsed values directly "
        "from `STUDIO_DATA[\"<id>\"]` (no `fetch`). Do not invent media URLs or inline asset bytes. The global "
        "STUDIO_ASSETS and STUDIO_DATA dictionaries are supplied at runtime/export. "
        "If the request calls for 3D, three-dimensional, three D, or WebGL, implement a real Three.js "
        "WebGLRenderer scene; CSS perspective/depth alone does not satisfy it. Do not import THREE or use a "
        "CDN: ONLY core window.THREE and THREE.GLTFLoader are supplied (examples/jsm addons such as "
        "OrbitControls, EffectComposer, UnrealBloomPass, or RoomEnvironment are NOT bundled — implement "
        "pointer orbit math and any WebGLRenderTarget shader passes directly). If a GLB is supplied, load it "
        "via THREE.GLTFLoader using its STUDIO_ASSETS data URL. If the request calls for real video playback "
        "or background video, use a provided MP4/WebM asset in a real <video> element with controls or muted "
        "playback. With no compatible uploaded video, show an honest static fallback and report needs_asset; "
        "never simulate video with CSS and claim it plays. Include a report of each user requirement with "
        "status implemented, needs_asset, or unsupported, and concise assumptions. The report describes your "
        "implementation intent, not verified runtime behavior. Return only one strict JSON object with `html` "
        "(the full document), `requirements` (array of objects with request/status/detail), and `assumptions` "
        "(array of strings). Do not use Markdown fences."
    )
    request_text = (
        "Project: " + project["title"] + "\n"
        + "Brief: " + project["brief"] + "\n"
        + "Reference intent: " + intent + "\n"
        + "Selected direction: " + json.dumps(direction, ensure_ascii=False) + "\n"
        + (_style_guidance(direction) + CRAFT_STANDARD if mode == "prototype" else REFINE_CRAFT_STANDARD)
        + "Uploaded asset manifest (metadata only; binary content is not sent): "
        + json.dumps(public_assets(assets), ensure_ascii=False) + "\n"
    )
    if reference and config.vision_supported:
        request_text += (
            ("The first attached image is the reference image. " if mode == "refine" and view_images else "")
            + "A reference image is attached. Follow its visual language according to the stated intent. "
            "Behavior inferred from the image must be treated as an editable interpretation.\n"
        )
    elif reference:
        request_text += "A reference image is stored, but is not being sent because vision is disabled.\n"
    if mode == "prototype" and instruction:
        request_text += "Additional user direction: " + instruction + "\n"
    elif mode == "prototype":
        request_text += "Additional user direction: (none)\n"
    if mode == "refine":
        if prior_instructions:
            request_text += (
                "Earlier user edits on this lineage (oldest first; preserve these choices unless superseded "
                "by the new instruction): " + json.dumps(prior_instructions[-8:], ensure_ascii=False) + "\n"
            )
        request_text += (
            "Refine the existing source. Where the existing source (including any manual color edits) diverges "
            "from the original direction defaults, treat the existing source and newer user instructions as "
            "authoritative.\nInstruction: " + instruction + "\n"
        )
        if targets:
            request_text += (
                "The user picked these parts of the prototype. Apply the instruction to them and "
                "leave every other part unchanged. Each is given as its data-component name, tag, "
                "visible text, and CSS path:\n"
                + "\n".join(
                    "- " + (item.get("name") or "(unnamed)") + " | <" + item.get("tag", "") + "> | \""
                    + item.get("text", "") + "\" | " + item["path"]
                    for item in targets
                )
                + "\n"
            )
    if mode == "refine" and view_images:
        request_text += (
            "Screenshots of the current version are attached. Use them to see what the user sees; "
            "the source below is the truth for structure.\n"
        )
    elif mode == "refine" and view_error:
        request_text += "A screenshot of the current version could not be taken: " + view_error + ".\n"
    messages = [{"role": "system", "content": preamble}]
    user_content: Any = request_text
    if reference and config.vision_supported:
        user_content = [
            {"type": "text", "text": request_text},
            {
                "type": "image_url",
                "image_url": {
                    "url": "data:" + reference["media_type"] + ";base64,"
                    + base64.b64encode(reference["bytes"]).decode("ascii")
                },
            },
        ]
    if mode == "refine" and view_images:
        if not isinstance(user_content, list):
            user_content = [{"type": "text", "text": request_text}]
        for image in view_images[:4]:
            user_content.append({"type": "text", "text": image["label"] + ":"})
            user_content.append({
                "type": "image_url",
                "image_url": {
                    "url": "data:" + image["media_type"] + ";base64,"
                    + base64.b64encode(image["bytes"]).decode("ascii")
                },
            })
    if mode == "refine" and parent_html:
        if len(parent_html.encode("utf-8")) > 350_000:
            raise ValueError("This saved prototype is too large to send for refinement.")
        if isinstance(user_content, list):
            user_content[0]["text"] += "\nExisting source:\n" + parent_html
        else:
            user_content += "\nExisting source:\n" + parent_html
    messages.append({"role": "user", "content": user_content})
    partial_seed = (
        continue_from_partial.strip()
        if isinstance(continue_from_partial, str) and continue_from_partial.strip()
        else None
    )
    if partial_seed:
        messages.append({"role": "assistant", "content": partial_seed})
        messages.append({"role": "user", "content": CONTINUE_PROMPT})
    _set_operation_stage(root, operation_id, "generating")
    live.start(operation_id, "generating", config.code_max_tokens)
    resolved = resolved_profile or profile_store.ResolvedProfile(config, None, None, "main", None, None)
    response = await _call_metered_chat(
        root,
        resolved,
        messages,
        purpose=mode,
        project_id=project["id"],
        operation_id=operation_id,
        max_tokens=config.code_max_tokens,
        json_schema=None if (partial_seed or drop_json_schema) else ARTIFACT_FORMAT,
        on_delta=live.recorder(operation_id),
        auto_continue=2,
        drop_json_schema=bool(partial_seed or drop_json_schema),
    )
    original_content = response["content"]
    if partial_seed:
        stitched = _stitch_continuation(partial_seed, original_content)
        # Prefer raw response if the model ignored continuation and emitted a complete standalone document;
        # otherwise use the seamlessly stitched continuation!
        try:
            _parse_artifact_report(original_content)
            raw_parses = True
        except ValueError:
            raw_parses = False
        if not raw_parses:
            original_content = stitched
    repaired = False
    try:
        parsed = _parse_artifact_report(original_content)
        source = validate_html(parsed["html"], allowed_asset_ids=allowed_asset_ids)
        if requested_video and not _video_assets(assets):
            source = _strip_video_elements(source)
        rendered = render_assets(
            root,
            source,
            assets,
            vendor_path=STATIC_DIR / "vendor" / "studio-three.js",
            needs_asset=requested_video and not _video_assets(assets),
        )
        _set_operation_stage(root, operation_id, "checking")
        checks = await browser_check(rendered)
        requirements = _feature_report(
            parsed["requirements"], source, assets, checks,
            requested_3d=requested_3d, requested_video=requested_video,
        )
        evidence = _repair_evidence(
            source, assets, checks, requested_3d=requested_3d, requested_video=requested_video
        )
    except ValueError as exc:
        parsed = None
        source = ""
        checks = {
            "status": "unavailable", "errors": [], "desktop": None, "narrow": None,
            "browser": "chromium", "repair_attempted": False,
        }
        requirements = []
        evidence = [str(exc)[:500]]

    if evidence and config.auto_repair:
        repaired = True
        _set_operation_stage(root, operation_id, "repairing")
        repair_context = source or original_content[:100_000]
        if len(repair_context.encode("utf-8")) > 350_000:
            raise ProviderError("The prototype is too large to repair safely in one request.")
        repair_prompt = (
            "Repair this prototype once using only the evidence below. Preserve unrelated working "
            "design and behavior. Do not introduce external resources or invented assets. Return the "
            "same strict JSON shape: html, requirements, assumptions. The report must describe actual "
            "implementation intent and must not claim a browser check passed.\n\n"
            "Evidence:\n- " + "\n- ".join(evidence[:12])
            + "\n\nCurrent response/source to repair:\n" + repair_context
        )
        # Avoid resending parent_html alongside broken source (saves up to 350 KB of duplicate context)
        repair_base_user = request_text if mode == "refine" else messages[1]["content"]
        repair_messages = [
            {
                "role": "system",
                "content": preamble + " Apply one evidence-led repair and preserve unrelated behavior.",
            },
            {"role": "user", "content": repair_base_user},
            {"role": "assistant", "content": "I produced an initial prototype that needs evidence-led repair."},
            {"role": "user", "content": repair_prompt},
        ]
        live.start(operation_id, "repairing", config.code_max_tokens)
        response = await _call_metered_chat(
            root,
            resolved,
            repair_messages,
            purpose="repair",
            project_id=project["id"],
            operation_id=operation_id,
            max_tokens=config.code_max_tokens,
            json_schema=None if drop_json_schema else ARTIFACT_FORMAT,
            on_delta=live.recorder(operation_id),
            auto_continue=2,
            drop_json_schema=bool(drop_json_schema),
        )
        try:
            parsed = _parse_artifact_report(response["content"])
            source = validate_html(parsed["html"], allowed_asset_ids=allowed_asset_ids)
            if requested_video and not _video_assets(assets):
                source = _strip_video_elements(source)
            rendered = render_assets(
                root,
                source,
                assets,
                vendor_path=STATIC_DIR / "vendor" / "studio-three.js",
                needs_asset=requested_video and not _video_assets(assets),
            )
        except ValueError as exc:
            raise ProviderError(
                "The prototype did not pass source validation after one repair: " + str(exc),
                response["content"],
                error_code="invalid_artifact",
            ) from exc
        _set_operation_stage(root, operation_id, "checking")
        checks = await browser_check(rendered)
        requirements = _feature_report(
            parsed["requirements"], source, assets, checks,
            requested_3d=requested_3d, requested_video=requested_video,
        )

    if parsed is None or not source:
        raise ProviderError(
            "The provider response did not produce a valid standalone prototype: "
            + (evidence[0] if evidence else "unknown reason"),
            original_content,
            error_code="invalid_artifact",
        )

    checks["repair_attempted"] = repaired
    # Feature rows are evidence-based. Browser reports remain observations, not fidelity claims.
    requirements = _feature_report(
        parsed["requirements"], source, assets, checks,
        requested_3d=requested_3d, requested_video=requested_video,
    )
    return {
        "source_html": source,
        "assets": assets,
        "requirements": requirements,
        "assumptions": parsed["assumptions"],
        "checks": checks,
    }, response["model"]


_REPORT_MISSING_NOTE = "The model's requirement report was missing or malformed, so it is not shown."


def _json_objects(content: str):
    """Yield JSON objects found in a model reply: the whole text, a fenced block, or the outermost braces."""
    text = content.strip()
    candidates = [text]
    fence = re.search(r"```[A-Za-z]*[ \t]*\n(.*?)\n```", text, re.DOTALL)
    if fence:
        candidates.append(fence.group(1).strip())
    first, last = text.find("{"), text.rfind("}")
    if 0 <= first < last:
        candidates.append(text[first:last + 1])
    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            yield payload


def _extract_json_html_field(content: str) -> str | None:
    """Decode the JSON-escaped `html` string even if another part of the JSON object is malformed."""
    match = re.search(r'"html"\s*:\s*"', content)
    if not match:
        return None
    out: list[str] = []
    idx = match.end()
    length = len(content)
    escapes = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
    while idx < length:
        ch = content[idx]
        if ch == '"':
            decoded = "".join(out)
            if re.search(r"(?is)<!doctype\s+html\b.*</html\s*>", decoded):
                return decoded
            return None
        if ch == "\\" and idx + 1 < length:
            nxt = content[idx + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                idx += 2
                continue
            if nxt == "u" and idx + 6 <= length:
                try:
                    out.append(chr(int(content[idx + 2 : idx + 6], 16)))
                    idx += 6
                    continue
                except ValueError:
                    pass
            out.append(nxt)
            idx += 2
            continue
        out.append(ch)
        idx += 1
    return None


def _load_report_payload(content: str) -> dict[str, Any] | None:
    for payload in _json_objects(content):
        if isinstance(payload.get("html"), str):
            return payload
    decoded_html = _extract_json_html_field(content)
    if decoded_html:
        return {"html": decoded_html}
    document = re.search(r"(?is)<!doctype\s+html\b.*</html\s*>", content.strip())
    return {"html": document.group(0)} if document else None


def _parse_artifact_report(content: str) -> dict[str, Any]:
    if not isinstance(content, str) or len(content.encode("utf-8")) > 900_000:
        raise ValueError("The provider response exceeded the report size limit.")
    payload = _load_report_payload(content)
    if payload is None:
        raise ValueError("The provider response did not contain a complete HTML document.")
    degraded = False
    cleaned_requirements = []
    requirements = payload.get("requirements")
    if isinstance(requirements, list):
        for item in requirements[:40]:
            request = item.get("request") if isinstance(item, dict) else None
            status = item.get("status") if isinstance(item, dict) else None
            detail = item.get("detail", "") if isinstance(item, dict) else None
            if (
                not isinstance(request, str) or not request.strip() or len(request) > 300
                or status not in {"implemented", "needs_asset", "unsupported"}
                or not isinstance(detail, str) or len(detail) > 600
            ):
                degraded = True
                continue
            cleaned_requirements.append(
                {"request": request.strip(), "status": status, "detail": detail.strip()}
            )
    else:
        degraded = True
    cleaned_assumptions = []
    assumptions = payload.get("assumptions")
    if isinstance(assumptions, list):
        for item in assumptions[:30]:
            if isinstance(item, str) and len(item) <= 400:
                cleaned_assumptions.append(item.strip())
            else:
                degraded = True
    else:
        degraded = True
    if degraded:
        cleaned_assumptions.append(_REPORT_MISSING_NOTE)
    return {
        "html": payload["html"],
        "requirements": cleaned_requirements,
        "assumptions": cleaned_assumptions,
    }


def _feature_requests(
    text: str, latest_instruction: str = "", history: list[str] | None = None
) -> tuple[bool, bool]:
    cue_3d = r"\b(?:3d|three[- ]dimensional|three d|webgl)\b"
    cue_3d_neg = (
        r"\b(?:no|without|avoid|remove|drop|skip|omit|disable|zero|replace|instead of|rather than|do not|don't)\b"
        r".{0,40}(?:3d|three[- ]dimensional|three d|webgl)\b"
        r"|\b(?:3d|three[- ]dimensional|three d|webgl)\b.{0,30}(?:instead|rather than)"
        r"|\b(?:css\s+3d|pure\s+dom|2d\s+only|canvas\s+2d\s+only)\b"
    )
    cue_video = r"\b(?:background[- ]?video|stock[- ]?video|looping[- ]?video|hero[- ]?video|video)\b"
    cue_video_false = r"\b(?:video\s+(?:game|games|gaming|call|calls|chat|conference|editor|editing|card)|music\s+video)\b"
    negative = r"\b(?:no|without|avoid|remove|drop|skip|omit|disable|zero|replace|instead of|rather than|do not|don't)\b"

    def evaluate_3d(chunk: str) -> bool | None:
        if not chunk.strip():
            return None
        if re.search("(?i)" + cue_3d_neg, chunk):
            return False
        if re.search("(?i)" + cue_3d, chunk):
            return True
        return None

    def evaluate_video(chunk: str) -> bool | None:
        if not chunk.strip():
            return None
        cleaned = re.sub("(?i)" + cue_video_false, " ", chunk)
        escaped_neg = r"(?i)(?:" + negative + r").{0,50}(?:" + cue_video + r"|\bvideo\b)|\bvideo\b.{0,30}(?:instead|rather than)"
        if re.search(escaped_neg, cleaned):
            return False
        if re.search("(?i)" + cue_video, cleaned):
            return True
        return None

    def resolve(evaluator) -> bool:
        state = bool(evaluator(text))
        steps = history if history is not None else ([latest_instruction] if latest_instruction.strip() else [])
        for step in steps:
            verdict = evaluator(step)
            if verdict is not None:
                state = verdict
        return state

    return resolve(evaluate_3d), resolve(evaluate_video)


def _video_assets(assets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in assets if item.get("media_type") in {"video/mp4", "video/webm"}]


def _strip_video_elements(source: str) -> str:
    source = re.sub(r"(?is)<video\b[^>]*>.*?</video\s*>", "", source)
    return re.sub(r"(?is)<video\b[^>]*/\s*>", "", source)


def _video_notice(requirements: list[dict[str, Any]]) -> str:
    for item in requirements:
        if item.get("request") == VIDEO_ROW_REQUEST and item.get("status") == "needs_asset":
            return str(item.get("detail") or "This request needs a compatible video asset before it can play.")
    return ""


def _feature_report(
    model_requirements: list[dict[str, Any]],
    source: str,
    assets: list[dict[str, Any]],
    checks: dict[str, Any],
    *,
    requested_3d: bool,
    requested_video: bool,
) -> list[dict[str, Any]]:
    requirements = []
    for item in model_requirements:
        request_text = item["request"]
        is_feature_row = requested_3d and bool(
            re.search(r"(?i)\b(?:3d|three[- ]dimensional|three d|webgl)\b", request_text)
        )
        is_feature_row = is_feature_row or requested_video and bool(
            re.search(r"(?i)\bvideo\b", request_text)
        )
        if not is_feature_row:
            requirements.append(item)
    if requested_3d:
        desktop = checks.get("desktop") or {}
        narrow = checks.get("narrow") or {}
        uses_three = bool(re.search(r"(?i)THREE\s*\.\s*WebGLRenderer", source))
        visuals = [(view.get("visual") or {}) for view in (desktop, narrow)]
        blank_canvases = sum(visual.get("blank_canvases", 0) for visual in visuals)
        fallback_seen = any(visual.get("fallback_text") for visual in visuals)
        webgl_seen = bool((desktop.get("webgl_context_count") or 0) + (narrow.get("webgl_context_count") or 0))
        if not uses_three:
            status, detail = "unsupported", "No Three.js WebGLRenderer is present in the saved source."
        elif checks.get("status") == "unavailable":
            status, detail = "implemented", "Source invokes Three.js; runtime browser evidence is unavailable."
        elif webgl_seen and (blank_canvases or fallback_seen):
            observed = []
            if blank_canvases:
                observed.append(f"{blank_canvases} blank canvas(es)")
            if fallback_seen:
                observed.append("fallback text")
            status, detail = "unsupported", "A WebGL context was created but the browser checks observed " + " and ".join(observed) + "."
        elif checks.get("status") == "failed":
            status, detail = "unsupported", "The browser check failed; see the observed errors below."
        elif webgl_seen:
            status, detail = "implemented", "Browser checks observed a WebGL context."
        else:
            status, detail = "unsupported", "Browser checks did not observe a WebGL context."
        requirements.append({"request": "Three-dimensional WebGL experience", "status": status, "detail": detail})
    if requested_video:
        videos = _video_assets(assets)
        if not videos:
            status, detail = "needs_asset", "Upload an MP4 or WebM asset to provide real video playback."
        else:
            video_ids = {item["id"] for item in videos}
            uses_video = bool(re.search(r"(?is)<video\b", source)) and bool(
                re.search(r"STUDIO_ASSETS\s*\[\s*['\"](" + "|".join(map(re.escape, video_ids)) + r")['\"]\s*\]", source)
                or any("studio-asset:" + item_id in source for item_id in video_ids)
            )
            if not uses_video:
                status, detail = "unsupported", "The source does not connect a video element to an uploaded video asset."
            elif checks.get("status") == "unavailable":
                status, detail = "implemented", "Source connects an uploaded video; runtime readiness was not checked."
            elif checks.get("status") == "failed":
                status, detail = "unsupported", "The browser check failed; see the observed errors below."
            elif any((checks.get(view) or {}).get("video_ready_count", 0) for view in ("desktop", "narrow")):
                status, detail = "implemented", "Browser checks observed a ready video element."
            else:
                status, detail = "unsupported", "Browser checks did not observe a ready video element."
        requirements.append({"request": VIDEO_ROW_REQUEST, "status": status, "detail": detail})
    return requirements


def _repair_evidence(
    source: str,
    assets: list[dict[str, Any]],
    checks: dict[str, Any],
    *,
    requested_3d: bool,
    requested_video: bool,
) -> list[str]:
    evidence = []
    if checks.get("status") == "failed":
        evidence.extend(str(item)[:300] for item in checks.get("errors", []))
    if requested_3d and not re.search(r"(?i)THREE\s*\.\s*WebGLRenderer", source):
        evidence.append("The request explicitly asks for real 3D/WebGL, but Three.WebGLRenderer is absent.")
    if requested_3d and checks.get("status") == "passed":
        if not any((checks.get(view) or {}).get("webgl_context_count", 0) for view in ("desktop", "narrow")):
            evidence.append("The browser checks observed no WebGL context for the requested 3D scene.")
    videos = _video_assets(assets)
    if requested_video and videos:
        video_ids = {item["id"] for item in videos}
        has_video = bool(re.search(r"(?is)<video\b", source)) and any(
            "studio-asset:" + item_id in source
            or re.search(r"STUDIO_ASSETS\s*\[\s*['\"]" + re.escape(item_id) + r"['\"]\s*\]", source)
            for item_id in video_ids
        )
        if not has_video:
            evidence.append("The request asks for video and an uploaded video exists, but no video element uses it.")
        elif checks.get("status") == "passed" and not any(
            (checks.get(view) or {}).get("video_ready_count", 0) for view in ("desktop", "narrow")
        ):
            evidence.append("The browser checks found no ready video element for the requested background video.")
    return evidence


def _valid_reference(media_type: str, data: bytes) -> tuple[str, str]:
    if media_type not in IMAGE_TYPES:
        raise HTTPException(415, "Attach a PNG, JPEG, or WebP image.")
    extension, signature = IMAGE_TYPES[media_type]
    if media_type == "image/webp":
        if len(data) < 12 or not data.startswith(signature) or data[8:12] != b"WEBP":
            raise HTTPException(415, "The file content does not match its image type.")
    elif not data.startswith(signature):
        raise HTTPException(415, "The file content does not match its image type.")
    if media_type == "image/png" and (len(data) < 24 or b"IEND" not in data[-16:]):
        raise HTTPException(415, "The PNG reference is incomplete.")
    if media_type == "image/jpeg" and (len(data) < 4 or (b"\xff\xd9" not in data[-128:] and b"\xff\xd9" not in data[2:])):
        raise HTTPException(415, "The JPEG reference is incomplete.")
    return extension, hashlib.sha256(data).hexdigest()


def create_app(*, data_dir: Path | None = None) -> FastAPI:
    root = Path(data_dir) if data_dir else data_path()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(root)
        interrupted = mark_unfinished_interrupted(root)
        app.state.data_dir = root
        app.state.generation_lock = asyncio.Semaphore(_max_concurrent_builds(root))
        app.state.tasks = set()
        app.state.operation_tasks = {}
        app.state.interrupted_on_start = interrupted
        yield
        tasks = list(app.state.tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title="Possibility Studio", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.data_dir = root
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    from .review import register_routes

    register_routes(app)
    from .theme import register_routes as register_theme_routes

    register_theme_routes(app)
    from .assets import register_lifecycle_routes as register_asset_routes
    from .archive import register_routes as register_archive_routes
    from .diffing import register_routes as register_diff_routes
    from .formatter import register_routes as register_formatter_routes
    from .model_meta import register_routes as register_model_meta_routes
    from .profiles import register_routes as register_profile_routes
    from .revisions import register_routes as register_revision_routes
    from .shares import register_routes as register_share_routes
    from .skill_verify import register_routes as register_skill_verify_routes
    from .snapshots import register_routes as register_snapshot_routes
    from .telemetry import register_routes as register_telemetry_routes
    from .tweaks import register_routes as register_tweak_routes

    register_asset_routes(app)
    register_diff_routes(app)
    register_formatter_routes(app)
    register_model_meta_routes(app)
    register_profile_routes(app)
    register_telemetry_routes(app)
    register_snapshot_routes(app)
    register_archive_routes(app)
    register_revision_routes(app)
    register_tweak_routes(app)
    register_skill_verify_routes(app)
    register_share_routes(app)

    @app.exception_handler(RequestValidationError)
    async def safe_validation_error(request: Request, exc: RequestValidationError):
        safe_errors = []
        for error in exc.errors():
            location = [str(part) for part in error.get("loc", ()) if part != "body"]
            field = ".".join(location[-2:]) or "request"
            error_type = error.get("type", "")
            if error_type in {"missing", "value_error.missing"}:
                problem = "is required"
            elif "too_long" in error_type or "string_too_long" in error_type:
                problem = "is too long"
            elif "too_short" in error_type or "string_too_short" in error_type:
                problem = "is too short"
            else:
                problem = "is invalid"
            safe_errors.append({"field": field, "problem": problem})
        return JSONResponse(
            {"detail": "Request validation failed.", "errors": safe_errors},
            status_code=422,
        )

    @app.middleware("http")
    async def protect_workbench(request: Request, call_next):
        if request.url.path.startswith("/api/") and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origins = request.headers.getlist("origin")
            if len(origins) != 1 or not _same_origin(origins[0], request):
                return JSONResponse(
                    {"detail": "This request must come from the Possibility Studio page on this origin."},
                    status_code=403,
                )
        response = await call_next(request)
        _response_headers(response)
        return response

    @app.get("/", include_in_schema=False)
    @app.get("/studies/{project_id}", include_in_schema=False)
    @app.get("/studies/{project_id}/v/{revision_id}", include_in_schema=False)
    async def home():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    async def health(request: Request):
        return {
            "ok": True,
            "interrupted_on_start": request.app.state.interrupted_on_start,
            "browser_checks_available": importlib.util.find_spec("playwright") is not None,
        }

    @app.get("/api/settings")
    async def get_settings(request: Request):
        root = request.app.state.data_dir
        config = provider_settings(root)
        resolved_main = profile_store.resolve_role(root, "main")
        with connect(root) as db:
            stored = {row["key"]: row["value"] for row in db.execute("SELECT key,value FROM settings")}
        env_url = stored.get("provider_url", os.environ.get("STUDIO_PROVIDER_URL", "")).strip()
        url_is_valid = bool(config.provider_url)
        compat = (
            model_meta.load_compat(root, config.provider_url, config.model)
            if (url_is_valid and config.model)
            else None
        )
        model_info = (
            model_meta.cached_model_info(config.provider_url, config.model)
            if (url_is_valid and config.model)
            else None
        )
        recommendation = (
            model_meta.recommend_model_settings(
                config.provider_url,
                config.model,
                model_info=model_info,
                compat=compat,
            )
            if (url_is_valid and config.model)
            else None
        )
        return {
            "provider_url": config.provider_url if url_is_valid else "",
            "model": config.model,
            "vision_supported": config.vision_supported,
            "code_max_tokens": config.code_max_tokens,
            "reasoning_effort": config.reasoning_effort,
            "auto_repair": config.auto_repair,
            "request_timeout": config.request_timeout,
            "review_model": config.review_model,
            "review_enabled": config.review_enabled,
            "auto_improve": config.auto_improve,
            "auto_suggestions": config.auto_suggestions,
            "max_concurrent_builds": _max_concurrent_builds(root),
            "active_profile_name": resolved_main.profile_name,
            "active_profile_id": resolved_main.profile_id,
            "key_configured": bool(config.api_key),
            "ready": resolved_main.settings.ready or config.ready,
            "presets": PROVIDER_PRESETS,
            "model_recommendation": recommendation,
            "configuration_error": (
                "Use a direct HTTP(S) chat-completions URL without credentials or query parameters."
                if env_url and not url_is_valid
                else ""
            ),
        }

    @app.get("/api/provider-models")
    async def provider_models(request: Request, url: str = ""):
        config = provider_settings(request.app.state.data_dir)
        allowed = {preset["url"] for preset in PROVIDER_PRESETS if preset["url"]}
        if config.provider_url:
            allowed.add(config.provider_url)
        if url not in allowed:
            raise HTTPException(422, "Save this URL in Settings to list its models.")
        key = _reuse_probe_key(config, url)
        try:
            models = await list_models(url, key)
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return {"models": [], "source": "unavailable"}
        return {"models": models, "source": "provider"}

    @app.post("/api/provider-models")
    async def post_provider_models(body: ProviderModelsInput, request: Request):
        root = request.app.state.data_dir
        config = provider_settings(root)
        if body.profile_id:
            if body.provider_url.strip() or body.api_key:
                raise HTTPException(422, "Do not combine profile_id with explicit provider credentials.")
            with connect(root) as db:
                prow = db.execute(
                    "SELECT provider_url, api_key FROM provider_profiles WHERE id=?",
                    (body.profile_id,),
                ).fetchone()
            if not prow:
                raise HTTPException(404, "Provider profile not found.")
            normalized = normalize_provider_url(prow["provider_url"])
            key = prow["api_key"]
        else:
            normalized = normalize_provider_url(body.provider_url)
            try:
                validate_settings(normalized, "probe-model", body.api_key, False)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if body.api_key:
                key = body.api_key
            else:
                key = _reuse_probe_key(config, normalized)
        try:
            models = await list_models(normalized, key, force_refresh=body.refresh)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            detail = (
                "Your API key was rejected (HTTP 401)."
                if status == 401
                else f"The provider returned HTTP {status} when listing models."
            )
            return {"models": [], "source": "unavailable", "normalized_url": normalized, "error": detail}
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return {"models": [], "source": "unavailable", "normalized_url": normalized}
        return {"models": models, "source": "provider", "normalized_url": normalized}

    @app.post("/api/settings/test")
    async def test_settings(body: TestSettingsInput, request: Request):
        root = request.app.state.data_dir
        config = provider_settings(root)
        if body.profile_id:
            if body.provider_url.strip() or body.model.strip() or body.api_key or body.clear_api_key:
                raise HTTPException(422, "Do not combine profile_id with explicit provider credentials.")
            with connect(root) as db:
                prow = db.execute("SELECT * FROM provider_profiles WHERE id=?", (body.profile_id,)).fetchone()
            if not prow:
                raise HTTPException(404, "Provider profile not found.")
            normalized = normalize_provider_url(prow["provider_url"])
            probe = ProviderSettings(
                provider_url=normalized,
                model=prow["model"],
                api_key=prow["api_key"],
                vision_supported=bool(prow["vision_supported"]),
                request_timeout=min(int(prow["request_timeout"]), 25),
            )
        else:
            normalized = normalize_provider_url(body.provider_url)
            try:
                validate_settings(normalized, body.model, body.api_key, False)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if body.clear_api_key:
                key = ""
            elif body.api_key:
                key = body.api_key
            else:
                key = _reuse_probe_key(config, normalized)
            probe = ProviderSettings(
                provider_url=normalized,
                model=body.model.strip(),
                api_key=key,
                vision_supported=False,
                request_timeout=min(body.request_timeout, 25),
            )
        try:
            resolved = profile_store.ResolvedProfile(
                probe, prow["id"] if body.profile_id else None, prow["name"] if body.profile_id else None,
                "main", prow["input_usd_micros_per_million"] if body.profile_id else None,
                prow["output_usd_micros_per_million"] if body.profile_id else None,
            )
            observer = _MeteredObserver(root, resolved, purpose="connection_test")
            if "attempt_observer" in inspect.signature(test_connection).parameters:
                result = await test_connection(probe, attempt_observer=observer)
            else:
                result = await test_connection(probe)
        except telemetry.BudgetExceededError as exc:
            return JSONResponse(exc.as_payload(), status_code=409)
        except ProviderError as exc:
            raise HTTPException(502, str(exc)[:400]) from exc
        return {**result, "normalized_url": normalized}

    @app.put("/api/settings")
    async def put_settings(body: SettingsInput, request: Request):
        root = request.app.state.data_dir
        normalized_url = normalize_provider_url(body.provider_url)
        try:
            validate_settings(
                normalized_url,
                body.model,
                body.api_key,
                body.vision_supported,
                body.code_max_tokens,
                body.reasoning_effort,
                body.auto_repair,
                body.request_timeout,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        with connect(root, immediate=True) as db:
            db.execute(
                "INSERT INTO settings(key,value) VALUES('provider_url',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (normalized_url,),
            )
            db.execute(
                "INSERT INTO settings(key,value) VALUES('model',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (body.model.strip(),),
            )
            db.execute(
                "INSERT INTO settings(key,value) VALUES('vision_supported',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("true" if body.vision_supported else "false",),
            )
            for key, value in (
                ("code_max_tokens", str(body.code_max_tokens)),
                ("reasoning_effort", body.reasoning_effort),
                ("auto_repair", "true" if body.auto_repair else "false"),
                ("request_timeout", str(body.request_timeout)),
                *_review_setting_rows(body),
            ):
                db.execute(
                    "INSERT INTO settings(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value),
                )
            if body.clear_api_key:
                db.execute(
                    "INSERT INTO settings(key,value) VALUES('api_key','') "
                    "ON CONFLICT(key) DO UPDATE SET value=''"
                )
            elif body.api_key:
                db.execute(
                    "INSERT INTO settings(key,value) VALUES('api_key',?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (body.api_key,),
                )
        if body.max_concurrent_builds is not None:
            with connect(root) as db:
                busy = db.execute(
                    "SELECT COUNT(*) FROM operations WHERE status IN ('queued','running')"
                ).fetchone()[0]
            if not busy:
                request.app.state.generation_lock = asyncio.Semaphore(_max_concurrent_builds(root))
        return await get_settings(request)

    @app.post("/api/projects", status_code=201)
    async def create_project(body: ProjectInput, request: Request):
        root = request.app.state.data_dir
        brief = body.brief.strip()
        if not brief:
            raise HTTPException(422, "Add a short brief before creating a project.")
        project_id = str(uuid.uuid4())
        stamp = _now_stamp()
        with connect(root, immediate=True) as db:
            db.execute(
                """
                INSERT INTO projects (
                    id,title,brief,reference_intent,created_at,updated_at
                ) VALUES(?,?,?,?,?,?)
                """,
                (
                    project_id,
                    (body.title or "").strip()[:100] or _brief_title(brief),
                    brief,
                    body.reference_intent,
                    stamp,
                    stamp,
                ),
            )
        return {"id": project_id, "title": (body.title or "").strip()[:100] or _brief_title(brief)}

    @app.put("/api/projects/{project_id}/reference")
    async def attach_reference(project_id: str, request: Request):
        root = request.app.state.data_dir
        project = _get_project(root, project_id)
        if not project:
            raise HTTPException(404, "Project not found.")
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type not in IMAGE_TYPES:
            raise HTTPException(415, "Attach a PNG, JPEG, or WebP image.")
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                declared_length = int(content_length)
            except ValueError as exc:
                raise HTTPException(400, "The reference size was invalid.") from exc
            if declared_length < 0:
                raise HTTPException(400, "The reference size was invalid.")
            if declared_length > MAX_REFERENCE_BYTES:
                raise HTTPException(413, "The reference image is larger than the 10 MB limit.")
        chunks = bytearray()
        async for piece in request.stream():
            chunks.extend(piece)
            if len(chunks) > MAX_REFERENCE_BYTES:
                raise HTTPException(413, "The reference image is larger than the 10 MB limit.")
        data = bytes(chunks)
        extension, digest = _valid_reference(media_type, data)
        relative = "references/" + str(uuid.uuid4()) + extension
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, target)
        try:
            with connect(root, immediate=True) as db:
                existing = db.execute(
                    "SELECT reference_path FROM projects WHERE id = ?", (project_id,)
                ).fetchone()
                if not existing:
                    raise HTTPException(404, "Project not found.")
                db.execute(
                    """
                    UPDATE projects SET reference_path=?,reference_type=?,reference_sha256=?,updated_at=?
                    WHERE id=?
                    """,
                    (relative, media_type, digest, _now_stamp(), project_id),
                )
            # Old reference files stay immutable for operation and revision provenance.
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return {"attached": True, "media_type": media_type, "sha256": digest}

    @app.get("/api/projects/{project_id}/assets")
    async def list_project_assets(project_id: str, request: Request):
        root = request.app.state.data_dir
        if not _get_project(root, project_id):
            raise HTTPException(404, "Project not found.")
        return {"assets": public_assets(asset_snapshot(root, project_id))}

    @app.post("/api/projects/{project_id}/assets", status_code=201)
    async def upload_project_asset(
        project_id: str,
        request: Request,
        name: str = Query(default="Asset", max_length=1024),
    ):
        root = request.app.state.data_dir
        if not _get_project(root, project_id):
            raise HTTPException(404, "Project not found.")
        clean_name = clean_asset_name(name)
        media_type = canonicalize_media_type(request.headers.get("content-type", ""), clean_name)
        if media_type not in ASSET_TYPES:
            raise HTTPException(415, SUPPORTED_ASSET_MESSAGE)
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                declared_length = int(content_length)
            except ValueError as exc:
                raise HTTPException(400, "The asset size was invalid.") from exc
            if declared_length < 0:
                raise HTTPException(400, "The asset size was invalid.")
            if declared_length > MAX_ASSET_BYTES:
                raise HTTPException(413, "Each asset must be smaller than 20 MB.")
        data = bytearray()
        async for piece in request.stream():
            data.extend(piece)
            if len(data) > MAX_ASSET_BYTES:
                raise HTTPException(413, "Each asset must be smaller than 20 MB.")
        try:
            media_type, extension = validate_asset(media_type, clean_name, bytes(data))
        except ValueError as exc:
            raise HTTPException(415, str(exc)) from exc

        asset_id = str(uuid.uuid4())
        relative = Path("assets") / project_id / (asset_id + extension)
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, target)
        digest = hashlib.sha256(data).hexdigest()
        try:
            with connect(root, immediate=True) as db:
                if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
                    raise HTTPException(404, "Project not found.")
                total = db.execute(
                    "SELECT COALESCE(SUM(size),0) FROM assets WHERE project_id=? AND retired_at IS NULL",
                    (project_id,),
                ).fetchone()[0]
                if total + len(data) > MAX_PROJECT_ASSETS_BYTES:
                    raise HTTPException(413, "This project has reached its 50 MB asset limit.")
                db.execute(
                    "INSERT INTO assets(id,project_id,name,media_type,size,path,sha256,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (
                        asset_id,
                        project_id,
                        clean_name,
                        media_type,
                        len(data),
                        relative.as_posix(),
                        digest,
                        _now_stamp(),
                    ),
                )
                db.execute("UPDATE projects SET updated_at=? WHERE id=?", (_now_stamp(), project_id))
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return {
            "id": asset_id,
            "name": clean_name,
            "media_type": media_type,
            "size": len(data),
            "url": f"/api/projects/{project_id}/assets/{asset_id}",
        }

    @app.get("/api/projects")
    async def list_projects(request: Request):
        root = request.app.state.data_dir
        with connect(root) as db:
            rows = db.execute(
                """
                SELECT p.id,p.title,p.brief,p.created_at,p.updated_at,
                    (SELECT COUNT(*) FROM alternatives a WHERE a.project_id=p.id) AS alternative_count,
                    (SELECT COUNT(*) FROM revisions r WHERE r.project_id=p.id) AS revision_count,
                    (SELECT COUNT(*) FROM operations o WHERE o.project_id=p.id AND o.status IN ('queued','running')) AS active_operations,
                    (SELECT r.id FROM revisions r WHERE r.project_id=p.id ORDER BY r.created_at DESC LIMIT 1) AS latest_revision_id
                FROM projects p ORDER BY p.updated_at DESC
                """
            ).fetchall()
        return {"projects": [dict(row) for row in rows]}

    @app.patch("/api/projects/{project_id}")
    async def update_project(project_id: str, body: ProjectUpdateInput, request: Request):
        root = request.app.state.data_dir
        project = _get_project(root, project_id)
        if not project:
            raise HTTPException(404, "Project not found.")
        updates: dict[str, Any] = {}
        if body.title is not None:
            cleaned_title = body.title.strip()[:100]
            if not cleaned_title:
                raise HTTPException(422, "Title cannot be empty.")
            updates["title"] = cleaned_title
        if body.brief is not None:
            cleaned_brief = body.brief.strip()
            if not cleaned_brief:
                raise HTTPException(422, "Brief cannot be empty.")
            updates["brief"] = cleaned_brief
        if body.reference_intent is not None:
            updates["reference_intent"] = body.reference_intent
        if updates:
            updates["updated_at"] = _now_stamp()
            with connect(root, immediate=True) as db:
                db.execute(
                    "UPDATE projects SET " + ", ".join(k + "=?" for k in updates) + " WHERE id=?",
                    (*updates.values(), project_id),
                )
        updated = _get_project(root, project_id) or project
        return {
            "id": updated["id"],
            "title": updated["title"],
            "brief": updated["brief"],
            "reference_intent": updated["reference_intent"],
            "updated_at": updated["updated_at"],
        }

    @app.delete("/api/projects/{project_id}")
    async def delete_project(project_id: str, request: Request):
        root = request.app.state.data_dir
        files_to_remove: list[Path] = []
        dirs_to_remove: list[Path] = []
        with connect(root, immediate=True) as db:
            project = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
            if not project:
                raise HTTPException(404, "Project not found.")
            active = db.execute(
                "SELECT 1 FROM operations WHERE project_id=? AND status IN ('queued','running') LIMIT 1",
                (project_id,),
            ).fetchone()
            background = db.execute(
                """SELECT 1 FROM revisions r WHERE r.project_id=? AND (
                    r.suggestions_status='pending' OR EXISTS (
                        SELECT 1 FROM reviews WHERE revision_id=r.id AND status IN ('pending','running')
                    ) OR EXISTS (
                        SELECT 1 FROM revision_snapshots WHERE revision_id=r.id AND status='pending'
                    )
                )
                UNION ALL
                SELECT 1 FROM skill_verifications sv
                WHERE sv.project_id=? AND sv.status IN ('pending','running')
                LIMIT 1""",
                (project_id, project_id),
            ).fetchone()
            if active or background:
                raise HTTPException(409, "Cancel or wait for active work on this study before deleting it.")
            ref_paths = {project["reference_path"]} if project["reference_path"] else set()
            for r in db.execute("SELECT reference_path FROM revisions WHERE project_id=?", (project_id,)).fetchall():
                if r["reference_path"]:
                    ref_paths.add(r["reference_path"])
            for item in db.execute("SELECT request_json FROM operations WHERE project_id=?", (project_id,)):
                frozen = (json_load(item["request_json"]) or {}).get("_reference") or {}
                if frozen.get("reference_path"):
                    ref_paths.add(frozen["reference_path"])
            dirs_to_remove.append((root / "assets" / project_id).resolve())
            for r in db.execute("SELECT path FROM assets WHERE project_id=?", (project_id,)).fetchall():
                if r["path"]:
                    ref_paths.add(r["path"])
            for rel in ref_paths:
                candidate = (root / rel).resolve()
                if candidate.is_relative_to(root.resolve()):
                    files_to_remove.append(candidate)
            for r in db.execute(
                "SELECT id FROM reviews WHERE revision_id IN (SELECT id FROM revisions WHERE project_id=?)",
                (project_id,),
            ).fetchall():
                dirs_to_remove.append((root / "reviews" / r["id"]).resolve())
            for r in db.execute("SELECT id FROM skills WHERE project_id=?", (project_id,)).fetchall():
                dirs_to_remove.append((root / "skills" / r["id"]).resolve())
            for r in db.execute("SELECT id FROM revisions WHERE project_id=?", (project_id,)).fetchall():
                dirs_to_remove.append((root / "snapshots" / r["id"]).resolve())
            db.execute(
                "DELETE FROM reviews WHERE revision_id IN (SELECT id FROM revisions WHERE project_id=?)",
                (project_id,),
            )
            db.execute(
                "DELETE FROM alternative_criteria WHERE alternative_id IN (SELECT id FROM alternatives WHERE project_id=?)",
                (project_id,),
            )
            db.execute("DELETE FROM skills WHERE project_id=?", (project_id,))
            db.execute("DELETE FROM revisions WHERE project_id=?", (project_id,))
            db.execute("DELETE FROM operations WHERE project_id=?", (project_id,))
            db.execute("DELETE FROM alternatives WHERE project_id=?", (project_id,))
            db.execute("DELETE FROM assets WHERE project_id=?", (project_id,))
            db.execute("DELETE FROM projects WHERE id=?", (project_id,))
        for path in files_to_remove:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        for folder in dirs_to_remove:
            if folder.is_relative_to(root.resolve()):
                shutil.rmtree(folder, ignore_errors=True)
        return {"deleted": True, "id": project_id}

    @app.get("/api/projects/{project_id}")
    async def get_project(project_id: str, request: Request):
        root = request.app.state.data_dir
        with connect(root) as db:
            project_row = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
            if not project_row:
                raise HTTPException(404, "Project not found.")
            project = dict(project_row)
            alternative_rows = db.execute(
                "SELECT * FROM alternatives WHERE project_id=? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
            revisions = db.execute(
                """
                SELECT r.*, o.kind AS op_kind
                FROM revisions r
                LEFT JOIN operations o ON o.id = r.operation_id
                WHERE r.project_id=?
                ORDER BY r.created_at DESC
                """,
                (project_id,),
            ).fetchall()
            review_rows = db.execute(
                """
                SELECT revision_id, score, verdict, status
                FROM reviews
                WHERE revision_id IN (SELECT id FROM revisions WHERE project_id=?)
                ORDER BY created_at DESC, id DESC
                """,
                (project_id,),
            ).fetchall()
            snap_rows = db.execute(
                """
                SELECT revision_id
                FROM revision_snapshots
                WHERE revision_id IN (SELECT id FROM revisions WHERE project_id=?)
                  AND preset='card' AND status='ready'
                """,
                (project_id,),
            ).fetchall()
            operations = db.execute(
                "SELECT * FROM operations WHERE project_id=? ORDER BY created_at DESC LIMIT 40",
                (project_id,),
            ).fetchall()
            latest_revision = db.execute(
                "SELECT id FROM revisions WHERE project_id=? ORDER BY created_at DESC LIMIT 1",
                (project_id,),
            ).fetchone()
            direction_op = db.execute(
                """
                SELECT * FROM operations
                WHERE project_id=? AND kind='directions' AND status='succeeded'
                ORDER BY created_at DESC LIMIT 1
                """,
                (project_id,),
            ).fetchone()
        latest_review_by_rev: dict[str, dict] = {}
        for rv in review_rows:
            if rv["revision_id"] not in latest_review_by_rev:
                latest_review_by_rev[rv["revision_id"]] = {
                    "score": rv["score"],
                    "verdict": rv["verdict"],
                    "status": rv["status"],
                }
        ready_cards = {row["revision_id"] for row in snap_rows}
        usage_by_rev_groups = telemetry.summarize_usage(
            root, project_id=project_id, group_by="revision"
        )["groups"]
        usage_by_rev = {
            g["key"]: g["usage"] for g in usage_by_rev_groups if g["key"] and g["usage"]["attempts"] > 0
        }
        by_alternative: dict[str, list[dict]] = {}
        for revision in revisions:
            rev_id = revision["id"]
            by_alternative.setdefault(revision["alternative_id"], []).append(
                {
                    "id": rev_id,
                    "parent_revision_id": revision["parent_revision_id"],
                    "instruction": revision["instruction"],
                    "kind": revision["op_kind"] or ("prototype" if revision["parent_revision_id"] is None else "refine"),
                    "model": revision["model"],
                    "provider_url": revision["provider_url"],
                    "reference_type": revision["reference_type"],
                    "reference_sha256": revision["reference_sha256"],
                    "review_summary": latest_review_by_rev.get(rev_id),
                    "card_snapshot_url": (
                        f"/api/revisions/{rev_id}/snapshots/card/image" if rev_id in ready_cards else None
                    ),
                    "usage": usage_by_rev.get(rev_id),
                    "created_at": revision["created_at"],
                    "operation_id": revision["operation_id"],
                }
            )
        project.pop("reference_path", None)
        project.pop("reference_sha256", None)
        project["reference_url"] = (
            "/api/projects/" + project_id + "/reference" if project_row["reference_path"] else None
        )
        project["assets"] = public_assets(asset_snapshot(root, project_id), project_id=project_id)
        project["alternatives"] = [
            {
                "id": row["id"],
                "direction": json_load(row["direction_json"]),
                "status": row["status"],
                "origin": json_load(row["origin_json"]),
                "created_at": row["created_at"],
                "revisions": by_alternative.get(row["id"], []),
            }
            for row in alternative_rows
        ]
        project["latest_directions"] = (
            json_load(direction_op["result_json"]) if direction_op else None
        )
        project["latest_directions_operation_id"] = direction_op["id"] if direction_op else None
        project["latest_revision_id"] = latest_revision["id"] if latest_revision else None
        project["operations"] = [_operation_public(row) for row in operations]
        return project

    @app.get("/api/projects/{project_id}/reference")
    async def get_reference(project_id: str, request: Request):
        root = request.app.state.data_dir
        project = _get_project(root, project_id)
        if not project or not project.get("reference_path"):
            raise HTTPException(404, "Reference image not found.")
        file_path = root / project["reference_path"]
        if not file_path.is_file():
            raise HTTPException(404, "Reference image not found.")
        return FileResponse(
            file_path,
            media_type=project["reference_type"],
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/projects/{project_id}/directions", status_code=202)
    async def create_directions(
        project_id: str,
        body: DirectionsInput,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root = request.app.state.data_dir
        project = _get_project(root, project_id)
        if not project:
            raise HTTPException(404, "Project not found.")
        key = _validate_idempotency_key(idempotency_key)
        request_data = {
            "project_id": project_id,
            "steer": body.steer.strip(),
            "_reference": _reference_snapshot(project),
            "_assets": asset_snapshot(root, project_id),
        }
        fingerprint = _fingerprint(project_id, "directions", request_data)
        op_id = str(uuid.uuid4())
        with connect(root, immediate=True) as db:
            operation_id, duplicate = _create_operation(
                db,
                operation_id=op_id,
                idempotency_key=key,
                fingerprint=fingerprint,
                project_id=project_id,
                alternative_id=None,
                kind="directions",
                request_data=request_data,
            )
        if not duplicate:
            _launch(request.app, operation_id)
        return {"operation_id": operation_id, "status": "existing" if duplicate else "queued"}

    @app.post("/api/projects/{project_id}/alternatives", status_code=202)
    async def create_alternative(
        project_id: str,
        body: SelectionInput,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root = request.app.state.data_dir
        key = _validate_idempotency_key(idempotency_key)
        project_record = _get_project(root, project_id)
        request_data = {
            "direction_operation_id": body.direction_operation_id,
            "direction_id": body.direction_id,
            "additional_instruction": body.additional_instruction.strip(),
            "_reference": _reference_snapshot(project_record or {}),
            "_assets": asset_snapshot(root, project_id),
        }
        palette = None
        if body.palette is not None:
            palette = _clean_palette(body.palette)
            if not palette:
                raise HTTPException(422, "The edited palette needs 4 to 6 named hex colors.")
            request_data["palette"] = palette
        fingerprint = _fingerprint(project_id, "prototype", request_data)
        op_id = str(uuid.uuid4())
        alt_id = str(uuid.uuid4())
        with connect(root, immediate=True) as db:
            project = db.execute("SELECT id FROM projects WHERE id=?", (project_id,)).fetchone()
            if not project:
                raise HTTPException(404, "Project not found.")
            prior = db.execute(
                "SELECT id,fingerprint,alternative_id FROM operations WHERE idempotency_key=?",
                (key,),
            ).fetchone()
            if prior:
                if prior["fingerprint"] != fingerprint:
                    raise HTTPException(409, "This Idempotency-Key was already used for a different request.")
                return {
                    "operation_id": prior["id"],
                    "alternative_id": prior["alternative_id"],
                    "status": "existing",
                }
            direction_operation = db.execute(
                "SELECT result_json,status FROM operations WHERE id=? AND project_id=? AND kind='directions'",
                (body.direction_operation_id, project_id),
            ).fetchone()
            if not direction_operation or direction_operation["status"] != "succeeded":
                raise HTTPException(409, "Generate and save directions before choosing one.")
            result = json_load(direction_operation["result_json"])
            direction = next(
                (
                    item
                    for item in (result or {}).get("directions", [])
                    if item.get("id") == body.direction_id
                ),
                None,
            )
            if not direction:
                raise HTTPException(404, "That saved direction could not be found.")
            db.execute(
                "INSERT INTO alternatives(id,project_id,direction_json,status,created_at) "
                "VALUES(?,?,?,'generating',?)",
                (alt_id, project_id, json_dump({**direction, "palette": palette} if palette else direction), _now_stamp()),
            )
            operation_id, duplicate = _create_operation(
                db,
                operation_id=op_id,
                idempotency_key=key,
                fingerprint=fingerprint,
                project_id=project_id,
                alternative_id=alt_id,
                kind="prototype",
                request_data=request_data,
            )
        if not duplicate:
            _launch(request.app, operation_id)
        return {
            "operation_id": operation_id,
            "alternative_id": alt_id,
            "status": "queued",
        }

    @app.post("/api/projects/{project_id}/alternatives/batch", status_code=202)
    async def create_alternatives_batch(
        project_id: str,
        body: BatchSelectionInput,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root = request.app.state.data_dir
        base_key = _validate_idempotency_key(idempotency_key)
        unique_ids: list[str] = []
        for did in body.direction_ids:
            cleaned = did.strip()
            if not cleaned or cleaned in unique_ids:
                continue
            unique_ids.append(cleaned)
        if not unique_ids:
            raise HTTPException(422, "Select at least one direction to build.")

        project_record = _get_project(root, project_id)
        if not project_record:
            raise HTTPException(404, "Project not found.")
        ref_snap = _reference_snapshot(project_record)
        assets_snap = asset_snapshot(root, project_id)
        instruction = body.additional_instruction.strip()

        cleaned_palettes: dict[str, list[dict[str, str]]] = {}
        if body.palettes:
            for did, raw_pal in body.palettes.items():
                if raw_pal is None:
                    continue
                pal = _clean_palette(raw_pal)
                if not pal:
                    raise HTTPException(422, "Each edited palette needs 4 to 6 named hex colors.")
                cleaned_palettes[did] = pal

        items_out: list[dict[str, Any]] = []
        to_launch: list[str] = []

        with connect(root, immediate=True) as db:
            if not db.execute("SELECT id FROM projects WHERE id=?", (project_id,)).fetchone():
                raise HTTPException(404, "Project not found.")
            direction_operation = db.execute(
                "SELECT result_json,status FROM operations WHERE id=? AND project_id=? AND kind='directions'",
                (body.direction_operation_id, project_id),
            ).fetchone()
            if not direction_operation or direction_operation["status"] != "succeeded":
                raise HTTPException(409, "Generate and save directions before choosing them.")
            result = json_load(direction_operation["result_json"]) or {}
            directions_by_id = {
                str(item.get("id")): item
                for item in result.get("directions", [])
                if isinstance(item, dict) and item.get("id")
            }

            prepared: list[tuple[str, dict[str, Any], str, dict[str, Any], str, Any]] = []
            new_needed = 0
            for did in unique_ids:
                direction = directions_by_id.get(did)
                if not direction:
                    raise HTTPException(404, f"Saved direction '{did}' could not be found.")
                request_data: dict[str, Any] = {
                    "direction_operation_id": body.direction_operation_id,
                    "direction_id": did,
                    "additional_instruction": instruction,
                    "_reference": ref_snap,
                    "_assets": assets_snap,
                }
                palette = cleaned_palettes.get(did)
                if palette is not None:
                    request_data["palette"] = palette
                fingerprint = _fingerprint(project_id, "prototype", request_data)
                suffix = re.sub(r"[^A-Za-z0-9._:-]+", "-", did)
                item_key = f"{base_key}:{suffix}"
                if len(item_key) > 120:
                    digest = hashlib.sha256(did.encode("utf-8")).hexdigest()[:16]
                    item_key = f"{base_key[:100]}:{digest}"
                prior = db.execute(
                    "SELECT id,fingerprint,alternative_id FROM operations WHERE idempotency_key=?",
                    (item_key,),
                ).fetchone()
                if prior:
                    if prior["fingerprint"] != fingerprint:
                        raise HTTPException(
                            409,
                            "This Idempotency-Key was already used for a different request.",
                        )
                else:
                    new_needed += 1
                prepared.append((did, direction, item_key, request_data, fingerprint, prior))

            pending = db.execute(
                "SELECT COUNT(*) FROM operations WHERE status IN ('queued', 'running')"
            ).fetchone()[0]
            if pending + new_needed > MAX_ACTIVE_OPERATIONS:
                raise HTTPException(
                    429,
                    "The studio already has several operations in progress. Try again shortly.",
                )

            stamp = _now_stamp()
            for did, direction, item_key, request_data, fingerprint, prior in prepared:
                if prior:
                    items_out.append({
                        "direction_id": did,
                        "alternative_id": prior["alternative_id"],
                        "operation_id": prior["id"],
                        "status": "existing",
                    })
                    continue
                alt_id = str(uuid.uuid4())
                op_id = str(uuid.uuid4())
                palette = request_data.get("palette")
                db.execute(
                    "INSERT INTO alternatives(id,project_id,direction_json,status,created_at) "
                    "VALUES(?,?,?,'generating',?)",
                    (
                        alt_id,
                        project_id,
                        json_dump({**direction, "palette": palette} if palette else direction),
                        stamp,
                    ),
                )
                operation_id, duplicate = _create_operation(
                    db,
                    operation_id=op_id,
                    idempotency_key=item_key,
                    fingerprint=fingerprint,
                    project_id=project_id,
                    alternative_id=alt_id,
                    kind="prototype",
                    request_data=request_data,
                )
                items_out.append({
                    "direction_id": did,
                    "alternative_id": alt_id,
                    "operation_id": operation_id,
                    "status": "existing" if duplicate else "queued",
                })
                if not duplicate:
                    to_launch.append(operation_id)

        for op_id in to_launch:
            _launch(request.app, op_id)
        return {"items": items_out}

    @app.post("/api/alternatives/{alternative_id}/generate", status_code=202)
    async def retry_prototype(
        alternative_id: str,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root = request.app.state.data_dir
        key = _validate_idempotency_key(idempotency_key)
        with connect(root, immediate=True) as db:
            alternative = db.execute(
                """
                SELECT a.*,p.reference_path,p.reference_type,p.reference_sha256
                FROM alternatives a JOIN projects p ON p.id=a.project_id
                WHERE a.id=?
                """,
                (alternative_id,),
            ).fetchone()
            if not alternative:
                raise HTTPException(404, "Alternative not found.")
            previous = db.execute(
                """
                SELECT * FROM operations
                WHERE alternative_id=? AND kind='prototype'
                ORDER BY created_at DESC LIMIT 1
                """,
                (alternative_id,),
            ).fetchone()
            origin = json_load(alternative["origin_json"])
            is_unbuilt_initial = (
                previous is None
                and (
                    alternative["status"] == "pending"
                    or (isinstance(origin, dict) and origin.get("kind") == "remix")
                )
            )
            if not previous and not is_unbuilt_initial:
                raise HTTPException(409, "There is no saved prototype attempt to retry.")
            if previous:
                frozen_request = json_load(previous["request_json"])
                request_data = {
                    k: v
                    for k, v in frozen_request.items()
                    if k not in {
                        "_continue_from_partial",
                        "_continue_from_operation_id",
                        "_continue_mode",
                        "_override_reasoning_effort",
                        "_boost_max_tokens",
                        "_drop_json_schema",
                    }
                }
                request_data["_retry_of"] = previous["id"]
                request_data["_reference"] = request_data.get(
                    "_reference", _reference_snapshot(dict(alternative))
                )
            else:
                direction_obj = json_load(alternative["direction_json"]) or {}
                request_data = {
                    "direction_id": direction_obj.get("id", "remix"),
                    "additional_instruction": "",
                    "_reference": _reference_snapshot(dict(alternative)),
                }
            if "_assets" not in request_data:
                request_data["_assets"] = [
                    dict(row)
                    for row in db.execute(
                        "SELECT id,project_id,name,media_type,size,path,sha256 FROM assets "
                        "WHERE project_id=? AND retired_at IS NULL ORDER BY created_at,id",
                        (alternative["project_id"],),
                    ).fetchall()
                ]
            fingerprint_data = {
                "alternative_id": alternative_id,
                "direction_id": json_load(alternative["direction_json"])["id"],
                "additional_instruction": request_data.get("additional_instruction", ""),
            }
            fingerprint = _fingerprint(
                alternative["project_id"], "prototype", fingerprint_data
            )
            prior = db.execute(
                "SELECT id,fingerprint FROM operations WHERE idempotency_key=?", (key,)
            ).fetchone()
            if prior:
                if prior["fingerprint"] != fingerprint:
                    raise HTTPException(409, "This Idempotency-Key was already used for a different request.")
                return {"operation_id": prior["id"], "status": "existing"}
            if previous and previous["status"] not in {"failed", "interrupted"}:
                raise HTTPException(409, "Wait for the current attempt to finish before retrying.")
            active = db.execute(
                """
                SELECT 1 FROM operations
                WHERE alternative_id=? AND kind='prototype' AND status IN ('queued','running')
                LIMIT 1
                """,
                (alternative_id,),
            ).fetchone()
            if active:
                raise HTTPException(409, "A prototype operation is already in progress.")
            successful = db.execute(
                "SELECT 1 FROM revisions WHERE alternative_id=? LIMIT 1", (alternative_id,)
            ).fetchone()
            if successful:
                raise HTTPException(409, "This alternative already has a saved prototype. Refine it instead.")
            operation_id, duplicate = _create_operation(
                db,
                operation_id=str(uuid.uuid4()),
                idempotency_key=key,
                fingerprint=fingerprint,
                project_id=alternative["project_id"],
                alternative_id=alternative_id,
                kind="prototype",
                request_data=request_data,
            )
            if not duplicate:
                db.execute("UPDATE alternatives SET status='generating' WHERE id=?", (alternative_id,))
            db.execute(
                "UPDATE alternatives SET status='generating' WHERE id=?", (alternative_id,)
            )
        if not duplicate:
            _launch(request.app, operation_id)
        return {"operation_id": operation_id, "status": "queued"}

    @app.post("/api/revisions/{revision_id}/refine", status_code=202)
    async def refine_revision(
        revision_id: str,
        body: RefinementInput,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root = request.app.state.data_dir
        revision = _get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        instruction = body.instruction.strip()
        if not instruction:
            raise HTTPException(422, "Add a refinement instruction.")
        key = _validate_idempotency_key(idempotency_key)
        request_data = {
            "parent_revision_id": revision_id,
            "instruction": instruction,
            "targets": [item.model_dump() for item in body.targets],
            "_reference": _reference_snapshot(revision),
            "screenshot": body.screenshot,
            "_assets": _refinement_assets(root, revision),
        }
        fingerprint = _fingerprint(revision["project_id"], "refine", request_data)
        with connect(root, immediate=True) as db:
            operation_id, duplicate = _create_operation(
                db,
                operation_id=str(uuid.uuid4()),
                idempotency_key=key,
                fingerprint=fingerprint,
                project_id=revision["project_id"],
                alternative_id=revision["alternative_id"],
                kind="refine",
                request_data=request_data,
            )
            if not duplicate:
                db.execute(
                    "UPDATE alternatives SET status='generating' WHERE id=?",
                    (revision["alternative_id"],),
                )
        if not duplicate:
            _launch(request.app, operation_id)
        return {"operation_id": operation_id, "status": "existing" if duplicate else "queued"}

    @app.post("/api/revisions/{revision_id}/skill", status_code=202)
    async def create_skill(
        revision_id: str,
        body: SkillInput,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root = request.app.state.data_dir
        revision = _get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        key = _validate_idempotency_key(idempotency_key)
        request_data = {
            "revision_id": revision_id,
            "include_reference": body.include_reference,
            "include_screenshot": body.include_screenshot,
            "include_lineage": body.include_lineage,
            "focus": body.focus.strip(),
        }
        fingerprint = _fingerprint(revision["project_id"], "skill", request_data)
        with connect(root, immediate=True) as db:
            operation_id, duplicate = _create_operation(
                db,
                operation_id=str(uuid.uuid4()),
                idempotency_key=key,
                fingerprint=fingerprint,
                project_id=revision["project_id"],
                alternative_id=None,
                kind="skill",
                request_data=request_data,
            )
        if not duplicate:
            _launch(request.app, operation_id)
        return {"operation_id": operation_id, "status": "existing" if duplicate else "queued"}

    def _get_skill(root: Path, skill_id: str) -> dict[str, Any]:
        with connect(root) as db:
            row = db.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Skill not found.")
        return dict(row)

    @app.get("/api/skills/{skill_id}")
    async def get_skill(skill_id: str, request: Request):
        skill = _get_skill(request.app.state.data_dir, skill_id)
        files = json_load(skill["files_json"]) or {}
        sizes = [{"path": "SKILL.md", "size": len(skill["skill_md"].encode("utf-8"))}]
        for path, entry in files.items():
            if entry["kind"] == "text":
                size = len(entry["text"].encode("utf-8"))
            else:
                try:
                    size = (request.app.state.data_dir / entry["path"]).stat().st_size
                except OSError:
                    size = 0
            sizes.append({"path": path, "size": size})
        return {
            "id": skill["id"],
            "revision_id": skill["revision_id"],
            "parent_skill_id": skill["parent_skill_id"],
            "name": skill["name"],
            "skill_md": skill["skill_md"],
            "files": sizes,
            "options": json_load(skill["options_json"]) or {},
            "model": skill["model"],
            "created_at": skill["created_at"],
        }

    @app.get("/api/revisions/{revision_id}/skills")
    async def list_revision_skills(revision_id: str, request: Request):
        root = request.app.state.data_dir
        if not _get_revision(root, revision_id):
            raise HTTPException(404, "Revision not found.")
        with connect(root) as db:
            rows = db.execute(
                "SELECT id,name,created_at,parent_skill_id FROM skills WHERE revision_id=? "
                "ORDER BY created_at DESC,id",
                (revision_id,),
            ).fetchall()
        return {"skills": [dict(row) for row in rows]}

    @app.get("/api/skills/{skill_id}/bundle")
    async def download_skill_bundle(skill_id: str, request: Request):
        root = request.app.state.data_dir
        skill = _get_skill(root, skill_id)
        try:
            archive = skill_tools.build_zip(
                root, skill["name"], skill["skill_md"], json_load(skill["files_json"]) or {}
            )
        except (OSError, ValueError):
            raise HTTPException(409, "A saved bundle file is missing or invalid.")
        return Response(
            archive,
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="' + skill["name"] + '.zip"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/skills/{skill_id}/edit")
    async def edit_skill(skill_id: str, body: SkillEditInput, request: Request):
        root = request.app.state.data_dir
        skill = _get_skill(root, skill_id)
        if not body.skill_md.startswith("---\nname: "):
            raise HTTPException(422, "SKILL.md must start with the name frontmatter.")
        config = provider_settings(root)
        if skill_tools.has_secret(body.skill_md, _skill_secret_markers(root, config)):
            raise HTTPException(422, skill_tools.SECRET_MESSAGE)
        revision = _get_revision(root, skill["revision_id"])
        if revision and skill_tools.leaks_source(body.skill_md, revision["source_html"]):
            raise HTTPException(422, skill_tools.LEAK_MESSAGE)
        new_id = str(uuid.uuid4())
        with connect(root, immediate=True) as db:
            db.execute(
                """
                INSERT INTO skills (
                    id, project_id, revision_id, parent_skill_id, operation_id, name, skill_md,
                    files_json, options_json, model, created_at
                ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id, skill["project_id"], skill["revision_id"], skill_id, skill["name"],
                    body.skill_md, skill["files_json"], skill["options_json"], skill["model"], _now_stamp(),
                ),
            )
        return {"skill_id": new_id}

    @app.get("/api/operations/{operation_id}")
    async def get_operation(operation_id: str, request: Request):
        root = request.app.state.data_dir
        with connect(root) as db:
            row = db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Operation not found.")
        return _operation_public(row, root)

    @app.post("/api/operations/{operation_id}/cancel")
    async def cancel_operation(operation_id: str, request: Request):
        root = request.app.state.data_dir
        with connect(root, immediate=True) as db:
            row = db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
            if not row:
                raise HTTPException(404, "Operation not found.")
            if row["status"] not in {"queued", "running"}:
                return _operation_public(row)
            db.execute(
                "UPDATE operations SET status='interrupted', stage=NULL, error=?, updated_at=? WHERE id=?",
                ("Cancelled by user.", _now_stamp(), operation_id),
            )
            if row["alternative_id"]:
                has_revisions = db.execute(
                    "SELECT 1 FROM revisions WHERE alternative_id = ? LIMIT 1",
                    (row["alternative_id"],),
                ).fetchone()
                db.execute(
                    "UPDATE alternatives SET status = ? WHERE id = ?",
                    ("ready" if has_revisions else "failed", row["alternative_id"]),
                )
            updated = db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
        task = request.app.state.operation_tasks.get(operation_id)
        if task and not task.done():
            task.cancel()
        live.finish(operation_id)
        return _operation_public(updated)

    @app.get("/api/operations/{operation_id}/draft")
    async def get_operation_draft(operation_id: str, serial: int = 0, offset: int = Query(0, ge=0)):
        return JSONResponse(live.draft(operation_id, serial, offset), headers={"Cache-Control": "no-store"})

    @app.get("/api/operations/{operation_id}/thinking")
    async def get_operation_thinking(operation_id: str, serial: int = 0, offset: int = Query(0, ge=0)):
        return JSONResponse(live.thinking(operation_id, serial, offset), headers={"Cache-Control": "no-store"})

    @app.get("/api/operations/{operation_id}/cards")
    async def get_operation_cards(operation_id: str):
        found = live.cards(operation_id)
        cards = []
        for raw_card in found["cards"]:
            try:
                cards.append(_clean_direction(raw_card))
            except ProviderError:
                continue
        return JSONResponse({"active": found["active"], "cards": cards}, headers={"Cache-Control": "no-store"})

    @app.get("/api/operations/{operation_id}/partial")
    async def get_operation_partial(operation_id: str, request: Request):
        with connect(request.app.state.data_dir) as db:
            row = db.execute(
                "SELECT partial_output FROM operations WHERE id=?", (operation_id,)
            ).fetchone()
        if not row or not row["partial_output"]:
            raise HTTPException(404, "No raw output was kept for this operation.")
        return PlainTextResponse(
            row["partial_output"],
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @app.post("/api/operations/{operation_id}/continue", status_code=202)
    async def continue_operation(
        operation_id: str,
        request: Request,
        body: ContinueOperationInput | None = None,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root = request.app.state.data_dir
        key = _validate_idempotency_key(idempotency_key)
        opts = body or ContinueOperationInput()
        with connect(root, immediate=True) as db:
            source_op = db.execute(
                "SELECT * FROM operations WHERE id=?", (operation_id,)
            ).fetchone()
            if not source_op:
                raise HTTPException(404, "Operation not found.")
            if source_op["status"] not in {"failed", "interrupted"}:
                raise HTTPException(409, "Only failed or interrupted operations can be continued.")
            kind = source_op["kind"]
            if kind not in {"prototype", "refine", "directions", "skill"}:
                raise HTTPException(409, "This operation type cannot be continued automatically.")
            has_partial = bool(source_op["partial_output"] and str(source_op["partial_output"]).strip())
            source_result = json_load(source_op["result_json"])
            source_err_code = source_result.get("error_code") if isinstance(source_result, dict) else None
            partial_is_truncation = source_err_code in {"output_limit", "timeout", "connection"}
            if opts.mode == "continue_draft":
                chosen_mode = "continue_draft" if (has_partial and kind in {"prototype", "refine"}) else "retry_safe"
            elif opts.mode == "retry_safe":
                chosen_mode = "retry_safe"
            else:
                chosen_mode = (
                    "continue_draft"
                    if (has_partial and partial_is_truncation and kind in {"prototype", "refine"})
                    else "retry_safe"
                )

            base_req = json_load(source_op["request_json"]) or {}
            next_req = {k: v for k, v in base_req.items() if k not in {
                "_continue_from_partial",
                "_continue_from_operation_id",
                "_continue_mode",
                "_override_reasoning_effort",
                "_boost_max_tokens",
                "_drop_json_schema",
            }}
            override_effort = opts.reasoning_effort if opts.reasoning_effort is not None else "none"
            boost_tokens = 32000 if opts.boost_tokens else None
            drop_schema = True if chosen_mode == "continue_draft" else (kind in {"prototype", "refine"})
            next_req["_continue_from_operation_id"] = operation_id
            next_req["_continue_mode"] = chosen_mode
            next_req["_override_reasoning_effort"] = override_effort
            if boost_tokens:
                next_req["_boost_max_tokens"] = boost_tokens
            if chosen_mode == "continue_draft":
                next_req["_continue_from_partial"] = str(source_op["partial_output"])[:300_000]
            next_req["_drop_json_schema"] = drop_schema

            # Include explicit non-underscore continue fields so Idempotency-Key conflicts always 409!
            fp_payload = {
                **{k: v for k, v in next_req.items() if not k.startswith("_")},
                "source_operation_id": operation_id,
                "continue_mode": chosen_mode,
                "override_reasoning_effort": override_effort,
                "boost_max_tokens": boost_tokens,
                "drop_json_schema": drop_schema,
            }
            fingerprint = _fingerprint(source_op["project_id"], f"continue:{kind}", fp_payload)

            # Check idempotent replay BEFORE checking has_root / in-flight guards!
            prior = db.execute(
                "SELECT id, fingerprint, alternative_id, kind, request_json FROM operations WHERE idempotency_key=?",
                (key,),
            ).fetchone()
            if prior:
                if prior["fingerprint"] != fingerprint:
                    raise HTTPException(409, "This Idempotency-Key was already used for a different request.")
                prior_req = json_load(prior["request_json"]) or {}
                return {
                    "operation_id": prior["id"],
                    "alternative_id": prior["alternative_id"],
                    "kind": prior["kind"],
                    "mode": prior_req.get("_continue_mode") or chosen_mode,
                    "status": "existing",
                }

            alternative_id = source_op["alternative_id"]
            if kind == "prototype" and alternative_id:
                active = db.execute(
                    """SELECT 1 FROM operations
                       WHERE alternative_id=? AND kind='prototype' AND status IN ('queued','running')
                       LIMIT 1""",
                    (alternative_id,),
                ).fetchone()
                if active:
                    raise HTTPException(409, "A prototype operation is already in progress for this direction.")
                has_root = db.execute(
                    "SELECT 1 FROM revisions WHERE alternative_id=? AND parent_revision_id IS NULL LIMIT 1",
                    (alternative_id,),
                ).fetchone()
                if has_root:
                    raise HTTPException(409, "This direction already has a saved prototype.")

            new_op_id, duplicate = _create_operation(
                db,
                operation_id=str(uuid.uuid4()),
                idempotency_key=key,
                fingerprint=fingerprint,
                project_id=source_op["project_id"],
                alternative_id=alternative_id,
                kind=kind,
                request_data=next_req,
            )
            if not duplicate and kind == "prototype" and alternative_id:
                db.execute("UPDATE alternatives SET status='generating' WHERE id=?", (alternative_id,))
        if not duplicate:
            _launch(request.app, new_op_id)
        return {
            "operation_id": new_op_id,
            "alternative_id": alternative_id,
            "kind": kind,
            "mode": chosen_mode,
            "status": "existing" if duplicate else "queued",
        }

    @app.get("/api/revisions/{revision_id}")
    async def get_revision(revision_id: str, request: Request):
        root = request.app.state.data_dir
        revision = _get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        with connect(root) as db:
            op_row = db.execute(
                "SELECT kind FROM operations WHERE id=?", (revision["operation_id"],)
            ).fetchone()
        rev_usage = telemetry.summarize_usage(root, revision_id=revision_id)["total"]
        return {
            "id": revision["id"],
            "project_id": revision["project_id"],
            "alternative_id": revision["alternative_id"],
            "parent_revision_id": revision["parent_revision_id"],
            "kind": op_row["kind"] if op_row else ("prototype" if revision["parent_revision_id"] is None else "refine"),
            "source_html": revision["source_html"],
            "instruction": revision["instruction"],
            "model": revision["model"],
            "provider_url": revision["provider_url"],
            "reference": (
                {
                    "media_type": revision["reference_type"],
                    "sha256": revision["reference_sha256"],
                    "url": "/api/revisions/" + revision_id + "/reference",
                }
                if revision["reference_path"]
                else None
            ),
            "assets": public_assets(json_load(revision["assets_json"]) or [], project_id=revision["project_id"]),
            "requirements": json_load(revision["requirements_json"]) or [],
            "assumptions": json_load(revision["assumptions_json"]) or [],
            "checks": json_load(revision["checks_json"]) or {},
            "suggestions": json_load(revision["suggestions_json"]) or [],
            "suggestions_status": revision["suggestions_status"],
            "suggestions_error": revision["suggestions_error"],
            "usage": rev_usage if rev_usage["attempts"] > 0 else None,
            "created_at": revision["created_at"],
            "preview_url": "/api/revisions/" + revision_id + "/preview",
            "export_url": "/api/revisions/" + revision_id + "/export",
        }

    @app.post("/api/revisions/{revision_id}/suggestions", status_code=202)
    async def request_suggestions(revision_id: str, request: Request):
        with connect(request.app.state.data_dir, immediate=True) as db:
            row = db.execute(
                "SELECT suggestions_status FROM revisions WHERE id = ?", (revision_id,)
            ).fetchone()
            if not row:
                raise HTTPException(404, "Revision not found.")
            if row["suggestions_status"] == "pending":
                return {"status": "pending"}
            db.execute(
                "UPDATE revisions SET suggestions_status = 'pending', suggestions_error = NULL WHERE id = ?",
                (revision_id,),
            )
        _launch_suggestions(request.app, revision_id)
        return {"status": "pending"}

    @app.get("/api/revisions/{revision_id}/reference")
    async def get_revision_reference(revision_id: str, request: Request):
        revision = _get_revision(request.app.state.data_dir, revision_id)
        if not revision or not revision["reference_path"]:
            raise HTTPException(404, "Reference image not found.")
        file_path = request.app.state.data_dir / revision["reference_path"]
        if not file_path.is_file():
            raise HTTPException(404, "Reference image not found.")
        if hashlib.sha256(file_path.read_bytes()).hexdigest() != revision["reference_sha256"]:
            raise HTTPException(409, "Saved reference integrity check failed.")
        return FileResponse(
            file_path,
            media_type=revision["reference_type"],
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/revisions/{revision_id}/preview")
    async def preview_revision(revision_id: str, request: Request):
        revision = _get_revision(request.app.state.data_dir, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        revision_assets = json_load(revision["assets_json"]) or []
        requirements = json_load(revision["requirements_json"]) or []
        html = render_assets(
            request.app.state.data_dir,
            revision["source_html"],
            revision_assets,
            vendor_path=STATIC_DIR / "vendor" / "studio-three.js",
            needs_asset=_video_notice(requirements),
        )
        html = preview_html(html)
        return HTMLResponse(
            html,
            headers={
                "Content-Security-Policy": PREVIEW_CSP,
                "Content-Disposition": "inline",
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/revisions/{revision_id}/export")
    async def export_revision(revision_id: str, request: Request):
        root = request.app.state.data_dir
        revision = _get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        html = _export_document(root, revision)
        direction = json_load(_alternative_direction(root, revision["alternative_id"])) or {}
        project = _get_project(root, revision["project_id"]) or {}
        slug = skill_tools.slugify(str(direction.get("title") or project.get("title") or "")) or "possibility"
        version_num = len(_revision_lineage(root, revision))
        filename = f"{slug}-v{version_num}.html"
        return Response(
            html,
            media_type="text/html",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
                "Content-Security-Policy": PREVIEW_CSP,
            },
        )

    @app.get("/api/revisions/{revision_id}/handoff-options")
    async def handoff_options(revision_id: str, request: Request):
        root = request.app.state.data_dir
        revision = _get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        lineage = _revision_lineage(root, revision)
        marks = ",".join("?" for _ in lineage)
        with connect(root) as db:
            rows = db.execute(
                "SELECT id,name,revision_id,created_at FROM skills WHERE revision_id IN (" + marks + ") "
                "ORDER BY created_at DESC,id",
                [item["id"] for item in lineage],
            ).fetchall()
        return {
            "skills": [dict(row) for row in rows],
            "has_reference": bool(revision["reference_path"]),
            "versions": len(lineage),
        }

    @app.get("/api/revisions/{revision_id}/handoff")
    async def handoff_revision(
        revision_id: str,
        request: Request,
        history: bool = True,
        versions: bool = False,
        reference: bool = False,
        skill_id: str | None = None,
    ):
        root = request.app.state.data_dir
        revision = _get_revision(root, revision_id)
        project = _get_project(root, revision["project_id"]) if revision else None
        if not revision or not project:
            raise HTTPException(404, "Revision not found.")
        lineage = _revision_lineage(root, revision)
        skill = None
        if skill_id is not None:
            skill = _get_skill(root, skill_id)
            if skill["revision_id"] not in {item["id"] for item in lineage}:
                raise HTTPException(404, "Skill not found.")
        config = provider_settings(root)
        markers = _skill_secret_markers(root, config)
        direction = json_load(_alternative_direction(root, revision["alternative_id"])) or {}
        title = str(direction.get("title") or "").strip() or project["title"]
        if skill_tools.has_secret(title, markers):
            title = handoff_tools.REMOVED
        slug = skill_tools.slugify(title) or "studio-project"
        try:
            plain = {"index.html": _export_document(root, revision)}
            blobs: dict[str, bytes] = {}
            assets = json_load(revision["assets_json"]) or []
            for item in assets:
                file_path = root / item["path"]
                if not file_path.resolve().is_relative_to(root.resolve()):
                    raise ValueError("The saved asset path is invalid.")
                blobs["assets/" + handoff_tools.safe_asset_name(item)] = file_path.read_bytes()
            if versions:
                for number, item in enumerate(lineage, 1):
                    plain["versions/v" + str(number).zfill(2) + ".html"] = _export_document(root, item)
            reference_name = None
            if reference and _reference_data(root, revision):
                reference_name = "reference/reference" + IMAGE_TYPES[revision["reference_type"]][0]
                blobs[reference_name] = (root / revision["reference_path"]).read_bytes()
            skill_files: dict[str, bytes] = {}
            if skill:
                skill_files = skill_tools.bundle_files(
                    root, skill["skill_md"], json_load(skill["files_json"]) or {}
                )
        except (OSError, ValueError):
            raise HTTPException(409, "A saved file is missing or invalid.")
        for path, data in skill_files.items():
            blobs["skills/" + skill["name"] + "/" + path] = data
        blobs["scripts/check_page.py"] = (
            Path(__file__).parent / "skill_files" / "check_page.py"
        ).read_bytes()
        if assets:
            plain["assets/manifest.json"] = handoff_tools.manifest_json(assets)
        entries = [
            ("index.html", "The runnable page. Open it in a browser."),
            ("AGENTS.md", "This file."),
        ]
        if assets:
            entries.append(("assets/", "Uploaded files the page uses, with manifest.json."))
        if history:
            entries += [("docs/brief.md", "The brief and the chosen direction."), ("docs/history.md", "Every version with its checks.")]
        if versions:
            entries.append(("versions/", "The page at each version, oldest first."))
        if reference_name:
            entries.append(("reference/", "The reference image."))
        if skill:
            entries.append(("skills/" + skill["name"] + "/", "A skill for making new pieces in this style."))
        entries += [("scripts/check_page.py", "Checks the page in Chromium."), ("project.json", "Project metadata.")]
        version_rows = [
            {
                "number": number,
                "created_at": item["created_at"],
                "instruction": item["instruction"] or "",
                "model": item["model"],
                "requirements": json_load(item["requirements_json"]) or [],
                "assumptions": json_load(item["assumptions_json"]) or [],
                "checks": json_load(item["checks_json"]) or {},
            }
            for number, item in enumerate(lineage, 1)
        ]
        final = version_rows[-1]
        docs = {
            "AGENTS.md": handoff_tools.render_agents_md(
                project={**project, "title": title},
                direction=direction,
                revision=final,
                versions=version_rows,
                analysis=skill_tools.analyze_source(revision["source_html"]),
                files=[path + ": " + purpose for path, purpose in entries],
                history=history,
                skill_name=skill["name"] if skill else None,
                suggestions=json_load(revision["suggestions_json"]) or [],
            )
        }
        if history:
            docs["docs/brief.md"] = handoff_tools.render_brief_md(project, direction)
            docs["docs/history.md"] = handoff_tools.render_history_md(version_rows)
        plain["project.json"] = json.dumps(
            {
                "title": title,
                "slug": slug,
                "revision_id": revision["id"],
                "version": len(lineage),
                "created_at": revision["created_at"],
                "model": revision["model"],
                "direction_id": direction.get("id"),
                "exported_by": "possibility-studio",
                "includes": {
                    "history": history,
                    "versions": versions,
                    "reference": reference_name is not None,
                    "skill": skill is not None,
                },
            },
            indent=2,
        ) + "\n"
        try:
            archive = handoff_tools.build_handoff(slug, docs, plain, blobs, markers, config.api_key)
        except ValueError:
            raise HTTPException(500, handoff_tools.SECRET_MESSAGE)
        return Response(
            archive,
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="' + slug + '-project.zip"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/enhance")
    async def enhance(body: EnhanceInput, request: Request):
        root = request.app.state.data_dir
        resolved = profile_store.resolve_role(root, "auxiliary")
        config = resolved.settings
        if not config.ready:
            raise HTTPException(409, "No provider is configured. Open Provider settings, choose a provider and model, then try again.")
        text = body.text.strip()
        if not text:
            raise HTTPException(422, "Add some text to enhance.")
        context = ""
        project_id = body.project_id
        revision_id = None
        if body.mode == "edit" and body.revision_id:
            revision = _get_revision(root, body.revision_id)
            if not revision:
                raise HTTPException(404, "That version was not found.")
            if project_id and project_id != revision["project_id"]:
                raise HTTPException(422, "project_id does not match the selected revision.")
            project_id = revision["project_id"]
            revision_id = revision["id"]
            direction = json_load(_alternative_direction(root, revision["alternative_id"])) or {}
            project = _get_project(root, revision["project_id"]) or {}
            instructions = [item["instruction"] for item in _revision_lineage(root, revision)]
            context = enhance_tools.grounding(
                direction, revision["source_html"], instructions, brief=str(project.get("brief", ""))
            )
        elif project_id and not _get_project(root, project_id):
            raise HTTPException(404, "Project not found.")
        messages = enhance_tools.build_messages(body.mode, body.level, text, context)
        observer = _MeteredObserver(
            root,
            resolved,
            purpose="enhance",
            project_id=project_id,
            revision_id=revision_id,
        )
        return StreamingResponse(
            enhance_tools.stream(config, messages, attempt_observer=observer),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store"},
        )

    return app


app = create_app()
