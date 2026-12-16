from __future__ import annotations

import io
import re
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .provider import ProviderError

NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
LANGUAGE_RE = re.compile(r"[A-Za-z0-9+#.-]{1,20}")
COLOR_RE = re.compile(r"^(#[0-9a-fA-F]{3,8}|(?:rgb|rgba|hsl|hsla|oklch|oklab|lab|lch|color-mix)\(.*\))$")
URL_RE = re.compile(r"https?://\S+")
MAX_TEXT = 600
MAX_SNIPPET_LINES = 40
MAX_SNIPPET_CHARS = 3000
LEAK_WINDOW = 120
LEAK_MESSAGE = "The skill copied the finished page. Try again."
SECRET_MESSAGE = "The skill contained credentials or local paths. Try again."
BOUNDED_MESSAGES = {LEAK_MESSAGE, SECRET_MESSAGE}

SKILL_FORMAT = {
    "name": "skill",
    "schema": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "maxLength": 50},
            "description": {"type": "string", "maxLength": 1000},
            "goal": {"type": "string", "maxLength": 1500},
            "variables": {
                "type": "array",
                "minItems": 2,
                "maxItems": 8,
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "maxLength": 600},
                        "meaning": {"type": "string", "maxLength": 600},
                        "example": {"type": "string", "maxLength": 600},
                    },
                    "required": ["name", "meaning", "example"],
                    "additionalProperties": False,
                },
            },
            "done_means": {"type": "array", "minItems": 4, "maxItems": 10, "items": {"type": "string", "maxLength": 600}},
            "steps": {
                "type": "array",
                "minItems": 4,
                "maxItems": 14,
                "items": {
                    "type": "object",
                    "properties": {
                        "do": {"type": "string", "maxLength": 600},
                        "expect": {"type": "string", "maxLength": 600},
                        "if_not": {"type": "string", "maxLength": 600},
                    },
                    "required": ["do", "expect", "if_not"],
                    "additionalProperties": False,
                },
            },
            "decisions": {
                "type": "array",
                "minItems": 3,
                "maxItems": 12,
                "items": {
                    "type": "object",
                    "properties": {
                        "choice": {"type": "string", "maxLength": 600},
                        "reason": {"type": "string", "maxLength": 600},
                    },
                    "required": ["choice", "reason"],
                    "additionalProperties": False,
                },
            },
            "donts": {
                "type": "array",
                "minItems": 2,
                "maxItems": 12,
                "items": {
                    "type": "object",
                    "properties": {
                        "avoid": {"type": "string", "maxLength": 600},
                        "because": {"type": "string", "maxLength": 600},
                    },
                    "required": ["avoid", "because"],
                    "additionalProperties": False,
                },
            },
            "verify": {"type": "array", "minItems": 1, "maxItems": 6, "items": {"type": "string", "maxLength": 600}},
            "snippets": {
                "type": "array",
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "properties": {
                        "purpose": {"type": "string", "maxLength": 600},
                        "language": {"type": "string", "maxLength": 20},
                        "code": {"type": "string", "maxLength": 3000},
                    },
                    "required": ["purpose", "language", "code"],
                    "additionalProperties": False,
                },
            },
        },
        "required": [
            "name", "description", "goal", "variables", "done_means", "steps",
            "decisions", "donts", "verify", "snippets",
        ],
        "additionalProperties": False,
    },
}

TECHNIQUES = (
    (("THREE.", "WebGLRenderer"), "Three.js WebGL scene"),
    (("ShaderMaterial", "fragmentShader"), "Custom WebGL shaders"),
    (("GLTFLoader",), "GLTF model loading"),
    (("getContext(",), "Canvas drawing"),
    (("AudioContext", "webkitAudioContext"), "Web Audio synthesis"),
    (("<feTurbulence", "<filter"), "SVG filters"),
    (("perspective(", "preserve-3d"), "CSS 3D transforms"),
    (("<video",), "Video"),
    (("requestAnimationFrame",), "Animation loop"),
    (("IntersectionObserver",), "Scroll reveal"),
    (("prefers-reduced-motion",), "Reduced-motion support"),
    (("pointermove", "pointerdown"), "Pointer interaction"),
)


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:50].strip("-")
    return slug


def _squash(text: str) -> str:
    return " ".join(text.split())


def _common(pattern: str, source: str, limit: int, skip: tuple[str, ...] = ("none",)) -> list[str]:
    values = [_squash(match) for match in re.findall(pattern, source)]
    counts = Counter(value for value in values if value and value.lower() not in skip)
    return [value for value, _ in counts.most_common(limit)]


_STYLE_BLOCK_RE = re.compile(r"<style\b[^>]*>(.*?)</style\s*>", re.I | re.S)


def analyze_source(source: str) -> dict[str, Any]:
    style_text = "\n".join(m.group(1) for m in _STYLE_BLOCK_RE.finditer(source)) or source
    palette: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;}]+)", style_text):
        value = _squash(value)
        if name in seen or not COLOR_RE.match(value):
            continue
        seen.add(name)
        palette.append((name, value))
        if len(palette) == 12:
            break
    fonts: list[str] = []
    for value in re.findall(r"(?:font-family|--font-[\w-]+)\s*:\s*([^;}]+)", style_text):
        value = _squash(re.sub(r"!important", "", value))
        if value and not value.startswith("var(") and value not in fonts:
            fonts.append(value)
        if len(fonts) == 4:
            break
    components: list[str] = []
    for name in re.findall(r"data-component\s*=\s*[\"']([^\"']+)[\"']", source):
        if name not in components:
            components.append(name)
        if len(components) == 40:
            break
    return {
        "palette": palette,
        "fonts": fonts,
        "radii": _common(r"border-radius\s*:\s*([^;}]+)", style_text, 3),
        "shadows": _common(r"box-shadow\s*:\s*([^;}]+)", style_text, 3),
        "techniques": [label for needles, label in TECHNIQUES if any(item in source for item in needles)],
        "components": components,
    }


def _text(value: Any, limit: int = MAX_TEXT) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > limit:
        return None
    return value


def _rows(value: Any, low: int, high: int, fields: tuple[str, ...], raw: str | None) -> list[dict[str, str]]:
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise ProviderError("The skill had a section with the wrong number of items.", raw)
    rows = []
    for item in value:
        row = {}
        for field in fields:
            text = _text(item.get(field)) if isinstance(item, dict) else None
            if text is None:
                raise ProviderError("The skill had an incomplete or too long item.", raw)
            row[field] = text
        rows.append(row)
    return rows


def _lines(value: Any, low: int, high: int, raw: str | None) -> list[str]:
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise ProviderError("The skill had a section with the wrong number of items.", raw)
    cleaned = [_text(item) for item in value]
    if any(item is None for item in cleaned):
        raise ProviderError("The skill had an incomplete or too long item.", raw)
    return cleaned


def clean_skill(payload: Any, fallback_title: str, raw: str | None = None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ProviderError("The provider did not return valid skill JSON.", raw)
    name = payload.get("name")
    if not isinstance(name, str) or len(name) > 50 or not NAME_RE.fullmatch(name):
        name = slugify(fallback_title)
        if not name or not NAME_RE.fullmatch(name):
            raise ProviderError("The skill name was invalid.", raw)
    description = _text(payload.get("description"), 1000)
    goal = _text(payload.get("goal"), 1500)
    if description is None or goal is None:
        raise ProviderError("The skill description or goal was missing or too long.", raw)
    snippets = payload.get("snippets")
    if not isinstance(snippets, list) or len(snippets) > 3:
        raise ProviderError("The skill had too many snippets.", raw)
    cleaned_snippets = []
    for item in snippets:
        purpose = _text(item.get("purpose")) if isinstance(item, dict) else None
        language = item.get("language") if isinstance(item, dict) else None
        code = item.get("code") if isinstance(item, dict) else None
        if (
            purpose is None
            or not isinstance(language, str) or not LANGUAGE_RE.fullmatch(language.strip())
            or not isinstance(code, str) or not code.strip()
            or len(code) > MAX_SNIPPET_CHARS or len(code.strip().splitlines()) > MAX_SNIPPET_LINES
        ):
            raise ProviderError("A skill snippet was invalid or too long.", raw)
        cleaned_snippets.append(
            {"purpose": purpose, "language": language.strip(), "code": code.strip("\n").rstrip()}
        )
    return {
        "name": name,
        "description": description,
        "goal": goal,
        "variables": _rows(payload.get("variables"), 2, 8, ("name", "meaning", "example"), raw),
        "done_means": _lines(payload.get("done_means"), 4, 10, raw),
        "steps": _rows(payload.get("steps"), 4, 14, ("do", "expect", "if_not"), raw),
        "decisions": _rows(payload.get("decisions"), 3, 12, ("choice", "reason"), raw),
        "donts": _rows(payload.get("donts"), 2, 12, ("avoid", "because"), raw),
        "verify": _lines(payload.get("verify"), 1, 6, raw),
        "snippets": cleaned_snippets,
    }


def _cell(value: str) -> str:
    return _squash(value).replace("|", "\\|")


def _sentence(value: str) -> str:
    return _squash(value).rstrip(".")


def render_skill_md(data: dict[str, Any], analysis: dict[str, Any], options: dict[str, Any]) -> str:
    title = " ".join(word.capitalize() for word in data["name"].split("-"))
    description = _squash(data["description"]).replace("\\", "\\\\").replace('"', '\\"')
    parts = [
        "---\nname: " + data["name"] + '\ndescription: "' + description + '"\n---',
        "# " + title,
        "## Goal\n\n" + data["goal"],
        "## Variables\n\n| Name | Meaning | Example |\n|---|---|---|\n"
        + "\n".join(
            "| " + _cell(item["name"]) + " | " + _cell(item["meaning"]) + " | " + _cell(item["example"]) + " |"
            for item in data["variables"]
        ),
        "## Done means\n\n" + "\n".join("- [ ] " + _squash(item) for item in data["done_means"]),
        "## Before you start\n\n"
        "Build one standalone HTML file with inline CSS and JS. Make no network requests. "
        "Use no external fonts and no CDN imports. Use system font stacks. "
        "When you finish, run `python3 scripts/check_page.py <file.html>` and fix every failure.",
        "## Steps\n\n"
        + "\n".join(
            str(number) + ". **" + _squash(item["do"]) + "** You should see: "
            + _sentence(item["expect"]) + ". If not: " + _sentence(item["if_not"]) + "."
            for number, item in enumerate(data["steps"], 1)
        ),
        "## Decisions (and why)\n\n"
        + "\n".join("- **" + _squash(item["choice"]) + "**: " + _squash(item["reason"]) for item in data["decisions"]),
        "## Don't\n\n"
        + "\n".join("- " + _squash(item["avoid"]) + " Because: " + _squash(item["because"]) for item in data["donts"]),
    ]
    if data["snippets"]:
        blocks = []
        for item in data["snippets"]:
            fence = "```"
            while fence in item["code"]:
                fence += "`"
            blocks.append(
                _squash(item["purpose"]) + "\n\n" + fence + item["language"] + "\n" + item["code"] + "\n" + fence
            )
        parts.append("## Snippets\n\n" + "\n\n".join(blocks))
    parts.append(
        "## Verify before you say you're done\n\n"
        "- Run `python3 scripts/check_page.py <file.html>` and fix every failure.\n"
        + "\n".join("- " + _squash(item) for item in data["verify"])
    )
    links = ["- [Design tokens](references/tokens.md)"]
    if options.get("include_lineage"):
        links.append("- [Session lineage](references/lineage.md)")
    parts.append("## Reference\n\n" + "\n".join(links))
    parts.append("Distilled from one Possibility Studio session. Untested recipe: run it and adjust.")
    return "\n\n".join(parts) + "\n"


def render_tokens_md(analysis: dict[str, Any], direction: dict[str, Any]) -> str:
    parts = ["# Design tokens", "Measured from the finished page. Use them as a starting point."]
    if analysis["palette"]:
        parts.append(
            "## Palette\n\n| Variable | Value |\n|---|---|\n"
            + "\n".join("| " + _cell(name) + " | " + _cell(value) + " |" for name, value in analysis["palette"])
        )
    if direction.get("palette"):
        parts.append(
            "## Direction palette\n\n| Name | Hex |\n|---|---|\n"
            + "\n".join("| " + _cell(item["name"]) + " | " + _cell(item["hex"]) + " |" for item in direction["palette"])
        )
    if analysis["fonts"]:
        parts.append("## Fonts\n\n" + "\n".join("- " + item for item in analysis["fonts"]))
    if direction.get("type"):
        parts.append(
            "## Direction type\n\n- Display: " + direction["type"]["display"]
            + "\n- Body: " + direction["type"]["body"]
        )
    if analysis["radii"]:
        parts.append("## Radii\n\n" + "\n".join("- " + item for item in analysis["radii"]))
    if analysis["shadows"]:
        parts.append("## Shadows\n\n" + "\n".join("- " + item for item in analysis["shadows"]))
    if analysis["techniques"]:
        parts.append("## Techniques\n\n" + "\n".join("- " + item for item in analysis["techniques"]))
    if analysis["components"]:
        parts.append("## Components\n\n" + "\n".join("- " + item for item in analysis["components"]))
    return "\n\n".join(parts) + "\n"


def render_lineage_md(brief: str, instructions: list[str]) -> str:
    def clean(text: str) -> str:
        return URL_RE.sub("(link removed)", text.strip())

    parts = ["# Session lineage", "## Brief\n\n" + clean(brief)]
    if instructions:
        parts.append(
            "## Instructions in order\n\n"
            + "\n".join(str(number) + ". " + clean(text) for number, text in enumerate(instructions, 1))
        )
    return "\n\n".join(parts) + "\n"


_FENCED_BLOCK_RE = re.compile(r"(`{3,})[^\n]*\n.*?\n\1", re.S)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})
_AUTH_HEADER_RE = re.compile(
    r"(?i)\bauthorization\s*:|\bbearer\s+(?:(?=[A-Za-z0-9._~+/=-]*[0-9._~+/=-])[A-Za-z0-9._~+/=-]{10,}|[A-Za-z0-9._~+/=-]{20,})|\bsk-(?:proj-|ant-|or-v1-)?[A-Za-z0-9_-]{16,}"
)


def leaks_source(text: str, source: str) -> bool:
    normalized_source = _squash(source)
    # Exclude allowed fenced snippet blocks inside "## Snippets" so short focused code excerpts do not false-positive.
    stripped = text
    snippets_match = re.search(r"(?m)^## Snippets\b.*?(?=^## |\Z)", text, re.S)
    if snippets_match:
        section = snippets_match.group(0)
        cleaned_section = _FENCED_BLOCK_RE.sub("", section)
        stripped = text[: snippets_match.start()] + cleaned_section + text[snippets_match.end() :]
    normalized = _squash(stripped)
    if len(normalized_source) < LEAK_WINDOW or len(normalized) < LEAK_WINDOW:
        return False
    windows = {
        hash(normalized_source[start:start + LEAK_WINDOW])
        for start in range(len(normalized_source) - LEAK_WINDOW + 1)
    }
    return any(
        hash(normalized[start:start + LEAK_WINDOW]) in windows
        for start in range(len(normalized) - LEAK_WINDOW + 1)
    )


def secret_markers(api_key: str, provider_url: str, data_dir: Path) -> list[str]:
    host = (urlsplit(provider_url).hostname or "").lower()
    host_marker = "" if host in _LOOPBACK_HOSTS else host
    markers = [api_key, host_marker, str(data_dir), str(data_dir.resolve()), "/Users/"]
    return [item for item in dict.fromkeys(markers) if item]


def has_secret(text: str, markers: list[str]) -> bool:
    return bool(_AUTH_HEADER_RE.search(text)) or any(item in text for item in markers)


def scrub_secret_lines(text: str, markers: list[str]) -> str:
    return "\n".join(line for line in text.split("\n") if not has_secret(line, markers))


def bundle_files(root: Path, skill_md: str, files: dict[str, Any]) -> dict[str, bytes]:
    result = {"SKILL.md": skill_md.encode("utf-8")}
    for bundle_path, entry in files.items():
        if entry["kind"] == "text":
            result[bundle_path] = entry["text"].encode("utf-8")
            continue
        file_path = root / entry["path"]
        if not file_path.resolve().is_relative_to(root.resolve()):
            raise ValueError("A saved bundle file path is invalid.")
        result[bundle_path] = file_path.read_bytes()
    return result


def build_zip(root: Path, name: str, skill_md: str, files: dict[str, Any]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for bundle_path, data in bundle_files(root, skill_md, files).items():
            archive.writestr(name + "/" + bundle_path, data)
    return buffer.getvalue()
