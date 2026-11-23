from __future__ import annotations

import io
import json
import re
import zipfile
from typing import Any

from . import skills as skill_tools

SECRET_MESSAGE = "The handoff contained credentials and was not created."
REMOVED = "(removed)"
STATUS_ORDER = (("implemented", "Implemented"), ("needs_asset", "Needs asset"), ("unsupported", "Unsupported"))
CONSTRAINTS = (
    "One standalone HTML file with inline CSS and JS.",
    "No network requests, external fonts or CDN imports.",
    "No forms or navigation.",
    "Three.js is inlined from a vendored copy when used.",
    "The preview ran in a sandboxed iframe with a strict CSP.",
)


def safe_asset_name(asset: dict[str, Any]) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", asset["name"]).strip("-.")[:80] or "asset"
    return asset["id"] + "-" + name


def clean_links(text: str) -> str:
    return skill_tools.URL_RE.sub("(link removed)", text)


def scrub_lines(text: str, markers: list[str]) -> str:
    return "\n".join(REMOVED if skill_tools.has_secret(line, markers) else line for line in text.split("\n"))


def _list(items: list[str]) -> str:
    return "\n".join("- " + item for item in items)


def _requirements(items: list[dict[str, Any]]) -> list[str]:
    blocks = []
    for status, label in STATUS_ORDER:
        rows = [item for item in items if item.get("status") == status]
        if rows:
            blocks.append(
                "**" + label + "**\n\n"
                + _list([str(item.get("request", "")) + ": " + str(item.get("detail", "")) for item in rows])
            )
    return blocks


def _observed(checks: dict[str, Any]) -> str:
    if not checks or checks.get("status") in (None, "unavailable"):
        errors = checks.get("errors") if checks else None
        return "Browser checks were unavailable for this version." + (" " + str(errors[0]) if errors else "")
    parts = ["Browser check status: " + str(checks["status"]) + "."]
    for view in ("desktop", "narrow"):
        item = checks.get(view)
        if isinstance(item, dict):
            parts.append(
                view.capitalize() + " view (" + str(item.get("viewport_width", "?")) + " px): horizontal overflow "
                + ("yes" if item.get("horizontal_overflow") else "no") + "."
            )
    errors = [str(item) for item in checks.get("errors") or []][:10]
    if errors:
        parts.append("Errors seen:\n\n" + _list(errors))
    return "\n\n".join(parts)


def _direction_lines(direction: dict[str, Any]) -> list[str]:
    lines = []
    for label, key in (
        ("Title", "title"), ("Thesis", "thesis"), ("Axis", "axis"), ("Benefit", "benefit"),
        ("Tradeoff", "tradeoff"), ("Behavior assumption", "behavior_assumption"),
    ):
        if direction.get(key):
            lines.append(label + ": " + str(direction[key]))
    if direction.get("palette"):
        lines.append("Palette: " + ", ".join(item["name"] + " " + item["hex"] for item in direction["palette"]))
    if direction.get("type"):
        lines.append("Type: display " + direction["type"]["display"] + "; body " + direction["type"]["body"])
    return lines


def render_brief_md(project: dict[str, Any], direction: dict[str, Any]) -> str:
    parts = [
        "# Brief",
        clean_links(project["brief"].strip()),
        "## Reference intent\n\n" + (project["reference_intent"] or "none"),
        "## Chosen direction\n\n" + _list(_direction_lines(direction)),
    ]
    return "\n\n".join(parts) + "\n"


def render_history_md(versions: list[dict[str, Any]]) -> str:
    parts = ["# History"]
    for item in versions:
        report = _requirements(item["requirements"])
        parts.append(
            "## Version " + str(item["number"]) + "\n\n"
            + _list([
                "Date: " + item["created_at"],
                "Instruction: " + (clean_links(item["instruction"].strip()) or "Initial build"),
                "Model: " + str(item["model"] or "unknown"),
            ])
            + "\n\n### Requirement report\n\n" + ("\n\n".join(report) if report else "None recorded.")
            + "\n\n### Assumptions (model claims)\n\n"
            + (_list([str(text) for text in item["assumptions"]]) if item["assumptions"] else "None recorded.")
            + "\n\n### Browser check (observed)\n\n" + _observed(item["checks"])
        )
    return "\n\n".join(parts) + "\n"


def render_agents_md(
    *,
    project: dict[str, Any],
    direction: dict[str, Any],
    revision: dict[str, Any],
    versions: list[dict[str, Any]],
    analysis: dict[str, Any],
    files: list[str],
    history: bool,
    skill_name: str | None,
    suggestions: list[dict[str, Any]],
) -> str:
    count = len(versions)
    brief = clean_links(" ".join(project["brief"].split())[:300])
    parts = [
        "# " + project["title"],
        "## What this is\n\n"
        + brief.rstrip(".") + ". Direction: " + str(direction.get("title", "")) + ". " + str(direction.get("thesis", ""))
        + " Made in Possibility Studio over " + str(count) + (" version." if count == 1 else " versions."),
        "## Run it\n\nOpen index.html directly in a browser. Or run "
        "`python3 -m http.server 8000` and open http://localhost:8000.",
        "## Where things are\n\n" + _list(files),
        "## Structure\n\nThe page marks each meaningful part with a data-component attribute. "
        "Keep the names stable so edits can target them.\n\n"
        + (_list(analysis["components"]) if analysis["components"] else "No data-component names found."),
    ]
    design = []
    if analysis["palette"]:
        design.append("**Palette**\n\n" + _list([name + ": " + value for name, value in analysis["palette"]]))
    if direction.get("palette"):
        design.append(
            "**Direction palette**\n\n" + _list([item["name"] + ": " + item["hex"] for item in direction["palette"]])
        )
    if analysis["fonts"]:
        design.append("**Fonts**\n\n" + _list(analysis["fonts"]))
    if direction.get("type"):
        design.append(
            "**Direction type**\n\n- Display: " + direction["type"]["display"] + "\n- Body: " + direction["type"]["body"]
        )
    for label, key in (("Radii", "radii"), ("Shadows", "shadows"), ("Techniques", "techniques")):
        if analysis[key]:
            design.append("**" + label + "**\n\n" + _list(analysis[key]))
    parts.append("## Design system\n\n" + ("\n\n".join(design) if design else "No design tokens found."))
    parts.append(
        "## Constraints it was built under\n\n" + _list(list(CONSTRAINTS))
        + "\n\nThese came from the studio's preview sandbox, not from the design. A project outside the studio "
        "may relax them (split files, add a build step, load real data) as long as it keeps the design system "
        "and component names."
    )
    report = _requirements(revision["requirements"])
    parts.append(
        "## Status\n\n**Requirement report**\n\n" + ("\n\n".join(report) if report else "None recorded.")
        + "\n\n**Assumptions (model claims)**\n\n"
        + (_list([str(text) for text in revision["assumptions"]]) if revision["assumptions"] else "None recorded.")
        + "\n\n**Browser check (observed)**\n\n" + _observed(revision["checks"])
    )
    if history:
        rows = []
        for item in versions:
            text = clean_links(item["instruction"].strip())
            if not text:
                text = "Initial build from the chosen direction." if item["number"] == 1 else "No instruction recorded."
            rows.append(str(item["number"]) + ". " + item["created_at"] + ": " + text)
        parts.append("## How it got here\n\n" + "\n".join(rows))
    parts.append(
        "## Verify changes\n\nRun `python3 scripts/check_page.py index.html`. It loads the page in Chromium at "
        "desktop and narrow widths. It reports script errors, horizontal overflow and a blank canvas.\n\n"
        "Install: `pip install playwright && python3 -m playwright install chromium`"
    )
    if skill_name:
        parts.append(
            "## Make new pieces in this style\n\nRead skills/" + skill_name
            + "/SKILL.md and follow it for new subjects."
        )
    if suggestions:
        parts.append(
            "## Next ideas\n\nThese are model suggestions, not decisions.\n\n"
            + _list([str(item.get("title", "")) + ": " + str(item.get("change", "")) for item in suggestions])
        )
    return "\n\n".join(parts) + "\n"


def manifest_json(assets: list[dict[str, Any]]) -> str:
    return json.dumps(
        [
            {
                "id": item["id"], "name": item["name"], "media_type": item["media_type"],
                "size": item["size"], "file": "assets/" + safe_asset_name(item),
            }
            for item in assets
        ],
        indent=2,
    ) + "\n"


def build_handoff(
    slug: str,
    docs: dict[str, str],
    plain: dict[str, str],
    blobs: dict[str, bytes],
    markers: list[str],
    api_key: str,
) -> bytes:
    if api_key and (
        any(api_key in value for value in (*docs.values(), *plain.values()))
        or any(api_key.encode("utf-8") in value for value in blobs.values())
    ):
        raise ValueError(SECRET_MESSAGE)
    if any(skill_tools.has_secret(value, markers) for value in plain.values()):
        raise ValueError(SECRET_MESSAGE)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, value in docs.items():
            archive.writestr(slug + "/" + path, scrub_lines(value, markers))
        for path, value in plain.items():
            archive.writestr(slug + "/" + path, value)
        for path, data in blobs.items():
            archive.writestr(slug + "/" + path, data)
    return buffer.getvalue()
