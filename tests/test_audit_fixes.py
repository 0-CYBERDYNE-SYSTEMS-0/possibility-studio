from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path

import pytest

from studio import app as app_module
from studio import artifact, assets, checks, enhance, provider, review, skills, store, theme
from test_skills import build_revision
from test_workflow import client, configure_provider, same_origin  # noqa: F401


# ---------------------------------------------------------------------------
# 1. Holistic adaptive creative pipelines
# ---------------------------------------------------------------------------


def test_enhance_brief_has_no_editorial_dogma():
    for level in ("subtle", "bold", "extreme"):
        prompt = enhance.system_prompt("brief", level).lower()
        assert "three colors" not in prompt
        assert "one accent" not in prompt
        assert "warm paper" not in prompt
        assert "monochrome" not in prompt
        assert "three" in prompt  # preserves room for 3 distinct directions
    assert "at most 250 words" in enhance.system_prompt("brief", "bold").lower()


def test_enhance_edit_grounding_includes_brief_and_live_tokens():
    html = """<!doctype html><html><head><style>
    :root { --bg: #0f172a; --accent: #38bdf8; }
    </style></head><body><section data-component="hero">Hi</section></body></html>"""
    direction = {
        "title": "Deep Sea Console",
        "thesis": "Sonar telemetry on dark glass.",
        "signature": "Live depth sweep ring",
        "palette": ["#0f172a", "#38bdf8"],
        "type": {"display": "ui-monospace", "body": "system-ui"},
    }
    ctx = enhance.grounding(direction, html, ["Tighten typography"], brief="Build an oceanography tool")
    assert "Build an oceanography tool" in ctx
    assert "Deep Sea Console" in ctx
    assert '"--bg": "#0f172a"' in ctx
    assert '"--accent": "#38bdf8"' in ctx
    assert "Named parts (data-component): hero" in ctx
    assert "<section" not in ctx


def test_directions_prompt_no_example_anchoring_and_respects_intent(client, monkeypatch):
    configure_provider(client)
    seen_calls: list[list[dict]] = []

    async def fake_chat(config, messages, *, max_tokens, json_schema=None, on_delta=None):
        seen_calls.append(messages)
        return {
            "content": json.dumps(
                {
                    "directions": [
                        {
                            "title": f"Concept {i}",
                            "thesis": "Distinct thesis.",
                            "axis": "Distinct axis",
                            "benefit": "Clear benefit.",
                            "tradeoff": "Clear tradeoff.",
                            "behavior_assumption": "Inferred behavior.",
                            "signature": "One defining move.",
                            "techniques": ["CSS grid"],
                            "palette": ["#111111", "#eeeeee", "#cc4422", "#335577"],
                            "type": {"display": "Georgia, serif", "body": "system-ui, sans-serif"},
                        }
                        for i in range(1, 4)
                    ]
                }
            ),
            "model": "offline-model",
        }

    monkeypatch.setattr(app_module, "chat_completion", fake_chat)

    created = client.post(
        "/api/projects",
        headers=same_origin(),
        json={"title": "Badge Study", "brief": "Recreate this badge", "reference_intent": "reconstruct"},
    )
    assert created.status_code == 201
    pid = created.json()["id"]

    op_resp = client.post(
        f"/api/projects/{pid}/directions",
        headers={**same_origin(), "Idempotency-Key": "dir-k1"},
        json={"steer": "Use crisp vector lines"},
    )
    assert op_resp.status_code == 202
    assert seen_calls, "Expected directions call"
    sys_prompt = seen_calls[0][0]["content"]
    user_prompt = seen_calls[0][1]["content"]
    user_text = user_prompt if isinstance(user_prompt, str) else " ".join(
        p.get("text", "") for p in user_prompt if isinstance(p, dict)
    )
    assert "creative director" in sys_prompt.lower()
    assert "exactly three materially different" in sys_prompt.lower()
    assert not re.search(r"#[0-9a-f]{6}", sys_prompt, re.I)
    assert "Use crisp vector lines" in user_text


def test_clean_type_accepts_full_stacks_with_dots_and_underscores():
    long_stack = (
        ".AppleSystemUIFont, 'SF Pro Display', ui-sans-serif, -apple-system, "
        "BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
    )
    cleaned = app_module._clean_type({"display": long_stack, "body": "ui_monospace, Menlo, monospace"})
    assert cleaned is not None
    assert cleaned["display"] == long_stack
    assert cleaned["body"] == "ui_monospace, Menlo, monospace"
    assert app_module._clean_type({"display": "Arial; background: red", "body": "serif"}) is None


def test_feature_requests_avoids_video_game_and_negation_false_positives():
    wants_3d, wants_video = app_module._feature_requests("A playable retro video game inspired by Choplifter")
    assert wants_video is False
    assert wants_3d is False

    wants_3d_css, _ = app_module._feature_requests("A card with CSS 3D flip and no WebGL")
    assert wants_3d_css is False

    wants_3d_real, wants_video_real = app_module._feature_requests(
        "An interactive WebGL turntable with a looping background video"
    )
    assert wants_3d_real is True
    assert wants_video_real is True

    wants_3d_lineage, _ = app_module._feature_requests(
        "A static poster",
        history=["Keep it crisp", "Add a real Three.js 3D globe", "Adjust typography"],
    )
    assert wants_3d_lineage is True


def test_extract_json_html_field_recovers_truncated_json():
    raw = '{"html": "<!DOCTYPE html><html><body><h1>Saved</h1></body></html>", "requirements": ['
    extracted = app_module._extract_json_html_field(raw)
    assert extracted is not None
    assert extracted.startswith("<!DOCTYPE html>")
    assert "<h1>Saved</h1>" in extracted


# ---------------------------------------------------------------------------
# 2. Theme extraction (PRNG seed bug fix)
# ---------------------------------------------------------------------------


def test_theme_ignores_js_prng_seeds_keeps_real_js_colors():
    html = """<!doctype html><html><head><style>
    :root { --paper: #f4efe6; }
    </style></head><body><script>
    function mulberry32(a) { return a; }
    const rng = mulberry32(0x5EED1A);
    const grain = makeGrainTile(0xC0FFEE);
    const hashSeed = 0xBEEF01;
    const skyTint = 0x336699;
    const mat = new THREE.MeshStandardMaterial({ color: 0xAABBCC });
    </script></body></html>"""
    parsed = theme.parse_theme(html)
    literal_values = {item["value"].lower() for item in parsed["literals"]}
    assert "#5eed1a" not in literal_values
    assert "#c0ffee" not in literal_values
    assert "#beef01" not in literal_values
    assert "#336699" in literal_values
    assert "#aabbcc" in literal_values


# ---------------------------------------------------------------------------
# 3. Validator, checks, skills, and review fixes
# ---------------------------------------------------------------------------


def test_validate_html_scopes_fetch_and_url_checks():
    prose_html = """<!doctype html><html><head><title>API Docs</title><style>
    body { color: #111; }
    </style></head><body>
    <h1>How fetch() works</h1>
    <p>Never call window.open() or @import url("https://example.com") in prose either.</p>
    </body></html>"""
    artifact.validate_html(prose_html)  # should NOT raise

    bad_script = """<!doctype html><html><head><title>Bad</title></head><body>
    <script>fetch("https://evil.example/data");</script></body></html>"""
    with pytest.raises(ValueError):
        artifact.validate_html(bad_script)

    bad_style = """<!doctype html><html><head><title>Bad</title><style>
    @import url("https://fonts.googleapis.com/css2?family=Inter");
    </style></head><body>Hi</body></html>"""
    with pytest.raises(ValueError):
        artifact.validate_html(bad_style)


def test_preview_html_handles_missing_head_tag():
    bare = "<!doctype html><html><body><p>Hello</p></body></html>"
    rendered = artifact.preview_html(bare)
    assert "possibility-studio-pick" in rendered
    assert "possibility-studio-escape" in rendered


def test_checks_fallback_pattern_tightened():
    pat = re.compile(checks.FALLBACK_PATTERN, re.I)
    assert pat.search("Unavailable") is None
    assert pat.search("Out of stock · unavailable") is None
    assert pat.search("WebGL unavailable on this device") is not None
    assert pat.search("Renderer could not start") is not None


def test_skills_secret_scan_allows_plain_english_blocks_real_secrets(tmp_path: Path):
    markers = skills.secret_markers("sk-live-secret-999999999999", "http://localhost:11434/v1/chat/completions", tmp_path)
    clean_text = (
        "This design covers the authorization screen for a bearer of a library card.\n"
        "Preview locally at http://localhost:8310 or http://127.0.0.1:8310.\n"
    )
    assert skills.has_secret(clean_text, markers) is False
    assert skills.has_secret("Authorization: Bearer sk-1234567890abcdefghij12345", markers) is True
    assert skills.has_secret("api_key = sk-proj-abcdefghijklmnop1234567890", markers) is True

    # Short fenced code snippet shouldn't falsely trigger leaks_source
    source = (
        "<!doctype html><html><head><style>"
        ".card { padding: 12px; border: 1px solid #222; background: #fff; }"
        "</style></head><body><div class='card'>Hello</div></body></html>"
    )
    md = "# Skill\n\n```css\n.card { padding: 12px; border: 1px solid #222; background: #fff; }\n```\n"
    assert skills.leaks_source(md, source) is False


def test_review_superseded_criteria_and_empty_improvements_on_ship(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    # Configure separate review_model while main vision_supported=False
    put = client.put(
        "/api/settings",
        headers=same_origin(),
        json={
            "provider_url": "https://openrouter.ai/api/v1/chat/completions",
            "model": "text-only-builder",
            "vision_supported": False,
            "review_enabled": True,
            "review_model": "vision-judge-1",
            "code_max_tokens": 12000,
            "request_timeout": 180,
        },
    )
    assert put.status_code == 200

    # Pre-seed an older criterion that will be superseded
    with store.connect(client.app.state.data_dir, immediate=True) as db:
        rev_row = db.execute("SELECT alternative_id FROM revisions WHERE id = ?", (revision_id,)).fetchone()
        alt_id = rev_row["alternative_id"]
        db.execute(
            "INSERT INTO alternative_criteria(alternative_id, criteria_json, updated_at) VALUES (?, ?, ?)",
            (
                alt_id,
                json.dumps([{"id": "c1", "text": "Use neon pink background", "area": "visual", "source": "brief"}]),
                "2026-01-01T00:00:00Z",
            ),
        )

    async def fake_capture_shots(source: str, out_dir: Path):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "0.jpg").write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9")
        return [{"label": "Desktop 1280x800", "file": "0.jpg"}]

    async def fake_chat(config, messages, *, max_tokens, json_schema=None, on_delta=None):
        assert config.model == "vision-judge-1"
        if on_delta:
            on_delta("{", False)
        return {
            "content": json.dumps(
                {
                    "score": 9.2,
                    "verdict": "ship",
                    "summary": "Clean, cohesive, ready to ship.",
                    "criteria_added": [{"text": "Readable warm editorial layout", "source": "edit"}],
                    "criteria_superseded": ["Use neon pink background"],
                    "verdicts": [
                        {
                            "criterion": "Readable warm editorial layout",
                            "status": "pass",
                            "evidence": "Desktop shot shows clear contrast.",
                            "area": "visual",
                        }
                    ],
                    "craft": [
                        {"dimension": d, "score": 5, "note": "Strong."}
                        for d in review.DIMENSIONS
                    ],
                    "improvements": [],
                }
            ),
            "model": "vision-judge-1",
        }

    monkeypatch.setattr(review, "capture_shots", fake_capture_shots)
    monkeypatch.setattr(app_module, "chat_completion", fake_chat)

    resp = client.post(f"/api/revisions/{revision_id}/review", headers=same_origin(), json={})
    assert resp.status_code in (200, 202), resp.text

    got = client.get(f"/api/revisions/{revision_id}/review")
    assert got.status_code == 200
    body = got.json()
    assert body["status"] == "ready"
    assert body["verdict"] == "ship"
    assert body["improvements"] == []
    assert body["model"] == "vision-judge-1"
    with store.connect(client.app.state.data_dir) as db:
        crit_row = db.execute("SELECT criteria_json FROM alternative_criteria WHERE alternative_id = ?", (alt_id,)).fetchone()
        saved_texts = [c["text"] for c in json.loads(crit_row["criteria_json"])]
        assert "Use neon pink background" not in saved_texts
        assert "Readable warm editorial layout" in saved_texts


# ---------------------------------------------------------------------------
# 4. Provider URL normalization, errors, streaming <think>/reasoning_details, presets
# ---------------------------------------------------------------------------


def test_normalize_provider_url():
    assert provider.normalize_provider_url("https://api.openai.com/v1") == "https://api.openai.com/v1/chat/completions"
    assert provider.normalize_provider_url("https://api.openai.com/v1/") == "https://api.openai.com/v1/chat/completions"
    assert provider.normalize_provider_url("http://localhost:11434") == "http://localhost:11434/v1/chat/completions"
    assert provider.normalize_provider_url("http://127.0.0.1:1234/") == "http://127.0.0.1:1234/v1/chat/completions"
    assert provider.normalize_provider_url("https://openrouter.ai/api/v1/chat/completions") == "https://openrouter.ai/api/v1/chat/completions"
    assert (
        provider.normalize_provider_url("https://generativelanguage.googleapis.com/v1beta/openai")
        == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )


def test_http_error_message_actionable_and_scrubbed():
    msg_401 = provider._http_error_message(
        401, '{"error":{"message":"Invalid key sk-secret123456789012345"}}', "sk-secret123456789012345"
    )
    assert "401" in msg_401
    assert "sk-secret" not in msg_401
    assert "api key" in msg_401.lower()

    msg_402 = provider._http_error_message(402, '{"error":{"message":"Insufficient credits"}}', "")
    assert "402" in msg_402 and "credit" in msg_402.lower()

    msg_429 = provider._http_error_message(429, '{"error":{"message":"Rate limit"}}', "")
    assert "429" in msg_429 and "rate" in msg_429.lower()


def test_stream_handles_think_tags_and_reasoning_details(monkeypatch):
    lines = [
        'data: {"choices":[{"delta":{"reasoning_details":[{"text":"Plan 1."}]}}]}',
        'data: {"choices":[{"delta":{"content":"<think>Plan 2.</think>{\\"ok\\": true}"}}]}',
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ]

    class FakeResp:
        status_code = 200
        headers = {"content-type": "text/event-stream"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            for line in lines:
                yield line

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, *args, **kwargs):
            return FakeResp()

    monkeypatch.setattr(provider.httpx, "AsyncClient", FakeClient)
    seen_reasoning: list[str] = []
    seen_content: list[str] = []

    def on_delta(text: str, reasoning: bool = False):
        (seen_reasoning if reasoning else seen_content).append(text)

    cfg = provider.ProviderSettings(
        provider_url="https://api.openai.com/v1/chat/completions",
        model="demo-model",
        api_key="sk-demo",
        vision_supported=False,
    )
    status_code, content, finish_reason, _ = asyncio.run(
        provider._post_stream(cfg, {}, {"model": "demo-model", "messages": []}, on_delta)
    )
    assert status_code == 200
    assert finish_reason == "stop"
    assert content == '{"ok": true}'
    assert any("Plan 1." in chunk for chunk in seen_reasoning)
    assert any("Plan 2." in chunk for chunk in seen_reasoning)


def test_provider_presets_include_mainstream_providers():
    preset_ids = {p["id"] for p in provider.PROVIDER_PRESETS}
    for expected in ("openrouter", "openai", "gemini", "deepseek", "ollama", "lm-studio"):
        assert expected in preset_ids


# ---------------------------------------------------------------------------
# 5. Backend CRUD, cancel, unsaved provider-models, settings test, WAL, assets
# ---------------------------------------------------------------------------


def test_health_reports_browser_checks_and_frame_ancestors_header(client):
    health = client.get("/api/health")
    assert health.status_code == 200
    data = health.json()
    assert "browser_checks_available" in data
    assert isinstance(data["browser_checks_available"], bool)

    index = client.get("/")
    assert index.status_code == 200
    assert index.headers.get("x-frame-options") == "DENY"
    assert "frame-ancestors 'none'" in index.headers.get("content-security-policy", "")


def test_project_patch_and_delete_crud(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    projects = client.get("/api/projects").json()["projects"]
    assert len(projects) == 1
    proj = projects[0]
    assert proj["revision_count"] >= 1
    assert proj["active_operations"] == 0
    pid = proj["id"]

    # Patch title and brief
    patched = client.patch(
        f"/api/projects/{pid}",
        headers=same_origin(),
        json={"title": "Renamed Study", "brief": "Updated detailed creative brief."},
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Renamed Study"
    assert patched.json()["brief"] == "Updated detailed creative brief."

    # Active operation blocks delete with 409
    with store.connect(client.app.state.data_dir, immediate=True) as db:
        db.execute(
            """INSERT INTO operations(id, project_id, kind, status, stage, idempotency_key, fingerprint, request_json, created_at, updated_at)
               VALUES ('op-active', ?, 'refine', 'running', 'generating', 'idem-active', 'fp-active', '{}', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
            (pid,),
        )
    blocked = client.delete(f"/api/projects/{pid}", headers=same_origin())
    assert blocked.status_code == 409

    # Cancel active op, then delete succeeds
    cancelled = client.post("/api/operations/op-active/cancel", headers=same_origin())
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "interrupted"

    deleted = client.delete(f"/api/projects/{pid}", headers=same_origin())
    assert deleted.status_code == 200
    assert client.get(f"/api/projects/{pid}").status_code == 404
    assert client.get(f"/api/revisions/{revision_id}").status_code == 404


def test_post_provider_models_accepts_unsaved_url_and_normalizes(client, monkeypatch):
    seen = {}

    async def fake_list_models(url, api_key="", *, force_refresh=False):
        seen.update(url=url, api_key=api_key, force_refresh=force_refresh)
        return [{"id": "gpt-4o", "name": "GPT-4o", "vision": True}]

    monkeypatch.setattr(app_module, "list_models", fake_list_models)
    resp = client.post(
        "/api/provider-models",
        headers=same_origin(),
        json={"provider_url": "https://api.openai.com/v1", "api_key": "sk-temp-123", "refresh": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["normalized_url"] == "https://api.openai.com/v1/chat/completions"
    assert body["models"] == [{"id": "gpt-4o", "name": "GPT-4o", "vision": True}]
    assert seen["api_key"] == "sk-temp-123"
    assert seen["force_refresh"] is True

    # Cross-origin blocked
    cross = client.post(
        "/api/provider-models",
        headers={"Origin": "https://evil.example"},
        json={"provider_url": "https://api.openai.com/v1"},
    )
    assert cross.status_code == 403


def test_settings_test_endpoint_uses_unsaved_values_without_saving(client, monkeypatch):
    async def fake_test_connection(config):
        assert config.provider_url == "https://api.openai.com/v1/chat/completions"
        assert config.model == "gpt-4.1"
        assert config.api_key == "sk-unsaved-probe"
        return {"ok": True, "model": "gpt-4.1", "latency_ms": 142}

    monkeypatch.setattr(app_module, "test_connection", fake_test_connection)
    resp = client.post(
        "/api/settings/test",
        headers=same_origin(),
        json={
            "provider_url": "https://api.openai.com/v1",
            "model": "gpt-4.1",
            "api_key": "sk-unsaved-probe",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["model"] == "gpt-4.1"
    assert data["latency_ms"] == 142
    assert data["normalized_url"] == "https://api.openai.com/v1/chat/completions"

    # Persisted settings remain untouched
    saved = client.get("/api/settings").json()
    assert saved["key_configured"] is False
    assert saved["provider_url"] == ""


def test_html_export_uses_slugged_filename(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    resp = client.get(f"/api/revisions/{revision_id}/export")
    assert resp.status_code == 200
    disp = resp.headers.get("content-disposition", "")
    assert ".html" in disp
    assert "-v1.html" in disp


def test_sqlite_wal_mode_enabled(tmp_path: Path):
    store.init_db(tmp_path)
    with store.connect(tmp_path) as db:
        mode = db.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"


def test_render_assets_lazy_inlines_only_referenced_assets(tmp_path: Path):
    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
        b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    f1 = tmp_path / "used.png"
    f2 = tmp_path / "unused.png"
    f1.write_bytes(png)
    f2.write_bytes(png)
    id1 = "00000000-0000-0000-0000-000000000001"
    id2 = "00000000-0000-0000-0000-000000000002"
    digest = hashlib.sha256(png).hexdigest()
    snapshot = [
        {"id": id1, "name": "used.png", "media_type": "image/png", "path": "used.png", "size": len(png), "sha256": digest},
        {"id": id2, "name": "unused.png", "media_type": "image/png", "path": "unused.png", "size": len(png), "sha256": digest},
    ]
    html = f'<!doctype html><html><head></head><body><img src="studio-asset:{id1}"></body></html>'
    vendor = Path(app_module.__file__).resolve().parent / "static" / "vendor" / "studio-three.js"
    rendered = assets.render_assets(tmp_path, html, snapshot, vendor_path=vendor)
    assert "data:image/png;base64," in rendered
    assert id2 not in rendered

    # JPEG with trailing metadata bytes after FFD9 is accepted
    jpeg_trailing = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9EXTRA_EXIF"
    media_type, _ = assets.validate_asset("image/jpeg", "photo.jpg", jpeg_trailing)
    assert media_type == "image/jpeg"


def test_failed_refine_preserves_ready_status_on_alternative(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    with store.connect(client.app.state.data_dir) as db:
        alt_id = db.execute("SELECT alternative_id FROM revisions WHERE id = ?", (revision_id,)).fetchone()["alternative_id"]

    async def failing_chat(config, messages, *, max_tokens, json_schema=None, on_delta=None):
        raise provider.ProviderError("Simulated provider outage")

    monkeypatch.setattr(app_module, "chat_completion", failing_chat)
    resp = client.post(
        f"/api/revisions/{revision_id}/refine",
        headers={**same_origin(), "Idempotency-Key": "refine-fail-k1"},
        json={"instruction": "Make it brighter"},
    )
    assert resp.status_code == 202
    op_id = resp.json()["operation_id"]
    op = client.get(f"/api/operations/{op_id}").json()
    assert op["status"] == "failed"

    with store.connect(client.app.state.data_dir) as db:
        alt_status = db.execute("SELECT status FROM alternatives WHERE id = ?", (alt_id,)).fetchone()["status"]
    assert alt_status == "ready"


def test_preview_inspector_forwarding_and_dom_integrity():
    bare = "<!doctype html><html><head></head><body><section data-component='hero'>Hi</section></body></html>"
    rendered = artifact.preview_html(bare)
    assert "possibility-studio-command" in rendered
    assert "possibility-studio-step-rev" in rendered
    assert "pulsePick" in rendered

    static_dir = Path(app_module.__file__).resolve().parent / "static"
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    js = (static_dir / "app.js").read_text(encoding="utf-8")
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)), "Duplicate IDs in index.html"
    missing = set(re.findall(r'\$\(\s*"#([a-zA-Z0-9_-]+)"\s*\)', js)) - set(ids)
    assert not missing, f"Missing IDs in index.html: {sorted(missing)}"

