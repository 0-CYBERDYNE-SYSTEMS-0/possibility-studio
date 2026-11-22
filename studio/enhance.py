from __future__ import annotations

import asyncio
import json
import re
import time
from typing import AsyncIterator

from .provider import ProviderError, chat_completion

MAX_TOKENS = 16000
THINKING_INTERVAL = 0.4
MAX_COMPONENTS = 40
MAX_EDITS = 3

WORD_LIMITS = {
    "brief": {"subtle": 120, "bold": 250, "extreme": 400},
    "edit": {"subtle": 120, "bold": 150, "extreme": 250},
}

BRIEF_SECTIONS = (
    "Intent (one line). "
    "Point of view (the single idea the design commits to). "
    "Composition and hierarchy. "
    "Typography (system stacks, scale contrast, weight, tracking, one moment of typographic drama). "
    "Color (a restrained palette with roles and one accent rule). "
    "Material, texture and light. "
    "Motion and interaction (what moves, easing and duration, what answers the pointer; honor reduced motion). "
    "Craft details (3 to 6 concrete details that signal care). "
    "Avoid (patterns that make work look templated or machine-made: default purple-blue gradients, glass cards "
    "everywhere, emoji as icons, three equal feature cards, everything centered, generic hero plus button, "
    "heavy drop shadows on everything, filler copy)."
)

LEVELS = {
    "subtle": "Level subtle: tighten the wording and add 3 to 5 precise taste cues. At most {limit} words.",
    "bold": "Level bold: use the full structure. At most {limit} words.",
    "extreme": (
        "Level extreme: use the full structure, be uncompromising and ambitious, and name one daring signature "
        "move explicitly. It must still be buildable in one HTML file. At most {limit} words."
    ),
}


def system_prompt(mode: str, level: str) -> str:
    kind = "brief" if mode == "brief" else "edit instruction"
    parts = [
        "You are an exacting creative director with rare taste in visual design, typography, interaction and "
        "motion. Rewrite the user's " + kind + " into a sharper, taste-driven version for a designer-developer "
        "who builds one standalone HTML page (inline CSS and JS, no network, system font stacks only, Canvas or "
        "WebGL with Three.js available). Keep every fact, constraint and intent the user gave. Never invent "
        "business facts, names, prices, numbers, quotes or claims. Commit to one point of view.",
    ]
    if mode == "brief":
        parts.append("Use these short sections: " + BRIEF_SECTIONS)
    else:
        parts.append(
            "Stay scoped to the requested change and the parts it targets. Describe the exact visual outcome, "
            "the craft standard it must meet, and what must stay unchanged. "
            + ("Use short section headings." if level == "extreme" else "Use no section headings.")
        )
    parts.append(LEVELS[level].format(limit=WORD_LIMITS[mode][level]))
    parts.append("Output only the rewritten text in plain Markdown. No preamble, no closing remarks.")
    return "\n\n".join(parts)


def component_names(source: str) -> list[str]:
    names: list[str] = []
    for name in re.findall(r"data-component\s*=\s*[\"']([^\"']+)[\"']", source):
        if name not in names:
            names.append(name)
        if len(names) == MAX_COMPONENTS:
            break
    return names


def grounding(direction: dict, source: str, instructions: list[str]) -> str:
    lines = ["Current page context (for grounding only):"]
    title = str(direction.get("title", "")).strip()
    thesis = str(direction.get("thesis", "")).strip()
    if title or thesis:
        lines.append("Direction: " + title + " - " + thesis)
    for key, label in (("palette", "Palette"), ("type", "Type")):
        if direction.get(key):
            lines.append(label + ": " + json.dumps(direction[key], ensure_ascii=False))
    names = component_names(source)
    if names:
        lines.append("Named parts (data-component): " + ", ".join(names))
    recent = [item.strip() for item in instructions if item.strip()][-MAX_EDITS:]
    if recent:
        lines.append("Recent edit instructions, oldest first: " + json.dumps(recent, ensure_ascii=False))
    return "\n".join(lines)


def build_messages(mode: str, level: str, text: str, context: str = "") -> list[dict]:
    label = "Brief" if mode == "brief" else "Edit instruction"
    user = (context + "\n\n" if context else "") + label + " to rewrite:\n" + text
    return [
        {"role": "system", "content": system_prompt(mode, level)},
        {"role": "user", "content": user},
    ]


def clean_text(text: str) -> str:
    text = text.strip()
    fenced = re.match(r"^```[A-Za-z0-9_-]*[ \t]*\n(.*?)\n?```$", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    lines = text.split("\n")
    if lines and re.match(r"(?i)^(here is|here's|here are|sure|certainly)\b", lines[0].strip()) and lines[0].rstrip().endswith(":"):
        text = "\n".join(lines[1:]).strip()
    return text


def _line(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False) + "\n"


async def stream(config, messages: list[dict]) -> AsyncIterator[str]:
    queue: asyncio.Queue = asyncio.Queue()

    def on_delta(text: str, reasoning: bool = False) -> None:
        queue.put_nowait(("thinking" if reasoning else "delta", text))

    async def run() -> None:
        try:
            response = await chat_completion(
                config, messages, max_tokens=min(config.code_max_tokens, MAX_TOKENS), on_delta=on_delta
            )
            queue.put_nowait(("done", response["content"]))
        except ProviderError as exc:
            queue.put_nowait(("error", str(exc)[:600]))
        except Exception:
            queue.put_nowait(("error", "The rewrite failed unexpectedly."))

    task = asyncio.create_task(run())
    chunks, last = 0, 0.0
    try:
        while True:
            kind, text = await queue.get()
            if kind == "thinking":
                chunks += 1
                now = time.monotonic()
                if now - last >= THINKING_INTERVAL:
                    last = now
                    yield _line({"type": "thinking", "chunks": chunks})
            elif kind == "delta":
                yield _line({"type": "delta", "text": text})
            elif kind == "done":
                yield _line({"type": "done", "text": clean_text(text)})
                return
            else:
                yield _line({"type": "error", "message": text})
                return
    finally:
        task.cancel()
