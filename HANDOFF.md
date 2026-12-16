# HANDOFF — read this first

## Current entry — 2026-12-16, Adaptive Model Meta-Settings, Self-Healing Reasoning/Truncation Recovery & Property Tests

- **Restore point:** Annotated Git tag `restore/pre-resilience-2026-12-16` (`9543fb0`, pushed to `origin`).
- **Adaptive Model Meta-Settings (`studio/model_meta.py`, `model_compat` table in `studio/store.py`):**
  - `GET /api/model-recommendations?provider_url=...&model=...`, `DELETE /api/model-compat`, enriched `/api/provider-models` recommendations, and `model_recommendation` inside `GET /api/settings`.
  - Intersects live `/models` metadata (`max_output_tokens`, `context_length`, `vision`, `supported_parameters`) with lightweight model-family heuristics (`deepseek-flash`, `deepseek-reasoner`, `glm`, `kimi`, `hy`, `qwen`, `gemini`, `claude`, `gpt-5/o-series`, `local`, universal default) and SQLite-persisted self-healed compatibility overrides.
  - Auto-applies recommended settings when picking a model in Settings or Provider Profiles, with an inline mismatch highlight + one-click `"Apply recommended"` & `"Reset learned"` bar (`studio/static/app.js`, `studio/static/telemetry.js`).
- **Reasoning-Loop Elimination, Seamless Auto-Continue & User `"Continue"` Recovery (`studio/provider.py`, `studio/app.py`):**
  - Decoupled reasoning abort cap (`effective_reasoning_cap`, `6k–8k` default, `12k` max — down from `32k` at `128k` output tokens) so runaway thinking recovers in ~25–40s instead of 7+ minutes.
  - Multi-gateway reasoning disable (`reasoning.enabled=false`, `thinking={"type":"disabled"}`, `enable_thinking=false`, `reasoning_effort="none"`) with 400/422 param-strip *before* dropping `response_format`, plus learned compat persistence on fallback recovery.
  - Seamless `auto_continue=2` stitching on `finish_reason="length"` mid-generation (with boundary overlap deduplication, restart-from-scratch detection, metered non-streaming continuation, and partial-draft preservation on timeout/drop).
  - `POST /api/operations/{id}/continue` (`202`, `Idempotency-Key` & `Origin` enforced) with `"Continue generating ↗"` / `"Continue with Reasoning Off ↗"` / `"Retry with safe settings ↗"` recovery actions in `#operation-banner` and `#activity-panel`.
- **Property-Based Testing (`tests/test_properties.py` with `hypothesis`) + Resilience Suite (`tests/test_resilience.py`):**
  - Added 11 Hypothesis property tests encoding past bug classes (formatter validity & idempotence, HTML security validation, PRNG color seed filtering, visual tweaker injection guards, secret-scan leak/prose invariants, asset validator/quota invariants, URL normalization & continuation stitching) — immediately caught and fixed 2 real bugs (CSS formatter double-space non-idempotence and `"bearer guidance"` secret-scan false positive).
  - Independent read-only validator audit caught and resolved 9 edge cases before shipping.

## Earlier entry — 2026-12-15, Wave 2 Creator & Intelligence Superpowers + Release Hygiene

- **Wave 2 Backend & Frontend Superpowers (6):**
  1. **Parallel "Build all 3" Directions:** Configurable `STUDIO_MAX_CONCURRENT_BUILDS` / `max_concurrent_builds` (1–4, default 3), `MAX_ACTIVE_OPERATIONS = 8`, `POST /api/projects/{id}/alternatives/batch`, and concurrent per-card build status + quick Compare CTA on the Directions screen.
  2. **Visual Direct Manipulation (`$0` LLM):** `studio/tweaks.py` (`POST /api/revisions/{id}/tweak`), extended `PREVIEW_INSPECTOR` (`computed` style payload + `possibility-studio-tweak-preview`/`reset`), and `studio/static/tweaker.js` for 60fps live editing of copy, font size, spacing, border radius, colors, and opacity committing immutable `$0` child revisions.
  3. **Safe Audio, Font & JSON Assets:** Expanded `studio/assets.py` with container-validated `audio/mpeg` (`.mp3`), `audio/ogg` (`.ogg`), `font/woff2` (`.woff2`), and `application/json` (`.json`, ≤ 5 MB) plus inert `STUDIO_DATA["<id>"]` runtime embedding and rich Asset Studio audio player / `FontFace` specimen / JSON previews (`studio/static/assets.js`).
  4. **Automated Skill Verification Loop (resolves A12):** `studio/skill_verify.py` (`POST /api/skills/{id}/verify`, `GET /api/skills/{id}/verifications`, `GET /api/skill-verifications/{id}/preview`) + `#skill-verify-section` inside `#skill-dialog` running exported `SKILL.md` recipes against fresh contrasting briefs with HTML validation, browser checks, and sandboxed live previews under `PREVIEW_CSP`.
  5. **One-Click Shareable URL:** `studio/shares.py` (`GET/POST /api/revisions/{id}/shares`, `DELETE /api/shares/{id}`, `GET /share/{token}`) + `studio/static/share.js` supporting instant Local/Tailnet share links (with `PREVIEW_CSP` + revocation) and optional 3-step `here.now` publishing gated by a mandatory secret scan.
  6. **Minified HTML Pretty-Formatter:** Zero-dependency deterministic HTML/CSS/JS formatter in `studio/formatter.py` (`POST /api/revisions/{id}/format`) and `GET /api/revisions/{id}/diff?format=true`, wired to Compare Code Diff (`compare.js`) and Live Code Studio (`editor.js`).
- **Release Hygiene & Docs:** Deleted `.playwright-mcp/` and the agent-created test study `"Studio test · directions prompt"`, updated `AGENTS.md` and `CLAUDE.md` identically to document all Wave 1 + Wave 2 modules, and checked off completed items in `GAPS.md`.

## Earlier entry — 2026-12-06, 10x Studio Upgrade (Compare, Spatial Lineage & Fork/Remix, Live Code Studio, Matrix Wall & Showcase, Profiles/Telemetry/Budgets, Asset Studio, Deep-Link Router & Portable `.studio.zip` Archives)

- **Multi-agent build (Neon + Carbon + Sol):** Completed all §4.1 and §4.2 commercialization & creator-workflow milestones in `GAPS.md` cleanly on top of the zero-build-step FastAPI + Vanilla JS workbench with 100% additive SQLite migrations (`studio/store.py`) preserving all existing `.studio-data/` projects.
- **New backend modules (6):**
  - `studio/diffing.py`: `GET /api/revisions/{id}/diff?against={other}&context=3` (bounded hunks, inert markup/style/script section map, CSS variable/literal token diff, check/review metric deltas).
  - `studio/revisions.py`: Direct Live Code Edit (`POST /api/revisions/{id}/edit`, `$0` LLM), ephemeral CSP-safe live hot-preview (`POST /api/revisions/{id}/preview-draft` + `GET /api/preview-draft/{token}` with Three.js & frozen asset support), Revision Fork (`POST /api/revisions/{id}/fork`, instant `$0` or steered AI), and weighted Direction Synthesis / Remix (`POST /api/projects/{id}/directions/remix` + first-build support via `POST /api/alternatives/{id}/generate`).
  - `studio/profiles.py`: Named provider profiles CRUD (`GET/POST/PATCH/DELETE /api/provider-profiles`) with write-only keys + `Main` / `Review` / `Auxiliary` role routing (`PUT /api/provider-roles`).
  - `studio/telemetry.py` & `studio/provider.py`: `stream_options.include_usage` + usage-only SSE & non-streaming usage metering (`provider_attempts`), integer USD-micro cost estimates, `GET /api/usage`, transactional UTC daily & per-study lifetime budget caps (`GET/PUT /api/budget`, `GET/PUT /api/projects/{id}/budget`), and `auto_suggestions` toggle.
  - `studio/snapshots.py`: Cached single-flight offline Playwright PNG capture (`desktop` 2×, `mobile` 2×, `card` 1×) with ETag/304 (`POST/GET /api/revisions/{id}/snapshots/{preset}` + `/image`).
  - `studio/archive.py` & `studio/assets.py`: Lossless portable `.studio.zip` study export/import (`GET /api/projects/{id}/archive`, `POST /api/projects/import`) with `asset_aliases`, zip-slip/symlink/size/secret hardening, plus full asset retirement/replacement/quota & reference clearing (`GET/PUT/DELETE /assets/{id}`, `GET /assets/quota`, `DELETE /reference`).
- **New modular frontend layer (8 files in `studio/static/`):** `workbench.css`, `compare.js` (Curtain Wipe / Split Live / Onion / Semantic Diff + `postMessage` scroll sync), `lineage.js` (SVG branch rail, pan/zoom Spatial Lineage DAG, Fork popover, Direction Remix Blender), `editor.js` (Prism + 52px tabular line-gutter Live Code Studio + `/preview-draft` hot-preview + `$0` Save), `stage.js` (simultaneous 1280/768/390 live Matrix wall, multi-iframe live color broadcast, 2× Retina Editorial Showcase `<canvas>` composer), `telemetry.js` (Profiles/Roles/Budgets/Usage HUD), `assets.js` (Quota meter, visual cards, Refine picker, Reference control), `router.js` (`/studies/{id}/v/{rev}` History API + `BroadcastChannel` multi-tab sync + `.studio.zip` Import/Export), wired cleanly into `index.html`, `app.js`, and `picker.js` (`.github/workflows/ci.yml` updated to check all `studio/static/*.js`).
- **Verification:** `202/202` offline pytest (`tests/test_wave1_backend.py` + `tests/test_10x_integration.py` + full existing suite), `ruff check studio tests` clean, `node --check studio/static/*.js` clean across all 11 JS files, DOM ID integrity clean (`311` unique IDs, `0` duplicates, `0` missing), and live Playwright visual + interactive E2E QA verified on real multi-revision Three.js/HTML studies across desktop/tablet/phone/landscape/320px in light & dark themes.
- **Server note:** Check `select count(*) from operations where status in ('queued','running')` is `0` before restarting the port `8310` server to serve the upgraded studio.

## Earlier entry — 2026-12-04, full product audit, adaptive creative pipelines, viewport/zoom/settings polish, CI/CD & `main` merge

- **Restore point:** untouched pre-audit snapshot preserved at `origin/build-board` and annotated tag `restore/pre-audit-2026-12-04` (`d093d8d`). History joined cleanly with `origin/main` while preserving `LICENSE` and README license section.
- **Full findings & commercialization roadmap:** recorded in `GAPS.md` (all 25 audit findings `G1–G10` and `U1–U15` fixed and verified; remaining paid-product milestones cataloged in Section 4).
- **Creative pipelines (`4b0e2d4`):** removed hardcoded editorial dogma from `enhance.py`, `CRAFT_STANDARD`, `DIRECTIONS`, and `review.py`; grounded edits with brief, direction, live CSS color tokens, lineage, and narrow screenshots; solved review's static-screenshot vs motion catch-22 and added `criteria_superseded` + empty `improvements` on `ship`; fixed PRNG seed false colors in `theme.py` (`0x5eed1a`/`0xc0ffee`/`0xbeef01`), `_feature_requests` (`"video game"` / negations), `_clean_type`, `artifact.py` prose false positives, and `skills.py` secret-scan false positives.
- **Backend & Settings (`d7f83f4`):** added mainstream presets (OpenAI, Gemini, DeepSeek, xAI, Groq, Mistral, Together, Ollama, LM Studio), URL auto-normalization, `POST /api/provider-models` (unsaved URL/key + vision badges + refresh), `POST /api/settings/test`, actionable scrubbed 401/402/404/429 errors, `<think>` & `reasoning_details` streaming, `PATCH/DELETE /api/projects/{id}`, `POST /api/operations/{id}/cancel`, SQLite WAL mode, lazy asset inlining, slugged HTML export filenames, and `frame-ancestors 'none'` headers.
- **Frontend UI/UX (`1d0c95f`):** true Preview Viewport Switcher (`Fill`/`1280`/`768`/`390` + `⇄` portrait/landscape flip) and real non-destructive zoom (`⌘+`/`⌘-`/`⌘0`), Settings dialog overhaul (compact grids, Show/Hide key, token presets, browser readiness, Test connection, combobox above sticky footer), top-layer toast popovers, Study Details rename/delete/active direction, Projects search & version counts, mobile portrait/landscape/320px polish (68.6% usable stage in landscape phone), color picker accessibility & inline theme save, Focus mode two-way sync, and fixed duplicate `#review-model` ID.
- **Verification & CI:** `175/175` offline pytest (`tests/test_audit_fixes.py` added), `22/22` live Playwright checks, `ruff check studio tests` clean, `node --check` clean, and `.github/workflows/ci.yml` runs on push/PR to `main`.
- **Server note:** restart your local port `8310` server (after verifying no operations are queued/running) to load the updated backend and static files.

## Earlier entry — 2026-11-26, earlier UI restored, adaptive taste prompts, searchable model field

- The owner rejected `39b9087` (warm near-black theme, `motion.js`, `craft.js` motion buttons) and the fixed motion checklist in `CRAFT_STANDARD`. The slate navy UI from `422667d` is restored, with the later functional fixes kept: the model list, Prism, one Export menu (a sheet on phones) and 320 px fixes.
- `CRAFT_STANDARD` is now taste judgment (one signature move, motion amount from the subject, swap test, copy rules). The directions prompt no longer forces motion. The review prompt scores motion only when asked for.
- Settings: the Model and Review model fields are searchable dropdowns (keyboard, grouped, free text allowed). On phones the settings dialog is a bottom sheet with 16 px fields.
- The prompt changes need a server restart to take effect.

## Earlier entry — 2026-11-25, preview-first workspace and color editor done

### State

- Branch `build-board` is 20 commits ahead of local `main` (`6987324`, the standalone import). Latest commit: `5a5083d`.
- `origin/main` (`89b719d`, "Initial release") has no common history with local `main`. Do not force-push. Keep the remote LICENSE when you join the two histories (see CLAUDE.md).
- Tests: 147 passed (`.venv/bin/python -m pytest -q`).

### Recent work

- `d335a21`: dropdown menus stay inside the screen. `placeMenu()` in `app.js` moves each `.menu-panel` with `translate` and sets `max-height`. The menu audit passed at 7 widths, 320 to 1440 px.
- `bc55872`: preview-first workspace.
  - Desktop: tools in `aside#tool-panel`. The panel resizes (300 px to 50vw) and folds to a 48 px strip.
  - Phone: the panel is a bottom sheet with three heights (peek, half, full).
  - Focus mode (F key, Esc to exit) shows only the preview and a one-line edit bar.
  - The panel width, fold state and sheet height are kept in localStorage.
- `bc55872`: color editor.
  - `studio/theme.py`: `GET/POST /api/revisions/{id}/theme`. Saving makes a child version through a `theme` operation, with no model call and no review.
  - `studio/static/picker.js`: the color picker and the Colors tab.
  - The preview shows unsaved colors live through a `possibility-studio-theme` postMessage.
  - Direction-card swatches open the same picker. An edited palette goes to `/alternatives` as `palette`.
- `422667d` (not made in this session):
  - Review criteria merge with the current saved list. They no longer overwrite it.
  - Theme literals are read only from CSS values and script numbers.
  - All color edits apply in one pass.
  - The handoff zip runs a secret scan on its plain files.
- `39b9087` to `5a5083d` (not made in this session):
  - `39b9087`: `motion.js` (start-screen shader field, card spotlight, sliding tab indicators) and `craft.js` (30 motion moves in the Edit tab). One Export menu.
  - `d9ac85f`: first builds get `CRAFT_STANDARD` (motion and interaction states). Edits do not.
  - `ce0ed2f`, `360b93c`, `3a5dea3`: small-screen fixes for 320 px and up. Export opens as a sheet on phones.
  - `5a5083d`: Settings lists each provider's models from its `/models` route. The Source view uses vendored Prism 1.30.0.

### Server

- Run: `.venv/bin/python -m uvicorn studio.app:app --host 127.0.0.1 --port 8310`
- Tailnet URL: https://scrims-mac-mini-m2.taild6023a.ts.net:8310 (`:8448` also proxies to 8310).
- On 2026-11-25 a server ran on 127.0.0.1:8310. An agent session stopped its own background server two times when memory was low. Start the server in your own terminal so that the session cannot stop it.
- Before a restart, check that nothing runs: `select count(*) from operations where status in ('queued','running')`.

### Open items (resolved)

- A10: merged cleanly into `main` preserving `LICENSE` (`2892e40` onward).
- A11: deleted `.playwright-mcp/`.
- A12: automated skill verification loop implemented (`studio/skill_verify.py`).
- Deleted agent-created test study `"Studio test · directions prompt"`.
