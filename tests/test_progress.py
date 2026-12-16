from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from studio import progress
from studio.provider import ProviderError, ProviderSettings, chat_completion

URL = "https://provider.example/v1/chat/completions"


def sse(*events: dict, done: bool = True) -> bytes:
    lines = ["data: " + json.dumps(event) + "\n" for event in events]
    if done:
        lines.append("data: [DONE]\n")
    return "\n".join(lines).encode()


def delta(text: str = "", finish: str | None = None, **extra) -> dict:
    return {"choices": [{"delta": {"content": text, **extra} if text or extra else {}, "finish_reason": finish}]}


def patch_client(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(
        "studio.provider.httpx.AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs),
    )


def config() -> ProviderSettings:
    return ProviderSettings(URL, "model", "key", False)


def test_decoder_reads_partial_html_from_streaming_json():
    buffer = '{"html": "<p class=\\"a\\">hi\\nthere \\u00e9 \\ud83d\\ude00'
    assert progress.decode_json_string(buffer, "html") == '<p class="a">hi\nthere é 😀'


def test_decoder_stops_at_incomplete_escape_and_closing_quote():
    assert progress.decode_json_string('{"html": "abc\\', "html") == "abc"
    assert progress.decode_json_string('{"html": "abc\\u00', "html") == "abc"
    assert progress.decode_json_string('{"html": "abc\\ud83d', "html") == "abc"
    assert progress.decode_json_string('{"html": "done", "requirements": []}', "html") == "done"
    assert progress.decode_json_string('{"req', "html") is None


def test_draft_returns_only_new_text_and_resets_on_new_phase():
    progress.start("op", "generating", 1000)
    record = progress.recorder("op")
    record('{"html": "<b>one')
    first = progress.draft("op", 0, 0)
    assert first["text"] == "<b>one" and first["length"] == 6
    record('two')
    second = progress.draft("op", first["serial"], first["length"])
    assert second["text"] == "two"
    progress.start("op", "repairing", 1000)
    again = progress.draft("op", first["serial"], 8)
    assert again["serial"] == first["serial"] + 1 and again["text"] == ""
    progress.finish("op")
    assert progress.draft("op", 0, 0)["active"] is False
    assert progress.snapshot("op") is None


def test_snapshot_counts_tokens_and_reasoning():
    progress.start("snap", "generating", 128000)
    record = progress.recorder("snap")
    record("", reasoning=True)
    record("abcdefgh" * 10)
    state = progress.snapshot("snap")
    assert state["tokens"] == 20 and state["max_tokens"] == 128000
    assert state["reasoning_chunks"] == 1 and state["phase"] == "generating"
    progress.finish("snap")


def test_thinking_keeps_reasoning_text_apart_from_the_draft():
    progress.start("think", "generating", 1000)
    record = progress.recorder("think")
    record("Plan the hero ", reasoning=True)
    record('{"html":"<p>')
    record("then the log.", reasoning=True)
    first = progress.thinking("think", 0, 0)
    assert first["text"] == "Plan the hero then the log." and first["active"] is True
    assert progress.thinking("think", first["serial"], 14)["text"] == "then the log."
    assert progress.draft("think", first["serial"], 0)["text"] == "<p>"
    assert progress.snapshot("think")["reasoning_chunks"] == 2
    progress.finish("think")
    assert progress.thinking("think", 0, 0)["active"] is False


def test_stream_collects_content_and_reports_deltas(monkeypatch):
    seen: list[tuple[str, bool]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["stream"] is True
        body = sse(delta("Hel"), delta("", reasoning_content="think"), delta("lo"), delta("", "stop"))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    patch_client(monkeypatch, handler)
    result = asyncio.run(
        chat_completion(
            config(), [{"role": "user", "content": "x"}], max_tokens=10,
            on_delta=lambda text, reasoning=False: seen.append((text, reasoning)),
        )
    )
    assert result["content"] == "Hello"
    assert seen == [("Hel", False), ("think", True), ("lo", False)]


def test_stream_keeps_partial_text_when_the_output_limit_is_hit(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        body = sse(delta("cut off"), delta("", "length"))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    patch_client(monkeypatch, handler)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(chat_completion(config(), [{"role": "user", "content": "x"}], max_tokens=10, on_delta=lambda *a, **k: None))
    assert caught.value.partial == "cut off"


def test_stream_accepts_a_plain_json_reply(monkeypatch):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "whole"}, "finish_reason": "stop"}]})

    patch_client(monkeypatch, handler)
    result = asyncio.run(
        chat_completion(config(), [{"role": "user", "content": "x"}], max_tokens=10, on_delta=lambda text, reasoning=False: seen.append(text))
    )
    assert result["content"] == "whole" and seen == ["whole"]


def test_stream_retries_without_json_schema_after_a_rejection(monkeypatch):
    calls: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append("response_format" in json.loads(request.content))
        if calls[-1]:
            return httpx.Response(400, json={"error": "no schema"})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(delta("ok"), delta("", "stop")))

    patch_client(monkeypatch, handler)
    schema = {"name": "x", "schema": {"type": "object"}}
    result = asyncio.run(
        chat_completion(config(), [{"role": "user", "content": "x"}], max_tokens=10, json_schema=schema, on_delta=lambda *a, **k: None)
    )
    assert result["content"] == "ok" and calls == [True, False]


def test_stream_stops_runaway_reasoning_and_retries_once_with_short_reasoning(monkeypatch):
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        if len(sent) == 1:
            body = sse(*[delta("", reasoning="loop " * 20) for _ in range(30)], delta("never read"))
        else:
            body = sse(delta("", reasoning="plan"), delta("answer"), delta("", "stop"))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    patch_client(monkeypatch, handler)
    settings = ProviderSettings(URL, "model", "key", False, reasoning_effort="high")
    messages = [{"role": "system", "content": "Build."}, {"role": "user", "content": "x"}]
    result = asyncio.run(chat_completion(settings, messages, max_tokens=200, on_delta=lambda *a, **k: None))
    assert result["content"] == "answer"
    assert sent[0]["reasoning_effort"] == "high" and sent[1]["reasoning_effort"] == "low"
    assert sent[1]["messages"][0]["content"].startswith("Build. Reason briefly")
    assert messages[0]["content"] == "Build."


def test_stream_fails_clearly_when_reasoning_runs_away_twice(monkeypatch):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        body = sse(*[delta("", reasoning_content="loop " * 20) for _ in range(30)], delta("late"))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    patch_client(monkeypatch, handler)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(chat_completion(config(), [{"role": "user", "content": "x"}], max_tokens=200, on_delta=lambda *a, **k: None))
    assert len(calls) == 2
    assert "without starting the answer" in str(caught.value) and caught.value.partial is None


def test_output_limit_with_no_answer_names_reasoning(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        body = sse(delta("", reasoning="short"), delta("", "length"))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    patch_client(monkeypatch, handler)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(chat_completion(config(), [{"role": "user", "content": "x"}], max_tokens=10, on_delta=lambda *a, **k: None))
    assert "on reasoning" in str(caught.value) and "Raise the output tokens" not in str(caught.value)


def test_reasoning_limit_is_capped_tightly_even_at_128k_tokens(monkeypatch):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        body = sse(*[delta("", reasoning="x" * 4000) for _ in range(12)], delta("late"))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    patch_client(monkeypatch, handler)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(chat_completion(config(), [{"role": "user", "content": "x"}], max_tokens=128000, on_delta=lambda *a, **k: None))
    assert "about 8000 tokens" in str(caught.value) and len(calls) == 2 and caught.value.error_code == "reasoning_limit"


def test_stream_disables_reasoning_when_low_effort_still_runs_away(monkeypatch):
    """Binary thinking models (like hy4) ignore 'low' and only stop reasoning when effort='none'."""
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body_json = json.loads(request.content)
        sent.append(body_json)
        if body_json.get("reasoning_effort") == "none":
            body = sse(delta('{"directions": [1, 2, 3]}'), delta("", "stop"))
        else:
            body = sse(*[delta("", reasoning="loop " * 20) for _ in range(30)], delta("never read"))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    patch_client(monkeypatch, handler)
    settings = ProviderSettings(URL, "hy4", "key", False, reasoning_effort="medium")
    result = asyncio.run(
        chat_completion(
            settings,
            [{"role": "system", "content": "Create directions."}, {"role": "user", "content": "x"}],
            max_tokens=200,
            on_delta=lambda *a, **k: None,
        )
    )
    assert result["content"] == '{"directions": [1, 2, 3]}'
    assert [s.get("reasoning_effort") for s in sent] == ["medium", "low", "none"]


def test_openrouter_reasoning_none_uses_enabled_false(monkeypatch):
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body_json = json.loads(request.content)
        sent.append(body_json)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse(delta("ok"), delta("", "stop")),
        )

    patch_client(monkeypatch, handler)
    router = ProviderSettings(
        "https://openrouter.ai/api/v1/chat/completions", "hy4", "key", False, reasoning_effort="none"
    )
    result = asyncio.run(chat_completion(router, [{"role": "user", "content": "x"}], max_tokens=200, on_delta=lambda *a, **k: None))
    assert result["content"] == "ok"
    assert sent[0]["reasoning"] == {"enabled": False}
    assert "reasoning_effort" not in sent[0]


def test_stream_recovers_cleanly_when_provider_rejects_reasoning_none(monkeypatch):
    # When a strict provider rejects reasoning_effort="none" on fallback with HTTP 400,
    # it must NOT leak a raw HTTP 400; it should strip reasoning and continue cleanly.
    strict_calls: list[dict] = []

    def strict_handler(request: httpx.Request) -> httpx.Response:
        body_json = json.loads(request.content)
        strict_calls.append(body_json)
        if body_json.get("reasoning_effort") == "none":
            return httpx.Response(400, json={"error": {"message": "Invalid reasoning_effort value: none"}})
        if len(strict_calls) == 1:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse(*[delta("", reasoning="loop " * 20) for _ in range(30)]),
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse(delta("recovered"), delta("", "stop")),
        )

    patch_client(monkeypatch, strict_handler)
    result = asyncio.run(
        chat_completion(config(), [{"role": "user", "content": "x"}], max_tokens=200, on_delta=lambda *a, **k: None)
    )
    assert result["content"] == "recovered"
    assert "reasoning_effort" not in strict_calls[-1]


def test_stream_handles_split_think_tags_across_chunks(monkeypatch):
    seen: list[tuple[str, bool]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = sse(
            delta("<th"),
            delta("ink>deep "),
            delta("thought</"),
            delta('think>{"ok": true}'),
            delta("", "stop"),
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    patch_client(monkeypatch, handler)
    result = asyncio.run(
        chat_completion(
            config(),
            [{"role": "user", "content": "x"}],
            max_tokens=200,
            on_delta=lambda text, reasoning=False: seen.append((text, reasoning)),
        )
    )
    assert result["content"] == '{"ok": true}'
    reasoning_text = "".join(t for t, r in seen if r)
    assert "deep thought" in reasoning_text


def test_stream_detects_degenerate_reasoning_loop_before_cap(monkeypatch):
    """A stuck repetition loop inside reasoning aborts early instead of waiting for 32k tokens."""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body_json = json.loads(request.content)
        if body_json.get("reasoning_effort") == "none":
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse(delta("clean answer"), delta("", "stop")),
            )
        # Emit ~3,000 tokens of identical looping reasoning (far below 32,000 cap!)
        chunk = "Need check palette and typography and schema again carefully. " * 2
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse(*[delta("", reasoning=chunk) for _ in range(120)]),
        )

    patch_client(monkeypatch, handler)
    result = asyncio.run(
        chat_completion(config(), [{"role": "user", "content": "x"}], max_tokens=128000, on_delta=lambda *a, **k: None)
    )
    assert result["content"] == "clean answer"
    assert calls == 2


def test_test_connection_succeeds_on_binary_reasoning_model(monkeypatch):
    from studio.provider import test_connection

    def handler(request: httpx.Request) -> httpx.Response:
        body_json = json.loads(request.content)
        if body_json.get("reasoning_effort") == "none":
            return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": ""}, "finish_reason": "length"}]})

    patch_client(monkeypatch, handler)
    res = asyncio.run(test_connection(ProviderSettings(URL, "hy4", "key", False, reasoning_effort="medium")))
    assert res["ok"] is True

