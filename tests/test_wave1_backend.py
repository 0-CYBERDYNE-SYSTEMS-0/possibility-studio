from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier, Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from studio import diffing, profiles, snapshots, telemetry
from studio.provider import ProviderSettings
from studio.store import connect, init_db, json_dump, mark_unfinished_interrupted

STAMP = "2026-12-06T12:00:00.000000+00:00"
SECRET = "private-profile-key"
OLD = """<!doctype html>
<html><head><style>:root { --accent: #112233; } p { color: #123456; }</style></head>
<body><p>Old</p><script>const a = 1;</script></body></html>"""
NEW = """<!doctype html>
<html><head><style>:root { --accent: #445566; } p { color: #123456; }</style></head>
<body><p>New</p><script>const a = 1;</script></body></html>"""


@pytest.fixture
def root(tmp_path):
    init_db(tmp_path)
    with connect(tmp_path) as db:
        db.executemany(
            """INSERT INTO projects (id,title,brief,reference_intent,created_at,updated_at)
               VALUES (?, 'Test', 'Brief', 'inspire', ?, ?)""",
            [(project, STAMP, STAMP) for project in ("study", "other")],
        )
        db.execute("INSERT INTO alternatives (id,project_id,direction_json,status,created_at) "
                   "VALUES ('alt','study','{}','ready',?)", (STAMP,))
        for identifier, parent, source, checks in (
            ("old", None, OLD, {"status": "passed", "errors": [], "desktop": {"horizontal_overflow": False}}),
            ("new", "old", NEW, {"status": "failed", "errors": ["Overflow"], "desktop": {"horizontal_overflow": True}}),
        ):
            operation = "op-" + identifier
            db.execute(
                """INSERT INTO operations (id,idempotency_key,fingerprint,project_id,kind,status,
                       request_json,created_at,updated_at) VALUES (?,?,'f','study','refine','succeeded','{}',?,?)""",
                (operation, operation, STAMP, STAMP),
            )
            db.execute(
                """INSERT INTO revisions (id,project_id,alternative_id,parent_revision_id,source_html,
                       instruction,checks_json,operation_id,created_at) VALUES (?,'study','alt',?,?,'',?,?,?)""",
                (identifier, parent, source, json_dump(checks), operation, STAMP),
            )
        for identifier, revision, score, verdict, stamp in (
            ("stale", "new", 9, "ship", "2026-12-05T12:00:00.000000+00:00"),
            ("before", "old", 8, "ship", STAMP),
            ("after", "new", 6, "revise", STAMP),
        ):
            db.execute(
                """INSERT INTO reviews (id,revision_id,alternative_id,status,score,verdict,created_at,updated_at)
                   VALUES (?,?,'alt','ready',?,?,?,?)""",
                (identifier, revision, score, verdict, stamp, stamp),
            )
    return tmp_path


@pytest.fixture
def client(root):
    app = FastAPI()
    app.state.data_dir = root
    for module in (diffing, profiles, telemetry, snapshots):
        module.register_routes(app)
    with TestClient(app) as client:
        yield client


def test_diff_route_observations_and_orientation(client):
    response = client.get("/api/revisions/new/diff", params={"against": "old", "context": 0})
    assert response.status_code == 200
    diff = response.json()
    assert (diff["from_revision_id"], diff["to_revision_id"]) == ("old", "new")
    assert diff["stats"] == {
        "added_lines": 2, "removed_lines": 2, "bytes_before": len(OLD), "bytes_after": len(NEW),
    }
    assert not diff["identical"] and not diff["truncated"]
    assert {row["section"]: row["change"] for row in diff["sections"]} == {
        "markup": "modified", "style": "modified", "script": "same",
    }
    assert diff["tokens"] == [
        {"kind": "variable", "key": "--accent", "before": "#112233", "after": "#445566"},
    ]
    assert {row["key"]: row["after"] for row in diff["metrics"]} == {
        "checks.status": "failed", "checks.errors": 1, "checks.desktop.horizontal_overflow": True,
        "review.score": 6, "review.verdict": "revise",
    }
    lines = diff["hunks"][0]["lines"]
    assert [row["op"] for row in lines] == ["remove", "remove", "add", "add"]
    assert "<p>New</p>" in lines[-1]["text"]
    assert client.get("/api/revisions/new/diff?against=old&context=11").status_code == 422
    assert client.get("/api/revisions/new/diff?against=missing").status_code == 404


def test_diff_truncates_without_corrupting_counts_and_compares_literals():
    def compare(old, new, **kwargs):
        return diffing.compare_revisions({"id": "a", "source_html": old}, {"id": "b", "source_html": new}, **kwargs)

    assert compare(OLD, OLD)["identical"]
    assert compare("x\n" * 10_001, "y")["stats"]["added_lines"] is None
    assert compare("x\n" * 2_000, "y\n" * 2_000)["truncated"]
    result = compare("é" * 110_000, "x", context=0)
    assert result["truncated"] and result["hunks"] == [] and result["stats"]["removed_lines"] == 1
    sections = compare(
        "<p><!-- <script>x</script> --></p>",
        "<p><!-- <script>x</script> --></p><style>p { color: #123456 }</style>",
    )
    assert sections["sections"][1] == {"section": "style", "change": "added"}
    assert sections["tokens"] == [{"kind": "literal", "key": "#123456", "before": None, "after": "1"}]
    assert compare("a\nb", "a\nz", context=1)["hunks"][0]["lines"][0] == {
        "op": "context", "text": "a\n",
    }


def test_profile_crud_and_legacy_fallback(client, root, monkeypatch):
    monkeypatch.setenv("STUDIO_PROVIDER_URL", "http://localhost:7410/v1/chat/completions")
    monkeypatch.setenv("STUDIO_MODEL", "legacy-main")
    monkeypatch.setenv("STUDIO_API_KEY", "legacy-key")
    monkeypatch.setenv("STUDIO_REVIEW_MODEL", "legacy-review")
    monkeypatch.setenv("STUDIO_AUTO_REPAIR", "false")

    assert profiles.resolve_role(root, "main").settings.model == "legacy-main"
    assert profiles.resolve_role(root, "review").settings.model == "legacy-review"
    assert profiles.resolve_role(root, "auxiliary").settings.api_key == "legacy-key"
    data = {"name": "Desk", "provider_url": "http://localhost:1234", "model": "desk",
            "vision_supported": True, "api_key": SECRET}
    path = "/api/provider-profiles"
    response = client.post(path, json=data)
    assert response.status_code == 201
    assert SECRET not in response.text
    main = response.json()
    assert main["has_api_key"] and main["pricing"] is None
    assert main["provider_url"] == "http://localhost:1234/v1/chat/completions"
    assert client.post(path, json={**data, "name": "desk"}).status_code == 409
    assert client.post(path, json={**data, "name": "bad", "provider_url": "http://u:p@localhost/v1"}).status_code == 422
    assert SECRET not in client.post(path, json={**data, "api_key": {"value": SECRET}}).text
    assert SECRET not in client.put("/api/provider-roles", json={"api_key": SECRET}).text

    review = client.post(path, json={**data, "name": "Vision", "model": "vision"}).json()
    assignments = {"main": main["id"], "review": review["id"], "auxiliary": None}
    assert client.put("/api/provider-roles", json=assignments).json() == {"roles": assignments}
    assert client.put("/api/provider-roles", json={**assignments, "auxiliary": "missing"}).status_code == 404
    assert client.get(path).json()["roles"] == assignments
    assert SECRET not in client.get(path).text
    effective = profiles.resolve_role(root, "auxiliary")
    assert effective.role == "auxiliary" and effective.profile_id == main["id"]
    assert effective.settings.api_key == SECRET and not effective.settings.auto_repair
    assert effective.input_usd_micros_per_million is None
    assert profiles.resolve_role(root, "review").settings.model == "vision"
    assert client.delete(f"{path}/{review['id']}").status_code == 409

    detail = f"{path}/{main['id']}"
    assert client.patch(detail, json={"model": "better"}).json()["has_api_key"]
    assert client.patch(detail, json={"api_key": ""}).status_code == 422
    pricing = {"input_usd_micros_per_million": 0, "output_usd_micros_per_million": 0}
    assert client.patch(detail, json={"api_key": None, "pricing": pricing}).json()["has_api_key"] is False
    assert profiles.resolve_role(root, "main").output_usd_micros_per_million == 0
    assert client.put("/api/provider-roles", json={**assignments, "review": None}).status_code == 200
    assert profiles.resolve_role(root, "review").settings.model == "better"
    assert client.delete(f"{path}/{review['id']}").status_code == 204
    assert client.delete(f"{path}/{review['id']}").status_code == 404
    assert profiles.suggest_pricing("http://127.0.0.1:1234/v1", "anything") == (0, 0)
    assert profiles.suggest_pricing("https://api.openai.com/v1", "gpt-4.1-mini") == (400_000, 1_600_000)
    assert profiles.suggest_pricing("https://api.openai.com.example/v1", "gpt-4.1-mini") is None


def _priced(rate=1_000_000):
    return profiles.ResolvedProfile(
        ProviderSettings("https://api.example.test/v1/chat/completions", "model", "", False),
        None, None, "main", rate, rate,
    )


def _reserve(root, call_id, *, profile=None, attempt_no=1, **scope):
    return telemetry.reserve_attempt(
        root, profile or _priced(), call_id=call_id, attempt_no=attempt_no,
        purpose="build", prompt_token_bound=40, completion_token_bound=20, **scope,
    )


def test_usage_parser_and_ceiling():
    assert telemetry.parse_usage_payload({
        "prompt_tokens": 3, "completion_tokens": 9, "completion_tokens_details": {"reasoning_tokens": 4},
    }) == {"prompt_tokens": 3, "completion_tokens": 9, "reasoning_tokens": 4}
    assert telemetry.parse_usage_payload({
        "prompt_tokens": True, "completion_tokens": -1, "completion_tokens_details": {"reasoning_tokens": "2"},
    }) == dict.fromkeys(("prompt_tokens", "completion_tokens", "reasoning_tokens"))
    assert telemetry.parse_usage_payload({
        "completion_tokens": 4, "completion_tokens_details": {"reasoning_tokens": 5},
    })["reasoning_tokens"] is None
    assert telemetry.estimate_cost_usd_micros(1, 1, 100_000, 100_000) == 1
    assert telemetry.estimate_cost_usd_micros(None, 10, 1, 1) is None
    assert telemetry.estimate_cost_usd_micros(None, None, 0, 0) == 0


def test_attempt_retry_reconciliation_scope_and_rollover(client, root, monkeypatch):
    monkeypatch.setattr(telemetry, "now", lambda: STAMP)
    assert client.put("/api/budget", json={"limit_usd_micros": 100}).status_code == 200
    assert client.put("/api/projects/study/budget", json={"limit_usd_micros": 80}).status_code == 200
    rejected = _reserve(root, "call", operation_id="op-new")
    telemetry.release_attempt(root, rejected)
    attempt = _reserve(root, "call", attempt_no=2, operation_id="op-new")
    assert telemetry.get_daily_budget(root)["available_usd_micros"] == 40
    with pytest.raises(telemetry.BudgetExceededError, match="exceeds"):
        _reserve(root, "blocked", project_id="other")
    telemetry.complete_attempt(root, attempt, {
        "prompt_tokens": 15, "completion_tokens": 10, "completion_tokens_details": {"reasoning_tokens": 3},
    }, reported_model="model-v2")
    telemetry.complete_attempt(root, attempt, {"prompt_tokens": 99, "completion_tokens": 99})
    with connect(root, immediate=True) as db:
        telemetry.bind_operation_attempts_to_revision(db, "op-new", "new")
    study = telemetry.get_study_budget(root, "study")
    assert study["used_usd_micros"] == 25 and study["reserved_usd_micros"] == 0
    with pytest.raises(telemetry.BudgetExceededError) as error:
        _reserve(root, "study-block", review_id="after")
    assert error.value.scope == "study"
    unknown = _reserve(root, "other-attempt", project_id="other")
    telemetry.complete_attempt(root, unknown, {"completion_tokens": 9})
    telemetry.release_attempt(root, unknown)
    assert telemetry.get_daily_budget(root)["reserved_usd_micros"] == 60
    rolled = "2026-12-07T00:00:00.000000+00:00"
    monkeypatch.setattr(telemetry, "now", lambda: rolled)
    assert telemetry.get_daily_budget(root)["used_usd_micros"] == 0
    assert telemetry.get_daily_budget(root)["resets_at"] == "2026-12-08T00:00:00.000000+00:00"
    assert telemetry.get_study_budget(root, "study")["used_usd_micros"] == 25
    total = client.get("/api/usage?revision_id=new&group_by=operation").json()
    assert total["total"] == {
        "attempts": 2, "reported_attempts": 1, "unknown_attempts": 0,
        "prompt_tokens": 15, "completion_tokens": 10, "reasoning_tokens": 3,
        "estimated_usd_micros": 25, "reserved_usd_micros": 0, "unpriced_attempts": 0,
    }
    assert total["groups"][0]["key"] == "op-new"
    assert telemetry.summarize_usage(root, day=date(2026, 12, 6))["total"]["attempts"] == 3
    assert client.get("/api/usage?day=invalid").status_code == 422
    assert client.get("/api/usage?project_id=missing").status_code == 404


def test_unbounded_usage_and_restart_preserve_holds(client, root, monkeypatch):
    monkeypatch.setattr(telemetry, "now", lambda: STAMP)
    telemetry.set_daily_budget(root, 200)
    with pytest.raises(telemetry.BudgetExceededError) as error:
        _reserve(root, "unpriced", profile=_priced(None), project_id="other")
    assert error.value.code == "budget_unpriced"
    telemetry.set_daily_budget(root, None)
    attempt = _reserve(root, "unpriced", profile=_priced(None), project_id="other")
    failed = client.put("/api/budget", json={"limit_usd_micros": 200})
    assert failed.status_code == 409 and failed.json()["code"] == "budget_unpriced"
    assert telemetry.get_daily_budget(root)["limit_usd_micros"] is None
    telemetry.release_attempt(root, attempt)
    telemetry.set_daily_budget(root, 200)
    unknown = _reserve(root, "interrupt", project_id="study")
    mark_unfinished_interrupted(root)
    telemetry.mark_attempt_unknown(root, unknown)
    assert telemetry.get_daily_budget(root)["reserved_usd_micros"] == 60
    with connect(root) as db:
        db.execute("DELETE FROM projects WHERE id='other'")
    assert telemetry.summarize_usage(root)["total"]["attempts"] == 2
    assert client.put("/api/projects/missing/budget", json={"limit_usd_micros": 1}).status_code == 404
    assert client.put("/api/budget", json={"limit_usd_micros": True}).status_code == 422


def test_atomic_budget_admission(root, monkeypatch):
    monkeypatch.setattr(telemetry, "now", lambda: STAMP)
    telemetry.set_daily_budget(root, 100)
    barrier = Barrier(2)

    def admit(call_id):
        barrier.wait(timeout=2)
        try:
            return _reserve(root, call_id)
        except telemetry.BudgetExceededError as exc:
            return exc.code

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(admit, ["one", "two"]))
    assert results.count("budget_exceeded") == 1
    assert telemetry.get_daily_budget(root)["reserved_usd_micros"] == 60


def _wait_for_snapshot(client, url, status):
    import time

    for _ in range(200):
        response = client.get(url)
        if response.json()["status"] == status:
            return response.json()
        time.sleep(0.01)
    pytest.fail(f"Snapshot did not reach {status}.")


def test_snapshot_single_flight_cache_and_etag(client, root, monkeypatch):
    import asyncio

    arrived, release = Event(), Event()
    calls = []

    async def capture(source, preset):
        calls.append((source, preset))
        arrived.set()
        assert await asyncio.to_thread(release.wait, 3)
        return b"mock PNG bytes", 2560, 1600

    monkeypatch.setattr(snapshots, "capture_snapshot_png", capture)
    base = "/api/revisions/new/snapshots"
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: client.post(base, json={"preset": "desktop"}), range(2)))
    assert [result.status_code for result in results] == [202, 202]
    assert arrived.wait(2)
    assert client.get(base + "/desktop/image").status_code == 404
    release.set()
    ready = _wait_for_snapshot(client, base + "/desktop", "ready")
    assert (ready["width"], ready["height"]) == (2560, 1600)
    assert calls == [(NEW, "desktop")]
    assert client.post(base, json={"preset": "desktop"}).status_code == 200
    image = client.get(ready["image_url"])
    assert image.content == b"mock PNG bytes" and image.headers["content-type"] == "image/png"
    assert image.headers["cache-control"] == "private, max-age=3600"
    etag = image.headers["etag"]
    response = client.get(ready["image_url"], headers={"If-None-Match": f'"old", W/{etag}'})
    assert response.status_code == 304 and not response.content
    path = root / "snapshots/new/desktop.png"
    assert path.read_bytes() == b"mock PNG bytes"
    path.write_bytes(b"corrupt")
    assert client.get(ready["image_url"]).status_code == 404
    assert client.post(base, json={"preset": "desktop"}).status_code == 202
    _wait_for_snapshot(client, base + "/desktop", "ready")
    assert len(calls) == 2
    monkeypatch.setattr(snapshots, "CAPTURE_VERSION", snapshots.CAPTURE_VERSION + 1)
    assert client.post(base, json={"preset": "desktop"}).status_code == 202
    _wait_for_snapshot(client, base + "/desktop", "ready")
    assert len(calls) == 3


def test_snapshot_failure_recovery_and_statuses(client, monkeypatch):
    async def broken(html, preset):
        raise RuntimeError("private file path")
    monkeypatch.setattr(snapshots, "capture_snapshot_png", broken)
    base = "/api/revisions/new/snapshots"
    assert client.post(base, json={"preset": "tablet"}).status_code == 422
    assert client.post("/api/revisions/missing/snapshots", json={"preset": "card"}).status_code == 404
    assert client.get(base + "/card").status_code == 404
    assert client.post(base, json={"preset": "card"}).status_code == 202
    failed = _wait_for_snapshot(client, base + "/card", "failed")
    assert failed["error"] == "The snapshot could not be captured." and failed["image_url"] is None

    async def recovered(html, preset):
        return b"recovered", 800, 500

    monkeypatch.setattr(snapshots, "capture_snapshot_png", recovered)
    assert client.post(base, json={"preset": "card"}).status_code == 202
    assert _wait_for_snapshot(client, base + "/card", "ready")["height"] == 500
