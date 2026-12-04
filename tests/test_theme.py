from __future__ import annotations

import time

import pytest

from test_workflow import (
    artifact_payload,
    client,  # noqa: F401
    configure_provider,
    create_project,
    install_provider_mock,
    same_origin,
    wait_for_operation,
)
from studio import app as app_module
from studio.store import connect

THEMED = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Themed</title>
<style>
:root{--ink:#111111;--paper:#F2EEE5;--glow:rgb(10 20 30 / 50%);--gap:12px}
@media (prefers-color-scheme: dark){:root{--ink:#eeeeee;--paper:#111111}}
body{background:#abc123;color:var(--ink);border-color:#ABC123;outline-color:#abc1234d}
a{color:#fa0}
</style></head>
<body><main><h1>Themed</h1><button id="open" type="button">Open</button></main>
<script>const tint = 0xABC123; const other = 0xabc1234;</script>
</body></html>"""


def test_literal_changes_preserve_selectors_and_apply_simultaneously():
    from studio.theme import apply_changes, parse_theme

    source = '<style>#abc { color: #abc; background: #fff }</style><div id="abc"></div>'
    changes = [
        {"kind": "literal", "from": "#aabbcc", "value": "#ffffff"},
        {"kind": "literal", "from": "#ffffff", "value": "#ff0000"},
    ]
    assert parse_theme(source)["literals"][0]["uses"] == 1
    assert apply_changes(source, changes) == (
        '<style>#abc { color: #ffffff; background: #ff0000 }</style><div id="abc"></div>'
    )


def build_themed(client, monkeypatch) -> tuple[str, list]:
    calls = install_provider_mock(monkeypatch)
    configure_provider(client)
    project_id = create_project(client)
    directions = client.post(
        f"/api/projects/{project_id}/directions",
        headers=same_origin(**{"Idempotency-Key": "t-directions"}),
        json={"steer": ""},
    ).json()
    wait_for_operation(client, directions["operation_id"])
    original = app_module.chat_completion

    async def themed_chat(config, messages, *, max_tokens, **kwargs):
        if "exactly three materially different" in messages[0]["content"] or "creative director" in messages[0]["content"]:
            return await original(config, messages, max_tokens=max_tokens, **kwargs)
        return {"content": artifact_payload(THEMED), "model": config.model}

    monkeypatch.setattr(app_module, "chat_completion", themed_chat)
    selected = client.post(
        f"/api/projects/{project_id}/alternatives",
        headers=same_origin(**{"Idempotency-Key": "t-prototype"}),
        json={"direction_operation_id": directions["operation_id"], "direction_id": "atlas-wall",
              "additional_instruction": ""},
    ).json()
    operation = wait_for_operation(client, selected["operation_id"])
    assert operation["status"] == "succeeded", operation.get("error")
    revision_id = operation["result"]["revision_id"]
    wait_for_suggestions(client, revision_id)
    calls.clear()

    async def forbidden(*args, **kwargs):
        raise AssertionError("provider must not be called")

    monkeypatch.setattr(app_module, "chat_completion", forbidden)
    return revision_id, calls


def wait_for_suggestions(client, revision_id: str) -> None:
    for _ in range(300):
        with connect(client.app.state.data_dir) as db:
            row = db.execute("SELECT suggestions_status FROM revisions WHERE id=?", (revision_id,)).fetchone()
        if row["suggestions_status"] != "pending":
            return
        time.sleep(0.01)


def post(client, revision_id: str, changes: list, key: str = "theme-1"):
    return client.post(
        f"/api/revisions/{revision_id}/theme",
        headers=same_origin(**{"Idempotency-Key": key}),
        json={"changes": changes},
    )


def source_of(client, revision_id: str) -> str:
    return client.get(f"/api/revisions/{revision_id}/export").text


def test_get_parses_vars_and_literals(client, monkeypatch):
    revision_id, _ = build_themed(client, monkeypatch)
    data = client.get(f"/api/revisions/{revision_id}/theme").json()
    by_name = {item["name"]: item for item in data["vars"]}
    assert set(by_name) == {"--ink", "--paper", "--glow"}
    assert by_name["--ink"]["declarations"] == 2
    assert by_name["--ink"]["values"] == ["#111111", "#eeeeee"]
    assert by_name["--glow"]["value"] == "rgb(10 20 30 / 50%)"
    literals = {item["value"]: item for item in data["literals"]}
    assert literals["#abc123"]["uses"] == 3
    assert literals["#abc123"]["var_names"] == []
    assert literals["#ffaa00"]["uses"] == 1
    assert literals["#abc1234d"]["uses"] == 1
    assert "#111111" not in literals
    assert client.get("/api/revisions/missing/theme").status_code == 404


def test_var_change_rewrites_every_declaration(client, monkeypatch):
    revision_id, calls = build_themed(client, monkeypatch)
    response = post(client, revision_id, [{"kind": "var", "name": "--ink", "value": "#222222"}])
    assert response.status_code == 202
    operation = wait_for_operation(client, response.json()["operation_id"])
    assert operation["status"] == "succeeded", operation.get("error")
    child_id = operation["result"]["revision_id"]
    html = source_of(client, child_id)
    assert html.count("--ink:#222222") == 2
    assert "#eeeeee" not in html and "--paper:#F2EEE5" in html
    with connect(client.app.state.data_dir) as db:
        child = db.execute("SELECT * FROM revisions WHERE id=?", (child_id,)).fetchone()
        parent = db.execute("SELECT * FROM revisions WHERE id=?", (revision_id,)).fetchone()
        kind = db.execute("SELECT kind FROM operations WHERE id=?", (operation["id"],)).fetchone()[0]
        reviews = db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
    assert kind == "theme"
    assert child["parent_revision_id"] == revision_id
    assert child["alternative_id"] == parent["alternative_id"]
    assert child["instruction"] == "Colors: --ink #111111 → #222222"
    assert child["suggestions_status"] == parent["suggestions_status"] == "ready"
    assert child["suggestions_json"] == parent["suggestions_json"]
    assert parent["source_html"] == THEMED
    assert reviews == 0
    assert calls == []


def test_literal_change_rewrites_hex_and_js_forms_only(client, monkeypatch):
    revision_id, _ = build_themed(client, monkeypatch)
    response = post(client, revision_id, [{"kind": "literal", "from": "#abc123", "value": "#def456"}])
    operation = wait_for_operation(client, response.json()["operation_id"])
    assert operation["status"] == "succeeded", operation.get("error")
    child_id = operation["result"]["revision_id"]
    html = source_of(client, child_id)
    assert html.count("#def456") == 2
    assert "0xdef456;" in html
    assert "#abc123" not in html.lower().replace("#abc1234d", "")
    assert "#abc1234d" in html
    assert "0xabc1234" in html
    assert "--paper:#F2EEE5" in html
    with connect(client.app.state.data_dir) as db:
        instruction = db.execute("SELECT instruction FROM revisions WHERE id=?", (child_id,)).fetchone()[0]
    assert instruction == "Colors: #abc123 → #def456"


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "var", "name": "--ink", "value": "red;}</style><script>alert(1)</script>"},
        {"kind": "var", "name": "--ink", "value": "url(x)"},
        {"kind": "var", "name": "--ink", "value": "var(--paper)"},
        {"kind": "var", "name": "--ink", "value": "#111 /* x */"},
        {"kind": "var", "name": "--ink", "value": "red"},
        {"kind": "var", "name": "--missing", "value": "#111111"},
        {"kind": "var", "name": "--in k", "value": "#111111"},
        {"kind": "var", "name": "--gap", "value": "#111111"},
        {"kind": "literal", "from": "#abc123", "value": "rgb(1 2 3)"},
        {"kind": "literal", "from": "#123456", "value": "#654321"},
        {"kind": "literal", "from": "#abc12", "value": "#654321"},
    ],
)
def test_invalid_changes_are_422(client, monkeypatch, change):
    revision_id, _ = build_themed(client, monkeypatch)
    response = post(client, revision_id, [change])
    assert response.status_code == 422
    assert "alert" not in response.text and "url(x)" not in response.text
    with connect(client.app.state.data_dir) as db:
        assert db.execute("SELECT COUNT(*) FROM operations WHERE kind='theme'").fetchone()[0] == 0


def test_change_count_limit_and_origin(client, monkeypatch):
    from studio.theme import MAX_CHANGES

    revision_id, _ = build_themed(client, monkeypatch)
    many = [{"kind": "var", "name": "--ink", "value": "#222222"}] * (MAX_CHANGES + 1)
    assert post(client, revision_id, many).status_code == 422
    assert post(client, revision_id, []).status_code == 422
    forbidden = client.post(
        f"/api/revisions/{revision_id}/theme",
        headers={"Origin": "http://evil.example", "Idempotency-Key": "x"},
        json={"changes": [{"kind": "var", "name": "--ink", "value": "#222222"}]},
    )
    assert forbidden.status_code == 403


def test_idempotent_post_returns_same_operation(client, monkeypatch):
    revision_id, _ = build_themed(client, monkeypatch)
    change = [{"kind": "var", "name": "--paper", "value": "#ffffff"}]
    first = post(client, revision_id, change, "same-key").json()
    wait_for_operation(client, first["operation_id"])
    second = post(client, revision_id, change, "same-key").json()
    assert second == {"operation_id": first["operation_id"], "status": "existing"}


def test_choose_direction_with_edited_palette(client, monkeypatch):
    install_provider_mock(monkeypatch)
    configure_provider(client)
    project_id = create_project(client)
    directions = client.post(
        f"/api/projects/{project_id}/directions",
        headers=same_origin(**{"Idempotency-Key": "p-directions"}),
        json={"steer": ""},
    ).json()
    wait_for_operation(client, directions["operation_id"])
    palette = [{"name": "Kelp", "hex": "#1E3B2F"}, {"name": "Foam", "hex": "#f4f1ea"},
               {"name": "Coral", "hex": "#e0604a"}, {"name": "Tide", "hex": "#2b6f8f"}]
    base = {"direction_operation_id": directions["operation_id"], "direction_id": "atlas-wall",
            "additional_instruction": ""}
    bad = client.post(
        f"/api/projects/{project_id}/alternatives",
        headers=same_origin(**{"Idempotency-Key": "p-bad"}),
        json={**base, "palette": [{"name": "x", "hex": "red;}"}] * 4},
    )
    assert bad.status_code == 422
    selected = client.post(
        f"/api/projects/{project_id}/alternatives",
        headers=same_origin(**{"Idempotency-Key": "p-good"}),
        json={**base, "palette": palette},
    ).json()
    wait_for_operation(client, selected["operation_id"])
    with connect(client.app.state.data_dir) as db:
        row = db.execute("SELECT direction_json FROM alternatives WHERE id=?", (selected["alternative_id"],)).fetchone()
    assert '"#1e3b2f"' in row["direction_json"] and '"Kelp"' in row["direction_json"]
