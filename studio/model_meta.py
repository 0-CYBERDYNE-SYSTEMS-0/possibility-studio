"""Adaptive model meta-settings recommendations and learned per-model compatibility memory."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Query, Request

from .store import connect, now

DEFAULT_REASONING_CAP = 8000
MAX_REASONING_CAP = 12000
MIN_REASONING_CAP = 2000
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})

# Small, maintainable family heuristics (order matters: more specific first).
_FAMILY_RULES: tuple[tuple[str, re.Pattern[str], dict[str, Any]], ...] = (
    (
        "deepseek-flash",
        re.compile(r"(?:^|[/:_-])deepseek(?:[/:_-].*)?flash", re.I),
        {
            "code_max_tokens": 32000,
            "reasoning_effort": "none",
            "reasoning_cap_tokens": 6000,
            "vision_supported": False,
            "request_timeout": 300,
            "reasoning_wire_style": "deepseek",
            "prefer_json_schema": True,
            "summary_prefix": "DeepSeek Flash",
        },
    ),
    (
        "deepseek-reasoner",
        re.compile(r"(?:^|[/:_-])deepseek(?:[/:_-].*)?(?:r1|reasoner)", re.I),
        {
            "code_max_tokens": 32000,
            "reasoning_effort": "low",
            "reasoning_cap_tokens": 8000,
            "vision_supported": False,
            "request_timeout": 360,
            "reasoning_wire_style": "deepseek",
            "prefer_json_schema": True,
            "summary_prefix": "DeepSeek Reasoner",
        },
    ),
    (
        "deepseek",
        re.compile(r"(?:^|[/:_-])deepseek", re.I),
        {
            "code_max_tokens": 32000,
            "reasoning_effort": "low",
            "reasoning_cap_tokens": 6000,
            "vision_supported": False,
            "request_timeout": 300,
            "reasoning_wire_style": "deepseek",
            "prefer_json_schema": True,
            "summary_prefix": "DeepSeek",
        },
    ),
    (
        "glm",
        re.compile(r"(?:^|[/:_-])glm(?:[-_.]?[45])", re.I),
        {
            "code_max_tokens": 32000,
            "reasoning_effort": "low",
            "reasoning_cap_tokens": 6000,
            "vision_supported": False,
            "request_timeout": 300,
            "reasoning_wire_style": "thinking_dict",
            "prefer_json_schema": True,
            "summary_prefix": "GLM",
        },
    ),
    (
        "kimi",
        re.compile(r"(?:^|[/:_-])(?:kimi|moonshot)", re.I),
        {
            "code_max_tokens": 32000,
            "reasoning_effort": "low",
            "reasoning_cap_tokens": 6000,
            "vision_supported": False,
            "request_timeout": 300,
            "reasoning_wire_style": "openai",
            "prefer_json_schema": True,
            "summary_prefix": "Kimi",
        },
    ),
    (
        "hy",
        re.compile(r"(?:^|[/:_-])(?:hy[2345]|hunyuan)", re.I),
        {
            "code_max_tokens": 32000,
            "reasoning_effort": "low",
            "reasoning_cap_tokens": 6000,
            "vision_supported": False,
            "request_timeout": 300,
            "reasoning_wire_style": "enable_thinking",
            "prefer_json_schema": True,
            "summary_prefix": "Hunyuan",
        },
    ),
    (
        "qwen",
        re.compile(r"(?:^|[/:_-])(?:qwen|qwq)", re.I),
        {
            "code_max_tokens": 32000,
            "reasoning_effort": "low",
            "reasoning_cap_tokens": 6000,
            "vision_supported": False,
            "request_timeout": 300,
            "reasoning_wire_style": "enable_thinking",
            "prefer_json_schema": True,
            "summary_prefix": "Qwen",
        },
    ),
    (
        "gemini-flash",
        re.compile(r"(?:^|[/:_-])gemini.*flash", re.I),
        {
            "code_max_tokens": 32000,
            "reasoning_effort": "none",
            "reasoning_cap_tokens": 6000,
            "vision_supported": True,
            "request_timeout": 240,
            "reasoning_wire_style": "openai",
            "prefer_json_schema": True,
            "summary_prefix": "Gemini Flash",
        },
    ),
    (
        "gemini",
        re.compile(r"(?:^|[/:_-])gemini", re.I),
        {
            "code_max_tokens": 32000,
            "reasoning_effort": "low",
            "reasoning_cap_tokens": 8000,
            "vision_supported": True,
            "request_timeout": 300,
            "reasoning_wire_style": "openai",
            "prefer_json_schema": True,
            "summary_prefix": "Gemini",
        },
    ),
    (
        "claude",
        re.compile(r"(?:^|[/:_-])claude", re.I),
        {
            "code_max_tokens": 32000,
            "reasoning_effort": "low",
            "reasoning_cap_tokens": 8000,
            "vision_supported": True,
            "request_timeout": 300,
            "reasoning_wire_style": "thinking_dict",
            "prefer_json_schema": True,
            "summary_prefix": "Claude",
        },
    ),
    (
        "openai-reasoning",
        re.compile(r"(?:^|[/:_-])(?:gpt-5|o1|o3|o4)", re.I),
        {
            "code_max_tokens": 32000,
            "reasoning_effort": "low",
            "reasoning_cap_tokens": 8000,
            "vision_supported": True,
            "request_timeout": 300,
            "reasoning_wire_style": "openai",
            "prefer_json_schema": True,
            "summary_prefix": "OpenAI",
        },
    ),
    (
        "openai",
        re.compile(r"(?:^|[/:_-])gpt-4", re.I),
        {
            "code_max_tokens": 16000,
            "reasoning_effort": "",
            "reasoning_cap_tokens": 6000,
            "vision_supported": True,
            "request_timeout": 240,
            "reasoning_wire_style": "openai",
            "prefer_json_schema": True,
            "summary_prefix": "GPT-4",
        },
    ),
    (
        "fast-general",
        re.compile(r"(?:^|[/:_-])(?:grok|mistral|codestral|llama|mimo|minimax|longcat)", re.I),
        {
            "code_max_tokens": 24000,
            "reasoning_effort": "low",
            "reasoning_cap_tokens": 6000,
            "vision_supported": False,
            "request_timeout": 240,
            "reasoning_wire_style": "openai",
            "prefer_json_schema": True,
            "summary_prefix": "Fast model",
        },
    ),
)


def _is_local_url(provider_url: str) -> bool:
    try:
        host = (urlsplit(provider_url).hostname or "").lower()
    except ValueError:
        return False
    return host in LOCAL_HOSTS


def _is_openrouter_url(provider_url: str) -> bool:
    try:
        host = (urlsplit(provider_url).hostname or "").lower()
    except ValueError:
        return False
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def _effort_label(effort: str) -> str:
    return {
        "": "Default",
        "none": "Off",
        "low": "Low",
        "medium": "Medium",
        "high": "High",
        "max": "Max",
    }.get(effort, effort or "Default")


def load_compat(root: Path | None, provider_url: str, model: str) -> dict[str, Any] | None:
    if root is None or not provider_url.strip() or not model.strip():
        return None
    try:
        with connect(root) as db:
            row = db.execute(
                "SELECT * FROM model_compat WHERE provider_url=? AND model=?",
                (provider_url.strip(), model.strip()),
            ).fetchone()
    except Exception:
        return None
    if not row:
        return None
    return {
        "drop_json_schema": bool(row["drop_json_schema"]),
        "reasoning_effort_override": str(row["reasoning_effort_override"] or ""),
        "reasoning_wire_style": str(row["reasoning_wire_style"] or ""),
        "max_tokens_cap": int(row["max_tokens_cap"]) if row["max_tokens_cap"] is not None else None,
        "reasoning_cap_tokens": (
            int(row["reasoning_cap_tokens"]) if row["reasoning_cap_tokens"] is not None else None
        ),
        "last_reason": str(row["last_reason"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def save_compat(
    root: Path | None,
    provider_url: str,
    model: str,
    *,
    drop_json_schema: bool | None = None,
    reasoning_effort_override: str | None = None,
    reasoning_wire_style: str | None = None,
    max_tokens_cap: int | None = None,
    reasoning_cap_tokens: int | None = None,
    last_reason: str = "",
) -> dict[str, Any] | None:
    if root is None or not provider_url.strip() or not model.strip():
        return None
    existing = load_compat(root, provider_url, model) or {}
    merged_drop = existing.get("drop_json_schema", False) if drop_json_schema is None else bool(drop_json_schema)
    merged_effort = (
        existing.get("reasoning_effort_override", "")
        if reasoning_effort_override is None
        else str(reasoning_effort_override)
    )
    merged_wire = (
        existing.get("reasoning_wire_style", "")
        if reasoning_wire_style is None
        else str(reasoning_wire_style)
    )
    merged_max_cap = existing.get("max_tokens_cap") if max_tokens_cap is None else max(2000, min(128000, int(max_tokens_cap)))
    merged_rcap = (
        existing.get("reasoning_cap_tokens")
        if reasoning_cap_tokens is None
        else max(MIN_REASONING_CAP, min(MAX_REASONING_CAP, int(reasoning_cap_tokens)))
    )
    reason_text = (last_reason or existing.get("last_reason") or "").strip()[:240]
    stamp = now()
    with connect(root, immediate=True) as db:
        db.execute(
            """INSERT INTO model_compat(
                   provider_url, model, drop_json_schema, reasoning_effort_override,
                   reasoning_wire_style, max_tokens_cap, reasoning_cap_tokens, last_reason, updated_at
               ) VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(provider_url, model) DO UPDATE SET
                   drop_json_schema=excluded.drop_json_schema,
                   reasoning_effort_override=excluded.reasoning_effort_override,
                   reasoning_wire_style=excluded.reasoning_wire_style,
                   max_tokens_cap=excluded.max_tokens_cap,
                   reasoning_cap_tokens=excluded.reasoning_cap_tokens,
                   last_reason=excluded.last_reason,
                   updated_at=excluded.updated_at""",
            (
                provider_url.strip(),
                model.strip(),
                1 if merged_drop else 0,
                merged_effort,
                merged_wire,
                merged_max_cap,
                merged_rcap,
                reason_text,
                stamp,
            ),
        )
    return load_compat(root, provider_url, model)


def clear_compat(root: Path, provider_url: str, model: str) -> bool:
    with connect(root, immediate=True) as db:
        cursor = db.execute(
            "DELETE FROM model_compat WHERE provider_url=? AND model=?",
            (provider_url.strip(), model.strip()),
        )
        return cursor.rowcount > 0


def recommend_model_settings(
    provider_url: str,
    model: str,
    *,
    model_info: dict[str, Any] | None = None,
    compat: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute safe, optimal meta-settings for any (provider_url, model) pair."""
    url = (provider_url or "").strip()
    model_id = (model or "").strip()

    family = "general"
    rec: dict[str, Any] = {
        "code_max_tokens": 24000,
        "reasoning_effort": "low",
        "reasoning_cap_tokens": 6000,
        "vision_supported": False,
        "request_timeout": 300,
        "reasoning_wire_style": "openai",
        "prefer_json_schema": True,
        "summary_prefix": "Recommended",
    }

    if _is_local_url(url):
        family = "local"
        rec.update({
            "code_max_tokens": 16000,
            "reasoning_effort": "none",
            "reasoning_cap_tokens": 4000,
            "request_timeout": 600,
            "reasoning_wire_style": "enable_thinking",
            "summary_prefix": "Local model",
        })

    for rule_family, pattern, values in _FAMILY_RULES:
        if model_id and pattern.search(model_id):
            family = rule_family
            rec.update(values)
            if _is_local_url(url):
                rec["code_max_tokens"] = min(rec["code_max_tokens"], 24000)
                rec["request_timeout"] = max(rec["request_timeout"], 480)
            break

    if _is_openrouter_url(url):
        rec["reasoning_wire_style"] = "openrouter"

    # Intersect with live /models capability metadata when present
    if isinstance(model_info, dict):
        if model_info.get("vision") is True:
            rec["vision_supported"] = True
        max_out = model_info.get("max_output_tokens")
        if isinstance(max_out, int) and max_out >= 2000:
            clamped = max(2000, min(128000, max_out))
            rec["code_max_tokens"] = min(rec["code_max_tokens"], clamped)
            if max_out >= 16000 and rec["code_max_tokens"] < 16000:
                rec["code_max_tokens"] = min(24000, clamped)
        supported_params = model_info.get("supported_parameters")
        if isinstance(supported_params, list) and supported_params:
            param_set = {str(p).lower() for p in supported_params}
            if not (param_set & {"reasoning", "reasoning_effort", "include_reasoning", "thinking"}):
                rec["reasoning_effort"] = ""
            if "structured_outputs" not in param_set and "response_format" not in param_set:
                rec["prefer_json_schema"] = False

    learned = False
    learned_reason = ""
    drop_json_schema = not bool(rec.get("prefer_json_schema", True))
    wire_style = str(rec["reasoning_wire_style"])

    if isinstance(compat, dict) and compat:
        learned = True
        learned_reason = str(compat.get("last_reason") or "")
        if compat.get("drop_json_schema"):
            drop_json_schema = True
        if compat.get("reasoning_effort_override"):
            rec["reasoning_effort"] = str(compat["reasoning_effort_override"])
        if compat.get("reasoning_wire_style"):
            wire_style = str(compat["reasoning_wire_style"])
        if isinstance(compat.get("max_tokens_cap"), int) and compat["max_tokens_cap"] >= 2000:
            rec["code_max_tokens"] = min(rec["code_max_tokens"], compat["max_tokens_cap"])
        if isinstance(compat.get("reasoning_cap_tokens"), int):
            rec["reasoning_cap_tokens"] = max(
                MIN_REASONING_CAP,
                min(MAX_REASONING_CAP, compat["reasoning_cap_tokens"]),
            )

    code_tokens = max(2000, min(128000, int(rec["code_max_tokens"])))
    reasoning_cap = max(MIN_REASONING_CAP, min(MAX_REASONING_CAP, int(rec["reasoning_cap_tokens"])))
    timeout_sec = max(30, min(3600, int(rec["request_timeout"])))
    effort = str(rec["reasoning_effort"])

    tokens_k = f"{code_tokens // 1000}k" if code_tokens % 1000 == 0 else str(code_tokens)
    cap_k = f"{reasoning_cap // 1000}k" if reasoning_cap % 1000 == 0 else str(reasoning_cap)
    summary = (
        f"{rec['summary_prefix']} defaults: {tokens_k} tokens · "
        f"Reasoning {_effort_label(effort)} ({cap_k} cap) · {timeout_sec}s timeout"
    )
    if learned and learned_reason:
        summary += f" · Self-healed ({learned_reason})"

    return {
        "family": family,
        "code_max_tokens": code_tokens,
        "reasoning_effort": effort,
        "reasoning_cap_tokens": reasoning_cap,
        "vision_supported": bool(rec["vision_supported"]),
        "request_timeout": timeout_sec,
        "auto_repair": True,
        "summary": summary,
        "learned": learned,
        "learned_reason": learned_reason,
        "compat": {
            "drop_json_schema": drop_json_schema,
            "reasoning_effort_override": (compat or {}).get("reasoning_effort_override", ""),
            "reasoning_wire_style": wire_style,
            "reasoning_cap_tokens": reasoning_cap,
        },
    }


def effective_reasoning_cap(
    *,
    max_tokens: int,
    requested_limit: int | None = None,
    reasoning_effort: str = "",
    recommended_cap: int | None = None,
) -> int:
    """Compute a fast, bounded reasoning abort cap decoupled from huge output token limits."""
    half_budget = max(50, int(max_tokens) // 2) if max_tokens and max_tokens > 0 else DEFAULT_REASONING_CAP
    if requested_limit is not None and requested_limit > 0:
        return min(half_budget, max(50, min(MAX_REASONING_CAP, int(requested_limit))))
    base = recommended_cap if (recommended_cap and recommended_cap > 0) else DEFAULT_REASONING_CAP
    if reasoning_effort == "none":
        target = min(base, 4000)
    elif reasoning_effort in {"high", "max"}:
        target = min(max(base, 10000), MAX_REASONING_CAP)
    else:
        target = max(MIN_REASONING_CAP, min(MAX_REASONING_CAP, int(base)))
    return min(half_budget, target)


def cached_model_info(provider_url: str, model: str) -> dict[str, Any] | None:
    from .provider import _models_cache, normalize_provider_url

    normalized = normalize_provider_url(provider_url) if provider_url.strip() else ""
    model_id = model.strip()
    if not normalized or not model_id:
        return None
    for (cached_url, _), (_, entries) in _models_cache.items():
        if cached_url == normalized:
            found = next((m for m in entries if m.get("id") == model_id), None)
            if found:
                return found
    return None


def register_routes(app: FastAPI) -> None:
    from .provider import normalize_provider_url

    @app.get("/api/model-recommendations")
    async def get_model_recommendations(
        request: Request,
        provider_url: str = Query(default="", max_length=1000),
        model: str = Query(default="", max_length=200),
    ):
        root: Path = request.app.state.data_dir
        normalized = normalize_provider_url(provider_url) if provider_url.strip() else ""
        model_id = model.strip()
        model_info = cached_model_info(normalized, model_id)
        compat = load_compat(root, normalized, model_id) if (normalized and model_id) else None
        return recommend_model_settings(normalized, model_id, model_info=model_info, compat=compat)

    @app.delete("/api/model-compat")
    async def delete_model_compat(
        request: Request,
        provider_url: str = Query(default="", max_length=1000),
        model: str = Query(default="", max_length=200),
    ):
        root: Path = request.app.state.data_dir
        normalized = normalize_provider_url(provider_url) if provider_url.strip() else ""
        cleared = clear_compat(root, normalized, model.strip()) if (normalized and model.strip()) else False
        return {"cleared": cleared}
