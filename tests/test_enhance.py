from __future__ import annotations

import json

from test_skills import build_revision
from test_workflow import client, configure_provider, same_origin  # noqa: F401
from studio import enhance as enhance_module
from studio.provider import ProviderError


def mock_completion(monkeypatch, *, deltas=(), reasoning=0, content=None, error=None, seen=None):
    async def fake(config, messages, *, max_tokens, json_schema=None, on_delta=None):
        if seen is not None:
            seen.update(messages=messages, max_tokens=max_tokens, json_schema=json_schema)
        for _ in range(reasoning):
            on_delta("hmm", True)
        for piece in deltas:
            on_delta(piece)
        if error:
            raise ProviderError(error)
        return {"content": content if content is not None else "".join(deltas), "model": "offline-model"}

    monkeypatch.setattr(enhance_module, "chat_completion", fake)


def post(client, **body):
    payload = {"text": "A calm field guide", "mode": "brief", "level": "bold", **body}
    return client.post("/api/enhance", headers=same_origin(), json=payload)


def events(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(line) for line in response.text.splitlines() if line]


def test_stream_deltas_then_done(client, monkeypatch):
    configure_provider(client)
    seen = {}
    mock_completion(monkeypatch, deltas=["Intent: ", "a quiet guide."], seen=seen)
    result = events(post(client))
    assert result[0] == {"type": "delta", "text": "Intent: "}
    assert result[-1] == {"type": "done", "text": "Intent: a quiet guide."}
    assert seen["json_schema"] is None and seen["max_tokens"] <= 16000
    assert "A calm field guide" in seen["messages"][1]["content"]
    assert "at most 250 words" in seen["messages"][0]["content"].lower()


def test_thinking_events_are_throttled(client, monkeypatch):
    configure_provider(client)
    mock_completion(monkeypatch, reasoning=50, deltas=["ok"])
    result = events(post(client))
    thinking = [item for item in result if item["type"] == "thinking"]
    assert len(thinking) == 1 and thinking[0]["chunks"] == 1
    assert result[-1]["type"] == "done"


def test_edit_grounding_has_direction_and_components_not_source(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch, refine="Make the note larger")
    from studio.store import connect
    with connect(client.app.state.data_dir, immediate=True) as db:
        db.execute(
            "UPDATE revisions SET source_html = source_html || ? WHERE id = ?",
            ('<p data-component="hero-title">x</p>', revision_id),
        )
    seen = {}
    mock_completion(monkeypatch, deltas=["Done."], seen=seen)
    result = events(post(client, mode="edit", level="subtle", text="make it bolder", revision_id=revision_id))
    assert result[-1]["type"] == "done"
    user = seen["messages"][1]["content"]
    assert "Direction: " in user and "Make the note larger" in user
    assert "make it bolder" in user
    assert "<html" not in user.lower() and "<script" not in user.lower()
    assert "Named parts (data-component): hero-title" in user
    assert "<p data-component" not in user


def test_component_names_capped_and_unique():
    source = "".join(f'<div data-component="part-{i % 50}"></div>' for i in range(200))
    names = enhance_module.component_names(source)
    assert len(names) == 40 and len(set(names)) == 40
    context = enhance_module.grounding({"title": "T", "thesis": "S"}, source, ["a", "", "b", "c", "d"])
    assert "<div" not in context and '["b", "c", "d"]' in context


def test_validation_422(client, monkeypatch):
    configure_provider(client)
    mock_completion(monkeypatch, deltas=["x"])
    assert post(client, text="").status_code == 422
    assert post(client, text="x" * 5001).status_code == 422
    assert post(client, mode="rewrite").status_code == 422
    assert post(client, level="loud").status_code == 422


def test_provider_not_configured(client, monkeypatch):
    mock_completion(monkeypatch, deltas=["x"])
    response = post(client)
    assert response.status_code == 409 and "provider" in response.json()["detail"].lower()


def test_unknown_revision_404(client, monkeypatch):
    configure_provider(client)
    mock_completion(monkeypatch, deltas=["x"])
    assert post(client, mode="edit", revision_id="missing").status_code == 404


def test_cross_origin_403(client, monkeypatch):
    configure_provider(client)
    mock_completion(monkeypatch, deltas=["x"])
    body = {"text": "hi", "mode": "brief", "level": "subtle"}
    assert client.post("/api/enhance", headers={"Origin": "https://evil.example"}, json=body).status_code == 403
    assert client.post("/api/enhance", json=body).status_code == 403


def test_provider_failure_is_error_line(client, monkeypatch):
    configure_provider(client)
    mock_completion(monkeypatch, error="The provider returned HTTP 500.")
    result = events(post(client))
    assert result == [{"type": "error", "message": "The provider returned HTTP 500."}]


def test_fences_and_preamble_stripped():
    assert enhance_module.clean_text("```markdown\nIntent: x\n```") == "Intent: x"
    assert enhance_module.clean_text("Here is the rewritten brief:\n\nIntent: x") == "Intent: x"
    assert enhance_module.clean_text("Here is a thing that stays.") == "Here is a thing that stays."


def test_done_text_is_cleaned(client, monkeypatch):
    configure_provider(client)
    mock_completion(monkeypatch, deltas=["Sure, here"], content="Here's the rewrite:\n\nIntent: x")
    assert events(post(client))[-1] == {"type": "done", "text": "Intent: x"}


def test_nothing_saved(client, monkeypatch):
    from studio.store import connect
    configure_provider(client)
    mock_completion(monkeypatch, deltas=["x"])
    events(post(client))
    with connect(client.app.state.data_dir) as db:
        assert db.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
