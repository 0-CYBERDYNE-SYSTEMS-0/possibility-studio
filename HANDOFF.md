# HANDOFF — read this first

## Current entry — 2026-11-26, earlier UI restored, adaptive taste prompts, searchable model field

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

### Open items (each needs approval)

- A10: merge `build-board` into `main`, then join it with `origin/main`.
- A11: delete `.playwright-mcp/`. It is in `.gitignore`.
- A12: a test loop for exported skills.
- Delete the test project "Studio test · directions prompt". The agent made this project. All other projects in `.studio-data/` are user data.
- Not live-tested: Apply in focus mode.
