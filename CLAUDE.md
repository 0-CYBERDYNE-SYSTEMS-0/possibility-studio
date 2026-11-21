# CLAUDE.md

Guidance for AI coding agents working in this directory.

## What this is

Possibility Studio is a FastAPI workbench. A brief and an optional reference image become three creative directions. One direction becomes a standalone HTML prototype. Freeform refinement then creates child versions. It lives inside the `cyoa-engine` repo but is fully independent: own package (`studio`), SQLite database, port 8310, provider settings and data directory. Never import `cyoa`, and never read or write CYOA settings or data. The parent `../CLAUDE.md` rules do not apply here.

`README.md` is the product contract (prototype checks, preview boundaries, saved work). `BUILD.md` and `UPGRADE.md` are historical build specs. `QA.md` is a verification record.

## Commands

```bash
python3 -m venv .venv && .venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m uvicorn studio.app:app --host 0.0.0.0 --port 8310
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest tests/test_workflow.py::test_name -q   # single test
.venv/bin/python -m pip install -e '.[browser]' && .venv/bin/python -m playwright install chromium   # optional browser checks
```

Lint: `ruff` is configured in `pyproject.toml` (line length 100) but is not in the `dev` extras. Install it first: `.venv/bin/python -m pip install ruff && .venv/bin/python -m ruff check studio tests`.

There is no build step and no JS toolchain. The UI is plain `studio/static/{index.html,app.js,studio.css}`. Tests run offline with temporary data directories, mocked providers and a mocked browser check. Keep them offline.

Runtime config: `STUDIO_PROVIDER_URL`, `STUDIO_MODEL`, `STUDIO_API_KEY`, `STUDIO_VISION_SUPPORTED`, `STUDIO_CODE_MAX_TOKENS`, `STUDIO_REASONING_EFFORT`, `STUDIO_AUTO_REPAIR`, `STUDIO_DATA_DIR` (default `.studio-data/`). Settings saved through the UI live in the data directory. The API never returns the key.

## Architecture

- `studio/app.py` (about 2,000 lines) holds all routes and the generation pipeline. Search it with `rg` instead of reading it whole. `create_app()` builds the app. The lifespan hook runs `init_db`, marks unfinished operations `interrupted`, and creates a one-slot `generation_lock`.
- Every generation is an **operation row** written to SQLite before provider work starts. `_create_operation` enforces idempotency keys and a cap of 4 active operations. `_launch` starts `_run_operation` as an asyncio task. It handles three kinds: `directions`, `prototype` and `refine`. Stages are `generating`, `checking`, `repairing` and `saving`.
- A retry makes a new operation that reuses the failed attempt's frozen instruction, reference snapshot and asset snapshot (`_reference`, `_assets` in `request_json`).
- `_generate_artifact` calls the provider, which streams a strict JSON reply (`html`, requirement report, assumptions). It then runs `artifact.validate_html`, `checks.browser_check` (optional Playwright) and `_feature_report`. It makes at most one evidence-driven repair call. Model claims and browser observations are stored separately and must stay distinct.
- Revisions are immutable rows. `_publish_revision` commits them atomically. Refine creates a child revision. Reopen, preview and export never call the provider. After each publish, `_launch_suggestions` makes a separate model call for three next steps (refine, expand, twist), saved with the revision.
- `store.py` owns the SQLite schema. Migrations are additive inside `init_db`. Old projects and revisions must keep loading.
- `provider.py` is the only network edge to the model: OpenAI-compatible chat completions, streaming, a JSON-schema request that is dropped once if the provider rejects it, and truncation detection. `progress.py` keeps in-memory live progress (token counts, partial-HTML decoder). It is lost on restart by design.
- `assets.py` stores immutable uploads (PNG/JPEG/WebP, MP4/WebM, self-contained GLB) under generated names, with signature checks. Source references assets as `studio-asset:<id>` or `STUDIO_ASSETS["<id>"]`. The renderer substitutes data URLs from the frozen revision snapshot at preview and export time only. The model prompt gets asset IDs, names, types and sizes, never bytes.
- `artifact.py` validates generated HTML and builds the preview document with a restrictive CSP. The vendored `static/vendor/studio-three.js` (pinned Three.js with GLTFLoader) is inlined only when source uses `THREE`. The canvas inspector script is added to preview only, never to saved source or exports.

## Security rules to preserve

- Preview runs in an iframe with `sandbox="allow-scripts"` and no same-origin permission, plus a response-header CSP that blocks network, forms and frames.
- The `protect_workbench` middleware rejects mutating `/api/` requests unless the `Origin` header exactly matches the request origin. `null` and missing origins are rejected. No CORS.
- Errors shown to users are bounded and never contain keys. Validation errors go through `safe_validation_error`.
- A failing provider request must surface as a failed operation. Never substitute fake output.
