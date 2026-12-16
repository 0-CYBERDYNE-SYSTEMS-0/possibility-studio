from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .store import connect


class ProviderError(Exception):
    """A provider failure safe to show in the workbench."""

    def __init__(
        self,
        message: str,
        partial: str | None = None,
        *,
        error_code: str | None = None,
    ):
        super().__init__(message)
        self.partial = partial
        self.error_code = error_code


OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
DEEPSEEK_URL = "https://api.deepseek.com/v1/chat/completions"
XAI_URL = "https://api.x.ai/v1/chat/completions"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
MISTRAL_URL = "https://api.mistral.ai/v1/chat/completions"
TOGETHER_URL = "https://api.together.xyz/v1/chat/completions"
OPENCODE_GO_URL = "https://opencode.ai/inference/go/openai/v1/chat/completions"
COMMAND_CODE_URL = "https://api.commandcode.ai/provider/v1/chat/completions"
CLINE_PASS_URL = "https://api.cline.bot/api/v1/chat/completions"
OLLAMA_URL = "http://localhost:11434/v1/chat/completions"
LMSTUDIO_URL = "http://localhost:1234/v1/chat/completions"
OPENCODE_SESSION = uuid.uuid4().hex
MODELS_TTL_SECONDS = 3600
_models_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}

PROVIDER_PRESETS = (
    {
        "id": "openrouter",
        "label": "OpenRouter",
        "url": OPENROUTER_URL,
        "models": [
            "google/gemini-3.1-flash-lite",
            "z-ai/glm-5.3-flash",
            "deepseek/deepseek-v4.1-flash",
        ],
    },
    {
        "id": "openai",
        "label": "OpenAI",
        "url": OPENAI_URL,
        "models": ["gpt-5", "gpt-5-mini", "gpt-4.1", "o4-mini"],
    },
    {
        "id": "gemini",
        "label": "Google Gemini",
        "url": GEMINI_URL,
        "models": ["gemini-2.5-pro", "gemini-2.5-flash"],
    },
    {
        "id": "deepseek",
        "label": "DeepSeek",
        "url": DEEPSEEK_URL,
        "models": ["deepseek-chat", "deepseek-reasoner"],
    },
    {
        "id": "xai",
        "label": "xAI (Grok)",
        "url": XAI_URL,
        "models": ["grok-4", "grok-3-mini"],
    },
    {
        "id": "groq",
        "label": "Groq",
        "url": GROQ_URL,
        "models": ["llama-3.3-70b-versatile", "qwen/qwen3-32b"],
    },
    {
        "id": "mistral",
        "label": "Mistral",
        "url": MISTRAL_URL,
        "models": ["mistral-large-latest", "codestral-latest"],
    },
    {
        "id": "together",
        "label": "Together AI",
        "url": TOGETHER_URL,
        "models": [],
    },
    {
        "id": "opencode-go",
        "label": "OpenCode Go",
        "url": OPENCODE_GO_URL,
        "models": [
            "glm-5.3",
            "glm-5.3-flash",
            "kimi-k3",
            "kimi-k2.7-code",
            "deepseek-v4-pro",
            "deepseek-v4.1-flash",
            "mimo-v2.6-pro",
            "longcat-2.0",
            "hy3",
        ],
    },
    {
        "id": "command-code",
        "label": "Command Code (GOAT)",
        "url": COMMAND_CODE_URL,
        "models": ["deepseek/deepseek-v4-flash"],
    },
    {
        "id": "cline-pass",
        "label": "Cline Pass",
        "url": CLINE_PASS_URL,
        "models": [
            "cline-pass/glm-5.2",
            "cline-pass/kimi-k3",
            "cline-pass/kimi-k2.7-code",
            "cline-pass/deepseek-v4-pro",
            "cline-pass/deepseek-v4-flash",
            "cline-pass/mimo-v2.5-pro",
            "cline-pass/minimax-m3",
            "cline-pass/qwen3.7-max",
        ],
    },
    {
        "id": "ollama",
        "label": "Ollama (Local)",
        "url": OLLAMA_URL,
        "models": [],
    },
    {
        "id": "lm-studio",
        "label": "LM Studio (Local)",
        "url": LMSTUDIO_URL,
        "models": [],
    },
    {"id": "custom", "label": "Custom endpoint", "url": "", "models": []},
)


@dataclass(frozen=True)
class ProviderSettings:
    provider_url: str
    model: str
    api_key: str
    vision_supported: bool
    code_max_tokens: int = 12000
    reasoning_effort: str = ""
    auto_repair: bool = True
    request_timeout: int = 180
    review_model: str = ""
    review_enabled: bool = True
    auto_improve: bool = False
    auto_suggestions: bool = True

    @property
    def ready(self) -> bool:
        return bool(self.provider_url and self.model)


def _env_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _env_optional_bool(name: str) -> bool | None:
    value = os.environ.get(name)
    if value is None:
        return None
    return value.strip().lower() in {"1", "true", "yes", "on"}


def normalize_provider_url(value: str) -> str:
    """Turn a pasted OpenAI-compatible base URL into its chat-completions endpoint when unambiguous."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return cleaned
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return cleaned
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        return cleaned.rstrip("/")
    if path == "":
        return cleaned.rstrip("/") + "/v1/chat/completions"
    if path.endswith(("/v1", "/v1beta/openai", "/openai", "/api/v1", "/provider/v1")):
        return cleaned.rstrip("/") + "/chat/completions"
    return cleaned


def _valid_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
            and bool(parsed.path)
            and (parsed.port is None or 0 < parsed.port <= 65535)
        )
    except ValueError:
        return False


REASONING_EFFORTS = {"", "none", "low", "medium", "high", "max"}


def _is_openrouter(provider_url: str) -> bool:
    host = (urlsplit(provider_url).hostname or "").lower()
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def _apply_reasoning(
    payload: dict,
    provider_url: str,
    effort: str,
    *,
    wire_style: str = "",
) -> None:
    payload.pop("reasoning", None)
    payload.pop("reasoning_effort", None)
    payload.pop("thinking", None)
    payload.pop("enable_thinking", None)
    if not effort:
        return
    if _is_openrouter(provider_url) or wire_style == "openrouter":
        if effort == "none":
            payload["reasoning"] = {"enabled": False}
        else:
            payload["reasoning"] = {"effort": effort}
        return
    payload["reasoning_effort"] = effort
    if effort == "none":
        if wire_style in {"deepseek", "thinking_dict"}:
            payload["thinking"] = {"type": "disabled"}
        elif wire_style == "enable_thinking":
            payload["enable_thinking"] = False


def _trailing_tag_prefix(text: str, tag: str) -> int:
    limit = min(len(text), len(tag) - 1)
    for size in range(limit, 0, -1):
        if text.endswith(tag[:size]):
            return size
    return 0


def _is_reasoning_loop(tail: str) -> bool:
    """Detect an obvious stuck repetition loop in reasoning text before burning the whole budget."""
    if len(tail) < 1600:
        return False
    window = tail[-1600:]
    for unit in (48, 80, 140, 240):
        sample = window[-unit:]
        stripped = sample.strip()
        if len(stripped) < 24 or len(set(stripped)) < 6:
            continue
        if window.count(sample) >= 4:
            return True
    return False


def settings(root) -> ProviderSettings:
    stored: dict[str, str] = {}
    with connect(root) as db:
        for row in db.execute("SELECT key, value FROM settings"):
            stored[row["key"]] = row["value"]
    url = stored.get("provider_url", os.environ.get("STUDIO_PROVIDER_URL", "")).strip()
    model = stored.get("model", os.environ.get("STUDIO_MODEL", "")).strip()
    key = stored.get("api_key", os.environ.get("STUDIO_API_KEY", "")).strip()
    vision = stored.get("vision_supported")
    if vision is None:
        vision_enabled = _env_bool("STUDIO_VISION_SUPPORTED")
    else:
        vision_enabled = vision == "true"
    token_value = stored.get("code_max_tokens", os.environ.get("STUDIO_CODE_MAX_TOKENS", "12000"))
    try:
        code_max_tokens = int(token_value)
    except (ValueError, TypeError):
        code_max_tokens = 12000
    if not 2000 <= code_max_tokens <= 128000:
        code_max_tokens = 12000
    reasoning_effort = stored.get(
        "reasoning_effort", os.environ.get("STUDIO_REASONING_EFFORT", "")
    ).strip().lower()
    if reasoning_effort not in REASONING_EFFORTS:
        reasoning_effort = ""
    try:
        request_timeout = int(stored.get("request_timeout", os.environ.get("STUDIO_REQUEST_TIMEOUT", "180")))
    except (ValueError, TypeError):
        request_timeout = 180
    if not 30 <= request_timeout <= 3600:
        request_timeout = 180
    stored_repair = stored.get("auto_repair")
    env_repair = _env_optional_bool("STUDIO_AUTO_REPAIR")
    auto_repair = (
        stored_repair == "true"
        if stored_repair is not None
        else True if env_repair is None else env_repair
    )
    if not _valid_url(url):
        url = ""
    if len(model) > 200:
        model = ""
    review_model = stored.get("review_model", os.environ.get("STUDIO_REVIEW_MODEL", "")).strip()
    if len(review_model) > 200:
        review_model = ""
    stored_review = stored.get("review_enabled")
    env_review = _env_optional_bool("STUDIO_REVIEW_ENABLED")
    review_enabled = (
        stored_review == "true"
        if stored_review is not None
        else True if env_review is None else env_review
    )
    stored_improve = stored.get("auto_improve")
    auto_improve = stored_improve == "true" if stored_improve is not None else _env_bool("STUDIO_AUTO_IMPROVE")
    stored_suggestions = stored.get("auto_suggestions")
    env_suggestions = _env_optional_bool("STUDIO_AUTO_SUGGESTIONS")
    auto_suggestions = (
        stored_suggestions == "true"
        if stored_suggestions is not None
        else True if env_suggestions is None else env_suggestions
    )
    return ProviderSettings(
        url, model, key, vision_enabled, code_max_tokens, reasoning_effort, auto_repair,
        request_timeout, review_model, review_enabled, auto_improve, auto_suggestions,
    )


def validate_settings(
    provider_url: str,
    model: str,
    api_key: str | None,
    vision_supported: bool,
    code_max_tokens: int = 12000,
    reasoning_effort: str = "",
    auto_repair: bool = True,
    request_timeout: int = 180,
) -> None:
    if not _valid_url(provider_url.strip()):
        raise ValueError("Use a direct HTTP(S) chat-completions URL without credentials or query parameters.")
    if not model.strip() or len(model.strip()) > 200:
        raise ValueError("Enter a model name of 1 to 200 characters.")
    if api_key is not None and (len(api_key) > 4096 or "\r" in api_key or "\n" in api_key):
        raise ValueError("The API key is too long or contains invalid line breaks.")
    if not isinstance(vision_supported, bool):
        raise ValueError("Vision support must be selected explicitly.")
    if not isinstance(code_max_tokens, int) or isinstance(code_max_tokens, bool) or not 2000 <= code_max_tokens <= 128000:
        raise ValueError("Coding output tokens must be between 2000 and 128000.")
    if reasoning_effort not in REASONING_EFFORTS:
        raise ValueError("Choose an available reasoning effort or leave it empty.")
    if not isinstance(auto_repair, bool):
        raise ValueError("Automatic repair must be selected explicitly.")
    if not isinstance(request_timeout, int) or isinstance(request_timeout, bool) or not 30 <= request_timeout <= 3600:
        raise ValueError("Request timeout must be between 30 and 3600 seconds.")


async def _post(config: ProviderSettings, headers: dict, payload: dict) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=config.request_timeout) as client:
            return await client.post(config.provider_url, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        raise ProviderError(
            "The provider request timed out after " + str(config.request_timeout)
            + " seconds. Raise the request timeout in Settings or choose a faster model."
        ) from exc
    except httpx.RequestError as exc:
        raise ProviderError("The provider could not be reached. Check the URL and network.") from exc


def _completion_parts(payload) -> tuple[object, object]:
    try:
        choice = payload["choices"][0]
        return choice["message"]["content"], choice.get("finish_reason")
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ProviderError("The provider response did not contain a chat message.") from exc


def _http_error_message(status: int, body: bytes | str = "", api_key: str = "") -> str:
    """Build a bounded, actionable provider HTTP error message without ever leaking secrets."""
    hints = {
        401: "Check your API key in Provider settings.",
        402: "Insufficient credits or billing required on this provider account.",
        403: "Your key may lack access to this model or endpoint.",
        404: "Check the endpoint URL and model ID in Provider settings.",
        429: "Rate limit reached. Wait a moment and retry, or choose another model.",
    }
    hint = hints.get(status, "Retry in a moment." if status >= 500 else "")
    base = f"The provider returned HTTP {status}."
    return f"{base} {hint}" if hint else base


def _int_or_none(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def extract_usage(raw) -> dict | None:
    """Normalize an OpenAI-compatible usage object without double-counting reasoning tokens."""
    if not isinstance(raw, dict):
        return None
    prompt = _int_or_none(raw.get("prompt_tokens"))
    if prompt is None:
        prompt = _int_or_none(raw.get("input_tokens"))
    completion = _int_or_none(raw.get("completion_tokens"))
    if completion is None:
        completion = _int_or_none(raw.get("output_tokens"))
    reasoning = None
    details = raw.get("completion_tokens_details") or raw.get("output_tokens_details")
    if isinstance(details, dict):
        reasoning = _int_or_none(details.get("reasoning_tokens"))
    if reasoning is None:
        reasoning = _int_or_none(raw.get("reasoning_tokens"))
    if prompt is None and completion is None and reasoning is None:
        return None
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "reasoning_tokens": reasoning,
    }


async def _post_stream(
    config: ProviderSettings,
    headers: dict,
    payload: dict,
    on_delta,
    reasoning_limit: int | None = None,
    *,
    include_usage: bool = True,
    attempt_meta: dict | None = None,
) -> tuple[int, object, object, bytes]:
    pieces: list[str] = []
    finish_reason = None
    reasoning_chars = 0
    reasoning_tail = ""
    next_loop_check = 6000
    in_think_tag = False
    pending_tag = ""
    last_usage: dict | None = None
    reported_model: str | None = None

    def partial() -> str | None:
        text = "".join(pieces)
        return text if text.strip() else None

    def record_reasoning(chunk: str) -> bool:
        nonlocal reasoning_chars, reasoning_tail, next_loop_check
        on_delta(chunk, reasoning=True)
        if not chunk:
            return False
        reasoning_chars += len(chunk)
        if not pieces:
            reasoning_tail = (reasoning_tail + chunk)[-2400:]
            if reasoning_limit and reasoning_chars // 4 > reasoning_limit:
                return True
            if reasoning_limit and reasoning_chars >= next_loop_check:
                next_loop_check = reasoning_chars + 2000
                if _is_reasoning_loop(reasoning_tail):
                    return True
        return False

    body = dict(payload, stream=True)
    if include_usage and "stream_options" not in body:
        body["stream_options"] = {"include_usage": True}

    try:
        async with httpx.AsyncClient(timeout=config.request_timeout) as client:
            async with client.stream(
                "POST", config.provider_url, headers=headers, json=body
            ) as response:
                if response.status_code >= 400:
                    return response.status_code, "", None, await response.aread()
                if "text/event-stream" not in response.headers.get("content-type", ""):
                    try:
                        parsed = json.loads(await response.aread())
                        content, finish_reason = _completion_parts(parsed)
                    except ValueError as exc:
                        raise ProviderError("The provider returned a response that was not JSON.") from exc
                    if isinstance(parsed, dict):
                        last_usage = extract_usage(parsed.get("usage"))
                        if isinstance(parsed.get("model"), str):
                            reported_model = parsed["model"]
                    if attempt_meta is not None:
                        attempt_meta["usage"] = last_usage
                        attempt_meta["reported_model"] = reported_model
                    if isinstance(content, str):
                        on_delta(content)
                    return response.status_code, content, finish_reason, b""
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        event = json.loads(data)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        if isinstance(event.get("model"), str) and event["model"]:
                            reported_model = event["model"]
                        usage_candidate = extract_usage(event.get("usage"))
                        if usage_candidate is not None:
                            last_usage = usage_candidate
                    choices = event.get("choices") if isinstance(event, dict) else None
                    if not choices or not isinstance(choices[0], dict):
                        continue
                    delta = choices[0].get("delta") or {}
                    thought = delta.get("reasoning_content") or delta.get("reasoning")
                    if not thought and isinstance(delta.get("reasoning_details"), list):
                        thought = "".join(
                            str(item.get("text") or item.get("summary") or "")
                            for item in delta["reasoning_details"]
                            if isinstance(item, dict)
                        )
                    if thought:
                        if record_reasoning(thought if isinstance(thought, str) else ""):
                            if attempt_meta is not None:
                                attempt_meta["usage"] = last_usage
                                attempt_meta["reported_model"] = reported_model
                            return 200, "", REASONING_LIMIT, b""
                    piece = delta.get("content")
                    if isinstance(piece, str) and piece:
                        buf = pending_tag + piece
                        pending_tag = ""
                        while buf:
                            if not in_think_tag:
                                idx = buf.find("<think>")
                                if idx >= 0:
                                    before = buf[:idx]
                                    if before:
                                        pieces.append(before)
                                        on_delta(before)
                                    in_think_tag = True
                                    buf = buf[idx + len("<think>") :]
                                else:
                                    hold = _trailing_tag_prefix(buf, "<think>")
                                    emit = buf[: len(buf) - hold] if hold else buf
                                    if emit:
                                        pieces.append(emit)
                                        on_delta(emit)
                                    pending_tag = buf[len(buf) - hold :] if hold else ""
                                    buf = ""
                            else:
                                idx = buf.find("</think>")
                                if idx >= 0:
                                    thought_part = buf[:idx]
                                    if thought_part and record_reasoning(thought_part):
                                        if attempt_meta is not None:
                                            attempt_meta["usage"] = last_usage
                                            attempt_meta["reported_model"] = reported_model
                                        return 200, "", REASONING_LIMIT, b""
                                    in_think_tag = False
                                    buf = buf[idx + len("</think>") :]
                                else:
                                    hold = _trailing_tag_prefix(buf, "</think>")
                                    emit = buf[: len(buf) - hold] if hold else buf
                                    if emit and record_reasoning(emit):
                                        if attempt_meta is not None:
                                            attempt_meta["usage"] = last_usage
                                            attempt_meta["reported_model"] = reported_model
                                        return 200, "", REASONING_LIMIT, b""
                                    pending_tag = buf[len(buf) - hold :] if hold else ""
                                    buf = ""
                    if choices[0].get("finish_reason"):
                        finish_reason = choices[0]["finish_reason"]
                if pending_tag:
                    if in_think_tag:
                        record_reasoning(pending_tag)
                    else:
                        pieces.append(pending_tag)
                        on_delta(pending_tag)
                    pending_tag = ""
    except httpx.TimeoutException as exc:
        if attempt_meta is not None:
            attempt_meta["usage"] = last_usage
            attempt_meta["reported_model"] = reported_model
        raise ProviderError(
            "The provider stopped sending data for " + str(config.request_timeout)
            + " seconds. Raise the request timeout in Settings or choose a faster model.",
            partial(),
            error_code="timeout",
        ) from exc
    except httpx.RequestError as exc:
        if attempt_meta is not None:
            attempt_meta["usage"] = last_usage
            attempt_meta["reported_model"] = reported_model
        raise ProviderError(
            "The provider connection dropped before the reply finished.",
            partial(),
            error_code="connection",
        ) from exc
    if attempt_meta is not None:
        attempt_meta["usage"] = last_usage
        attempt_meta["reported_model"] = reported_model
    return 200, "".join(pieces), finish_reason, b""


REASONING_LIMIT = "reasoning_limit"
REASONING_CAP = 8000
MAX_AUTO_CONTINUE_CHARS = 450_000
SHORT_REASONING = (
    " Reason briefly and start the answer early. The previous attempt used its whole output budget"
    " on reasoning and wrote no answer."
)
CONTINUE_PROMPT = (
    "Your previous response stopped at the token limit. Continue immediately from the exact next"
    " character without repeating prior text, without Markdown code fences, and finish closing"
    " the HTML document and JSON object cleanly."
)


def _looks_like_fresh_complete_reply(text: str) -> bool:
    """Detect when a continuation attempt restarted from scratch with a complete reply."""
    stripped = (text or "").strip()
    if not stripped:
        return False
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict) and isinstance(obj.get("html"), str) and re.search(r"(?is)</html\s*>", obj["html"]):
                return True
        except ValueError:
            pass
    if re.match(r"(?is)^<!doctype\s+html\b", stripped) and re.search(r"(?is)</html\s*>\s*$", stripped):
        return True
    return False


def _stitch_continuation(prefix: str, chunk: str) -> str:
    """Join a continuation chunk onto prefix, deduplicating any echoed boundary overlap."""
    if not prefix:
        return chunk
    if not chunk:
        return prefix
    max_probe = min(len(prefix), len(chunk), 240)
    min_overlap = 12
    for size in range(max_probe, min_overlap - 1, -1):
        if prefix.endswith(chunk[:size]):
            return prefix + chunk[size:]
    return prefix + chunk


def _merge_usage(a: dict | None, b: dict | None) -> dict | None:
    if a is None:
        return b
    if b is None:
        return a
    out = {}
    for key in ("prompt_tokens", "completion_tokens", "reasoning_tokens"):
        va, vb = a.get(key), b.get(key)
        if va is None and vb is None:
            out[key] = None
        else:
            out[key] = int(va or 0) + int(vb or 0)
    return out


def _with_short_reasoning(messages: list[dict]) -> list[dict]:
    if messages and messages[0].get("role") == "system" and isinstance(messages[0].get("content"), str):
        return [dict(messages[0], content=messages[0]["content"] + SHORT_REASONING), *messages[1:]]
    return [{"role": "system", "content": SHORT_REASONING.strip()}, *messages]


def _should_strip_params(err_lower: str, payload: dict) -> tuple[bool, bool]:
    """Return (drop_temperature, drop_reasoning) for a 400/422 compatibility retry."""
    drop_temp = "temperature" in payload and "temperature" in err_lower
    has_reasoning = any(k in payload for k in ("reasoning", "reasoning_effort", "thinking", "enable_thinking"))
    drop_reasoning = has_reasoning and any(
        needle in err_lower
        for needle in (
            "reasoning",
            "effort",
            "thinking",
            "enable_thinking",
            "unsupported",
            "unknown",
            "invalid",
            "unrecognized",
            "extra_forbidden",
        )
    )
    if drop_reasoning and "temperature" in payload and "reasoning" in err_lower:
        drop_temp = True
    return drop_temp, drop_reasoning


def _confirmed_rejection(status: int) -> bool:
    # Server errors and gateway timeouts can arrive after upstream work started.
    return status in {400, 401, 402, 403, 404, 405, 413, 415, 422, 429}


async def _stream_compat(
    config: ProviderSettings,
    headers: dict,
    payload: dict,
    on_delta,
    limit: int | None,
    *,
    attempt_observer=None,
    attempt_counter: list[int] | None = None,
) -> tuple[int, object, object, bytes, dict]:
    include_usage = True
    counter = attempt_counter if attempt_counter is not None else [0]

    async def invoke() -> tuple[int, object, object, bytes, dict]:
        counter[0] += 1
        attempt_no = counter[0]
        meta: dict = {"usage": None, "reported_model": None}
        handle = attempt_observer.before_attempt(attempt_no, payload) if attempt_observer else None
        try:
            status, content, finish_reason, err_body = await _post_stream(
                config,
                headers,
                payload,
                on_delta,
                limit,
                include_usage=include_usage,
                attempt_meta=meta,
            )
        except (Exception, asyncio.CancelledError):
            if attempt_observer:
                attempt_observer.after_attempt(
                    handle,
                    status=0,
                    usage=meta.get("usage"),
                    reported_model=meta.get("reported_model"),
                    outcome="unknown",
                )
            raise
        if attempt_observer:
            outcome = (
                "rejected"
                if _confirmed_rejection(status)
                else "reported"
                if meta.get("usage") is not None
                else "unknown"
            )
            attempt_observer.after_attempt(
                handle,
                status=status,
                usage=meta.get("usage"),
                reported_model=meta.get("reported_model"),
                outcome=outcome,
            )
        return status, content, finish_reason, err_body, meta

    reasoning_stripped = False
    status, content, finish_reason, err_body, meta = await invoke()
    if include_usage and status in {400, 422}:
        err_lower = err_body.decode("utf-8", errors="ignore").lower()
        if "stream_options" in err_lower or "include_usage" in err_lower:
            include_usage = False
            status, content, finish_reason, err_body, meta = await invoke()
    # Strip rejected reasoning/temperature params BEFORE dropping response_format so
    # an unsupported vendor flag (e.g. thinking/enable_thinking) doesn't falsely disable json_schema!
    if status in {400, 422}:
        err_lower = err_body.decode("utf-8", errors="ignore").lower()
        drop_temp, drop_reasoning = _should_strip_params(err_lower, payload)
        if drop_temp or drop_reasoning:
            if drop_temp:
                payload.pop("temperature", None)
            if drop_reasoning:
                payload.pop("reasoning", None)
                payload.pop("reasoning_effort", None)
                payload.pop("thinking", None)
                payload.pop("enable_thinking", None)
                reasoning_stripped = True
            status, content, finish_reason, err_body, meta = await invoke()
    if "response_format" in payload and status in {400, 404, 422}:
        payload.pop("response_format", None)
        status, content, finish_reason, err_body, meta = await invoke()
    if status in {400, 422}:
        err_lower = err_body.decode("utf-8", errors="ignore").lower()
        drop_temp, drop_reasoning = _should_strip_params(err_lower, payload)
        if drop_temp or drop_reasoning:
            if drop_temp:
                payload.pop("temperature", None)
            if drop_reasoning:
                payload.pop("reasoning", None)
                payload.pop("reasoning_effort", None)
                payload.pop("thinking", None)
                payload.pop("enable_thinking", None)
                reasoning_stripped = True
            status, content, finish_reason, err_body, meta = await invoke()
    if reasoning_stripped:
        meta["reasoning_stripped"] = True
    return status, content, finish_reason, err_body, meta


async def _post_compat(
    config: ProviderSettings,
    headers: dict,
    payload: dict,
    *,
    attempt_observer=None,
    attempt_counter: list[int] | None = None,
) -> tuple[httpx.Response, bool, bool]:
    counter = attempt_counter if attempt_counter is not None else [0]
    reasoning_stripped = False
    schema_dropped = False

    async def invoke_post() -> httpx.Response:
        counter[0] += 1
        handle = attempt_observer.before_attempt(counter[0], payload) if attempt_observer else None
        try:
            resp = await _post(config, headers, payload)
        except (Exception, asyncio.CancelledError):
            if attempt_observer:
                attempt_observer.after_attempt(handle, status=0, usage=None, reported_model=None, outcome="unknown")
            raise
        if attempt_observer:
            parsed_body = None
            try:
                parsed_body = resp.json() if resp.status_code < 400 else None
            except ValueError:
                parsed_body = None
            u = extract_usage(parsed_body.get("usage")) if isinstance(parsed_body, dict) else None
            rm = parsed_body.get("model") if isinstance(parsed_body, dict) and isinstance(parsed_body.get("model"), str) else None
            outcome = "rejected" if _confirmed_rejection(resp.status_code) else ("reported" if u is not None else "unknown")
            attempt_observer.after_attempt(handle, status=resp.status_code, usage=u, reported_model=rm, outcome=outcome)
        return resp

    response = await invoke_post()
    if response.status_code in {400, 422}:
        err_lower = response.text.lower()
        drop_temp, drop_reasoning = _should_strip_params(err_lower, payload)
        if drop_temp or drop_reasoning:
            if drop_temp:
                payload.pop("temperature", None)
            if drop_reasoning:
                payload.pop("reasoning", None)
                payload.pop("reasoning_effort", None)
                payload.pop("thinking", None)
                payload.pop("enable_thinking", None)
                reasoning_stripped = True
            response = await invoke_post()
    if "response_format" in payload and response.status_code in {400, 404, 422}:
        payload.pop("response_format", None)
        schema_dropped = True
        response = await invoke_post()
    if response.status_code in {400, 422}:
        err_lower = response.text.lower()
        drop_temp, drop_reasoning = _should_strip_params(err_lower, payload)
        if drop_temp or drop_reasoning:
            if drop_temp:
                payload.pop("temperature", None)
            if drop_reasoning:
                payload.pop("reasoning", None)
                payload.pop("reasoning_effort", None)
                payload.pop("thinking", None)
                payload.pop("enable_thinking", None)
                reasoning_stripped = True
            response = await invoke_post()
    return response, schema_dropped, reasoning_stripped


async def chat_completion(
    config: ProviderSettings,
    messages: list[dict],
    *,
    max_tokens: int,
    json_schema: dict | None = None,
    on_delta=None,
    reasoning_limit: int | None = None,
    attempt_observer=None,
    auto_continue: int = 0,
    compat: dict | None = None,
    on_compat_learned=None,
    recommended_cap: int | None = None,
    reasoning_wire_style: str = "",
) -> dict:
    from .model_meta import effective_reasoning_cap

    headers = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = "Bearer " + config.api_key
    if (urlsplit(config.provider_url).hostname or "").lower() == "opencode.ai":
        headers["x-opencode-session"] = OPENCODE_SESSION
        headers["User-Agent"] = "possibility-studio"

    effective_effort = config.reasoning_effort
    drop_schema = False
    wire_style = reasoning_wire_style or ""
    if isinstance(compat, dict):
        if compat.get("drop_json_schema"):
            drop_schema = True
        if compat.get("reasoning_effort_override") and effective_effort != "none":
            effective_effort = str(compat["reasoning_effort_override"])
        if compat.get("reasoning_wire_style") and not wire_style:
            wire_style = str(compat["reasoning_wire_style"])
        if compat.get("reasoning_cap_tokens") and recommended_cap is None:
            recommended_cap = int(compat["reasoning_cap_tokens"])

    payload = {
        "model": config.model,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": max_tokens,
    }
    _apply_reasoning(payload, config.provider_url, effective_effort, wire_style=wire_style)
    had_schema = bool(json_schema and not drop_schema)
    if had_schema:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": json_schema["name"], "strict": True, "schema": json_schema["schema"]},
        }
    attempt_counter = [0]
    usage_data: dict | None = None
    reported_model: str | None = None
    learned_patch: dict | None = None

    if on_delta:
        limit = effective_reasoning_cap(
            max_tokens=max_tokens,
            requested_limit=reasoning_limit,
            reasoning_effort=effective_effort,
            recommended_cap=recommended_cap,
        )
        status, content, finish_reason, err_body, meta = await _stream_compat(
            config,
            headers,
            payload,
            on_delta,
            limit,
            attempt_observer=attempt_observer,
            attempt_counter=attempt_counter,
        )
        if had_schema and "response_format" not in payload and status < 400:
            learned_patch = {"drop_json_schema": True, "last_reason": "provider rejected strict json_schema"}
        elif meta.get("reasoning_stripped") and status < 400:
            learned_patch = {"reasoning_wire_style": "openai", "last_reason": "provider rejected vendor thinking field"}

        if finish_reason == REASONING_LIMIT:
            if effective_effort in {"medium", "high", "max"}:
                fallbacks = [
                    ("low", min(limit, 5000), False, wire_style),
                    ("none", min(limit, 4000), True, wire_style or "deepseek"),
                ]
            elif effective_effort in {"", "low"}:
                fallbacks = [("none", min(limit, 4000), True, wire_style or "deepseek")]
            else:
                fallbacks = [("", min(limit, 4000), True, wire_style)]
            for next_effort, step_limit, drop_rf, step_wire in fallbacks:
                payload["messages"] = _with_short_reasoning(messages)
                _apply_reasoning(payload, config.provider_url, next_effort, wire_style=step_wire)
                if drop_rf and "response_format" in payload:
                    payload.pop("response_format", None)
                status, content, finish_reason, err_body, meta = await _stream_compat(
                    config,
                    headers,
                    payload,
                    on_delta,
                    step_limit,
                    attempt_observer=attempt_observer,
                    attempt_counter=attempt_counter,
                )
                if status >= 400 or finish_reason != REASONING_LIMIT:
                    if status < 400 and finish_reason != REASONING_LIMIT:
                        persisted_wire = "openai" if meta.get("reasoning_stripped") else step_wire
                        learned_patch = {
                            "drop_json_schema": drop_rf or ("response_format" not in payload and had_schema),
                            "reasoning_effort_override": next_effort or "none",
                            "reasoning_wire_style": persisted_wire,
                            "reasoning_cap_tokens": max(2000, step_limit),
                            "last_reason": f"auto-recovered from reasoning loop ({next_effort or 'off'})",
                        }
                    break
        usage_data = meta.get("usage")
        reported_model = meta.get("reported_model")
        if status >= 400:
            raise ProviderError(_http_error_message(status, err_body, config.api_key))
        if finish_reason == REASONING_LIMIT:
            raise ProviderError(
                "The model reasoned for about " + str(limit) + " tokens without starting the answer,"
                " two times. Set Reasoning to Off, click Continue with safe settings, or choose another model.",
                error_code="reasoning_limit",
            )
    else:
        response, schema_dropped, reasoning_stripped = await _post_compat(
            config,
            headers,
            payload,
            attempt_observer=attempt_observer,
            attempt_counter=attempt_counter,
        )
        if response.status_code < 400:
            if schema_dropped:
                learned_patch = {"drop_json_schema": True, "last_reason": "provider rejected strict json_schema"}
            elif reasoning_stripped:
                learned_patch = {"reasoning_wire_style": "openai", "last_reason": "provider rejected vendor thinking field"}
        if response.status_code >= 400:
            raise ProviderError(_http_error_message(response.status_code, response.content, config.api_key))
        try:
            body_json = response.json()
        except ValueError as exc:
            raise ProviderError("The provider returned a response that was not JSON.") from exc
        if isinstance(body_json, dict):
            usage_data = extract_usage(body_json.get("usage"))
            if isinstance(body_json.get("model"), str):
                reported_model = body_json["model"]
        content, finish_reason = _completion_parts(body_json)

    # Seamless automatic continuation when output hits token limit mid-response
    if (
        finish_reason == "length"
        and auto_continue > 0
        and isinstance(content, str)
        and len(content.strip()) >= 200
    ):
        accumulated = content
        cont_steps = 0
        cont_wire = wire_style or "openai"
        while (
            finish_reason == "length"
            and cont_steps < auto_continue
            and len(accumulated) < MAX_AUTO_CONTINUE_CHARS
        ):
            cont_steps += 1
            cont_messages = [
                *messages,
                {"role": "assistant", "content": accumulated},
                {"role": "user", "content": CONTINUE_PROMPT},
            ]
            cont_payload = {
                "model": config.model,
                "messages": cont_messages,
                "temperature": 0.4,
                "max_tokens": max_tokens,
            }
            _apply_reasoning(cont_payload, config.provider_url, "none", wire_style=cont_wire)
            try:
                if on_delta:
                    c_status, c_content, c_finish, c_err, c_meta = await _stream_compat(
                        config,
                        headers,
                        cont_payload,
                        on_delta,
                        min(4000, max(200, max_tokens // 2)),
                        attempt_observer=attempt_observer,
                        attempt_counter=attempt_counter,
                    )
                    usage_data = _merge_usage(usage_data, c_meta.get("usage"))
                    if c_status >= 400 or c_finish == REASONING_LIMIT or not isinstance(c_content, str) or not c_content.strip():
                        break
                    if _looks_like_fresh_complete_reply(c_content):
                        accumulated = c_content
                        finish_reason = c_finish
                        break
                    stitched = _stitch_continuation(accumulated, c_content)
                    if len(stitched) <= len(accumulated):
                        break
                    accumulated = stitched
                    finish_reason = c_finish
                else:
                    cont_resp, _, _ = await _post_compat(
                        config,
                        headers,
                        cont_payload,
                        attempt_observer=attempt_observer,
                        attempt_counter=attempt_counter,
                    )
                    if cont_resp.status_code >= 400:
                        break
                    try:
                        cont_json = cont_resp.json()
                    except ValueError:
                        break
                    usage_data = _merge_usage(
                        usage_data,
                        extract_usage(cont_json.get("usage")) if isinstance(cont_json, dict) else None,
                    )
                    c_content, c_finish = _completion_parts(cont_json)
                    if not isinstance(c_content, str) or not c_content.strip():
                        break
                    if _looks_like_fresh_complete_reply(c_content):
                        accumulated = c_content
                        finish_reason = c_finish
                        break
                    stitched = _stitch_continuation(accumulated, c_content)
                    if len(stitched) <= len(accumulated):
                        break
                    accumulated = stitched
                    finish_reason = c_finish
            except ProviderError as exc:
                # Preserve Pass 1's accumulated draft if continuation times out or drops!
                if isinstance(exc.partial, str) and exc.partial.strip():
                    if _looks_like_fresh_complete_reply(exc.partial):
                        accumulated = exc.partial
                    else:
                        accumulated = _stitch_continuation(accumulated, exc.partial)
                break
        content = accumulated

    if finish_reason == "length":
        partial = content if isinstance(content, str) and content.strip() else None
        if not partial:
            raise ProviderError(
                "The model used its whole output limit (" + str(max_tokens) + " tokens) on reasoning"
                " and wrote no answer. Set Reasoning to Off, click Continue with safe settings, or choose another model.",
                error_code="reasoning_limit",
            )
        can_raise = max_tokens == config.code_max_tokens and max_tokens < 128000
        raise ProviderError(
            "The provider stopped at its output limit (" + str(max_tokens) + " tokens). "
            + ("Click Continue generating to finish this draft, or raise output tokens in Settings." if can_raise else "Click Continue generating to finish this draft.")
            + " The cut-off draft is kept and can be viewed.",
            partial,
            error_code="output_limit",
        )
    if isinstance(content, list):
        text_parts = [
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        ]
        content = "\n".join(text_parts)
    if not isinstance(content, str) or not content.strip():
        raise ProviderError("The provider returned an empty chat message.")
    if learned_patch and callable(on_compat_learned):
        try:
            on_compat_learned(learned_patch)
        except Exception:
            pass
    result = {"content": content, "model": config.model}
    if reported_model:
        result["reported_model"] = reported_model
    if usage_data is not None:
        result["usage"] = usage_data
    return result


def models_url(chat_url: str) -> str:
    """The OpenAI-compatible model list that sits beside a chat-completions URL."""
    if not _valid_url(chat_url) or not urlsplit(chat_url).path.endswith("/chat/completions"):
        raise ValueError("Use a chat-completions URL.")
    return chat_url[: -len("/chat/completions")] + "/models"


async def list_models(chat_url: str, api_key: str = "", *, force_refresh: bool = False) -> list[dict]:
    """Every chat model the provider lists, cached for an hour per URL and key."""
    if not force_refresh:
        cached = _models_cache.get((chat_url, api_key))
        if cached and time.monotonic() - cached[0] < MODELS_TTL_SECONDS:
            return cached[1]
    url = models_url(chat_url)
    headers = {"Authorization": "Bearer " + api_key} if api_key else {}
    host = (urlsplit(url).hostname or "").lower()
    if host == "opencode.ai":
        headers["x-opencode-session"] = OPENCODE_SESSION
        headers["User-Agent"] = "possibility-studio"
    params = {"sort": "most-popular"} if host == "openrouter.ai" else None
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get(url, headers=headers, params=params)
    response.raise_for_status()
    raw_body = response.json()
    items = (
        raw_body.get("data")
        if isinstance(raw_body, dict) and isinstance(raw_body.get("data"), list)
        else raw_body.get("models")
        if isinstance(raw_body, dict) and isinstance(raw_body.get("models"), list)
        else raw_body
        if isinstance(raw_body, list)
        else []
    )
    models = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        if "type" in item and item["type"] not in {"chat", "model", "llm"}:
            continue
        endpoints = item.get("supported_endpoints")
        if isinstance(endpoints, list) and "/chat/completions" not in endpoints:
            continue
        name = item.get("name")
        entry: dict = {"id": item["id"], "name": name if isinstance(name, str) else ""}
        arch = item.get("architecture")
        modalities = arch.get("input_modalities") if isinstance(arch, dict) else None
        if isinstance(modalities, list) and "image" in modalities:
            entry["vision"] = True
        top = item.get("top_provider") if isinstance(item.get("top_provider"), dict) else {}
        for key_candidate in (
            top.get("max_completion_tokens"),
            item.get("max_output_tokens"),
            item.get("max_completion_tokens"),
        ):
            if isinstance(key_candidate, int) and key_candidate >= 2000:
                entry["max_output_tokens"] = key_candidate
                break
        ctx = item.get("context_length") or top.get("context_length") or item.get("max_context_length")
        if isinstance(ctx, int) and ctx >= 2000:
            entry["context_length"] = ctx
        params_list = item.get("supported_parameters")
        if isinstance(params_list, list):
            entry["supported_parameters"] = [str(p) for p in params_list[:40]]
        from .model_meta import recommend_model_settings

        rec = recommend_model_settings(chat_url, entry["id"], model_info=entry)
        entry["recommendation"] = {
            "code_max_tokens": rec["code_max_tokens"],
            "reasoning_effort": rec["reasoning_effort"],
            "request_timeout": rec["request_timeout"],
            "vision_supported": rec["vision_supported"],
            "summary": rec["summary"],
            "learned": rec["learned"],
        }
        models.append(entry)
    _models_cache[(chat_url, api_key)] = (time.monotonic(), models)
    return models


async def test_connection(config: ProviderSettings, *, attempt_observer=None) -> dict:
    """Verify URL, API key, and model with a minimal chat completion."""
    probe = ProviderSettings(
        provider_url=config.provider_url,
        model=config.model,
        api_key=config.api_key,
        vision_supported=config.vision_supported,
        code_max_tokens=config.code_max_tokens,
        reasoning_effort="none",
        auto_repair=config.auto_repair,
        request_timeout=min(config.request_timeout, 25),
    )
    started = time.monotonic()
    kwargs = {"attempt_observer": attempt_observer} if attempt_observer is not None else {}
    await chat_completion(
        probe,
        [{"role": "user", "content": "Reply with OK."}],
        max_tokens=64,
        **kwargs,
    )
    return {"ok": True, "model": config.model, "latency_ms": round((time.monotonic() - started) * 1000)}

