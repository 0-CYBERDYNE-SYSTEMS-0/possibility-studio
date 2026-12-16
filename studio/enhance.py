from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from typing import AsyncIterator

from .provider import ProviderError, chat_completion
from .telemetry import BudgetExceededError

MAX_TOKENS = 16000
THINKING_INTERVAL = 0.4
MAX_COMPONENTS = 40
MAX_EDITS = 3

WORD_LIMITS = {
    "brief": {"subtle": 120, "bold": 250, "extreme": 400},
    "edit": {"subtle": 120, "bold": 150, "extreme": 250},
}

BRIEF_GUIDANCE = (
    "Sharpen what makes this project singular: its core intent, its audience and world, the feeling or "
    "atmosphere it should evoke, what matters most in composition, interaction, motion, and finish, and the "
    "experiential stakes that separate extraordinary work in this specific genre from generic templates. "
    "Leave visual territory genuinely open so three materially different creative directions can emerge — "
    "do not lock in hex codes, rigid layout grids, or one predetermined style unless the user explicitly "
    "asked for them. Match the medium: a game, a 3D physical object, an interactive instrument, a playful "
    "micro-app, and a quiet editorial page each have completely different measures of taste and restraint."
)

BRIEF_LEVELS = {
    "subtle": (
        "Level subtle: tighten the wording and weave in 3 to 5 crisp, subject-specific taste and craft cues "
        "without changing the user's voice or adding heavy structure. Write concise prose (no section headings). "
        "At most {limit} words."
    ),
    "bold": (
        "Level bold: articulate a vivid, cohesive creative brief with short, natural sections tailored to this "
        "subject (covering intent, world and audience, experiential and aesthetic direction, interaction and "
        "finish, and craft guardrails). Keep design options open for exploration. At most {limit} words."
    ),
    "extreme": (
        "Level extreme: write an uncompromising, deeply ambitious creative brief that pushes the medium to its "
        "highest craft while remaining buildable in one standalone HTML file. Use clear short sections tailored "
        "to this subject, sharpen every experiential expectation, and raise the bar on originality and tactile "
        "finish without collapsing the brief into one rigid visual formula. At most {limit} words."
    ),
}

EDIT_LEVELS = {
    "subtle": (
        "Level subtle: tighten the edit instruction and add precise, subject-appropriate craft cues while "
        "staying tightly scoped to the requested change. Use no section headings. At most {limit} words."
    ),
    "bold": (
        "Level bold: make the requested edit unmistakably clear, specifying the exact visual, spatial, or "
        "interactive outcome, how it harmonizes with the established page, and what must remain intact. "
        "Use no section headings. At most {limit} words."
    ),
    "extreme": (
        "Level extreme: elevate the requested edit to its highest craft execution within the user's scope, "
        "detailing visual nuance, interaction states, proportions, and edge cases while respecting the "
        "established project identity (or executing an explicit pivot cleanly when asked). Use short section "
        "headings if helpful. At most {limit} words."
    ),
}


def system_prompt(mode: str, level: str) -> str:
    kind = "brief" if mode == "brief" else "edit instruction"
    parts = [
        "You are an exacting creative director with deep, genre-fluent taste in visual design, typography, "
        "interaction, motion, and digital craft. You have no house style: meet the user where they are and "
        "adapt completely to the world of their project. Rewrite the user's " + kind + " into a sharper, "
        "taste-driven version for a designer-developer building one standalone HTML page (inline CSS and JS, "
        "no network, system font stacks only, Canvas 2D, SVG, Web Audio, or WebGL with core Three.js available). "
        "Keep every fact, constraint, aesthetic preference, and intent the user gave. Never invent business "
        "facts, names, prices, numbers, quotes, or claims.",
    ]
    if mode == "brief":
        parts.append(BRIEF_GUIDANCE)
        parts.append(BRIEF_LEVELS[level].format(limit=WORD_LIMITS[mode][level]))
    else:
        parts.append(
            "Stay scoped to the requested change and the parts it targets. Honor the project's established visual "
            "world and prior choices unless the user explicitly asks to pivot. Describe the exact visual or "
            "experiential outcome, the craft standard it must meet, and what must stay unchanged."
        )
        parts.append(EDIT_LEVELS[level].format(limit=WORD_LIMITS[mode][level]))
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


def grounding(direction: dict, source: str, instructions: list[str], brief: str = "") -> str:
    lines = ["Current page context (for grounding only):"]
    if brief.strip():
        lines.append("Project brief: " + " ".join(brief.split())[:600])
    title = str(direction.get("title", "")).strip()
    thesis = str(direction.get("thesis", "")).strip()
    if title or thesis:
        lines.append("Direction: " + title + " - " + thesis)
    for key, label in (("axis", "Axis"), ("signature", "Defining move"), ("techniques", "Techniques")):
        if direction.get(key):
            val = direction[key]
            lines.append(label + ": " + (json.dumps(val, ensure_ascii=False) if not isinstance(val, str) else val))
    if source:
        from .theme import parse_theme

        live_theme = parse_theme(source)
    else:
        live_theme = {"vars": [], "literals": []}
    if live_theme["vars"]:
        live_vars = {item["name"]: item["value"] for item in live_theme["vars"][:12]}
        lines.append("Current live CSS color tokens: " + json.dumps(live_vars, ensure_ascii=False))
    elif direction.get("palette"):
        lines.append("Palette: " + json.dumps(direction["palette"], ensure_ascii=False))
    if direction.get("type"):
        lines.append("Type: " + json.dumps(direction["type"], ensure_ascii=False))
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


async def stream(config, messages: list[dict], *, attempt_observer=None) -> AsyncIterator[str]:
    queue: asyncio.Queue = asyncio.Queue()

    def on_delta(text: str, reasoning: bool = False) -> None:
        queue.put_nowait(("thinking" if reasoning else "delta", text))

    async def run() -> None:
        max_tokens = min(config.code_max_tokens, MAX_TOKENS)
        try:
            sig = inspect.signature(chat_completion)
            accepts_observer = (
                "attempt_observer" in sig.parameters
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            )
            if attempt_observer is not None and accepts_observer:
                response = await chat_completion(
                    config,
                    messages,
                    max_tokens=max_tokens,
                    on_delta=on_delta,
                    attempt_observer=attempt_observer,
                )
            elif attempt_observer is not None:
                handle = attempt_observer.before_attempt(1, {"messages": messages, "max_tokens": max_tokens})
                try:
                    response = await chat_completion(
                        config, messages, max_tokens=max_tokens, on_delta=on_delta
                    )
                except Exception:
                    attempt_observer.after_attempt(
                        handle, status=0, usage=None, reported_model=None, outcome="unknown"
                    )
                    raise
                u = response.get("usage") if isinstance(response, dict) else None
                rm = response.get("reported_model") if isinstance(response, dict) else None
                attempt_observer.after_attempt(
                    handle,
                    status=200,
                    usage=u,
                    reported_model=rm,
                    outcome="reported" if u is not None else "unknown",
                )
            else:
                response = await chat_completion(
                    config, messages, max_tokens=max_tokens, on_delta=on_delta
                )
            queue.put_nowait(("done", response["content"]))
        except BudgetExceededError as exc:
            queue.put_nowait(("budget_error", exc.as_payload()))
        except ProviderError as exc:
            queue.put_nowait(("error", str(exc)[:600]))
        except Exception:
            queue.put_nowait(("error", "The rewrite failed unexpectedly."))

    task = asyncio.create_task(run())
    chunks, last = 0, 0.0
    try:
        while True:
            kind, payload = await queue.get()
            if kind == "thinking":
                chunks += 1
                now = time.monotonic()
                if now - last >= THINKING_INTERVAL:
                    last = now
                    yield _line({"type": "thinking", "chunks": chunks})
            elif kind == "delta":
                yield _line({"type": "delta", "text": payload})
            elif kind == "done":
                yield _line({"type": "done", "text": clean_text(payload)})
                return
            elif kind == "budget_error":
                yield _line({"type": "error", "message": payload["detail"], **payload})
                return
            else:
                yield _line({"type": "error", "message": payload})
                return
    finally:
        task.cancel()
