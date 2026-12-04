from __future__ import annotations

import importlib.util
import io
import json
import struct
import zipfile
import zlib
from pathlib import Path

from studio import app as app_module
from test_workflow import (
    API_KEY,
    client,  # noqa: F401
    configure_provider,
    create_project,
    install_provider_mock,
    same_origin,
    upload_reference,
    wait_for_operation,
)

CHECK_PAGE = Path(__file__).parent.parent / "studio" / "skill_files" / "check_page.py"


def load_check_page():
    spec = importlib.util.spec_from_file_location("check_page", CHECK_PAGE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def skill_payload(**changes) -> dict:
    payload = {
        "name": "field-note-page",
        "description": "Makes a quiet field note page. Use when a short editorial page is needed.",
        "goal": "Build a one-screen page with a paper background and one interactive note.",
        "variables": [
            {"name": "subject", "meaning": "What the note is about", "example": "moss on a wall"},
            {"name": "accent", "meaning": "The one signal color", "example": "#d9482b"},
        ],
        "done_means": ["One page", "Note opens", "No overflow", "System fonts only"],
        "steps": [
            {"do": "Set the paper background.", "expect": "A warm off-white page", "if_not": "Check the body rule"},
            {"do": "Add the heading.", "expect": "A serif heading", "if_not": "Set the font stack"},
            {"do": "Add the button.", "expect": "A large button", "if_not": "Add padding"},
            {"do": "Wire the click.", "expect": "The note text changes", "if_not": "Check the selector"},
        ],
        "decisions": [
            {"choice": "Serif heading", "reason": "It reads as editorial."},
            {"choice": "One accent", "reason": "It keeps focus."},
            {"choice": "Large button", "reason": "It is easy to hit."},
        ],
        "donts": [
            {"avoid": "Do not load web fonts.", "because": "The page must work offline."},
            {"avoid": "Do not add a framework.", "because": "The page is one file."},
        ],
        "verify": ["The note opens on click"],
        "snippets": [],
    }
    payload.update(changes)
    return payload


def install_skill_mock(monkeypatch, payload: dict):
    calls: list[dict] = []
    delegate = app_module.chat_completion

    async def fake_chat(config, messages, *, max_tokens, **kwargs):
        if "distill a successful creative session" in messages[0]["content"]:
            calls.append({"messages": messages, "max_tokens": max_tokens, "json_schema": kwargs.get("json_schema")})
            return {"content": json.dumps(payload), "model": config.model}
        return await delegate(config, messages, max_tokens=max_tokens, **kwargs)

    monkeypatch.setattr(app_module, "chat_completion", fake_chat)
    return calls


def build_revision(client, monkeypatch, *, reference: bool = False, refine: str = "") -> str:
    install_provider_mock(monkeypatch)
    configure_provider(client)
    project_id = create_project(client)
    if reference:
        upload_reference(client, project_id)
    directions = client.post(
        f"/api/projects/{project_id}/directions",
        headers=same_origin(**{"Idempotency-Key": "skill-directions"}),
        json={"steer": ""},
    ).json()
    wait_for_operation(client, directions["operation_id"])
    selected = client.post(
        f"/api/projects/{project_id}/alternatives",
        headers=same_origin(**{"Idempotency-Key": "skill-prototype"}),
        json={
            "direction_operation_id": directions["operation_id"],
            "direction_id": "atlas-wall",
            "additional_instruction": "",
        },
    ).json()
    operation = wait_for_operation(client, selected["operation_id"])
    assert operation["status"] == "succeeded", operation.get("error")
    revision_id = operation["result"]["revision_id"]
    if refine:
        refined = client.post(
            f"/api/revisions/{revision_id}/refine",
            headers=same_origin(**{"Idempotency-Key": "skill-refine"}),
            json={"instruction": refine},
        ).json()
        operation = wait_for_operation(client, refined["operation_id"])
        assert operation["status"] == "succeeded", operation.get("error")
        revision_id = operation["result"]["revision_id"]
    return revision_id


def make_skill(client, revision_id: str, key: str, **body) -> dict:
    response = client.post(
        f"/api/revisions/{revision_id}/skill",
        headers=same_origin(**{"Idempotency-Key": key}),
        json=body,
    )
    assert response.status_code == 202, response.text
    return wait_for_operation(client, response.json()["operation_id"])


def bundle_names(client, skill_id: str) -> tuple[zipfile.ZipFile, list[str]]:
    response = client.get(f"/api/skills/{skill_id}/bundle")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert 'filename="field-note-page.zip"' in response.headers["content-disposition"]
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    return archive, sorted(archive.namelist())


def test_skill_happy_path_builds_default_bundle(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch, refine="Make the note larger")
    calls = install_skill_mock(monkeypatch, skill_payload())
    operation = make_skill(client, revision_id, "skill-one", focus="Keep it calm")
    assert operation["status"] == "succeeded", operation.get("error")
    skill_id = operation["result"]["skill_id"]
    assert calls[0]["max_tokens"] == 12000
    assert calls[0]["json_schema"]["name"] == "skill"
    assert "Keep it calm" in calls[0]["messages"][1]["content"]
    assert "Make the note larger" in calls[0]["messages"][1]["content"]

    skill = client.get(f"/api/skills/{skill_id}").json()
    assert skill["revision_id"] == revision_id
    assert skill["parent_skill_id"] is None
    assert [item["path"] for item in skill["files"]] == [
        "SKILL.md", "references/tokens.md", "scripts/check_page.py",
    ]
    markdown = skill["skill_md"]
    assert markdown.startswith('---\nname: field-note-page\ndescription: "Makes a quiet')
    headings = [
        "# Field Note Page", "## Goal", "## Variables", "## Done means", "## Before you start",
        "## Steps", "## Decisions (and why)", "## Don't", "## Verify before you say you're done",
        "## Reference",
    ]
    positions = [markdown.index("\n" + heading + "\n") if heading != headings[0] else markdown.index(heading) for heading in headings]
    assert positions == sorted(positions)
    assert "## Snippets" not in markdown
    assert "| subject | What the note is about | moss on a wall |" in markdown
    assert "1. **Set the paper background.** You should see: A warm off-white page. If not: Check the body rule." in markdown
    assert "references/lineage.md" not in markdown
    assert markdown.endswith(
        "Distilled from one Possibility Studio session. Untested recipe: run it and adjust.\n"
    )

    archive, names = bundle_names(client, skill_id)
    assert names == [
        "field-note-page/SKILL.md",
        "field-note-page/references/tokens.md",
        "field-note-page/scripts/check_page.py",
    ]
    assert archive.read("field-note-page/SKILL.md").decode() == markdown
    tokens = archive.read("field-note-page/references/tokens.md").decode()
    assert "| --" not in tokens and "## Direction palette" in tokens and "| paper | #f2eee5 |" in tokens
    assert all(API_KEY not in archive.read(name).decode() for name in archive.namelist())
    listing = client.get(f"/api/revisions/{revision_id}/skills").json()["skills"]
    assert [item["id"] for item in listing] == [skill_id]
    assert client.post(
        "/api/revisions/missing/skill", headers=same_origin(**{"Idempotency-Key": "nope"}), json={}
    ).status_code == 404


def test_skill_include_lineage_adds_refine_instructions(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch, refine="Make the note larger")
    install_skill_mock(monkeypatch, skill_payload())
    operation = make_skill(client, revision_id, "skill-lineage", include_lineage=True)
    skill_id = operation["result"]["skill_id"]
    archive, names = bundle_names(client, skill_id)
    assert "field-note-page/references/lineage.md" in names
    lineage = archive.read("field-note-page/references/lineage.md").decode()
    assert "Make the note larger" in lineage
    assert "A field guide to small discoveries" in lineage
    assert "[Session lineage](references/lineage.md)" in client.get(f"/api/skills/{skill_id}").json()["skill_md"]


def test_skill_include_reference_adds_reference_image(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch, reference=True)
    install_skill_mock(monkeypatch, skill_payload())
    operation = make_skill(client, revision_id, "skill-reference", include_reference=True)
    archive, names = bundle_names(client, operation["result"]["skill_id"])
    assert "field-note-page/assets/reference.png" in names
    assert archive.read("field-note-page/assets/reference.png").startswith(b"\x89PNG")


def test_skill_screenshot_is_skipped_when_unavailable(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    install_skill_mock(monkeypatch, skill_payload())

    async def no_browser(source):
        return None, "Playwright is not installed."

    monkeypatch.setattr(app_module, "screenshot_page", no_browser)
    operation = make_skill(client, revision_id, "skill-shot", include_screenshot=True)
    assert operation["status"] == "succeeded"
    skill = client.get(f"/api/skills/{operation['result']['skill_id']}").json()
    assert skill["options"]["screenshot_skipped"] == "Playwright is not installed."
    assert all(item["path"] != "assets/final.png" for item in skill["files"])


def test_skill_that_copies_the_page_fails_with_a_bounded_error(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    source = client.get(f"/api/revisions/{revision_id}").json()["source_html"]
    steps = skill_payload()["steps"]
    steps[0]["do"] = source[60:460]
    install_skill_mock(monkeypatch, skill_payload(steps=steps))
    operation = make_skill(client, revision_id, "skill-leak")
    assert operation["status"] == "failed"
    assert operation["error"] == "The skill copied the finished page. Try again."


def test_skill_snippet_over_forty_lines_fails(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    snippet = {"purpose": "A long rule", "language": "css", "code": "\n".join(".a{}" for _ in range(41))}
    install_skill_mock(monkeypatch, skill_payload(snippets=[snippet]))
    operation = make_skill(client, revision_id, "skill-long")
    assert operation["status"] == "failed"
    assert operation["error"] == "A skill snippet was invalid or too long."


def test_skill_provider_failure_is_a_failed_operation(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    delegate = app_module.chat_completion

    async def failing(config, messages, *, max_tokens, **kwargs):
        if "distill a successful creative session" in messages[0]["content"]:
            raise app_module.ProviderError("The provider refused the request.")
        return await delegate(config, messages, max_tokens=max_tokens, **kwargs)

    monkeypatch.setattr(app_module, "chat_completion", failing)
    operation = make_skill(client, revision_id, "skill-fail")
    assert operation["status"] == "failed"
    assert operation["error"] == "The provider refused the request."


def test_skill_edit_creates_a_child_and_rejects_leaks(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    install_skill_mock(monkeypatch, skill_payload())
    skill_id = make_skill(client, revision_id, "skill-edit")["result"]["skill_id"]
    original = client.get(f"/api/skills/{skill_id}").json()
    edited_text = original["skill_md"].replace("quiet field note page", "calm field note page")
    response = client.post(
        f"/api/skills/{skill_id}/edit", headers=same_origin(), json={"skill_md": edited_text}
    )
    assert response.status_code == 200
    child = client.get(f"/api/skills/{response.json()['skill_id']}").json()
    assert child["parent_skill_id"] == skill_id
    assert "calm field note page" in child["skill_md"]
    assert child["files"][1:] == original["files"][1:]
    assert child["model"] == original["model"]
    assert len(client.get(f"/api/revisions/{revision_id}/skills").json()["skills"]) == 2

    source = client.get(f"/api/revisions/{revision_id}").json()["source_html"]
    leaking = client.post(
        f"/api/skills/{skill_id}/edit",
        headers=same_origin(),
        json={"skill_md": "---\nname: field-note-page\n---\n" + source[60:460]},
    )
    assert leaking.status_code == 422
    assert leaking.json()["detail"] == "The skill copied the finished page. Try again."
    no_frontmatter = client.post(
        f"/api/skills/{skill_id}/edit", headers=same_origin(), json={"skill_md": "# Title"}
    )
    assert no_frontmatter.status_code == 422
    secret = client.post(
        f"/api/skills/{skill_id}/edit",
        headers=same_origin(),
        json={"skill_md": "---\nname: field-note-page\n---\nAuthorization: Bearer " + API_KEY},
    )
    assert secret.status_code == 422
    assert API_KEY not in secret.text


def test_skill_post_rejects_cross_origin(client, monkeypatch):
    revision_id = build_revision(client, monkeypatch)
    response = client.post(
        f"/api/revisions/{revision_id}/skill",
        headers={"Origin": "http://evil.example", "Idempotency-Key": "skill-evil"},
        json={},
    )
    assert response.status_code == 403


def png_bytes(width: int, height: int, pixel_at) -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))

    rows = b"".join(
        b"\x00" + b"".join(bytes(pixel_at(x, y)) for x in range(width)) for y in range(height)
    )
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def test_check_page_png_decoder_measures_blank_canvases():
    check_page = load_check_page()
    blank = png_bytes(10, 10, lambda x, y: (20, 20, 20))
    width, height, channels, rows = check_page.decode_png(blank)
    assert (width, height, channels) == (10, 10, 3)
    assert rows[3][:3] == bytearray((20, 20, 20))
    assert check_page.changed_share(blank) == 0
    nearly_blank = png_bytes(10, 10, lambda x, y: (30, 20, 20))
    assert check_page.changed_share(nearly_blank) == 0
    drawn = png_bytes(10, 10, lambda x, y: (255, 255, 255) if x < 5 else (20, 20, 20))
    assert check_page.changed_share(drawn) == 0.5
    assert check_page.changed_share(drawn) >= check_page.BLANK_SHARE
