# Possibility Studio — Product Audit & Commercialization Gaps (`GAPS.md`)

**Audit date:** 2026-12-04  
**Baseline restore point:** branch `build-board` / tag `restore/pre-audit-2026-12-04` (`d093d8d`)  
**Verification:** `175/175` offline pytest (`pytest -q`), `22/22` live Playwright visual & interaction checks across desktop/tablet/phone portrait & landscape/320px in light & dark themes, `ruff check studio tests` clean, `node --check` clean, DOM ID integrity clean, GitHub Actions CI added (`.github/workflows/ci.yml`).  
**Scope:** End-to-end audit across live browser interactions (Playwright at 1440×900, 1280×800, 1024×768, 768×1024, 844×390 landscape phone, 390×844 portrait phone, 320×568 small phone, light & dark themes), real production projects in `.studio-data/` (13 projects, 26 alternatives, 35 revisions, 73 operations, 8 reviews, 1 skill), all creative/generative prompts and pipelines, Settings UX, frontend UI/UX/accessibility, backend reliability, and readiness before charging money.

---

## 1. Real-World Project & Quality Snapshot

Inspection of `.studio-data/studio.sqlite3` (read-only) shows the studio already produces remarkably ambitious standalone builds — real-time 3D Three.js interactive sculptures (`Law of the Minimum`, 53 KB), procedural 440-bract botanical relief spinning cards (`Chemdog '91`, 52 KB), playable retro cockpit games (`Choplifter`, 46 KB), and canvas-rendered physical inspection objects (`tds-gmo`, 24 KB).

However, production operation logs exposed concrete systemic failure patterns:
- **Operation failure rate:** 17 of 73 operations failed (`5/25` directions, `9/27` prototypes, `1/17` refines, `2/3` skills), dominated by:
  - Output/reasoning token limits (`128000`, `32000`, `18000`, `16000`, `6000`, `2400`) — including a 16k Review failure because non-streaming calls bypassed `REASONING_LIMIT`.
  - 6× opaque `"The provider returned HTTP 402."` failures with no explanation of credits/billing or model swap hint.
  - 2× timeouts and 2× strict schema/length rejections (`"The skill description or goal was missing or too long."`).
- **Direction typography silently dropped:** On `tds-gmo` (`2026-11-24`, `glm-5.3-flash`), all 3 directions had `type` silently dropped to `None` because `_clean_type` rejected font stacks over 120 characters or containing `.` / `_`.
- **Duplicate failed alternatives:** `aerial intelliigence` accumulated 7 failed duplicate `Sky-Level Perspective` alternative rows, inflating the Projects menu count badge to `08`.
- **Independent Visual Review bottleneck:** 0 of 7 completed reviews achieved `ship` (`7/7` penalized `motion` to 2–3 solely because static screenshots cannot prove continuous animation or hover/drag effects), and append-only criteria created self-contradictory rules across edits (locking `Studio test` at `<= 7.0`).
- **JS PRNG seeds parsed as CSS colors:** In `tds-gmo`, `studio/theme.py` extracted `0x5eed1a`, `0xc0ffee`, and `0xbeef01` (mulberry32 PRNG seeds!) as editable page colors and even offered `#c0ffee` as a contrast target in the color picker.

---

## 2. Creative & Generative Pipeline Audit (Holistic Taste & Adaptivity)

Goal: Every pipeline must be holistically tasteful and genuinely **one-of-one per brief** for a fresh user (no hardcoded aesthetic dogma, no forced house style, no anchoring templates), while faithfully honoring an established visual style once a project is underway.

| # | Area | Finding | Status |
|---|---|---|---|
| G1 | `studio/enhance.py` | `BRIEF_SECTIONS` hardcoded an editorial-minimalist house style ("restrained palette", "one accent rule", "one moment of typographic drama", "pointer motion", SaaS "Avoid" list) and locked hex/fonts/layout/signature *before* Directions ran, collapsing all 3 directions into cosmetic variants. Also contradicted itself on `subtle` brief and `bold`/`extreme` edit modes, and omitted project brief + live CSS colors in edit grounding. | **Fixed & verified** (`4b0e2d4`) |
| G2 | `studio/app.py` (Directions) | Pink-elephant negative examples (`"terminal or phosphor screen, a cockpit HUD, or paper-and-ink editorial"`) anchored unrelated runs; `_recent_direction_looks` leaked 15 cross-project font lists (soft-banning the finite system-font pool) while excluding the *current* project so "Try three more" repeated itself; `reference_intent="reconstruct"` wasn't distinguished from `"inspire"`; `steer` was buried; `_clean_type` dropped valid font stacks >120 chars; Three.js claim advertised unbundled `"post-processing"`. | **Fixed & verified** (`4b0e2d4`) |
| G3 | `studio/app.py` (`CRAFT_STANDARD` & Prototype) | `CRAFT_STANDARD` hardcoded editorial absolutes ("one dominant element", "at most two type families", "45–75ch", "one accent", "avoid pure black on pure white", "group by proximity before cards") instead of adaptive genre-native taste. `preamble` didn't warn that vendored `studio-three.js` excludes `OrbitControls`/`EffectComposer`/addons or that `<form>` and Web Workers are blocked. | **Fixed & verified** (`4b0e2d4`) |
| G4 | `studio/app.py` (Refine & Repair) | Refine dropped craft guidance and injected a minimalist subtraction bias (`"prefer cutting or enlarging..."`), omitted prior edit lineage (`_revision_lineage`), passed stale `direction.palette` after manual color edits, lacked narrow `390×844` screenshots on responsive/Improve edits, risked raw JSON-escaped HTML extraction on malformed JSON, and doubled HTML context during refine repair. | **Fixed & verified** (`4b0e2d4`) |
| G5 | `studio/app.py` (Suggestions) | Framed as `"choose-your-own-adventure"` developer patch notes (emitting raw JS formulas like `Math.abs(Math.cos(heli.rotor))*31` into creative UI cards), missed full direction + lineage + visual check context, lacked `maxLength` in JSON schema and distinct-kind check, and bypassed `REASONING_LIMIT` (non-streaming). | **Fixed & verified** (`4b0e2d4`) |
| G6 | `studio/review.py` | Static screenshots forced to grade dynamic `motion` (7/7 reviews penalized motion unfairly); append-only criteria accumulated contradictions with no `criteria_superseded`; `REVIEW_PROMPT` enforced minimalist design-annual dogma without `"unless the brief earns them"`; `improvements: minItems: 1` prevented clean `ship` reviews; exact-string criterion lookup broke on smart quotes; non-streaming bypassed `REASONING_LIMIT`; `Improve` hardcoded `"Keep everything else unchanged."`. | **Fixed & verified** (`4b0e2d4`) |
| G7 | `studio/app.py` (`_feature_requests`) | `"video game"` / `"music video"` triggered `requested_video=True` and injected a hardcoded beige `#fff4dd` asset banner into preview/export; negations (`"no 3D"`, `"CSS 3D"`, `"zero WebGL"`) in briefs or earlier refine turns were ignored. | **Fixed & verified** (`4b0e2d4`) |
| G8 | `studio/skills.py` & `studio/handoff.py` | Skill distillation encouraged literal cloning for a "weaker model" rather than transferable aesthetic craft; `leaks_source` scanned inside allowed fenced snippets; `has_secret` false-positived on ordinary English `"authorization"`, `"bearer "`, and `"localhost"` (breaking local models + handoff zips with HTTP 500); missing `maxLength` in `SKILL_FORMAT`. | **Fixed & verified** (`4b0e2d4`) |
| G9 | `studio/artifact.py` & `studio/checks.py` | `artifact.py` banned the English word `fetch` anywhere in HTML copy (not just `<script>`); `checks.py` matched bare `"unavailable"`/`"fallback"` as fatal errors, used a 250ms canvas settle wait (too short for WebGL), flagged decorative noise canvases as blank, ignored alpha when calculating `low_contrast` backgrounds, and ignored `html { overflow-x: hidden }`. | **Fixed & verified** (`4b0e2d4`) |
| G10 | `studio/theme.py` | Parsed arbitrary JS hex literals (`0xc0ffee`, `0x5eed1a`, `0xbeef01` PRNG seeds) as page colors; capped `ThemeInput.changes` at 24 (failing "Change all" on rich prototypes with HTTP 422). | **Fixed & verified** (`4b0e2d4`) |

---

## 3. Live UI, UX, Zoom, Real Estate & Settings Audit

### Concrete Functional & Visual Bugs
| # | Area | Finding | Status |
|---|---|---|---|
| U1 | Review dialog | Duplicate HTML `id="review-model"` (Settings `<input>` + Review `<span>`) left the Review header's model label permanently blank. | **Fixed & verified** (`1d0c95f`) |
| U2 | Modals & Toasts | `#toast` (`z-index: 10`) rendered behind open `<dialog>` top-layer modals so save/error toasts inside dialogs were invisible. | **Fixed & verified** (`1d0c95f`) |
| U3 | Auto-improve | Frontend ignored `review.auto_improve_operation_id`; auto-improve edits ran invisibly without spinner, build board, or version refresh. | **Fixed & verified** (`1d0c95f`) |
| U4 | Navigation | Topbar wordmark `href="/"` reloaded into the same `localStorage` project instead of returning home; deleted/missing project IDs caused a permanent 404 loop on reload. | **Fixed & verified** (`1d0c95f`) |
| U5 | Spinners | `.operation-banner .spinner` had uniform border color (frozen); `#next-steps-status .spinner` had no CSS rule (0×0 invisible). | **Fixed & verified** (`1d0c95f`) |
| U6 | Settings combobox | `.combo-list` (`z-index: 5`) sat underneath `#settings-dialog .settings-actions` (`z-index: 6`), clipping model options behind the sticky Save footer. | **Fixed & verified** (`1d0c95f`) |
| U7 | Dialog dismiss | Backdrop click-outside fired on dragged text selections ending outside the modal, losing unsaved edits. | **Fixed & verified** (`1d0c95f`) |
| U8 | Preview Zoom & Viewport | Zoom mutated iframe CSS resolution (`width: calc(100% / var(--zoom))`) so zooming **in** to 200% turned desktop pages into mobile layouts with no panning; no Device Viewport Switcher (Desktop / Tablet / Phone) or Portrait↔Landscape flip existed; Zoom/Inspect stayed active on Source & Board tabs. | **Fixed & verified** (`1d0c95f`) |
| U9 | Phone Landscape (`844×390`) | Flipping a phone to landscape triggered the `>820px` desktop side-panel layout, crushing the prototype preview into **25% of the screen (`418×194` px)** and cutting off Settings to 1 visible field. Reclaimed to **68.6%** usable stage height. | **Fixed & verified** (`1d0c95f`) |
| U10 | Mobile Sheet & 320px | `full` snap pushed toast/activity off the top of the viewport; `peek` hid `#panel-colors` inconsistently and hid all tabs behind an unlabeled pill; mobile toolbar scrolled `Export` off-screen with no scroll fade; 320px topbar wrapped buttons onto 2 lines; direction swatches were 18×18 px on touch screens; non-Settings inputs `<16px` triggered iOS zoom. | **Fixed & verified** (`1d0c95f`) |
| U11 | Focus & Inspect Modes | Focus mode didn't disable Apply while busy, didn't sync text two-way with `#refine-instruction`, didn't receive `Esc`/`F` when focus was inside the preview iframe, and hid active picked targets. Inspect mode gave no feedback when panel was folded or on another tab, kept orange highlight stuck on `mouseleave`, and stayed armed across revision switches. | **Fixed & verified** (`1d0c95f`) |
| U12 | Color Picker | Missing focus trap, no `scroll`/`resize` reposition, `×` committed instead of cancelling, no-op undo snapshots polluted Undo, empty `RECENT` heading and contrast row appeared, `Copy CSS` had no feedback, and saving a theme used native `window.prompt()`. | **Fixed & verified** (`1d0c95f`) |
| U13 | Study Details & Canvas Meta | `Details` dialog only showed Prototype Files (no brief/direction/rename/delete) and still got a bogus `.has-issue` error dot; color-only edits showed `"Configured provider"` instead of `"Color edit"`; `#revision-label` omitted version number (`vN`); Source tab lacked `Copy HTML` and size info; Build Board lacked resize observer on "Page so far" and rendered hidden/canvas elements as solid color blocks. | **Fixed & verified** (`1d0c95f`) |
| U14 | Settings Friction | Only 4 niche presets (missing OpenAI, Google Gemini, DeepSeek, xAI, Groq, Mistral, Together, Ollama, LM Studio); no base-URL auto-normalization; no **Test connection** button; `/api/provider-models` deadlock (couldn't list custom URL models before saving, couldn't save without a model); no key show/hide toggle; no Refresh models; opaque `HTTP 401/402/404/429` errors; `review_model` blocked when main `vision_supported=false`; no Playwright readiness indicator; submitting start brief before setup created an orphan un-deletable project. | **Fixed & verified** (`d7f83f4`, `1d0c95f`) |
| U15 | Core Lifecycle Gaps | No way to **rename** or **delete** a project, **cancel** a stuck/running operation, search projects, or show meaningful version counts in Projects menu; HTML exports used `possibility-<uuid>.html` instead of `<slug>-v<N>.html`. | **Fixed & verified** (`d7f83f4`, `1d0c95f`) |

---

## 4. Remaining Commercialization Gaps ("Before Charging Money")

Items below are architectural/product milestones beyond a single local-workbench polish pass. Track these before launching a paid local Pro or hosted SaaS offering:

### 4.1 Token Usage, Cost Visibility & Quotas (High Priority)
- [x] **Capture real provider `usage` telemetry:** Send `stream_options: {"include_usage": true}` on streaming completions (with 400/422 compatibility strip retry and usage-only SSE event support) and persist `prompt_tokens`, `completion_tokens`, `reasoning_tokens`, and integer USD-micro estimates in `provider_attempts` across operations, revisions, reviews, enhance, and connection probes (`studio/telemetry.py`, `studio/provider.py`).
- [x] **Cost & call transparency UI:** Per-version `#usage-chip`, full Study Usage & Budget Ledger (`GET /api/usage`), call-multiplier transparency hints, and transactional UTC daily + per-study lifetime budget caps (`GET/PUT /api/budget`, `GET/PUT /api/projects/{id}/budget`, `studio/static/telemetry.js`).
- [x] **Fast auxiliary model & suggestion toggle:** Named multi-provider profiles with 3-role routing (`main`, `review`, `auxiliary`) assigning directions/remix/enhance/suggestions to a fast auxiliary model, plus `auto_suggestions` toggle (`suggestions_status: "disabled"`).

### 4.2 Advanced Workspace & Creator Workflows (High Priority)
- [x] **Side-by-side Version & Direction Comparison:** Interactive Compare Studio (`studio/diffing.py`, `studio/static/compare.js`) with draggable Curtain Wipe, Split Live 50/50 synchronized iframes, Onion/Difference blend, and structured HTML/CSS/token/metric semantic diff.
- [x] **Visual Branch Tree:** True topological SVG branch rail in History + pan/zoom Spatial Lineage Map (`studio/static/lineage.js`) with lazy `card` snapshots, `$0` instant / steered AI Forks (`POST /api/revisions/{id}/fork`), and weighted Direction Synthesis / Remix Blender (`POST /api/projects/{id}/directions/remix`).
- [x] **Direct Live Code Studio:** Split Prism + line-gutter HTML/CSS/JS live editor (`studio/revisions.py`, `studio/static/editor.js`) with ephemeral CSP-safe `/api/preview-draft/{token}` hot-preview (supporting Three.js and frozen `studio-asset:` media) and `$0` immutable child version saving (`POST /api/revisions/{id}/edit`).
- [x] **Multi-Viewport Matrix & Showcase Composer:** Simultaneous 1280/768/390 live responsive Matrix wall, multi-iframe live color broadcasting, cached 2× Retina PNG snapshots (`studio/snapshots.py`), and 2400×1500 HTML5 `<canvas>` Editorial Showcase Card composer (`studio/static/stage.js`).
- [x] **URL Routing & Multi-Tab Sync:** History API deep-link URLs (`/studies/<id>` and `/studies/<id>/v/<rev>`) with SPA entry routes and `BroadcastChannel("possibility-studio")` cross-tab sync (`studio/static/router.js`).
- [x] **Asset Management Polish:** Inline image/video/3D thumbnails (`GET /api/projects/{id}/assets/{asset_id}`), active-vs-retired 50 MB quota meter (`GET /assets/quota`), delete/replace individual assets reclaiming active quota without breaking historical frozen revisions (`PUT/DELETE /assets/{asset_id}`), Refine asset insertion picker, and post-creation reference image replace/clear & intent switcher (`studio/assets.py`, `studio/static/assets.js`).
- [x] **Multi-Provider Saved Profiles:** Save/switch/delete named provider profiles with write-only keys and pricing rates, plus independent `Main` / `Review` / `Auxiliary` role routing (`studio/profiles.py`, `studio/static/telemetry.js`).
- [x] **Workspace Backup & Portability:** Lossless portable `.studio.zip` study archive export & idempotent import with `asset_aliases`, zip-slip/size/symlink hardening, and secret scanning (`studio/archive.py`, `studio/static/router.js`).
- [x] **Direct Sharing / One-Click Publish:** Immutable local/Tailnet share links (`GET /share/{token}` with `PREVIEW_CSP` and revocation) plus one-click `here.now` publishing with mandatory pre-upload secret scanning (`studio/shares.py`, `studio/static/share.js`).
- [x] **Parallel Multi-Direction Builds, Visual Tweaker, Rich Assets & Pretty-Formatting:** Configurable concurrent builds (`STUDIO_MAX_CONCURRENT_BUILDS` 1–4, `POST /api/projects/{id}/alternatives/batch`), `$0` live element direct manipulation (`studio/tweaks.py`, `studio/static/tweaker.js`), container-validated MP3/OGG/WOFF2/JSON (`STUDIO_DATA`) assets, and zero-dependency HTML/CSS/JS pretty-formatter in Compare Code Diff & Live Code Studio (`studio/formatter.py`).

### 4.3 Multi-User / Hosted SaaS Security & Operations (Required for Hosted Billing)
- [ ] **Authentication, Accounts & Tenancy:** User auth (OAuth / magic link / passkeys), per-user isolated data stores, row-level ownership checks on all `/api/` routes, and Stripe/billing subscription & credit ledger.
- [ ] **Secrets Encryption at Rest:** Replace plaintext `settings.api_key` in SQLite with OS keychain (local desktop mode) or envelope encryption / KMS (hosted mode), and enforce `0o700` / `0o600` data directory permissions.
- [ ] **SSRF & Egress Guardrails (Hosted Mode):** Gate loopback/RFC1918/metadata-IP provider URLs behind explicit local-only mode so hosted multi-tenant users cannot probe internal infrastructure.
- [ ] **Reverse-Proxy Origin Awareness & Rate Limiting:** Support trusted `X-Forwarded-Proto`/`X-Forwarded-Host` (behind an explicit allowlist) plus per-user API/generation rate limits.
- [ ] **Horizontal Scaling Architecture:** Move in-memory `progress._runs`, `provider._models_cache`, and the single-process `asyncio.Semaphore(1)` `generation_lock` to Redis / a background worker queue (e.g., ARQ/Celery/Temporal) to support `--workers > 1` and concurrent users.
- [x] **Automated Skill Verification Loop (`HANDOFF.md` A12):** End-to-end verification of exported `SKILL.md` bundles against contrasting test briefs with HTML validation, browser checks, and sandboxed preview (`studio/skill_verify.py`).
- [ ] **Observability & Error Reporting:** Structured JSON logs, request IDs, health/readiness probes for container orchestration, and anonymized opt-in crash diagnostics.
