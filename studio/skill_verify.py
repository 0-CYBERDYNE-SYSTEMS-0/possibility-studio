"""Automated skill verification loop: test an exported SKILL.md on a fresh brief."""
from __future__ import annotations

import asyncio
import re
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import app as core
from . import profiles as profile_store
from . import telemetry
from .artifact import PREVIEW_CSP, validate_html
from .provider import ProviderError
from .store import connect, json_dump, json_load, now

SYNTHETIC_BRIEFS = (
    "An interactive heirloom botanical seed catalog for alpine growers, with season filters, germination timelines, and an interactive planting-depth calculator.",
    "A modular analog synthesizer patch library where musicians browse oscillator routings, filter presets by mood, and inspect live patch cable mappings.",
    "A coastal ferry and tide timetable for an island archipelago, showing live departure countdowns, harbor weather bands, and interactive route switching.",
    "A Japanese timber joinery reference guide with sortable structural joints, tension/load comparisons, and step-by-step assembly toggles.",
)


class VerifySkillInput(BaseModel):
    brief: str = Field(default="", max_length=2000)
    run_review: bool = False


def _choose_synthetic_brief(project_brief: str) -> str:
    source_words = set(re.findall(r"[a-z]{4,}", (project_brief or "").lower()))
    best = SYNTHETIC_BRIEFS[0]
    best_overlap = 10**9
    for candidate in SYNTHETIC_BRIEFS:
        words = set(re.findall(r"[a-z]{4,}", candidate.lower()))
        overlap = len(source_words & words)
        if overlap < best_overlap:
            best_overlap = overlap
            best = candidate
    return best


def _public_verification(row) -> dict[str, Any]:
    has_preview = bool(row["source_html"])
    return {
        "id": row["id"],
        "skill_id": row["skill_id"],
        "project_id": row["project_id"],
        "status": row["status"],
        "brief": row["brief"],
        "summary": row["summary"] or "",
        "checks": json_load(row["checks_json"]),
        "review": json_load(row["review_json"]),
        "error": row["error"],
        "model": row["model"],
        "preview_url": f"/api/skill-verifications/{row['id']}/preview" if has_preview else None,
        "has_preview": has_preview,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _evaluate_checks(checks: dict[str, Any]) -> tuple[bool, str]:
    status = str(checks.get("status") or "")
    errors = checks.get("errors") if isinstance(checks.get("errors"), list) else []
    issues: list[str] = []
    if status == "failed":
        issues.append("browser check failed")
    if errors:
        issues.append(f"{len(errors)} runtime error(s)")
    for view in ("desktop", "narrow"):
        obs = checks.get(view) or {}
        if obs.get("horizontal_overflow"):
            issues.append(f"{view} horizontal overflow")
        visual = obs.get("visual") or {}
        if visual.get("blank_canvases"):
            issues.append(f"{view} blank canvas")
        if visual.get("fallback_text"):
            issues.append(f"{view} fallback placeholder text")
    interaction = checks.get("interaction") or {}
    if interaction.get("errors"):
        issues.append(f"{len(interaction['errors'])} interaction error(s)")
    if issues:
        return False, "Skill verification found issues: " + ", ".join(issues) + "."
    if status == "passed":
        return True, "Skill produced a valid standalone prototype that passed desktop and mobile checks."
    return True, "Skill produced a valid standalone prototype (headless browser checks unavailable or skipped)."


async def run_skill_verification(app: FastAPI, verification_id: str, *, run_review: bool = False) -> None:
    root: Path = app.state.data_dir
    try:
        with connect(root, immediate=True) as db:
            row = db.execute("SELECT * FROM skill_verifications WHERE id=?", (verification_id,)).fetchone()
            if not row or row["status"] != "pending":
                return
            skill = db.execute("SELECT * FROM skills WHERE id=?", (row["skill_id"],)).fetchone()
            if not skill:
                raise RuntimeError("Saved skill was not found.")
            resolved = profile_store.resolve_role(root, "main")
            config = resolved.settings
            if not config.ready:
                raise ProviderError("Configure a provider and model in Settings before testing a skill.")
            db.execute(
                "UPDATE skill_verifications SET status='running', model=?, updated_at=? WHERE id=?",
                (config.model, now(), verification_id),
            )
            skill_md = skill["skill_md"]
            files = json_load(skill["files_json"]) or {}
            tokens_md = ""
            tokens_entry = files.get("references/tokens.md")
            if isinstance(tokens_entry, dict) and tokens_entry.get("kind") == "text":
                tokens_md = str(tokens_entry.get("text") or "")
            brief = row["brief"]
            project_id = row["project_id"]

        system_prompt = (
            "You are running a skill verification build for Possibility Studio. "
            "Follow the supplied SKILL.md and design tokens faithfully to build one complete, "
            "standalone HTML prototype for the fresh test brief below. "
            "Use no network fetches, external scripts, external CSS, <form>, <iframe>, inline event handlers, "
            "or navigation APIs. Populate authentic domain content for the test brief (do not reuse the original project's topic). "
            "Return only one strict JSON object with `html` (the full HTML document), `requirements` "
            "(array of {request, status, detail}), and `assumptions` (array of strings). Do not use Markdown fences."
        )
        user_prompt = (
            "Fresh test brief:\n" + brief + "\n\n"
            + "SKILL.md:\n" + skill_md[:18_000] + "\n"
            + (("\nDesign tokens (references/tokens.md):\n" + tokens_md[:6000] + "\n") if tokens_md else "")
        )
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        async with app.state.generation_lock:
            response = await core._call_metered_chat(
                root,
                resolved,
                messages,
                purpose="skill_verify",
                project_id=project_id,
                max_tokens=config.code_max_tokens,
                json_schema=core.ARTIFACT_FORMAT,
            )

        parsed = core._parse_artifact_report(response["content"])
        try:
            cleaned = validate_html(parsed["html"], allowed_asset_ids=set())
        except ValueError as exc:
            with connect(root, immediate=True) as db:
                db.execute(
                    "UPDATE skill_verifications SET status='failed', summary=?, error=?, updated_at=? WHERE id=?",
                    (
                        f"Generated prototype failed HTML validation: {exc}",
                        str(exc)[:600],
                        now(),
                        verification_id,
                    ),
                )
            return

        checks = await core.browser_check(cleaned)
        passed, summary = _evaluate_checks(checks)
        review_payload = None
        if run_review:
            review_payload = {"requested": True, "status": "skipped", "note": "Visual review optional in verify pass."}

        with connect(root, immediate=True) as db:
            db.execute(
                """UPDATE skill_verifications
                   SET status=?, source_html=?, checks_json=?, review_json=?, summary=?, error=NULL, updated_at=?
                   WHERE id=?""",
                (
                    "passed" if passed else "failed",
                    cleaned,
                    json_dump(checks),
                    json_dump(review_payload) if review_payload is not None else None,
                    summary[:600],
                    now(),
                    verification_id,
                ),
            )
    except (ProviderError, telemetry.BudgetExceededError, ValueError, RuntimeError) as exc:
        with connect(root, immediate=True) as db:
            db.execute(
                "UPDATE skill_verifications SET status='error', error=?, updated_at=? WHERE id=?",
                (str(exc)[:600], now(), verification_id),
            )
    except Exception:
        with connect(root, immediate=True) as db:
            db.execute(
                "UPDATE skill_verifications SET status='error', error=?, updated_at=? WHERE id=?",
                ("Skill verification failed unexpectedly.", now(), verification_id),
            )


def register_routes(app: FastAPI) -> None:
    @app.post("/api/skills/{skill_id}/verify", status_code=202)
    async def verify_skill(skill_id: str, body: VerifySkillInput, request: Request):
        root: Path = request.app.state.data_dir
        verification_id = str(uuid.uuid4())
        stamp = now()
        with connect(root, immediate=True) as db:
            skill = db.execute("SELECT id, project_id FROM skills WHERE id=?", (skill_id,)).fetchone()
            if not skill:
                raise HTTPException(404, "Skill not found.")
            active = db.execute(
                "SELECT id FROM skill_verifications WHERE skill_id=? AND status IN ('pending', 'running') LIMIT 1",
                (skill_id,),
            ).fetchone()
            if active:
                raise HTTPException(409, "A verification run is already in progress for this skill.")
            project = db.execute("SELECT brief FROM projects WHERE id=?", (skill["project_id"],)).fetchone()
            brief = body.brief.strip() or _choose_synthetic_brief(project["brief"] if project else "")
            db.execute(
                """INSERT INTO skill_verifications(
                       id, skill_id, project_id, status, brief, created_at, updated_at
                   ) VALUES(?,?,?,'pending',?,?,?)""",
                (verification_id, skill_id, skill["project_id"], brief, stamp, stamp),
            )
        task = asyncio.create_task(run_skill_verification(request.app, verification_id, run_review=body.run_review))
        request.app.state.tasks.add(task)
        task.add_done_callback(request.app.state.tasks.discard)
        return {
            "verification_id": verification_id,
            "skill_id": skill_id,
            "status": "pending",
            "brief": brief,
        }

    @app.get("/api/skills/{skill_id}/verifications")
    async def list_skill_verifications(skill_id: str, request: Request):
        root: Path = request.app.state.data_dir
        with connect(root) as db:
            if not db.execute("SELECT 1 FROM skills WHERE id=?", (skill_id,)).fetchone():
                raise HTTPException(404, "Skill not found.")
            rows = db.execute(
                """SELECT * FROM skill_verifications
                   WHERE skill_id=? ORDER BY created_at DESC, id DESC LIMIT 10""",
                (skill_id,),
            ).fetchall()
        return {"verifications": [_public_verification(row) for row in rows]}

    @app.get("/api/skill-verifications/{verification_id}")
    async def get_skill_verification(verification_id: str, request: Request):
        with connect(request.app.state.data_dir) as db:
            row = db.execute(
                "SELECT * FROM skill_verifications WHERE id=?",
                (verification_id,),
            ).fetchone()
        if not row:
            raise HTTPException(404, "Skill verification not found.")
        return _public_verification(row)

    @app.get("/api/skill-verifications/{verification_id}/preview")
    async def preview_skill_verification(verification_id: str, request: Request):
        with connect(request.app.state.data_dir) as db:
            row = db.execute(
                "SELECT source_html FROM skill_verifications WHERE id=?",
                (verification_id,),
            ).fetchone()
        if not row or not row["source_html"]:
            raise HTTPException(404, "Verification preview is not available.")
        return HTMLResponse(
            row["source_html"],
            headers={
                "Content-Security-Policy": PREVIEW_CSP,
                "Cache-Control": "no-store",
            },
        )
