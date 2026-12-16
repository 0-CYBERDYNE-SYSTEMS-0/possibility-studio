"""Offline integration and security tests for Wave 2 superpowers."""
from __future__ import annotations

import asyncio
import json
import struct
import time
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from studio import app as core
from studio import shares as shares_mod
from studio.artifact import PREVIEW_CSP, validate_html
from studio.assets import render_assets
from studio.formatter import format_html
from tests.test_skills import build_revision, install_skill_mock, make_skill, skill_payload
from tests.test_workflow import ORIGIN, configure_provider as configure, wait_for_operation as wait_operation

SAMPLE_HTML_A = (
    "<!doctype html><html><head><meta charset='utf-8'><title>Studio A</title>"
    "<style>:root{--ink:#1b1a17;--bg:#f7f4ee;}body{background:var(--bg);color:var(--ink);}</style>"
    "</head><body><main data-component='hero'><h1 id='title'>Hello World</h1>"
    "<div id='wrap'><span>Nested</span></div><p id='dyn'></p></main>"
    "<script>document.getElementById('dyn').textContent='Runtime';</script></body></html>"
)

MINIFIED_HTML_V1 = (
    '<!doctype html><html><head><meta charset="utf-8"><title>Mini</title>'
    '<style>:root{--a:#111;--b:#fff}body{background:url("data:image/svg+xml;utf8,<svg></svg>");color:var(--a)}h1{font-size:32px}</style>'
    '</head><body><main><h1 id="h">Alpha</h1><pre>  keep   spaces\n  line2</pre></main>'
    '<script>const rx=/a;b/g;for(let i=0;i<3;i++){const t=`item ${i+1}`;if(rx.test(t)){console.log(t);}}</script></body></html>'
)

MINIFIED_HTML_V2 = MINIFIED_HTML_V1.replace("font-size:32px", "font-size:44px").replace("Alpha", "Beta")


def _headers(key: str | None = None) -> dict[str, str]:
    out = {"Origin": ORIGIN}
    if key:
        out["Idempotency-Key"] = key
    return out


def _make_woff2(payload_len: int = 64) -> bytes:
    total = max(48, payload_len)
    header = bytearray(total)
    header[0:4] = b"wOF2"
    struct.pack_into(">I", header, 8, total)
    return bytes(header)


def _make_mp3_id3() -> bytes:
    return b"ID3\x03\x00\x00\x00\x00\x00\x04\x00\x00\x00\x00"


def _make_mp3_sync() -> bytes:
    return b"\xff\xfb\x90\x00" + b"\x00" * 16


def _make_ogg() -> bytes:
    return b"OggS" + b"\x00" * 32


def _make_directions_reply() -> dict:
    return {
        "directions": [
            {
                "id": f"dir-{idx}",
                "title": f"Direction {idx}",
                "thesis": f"Thesis {idx}",
                "axis": f"Axis {idx}",
                "benefit": f"Benefit {idx}",
                "tradeoff": f"Tradeoff {idx}",
                "behavior_assumption": f"Assumption {idx}",
                "signature": f"Signature {idx}",
                "techniques": ["CSS grid", "Editorial hierarchy"],
                "palette": [
                    {"name": "Ground", "hex": "#F8F6F1"},
                    {"name": "Ink", "hex": "#1B1A17"},
                    {"name": "Accent", "hex": "#C75537"},
                    {"name": "Muted", "hex": "#6E695F"},
                ],
                "type": {"display": "Georgia, serif", "body": "system-ui, sans-serif"},
            }
            for idx in (1, 2, 3)
        ]
    }


def _wait_verification(client: TestClient, verification_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(f"/api/skill-verifications/{verification_id}")
        assert res.status_code == 200
        body = res.json()
        if body["status"] not in {"pending", "running"}:
            return body
        time.sleep(0.02)
    raise AssertionError("Skill verification did not finish in time.")


def test_parallel_batch_build_and_concurrency_setting(tmp_path, monkeypatch):
    active_now = 0
    peak_active = 0

    async def fake_chat(config, messages, **kwargs):
        nonlocal active_now, peak_active
        system = messages[0]["content"]
        if "exactly three materially different" in system:
            return {"content": json.dumps(_make_directions_reply()), "model": config.model}
        active_now += 1
        peak_active = max(peak_active, active_now)
        try:
            await asyncio.sleep(0.08)
            return {
                "content": json.dumps({
                    "html": SAMPLE_HTML_A,
                    "requirements": [{"request": "Hero", "status": "implemented", "detail": "Built"}],
                    "assumptions": ["Static"],
                }),
                "model": config.model,
            }
        finally:
            active_now -= 1

    async def fake_check(html_text):
        return {"status": "passed", "errors": [], "desktop": {"horizontal_overflow": False}, "narrow": {"horizontal_overflow": False}}

    monkeypatch.setattr(core, "chat_completion", fake_chat)
    monkeypatch.setattr(core, "browser_check", fake_check)

    app = core.create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        configure(client)
        s = client.get("/api/settings").json()
        assert s["max_concurrent_builds"] == 3

        bad = client.put(
            "/api/settings",
            headers=_headers(),
            json={
                "provider_url": "http://localhost:11434/v1/chat/completions",
                "model": "test-model",
                "vision_supported": False,
                "max_concurrent_builds": 5,
            },
        )
        assert bad.status_code == 422

        proj = client.post("/api/projects", headers=_headers(), json={"brief": "Batch parallel test"}).json()
        dir_op = client.post(
            f"/api/projects/{proj['id']}/directions",
            headers=_headers("dir-batch-1"),
            json={"steer": ""},
        ).json()["operation_id"]
        assert wait_operation(client, dir_op)["status"] == "succeeded"

        # Missing Origin must be rejected
        no_origin = client.post(
            f"/api/projects/{proj['id']}/alternatives/batch",
            headers={"Idempotency-Key": "batch-no-origin"},
            json={"direction_operation_id": dir_op, "direction_ids": ["dir-1", "dir-2", "dir-3"]},
        )
        assert no_origin.status_code == 403

        resp = client.post(
            f"/api/projects/{proj['id']}/alternatives/batch",
            headers=_headers("batch-key-1"),
            json={
                "direction_operation_id": dir_op,
                "direction_ids": ["dir-1", "dir-2", "dir-3"],
                "additional_instruction": "Keep crisp typography.",
            },
        )
        assert resp.status_code == 202
        items = resp.json()["items"]
        assert len(items) == 3
        assert all(item["status"] == "queued" for item in items)

        # Idempotent replay returns existing without duplicating
        replay = client.post(
            f"/api/projects/{proj['id']}/alternatives/batch",
            headers=_headers("batch-key-1"),
            json={
                "direction_operation_id": dir_op,
                "direction_ids": ["dir-1", "dir-2", "dir-3"],
                "additional_instruction": "Keep crisp typography.",
            },
        )
        assert replay.status_code == 202
        assert [i["operation_id"] for i in replay.json()["items"]] == [i["operation_id"] for i in items]
        assert all(i["status"] == "existing" for i in replay.json()["items"])

        for item in items:
            op = wait_operation(client, item["operation_id"])
            assert op["status"] == "succeeded"

        assert peak_active >= 2, f"Expected parallel execution, got peak_active={peak_active}"


def test_visual_tweaker_zero_llm_edits_and_guards(tmp_path, monkeypatch):
    async def fake_chat(config, messages, **kwargs):
        system = messages[0]["content"]
        if "exactly three materially different" in system:
            return {"content": json.dumps(_make_directions_reply()), "model": config.model}
        return {
            "content": json.dumps({
                "html": SAMPLE_HTML_A,
                "requirements": [],
                "assumptions": [],
            }),
            "model": config.model,
        }

    async def fake_check(html_text):
        return {"status": "passed", "errors": [], "desktop": {"horizontal_overflow": False}, "narrow": {"horizontal_overflow": False}}

    monkeypatch.setattr(core, "chat_completion", fake_chat)
    monkeypatch.setattr(core, "browser_check", fake_check)

    app = core.create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        configure(client)
        proj = client.post("/api/projects", headers=_headers(), json={"brief": "Visual tweak study"}).json()
        dir_op = client.post(
            f"/api/projects/{proj['id']}/directions",
            headers=_headers("tw-dir"),
            json={"steer": ""},
        ).json()["operation_id"]
        wait_operation(client, dir_op)
        alt = client.post(
            f"/api/projects/{proj['id']}/alternatives",
            headers=_headers("tw-alt"),
            json={"direction_operation_id": dir_op, "direction_id": "dir-1"},
        ).json()
        rev1_id = wait_operation(client, alt["operation_id"])["result"]["revision_id"]

        # Reject invalid CSS selector / injection
        bad_sel = client.post(
            f"/api/revisions/{rev1_id}/tweak",
            headers=_headers("tw-bad-sel"),
            json={"selector_path": "h1 { background: url(https://evil.test) }", "changes": {"font_size": "24px"}},
        )
        assert bad_sel.status_code == 422

        # Reject CSS injection in color value
        bad_val = client.post(
            f"/api/revisions/{rev1_id}/tweak",
            headers=_headers("tw-bad-val"),
            json={"selector_path": "h1#title", "changes": {"color": "url(https://evil.test)"}},
        )
        assert bad_val.status_code == 422

        # Reject non-leaf element text edit
        non_leaf = client.post(
            f"/api/revisions/{rev1_id}/tweak",
            headers=_headers("tw-non-leaf"),
            json={"selector_path": "div#wrap", "changes": {"text": "Overwrite container"}},
        )
        assert non_leaf.status_code == 422

        # Reject dynamic script-populated empty text element
        dyn_text = client.post(
            f"/api/revisions/{rev1_id}/tweak",
            headers=_headers("tw-dyn"),
            json={"selector_path": "p#dyn", "text_before": "Runtime", "changes": {"text": "New"}},
        )
        assert dyn_text.status_code == 422

        # Valid style + leaf text tweak (with HTML escaping check)
        ok = client.post(
            f"/api/revisions/{rev1_id}/tweak",
            headers=_headers("tw-ok-1"),
            json={
                "selector_path": "h1#title",
                "component_name": "hero",
                "tag": "h1",
                "text_before": "Hello World",
                "changes": {
                    "text": "Sharp <Headline> & Co",
                    "font_size": "54px",
                    "padding": "12px 20px",
                    "border_radius": "10px",
                    "color": "#111111",
                    "background_color": "#f4efe6",
                    "opacity": "0.95",
                },
            },
        )
        assert ok.status_code == 202
        op2 = wait_operation(client, ok.json()["operation_id"])
        assert op2["status"] == "succeeded"
        rev2_id = op2["result"]["revision_id"]
        rev2 = client.get(f"/api/revisions/{rev2_id}").json()
        assert rev2["model"] is None
        assert rev2["parent_revision_id"] == rev1_id
        assert "Sharp &lt;Headline&gt; &amp; Co" in rev2["source_html"]
        assert 'data-studio-tweaks="1"' in rev2["source_html"]
        assert "font-size: 54px !important;" in rev2["source_html"]
        validate_html(rev2["source_html"])

        # Second tweak on same selector merges cleanly into single <style data-studio-tweaks="1">
        ok2 = client.post(
            f"/api/revisions/{rev2_id}/tweak",
            headers=_headers("tw-ok-2"),
            json={"selector_path": "h1#title", "changes": {"font_size": "60px", "margin": "0 0 16px 0"}},
        )
        assert ok2.status_code == 202
        rev3_id = wait_operation(client, ok2.json()["operation_id"])["result"]["revision_id"]
        rev3 = client.get(f"/api/revisions/{rev3_id}").json()
        assert rev3["source_html"].count('data-studio-tweaks="1"') == 1
        assert "font-size: 60px !important;" in rev3["source_html"]
        assert "font-size: 54px !important;" not in rev3["source_html"]
        assert "margin: 0 0 16px 0 !important;" in rev3["source_html"]


def test_expanded_audio_font_json_assets_and_studio_data(tmp_path):
    app = core.create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        proj = client.post("/api/projects", headers=_headers(), json={"brief": "Rich media study"}).json()
        pid = proj["id"]

        # Valid uploads (including aliases)
        mp3_id3 = client.post(
            f"/api/projects/{pid}/assets?name=loop.mp3",
            headers={**_headers(), "Content-Type": "audio/mp3"},
            content=_make_mp3_id3(),
        )
        assert mp3_id3.status_code == 201
        assert mp3_id3.json()["media_type"] == "audio/mpeg"

        mp3_sync = client.post(
            f"/api/projects/{pid}/assets?name=chime.mp3",
            headers={**_headers(), "Content-Type": "application/octet-stream"},
            content=_make_mp3_sync(),
        )
        assert mp3_sync.status_code == 201
        assert mp3_sync.json()["media_type"] == "audio/mpeg"

        ogg = client.post(
            f"/api/projects/{pid}/assets?name=ambience.ogg",
            headers={**_headers(), "Content-Type": "application/ogg"},
            content=_make_ogg(),
        )
        assert ogg.status_code == 201
        assert ogg.json()["media_type"] == "audio/ogg"

        woff2 = client.post(
            f"/api/projects/{pid}/assets?name=display.woff2",
            headers={**_headers(), "Content-Type": "application/font-woff2"},
            content=_make_woff2(64),
        )
        assert woff2.status_code == 201
        assert woff2.json()["media_type"] == "font/woff2"

        payload_json = json.dumps({"title": "Dataset</script><img onerror=1>", "items": [1, 2, 3]}).encode("utf-8")
        j_up = client.post(
            f"/api/projects/{pid}/assets?name=catalog.json",
            headers={**_headers(), "Content-Type": "text/json"},
            content=payload_json,
        )
        assert j_up.status_code == 201
        assert j_up.json()["media_type"] == "application/json"

        # Reject forged files
        bad_woff2 = client.post(
            f"/api/projects/{pid}/assets?name=bad.woff2",
            headers={**_headers(), "Content-Type": "font/woff2"},
            content=b"wOF2" + b"\x00" * 50,  # declared length 0 != 54
        )
        assert bad_woff2.status_code == 415

        bad_ogg = client.post(
            f"/api/projects/{pid}/assets?name=bad.ogg",
            headers={**_headers(), "Content-Type": "audio/ogg"},
            content=b"NOT_OGG_BYTES" * 4,
        )
        assert bad_ogg.status_code == 415

        bad_json = client.post(
            f"/api/projects/{pid}/assets?name=bad.json",
            headers={**_headers(), "Content-Type": "application/json"},
            content=b"{not valid json",
        )
        assert bad_json.status_code == 415

        # Render HTML using audio, WOFF2 @font-face, and STUDIO_DATA
        aid_mp3 = mp3_id3.json()["id"]
        aid_woff2 = woff2.json()["id"]
        aid_json = j_up.json()["id"]
        html_doc = (
            "<!doctype html><html><head><style>"
            f"@font-face{{font-family:Disp;src:url('studio-asset:{aid_woff2}') format('woff2');}}"
            "</style></head><body>"
            f"<audio controls src='studio-asset:{aid_mp3}'></audio>"
            f"<script>const data=STUDIO_DATA['{aid_json}'];console.log(data.items.length);</script>"
            "</body></html>"
        )
        cleaned = validate_html(html_doc, allowed_asset_ids={aid_mp3, aid_woff2, aid_json})
        from studio.assets import asset_snapshot

        snap = asset_snapshot(tmp_path, pid)
        rendered = render_assets(
            tmp_path,
            cleaned,
            snap,
            vendor_path=core.STATIC_DIR / "vendor" / "studio-three.js",
        )
        assert "data:font/woff2;base64," in rendered
        assert "data:audio/mpeg;base64," in rendered
        assert "window.STUDIO_DATA=Object.freeze(" in rendered
        assert "<\\/script>" in rendered  # XSS closing script escaped safely

        # Non-JSON asset referenced via STUDIO_DATA must be rejected
        bad_ref_html = (
            "<!doctype html><html><head></head><body>"
            f"<script>const bad=STUDIO_DATA['{aid_mp3}'];</script></body></html>"
        )
        with pytest.raises(ValueError, match="JSON data asset"):
            render_assets(tmp_path, bad_ref_html, snap, vendor_path=core.STATIC_DIR / "vendor" / "studio-three.js")


def test_formatter_and_formatted_code_diff(tmp_path):
    formatted = format_html(MINIFIED_HTML_V1)
    assert len(formatted.splitlines()) > 15
    assert 'url("data:image/svg+xml;utf8,<svg></svg>")' in formatted
    assert "<pre>  keep   spaces\n  line2</pre>" in formatted
    assert "for(let i=0;i<3;i++)" in formatted
    validate_html(formatted)

    app = core.create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        # Insert two minified revisions directly to test /format and /diff?format=true
        from studio.store import connect, now

        pid = str(uuid.uuid4())
        aid = str(uuid.uuid4())
        op1, op2 = str(uuid.uuid4()), str(uuid.uuid4())
        r1, r2 = str(uuid.uuid4()), str(uuid.uuid4())
        stamp = now()
        with connect(tmp_path, immediate=True) as db:
            db.execute(
                "INSERT INTO projects(id,title,brief,reference_intent,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (pid, "Mini Study", "Test", "mood", stamp, stamp),
            )
            db.execute(
                "INSERT INTO alternatives(id,project_id,direction_json,status,created_at) VALUES(?,?,?,?,?)",
                (aid, pid, '{"id":"d1","title":"D1"}', "ready", stamp),
            )
            for oid in (op1, op2):
                db.execute(
                    "INSERT INTO operations(id,idempotency_key,fingerprint,project_id,alternative_id,kind,status,request_json,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,'prototype','succeeded','{}',?,?)",
                    (oid, oid, oid, pid, aid, stamp, stamp),
                )
            db.execute(
                "INSERT INTO revisions(id,project_id,alternative_id,parent_revision_id,source_html,instruction,operation_id,created_at) "
                "VALUES(?,?,?,NULL,?,'v1',?,?)",
                (r1, pid, aid, MINIFIED_HTML_V1, op1, stamp),
            )
            db.execute(
                "INSERT INTO revisions(id,project_id,alternative_id,parent_revision_id,source_html,instruction,operation_id,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (r2, pid, aid, r1, MINIFIED_HTML_V2, "v2", op2, stamp),
            )

        fmt_resp = client.post(f"/api/revisions/{r1}/format", headers=_headers(), json={})
        assert fmt_resp.status_code == 200
        fmt_body = fmt_resp.json()
        assert fmt_body["lines_before"] == 2  # contains 1 newline inside <pre>
        assert fmt_body["lines_after"] > 15

        raw_diff = client.get(f"/api/revisions/{r2}/diff?against={r1}&context=2").json()
        assert raw_diff["formatted"] is False
        assert raw_diff["stats"]["added_lines"] <= 2

        pretty_diff = client.get(f"/api/revisions/{r2}/diff?against={r1}&context=2&format=true").json()
        assert pretty_diff["formatted"] is True
        assert len(pretty_diff["hunks"]) >= 2  # separate CSS and HTML hunks!
        all_added = [line["text"] for h in pretty_diff["hunks"] for line in h["lines"] if line["op"] == "add"]
        assert any("font-size:44px" in line or "font-size: 44px" in line for line in all_added)
        assert any("Beta" in line for line in all_added)


def test_skill_verification_loop_passed_and_failed(tmp_path, monkeypatch):
    verify_mode = {"fail_check": False}

    app = core.create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        rev_id = build_revision(client, monkeypatch)
        install_skill_mock(monkeypatch, skill_payload())
        skill_op = make_skill(client, rev_id, "skill-verify-seed")
        assert skill_op["status"] == "succeeded", skill_op.get("error")
        sid = skill_op["result"]["skill_id"]

        base_chat = core.chat_completion

        async def chat_with_verify(config, messages, **kwargs):
            system = messages[0]["content"]
            if "skill verification" in system.lower():
                return {
                    "content": json.dumps({
                        "html": SAMPLE_HTML_A.replace("Hello World", "Botanical Seed Atlas"),
                        "requirements": [{"request": "Catalog", "status": "implemented", "detail": "Built"}],
                        "assumptions": [],
                    })
                }
            return await base_chat(config, messages, **kwargs)

        async def fake_check(html_text):
            if verify_mode["fail_check"]:
                return {"status": "failed", "errors": ["ReferenceError: boom"], "desktop": {"horizontal_overflow": True}, "narrow": {"horizontal_overflow": False}}
            return {"status": "passed", "errors": [], "desktop": {"horizontal_overflow": False}, "narrow": {"horizontal_overflow": False}}

        monkeypatch.setattr(core, "chat_completion", chat_with_verify)
        monkeypatch.setattr(core, "browser_check", fake_check)

        # Must reject without Origin
        assert client.post(f"/api/skills/{sid}/verify", json={}).status_code == 403

        # Pass run with auto-chosen contrasting brief
        start = client.post(f"/api/skills/{sid}/verify", headers=_headers(), json={})
        assert start.status_code == 202
        vid = start.json()["verification_id"]
        assert start.json()["brief"]

        done = _wait_verification(client, vid)
        assert done["status"] == "passed"
        assert done["has_preview"] is True
        assert done["preview_url"] == f"/api/skill-verifications/{vid}/preview"

        preview = client.get(done["preview_url"])
        assert preview.status_code == 200
        assert preview.headers["content-security-policy"] == PREVIEW_CSP
        assert "Botanical Seed Atlas" in preview.text

        # Failing browser check run reports failed honestly
        verify_mode["fail_check"] = True
        start2 = client.post(f"/api/skills/{sid}/verify", headers=_headers(), json={"brief": "Custom tide chart"})
        assert start2.status_code == 202
        done2 = _wait_verification(client, start2.json()["verification_id"])
        assert done2["status"] == "failed"
        assert "runtime error" in done2["summary"]

        listed = client.get(f"/api/skills/{sid}/verifications").json()["verifications"]
        assert len(listed) == 2


def test_shareable_urls_local_herenow_and_secret_scan(tmp_path, monkeypatch):
    app = core.create_app(data_dir=tmp_path)

    with TestClient(app) as client:
        rev_id = build_revision(client, monkeypatch)

        # 1. Local immutable share link
        created = client.post(
            f"/api/revisions/{rev_id}/shares",
            headers=_headers(),
            json={"mode": "local", "title": "Review Drop"},
        )
        assert created.status_code == 201
        share = created.json()
        assert share["kind"] == "local"
        assert share["path"].startswith("/share/")
        assert "claim_token" not in share

        # Public GET /share/{token} serves frozen HTML with PREVIEW_CSP and NO preview inspector
        page = client.get(share["path"])
        assert page.status_code == 200
        assert page.headers["content-security-policy"] == PREVIEW_CSP
        assert "possibility-studio-pick" not in page.text

        # Revoke local share -> 404
        rev = client.delete(f"/api/shares/{share['id']}", headers=_headers())
        assert rev.status_code == 200 and rev.json()["revoked"] is True
        assert client.get(share["path"]).status_code == 404

        # 2. Mocked 3-step here.now publish (never exposes claim_token or API key!)
        captured_steps: list[tuple[str, str]] = []

        class FakeResponse:
            def __init__(self, status_code: int, body: dict | None = None):
                self.status_code = status_code
                self._body = body or {}
                self.content = json.dumps(self._body).encode("utf-8") if body is not None else b""

            def json(self):
                return self._body

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, **kwargs):
                captured_steps.append(("POST", url))
                if url.endswith("/publish"):
                    return FakeResponse(200, {
                        "slug": "bright-cove-1234",
                        "siteUrl": "https://bright-cove-1234.here.now/",
                        "claimToken": "secret-claim-token-never-expose",
                        "expiresAt": "2026-12-16T00:00:00Z",
                        "upload": {
                            "versionId": "ver-99",
                            "finalizeUrl": "https://here.now/api/v1/publish/bright-cove-1234/finalize",
                            "uploads": [
                                {
                                    "path": "index.html",
                                    "url": "https://r2.here.now/presigned-put",
                                    "headers": {"Content-Type": "text/html; charset=utf-8"},
                                }
                            ],
                        },
                    })
                return FakeResponse(200, {"ok": True})

            async def put(self, url, **kwargs):
                captured_steps.append(("PUT", url))
                assert kwargs["headers"]["Content-Type"] == "text/html; charset=utf-8"
                assert b"<!doctype html>" in kwargs["content"].lower()
                return FakeResponse(200)

        monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
        monkeypatch.setenv("HERENOW_API_KEY", "hn-test-secret-key-99999")

        hn = client.post(
            f"/api/revisions/{rev_id}/shares",
            headers=_headers(),
            json={"mode": "herenow", "title": "Public Demo"},
        )
        assert hn.status_code == 201
        hn_body = hn.json()
        assert hn_body["url"] == "https://bright-cove-1234.here.now/"
        assert hn_body["slug"] == "bright-cove-1234"
        assert hn_body["auth_mode"] == "authenticated"
        assert "claim_token" not in hn_body
        assert "secret-claim-token" not in json.dumps(hn_body)
        assert "hn-test-secret-key" not in json.dumps(hn_body)
        assert [m for m, _ in captured_steps] == ["POST", "PUT", "POST"]

        listed = client.get(f"/api/revisions/{rev_id}/shares").json()
        assert listed["herenow_configured"] is True
        assert len(listed["shares"]) == 1
        assert "secret-claim-token" not in json.dumps(listed)

        # 3. Secret scan MUST block sharing a revision containing credentials or local paths
        from studio.store import connect

        with connect(tmp_path, immediate=True) as db:
            row = db.execute("SELECT source_html FROM revisions WHERE id=?", (rev_id,)).fetchone()
            leaked = row["source_html"].replace("</body>", "<p>/Users/alice/secret.key sk-proj-1234567890abcdefghij</p></body>")
            db.execute("UPDATE revisions SET source_html=? WHERE id=?", (leaked, rev_id))

        blocked_local = client.post(f"/api/revisions/{rev_id}/shares", headers=_headers(), json={"mode": "local"})
        assert blocked_local.status_code == 400
        blocked_hn = client.post(f"/api/revisions/{rev_id}/shares", headers=_headers(), json={"mode": "herenow"})
        assert blocked_hn.status_code == 400
        # Ensure herenow API was NOT called when secret scan tripped
        assert len(captured_steps) == 3

        # Sanity: _herenow_api_key reads env var
        assert shares_mod._herenow_api_key() == "hn-test-secret-key-99999"
