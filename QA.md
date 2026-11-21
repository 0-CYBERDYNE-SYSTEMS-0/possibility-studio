# Verification record

## Rich prototype upgrade — 2026-10-15

Restore commit: `6504661`. A private SQLite backup was also saved before additive migrations. Two GPT-6-Luna workers at max reasoning implemented backend and UI changes with separate file ownership; the lead integrated and checked them. The existing CYOA code/settings were excluded.

- 17 offline tests pass, covering legacy behavior plus media snapshots, file validation, missing video reporting, feature precedence, one-repair bounds, reasoning/token settings, migrations, and actionable overflow evidence.
- The packaged Three.js runtime includes GLTFLoader with pinned upstream version/license. Independent Chromium checks loaded an original GLB fixture under the actual opaque-origin sandbox/CSP.
- Live provider test on a private clone: directions → real rotating Three.js torus over an uploaded MP4 → desktop/narrow browser checks. Both viewports observed a source-created WebGL context and ready video, without runtime errors or document overflow. No repair was needed for this artifact.
- Actual workbench browser check: pause/resume controls work; reports/settings are visible; preview still cannot read the parent DOM or fetch workbench APIs. The downloaded HTML runs with embedded library/video and no external requests.
- Initial MP4/GLB/PNG uploads and subsequent project uploads pass through the UI; the mobile workbench has no horizontal overflow. A legacy revision still exports byte-identical source.
- Live request without video: explicit needs-asset report and visible notice, no fake video element. Its generated typography still overflowed at narrow width after the one permitted repair; the failed browser check remained visible. The checker was then improved to identify actual culprits. Rechecking that source produced: `Horizontal overflow at narrow viewport (390px): h1 ... SYSTEM_DIAGNOSTIC_VIEW`.
- One-repair behavior is bounded and does not guarantee a correct result. Browser observations are limited checks, not proof of fidelity or complete requirement coverage. Remaining failures and unavailable checks are exposed.

## First slice verification

Verified 2026-10-14 by the lead and the primary GPT-6-Luna worker (max reasoning). Claude and Codex each performed one bounded read-only review of concrete code; actionable findings were fixed and checked. This record describes checks performed, not a blanket correctness or production-readiness guarantee.

## Passing checks

- Eight offline API/provider tests: immutable sample refinement and reopen without generation; reference replacement and missing snapshot; origin/idempotency/upload policy; key redaction; restart interruption; retry instruction preservation and duplicate-root prevention; provider output bounds/truncation.
- JavaScript syntax, Python compile, dependency consistency, and wheel build with packaged HTML/CSS/JS assets.
- Chromium desktop and 390px mobile: brief/image intake, three directions, working sample interaction, refinement, original-version reopen, exact source/export equality, reload, source/preview switching, no page errors and no horizontal document overflow.
- Browser isolation checks: the preview could not read the parent document or fetch workbench settings.
- UI regressions: heading opens newest revision; injected request failure preserves refinement text; switching projects during a delayed operation cannot attach its result to another project's canvas.
- Live provider: original PNG reference → three creative directions → standalone archive prototype → targeted refinement. Search filtered three entries to one and zero; detail buttons changed expanded state. Refinement added a result count and no-results message. The original source remained byte-identical; exports matched the selected revision source.
- The initial Kimi request hit its output limit and produced an explicit failure without a saved partial artifact. The independent studio configuration was then changed to `google/gemini-3.1-flash-lite` for the passing live checks; CYOA settings were not changed.
- Every previously tracked repository file retained its baseline hash throughout this build. The earlier `CLAUDE.md` modification remains pre-existing.

## Preview and scope

The studio runs at `http://100.72.41.118:8310`, bound to this host's Tailscale interface. Its detached preview process writes `.studio-data/server.log` and `.studio-data/server.pid`. It is not a login/reboot service; run instructions are in README.md.

The first slice exports standalone browser HTML with local fixture behavior. Runtime council review, image generation/editing, comparison, component transfer, production React output, and arbitrary repository execution remain later milestones. Optional reference-image input and image-informed generation are implemented. Sample mode is explicitly labelled and never replaces a failing configured-provider request.

Technical preview boundaries and their limits are documented in README.md. User-supplied code can require checks beyond the cases exercised here.
