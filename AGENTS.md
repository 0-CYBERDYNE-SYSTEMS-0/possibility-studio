# AGENTS.md

Guidance for AI coding agents working in this directory. `AGENTS.md` and `CLAUDE.md` hold the same text; update both together.

## What this is

Possibility Studio is a FastAPI workbench. A brief and an optional reference image become three creative directions. One or all three directions become standalone HTML prototypes. Freeform edits, live code edits, color edits, and direct visual element tweaks create immutable child versions. Each version can be compared, forked, reviewed, improved, shared via local/Tailnet or `here.now` links, and exported as HTML, 2× Retina PNG snapshots, showcase cards, portable `.studio.zip` archives, skill bundles (with automated verification), or developer project handoffs.

This is a standalone repository, originally imported from `cyoa-engine`: own package (`studio`), SQLite database, port 8310, provider settings and data directory. Never import `cyoa`, and never read or write CYOA settings or data. The parent `../CLAUDE.md` rules do not apply here.

GitHub: https://github.com/0-CYBERDYNE-SYSTEMS-0/possibility-studio (`origin`, default branch `main`). Preserve the remote's LICENSE; do not force-push or reinitialize the repository.

**Scope rule:** work on the studio program only. Projects, versions and skills in `.studio-data/` are user data made with the studio. Read them as test material when useful, but never edit them unless the user asks.

`README.md` is the product contract (prototype checks, preview boundaries, saved work). `BUILD.md` and `UPGRADE.md` are historical build specs. `QA.md` is a verification record. `GAPS.md` tracks completed audits and remaining hosted-SaaS milestones.

## Commands

```bash
python3 -m venv .venv && .venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pip install -e '.[browser]' && .venv/bin/python -m playwright install chromium   # browser checks, screenshots, reviews, snapshots
.venv/bin/python -m uvicorn studio.app:app --host 0.0.0.0 --port 8310
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest tests/test_workflow.py::test_name -q   # single test
```

Lint: `ruff` is included in `dev` extras (`pyproject.toml` configures line length 100 and `[tool.ruff.lint]`). Run `.venv/bin/python -m ruff check studio tests`. GitHub Actions CI (`.github/workflows/ci.yml`) runs Ruff, `node --check` on all `studio/static/*.js`, DOM ID integrity checks, and offline `pytest -q`.

There is no build step and no JS toolchain. The UI is plain `studio/static/`: `index.html`, `studio.css`, `workbench.css`, `app.js` (workbench shell), `board.js` (live build board), `picker.js` (color picker), `theme.js` (workbench theme), `compare.js` (Curtain Wipe / Split Live / Onion / Semantic Diff), `lineage.js` (SVG branch rail, Spatial Lineage DAG, Fork, Direction Remix), `editor.js` (Live Code Studio + pretty-formatter), `stage.js` (1280/768/390 Matrix wall + Editorial Showcase composer), `telemetry.js` (Profiles, Roles, Budgets, Usage HUD), `assets.js` (Asset Studio: quota, thumbnails, audio/font/JSON previews), `router.js` (History API deep-links + `BroadcastChannel` sync + `.studio.zip` archives), `tweaker.js` (direct `$0` live element visual tweaker), `share.js` (Local/Tailnet + `here.now` share dialog), and `vendor/studio-three.js`.

Before restarting a running server, check that no operation is queued or running (`select count(*) from operations where status in ('queued','running')` in `.studio-data/studio.sqlite3`). A restart marks running operations `interrupted` and pending suggestions, reviews, snapshots, and skill verifications `failed`/`error`.

Runtime config: `STUDIO_PROVIDER_URL`, `STUDIO_MODEL`, `STUDIO_API_KEY`, `STUDIO_VISION_SUPPORTED`, `STUDIO_CODE_MAX_TOKENS`, `STUDIO_REASONING_EFFORT`, `STUDIO_REQUEST_TIMEOUT`, `STUDIO_AUTO_REPAIR`, `STUDIO_REVIEW_ENABLED`, `STUDIO_REVIEW_MODEL`, `STUDIO_AUTO_IMPROVE`, `STUDIO_AUTO_SUGGESTIONS`, `STUDIO_MAX_CONCURRENT_BUILDS` (1–4, default 3), `STUDIO_DATA_DIR` (default `.studio-data/`), and optional `HERENOW_API_KEY` (or `~/.herenow/credentials`) for authenticated `here.now` publishing. Settings saved through the UI live in the data directory. The API never returns keys or claim tokens.

## Tests

Tests run offline with temporary data directories, mocked providers, mocked HTTP clients, and mocked browser helpers. Keep them offline. `tests/conftest.py` turns automatic reviews off for the whole suite. The provider mocks choose a reply by matching text in the system prompt, so a prompt edit can route a call to the wrong mock reply. The directions prompt contains "creative director", so mocks check for "exactly three materially different" first.

## Architecture

- `studio/app.py` holds the core routes, settings, and generation pipeline. Search it with `rg` instead of reading it whole. `create_app()` builds the app and registers modular route files. The lifespan hook runs `init_db`, marks unfinished operations `interrupted`, and creates a configurable `generation_lock` (`asyncio.Semaphore`, 1–4 slots via `STUDIO_MAX_CONCURRENT_BUILDS` / `max_concurrent_builds`).
- Every generation is an **operation row** written to SQLite before provider work starts. `_create_operation` enforces idempotency keys and a cap of `MAX_ACTIVE_OPERATIONS = 8` active operations. `_launch` starts `_run_operation` as an asyncio task. Kinds: `directions`, `prototype`, `refine`, `skill`, `theme`, `source_edit`, `fork`, `remix`, `visual_tweak`. Stages: `generating`, `checking`, `repairing`, `saving`. `POST /api/projects/{id}/alternatives/batch` launches up to 3 direction builds in parallel atomically.
- A retry makes a new operation that reuses the failed attempt's frozen instruction, reference snapshot and asset snapshot (`_reference`, `_assets` in `request_json`).
- **Directions** return title, thesis, axis, benefit, tradeoff, behavior assumption, signature move, techniques, a 4–6 color palette and a system font pairing. Palette and type are validated in Python and dropped, not failed, when invalid. The prompt treats each brief as one of one and lists recently used looks from other projects (`_recent_direction_looks`) so styles do not repeat. Do not put example colors, names or fonts in this prompt; they anchor every result.
- `_generate_artifact` calls `_call_metered_chat` (which wraps `provider.chat_completion` with usage/budget telemetry while remaining compatible with test monkeypatches), streams a strict JSON reply (`html`, requirement report, assumptions), runs `artifact.validate_html`, `checks.browser_check` and `_feature_report`, and makes at most one evidence-driven repair call. First builds (not edits) also get `CRAFT_STANDARD`, an adaptive taste and finish standard. Model claims and browser observations are stored separately and must stay distinct.
- **Edits** (refine) send the parent source, and, when the request's `screenshot` flag is on and the model accepts images, a 1280×800 screenshot plus close-ups of up to three picked parts (`checks.capture_views`). A capture failure never fails the edit.
- Revisions are immutable rows. `_publish_revision` commits them atomically. Reopen, preview and export never call the provider. After each publish, `_after_publish` starts the next-step suggestions call (when `auto_suggestions` is on) and, when enabled, an automatic review.
- `studio/diffing.py` & `studio/formatter.py`: `GET /api/revisions/{id}/diff?against={other}&context=3&format=false` returns bounded source hunks, markup/style/script section status, CSS variable/literal token diffs, and check/review metric deltas. `formatter.py` provides zero-dependency deterministic HTML/CSS/JS pretty-formatting (`POST /api/revisions/{id}/format` and `diff?format=true`) for minified prototypes while preserving `<pre>`/`<textarea>`, strings, regexes, and `data:` URLs.
- `studio/revisions.py`: Direct Live Code Studio (`POST /api/revisions/{id}/edit`, `$0` LLM), ephemeral CSP-safe live hot-preview (`POST /api/revisions/{id}/preview-draft` + `GET /api/preview-draft/{token}`), Revision Fork (`POST /api/revisions/{id}/fork`, `$0` instant or steered AI), and weighted Direction Remix (`POST /api/projects/{id}/directions/remix`).
- `studio/tweaks.py`: Direct visual element manipulation (`POST /api/revisions/{id}/tweak`). Validates CSS selector paths, CSS values, and leaf-text nodes strictly; patches a scoped `<style data-studio-tweaks="1">` block and optional HTML-escaped leaf text; validates via `validate_html`; publishes an immutable `$0` child revision (`kind="visual_tweak"`, no LLM call, no review, parent suggestions copied). Live 60fps preview uses `possibility-studio-tweak-preview` / `possibility-studio-tweak-reset` messages in `PREVIEW_INSPECTOR`.
- `studio/profiles.py` & `studio/telemetry.py`: Named provider profiles CRUD (`/api/provider-profiles`, write-only API keys) + `main`/`review`/`auxiliary` role routing (`/api/provider-roles`); real token & USD-micro cost metering (`provider_attempts`, `GET /api/usage`) and transactional UTC daily + per-study lifetime budget caps (`/api/budget`, `/api/projects/{id}/budget`).
- `studio/snapshots.py`: Cached single-flight offline Playwright PNG captures (`desktop`, `mobile`, `card`) with ETag/304 (`/api/revisions/{id}/snapshots/{preset}`).
- `studio/archive.py`: Lossless portable `.studio.zip` study export and idempotent import (`GET /api/projects/{id}/archive`, `POST /api/projects/import`) with `asset_aliases`, zip-slip/symlink/size hardening, and secret scanning.
- `studio/shares.py`: Immutable shareable prototype URLs (`GET/POST /api/revisions/{id}/shares`, `DELETE /api/shares/{id}`, `GET /share/{token}`). Runs a mandatory secret scan across all active settings, saved profile keys, `HERENOW_API_KEY`, and local paths before sharing. Supports local/Tailnet `/share/{token}` links served with `PREVIEW_CSP` and optional 3-step `here.now` publishing (never returning keys or `claim_token`).
- `studio/checks.py`: `browser_check` loads the page at 1280 and 390 px and records console and page errors, horizontal overflow, WebGL contexts and video readiness, plus `visual` observations per viewport and a desktop `interaction` pass.
- `studio/review.py`: Independent visual review stored in `reviews`. Sends screenshots, brief, direction, edit instructions, success criteria, and observed checks—never builder claims or source. Supports `criteria_superseded`, deterministic score caps, `/improve`, and `auto_improve`.
- `studio/theme.py`: `GET/POST /api/revisions/{id}/theme` reads/edits CSS color custom properties and hex literals as `$0` child versions (`kind="theme"`), with live `possibility-studio-theme` preview updates.
- `studio/enhance.py`: `POST /api/enhance` rewrites a brief or edit instruction at three levels (subtle, bold, extreme) streaming ndjson. Nothing is saved.
- `studio/skills.py` & `studio/skill_verify.py` (with `skill_files/check_page.py`): A `skill` operation turns a version and its edit lineage into a skill bundle with leak & secret scans. `skill_verify.py` (`POST /api/skills/{id}/verify`, `GET /api/skills/{id}/verifications`, `GET /api/skill-verifications/{id}/preview`) tests an exported `SKILL.md` end-to-end against a fresh contrasting brief, validates HTML + browser checks, and serves the verification prototype under `PREVIEW_CSP`.
- `studio/handoff.py`: `GET /api/revisions/{id}/handoff` builds a developer/agent project zip (`index.html`, `AGENTS.md`, docs, optional versions, reference, skill, check script, `project.json`).
- `studio/progress.py`: In-memory live progress per operation (token counts, partial HTML, reasoning, cards). Lost on restart by design.
- `studio/store.py`: Owns the SQLite schema. Migrations are additive inside `init_db`. Old projects and revisions must keep loading.
- `studio/provider.py`: OpenAI-compatible chat completions, streaming with `stream_options.include_usage`, reasoning/thinking extraction, JSON-schema fallback, truncation detection, and model listing.
- `studio/assets.py`: Stores immutable container-validated uploads (`image/png`, `image/jpeg`, `image/webp`, `video/mp4`, `video/webm`, `model/gltf-binary`, `audio/mpeg`, `audio/ogg`, `font/woff2`, `application/json` ≤ 5 MB) with retirement/replacement and active-vs-retired 50 MB project quotas. Source references `studio-asset:<id>`, `STUDIO_ASSETS["<id>"]`, or `STUDIO_DATA["<id>"]` (parsed inert JSON). Data URLs and `STUDIO_DATA` are substituted from frozen revision snapshots at preview/export time only.
- `studio/artifact.py`: Validates generated HTML and builds preview documents with `PREVIEW_CSP`. Vendored Three.js (with GLTFLoader) is inlined only when source uses `THREE`. `PREVIEW_INSPECTOR` (pick, theme, scroll-sync, live tweak preview) is added to workbench preview only, never to saved source, shares, or exports.
- **Build board** (`board.js`): During builds and edits, parses streamed partial HTML in the browser into palette, type, shape tokens, component tiles, page-so-far tile, code ticker, and live reasoning feed.

## Security rules to preserve

- Preview, verification preview, draft preview, and `/share/{token}` run with `sandbox="allow-scripts"` (no same-origin permission) plus response-header `PREVIEW_CSP` blocking network, forms, and frames.
- Board tiles and the page-so-far tile use `sandbox="allow-same-origin"` with scripts stripped and a meta CSP, so their height can be measured. Never add `allow-scripts` to them.
- The `protect_workbench` middleware rejects mutating `/api/` requests unless the `Origin` header exactly matches the request origin. `null` and missing origins are rejected. No CORS.
- Errors shown to users are bounded and never contain keys. Validation errors go through `safe_validation_error`. Exports, archives, and shares run a secret scan; API responses never expose API keys or `claim_token`.
- A failing provider request must surface as a failed operation. Never substitute fake output.
