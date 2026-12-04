# CLAUDE.md

Guidance for AI coding agents working in this directory. `AGENTS.md` and `CLAUDE.md` hold the same text; update both together.

## What this is

Possibility Studio is a FastAPI workbench. A brief and an optional reference image become three creative directions. One direction becomes a standalone HTML prototype. Freeform edits then create child versions. Each version can be reviewed, improved, and exported as HTML, a skill bundle, or a project handoff.

This is a standalone repository, originally imported from `cyoa-engine`: own package (`studio`), SQLite database, port 8310, provider settings and data directory. Never import `cyoa`, and never read or write CYOA settings or data. The parent `../CLAUDE.md` rules do not apply here.

GitHub: https://github.com/0-CYBERDYNE-SYSTEMS-0/possibility-studio (`origin`, default branch `main`). The local import and GitHub's initial release have separate Git histories. Check history and preserve the remote's LICENSE when integrating them; do not force-push or reinitialize the repository.

**Scope rule:** work on the studio program only. Projects, versions and skills in `.studio-data/` are user data made with the studio. Read them as test material when useful, but never edit them unless the user asks.

`README.md` is the product contract (prototype checks, preview boundaries, saved work). `BUILD.md` and `UPGRADE.md` are historical build specs. `QA.md` is a verification record.

## Commands

```bash
python3 -m venv .venv && .venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pip install -e '.[browser]' && .venv/bin/python -m playwright install chromium   # browser checks, screenshots, reviews
.venv/bin/python -m uvicorn studio.app:app --host 0.0.0.0 --port 8310
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest tests/test_workflow.py::test_name -q   # single test
```

Lint: `ruff` is included in `dev` extras (`pyproject.toml` configures line length 100 and `[tool.ruff.lint]`). Run `.venv/bin/python -m ruff check studio tests`. GitHub Actions CI (`.github/workflows/ci.yml`) runs Ruff, `node --check` on `studio/static/*.js`, DOM ID integrity checks, and offline `pytest -q`.

There is no build step and no JS toolchain. The UI is plain `studio/static/`: `index.html`, `app.js` (workbench), `board.js` (live build board), `picker.js` (color picker), `studio.css`, `theme.js`, and `vendor/studio-three.js`.

Before restarting a running server, check that no operation is queued or running (`select count(*) from operations where status in ('queued','running')` in `.studio-data/studio.sqlite3`). A restart marks running operations `interrupted` and pending suggestions and reviews `failed`.

Runtime config: `STUDIO_PROVIDER_URL`, `STUDIO_MODEL`, `STUDIO_API_KEY`, `STUDIO_VISION_SUPPORTED`, `STUDIO_CODE_MAX_TOKENS`, `STUDIO_REASONING_EFFORT`, `STUDIO_REQUEST_TIMEOUT`, `STUDIO_AUTO_REPAIR`, `STUDIO_REVIEW_ENABLED`, `STUDIO_REVIEW_MODEL`, `STUDIO_AUTO_IMPROVE`, `STUDIO_DATA_DIR` (default `.studio-data/`). Settings saved through the UI live in the data directory. The API never returns the key.

## Tests

Tests run offline with temporary data directories, mocked providers and mocked browser helpers. Keep them offline. `tests/conftest.py` turns automatic reviews off for the whole suite. The provider mocks choose a reply by matching text in the system prompt, so a prompt edit can route a call to the wrong mock reply. The directions prompt contains "creative director", so mocks check for "exactly three materially different" first.

## Architecture

- `studio/app.py` (about 2700 lines) holds most routes and the generation pipeline. Search it with `rg` instead of reading it whole. `create_app()` builds the app. The lifespan hook runs `init_db`, marks unfinished operations `interrupted`, and creates a one-slot `generation_lock`.
- Every generation is an **operation row** written to SQLite before provider work starts. `_create_operation` enforces idempotency keys and a cap of 4 active operations. `_launch` starts `_run_operation` as an asyncio task. Kinds: `directions`, `prototype`, `refine` and `skill`. Stages: `generating`, `checking`, `repairing`, `saving`.
- A retry makes a new operation that reuses the failed attempt's frozen instruction, reference snapshot and asset snapshot (`_reference`, `_assets` in `request_json`).
- **Directions** return title, thesis, axis, benefit, tradeoff, behavior assumption, signature move, techniques, a 4–6 color palette and a system font pairing. Palette and type are validated in Python and dropped, not failed, when invalid. The prompt treats each brief as one of one and lists recently used looks from other projects (`_recent_direction_looks`) so styles do not repeat. Do not put example colors, names or fonts in this prompt; they anchor every result.
- `_generate_artifact` calls the provider, which streams a strict JSON reply (`html`, requirement report, assumptions). It then runs `artifact.validate_html`, `checks.browser_check` and `_feature_report`, and makes at most one evidence-driven repair call. First builds (not edits) also get `CRAFT_STANDARD`, a taste and finish standard written as judgment: the model decides the amount of motion from the brief and the user's instruction, including none. Keep taste guidance adaptive; do not add fixed motion timings or motion UI. Model claims and browser observations are stored separately and must stay distinct.
- **Edits** (refine) send the parent source, and, when the request's `screenshot` flag is on and the model accepts images, a 1280×800 screenshot plus close-ups of up to three picked parts (`checks.capture_views`). A capture failure never fails the edit.
- Revisions are immutable rows. `_publish_revision` commits them atomically. Reopen, preview and export never call the provider. After each publish, `_after_publish` starts the next-step suggestions call and, when enabled, an automatic review.
- `checks.py`: `browser_check` loads the page at 1280 and 390 px and records console and page errors, horizontal overflow, WebGL contexts and video readiness, plus `visual` observations per viewport (blank canvases by pixel share, fallback text, clipped text, low contrast) and a desktop `interaction` pass that clicks up to four buttons. Blank canvases, fallback text and click errors fail the check and feed the repair. Clipped text and low contrast are observations only.
- `review.py`: independent visual review. It runs as a background task (not an operation) and stores rows in `reviews`. It sends screenshots, the brief, the direction, all edit instructions, the success criteria and the observed checks, but never the builder's requirement report, assumptions, reasoning or source. An optional `review_model` setting picks a different model. Success criteria live per alternative in `alternative_criteria`, are written by the first review, grow with each edit, and are editable by the user. Deterministic overrides cap the score when a criterion fails or the checks show a blank canvas, fallback text or click errors. `/improve` turns chosen failures and improvements into one refine operation (flag `_improve_from_review`). `auto_improve` runs at most one such round and never on a version that came from Improve.
- `theme.py`: `GET/POST /api/revisions/{id}/theme` reads a version's color custom properties and raw hex literals and saves edits as a child version through a `theme` operation (no provider call, no review, parent suggestions copied). Values are validated against a strict color grammar. The preview inspector applies unsaved edits live through a `possibility-studio-theme` message. `static/picker.js` holds the color picker and the Colors panel. Edited direction palettes go to `/alternatives` as `palette`.
- `enhance.py`: `POST /api/enhance` rewrites a brief or an edit instruction at three levels (subtle, bold, extreme) and streams ndjson (`thinking`, `delta`, `done`, `error`). Nothing is saved.
- `skills.py` with `skill_files/check_page.py`: a `skill` operation turns a version and its edit lineage into a skill bundle (SKILL.md from validated JSON, tokens, check script, optional lineage, reference image and screenshot). A leak check rejects copied page code; a secret scan rejects keys, provider hosts and local paths.
- `handoff.py`: `GET /api/revisions/{id}/handoff` builds a project zip for developers and coding agents (`index.html`, `AGENTS.md`, docs, optional versions, reference and skill, check script, `project.json`). No provider call.
- `progress.py` keeps in-memory live state per operation: token counts, the partial-HTML draft, the model's reasoning text (`/thinking`) and complete direction cards (`/cards`). It is lost on restart by design. `provider.py` passes reasoning text to the recorder.
- `store.py` owns the SQLite schema. Migrations are additive inside `init_db`. Old projects and revisions must keep loading.
- `provider.py` is the only network edge to the model: OpenAI-compatible chat completions, streaming, a JSON-schema request that is dropped once if the provider rejects it, and truncation detection. Output caps use the configured budget (`code_max_tokens`), capped at 32k for directions and skills and 16k for suggestions, reviews and the enhancer.
- `assets.py` stores immutable uploads (PNG/JPEG/WebP, MP4/WebM, self-contained GLB) under generated names, with signature checks. Source references assets as `studio-asset:<id>` or `STUDIO_ASSETS["<id>"]`. The renderer substitutes data URLs from the frozen revision snapshot at preview and export time only. The model prompt gets asset IDs, names, types and sizes, never bytes. The video notice appears only when the studio's own video requirement row needs an asset.
- `artifact.py` validates generated HTML and builds the preview document with a restrictive CSP. The vendored Three.js (with GLTFLoader) is inlined only when source uses `THREE`. The canvas inspector script is added to preview only, never to saved source or exports.
- **Build board** (`board.js`): during prototype builds and edits it parses the streamed partial HTML in the browser into palette, type, shape tokens, component tiles, a page-so-far tile, a code ticker and the live reasoning feed. In edits it compares parts with the parent version.

## Security rules to preserve

- Preview runs in an iframe with `sandbox="allow-scripts"` and no same-origin permission, plus a response-header CSP that blocks network, forms and frames.
- Board tiles and the page-so-far tile use `sandbox="allow-same-origin"` with scripts stripped and a meta CSP, so their height can be measured. Never add `allow-scripts` to them.
- The `protect_workbench` middleware rejects mutating `/api/` requests unless the `Origin` header exactly matches the request origin. `null` and missing origins are rejected. No CORS.
- Errors shown to users are bounded and never contain keys. Validation errors go through `safe_validation_error`. Exports run a secret scan.
- A failing provider request must surface as a failed operation. Never substitute fake output.
