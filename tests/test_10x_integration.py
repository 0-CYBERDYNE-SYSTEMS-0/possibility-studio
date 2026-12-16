"""Offline production-route coverage for the workbench's 10x backend."""
import asyncio
import io
import json
import sqlite3
import stat
import time
import zipfile
from pathlib import Path
from threading import Event
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from studio import app as core
from studio import assets, provider, review, snapshots
from studio.artifact import PREVIEW_CSP
from studio.store import connect
from test_review import review_payload, wait_for_review
from test_workflow import (
    ORIGIN,
    artifact_html,
    artifact_payload,
    create_project,
    directions_payload,
    png_1x1,
    same_origin,
    upload_reference,
    wait_for_operation,
)

KEY = "profile-private-credential"
CARDS = json.loads(directions_payload())["directions"]
USAGE = {"prompt_tokens": 31, "completion_tokens": 13, "completion_tokens_details": {"reasoning_tokens": 4}}


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_AUTO_SUGGESTIONS", "false")
    requests = []
    state = {"html": artifact_html("Generated"), "compat": True, "fail": False}

    def respond(req):
        if req.method == "GET":
            requests.append({"models_key": req.headers.get("Authorization")})
            return httpx.Response(200, json={"data": [{"id": "available-model"}]})
        data = json.loads(req.content)
        requests.append(data | {"authorization": req.headers.get("Authorization")})
        system = data["messages"][0]["content"]
        schema = (data.get("response_format") or {}).get("json_schema", {}).get("name")
        if state["fail"]:
            return httpx.Response(503, json={"error": {"message": KEY}})
        if data.get("stream_options") and state["compat"]:
            state["compat"] = False
            return httpx.Response(400, json={"error": {"message": "Unsupported stream_options"}})
        if "exactly three materially different" in system:
            content = directions_payload()
        elif schema == "remixed_direction":
            content = json.dumps({"direction": CARDS[2]})
        elif schema == "visual_review":
            content = json.dumps(review_payload())
        elif data["messages"][-1]["content"] == "Reply with OK.":
            content = "OK"
        elif "enhance" in system.lower() or not schema:
            content = "A clearer, more concrete creative brief."
        else:
            content = artifact_payload(state["html"])
        if data.get("stream"):
            events = [
                {"choices": [{"delta": {"content": content}, "finish_reason": "stop"}]},
                {"choices": [], "model": data["model"], "usage": USAGE},
            ]
            body = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
            return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})
        return httpx.Response(200, json={
            "model": data["model"], "usage": USAGE,
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        })

    async_client = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(provider.httpx, "AsyncClient", lambda **kw: async_client(transport=transport, **kw))

    async def check(source):
        return {"status": "passed", "errors": [], "desktop": {"horizontal_overflow": False}}

    async def capture(source, folder):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "review.jpg").write_bytes(bytes.fromhex("ffd8ff") + b"review" + bytes.fromhex("ffd9"))
        return [{"label": "Desktop review", "file": "review.jpg"}]

    async def snapshot(source, preset):
        assert "possibility-studio-pick" not in source
        return png_1x1(), 800, 500

    monkeypatch.setattr(core, "browser_check", check)
    monkeypatch.setattr(review, "capture_shots", capture)
    monkeypatch.setattr(snapshots, "capture_snapshot_png", snapshot)
    root = tmp_path / "data"
    with TestClient(core.create_app(data_dir=root), base_url=ORIGIN) as client:
        yield client, root, requests, state


def send(client, method, path, *, body=None, key=None, content=None, media_type=None):
    headers = same_origin()
    if key:
        headers["Idempotency-Key"] = key
    if media_type:
        headers["Content-Type"] = media_type
    if content is not None:
        return client.request(method, path, headers=headers, content=content)
    return client.request(method, path, headers=headers, json=body)


def queue(client, path, body, *, status="succeeded", key=None):
    response = send(client, "POST", path, body=body, key=key or str(uuid4()))
    assert response.status_code == 202, response.text
    operation = wait_for_operation(client, response.json()["operation_id"])
    assert operation["status"] == status, operation
    return operation


def make_profile(client, name, *, priced=True):
    body = {"name": name, "model": name, "provider_url": "https://offline.example/v1",
            "api_key": KEY + "-" + name, "vision_supported": True}
    if priced:
        body["pricing"] = {"input_usd_micros_per_million": 1_000_000,
                           "output_usd_micros_per_million": 1_000_000}
    response = send(client, "POST", "/api/provider-profiles", body=body)
    assert response.status_code == 201, response.text
    assert KEY not in response.text
    return response.json()["id"]


def assign(client, main, review_id=None, auxiliary=None):
    result = send(client, "PUT", "/api/provider-roles",
                  body={"main": main, "review": review_id, "auxiliary": auxiliary})
    assert result.status_code == 200, result.text


def build(client, project, *, direction="atlas-wall", directions=None):
    base = f"/api/projects/{project}"
    directions = directions or queue(client, base + "/directions", {})
    operation = queue(client, base + "/alternatives",
                      {"direction_operation_id": directions["id"], "direction_id": direction})
    return operation["result"]["revision_id"], directions


def revision(client, rev):
    response = client.get(f"/api/revisions/{rev}")
    assert response.status_code == 200
    return response.json()


def uploaded_asset(client, project, data):
    response = send(client, "POST", f"/api/projects/{project}/assets?name=cover.png",
                    content=data, media_type="image/png")
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_revision_draft_edit_fork_remix_and_diff(studio):
    client, root, requests, state = studio
    assign(client, make_profile(client, "Builder"), auxiliary=make_profile(client, "Fast"))
    project = create_project(client)
    base = f"/api/projects/{project}"
    image = uploaded_asset(client, project, png_1x1())
    source = artifact_html("Original").replace(
        "</main>", f'<img alt="Cover" src="studio-asset:{image}"></main>',
    )
    state["html"] = source
    rev, directions = build(client, project)
    path = f"/api/revisions/{rev}"
    assert revision(client, rev)["suggestions_status"] == "disabled"
    before = len(requests)
    draft = source.replace("Original", "Draft").replace("</body>", "<script>const lib = THREE;</script></body>")
    preview = send(client, "POST", path + "/preview-draft", body={"source_html": draft})
    assert preview.status_code == 200
    frame = client.get(preview.json()["preview_url"])
    assert frame.headers["content-security-policy"] == PREVIEW_CSP
    assert frame.headers["cache-control"] == "no-store"
    assert "data:image/png;base64," in frame.text and "GLTFLoader" in frame.text
    assert "Draft" not in revision(client, rev)["source_html"]
    blocked = draft.replace("</body>", '<iframe src="about:blank"></iframe></body>')
    assert send(client, "POST", path + "/preview-draft", body={"source_html": blocked}).status_code == 422
    assert send(client, "POST", path + "/edit", body={"source_html": blocked}).status_code == 422

    edit = queue(client, path + "/edit", {"source_html": draft, "instruction": "Set a new heading"})
    child = edit["result"]["revision_id"]
    assert revision(client, child)["parent_revision_id"] == rev
    diff = client.get(f"/api/revisions/{child}/diff?against={rev}").json()
    assert diff["stats"]["added_lines"] and diff["to_revision_id"] == child
    fork = queue(client, path + "/fork", {"title": "One new branch"})
    assert len(requests) == before
    assert revision(client, fork["result"]["revision_id"])["parent_revision_id"] is None
    state["html"] = source.replace("Original", "Steered branch")
    steered = queue(client, path + "/fork", {"steer": "Rewrite the opening title"})
    assert requests[-1]["model"] == "Builder"
    assert "Steered branch" in revision(client, steered["result"]["revision_id"])["source_html"]
    count = len(client.get(base).json()["alternatives"])
    state["fail"] = True
    failed = queue(client, path + "/fork", {"steer": "Fail on transport"}, status="failed")
    assert KEY not in json.dumps(failed)
    assert len(client.get(base).json()["alternatives"]) == count
    assert failed["usage"]["reserved_usd_micros"] > 0
    state["fail"] = False

    build(client, project, direction="margin-index", directions=directions)
    project_view = client.get(base).json()
    first = next(a for a in project_view["alternatives"] if a["direction"]["id"] == "atlas-wall" and not a.get("origin"))
    second = next(a for a in project_view["alternatives"] if a["direction"]["id"] == "margin-index")
    remix = queue(client, base + "/directions/remix",
                  {"left_alternative_id": first["id"], "right_alternative_id": second["id"], "left_weight": 65})
    assert remix["result"]["origin"]["source_alternative_ids"] == [first["id"], second["id"]]
    remix_alt_id = remix["result"]["alternative_id"]
    remix_key = "remix-first-build-key"
    gen1 = send(client, "POST", f"/api/alternatives/{remix_alt_id}/generate", key=remix_key)
    assert gen1.status_code == 202, gen1.text
    gen_replay = send(client, "POST", f"/api/alternatives/{remix_alt_id}/generate", key=remix_key)
    assert gen_replay.status_code == 202 and gen_replay.json()["operation_id"] == gen1.json()["operation_id"]
    built_remix = wait_for_operation(client, gen1.json()["operation_id"])
    assert built_remix["status"] == "succeeded" and built_remix["result"]["revision_id"]
    raw = queue(client, base + "/directions/remix", {"left_direction": CARDS[0], "right_direction": CARDS[1]})
    assert raw["result"]["origin"]["kind"] == "remix" and requests[-1]["model"] == "Fast"
    with connect(root) as db:
        origin = db.execute("SELECT origin_json FROM alternatives WHERE id=?", (fork["result"]["alternative_id"],)).fetchone()
        assert json.loads(origin[0]) == {"kind": "fork", "source_revision_id": rev}


def test_cancelling_source_edit_cannot_publish(studio, monkeypatch):
    client, _, _, _ = studio
    assign(client, make_profile(client, "Builder"))
    project = create_project(client)
    rev, _ = build(client, project)
    started = Event()
    cancelled = Event()

    async def hold(source):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(core, "browser_check", hold)
    response = send(client, "POST", f"/api/revisions/{rev}/edit",
                    body={"source_html": artifact_html("Never published")})
    assert started.wait(2)
    op = response.json()["operation_id"]
    cancelled_response = send(client, "POST", f"/api/operations/{op}/cancel")
    assert cancelled_response.json()["status"] == "interrupted"
    assert cancelled.wait(2)
    study = client.get(f"/api/projects/{project}").json()
    assert [version["id"] for version in study["alternatives"][0]["revisions"]] == [rev]


def test_roles_usage_review_and_budget_caps(studio):
    client, _, requests, _ = studio
    main = make_profile(client, "Builder")
    fast = make_profile(client, "Fast")
    vision = make_profile(client, "Reviewer")
    price_missing = make_profile(client, "Unpriced", priced=False)
    assign(client, main, vision, fast)
    listing = client.get("/api/provider-profiles")
    assert KEY not in listing.text and listing.json()["roles"]["review"] == vision
    assert send(client, "PATCH", f"/api/provider-profiles/{fast}", body={"name": "Auxiliary"}).status_code == 200
    assert send(client, "DELETE", f"/api/provider-profiles/{fast}").status_code == 409
    models = send(client, "POST", "/api/provider-models", body={"profile_id": fast})
    assert models.status_code == 200 and models.json()["models"][0]["id"] == "available-model"
    assert requests[-1]["models_key"] == f"Bearer {KEY}-Fast"
    assert KEY not in models.text
    probe = send(client, "POST", "/api/settings/test", body={"profile_id": main})
    assert probe.status_code == 200 and probe.json()["model"] == "Builder"
    assert KEY not in probe.text

    project = create_project(client)
    base = f"/api/projects/{project}"
    rev, _ = build(client, project)
    directions_calls = [item for item in requests if item.get("model") == "Fast"]
    assert directions_calls[0]["stream_options"] == {"include_usage": True}
    assert directions_calls[1].get("stream_options") is None
    assert directions_calls[1]["authorization"] == f"Bearer {KEY}-Fast"
    review_route = f"/api/revisions/{rev}/review"
    review_id = send(client, "POST", review_route).json()["review_id"]
    reviewed = wait_for_review(client, rev, review_id=review_id)
    assert reviewed["status"] == "ready", reviewed
    assert requests[-1]["model"] == "Reviewer" and reviewed["usage"]["reasoning_tokens"] == 4
    usage = client.get("/api/usage?group_by=purpose").json()
    assert usage["total"]["attempts"] == 5 and usage["total"]["reported_attempts"] == 4
    assert usage["total"]["reasoning_tokens"] == 16
    assert usage["total"]["estimated_usd_micros"] == 4 * 44
    assert revision(client, rev)["usage"]["reported_attempts"] == 2

    project_cap = send(client, "PUT", base + "/budget", body={"limit_usd_micros": 0})
    assert project_cap.status_code == 200
    failed = queue(client, base + "/directions", {}, status="failed")
    assert failed["error_code"] == "budget_exceeded" and failed["result"]["scope"] == "study"
    enhanced = send(client, "POST", "/api/enhance",
                    body={"mode": "brief", "level": "subtle", "text": "A note", "project_id": project})
    assert json.loads(enhanced.text.splitlines()[-1])["code"] == "budget_exceeded"
    denied_review = send(client, "POST", review_route)
    denied = wait_for_review(client, rev, review_id=denied_review.json()["review_id"])
    assert denied["status"] == "failed" and denied["error_code"] == "budget_exceeded"
    assert send(client, "PUT", "/api/budget", body={"limit_usd_micros": 0}).status_code == 200
    before = len(requests)
    assert send(client, "POST", "/api/settings/test", body={"profile_id": main}).json()["code"] == "budget_exceeded"
    assert send(client, "POST", "/api/settings/test", body={"profile_id": price_missing}).json()["code"] == "budget_unpriced"
    assert len(requests) == before
    assign(client, main, price_missing, price_missing)
    unpriced_review = send(client, "POST", review_route).json()["review_id"]
    assert wait_for_review(client, rev, review_id=unpriced_review)["error_code"] == "budget_unpriced"
    enhanced = send(client, "POST", "/api/enhance",
                    body={"mode": "brief", "level": "subtle", "text": "A note", "project_id": project})
    assert json.loads(enhanced.text.splitlines()[-1])["code"] == "budget_unpriced"
    assert queue(client, base + "/directions", {}, status="failed")["error_code"] == "budget_unpriced"
    assert send(client, "DELETE", f"/api/provider-profiles/{fast}").status_code == 204


def test_asset_reference_and_archive_round_trip(studio):
    client, root, requests, state = studio
    assign(client, make_profile(client, "Builder"))
    project = create_project(client)
    base = f"/api/projects/{project}"
    ref = upload_reference(client, project)
    old_data, new_data = png_1x1(), png_1x1((1, 2, 3, 255))
    asset = uploaded_asset(client, project, old_data)
    asset_path = f"{base}/assets/{asset}"
    state["html"] = artifact_html("With media").replace(
        "</main>", f'<img src="studio-asset:{asset.upper()}" alt="Frozen"></main>',
    )
    rev, _ = build(client, project)
    revision_path = f"/api/revisions/{rev}"
    assert client.get(asset_path).content == old_data
    assert client.get(asset_path + "/content").content == old_data
    replacement = send(client, "PUT", asset_path, content=new_data, media_type="image/png")
    assert replacement.status_code == 200, replacement.text
    new_asset = replacement.json()["asset"]["id"]
    assert send(client, "DELETE", f"{base}/assets/{new_asset}").status_code == 200
    quota = client.get(base + "/assets/quota").json()
    assert quota["remaining_bytes"] == assets.MAX_PROJECT_ASSETS_BYTES
    assert quota["retired_bytes"] == len(old_data) + len(new_data)
    assert send(client, "DELETE", base + "/reference").json() == {"attached": False}
    assert client.get(base + "/reference").status_code == 404
    assert client.get(revision_path + "/reference").content == ref
    assert "data:image/png;base64," in client.get(revision_path + "/preview").text

    refined = queue(client, revision_path + "/refine", {"instruction": "Keep the frozen cover", "screenshot": False})
    child = refined["result"]["revision_id"]
    assert client.get(f"/api/revisions/{child}/preview").status_code == 200
    review_id = send(client, "POST", revision_path + "/review").json()["review_id"]
    assert wait_for_review(client, rev, review_id=review_id)["status"] == "ready"
    archive = client.get(base + "/archive")
    assert archive.status_code == 200 and archive.headers["content-type"] == "application/zip"
    before = len(requests)
    receipt = send(client, "POST", "/api/projects/import", content=archive.content, key="import-one")
    assert receipt.status_code == 201, receipt.text
    assert receipt.json() == send(client, "POST", "/api/projects/import", content=archive.content, key="import-one").json()
    assert send(client, "POST", "/api/projects/import", content=b"different", key="import-one").status_code == 409
    imported = receipt.json()["project_id"]
    assert imported != project and len(requests) == before
    imported_study = client.get(f"/api/projects/{imported}").json()
    restored = next(v for v in imported_study["alternatives"][0]["revisions"] if v["parent_revision_id"] is None)
    restored_path = f"/api/revisions/{restored['id']}"
    assert revision(client, restored["id"])["source_html"] == revision(client, rev)["source_html"]
    assert client.get(restored_path + "/preview").status_code == 200
    assert client.get(f"/api/projects/{imported}/assets/{asset}/content").content == old_data
    restored_review = client.get(restored_path + "/review").json()
    assert restored_review["shots"][0]["label"] == "Desktop review"
    assert client.get(restored_review["shots"][0]["url"]).headers["content-type"] == "image/jpeg"
    assert client.get(f"/api/usage?project_id={imported}").json()["total"]["attempts"] == 0
    reexport = client.get(f"/api/projects/{imported}/archive")
    assert reexport.status_code == 200
    with zipfile.ZipFile(io.BytesIO(reexport.content)) as restored_archive:
        restored_graph = json.loads(restored_archive.read("manifest.json"))["study"]
    with zipfile.ZipFile(io.BytesIO(archive.content)) as original_archive:
        original_graph = json.loads(original_archive.read("manifest.json"))["study"]
    assert restored_graph["usage"] == original_graph["usage"]
    assert any(
        op["request"].get("_assets") and op["request"]["_assets"][0]["id"] == asset
        for op in restored_graph["operations"]
    )
    with connect(root) as db:
        target = db.execute("SELECT asset_id FROM asset_aliases WHERE project_id=? AND alias_id=?",
                            (imported, asset)).fetchone()
        assert target and target[0] != asset


def _zip(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return buffer.getvalue()


def test_archive_rejects_unsafe_zip_graph_and_secret(studio):
    client, _, _, _ = studio
    assign(client, make_profile(client, "Builder"))
    project = create_project(client)
    build(client, project)
    archive_path = f"/api/projects/{project}/archive"
    with zipfile.ZipFile(io.BytesIO(client.get(archive_path).content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    symlink = zipfile.ZipInfo("manifest.json")
    symlink.create_system = 3
    symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
    encrypted = bytearray(_zip([("manifest.json", b"{}")]))
    central = encrypted.index(b"PK\x01\x02")
    encrypted[central + 8] |= 1
    for data, reason in (
        (_zip([("../escape", b"unsafe")]), "invalid path"),
        (_zip([(symlink, b"target")]), "symbolic"),
        (bytes(encrypted), "Encrypted"),
    ):
        response = send(client, "POST", "/api/projects/import", content=data)
        assert response.status_code == 422 and reason in response.text
    source = manifest["study"]["revisions"][0]
    source["parent_revision_id"] = source["id"]
    cyclic = send(client, "POST", "/api/projects/import", content=_zip([("manifest.json", json.dumps(manifest))]))
    assert cyclic.status_code == 422 and "cycle" in cyclic.text
    source["parent_revision_id"] = None
    manifest["study"]["project"]["brief"] = KEY + "-Builder"
    secret = send(client, "POST", "/api/projects/import", content=_zip([("manifest.json", json.dumps(manifest))]))
    assert secret.status_code == 422 and KEY not in secret.text
    assert send(client, "PATCH", f"/api/projects/{project}", body={"brief": KEY + "-Builder"}).status_code == 200
    exported = client.get(archive_path)
    assert exported.status_code == 422 and KEY not in exported.text


def test_snapshot_deep_links_and_enriched_project(studio):
    client, _, _, _ = studio
    assign(client, make_profile(client, "Builder"))
    project = create_project(client)
    rev, _ = build(client, project)
    path = f"/api/revisions/{rev}"
    fork = queue(client, path + "/fork", {})
    review_id = send(client, "POST", path + "/review").json()["review_id"]
    result = wait_for_review(client, rev, review_id=review_id)
    assert send(client, "POST", path + "/snapshots", body={"preset": "card"}).status_code == 202
    for _ in range(200):
        snapshot = client.get(path + "/snapshots/card").json()
        if snapshot["status"] == "ready":
            break
        time.sleep(0.01)
    image = client.get(snapshot["image_url"])
    assert image.status_code == 200 and image.content == png_1x1()
    assert client.get(snapshot["image_url"], headers={"If-None-Match": image.headers["etag"]}).status_code == 304
    for url in (f"/studies/{project}", f"/studies/{project}/v/{rev}"):
        response = client.get(url)
        assert response.status_code == 200 and response.content == client.get("/").content
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    alternatives = client.get(f"/api/projects/{project}").json()["alternatives"]
    enriched = next(version for alternative in alternatives for version in alternative["revisions"] if version["id"] == rev)
    assert enriched["kind"] == "prototype" and enriched["card_snapshot_url"] == snapshot["image_url"]
    assert enriched["review_summary"]["score"] == result["score"]
    assert enriched["usage"]["reported_attempts"] == 2
    fork_alt = next(a for a in alternatives if a["id"] == fork["result"]["alternative_id"])
    assert fork_alt["origin"] == {"kind": "fork", "source_revision_id": rev}
    assert fork_alt["revisions"][0]["kind"] == "fork"


@pytest.mark.parametrize("origin", [None, "null", "https://foreign.example", "http://testserver.evil"])
def test_mutating_10x_routes_require_origin(studio, origin):
    client, _, _, _ = studio
    headers = {"Origin": origin} if origin is not None else {}
    for method, path in (
        ("POST", "/api/revisions/r/edit"), ("POST", "/api/revisions/r/preview-draft"),
        ("POST", "/api/revisions/r/fork"), ("POST", "/api/revisions/r/snapshots"),
        ("POST", "/api/projects/p/directions/remix"), ("POST", "/api/projects/import"),
        ("POST", "/api/provider-profiles"), ("PATCH", "/api/provider-profiles/p"),
        ("DELETE", "/api/provider-profiles/p"), ("PUT", "/api/provider-roles"),
        ("POST", "/api/provider-models"), ("POST", "/api/settings/test"), ("PUT", "/api/settings"),
        ("PUT", "/api/budget"), ("PUT", "/api/projects/p/budget"),
        ("POST", "/api/projects/p/assets"), ("PUT", "/api/projects/p/assets/a"),
        ("DELETE", "/api/projects/p/assets/a"), ("PUT", "/api/projects/p/reference"),
        ("DELETE", "/api/projects/p/reference"), ("POST", "/api/enhance"),
        ("POST", "/api/revisions/r/review"), ("POST", "/api/revisions/r/refine"),
    ):
        response = client.request(method, path, headers=headers, json={})
        assert response.status_code == 403, (method, path, response.text)
        assert "access-control-allow-origin" not in response.headers
    assert client.post("/api/provider-profiles", headers={"Origin": ORIGIN + "?"}, json={}).status_code == 403
    double_origin = client.post("/api/provider-profiles", headers=[("Origin", ORIGIN), ("Origin", "null")], json={})
    assert double_origin.status_code == 403


def test_additive_pre_10x_migration_is_idempotent(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    source = Path(core.__file__).with_name("store.py").read_text()
    pre_10x = source.split('db.executescript(', 1)[1].split('"""', 2)[1]
    pre_10x = pre_10x.split("CREATE TABLE IF NOT EXISTS provider_profiles", 1)[0]
    with sqlite3.connect(root / "studio.sqlite3") as db:
        db.executescript(pre_10x)
        db.execute("INSERT INTO projects VALUES ('old','Legacy study','Original brief','inspire',NULL,NULL,NULL,'t','t')")
    for _ in range(2):
        with TestClient(core.create_app(data_dir=root)) as client:
            assert client.get("/api/projects/old").json()["brief"] == "Original brief"
            assert client.get("/api/provider-profiles").json()["profiles"] == []
            assert client.get("/api/projects/old/budget").json()["limit_usd_micros"] is None
    with connect(root) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
