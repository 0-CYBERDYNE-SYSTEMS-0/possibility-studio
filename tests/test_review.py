from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient

from studio import app as app_module
from studio import review as review_module
from studio.app import create_app
from studio.review import ReviewCaptureError, component_names, criterion_id
from studio.store import connect
from test_workflow import (
    PROVIDER_URL,
    ORIGIN,
    client,  # noqa: F401
    configure_provider,
    create_project,
    install_provider_mock,
    same_origin,
    wait_for_operation,
)

JPEG = b"\xff\xd8\xff\xe0review-shot"
CRITERION_A = "The page shows a field note heading"
CRITERION_B = "A button opens the note"


def put_settings(client, *, vision=True, **extra) -> None:
    response = client.put(
        "/api/settings",
        headers=same_origin(),
        json={"provider_url": PROVIDER_URL, "model": "offline-model", "vision_supported": vision, **extra},
    )
    assert response.status_code == 200, response.text


def review_payload(**changes) -> dict:
    payload = {
        "criteria_added": [
            {"text": CRITERION_A, "source": "brief"},
            {"text": CRITERION_B, "source": "direction"},
        ],
        "verdicts": [
            {"criterion": CRITERION_A, "status": "pass", "evidence": "Large serif heading at top left", "area": "header"},
            {"criterion": CRITERION_B, "status": "pass", "evidence": "Note text changed after the click", "area": "main"},
        ],
        "craft": [
            {"dimension": name, "score": 4, "note": "Solid."}
            for name in ("typography", "composition", "color", "detail", "motion", "polish")
        ],
        "improvements": [
            {"title": "Larger heading", "change": "Raise the heading size.", "impact": "high"},
            {"title": "Softer shadow", "change": "Lighten the button shadow.", "impact": "low"},
        ],
        "summary": "Clean and competent.",
        "score": 9.0,
        "verdict": "ship",
    }
    payload.update(changes)
    return payload


class Harness:
    def __init__(self):
        self.calls: list[dict] = []
        self.captures = 0
        self.payload = review_payload()
        self.payloads: list[dict] = []


def install_review(monkeypatch) -> Harness:
    harness = Harness()
    delegate = app_module.chat_completion

    async def fake_chat(config, messages, *, max_tokens, **kwargs):
        if messages[0]["content"].startswith("You are an independent, strict senior design reviewer"):
            harness.calls.append({"config": config, "messages": messages, "max_tokens": max_tokens, **kwargs})
            payload = harness.payloads.pop(0) if harness.payloads else harness.payload
            return {"content": json.dumps(payload), "model": config.model}
        return await delegate(config, messages, max_tokens=max_tokens, **kwargs)

    async def fake_capture(source, out_dir):
        harness.captures += 1
        out_dir.mkdir(parents=True, exist_ok=True)
        shots = []
        for index, label in enumerate(["Desktop 1280x800", "Narrow 390x844", 'After clicking "Open note"']):
            (out_dir / (str(index) + ".jpg")).write_bytes(JPEG)
            shots.append({"label": label, "file": str(index) + ".jpg"})
        return shots

    monkeypatch.setattr(app_module, "chat_completion", fake_chat)
    monkeypatch.setattr(review_module, "capture_shots", fake_capture)
    return harness


def build_revision(client, monkeypatch, payload: dict | None = None, **settings) -> tuple[str, str, Harness]:
    install_provider_mock(monkeypatch)
    harness = install_review(monkeypatch)
    if payload:
        harness.payload = payload
    configure_provider(client)
    put_settings(client, vision=settings.pop("vision", True), **settings)
    project_id = create_project(client)
    directions = client.post(
        f"/api/projects/{project_id}/directions",
        headers=same_origin(**{"Idempotency-Key": "review-directions"}),
        json={"steer": ""},
    ).json()
    done = wait_for_operation(client, directions["operation_id"])
    assert done["status"] == "succeeded", done.get("error")
    selected = client.post(
        f"/api/projects/{project_id}/alternatives",
        headers=same_origin(**{"Idempotency-Key": "review-prototype"}),
        json={
            "direction_operation_id": directions["operation_id"],
            "direction_id": "atlas-wall",
            "additional_instruction": "",
        },
    ).json()
    assert "operation_id" in selected, selected
    operation = wait_for_operation(client, selected["operation_id"])
    assert operation["status"] == "succeeded", operation.get("error")
    revision_id = operation["result"]["revision_id"]
    return revision_id, alternative_of(client, revision_id), harness


def alternative_of(client, revision_id: str) -> str:
    with connect(client.app.state.data_dir) as db:
        return db.execute("SELECT alternative_id FROM revisions WHERE id=?", (revision_id,)).fetchone()[0]


def wait_for_review(client, revision_id: str, *, review_id: str | None = None) -> dict:
    for _ in range(500):
        response = client.get(f"/api/revisions/{revision_id}/review")
        if response.status_code == 200:
            review = response.json()
            if review["status"] in {"ready", "failed"} and (review_id is None or review["id"] == review_id):
                return review
        time.sleep(0.01)
    raise AssertionError("review did not finish")


def run_review(client, revision_id: str) -> dict:
    response = client.post(f"/api/revisions/{revision_id}/review", headers=same_origin())
    assert response.status_code == 202, response.text
    return wait_for_review(client, revision_id, review_id=response.json()["review_id"])


def refine(client, revision_id: str, instruction: str, key: str) -> str:
    response = client.post(
        f"/api/revisions/{revision_id}/refine",
        headers=same_origin(**{"Idempotency-Key": key}),
        json={"instruction": instruction},
    )
    operation = wait_for_operation(client, response.json()["operation_id"])
    assert operation["status"] == "succeeded", operation.get("error")
    return operation["result"]["revision_id"]


def review_text(call: dict) -> str:
    parts = call["messages"][1]["content"]
    return "\n".join(part["text"] for part in parts if part["type"] == "text")


def test_auto_review_runs_after_publish_when_enabled_with_vision(client, monkeypatch):
    revision_id, _, harness = build_revision(client, monkeypatch, review_enabled=True)
    review = wait_for_review(client, revision_id)
    assert review["status"] == "ready"
    assert review["verdict"] == "ship"
    assert harness.captures == 1
    assert len(harness.calls) == 1
    assert harness.calls[0]["json_schema"]["name"] == "visual_review"
    assert harness.calls[0]["max_tokens"] <= 16000


def test_auto_review_skipped_when_disabled_or_without_vision(client, monkeypatch):
    revision_id, _, harness = build_revision(client, monkeypatch, review_enabled=False)
    assert client.get(f"/api/revisions/{revision_id}/review").status_code == 404
    assert harness.captures == 0


def test_no_auto_review_without_vision_and_manual_review_explains(client, monkeypatch):
    revision_id, _, harness = build_revision(client, monkeypatch, vision=False, review_enabled=True)
    assert client.get(f"/api/revisions/{revision_id}/review").status_code == 404
    review = run_review(client, revision_id)
    assert review["status"] == "failed"
    assert review["error"] == "Reviews need a model that accepts images. Turn on image input in Provider settings."
    assert harness.captures == 0 and not harness.calls


def test_capture_failure_fails_the_review_with_a_bounded_reason(client, monkeypatch):
    revision_id, _, harness = build_revision(client, monkeypatch)

    async def broken(source, out_dir):
        raise ReviewCaptureError("Screenshots unavailable: " + "x" * 250)

    monkeypatch.setattr(review_module, "capture_shots", broken)
    review = run_review(client, revision_id)
    assert review["status"] == "failed"
    assert review["error"].startswith("Screenshots unavailable")
    assert not harness.calls


def test_manual_review_conflicts_while_running_and_unknown_is_404(client, monkeypatch):
    revision_id, _, _ = build_revision(client, monkeypatch)
    assert client.post("/api/revisions/missing/review", headers=same_origin()).status_code == 404
    assert client.get(f"/api/revisions/{revision_id}/review").status_code == 404
    with connect(client.app.state.data_dir, immediate=True) as db:
        db.execute(
            "INSERT INTO reviews(id,revision_id,alternative_id,status,created_at,updated_at) "
            "VALUES('busy',?,?,'running','2030-01-01','2030-01-01')",
            (revision_id, alternative_of(client, revision_id)),
        )
    assert client.post(f"/api/revisions/{revision_id}/review", headers=same_origin()).status_code == 409


def test_review_merge_preserves_concurrent_criteria_edits(client, monkeypatch):
    from studio.review import clean_criteria, load_criteria, merge_review_criteria, save_criteria

    _, alternative_id, _ = build_revision(client, monkeypatch)
    root = client.app.state.data_dir
    existing = clean_criteria([{"text": "Original"}])
    current = clean_criteria([{"text": "User edit"}])
    added = clean_criteria([{"text": "Review addition"}])
    save_criteria(root, alternative_id, current)
    merge_review_criteria(root, alternative_id, existing, existing + added)
    assert [item["text"] for item in load_criteria(root, alternative_id)] == [
        "User edit", "Review addition"
    ]


def test_criteria_created_then_merged_with_an_edit_criterion(client, monkeypatch):
    revision_id, alternative_id, harness = build_revision(client, monkeypatch)
    first = run_review(client, revision_id)
    assert [c["text"] for c in first["criteria"]] == [CRITERION_A, CRITERION_B]
    assert first["criteria"][0]["id"] == criterion_id(CRITERION_A)
    stored = client.get(f"/api/alternatives/{alternative_id}/criteria").json()["criteria"]
    assert [c["source"] for c in stored] == ["brief", "direction"]

    child_id = refine(client, revision_id, "Add a darker footer", "review-refine-one")
    edit_text = "The footer is darker than the page"
    harness.payload = review_payload(
        criteria_added=[
            {"text": edit_text, "source": "edit"},
            {"text": "  a BUTTON opens the note. ", "source": "brief"},
        ],
        verdicts=[
            *review_payload()["verdicts"],
            {"criterion": edit_text, "status": "partial", "evidence": "Footer is only slightly darker", "area": "footer"},
        ],
    )
    second = run_review(client, child_id)
    assert [c["text"] for c in second["criteria"]] == [CRITERION_A, CRITERION_B, edit_text]
    assert "Current success criteria: " in review_text(harness.calls[-1])
    assert CRITERION_A in review_text(harness.calls[-1])
    assert "v2: Add a darker footer" in review_text(harness.calls[-1])
    merged = client.get(f"/api/alternatives/{alternative_id}/criteria").json()["criteria"]
    assert [c["source"] for c in merged] == ["brief", "direction", "edit"]
    assert merged[0]["id"] == first["criteria"][0]["id"]


def test_every_criterion_gets_a_verdict_and_missing_ones_are_unclear(client, monkeypatch):
    revision_id, _, harness = build_revision(client, monkeypatch)
    harness.payload = review_payload(verdicts=review_payload()["verdicts"][:1])
    review = run_review(client, revision_id)
    statuses = {c["text"]: c["status"] for c in review["criteria"]}
    assert statuses == {CRITERION_A: "pass", CRITERION_B: "unclear"}
    assert len(review["craft"]) == 6


def test_failed_criterion_caps_score_and_blocks_ship(client, monkeypatch):
    revision_id, _, harness = build_revision(client, monkeypatch)
    verdicts = review_payload()["verdicts"]
    verdicts[0]["status"] = "fail"
    harness.payload = review_payload(verdicts=verdicts, score=9.5, verdict="ship")
    review = run_review(client, revision_id)
    assert review["score"] == 7.0
    assert review["verdict"] == "improve"
    assert {item["field"] for item in review["adjusted"]} == {"score", "verdict"}


def test_blank_canvas_in_browser_checks_forces_broken(client, monkeypatch):
    revision_id, _, harness = build_revision(client, monkeypatch)
    with connect(client.app.state.data_dir, immediate=True) as db:
        db.execute(
            "UPDATE revisions SET checks_json=? WHERE id=?",
            (json.dumps({"status": "passed", "errors": [], "desktop": {"visual": {"blank_canvases": 1}}}), revision_id),
        )
    review = run_review(client, revision_id)
    assert review["verdict"] == "broken"
    assert review["score"] == 4.0
    assert review["metrics"] == {"desktop": {"visual": {"blank_canvases": 1}}}
    assert "blank canvas" in json.dumps(review["adjusted"])
    assert '"blank_canvases": 1' in review_text(harness.calls[-1])


def test_builder_claims_and_source_stay_out_of_the_review_prompt(client, monkeypatch):
    revision_id, _, harness = build_revision(client, monkeypatch)
    run_review(client, revision_id)
    call = harness.calls[-1]
    everything = json.dumps(call["messages"])
    assert "The note opens in place." not in everything
    assert "querySelector" not in everything
    assert "<script" not in everything
    assert "A field guide to small discoveries" in review_text(call)
    images = [p for p in call["messages"][1]["content"] if p["type"] == "image_url"]
    assert len(images) == 3
    labels = [p["text"] for p in call["messages"][1]["content"] if p["type"] == "text"]
    assert 'After clicking "Open note":' in labels


def test_component_names_come_from_the_source_and_are_capped():
    source = "".join(f'<div data-component="part-{i % 50}"></div>' for i in range(100))
    names = component_names(source)
    assert len(names) == 40 and names[0] == "part-0"


def test_review_model_override_is_used_for_the_provider_call(client, monkeypatch):
    revision_id, _, harness = build_revision(client, monkeypatch, review_model="judge-model-9")
    review = run_review(client, revision_id)
    assert harness.calls[-1]["config"].model == "judge-model-9"
    assert review["model"] == "judge-model-9"
    put_settings(client, review_model="")
    run_review(client, revision_id)
    assert harness.calls[-1]["config"].model == "offline-model"


def test_shots_endpoint_serves_jpeg(client, monkeypatch):
    revision_id, _, _ = build_revision(client, monkeypatch)
    review = run_review(client, revision_id)
    assert [s["label"] for s in review["shots"]][0] == "Desktop 1280x800"
    response = client.get(review["shots"][2]["url"])
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content == JPEG
    assert client.get(f"/api/reviews/{review['id']}/shots/3").status_code == 404
    assert client.get("/api/reviews/missing/shots/0").status_code == 404


def test_criteria_put_get_round_trip_and_limits(client, monkeypatch):
    revision_id, alternative_id, _ = build_revision(client, monkeypatch)
    path = f"/api/alternatives/{alternative_id}/criteria"
    assert client.get(path).json() == {"criteria": []}
    saved = client.put(
        path,
        headers=same_origin(),
        json={"criteria": [{"text": "The title is readable"}, {"text": "A second check", "source": "brief"}]},
    ).json()["criteria"]
    assert [(c["text"], c["source"]) for c in saved] == [("The title is readable", "user"), ("A second check", "brief")]
    assert saved[0]["id"] == criterion_id("The title is readable")
    assert client.get(path).json()["criteria"] == saved
    too_many = {"criteria": [{"text": f"check {i}"} for i in range(17)]}
    assert client.put(path, headers=same_origin(), json=too_many).status_code == 422
    assert client.put(path, headers=same_origin(), json={"criteria": [{"text": "x" * 201}]}).status_code == 422
    assert client.put("/api/alternatives/missing/criteria", headers=same_origin(), json={"criteria": []}).status_code == 404
    assert client.put(path, json={"criteria": []}).status_code in {400, 403}


def operation_request(client, operation_id: str) -> dict:
    with connect(client.app.state.data_dir) as db:
        row = db.execute("SELECT kind, request_json FROM operations WHERE id=?", (operation_id,)).fetchone()
    return {"kind": row["kind"], **json.loads(row["request_json"])}


def test_improve_composes_instruction_from_failures_and_high_impact_items(client, monkeypatch):
    revision_id, _, harness = build_revision(client, monkeypatch)
    verdicts = review_payload()["verdicts"]
    verdicts[0].update(status="fail", evidence="Heading is tiny")
    harness.payload = review_payload(verdicts=verdicts)
    review = run_review(client, revision_id)
    response = client.post(
        f"/api/revisions/{revision_id}/improve",
        headers=same_origin(**{"Idempotency-Key": "improve-default"}),
        json={"review_id": review["id"]},
    )
    assert response.status_code == 202, response.text
    request = operation_request(client, response.json()["operation_id"])
    assert request["kind"] == "refine"
    assert request["screenshot"] is True
    assert request["targets"] == []
    assert request["_improve_from_review"] == review["id"]
    assert request["instruction"] == (
        "Improve this version using an independent visual review.\n"
        "Fix these checks:\n- " + CRITERION_A + " (observed: Heading is tiny)\n"
        "Apply these improvements:\n- Larger heading: Raise the heading size.\n"
        "Keep everything else unchanged."
    )
    assert wait_for_operation(client, response.json()["operation_id"])["status"] == "succeeded"


def test_improve_honors_explicit_picks_and_validates(client, monkeypatch):
    revision_id, _, _ = build_revision(client, monkeypatch)
    review = run_review(client, revision_id)
    url = f"/api/revisions/{revision_id}/improve"
    bad = client.post(url, headers=same_origin(**{"Idempotency-Key": "improve-bad"}),
                      json={"review_id": review["id"], "improvement_indexes": [5]})
    assert bad.status_code == 422
    missing = client.post(url, headers=same_origin(**{"Idempotency-Key": "improve-missing"}),
                          json={"review_id": "nope"})
    assert missing.status_code == 404
    assert client.post(url, headers=same_origin(), json={"review_id": review["id"]}).status_code == 400
    picked = client.post(
        url,
        headers=same_origin(**{"Idempotency-Key": "improve-picked"}),
        json={"review_id": review["id"], "improvement_indexes": [1], "criterion_ids": [criterion_id(CRITERION_B)]},
    )
    instruction = operation_request(client, picked.json()["operation_id"])["instruction"]
    assert "Softer shadow: Lighten the button shadow." in instruction
    assert "Larger heading" not in instruction
    assert "- " + CRITERION_B + " (observed: Note text changed after the click)" in instruction


def test_improve_instruction_is_trimmed_to_the_limit():
    fixes = [{"text": "c" * 200, "evidence": "e" * 300} for _ in range(8)]
    improvements = [{"title": "t" * 80, "change": "x" * 400} for _ in range(5)]
    text = review_module.compose_instruction(fixes, improvements)
    assert len(text) <= app_module.MAX_INSTRUCTION_LENGTH
    assert text.endswith("Keep everything else unchanged.")


def count_refines(client) -> int:
    with connect(client.app.state.data_dir) as db:
        return db.execute("SELECT COUNT(*) FROM operations WHERE kind='refine'").fetchone()[0]


def test_auto_improve_runs_once_and_never_for_an_improved_version(client, monkeypatch):
    revision_id, _, _ = build_revision(
        client, monkeypatch, review_payload(verdict="improve", score=6.0), review_enabled=True, auto_improve=True
    )
    review = wait_for_review(client, revision_id)
    assert review["auto_improve_operation_id"]
    operation = wait_for_operation(client, review["auto_improve_operation_id"])
    assert operation["status"] == "succeeded"
    child_id = operation["result"]["revision_id"]
    child_review = wait_for_review(client, child_id)
    assert child_review["verdict"] == "improve"
    assert child_review["auto_improve_operation_id"] is None
    assert count_refines(client) == 1


def test_auto_improve_skips_ship_and_when_setting_is_off(client, monkeypatch):
    revision_id, _, _ = build_revision(client, monkeypatch, review_enabled=True, auto_improve=True)
    assert wait_for_review(client, revision_id)["auto_improve_operation_id"] is None
    assert count_refines(client) == 0


def test_auto_improve_off_does_not_start_an_operation(client, monkeypatch):
    revision_id, _, harness = build_revision(client, monkeypatch, review_enabled=True, auto_improve=False)
    harness.payload = review_payload(verdict="improve")
    review = run_review(client, revision_id)
    assert review["auto_improve_operation_id"] is None
    assert count_refines(client) == 0


def test_restart_marks_unfinished_reviews_failed(client, monkeypatch, tmp_path):
    revision_id, alternative_id, _ = build_revision(client, monkeypatch)
    root = client.app.state.data_dir
    with connect(root, immediate=True) as db:
        for name, status in (("r1", "pending"), ("r2", "running"), ("r3", "ready")):
            db.execute(
                "INSERT INTO reviews(id,revision_id,alternative_id,status,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (name, revision_id, alternative_id, status, "2030-01-01", "2030-01-01"),
            )
    with TestClient(create_app(data_dir=root), base_url=ORIGIN):
        pass
    with connect(root) as db:
        rows = {r["id"]: r for r in db.execute("SELECT id,status,error FROM reviews")}
    assert rows["r1"]["status"] == rows["r2"]["status"] == "failed"
    assert rows["r1"]["error"] == "The studio restarted before the review finished."
    assert rows["r3"]["status"] == "ready"


def test_settings_round_trip_and_partial_puts_keep_review_values(client, monkeypatch):
    configure_provider(client)
    initial = client.get("/api/settings").json()
    assert (initial["review_model"], initial["review_enabled"], initial["auto_improve"]) == ("", False, False)
    put_settings(client, review_model=" judge-1 ", review_enabled=True, auto_improve=True)
    saved = client.get("/api/settings").json()
    assert (saved["review_model"], saved["review_enabled"], saved["auto_improve"]) == ("judge-1", True, True)
    put_settings(client)
    assert client.get("/api/settings").json()["review_model"] == "judge-1"
    assert client.get("/api/settings").json()["auto_improve"] is True
    too_long = client.put(
        "/api/settings",
        headers=same_origin(),
        json={"provider_url": PROVIDER_URL, "model": "m", "vision_supported": True, "review_model": "x" * 201},
    )
    assert too_long.status_code == 422


def test_review_settings_fall_back_to_environment(client, monkeypatch):
    monkeypatch.setenv("STUDIO_REVIEW_MODEL", "env-judge")
    monkeypatch.setenv("STUDIO_REVIEW_ENABLED", "1")
    monkeypatch.setenv("STUDIO_AUTO_IMPROVE", "true")
    settings = client.get("/api/settings").json()
    assert (settings["review_model"], settings["review_enabled"], settings["auto_improve"]) == ("env-judge", True, True)
