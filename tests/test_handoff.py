from __future__ import annotations

import io
import json
import zipfile

from test_skills import build_revision, install_skill_mock, make_skill, skill_payload
from test_workflow import (
    API_KEY,
    PROVIDER_URL,
    artifact_html,
    artifact_payload,
    client,  # noqa: F401
    configure_provider,
    create_project,
    directions_payload,
    png_1x1,
    same_origin,
    wait_for_operation,
)
from studio import app as app_module

SECTIONS = [
    "# The Atlas Wall", "## What this is", "## Run it", "## Where things are",
    "## Structure", "## Design system", "## Constraints it was built under", "## Status",
    "## How it got here", "## Verify changes",
]


def fetch(client, revision_id: str, **params) -> zipfile.ZipFile:
    response = client.get(f"/api/revisions/{revision_id}/handoff", params=params)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["cache-control"] == "no-store"
    assert 'filename="the-atlas-wall-project.zip"' in response.headers["content-disposition"]
    return zipfile.ZipFile(io.BytesIO(response.content))


def names(archive: zipfile.ZipFile) -> set[str]:
    prefix = "the-atlas-wall/"
    assert all(name.startswith(prefix) for name in archive.namelist())
    return {name[len(prefix):] for name in archive.namelist()}


def read(archive: zipfile.ZipFile, path: str) -> str:
    return archive.read("the-atlas-wall/" + path).decode()


def test_default_handoff_contents(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch, refine="Make the note larger")
    archive = fetch(client, revision_id)
    assert names(archive) == {
        "index.html", "AGENTS.md", "docs/brief.md", "docs/history.md", "scripts/check_page.py", "project.json",
    }
    assert read(archive, "index.html") == client.get(f"/api/revisions/{revision_id}/export").text
    agents = read(archive, "AGENTS.md")
    positions = [agents.index(heading) for heading in SECTIONS]
    assert positions == sorted(positions)
    assert "## Make new pieces in this style" not in agents
    assert "1. " in agents and "Make the note larger" in agents
    assert "(model claims)" in agents and "(observed)" in agents
    assert "Browser checks were unavailable" in agents
    assert "python3 scripts/check_page.py index.html" in agents
    assert "Made in Possibility Studio over 2 versions." in agents
    assert "#f2eee5" in agents.lower()
    brief = read(archive, "docs/brief.md")
    assert "A field guide to small discoveries" in brief and "The Atlas Wall" in brief
    history = read(archive, "docs/history.md")
    assert history.index("## Version 1") < history.index("## Version 2")
    assert "Instruction: Initial build" in history and "Instruction: Make the note larger" in history
    project = json.loads(read(archive, "project.json"))
    assert project["slug"] == "the-atlas-wall"
    assert project["version"] == 2 and project["revision_id"] == revision_id
    assert project["direction_id"] == "atlas-wall" and project["exported_by"] == "possibility-studio"
    assert project["includes"] == {"history": True, "versions": False, "reference": False, "skill": False}
    for name in archive.namelist():
        text = archive.read(name).decode()
        assert API_KEY not in text and "provider.example" not in text and "/Users/" not in text


def test_next_ideas_appear_when_suggestions_exist(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    for _ in range(300):
        if client.get(f"/api/revisions/{revision_id}").json()["suggestions"]:
            break
        import time
        time.sleep(0.01)
    agents = read(fetch(client, revision_id), "AGENTS.md")
    assert "## Next ideas" in agents and "Sharpen the note" in agents


def test_history_false_drops_docs_and_history_section(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    archive = fetch(client, revision_id, history="false")
    assert names(archive) == {"index.html", "AGENTS.md", "scripts/check_page.py", "project.json"}
    assert "## How it got here" not in read(archive, "AGENTS.md")
    assert json.loads(read(archive, "project.json"))["includes"]["history"] is False


def test_versions_true_adds_every_lineage_document(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch, refine="Make the note larger")
    archive = fetch(client, revision_id, versions="true")
    assert {"versions/v01.html", "versions/v02.html"} <= names(archive)
    assert "versions/v03.html" not in names(archive)
    revision = client.get(f"/api/revisions/{revision_id}").json()
    assert read(archive, "versions/v02.html") == client.get(revision["export_url"]).text
    parent = client.get(f"/api/revisions/{revision['parent_revision_id']}").json()
    assert read(archive, "versions/v01.html") == client.get(parent["export_url"]).text


def test_reference_true_adds_reference_file(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch, reference=True)
    assert "reference/reference.png" not in names(fetch(client, revision_id))
    archive = fetch(client, revision_id, reference="true")
    assert archive.read("the-atlas-wall/reference/reference.png").startswith(b"\x89PNG")
    assert json.loads(read(archive, "project.json"))["includes"]["reference"] is True
    assert client.get(f"/api/revisions/{revision_id}/handoff-options").json()["has_reference"] is True


def test_skill_is_included_from_the_lineage_and_listed(client, monkeypatch):
    first = build_revision(client, monkeypatch)
    install_skill_mock(monkeypatch, skill_payload())
    skill_id = make_skill(client, first, "handoff-skill")["result"]["skill_id"]
    options = client.get(f"/api/revisions/{first}/handoff-options").json()
    assert [item["id"] for item in options["skills"]] == [skill_id]
    assert options["skills"][0]["revision_id"] == first and options["versions"] == 1
    refined = client.post(
        f"/api/revisions/{first}/refine",
        headers=same_origin(**{"Idempotency-Key": "handoff-refine"}),
        json={"instruction": "Make the note larger"},
    ).json()
    child = wait_for_operation(client, refined["operation_id"])["result"]["revision_id"]
    options = client.get(f"/api/revisions/{child}/handoff-options").json()
    assert [item["id"] for item in options["skills"]] == [skill_id] and options["versions"] == 2
    archive = fetch(client, child, skill_id=skill_id)
    assert {"skills/field-note-page/SKILL.md", "skills/field-note-page/references/tokens.md"} <= names(archive)
    agents = read(archive, "AGENTS.md")
    assert "skills/field-note-page/SKILL.md" in agents and "## Make new pieces in this style" in agents
    assert json.loads(read(archive, "project.json"))["includes"]["skill"] is True


def test_skill_from_another_project_and_unknown_ids_are_404(client, monkeypatch):
    first = build_revision(client, monkeypatch)
    install_skill_mock(monkeypatch, skill_payload())
    skill_id = make_skill(client, first, "handoff-other")["result"]["skill_id"]
    configure_provider(client)
    project_id = create_project(client, "A second project")
    directions = client.post(
        f"/api/projects/{project_id}/directions",
        headers=same_origin(**{"Idempotency-Key": "second-directions"}),
        json={"steer": ""},
    ).json()
    wait_for_operation(client, directions["operation_id"])
    selected = client.post(
        f"/api/projects/{project_id}/alternatives",
        headers=same_origin(**{"Idempotency-Key": "second-prototype"}),
        json={"direction_operation_id": directions["operation_id"], "direction_id": "atlas-wall", "additional_instruction": ""},
    ).json()
    second = wait_for_operation(client, selected["operation_id"])["result"]["revision_id"]
    assert client.get(f"/api/revisions/{second}/handoff", params={"skill_id": skill_id}).status_code == 404
    assert client.get(f"/api/revisions/{first}/handoff", params={"skill_id": "missing"}).status_code == 404
    assert client.get("/api/revisions/missing/handoff").status_code == 404
    assert client.get("/api/revisions/missing/handoff-options").status_code == 404


def test_handoff_exports_asset_snapshot_with_manifest(client, monkeypatch):
    configure_provider(client)
    project_id = create_project(client)
    data = png_1x1()
    asset = client.post(
        f"/api/projects/{project_id}/assets?name=field note.png",
        headers=same_origin(**{"Content-Type": "image/png"}),
        content=data,
    ).json()

    async def with_asset(config, messages, *, max_tokens, **_):
        if "creative director" in messages[0]["content"] and "exactly three materially different" not in messages[0]["content"]:
            return {"content": json.dumps({"suggestions": []}), "model": config.model}
        if "exactly three materially different" in messages[0]["content"]:
            return {"content": directions_payload(), "model": config.model}
        html = artifact_html("Asset note").replace("<main>", f'<main><img src="studio-asset:{asset["id"]}" alt="x">')
        return {"content": artifact_payload(html), "model": config.model}

    monkeypatch.setattr(app_module, "chat_completion", with_asset)
    directions = client.post(
        f"/api/projects/{project_id}/directions",
        headers=same_origin(**{"Idempotency-Key": "asset-handoff-directions"}),
        json={"steer": ""},
    ).json()
    wait_for_operation(client, directions["operation_id"])
    selected = client.post(
        f"/api/projects/{project_id}/alternatives",
        headers=same_origin(**{"Idempotency-Key": "asset-handoff-prototype"}),
        json={"direction_operation_id": directions["operation_id"], "direction_id": "atlas-wall", "additional_instruction": ""},
    ).json()
    revision_id = wait_for_operation(client, selected["operation_id"])["result"]["revision_id"]
    archive = fetch(client, revision_id)
    file_name = f"assets/{asset['id']}-field-note.png"
    assert file_name in names(archive)
    assert archive.read("the-atlas-wall/" + file_name) == data
    manifest = json.loads(read(archive, "assets/manifest.json"))
    assert manifest == [
        {"id": asset["id"], "name": "field note.png", "media_type": "image/png", "size": len(data), "file": file_name}
    ]
    assert "data:image/png;base64," in read(archive, "index.html")


def test_plain_handoff_files_reject_secret_markers():
    import pytest
    from studio.handoff import build_handoff

    for name in ("index.html", "versions/old.html", "project.json"):
        with pytest.raises(ValueError):
            build_handoff("site", {}, {name: "provider.example.com"}, {}, ["provider.example.com"], "")


def test_secret_lines_are_removed_and_key_in_brief_fails(client, monkeypatch):
    configure_provider(client)
    client.put("/api/settings", headers=same_origin(), json={
        "provider_url": PROVIDER_URL, "model": "offline-model", "api_key": API_KEY,
        "vision_supported": True, "code_max_tokens": 12000, "reasoning_effort": "", "auto_repair": True,
    })
    revision_id = build_revision(client, monkeypatch)
    with app_module.connect(client.app.state.data_dir, immediate=True) as db:
        db.execute("UPDATE projects SET brief = ?", ("A page\nSee https://x.example/a and /Users/me/file\nend",))
    brief = read(fetch(client, revision_id), "docs/brief.md")
    assert "(removed)" in brief and "/Users/me" not in brief
    with app_module.connect(client.app.state.data_dir, immediate=True) as db:
        db.execute("UPDATE projects SET brief = ?", ("leaked " + API_KEY,))
    response = client.get(f"/api/revisions/{revision_id}/handoff")
    assert response.status_code == 500 and API_KEY not in response.text
