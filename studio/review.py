from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import app as core
from . import profiles as profile_store
from . import telemetry
from .provider import ProviderError, settings as provider_settings
from .store import connect, json_dump, json_load, now

MAX_CRITERIA = 16
CRITERION_SOURCES = ("brief", "direction", "edit")
STATUSES = ("pass", "partial", "fail", "unclear")
DIMENSIONS = ("typography", "composition", "color", "detail", "motion", "polish")
VISION_ERROR = "Reviews need a model that accepts images. Turn on image input in Provider settings."

REVIEW_FORMAT = {
    "name": "visual_review",
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "criteria_added": {
                "type": "array",
                "maxItems": 8,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "text": {"type": "string", "maxLength": 200},
                        "source": {"type": "string", "enum": list(CRITERION_SOURCES)},
                    },
                    "required": ["text", "source"],
                },
            },
            "criteria_superseded": {
                "type": "array",
                "maxItems": 8,
                "items": {"type": "string", "maxLength": 200},
            },
            "verdicts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "criterion": {"type": "string"},
                        "status": {"type": "string", "enum": list(STATUSES)},
                        "evidence": {"type": "string", "maxLength": 700},
                        "area": {"type": "string", "maxLength": 80},
                    },
                    "required": ["criterion", "status", "evidence", "area"],
                },
            },
            "craft": {
                "type": "array",
                "minItems": 6,
                "maxItems": 6,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "dimension": {"type": "string", "enum": list(DIMENSIONS)},
                        "score": {"type": "integer", "minimum": 1, "maximum": 5},
                        "note": {"type": "string", "maxLength": 200},
                    },
                    "required": ["dimension", "score", "note"],
                },
            },
            "improvements": {
                "type": "array",
                "minItems": 0,
                "maxItems": 5,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {"type": "string", "maxLength": 80},
                        "change": {"type": "string", "maxLength": 400},
                        "impact": {"type": "string", "enum": ["high", "medium", "low"]},
                    },
                    "required": ["title", "change", "impact"],
                },
            },
            "summary": {"type": "string", "maxLength": 1200},
            "score": {"type": "number", "minimum": 0, "maximum": 10},
            "verdict": {"type": "string", "enum": ["ship", "improve", "broken"]},
        },
        "required": [
            "criteria_added", "criteria_superseded", "verdicts", "craft", "improvements", "summary", "score", "verdict"
        ],
    },
}

REVIEW_PROMPT = (
    "You are an independent, strict senior design reviewer with exceptional, genre-fluent taste. You did not "
    "build this prototype, and you have no fixed house style: judge this piece by the highest standards of its "
    "own world, genre, and medium — whether a serene editorial page, an exhilarating arcade game, a tactile "
    "3D physical object, a dense creative instrument, or a bold expressive artwork. "
    "Judge only what is visible in the attached screenshots plus the observed browser facts. "
    "Never trust claims made in the brief or the edit history about what exists. "
    "If there are no success criteria yet, write 4 to 8 checkable success criteria from the brief and the "
    "chosen direction. Every criterion MUST be verifiable from static desktop/narrow screenshots or a single "
    "visible interaction — never write criteria that require observing continuous 60fps animation or "
    "prefers-reduced-motion unless a capture shows them. Also add one criterion for each meaningful user edit "
    "instruction that no existing criterion already covers. If a later user edit explicitly supersedes or "
    "replaces an earlier criterion, list the exact superseded criterion text in criteria_superseded so criteria "
    "never contradict each other. Return only new criteria in criteria_added, each with source brief, direction "
    "or edit. "
    "Give a verdict for every active criterion (existing minus superseded, plus new), using the exact criterion "
    "text. Use pass, partial, fail or unclear, with concrete visual evidence and where on screen it appears. "
    "Rate craft for typography, composition, color, detail, motion and polish from 1 to 5. 5 means masterwork "
    "craft for this exact brief and genre. 3 means competent but generic. 1 means broken or careless. "
    "Judge: the swap test (if another project's name could replace this one and nothing breaks, it is generic), "
    "clear medium-appropriate hierarchy, intentionality and authenticity to the subject's world, and absence of "
    "unmotivated generic tells (such as cookie-cutter icon cards, filler stats, gratuitous glass, or stock "
    "gradient text) unless the brief genuinely earns them. "
    "For the motion dimension: NEVER penalize a prototype merely because static screenshots cannot prove "
    "continuous animation. When an interaction or pointer capture is attached, judge visible state response and "
    "staging; otherwise judge spatial readiness, interactive affordances, stillness, and visual poise. "
    "Rank improvements by visual impact (0 to 5 items; may be empty only when verdict is ship). Each is a "
    "scoped, concrete edit instruction that names visible parts. Use component names when you can tell which "
    "part you mean. "
    "Be strict and fair. Verdict ship only if every active criterion passes and craft averages at least 4. "
    "Verdict broken if the main subject is missing, blank, severely cropped, replaced by a fallback, or errors "
    "block use. Otherwise verdict improve. Score the whole result from 0 to 10. "
    "Write the summary in two to four complete sentences. "
    "Return only one JSON object with the keys criteria_added, criteria_superseded, verdicts, craft, "
    "improvements, summary, score and verdict."
)


class ReviewCaptureError(Exception):
    """A screenshot failure safe to show in the workbench."""


class CriterionInput(BaseModel):
    text: str = Field(min_length=1, max_length=200)
    source: str = Field(default="user", max_length=20)


class CriteriaInput(BaseModel):
    criteria: list[CriterionInput] = Field(max_length=MAX_CRITERIA)


class ImproveInput(BaseModel):
    review_id: str = Field(max_length=100)
    improvement_indexes: list[int] = Field(default_factory=list, max_length=5)
    criterion_ids: list[str] = Field(default_factory=list, max_length=MAX_CRITERIA)


def normalize(text: str) -> str:
    cleaned = (
        text.replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
    )
    return " ".join(cleaned.lower().split()).strip(" .")


def criterion_id(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()[:10]


def clean_criteria(items: list[dict], *, default_source: str = "user") -> list[dict]:
    cleaned, seen = [], set()
    for item in items:
        text = " ".join(str(item.get("text", "")).split())[:200]
        key = criterion_id(text) if text else ""
        if not text or key in seen:
            continue
        seen.add(key)
        entry = {"id": key, "text": text, "source": str(item.get("source") or default_source)[:20]}
        entry["origin_revision_id"] = item.get("origin_revision_id")
        cleaned.append(entry)
    return cleaned[:MAX_CRITERIA]


def load_criteria(root: Path, alternative_id: str) -> list[dict]:
    with connect(root) as db:
        row = db.execute(
            "SELECT criteria_json FROM alternative_criteria WHERE alternative_id = ?", (alternative_id,)
        ).fetchone()
    return json_load(row["criteria_json"]) if row else []


def save_criteria(root: Path, alternative_id: str, criteria: list[dict]) -> None:
    with connect(root, immediate=True) as db:
        db.execute(
            "INSERT INTO alternative_criteria(alternative_id, criteria_json, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(alternative_id) DO UPDATE SET criteria_json=excluded.criteria_json, "
            "updated_at=excluded.updated_at",
            (alternative_id, json_dump(criteria), now()),
        )



def merge_review_criteria(
    root: Path,
    alternative_id: str,
    existing: list[dict],
    reviewed: list[dict],
    superseded_ids: set[str] | None = None,
) -> None:
    """Add newly suggested criteria and retire superseded ones without clobbering concurrent user edits."""
    old_ids = {item["id"] for item in existing}
    retired = superseded_ids or set()
    additions = [item for item in reviewed if item["id"] not in old_ids]
    with connect(root, immediate=True) as db:
        row = db.execute(
            "SELECT criteria_json FROM alternative_criteria WHERE alternative_id = ?", (alternative_id,)
        ).fetchone()
        current = json_load(row["criteria_json"]) if row else []
        kept = [item for item in current if item.get("id") not in retired]
        merged = clean_criteria([*kept, *additions])
        db.execute(
            "INSERT INTO alternative_criteria(alternative_id, criteria_json, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(alternative_id) DO UPDATE SET criteria_json=excluded.criteria_json, "
            "updated_at=excluded.updated_at", (alternative_id, json_dump(merged), now()),
        )

def component_names(source: str) -> list[str]:
    names = re.findall(r'data-component\s*=\s*["\']([^"\']{1,80})["\']', source)
    return list(dict.fromkeys(names))[:40]


def _check_dicts(checks: dict) -> list[dict]:
    found = [checks]
    for key in ("visual", "interaction", "desktop", "narrow"):
        if isinstance(checks.get(key), dict):
            found.append(checks[key])
            if isinstance(checks[key].get("visual"), dict):
                found.append(checks[key]["visual"])
    return found


def checks_problems(checks: dict) -> list[str]:
    problems = []
    for item in _check_dicts(checks or {}):
        blank = item.get("blank_canvases", item.get("blank_canvas_count"))
        if blank if not isinstance(blank, list) else len(blank):
            problems.append("blank canvas")
        if item.get("fallback_text"):
            problems.append("fallback text")
    interaction = (checks or {}).get("interaction")
    if isinstance(interaction, dict) and (interaction.get("errors") or interaction.get("error_count")):
        problems.append("interaction errors")
    return list(dict.fromkeys(problems))


def checks_summary(checks: dict) -> dict:
    checks = checks or {}
    summary: dict[str, Any] = {"status": checks.get("status"), "errors": (checks.get("errors") or [])[:8]}
    summary.update(metrics_of(checks))
    return summary


def metrics_of(checks: dict) -> dict:
    checks = checks or {}
    metrics = {
        name: {"visual": checks[name]["visual"]}
        for name in ("desktop", "narrow")
        if isinstance(checks.get(name), dict) and isinstance(checks[name].get("visual"), dict)
    }
    if isinstance(checks.get("interaction"), dict):
        metrics["interaction"] = checks["interaction"]
    return metrics


def parse_review(raw: str, existing: list[dict], revision_id: str) -> dict:
    payload = next((o for o in core._json_objects(raw) if isinstance(o.get("verdicts"), list)), None)
    if payload is None:
        raise ProviderError("The reviewer did not return verdicts.", raw)
    superseded_keys = {
        normalize(item)
        for item in (payload.get("criteria_superseded") or [])
        if isinstance(item, str) and item.strip()
    }
    superseded_ids = {c["id"] for c in existing if normalize(c["text"]) in superseded_keys}
    active_existing = [c for c in existing if c["id"] not in superseded_ids]
    added = []
    for item in payload.get("criteria_added") or []:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            source = item.get("source") if item.get("source") in CRITERION_SOURCES else "brief"
            added.append({"text": item["text"], "source": source, "origin_revision_id": revision_id})
    criteria = clean_criteria([*active_existing, *added])
    verdicts = {}
    for item in payload["verdicts"]:
        if isinstance(item, dict) and isinstance(item.get("criterion"), str):
            verdicts[normalize(item["criterion"])] = item
    merged = []
    for criterion in criteria:
        item = verdicts.get(normalize(criterion["text"])) or {}
        status = item.get("status") if item.get("status") in STATUSES else "unclear"
        merged.append({
            **criterion,
            "status": status,
            "evidence": str(item.get("evidence") or "No evidence was given.")[:700],
            "area": str(item.get("area") or "")[:80],
        })
    craft = {}
    for item in payload.get("craft") or []:
        score = item.get("score") if isinstance(item, dict) else None
        if (item.get("dimension") in DIMENSIONS if isinstance(item, dict) else False) and isinstance(score, (int, float)) \
                and not isinstance(score, bool):
            craft[item["dimension"]] = {
                "dimension": item["dimension"],
                "score": max(1, min(5, round(score))),
                "note": str(item.get("note") or "")[:200],
            }
    if set(craft) != set(DIMENSIONS):
        raise ProviderError("The reviewer did not rate every craft dimension.", raw)
    improvements = []
    for item in payload.get("improvements") or []:
        if isinstance(item, dict) and isinstance(item.get("title"), str) and isinstance(item.get("change"), str) \
                and item["title"].strip() and item["change"].strip():
            impact = item.get("impact") if item.get("impact") in ("high", "medium", "low") else "medium"
            improvements.append({"title": item["title"].strip()[:80], "change": item["change"].strip()[:400], "impact": impact})
    score = payload.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        raise ProviderError("The reviewer did not give a score.", raw)
    if payload.get("verdict") not in ("ship", "improve", "broken"):
        raise ProviderError("The reviewer gave an invalid verdict.", raw)
    if not improvements and payload.get("verdict") != "ship":
        raise ProviderError("The reviewer gave no improvements.", raw)
    return {
        "criteria": criteria,
        "superseded_ids": superseded_ids,
        "verdicts": merged,
        "craft": [craft[name] for name in DIMENSIONS],
        "improvements": improvements[:5],
        "summary": str(payload.get("summary") or "")[:1200],
        "score": float(max(0, min(10, score))),
        "verdict": payload["verdict"],
    }


def apply_overrides(result: dict, checks: dict) -> list[dict]:
    adjusted = []

    def change(field: str, new: Any, reason: str) -> None:
        if result[field] != new:
            adjusted.append({"field": field, "from": result[field], "to": new, "reason": reason})
            result[field] = new

    if any(item["status"] == "fail" for item in result["verdicts"]):
        change("score", min(result["score"], 7.0), "A criterion failed.")
        if result["verdict"] == "ship":
            change("verdict", "improve", "A criterion failed.")
    problems = checks_problems(checks)
    if problems:
        reason = "The browser checks found: " + ", ".join(problems) + "."
        change("verdict", "broken", reason)
        change("score", min(result["score"], 4.0), reason)
    return adjusted


async def _capture(async_playwright, source: str, out_dir: Path) -> list[dict]:
    shots: list[dict] = []

    async def save(page, label: str) -> None:
        data = await page.screenshot(type="jpeg", quality=72)
        name = str(len(shots)) + ".jpg"
        (out_dir / name).write_bytes(data)
        shots.append({"label": label, "file": name})

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            for label, width, height in (("Desktop 1280x800", 1280, 800), ("Narrow 390x844", 390, 844)):
                context = await browser.new_context(viewport={"width": width, "height": height})

                async def block_network(route):
                    await route.abort()
                await context.route("**/*", block_network)
                page = await context.new_page()
                await page.set_content(source, wait_until="load", timeout=8000)
                await page.wait_for_timeout(1200)
                await save(page, label)
                if width == 1280:
                    clicked_one = False
                    buttons = page.locator("button:visible")
                    for index in range(min(await buttons.count(), 12)):
                        button = buttons.nth(index)
                        text = " ".join((await button.inner_text()).split())
                        if text and await button.is_enabled():
                            try:
                                try:
                                    await button.click(timeout=2000)
                                except Exception:
                                    await button.evaluate("element => element.click()")
                                await page.wait_for_timeout(700)
                                await save(page, 'After clicking "' + text[:60] + '"')
                                clicked_one = True
                            except Exception:
                                pass
                            break
                    # If no button was clicked, probe interactive pointer movement over a canvas or hero
                    if not clicked_one:
                        try:
                            canvas = page.locator("canvas:visible").first
                            box = await canvas.bounding_box() if await canvas.count() else None
                            if box and box["width"] > 40 and box["height"] > 40:
                                cx = box["x"] + box["width"] * 0.5
                                cy = box["y"] + box["height"] * 0.5
                                await page.mouse.move(cx, cy)
                                await page.mouse.down()
                                await page.mouse.move(cx + min(140, box["width"] * 0.25), cy - 30, steps=6)
                                await page.mouse.up()
                                await page.wait_for_timeout(500)
                                await save(page, "After pointer interaction on canvas")
                        except Exception:
                            pass
                await context.close()
        finally:
            try:
                await asyncio.wait_for(browser.close(), timeout=3)
            except Exception:
                pass
    return shots


async def capture_shots(source: str, out_dir: Path) -> list[dict]:
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise ReviewCaptureError("Screenshots unavailable: Playwright is not installed.") from exc
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        return await asyncio.wait_for(_capture(async_playwright, source, out_dir), timeout=60)
    except Exception as exc:
        raise ReviewCaptureError("Screenshots unavailable: " + str(exc)[:250]) from exc


def _data_url(media_type: str, data: bytes) -> dict:
    return {
        "type": "image_url",
        "image_url": {"url": "data:" + media_type + ";base64," + base64.b64encode(data).decode("ascii")},
    }


def build_messages(
    *, project: dict, direction: dict, lineage: list[dict], criteria: list[dict], checks: dict,
    components: list[str], reference: dict | None, shots: list[tuple[str, bytes]],
) -> list[dict]:
    edits = [
        "v" + str(index + 1) + ": " + item["instruction"]
        for index, item in enumerate(lineage) if item.get("instruction")
    ]
    chosen = {
        key: direction.get(key)
        for key in ("title", "thesis", "axis", "signature", "techniques", "palette", "type")
        if direction.get(key)
    }
    text = (
        "Brief: " + project["brief"] + "\n"
        + "Reference intent: " + (project.get("reference_intent") or "(none)") + "\n"
        + "Chosen direction: " + json.dumps(chosen, ensure_ascii=False) + "\n"
        + "Edit instructions in order:\n" + ("\n".join(edits) or "(none)") + "\n"
        + "Current success criteria: "
        + json.dumps([{"text": c["text"], "source": c["source"]} for c in criteria], ensure_ascii=False) + "\n"
        + "Observed browser checks: " + json.dumps(checks_summary(checks), ensure_ascii=False)[:4000] + "\n"
        + "Component names in the page: " + (", ".join(components) or "(none)") + "\n"
        + ("The first attached image is the project's reference image, not the prototype.\n" if reference else "")
        + "The remaining images are screenshots of the prototype, each labeled."
    )
    content: list[dict] = [{"type": "text", "text": text}]
    if reference:
        content += [{"type": "text", "text": "Reference image:"}, _data_url(reference["media_type"], reference["bytes"])]
    for label, data in shots:
        content += [{"type": "text", "text": label + ":"}, _data_url("image/jpeg", data)]
    return [{"role": "system", "content": REVIEW_PROMPT}, {"role": "user", "content": content}]


def _set_review(root: Path, review_id: str, **fields: Any) -> None:
    fields["updated_at"] = now()
    with connect(root, immediate=True) as db:
        db.execute(
            "UPDATE reviews SET " + ",".join(name + "=?" for name in fields) + " WHERE id=?",
            (*fields.values(), review_id),
        )


def _produced_by_improve(root: Path, revision: dict) -> bool:
    with connect(root) as db:
        row = db.execute("SELECT request_json FROM operations WHERE id=?", (revision["operation_id"],)).fetchone()
    return bool(row and (json_load(row["request_json"]) or {}).get("_improve_from_review"))


def _queue_refine(app: FastAPI, revision: dict, instruction: str, key: str, review_id: str) -> tuple[str, bool]:
    root: Path = app.state.data_dir
    request_data = {
        "parent_revision_id": revision["id"],
        "instruction": instruction,
        "targets": [],
        "_reference": core._reference_snapshot(revision),
        "screenshot": True,
        "_assets": core._refinement_assets(root, revision),
        "_improve_from_review": review_id,
    }
    fingerprint = core._fingerprint(revision["project_id"], "refine", request_data)
    with connect(root, immediate=True) as db:
        operation_id, duplicate = core._create_operation(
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
            db.execute("UPDATE alternatives SET status='generating' WHERE id=?", (revision["alternative_id"],))
    if not duplicate:
        core._launch(app, operation_id)
    return operation_id, duplicate


def compose_instruction(fixes: list[dict], improvements: list[dict]) -> str:
    fixes = [{"text": f["text"], "evidence": f["evidence"][:200]} for f in fixes]
    improvements = [{"title": i["title"], "change": i["change"][:300]} for i in improvements]

    def build() -> str:
        text = "Improve this version using an independent visual review."
        if fixes:
            text += "\nFix these checks:\n" + "\n".join(
                "- " + f["text"] + " (observed: " + f["evidence"] + ")" for f in fixes
            )
        if improvements:
            text += "\nApply these improvements:\n" + "\n".join(
                "- " + i["title"] + ": " + i["change"] for i in improvements
            )
        return text + "\nKeep everything else unchanged."

    text = build()
    while len(text) > core.MAX_INSTRUCTION_LENGTH and (len(fixes) > 1 or len(improvements) > 1):
        (fixes if len(fixes) >= len(improvements) else improvements).pop()
        text = build()
    return text[: core.MAX_INSTRUCTION_LENGTH]


def _default_picks(row: dict) -> tuple[list[dict], list[dict]]:
    fixes = [c for c in json_load(row["criteria_json"]) if c["status"] in ("fail", "partial")]
    improvements = json_load(row["improvements_json"])
    picked = [i for i in improvements if i["impact"] == "high"] or improvements[:1]
    return fixes, picked


async def _run_review(app: FastAPI, review_id: str, auto: bool) -> None:
    root: Path = app.state.data_dir
    error = None
    try:
        with connect(root) as db:
            row = db.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        revision = core._get_revision(root, row["revision_id"]) if row else None
        if not revision:
            return
        resolved = profile_store.resolve_role(root, "review")
        legacy_config = provider_settings(root)
        review_config = resolved.settings
        _set_review(root, review_id, status="running", model=review_config.model)
        if not (review_config.vision_supported or (resolved.profile_id is None and legacy_config.review_model)):
            raise ValueError(VISION_ERROR)
        if not review_config.ready:
            raise ProviderError("No provider is configured.")
        project = core._get_project(root, revision["project_id"])
        if not project:
            raise RuntimeError("The saved project could not be found.")
        project = core._with_reference_snapshot(project, core._reference_snapshot(revision))
        out_dir = root / "reviews" / review_id
        shots = await capture_shots(core._export_document(root, revision), out_dir)
        _set_review(root, review_id, shots_json=json_dump(shots))
        direction = json_load(core._alternative_direction(root, revision["alternative_id"])) or {}
        existing = load_criteria(root, revision["alternative_id"])
        checks = json_load(revision["checks_json"]) or {}
        messages = build_messages(
            project=project,
            direction=direction,
            lineage=core._revision_lineage(root, revision),
            criteria=existing,
            checks=checks,
            components=component_names(revision["source_html"]),
            reference=core._reference_data(root, project),
            shots=[(shot["label"], (out_dir / shot["file"]).read_bytes()) for shot in shots],
        )
        response = await core._call_metered_chat(
            root,
            resolved,
            messages,
            purpose="review",
            project_id=revision["project_id"],
            revision_id=revision["id"],
            review_id=review_id,
            max_tokens=min(review_config.code_max_tokens, 16000),
            json_schema=REVIEW_FORMAT,
            on_delta=lambda _text, reasoning=False: None,
        )
        result = parse_review(response["content"], existing, revision["id"])
        adjusted = apply_overrides(result, checks)
        merge_review_criteria(
            root,
            revision["alternative_id"],
            existing,
            result["criteria"],
            result.get("superseded_ids"),
        )
        improve_id = None
        if auto and legacy_config.auto_improve and result["verdict"] in ("improve", "broken") \
                and not _produced_by_improve(root, revision):
            fixes = [c for c in result["verdicts"] if c["status"] in ("fail", "partial")]
            picked = [i for i in result["improvements"] if i["impact"] == "high"] or result["improvements"][:1]
            try:
                improve_id, _ = _queue_refine(
                    app, revision, compose_instruction(fixes, picked), "review-improve-" + review_id, review_id
                )
            except HTTPException:
                improve_id = None
        _set_review(
            root, review_id,
            status="ready",
            error=None,
            model=review_config.model,
            score=result["score"],
            verdict=result["verdict"],
            summary=result["summary"],
            criteria_json=json_dump(result["verdicts"]),
            craft_json=json_dump(result["craft"]),
            improvements_json=json_dump(result["improvements"]),
            metrics_json=json_dump(metrics_of(checks)),
            adjusted_json=json_dump(adjusted),
            auto_improve_operation_id=improve_id,
        )
        return
    except asyncio.CancelledError:
        raise
    except telemetry.BudgetExceededError as exc:
        _set_review(root, review_id, status="failed", error=exc.detail[:600], error_code=exc.code)
        return
    except Exception as exc:
        known = (ProviderError, ValueError, ReviewCaptureError)
        error = (str(exc) if isinstance(exc, known) else "The review failed unexpectedly.")[:600]
    _set_review(root, review_id, status="failed", error=error)


def launch_review(app: FastAPI, revision_id: str, *, auto: bool) -> str:
    root: Path = app.state.data_dir
    review_id = str(uuid.uuid4())
    stamp = now()
    with connect(root, immediate=True) as db:
        revision = db.execute("SELECT alternative_id FROM revisions WHERE id=?", (revision_id,)).fetchone()
        if revision is None:
            raise HTTPException(404, "Revision not found.")
        active = db.execute(
            "SELECT id FROM reviews WHERE revision_id=? AND status IN ('pending','running')", (revision_id,),
        ).fetchone()
        if active:
            if auto:
                return active["id"]
            raise HTTPException(409, "A review is already in progress for this version.")
        db.execute(
            "INSERT INTO reviews(id, revision_id, alternative_id, status, created_at, updated_at) "
            "VALUES(?,?,?,'pending',?,?)",
            (review_id, revision_id, revision["alternative_id"], stamp, stamp),
        )
    task = asyncio.create_task(_run_review(app, review_id, auto))
    app.state.tasks.add(task)
    task.add_done_callback(app.state.tasks.discard)
    return review_id


def launch_after_publish(app: FastAPI, revision_id: str) -> None:
    root = app.state.data_dir
    legacy = provider_settings(root)
    resolved = profile_store.resolve_role(root, "review")
    if legacy.review_enabled and (resolved.settings.vision_supported or (resolved.profile_id is None and legacy.review_model)):
        launch_review(app, revision_id, auto=True)


def _review_public(row, root: Path | None = None) -> dict:
    payload = {
        "id": row["id"],
        "status": row["status"],
        "error": row["error"],
        "error_code": row["error_code"],
        "model": row["model"],
        "score": row["score"],
        "verdict": row["verdict"],
        "summary": row["summary"],
        "criteria": json_load(row["criteria_json"]) or [],
        "craft": json_load(row["craft_json"]) or [],
        "improvements": [
            {"index": index, **item} for index, item in enumerate(json_load(row["improvements_json"]) or [])
        ],
        "metrics": json_load(row["metrics_json"]) or {},
        "shots": [
            {"label": shot["label"], "url": "/api/reviews/" + row["id"] + "/shots/" + str(index)}
            for index, shot in enumerate(json_load(row["shots_json"]) or [])
        ],
        "adjusted": json_load(row["adjusted_json"]) or [],
        "auto_improve_operation_id": row["auto_improve_operation_id"],
        "created_at": row["created_at"],
    }
    if root is not None:
        summary = telemetry.summarize_usage(root, review_id=row["id"])["total"]
        payload["usage"] = summary if summary["attempts"] > 0 else None
    return payload


def register_routes(app: FastAPI) -> None:
    @app.post("/api/revisions/{revision_id}/review", status_code=202)
    async def start_review(revision_id: str, request: Request):
        return {"review_id": launch_review(request.app, revision_id, auto=False)}

    @app.get("/api/revisions/{revision_id}/review")
    async def get_review(revision_id: str, request: Request):
        with connect(request.app.state.data_dir) as db:
            row = db.execute(
                "SELECT * FROM reviews WHERE revision_id=? ORDER BY created_at DESC LIMIT 1", (revision_id,)
            ).fetchone()
        if not row:
            raise HTTPException(404, "No review for this version.")
        return _review_public(row, request.app.state.data_dir)

    @app.get("/api/reviews/{review_id}/shots/{index}")
    async def get_review_shot(review_id: str, index: int, request: Request):
        root = request.app.state.data_dir
        with connect(root) as db:
            row = db.execute("SELECT shots_json FROM reviews WHERE id=?", (review_id,)).fetchone()
        shots = json_load(row["shots_json"]) if row else None
        if not shots or not 0 <= index < len(shots):
            raise HTTPException(404, "Screenshot not found.")
        folder = (root / "reviews" / review_id).resolve()
        path = (folder / shots[index]["file"]).resolve()
        if not path.is_relative_to(folder) or not path.is_file():
            raise HTTPException(404, "Screenshot not found.")
        return FileResponse(path, media_type="image/png" if path.suffix == ".png" else "image/jpeg")

    @app.get("/api/alternatives/{alternative_id}/criteria")
    async def get_criteria(alternative_id: str, request: Request):
        return {"criteria": _criteria_public(load_criteria(request.app.state.data_dir, alternative_id))}

    @app.put("/api/alternatives/{alternative_id}/criteria")
    async def put_criteria(alternative_id: str, body: CriteriaInput, request: Request):
        root = request.app.state.data_dir
        if core._alternative_direction(root, alternative_id) is None:
            raise HTTPException(404, "Alternative not found.")
        origins = {c["id"]: c.get("origin_revision_id") for c in load_criteria(root, alternative_id)}
        cleaned = clean_criteria([item.model_dump() for item in body.criteria])
        for item in cleaned:
            item["origin_revision_id"] = origins.get(item["id"])
        save_criteria(root, alternative_id, cleaned)
        return {"criteria": _criteria_public(cleaned)}

    @app.post("/api/revisions/{revision_id}/improve", status_code=202)
    async def improve_revision(
        revision_id: str,
        body: ImproveInput,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        root = request.app.state.data_dir
        revision = core._get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        with connect(root) as db:
            row = db.execute(
                "SELECT * FROM reviews WHERE id=? AND revision_id=?", (body.review_id, revision_id)
            ).fetchone()
        if not row:
            raise HTTPException(404, "Review not found.")
        if row["status"] != "ready":
            raise HTTPException(409, "The review is not ready.")
        key = core._validate_idempotency_key(idempotency_key)
        criteria = json_load(row["criteria_json"]) or []
        improvements = json_load(row["improvements_json"]) or []
        if body.improvement_indexes or body.criterion_ids:
            if any(not 0 <= index < len(improvements) for index in body.improvement_indexes):
                raise HTTPException(422, "Unknown improvement index.")
            known = {c["id"] for c in criteria}
            if any(item not in known for item in body.criterion_ids):
                raise HTTPException(422, "Unknown criterion id.")
            fixes = [c for c in criteria if c["id"] in body.criterion_ids]
            picked = [improvements[index] for index in sorted(set(body.improvement_indexes))]
        else:
            fixes, picked = _default_picks(dict(row))
        operation_id, duplicate = _queue_refine(
            request.app, revision, compose_instruction(fixes, picked), key, body.review_id
        )
        return {"operation_id": operation_id, "status": "existing" if duplicate else "queued"}


def _criteria_public(criteria: list[dict]) -> list[dict]:
    return [{"id": c["id"], "text": c["text"], "source": c["source"]} for c in criteria]
