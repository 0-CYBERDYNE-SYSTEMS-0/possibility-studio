"""Offline integration tests for adaptive model meta-settings, reasoning recovery, auto-continue & /continue."""
from __future__ import annotations

import asyncio
import json

import httpx
from fastapi.testclient import TestClient

from studio import app as core
from studio import model_meta
from studio.provider import ProviderError, ProviderSettings, chat_completion
from test_progress import delta, patch_client, sse
from test_workflow import ORIGIN, configure_provider, wait_for_operation

VALID_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'><title>Recovered</title>"
    "<style>body{margin:0;padding:24px;font-family:system-ui,sans-serif;background:#f7f4ee;color:#1b1a17;}</style>"
    "</head><body><main data-component='hero'><h1>Finished cleanly</h1><p>Complete standalone page.</p></main>"
    "</body></html>"
)


def _headers(key: str | None = None) -> dict[str, str]:
    out = {"Origin": ORIGIN}
    if key:
        out["Idempotency-Key"] = key
    return out


def _directions_payload() -> dict:
    return {
        "directions": [
            {
                "id": f"dir-{i}",
                "title": f"Direction {i}",
                "thesis": f"Thesis {i}",
                "axis": f"Axis {i}",
                "benefit": f"Benefit {i}",
                "tradeoff": f"Tradeoff {i}",
                "behavior_assumption": f"Assumption {i}",
                "signature": f"Signature {i}",
                "techniques": ["CSS grid", "Typography"],
                "palette": [
                    {"name": "Ground", "hex": "#F7F4EE"},
                    {"name": "Ink", "hex": "#1B1A17"},
                    {"name": "Accent", "hex": "#C75537"},
                    {"name": "Muted", "hex": "#6E695F"},
                ],
                "type": {"display": "Georgia, serif", "body": "system-ui, sans-serif"},
            }
            for i in (1, 2, 3)
        ]
    }


def test_model_recommendations_and_compat_memory_endpoints(tmp_path):
    app = core.create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        # DeepSeek flash on Command Code gets safe bounded defaults
        r = client.get(
            "/api/model-recommendations",
            params={
                "provider_url": "https://api.commandcode.ai/provider/v1/chat/completions",
                "model": "deepseek/deepseek-v4.1-flash",
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["family"] == "deepseek-flash"
        assert body["reasoning_effort"] == "none"
        assert body["reasoning_cap_tokens"] <= 6000
        assert body["code_max_tokens"] == 32000
        assert body["learned"] is False

        # Save learned compat override and verify recommendations reflect it
        model_meta.save_compat(
            tmp_path,
            "https://api.commandcode.ai/provider/v1/chat/completions",
            "deepseek/deepseek-v4.1-flash",
            drop_json_schema=True,
            reasoning_effort_override="none",
            last_reason="auto-recovered from reasoning loop",
        )
        r2 = client.get(
            "/api/model-recommendations",
            params={
                "provider_url": "https://api.commandcode.ai/provider/v1/chat/completions",
                "model": "deepseek/deepseek-v4.1-flash",
            },
        )
        body2 = r2.json()
        assert body2["learned"] is True
        assert body2["compat"]["drop_json_schema"] is True

        # Reset compat requires exact Origin
        assert (
            client.delete(
                "/api/model-compat",
                params={
                    "provider_url": "https://api.commandcode.ai/provider/v1/chat/completions",
                    "model": "deepseek/deepseek-v4.1-flash",
                },
            ).status_code
            == 403
        )
        cleared = client.delete(
            "/api/model-compat",
            headers=_headers(),
            params={
                "provider_url": "https://api.commandcode.ai/provider/v1/chat/completions",
                "model": "deepseek/deepseek-v4.1-flash",
            },
        )
        assert cleared.status_code == 200 and cleared.json()["cleared"] is True


def test_deepseek_gateway_fallback_disables_thinking_drops_schema_and_learns(monkeypatch):
    sent: list[dict] = []
    learned_events: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        # Simulate a DeepSeek gateway that loops while thinking isn't disabled & json_schema is strict
        if body.get("thinking") == {"type": "disabled"} and "response_format" not in body:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse(delta(json.dumps({"html": VALID_HTML, "requirements": [], "assumptions": []})), delta("", "stop")),
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse(*[delta("", reasoning="thinking step " * 250) for _ in range(12)]),
        )

    patch_client(monkeypatch, handler)
    cfg = ProviderSettings(
        "https://api.commandcode.ai/provider/v1/chat/completions",
        "deepseek/deepseek-v4.1-flash",
        "key",
        False,
        code_max_tokens=128000,
        reasoning_effort="medium",
    )
    result = asyncio.run(
        chat_completion(
            cfg,
            [{"role": "system", "content": "Build HTML."}, {"role": "user", "content": "Go"}],
            max_tokens=128000,
            json_schema=core.ARTIFACT_FORMAT,
            on_delta=lambda *a, **k: None,
            recommended_cap=6000,
            reasoning_wire_style="deepseek",
            on_compat_learned=lambda patch: learned_events.append(patch),
        )
    )
    assert "Finished cleanly" in result["content"]
    assert len(sent) == 3  # medium -> low -> none (with thinking disabled & schema dropped)
    assert sent[-1]["thinking"] == {"type": "disabled"}
    assert "response_format" not in sent[-1]
    assert learned_events and learned_events[0]["drop_json_schema"] is True
    assert learned_events[0]["reasoning_effort_override"] == "none"


def test_auto_continue_seamlessly_finishes_truncated_html(monkeypatch):
    full_reply = json.dumps({"html": VALID_HTML, "requirements": [], "assumptions": []})
    cut_at = len(full_reply) // 2 + 25
    part1 = full_reply[:cut_at]
    # Include a 20-char echoed boundary overlap to verify _stitch_continuation deduplicates it!
    part2 = full_reply[cut_at - 20 :]

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse(delta(part1), delta("", "length")),
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse(delta(part2), delta("", "stop")),
        )

    patch_client(monkeypatch, handler)
    cfg = ProviderSettings("https://provider.example/v1/chat/completions", "test-model", "key", False, code_max_tokens=8000)
    result = asyncio.run(
        chat_completion(
            cfg,
            [{"role": "user", "content": "Build a page"}],
            max_tokens=8000,
            on_delta=lambda *a, **k: None,
            auto_continue=2,
        )
    )
    assert calls["n"] == 2
    assert json.loads(result["content"])["html"] == VALID_HTML


def test_operation_continue_endpoint_recovers_partial_and_reasoning_failures(tmp_path, monkeypatch):
    full_reply = json.dumps({"html": VALID_HTML, "requirements": [], "assumptions": []})
    cut_point = len(full_reply) // 2 + 10
    partial_prefix = full_reply[:cut_point]
    remaining_suffix = full_reply[cut_point - 18 :]

    mode = {"fail_mode": "output_limit"}
    observed_configs: list[ProviderSettings] = []

    async def fake_chat(config, messages, **kwargs):
        system = messages[0]["content"]
        if "exactly three materially different" in system:
            return {"content": json.dumps(_directions_payload()), "model": config.model}
        observed_configs.append(config)
        if mode["fail_mode"] == "output_limit":
            mode["fail_mode"] = "finish_continue"
            raise ProviderError(
                "The provider stopped at its output limit (4000 tokens).",
                partial_prefix,
                error_code="output_limit",
            )
        if mode["fail_mode"] == "finish_continue":
            # Verify assistant partial message was supplied for seamless continuation!
            assert any(m.get("role") == "assistant" and partial_prefix in str(m.get("content")) for m in messages)
            assert config.reasoning_effort == "none"
            assert config.code_max_tokens >= 32000
            return {"content": remaining_suffix, "model": config.model}
        if mode["fail_mode"] == "reasoning_limit":
            mode["fail_mode"] = "finish_safe_retry"
            raise ProviderError(
                "The model reasoned for about 6000 tokens without starting the answer, two times.",
                error_code="reasoning_limit",
            )
        assert config.reasoning_effort == "none"
        return {"content": full_reply, "model": config.model}

    async def fake_check(html_text):
        return {"status": "passed", "errors": [], "desktop": {"horizontal_overflow": False}, "narrow": {"horizontal_overflow": False}}

    monkeypatch.setattr(core, "chat_completion", fake_chat)
    monkeypatch.setattr(core, "browser_check", fake_check)

    app = core.create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        configure_provider(client, code_max_tokens=4000, reasoning_effort="medium")
        proj = client.post("/api/projects", headers=_headers(), json={"brief": "Recovery test"}).json()
        dir_op = client.post(
            f"/api/projects/{proj['id']}/directions",
            headers=_headers("rec-dir-1"),
            json={"steer": ""},
        ).json()["operation_id"]
        assert wait_for_operation(client, dir_op)["status"] == "succeeded"

        # Case 1: Prototype fails at output limit with partial_output -> continue_draft succeeds!
        alt1 = client.post(
            f"/api/projects/{proj['id']}/alternatives",
            headers=_headers("rec-alt-1"),
            json={"direction_operation_id": dir_op, "direction_id": "dir-1"},
        ).json()
        failed_op = wait_for_operation(client, alt1["operation_id"])
        assert failed_op["status"] == "failed"
        assert failed_op["has_partial"] is True
        assert failed_op["can_continue"] is True
        assert failed_op["continue_mode"] == "continue_draft"
        assert failed_op["error_code"] == "output_limit"

        # Missing Origin rejected
        assert client.post(
            f"/api/operations/{failed_op['id']}/continue",
            headers={"Idempotency-Key": "cont-no-origin"},
            json={},
        ).status_code == 403

        cont1 = client.post(
            f"/api/operations/{failed_op['id']}/continue",
            headers=_headers("cont-key-1"),
            json={"mode": "auto", "boost_tokens": True},
        )
        assert cont1.status_code == 202
        cont1_body = cont1.json()
        assert cont1_body["mode"] == "continue_draft"
        done1 = wait_for_operation(client, cont1_body["operation_id"])
        assert done1["status"] == "succeeded", done1.get("error")
        rev1 = client.get(f"/api/revisions/{done1['result']['revision_id']}").json()
        assert "Finished cleanly" in rev1["source_html"]

        # Case 2: Refine fails with reasoning_limit (no partial_output) -> retry_safe succeeds!
        mode["fail_mode"] = "reasoning_limit"
        ref = client.post(
            f"/api/revisions/{rev1['id']}/refine",
            headers=_headers("rec-ref-1"),
            json={"instruction": "Make header larger"},
        ).json()
        failed_ref = wait_for_operation(client, ref["operation_id"])
        assert failed_ref["status"] == "failed"
        assert failed_ref["has_partial"] is False
        assert failed_ref["can_continue"] is True
        assert failed_ref["continue_mode"] == "retry_safe"
        assert failed_ref["error_code"] == "reasoning_limit"

        cont2 = client.post(
            f"/api/operations/{failed_ref['id']}/continue",
            headers=_headers("cont-key-2"),
            json={},
        )
        assert cont2.status_code == 202
        assert cont2.json()["mode"] == "retry_safe"
        done2 = wait_for_operation(client, cont2.json()["operation_id"])
        assert done2["status"] == "succeeded", done2.get("error")

        # Conflicting Idempotency-Key reuse on /continue with different options MUST 409!
        conflict = client.post(
            f"/api/operations/{failed_ref['id']}/continue",
            headers=_headers("cont-key-2"),
            json={"reasoning_effort": "low", "boost_tokens": False},
        )
        assert conflict.status_code == 409

        # Exact Idempotency-Key replay after completion MUST return 202 existing!
        replay = client.post(
            f"/api/operations/{failed_ref['id']}/continue",
            headers=_headers("cont-key-2"),
            json={},
        )
        assert replay.status_code == 202
        assert replay.json()["status"] == "existing"
        assert replay.json()["operation_id"] == cont2.json()["operation_id"]


def test_auto_continue_replaces_if_model_restarts_from_scratch(monkeypatch):
    full_reply = json.dumps({"html": VALID_HTML, "requirements": [], "assumptions": []})
    half = full_reply[: max(260, len(full_reply) // 2)]
    calls = {"n": 0}

    def handler_restart(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(delta(half), delta("", "length")))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(delta(full_reply), delta("", "stop")))

    patch_client(monkeypatch, handler_restart)
    cfg = ProviderSettings("https://provider.example/v1/chat/completions", "test-model", "key", False, code_max_tokens=8000)
    res = asyncio.run(
        chat_completion(cfg, [{"role": "user", "content": "Build"}], max_tokens=8000, on_delta=lambda *a, **k: None, auto_continue=2)
    )
    assert json.loads(res["content"])["html"] == VALID_HTML


def test_auto_continue_preserves_pass1_draft_on_continuation_timeout(monkeypatch):
    full_reply = json.dumps({"html": VALID_HTML, "requirements": [], "assumptions": []})
    half = full_reply[: max(260, len(full_reply) // 2)]
    calls_to = {"n": 0}

    def handler_timeout(request: httpx.Request) -> httpx.Response:
        calls_to["n"] += 1
        if calls_to["n"] == 1:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(delta(half), delta("", "length")))
        raise httpx.ReadTimeout("timed out during continuation")

    patch_client(monkeypatch, handler_timeout)
    cfg = ProviderSettings("https://provider.example/v1/chat/completions", "test-model", "key", False, code_max_tokens=8000)
    try:
        asyncio.run(
            chat_completion(cfg, [{"role": "user", "content": "Build"}], max_tokens=8000, on_delta=lambda *a, **k: None, auto_continue=2)
        )
        raise AssertionError("Expected ProviderError")
    except ProviderError as exc:
        assert exc.error_code == "output_limit"
        assert exc.partial == half


def test_learned_compat_applies_to_default_effort(monkeypatch):
    sent_a: list[dict] = []

    def handler_a(request: httpx.Request) -> httpx.Response:
        sent_a.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(delta("ok"), delta("", "stop")))

    patch_client(monkeypatch, handler_a)
    cfg_default = ProviderSettings("https://api.commandcode.ai/provider/v1/chat/completions", "deepseek/deepseek-v4.1-flash", "key", False, reasoning_effort="")
    asyncio.run(
        chat_completion(
            cfg_default,
            [{"role": "user", "content": "Hi"}],
            max_tokens=4000,
            on_delta=lambda *a, **k: None,
            compat={"reasoning_effort_override": "none", "reasoning_wire_style": "deepseek"},
        )
    )
    assert sent_a[0].get("reasoning_effort") == "none"
    assert sent_a[0].get("thinking") == {"type": "disabled"}


def test_thinking_400_strips_vendor_flag_and_keeps_json_schema(monkeypatch):
    sent_b: list[dict] = []
    learned_b: list[dict] = []

    def handler_b(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent_b.append(body)
        if "thinking" in body:
            return httpx.Response(400, json={"error": {"message": "Unknown parameter: thinking"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(delta('{"ok":true}'), delta("", "stop")))

    patch_client(monkeypatch, handler_b)
    cfg_none = ProviderSettings("https://api.example.test/v1/chat/completions", "deepseek/deepseek-v4.1-flash", "key", False, reasoning_effort="none")
    asyncio.run(
        chat_completion(
            cfg_none,
            [{"role": "user", "content": "Hi"}],
            max_tokens=4000,
            json_schema={"name": "t", "schema": {"type": "object"}},
            on_delta=lambda *a, **k: None,
            reasoning_wire_style="deepseek",
            on_compat_learned=lambda patch: learned_b.append(patch),
        )
    )
    assert len(sent_b) == 2
    assert "response_format" in sent_b[1]
    assert "thinking" not in sent_b[1]
    assert learned_b and learned_b[0].get("drop_json_schema") is not True
    assert learned_b[0].get("reasoning_wire_style") == "openai"


def test_nonstreaming_auto_continue_is_metered_and_validation_failure_uses_retry_safe(tmp_path, monkeypatch):
    sections = "".join(f"<p>Paragraph number {i} with unique architectural notes.</p>" for i in range(1, 10))
    padded_html = VALID_HTML.replace("<p>Complete standalone page.</p>", sections)
    full_reply = json.dumps({"html": padded_html, "requirements": [], "assumptions": []})
    cut = max(250, len(full_reply) // 2)
    observed_attempts: list[int] = []

    class FakeObserver:
        def before_attempt(self, attempt_no, payload):
            observed_attempts.append(attempt_no)
            return f"a-{attempt_no}"

        def after_attempt(self, handle, **kwargs):
            pass

    calls = {"n": 0}

    def handler_ns(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(request.content)
        if "thinking" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: thinking"}})
        if calls["n"] == 1:
            return httpx.Response(200, json={"choices": [{"message": {"content": full_reply[:cut]}, "finish_reason": "length"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": full_reply[cut:]}, "finish_reason": "stop"}]})

    patch_client(monkeypatch, handler_ns)
    cfg = ProviderSettings("https://provider.example/v1/chat/completions", "test-model", "key", False, code_max_tokens=8000)
    res = asyncio.run(
        chat_completion(cfg, [{"role": "user", "content": "Build"}], max_tokens=8000, auto_continue=2, attempt_observer=FakeObserver())
    )
    assert json.loads(res["content"])["html"] == padded_html
    assert len(observed_attempts) >= 2

    # Subcase B: HTML validation failure with closed JSON in partial_output -> continue_mode MUST be retry_safe!
    from studio.store import connect, now

    app = core.create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        stamp = now()
        with connect(tmp_path, immediate=True) as db:
            db.execute("INSERT INTO projects(id,title,brief,reference_intent,created_at,updated_at) VALUES('p1','T','B','inspire',?,?)", (stamp, stamp))
            db.execute(
                """INSERT INTO operations(
                       id, idempotency_key, fingerprint, project_id, alternative_id, kind, status,
                       request_json, result_json, error, partial_output, created_at, updated_at
                   ) VALUES('op-inv','k-inv','fp-inv','p1',NULL,'prototype','failed','{}',
                            '{"error_code":"invalid_artifact"}','Did not pass validation',
                            '{"html":"<!doctype html><body><form></form></body></html>"}',?,?)""",
                (stamp, stamp),
            )
        op_pub = client.get("/api/operations/op-inv").json()
        assert op_pub["can_continue"] is True
        assert op_pub["continue_mode"] == "retry_safe"

