(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const state = {
    settings: { ready: false, key_configured: false },
    health: null,
    projects: [],
    providerModels: [],
    modelItems: [],
    combos: [],
    targets: [],
    suggestToken: 0,
    project: null,
    projectId: null,
    activeAlternativeId: null,
    activeRevisionId: null,
    activeOperationId: null,
    autoImproveWatched: new Set(),
    revision: null,
    busy: false,
    showDirections: false,
    creatingProject: false,
    assetsUploading: false,
    viewEpoch: 0,
    watchers: new Map(),
    activity: null,
    activityTimer: null,
    board: null,
    boardActive: false,
    directionsStream: null,
    clearKeyNext: false,
    toastTimer: null,
    deleteArmed: false,
    viewportMode: "fill",
    viewportFlipped: false,
  };

  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const keySlot = (slot) => "studio-key:" + slot;

  function randomId() {
    if (globalThis.crypto && typeof crypto.randomUUID === "function") return crypto.randomUUID();
    if (globalThis.crypto && typeof crypto.getRandomValues === "function") {
      const bytes = new Uint8Array(16);
      crypto.getRandomValues(bytes);
      bytes[6] = (bytes[6] & 0x0f) | 0x40;
      bytes[8] = (bytes[8] & 0x3f) | 0x80;
      const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0"));
      return hex.slice(0, 4).join("") + "-" + hex.slice(4, 6).join("") + "-"
        + hex.slice(6, 8).join("") + "-" + hex.slice(8, 10).join("") + "-"
        + hex.slice(10).join("");
    }
    return Date.now().toString(36) + "-" + Math.random().toString(36).slice(2) + "-"
      + Math.random().toString(36).slice(2);
  }

  async function api(path, options = {}) {
    const response = await fetch(path, {
      credentials: "same-origin",
      ...options,
      headers: { ...(options.headers || {}) },
    });
    const type = response.headers.get("content-type") || "";
    const payload = type.includes("application/json") ? await response.json() : await response.text();
    if (!response.ok) {
      let message = payload && typeof payload === "object" ? payload.detail : "";
      if (payload && typeof payload === "object" && Array.isArray(payload.errors) && payload.errors.length) {
        const details = payload.errors
          .map((item) => [item.field, item.problem].filter(Boolean).join(" "))
          .filter(Boolean)
          .join("; ");
        if (details) message = (message ? message + " " : "") + details;
      }
      const err = new Error(message || "The studio request failed (" + response.status + ").");
      err.status = response.status;
      throw err;
    }
    return payload;
  }

  function idempotencyKey(slot) {
    const storageKey = keySlot(slot);
    let key = sessionStorage.getItem(storageKey);
    if (!key) {
      key = randomId();
      sessionStorage.setItem(storageKey, key);
    }
    return key;
  }

  function clearIdempotencyKey(slot) {
    if (slot) sessionStorage.removeItem(keySlot(slot));
  }

  function showToast(message) {
    const toast = $("#toast");
    toast.textContent = message;
    toast.hidden = false;
    if (typeof toast.showPopover === "function") {
      try { toast.hidePopover(); } catch { /* not open */ }
      try { toast.showPopover(); } catch { /* fallback to normal flow */ }
    }
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      if (typeof toast.hidePopover === "function") {
        try { toast.hidePopover(); } catch { /* ignore */ }
      }
      toast.hidden = true;
    }, 4200);
  }

  function bindBackdropClose(dialog) {
    let downOnBackdrop = false;
    dialog.addEventListener("pointerdown", (event) => {
      downOnBackdrop = event.target === dialog;
    });
    dialog.addEventListener("click", (event) => {
      if (downOnBackdrop && event.target === dialog) dialog.close();
      downOnBackdrop = false;
    });
  }

  function setBusy(busy, epoch = state.viewEpoch) {
    if (epoch !== state.viewEpoch) return;
    state.busy = busy;
    document.body.classList.toggle("is-busy", busy);
    document.querySelectorAll(".card-choose, #first-explore, #create-project-form button, #explore-form button, #refine-form button, #focus-bar button[type='submit'], .next-step, .history-retry").forEach((button) => {
      button.disabled = busy;
      button.setAttribute("aria-disabled", String(busy));
    });
    $("#project-assets-input").disabled = busy || state.assetsUploading;
    $("#asset-upload-submit").disabled = busy || state.assetsUploading;
  }

  function setBanner(message, error = false, loading = false, epoch = state.viewEpoch, rawUrl = null) {
    if (epoch !== state.viewEpoch) return;
    const banner = $("#operation-banner");
    banner.replaceChildren();
    if (!message) {
      banner.hidden = true;
      return;
    }
    banner.hidden = false;
    banner.classList.toggle("error", error);
    if (loading) {
      const spinner = document.createElement("span");
      spinner.className = "spinner";
      spinner.setAttribute("aria-hidden", "true");
      banner.append(spinner);
    }
    const text = document.createElement("span");
    text.textContent = message;
    banner.append(text);
    if (rawUrl) {
      const link = document.createElement("a");
      link.href = rawUrl;
      link.target = "_blank";
      link.rel = "noopener";
      link.textContent = "View raw output ↗";
      banner.append(link);
    }
  }

  function stopActivityTimer() {
    if (state.activityTimer !== null) {
      clearInterval(state.activityTimer);
      state.activityTimer = null;
    }
  }

  function elapsedLabel(createdAtMs) {
    const seconds = Math.max(0, Math.floor((Date.now() - createdAtMs) / 1000));
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    const remainder = seconds % 60;
    const pad = (number) => String(number).padStart(2, "0");
    return hours > 0
      ? `${hours}:${pad(minutes)}:${pad(remainder)} elapsed`
      : `${pad(minutes)}:${pad(remainder)} elapsed`;
  }

  function refreshActivityElapsed(activity) {
    const elapsed = $("#activity-elapsed");
    if (!activity || activity.createdAtMs === null) {
      elapsed.hidden = true;
      elapsed.textContent = "";
      elapsed.removeAttribute("aria-label");
      return;
    }
    const label = elapsedLabel(activity.createdAtMs);
    elapsed.textContent = label;
    elapsed.setAttribute("aria-label", label);
    elapsed.hidden = false;
  }

  function setActivity(next, epoch = state.viewEpoch) {
    if (epoch !== state.viewEpoch) return;
    const panel = $("#activity-panel");
    if (!next) {
      stopActivityTimer();
      state.activity = null;
      panel.hidden = true;
      document.body.classList.remove("has-activity");
      return;
    }

    const previous = state.activity;
    const sameActivity = previous && previous.key === next.key && previous.epoch === epoch;
    if (!sameActivity) stopActivityTimer();
    const parsedCreatedAt = next.createdAt ? Date.parse(next.createdAt) : NaN;
    const createdAtMs = Number.isFinite(parsedCreatedAt)
      ? parsedCreatedAt
      : sameActivity ? previous.createdAtMs : null;
    const activity = { ...(sameActivity ? previous : {}), ...next, epoch, createdAtMs };
    state.activity = activity;

    panel.className = "activity-panel is-" + activity.status;
    panel.hidden = false;
    document.body.classList.add("has-activity");
    const title = $("#activity-title");
    if (title.textContent !== activity.title) title.textContent = activity.title;
    const detail = $("#activity-detail");
    const detailText = activity.detail || "";
    if (detail.textContent !== detailText) detail.textContent = detailText;
    detail.hidden = !activity.detail;
    const active = ["opening", "submitting", "queued", "running", "reconnecting"].includes(activity.status);
    $("#activity-spinner").hidden = !active;
    $("#activity-symbol").textContent = activity.status === "ready" ? "✓"
      : ["failed", "interrupted"].includes(activity.status) ? "!" : "";
    const cancelBtn = $("#activity-cancel");
    if (cancelBtn) {
      const cancellable = Boolean(activity.operationId && ["queued", "running"].includes(activity.status));
      cancelBtn.hidden = !cancellable;
      cancelBtn.disabled = false;
      state.activeOperationId = cancellable ? activity.operationId : null;
    }
    refreshActivityElapsed(activity);

    if (active && activity.createdAtMs !== null && state.activityTimer === null) {
      const activityKey = activity.key;
      const activityEpoch = activity.epoch;
      state.activityTimer = setInterval(() => {
        const current = state.activity;
        if (!current || current.key !== activityKey || current.epoch !== activityEpoch
            || !["queued", "running", "reconnecting"].includes(current.status)) {
          stopActivityTimer();
          return;
        }
        refreshActivityElapsed(current);
      }, 1000);
    }
    if (!active) stopActivityTimer();
  }

  function setOperationActivity(operation, projectId, epoch) {
    const isDirections = operation.kind === "directions";
    const subject = isDirections ? "directions" : "prototype code";
    const stageLabels = {
      generating: isDirections ? "Generating directions" : "Generating prototype code",
      checking: isDirections ? "Checking directions" : "Checking prototype in browser",
      repairing: "Repairing prototype from observed issues",
      saving: isDirections ? "Saving directions" : "Saving prototype and report",
    };
    const runningTitle = stageLabels[operation.stage] || (isDirections ? "Generating directions" : "Generating prototype code");
    let title = operation.status === "queued" ? `Queued · ${subject}`
      : operation.status === "running" ? runningTitle
        : operation.status === "succeeded" ? (isDirections ? "Directions ready" : "Prototype ready")
          : operation.status === "interrupted" ? (isDirections ? "Directions interrupted" : "Prototype interrupted")
            : (isDirections ? "Directions failed" : "Prototype failed");
    let detail = operation.status === "queued" ? "Waiting for the studio to begin."
      : operation.status === "running" ? operation.stage === "checking"
        ? "Recording browser observations for this version."
        : operation.stage === "repairing" ? "Applying at most one targeted repair."
          : operation.stage === "saving" ? "Writing this version and its report to history."
            : "The saved operation is currently running."
        : operation.status === "succeeded" ? "Saved to exploration history."
          : operation.status === "interrupted" ? "The operation stopped when the studio restarted."
            : operation.error || "The operation stopped before a result was saved.";
    if (operation.kind === "skill") {
      title = { queued: "Queued · skill", running: "Writing the skill", succeeded: "Skill ready", interrupted: "Skill interrupted" }[operation.status] || "Skill failed";
      if (operation.status === "running") detail = operation.stage === "saving" ? "Packing the bundle." : "Distilling this version and its edits into steps and checks.";
      else if (operation.status === "succeeded") detail = "Saved with this version.";
    }
    if (operation.kind === "theme") {
      title = { queued: "Queued · colors", running: "Saving new colors", succeeded: "Colors saved", interrupted: "Colors interrupted" }[operation.status] || "Colors failed";
      if (operation.status === "running") detail = operation.stage === "saving" ? "Writing the new version." : "Checking the recolored page in the browser.";
      else if (operation.status === "succeeded") detail = "Saved as a new version.";
    }
    setActivity({
      key: "operation:" + projectId + ":" + operation.id,
      operationId: operation.id,
      status: operation.status === "succeeded" ? "ready" : operation.status,
      title,
      detail,
      createdAt: operation.created_at || null,
    }, epoch);
    if (epoch === state.viewEpoch) updateBuildView(operation);
  }

  const BUILD_STEPS = [["generating", "Generate"], ["checking", "Check"], ["repairing", "Repair"], ["saving", "Save"]];

  function formatDuration(ms) {
    const seconds = Math.max(0, Math.round(ms / 1000));
    return seconds >= 60 ? Math.floor(seconds / 60) + "m " + String(seconds % 60).padStart(2, "0") + "s" : seconds + "s";
  }

  function resetBuildView() {
    state.build = null;
    $("#build-steps").hidden = true;
    $("#build-meter").hidden = true;
    $("#build-watch").hidden = true;
    $("#build-code").textContent = "";
    $("#build-preview").removeAttribute("srcdoc");
    $("#activity-panel").classList.remove("is-building");
  }

  function renderBuildSteps(build) {
    const now = Date.now();
    const list = $("#build-steps");
    list.replaceChildren(...BUILD_STEPS
      .filter(([stage]) => stage !== "repairing" || build.acc.repairing !== undefined)
      .map(([stage, label]) => {
        const item = document.createElement("li");
        const seen = build.acc[stage] !== undefined;
        item.className = stage === build.current ? "is-current" : seen ? "is-done" : "";
        const name = document.createElement("span");
        name.textContent = label;
        item.append(name);
        if (seen) {
          const time = document.createElement("time");
          time.textContent = formatDuration(build.acc[stage] + (stage === build.current ? now - build.since : 0));
          item.append(time);
        }
        return item;
      }));
    list.hidden = false;
  }

  function renderBuildMeter(progress) {
    const meter = $("#build-meter");
    meter.hidden = !progress;
    if (!progress) return;
    const percent = Math.min(100, Math.round((progress.tokens / progress.max_tokens) * 100));
    $("#build-bar-fill").style.width = percent + "%";
    $("#build-bar").setAttribute("aria-valuenow", String(percent));
    $("#build-bar").classList.toggle("is-warn", percent >= 85);
    const number = (value) => value.toLocaleString("en-US");
    const stats = $("#build-stats");
    const stalled = progress.idle >= 30;
    stats.classList.toggle("is-stalled", stalled);
    if (progress.tokens === 0) {
      stats.textContent = progress.reasoning_chunks > 0
        ? "The model is reasoning before it writes code…"
        : "Waiting for the first token…";
      return;
    }
    stats.textContent = "≈" + number(progress.tokens) + " / " + number(progress.max_tokens) + " tokens ("
      + percent + "% of budget)" + (progress.rate ? " · " + progress.rate + " tok/s" : "")
      + (stalled ? " · no data for " + Math.round(progress.idle) + "s" : "");
  }

  async function pullBuildDraft(build) {
    if (build.fetching) return;
    build.fetching = true;
    try {
      const draft = await api("/api/operations/" + encodeURIComponent(build.id)
        + "/draft?serial=" + build.serial + "&offset=" + build.code.length);
      if (state.build !== build || !draft.active) return;
      if (draft.serial !== build.serial || draft.offset === 0) build.code = "";
      build.serial = draft.serial;
      build.code += draft.text;
      const code = $("#build-code");
      const pinned = code.scrollHeight - code.scrollTop - code.clientHeight < 40;
      code.textContent = build.code.length > 60000 ? "…\n" + build.code.slice(-60000) : build.code;
      if (pinned) code.scrollTop = code.scrollHeight;
      if (build.board) state.board.update(build.code, build.serial);
      const now = Date.now();
      if (state.buildTab === "preview" && now - build.lastPreview > 4000 && build.code) {
        build.lastPreview = now;
        $("#build-preview").srcdoc = build.code;
      }
    } catch {
      // The draft view is optional. The next poll tries again.
    } finally {
      build.fetching = false;
    }
  }

  async function pullBuildThinking(build) {
    if (build.thinkFetching) return;
    build.thinkFetching = true;
    try {
      const data = await api("/api/operations/" + encodeURIComponent(build.id)
        + "/thinking?serial=" + build.thinkSerial + "&offset=" + build.thinking.length);
      if (state.build !== build || !data.active) return;
      if (data.serial !== build.thinkSerial || data.offset === 0) build.thinking = "";
      build.thinkSerial = data.serial;
      build.thinking += data.text;
      state.board.updateThinking(build.thinking);
    } catch {
      // The reasoning feed is optional. The next poll tries again.
    } finally {
      build.thinkFetching = false;
    }
  }

  function updateBuildView(operation) {
    if (operation.kind === "directions") updateDirectionStream(operation);
    if (["directions", "skill", "theme"].includes(operation.kind) || operation.status !== "running") {
      if (state.build && state.build.board && state.build.id === operation.id && operation.status !== "queued") {
        state.board.stop(operation.status === "succeeded" ? "done" : "failed");
      }
      resetBuildView();
      return;
    }
    if (!state.build || state.build.id !== operation.id) {
      resetBuildView();
      state.build = { id: operation.id, acc: {}, current: null, since: 0, serial: 0, code: "", fetching: false, lastPreview: 0, board: ["prototype", "refine"].includes(operation.kind), thinking: "", thinkSerial: 0, thinkFetching: false };
      if (state.build.board) startBoard(operation);
    }
    const build = state.build;
    const stage = operation.stage || "generating";
    if (build.current !== stage) {
      const now = Date.now();
      if (build.current) build.acc[build.current] += now - build.since;
      const updated = Date.parse(operation.updated_at);
      const sinceUpdate = now - updated;
      build.since = !build.current && sinceUpdate >= 0 && sinceUpdate < 6 * 3600 * 1000 ? updated : now;
      build.current = stage;
      if (build.acc[stage] === undefined) build.acc[stage] = 0;
    }
    $("#activity-panel").classList.add("is-building");
    renderBuildSteps(build);
    renderBuildMeter(operation.progress);
    $("#build-watch").hidden = false;
    if (build.board) {
      state.board.setStage(stage);
      state.board.setProgress(operation.progress);
    }
    if (($("#build-watch").open || build.board) && operation.progress) pullBuildDraft(build);
    if (build.board && operation.progress && operation.progress.reasoning_chunks > 0) pullBuildThinking(build);
  }

  function boardMeta(alternativeId) {
    const project = state.project || {};
    const alternative = (project.alternatives || []).find((item) => item.id === alternativeId);
    return {
      title: project.title,
      brief: project.brief,
      direction: alternative ? alternative.direction : null,
      referenceUrl: project.reference_url ? project.reference_url + "?v=" + encodeURIComponent(project.updated_at) : null,
      assets: project.assets || [],
    };
  }

  function startBoard(operation) {
    const build = state.build;
    const meta = boardMeta(operation.alternative_id);
    if (operation.kind === "refine") {
      meta.instruction = state.refineInstruction || $("#refine-instruction").value.trim();
      meta.baseline = state.revision ? state.revision.source_html : "";
    }
    state.board.start(meta);
    state.boardActive = true;
    state.showDirections = false;
    syncView();
    for (const id of ["preview-empty", "preview-panel", "source-panel", "canvas-actions", "canvas-meta", "sandbox-note", "preview-error"]) {
      $("#" + id).hidden = true;
    }
    $("#board-panel").hidden = false;
    const known = (state.project && state.project.alternatives || []).some((item) => item.id === operation.alternative_id);
    if (known || !state.projectId) return;
    const projectId = state.projectId;
    api("/api/projects/" + encodeURIComponent(projectId)).then((project) => {
      if (state.build !== build || state.projectId !== projectId || build.code) return;
      state.project = Object.assign(project, { assets: state.project.assets });
      state.board.start(Object.assign(boardMeta(operation.alternative_id), operation.kind === "refine" ? meta : {}));
    }).catch(() => {});
  }

  async function updateDirectionStream(operation) {
    if (operation.status !== "running") {
      if (state.directionsStream && state.directionsStream.id === operation.id) state.directionsStream = null;
      return;
    }
    if (!state.directionsStream || state.directionsStream.id !== operation.id) {
      state.directionsStream = { id: operation.id, count: -1, fetching: false };
    }
    const stream = state.directionsStream;
    if (stream.count < 0) {
      stream.count = 0;
      drawStreamingDirections([]);
    }
    if (stream.fetching) return;
    stream.fetching = true;
    const epoch = state.viewEpoch;
    try {
      const data = await api("/api/operations/" + encodeURIComponent(operation.id) + "/cards");
      if (state.directionsStream !== stream || epoch !== state.viewEpoch) return;
      if (!data.active || data.cards.length === stream.count) return;
      stream.count = data.cards.length;
      drawStreamingDirections(data.cards);
    } catch {
      // Streamed cards are optional. The saved result replaces them.
    } finally {
      stream.fetching = false;
    }
  }

  function drawStreamingDirections(cards) {
    const items = cards.slice(0, 3).map((direction) => directionCard(direction, null));
    for (let index = items.length; index < 3; index += 1) {
      const slot = document.createElement("article");
      slot.className = "direction-card is-pending";
      const label = document.createElement("span");
      label.className = "card-axis";
      label.textContent = "Direction " + String(index + 1).padStart(2, "0");
      const copy = document.createElement("p");
      copy.className = "card-thesis";
      copy.textContent = index === items.length ? "Writing…" : "Waiting…";
      slot.append(label, copy);
      items.push(slot);
    }
    $("#directions-grid").replaceChildren(...items);
  }

  function setupBuildView() {
    state.buildTab = "code";
    const showTab = (tab) => {
      state.buildTab = tab;
      $("#build-tab-code").setAttribute("aria-pressed", String(tab === "code"));
      $("#build-tab-preview").setAttribute("aria-pressed", String(tab === "preview"));
      $("#build-code").hidden = tab !== "code";
      $("#build-preview").hidden = tab !== "preview";
      if (tab === "preview" && state.build) {
        state.build.lastPreview = Date.now();
        $("#build-preview").srcdoc = state.build.code;
      }
    };
    $("#build-tab-code").addEventListener("click", () => showTab("code"));
    $("#build-tab-preview").addEventListener("click", () => showTab("preview"));
  }

  function modeBadge() {
    const badge = $("#mode-badge");
    const needsSetup = !state.settings.ready;
    badge.textContent = needsSetup ? "Provider not set up" : "Configured provider";
    badge.classList.toggle("needs-setup", needsSetup);
    $("#setup-banner").hidden = !needsSetup;
    $("#workspace-footer-status").textContent = needsSetup
      ? "Open Provider settings and choose a provider and model to start generating."
      : "Your work is stored on this machine.";
  }

  function makeButton(className, label, onClick) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.textContent = label;
    button.addEventListener("click", onClick);
    return button;
  }

  async function loadSettings() {
    try {
      state.settings = await api("/api/settings");
      modeBadge();
    } catch (error) {
      showToast(error.message);
    }
  }

  function renderProjectNav(filterText = "") {
    const projects = state.projects || [];
    const nav = $("#project-list");
    nav.replaceChildren();
    const query = filterText.trim().toLowerCase();
    const filtered = query
      ? projects.filter((p) => (p.title + " " + (p.brief || "")).toLowerCase().includes(query))
      : projects;
    if (!filtered.length) {
      const empty = document.createElement("p");
      empty.className = "rail-empty";
      empty.textContent = projects.length ? "No matching studies." : "Your studies will gather here.";
      nav.append(empty);
      return;
    }
    for (const project of filtered) {
      const button = document.createElement("button");
      button.type = "button";
      const running = Number(project.active_operations || 0) > 0;
      button.className = "project-list-item"
        + (project.id === state.projectId ? " active" : "")
        + (running ? " is-running" : "");
      button.setAttribute("aria-current", project.id === state.projectId ? "page" : "false");
      const pin = document.createElement("span");
      pin.className = "project-pin";
      pin.setAttribute("aria-hidden", "true");
      const name = document.createElement("span");
      name.className = "project-name";
      name.textContent = project.title;
      const count = document.createElement("span");
      count.className = "project-count";
      const revs = Number(project.revision_count ?? project.alternative_count ?? 0);
      count.textContent = running ? "…" : (revs ? revs + "v" : "—");
      count.title = running ? "Work in progress" : (revs + (revs === 1 ? " version" : " versions"));
      button.append(pin, name, count);
      button.addEventListener("click", () => openProject(project.id));
      nav.append(button);
    }
  }

  async function loadProjects() {
    const { projects } = await api("/api/projects");
    state.projects = Array.isArray(projects) ? projects : [];
    $("#recent-list").replaceChildren();
    $("#recent-wrap").hidden = state.projects.length === 0;
    for (const project of state.projects.slice(0, 6)) {
      const recent = makeButton("project-list-item", "", () => openProject(project.id));
      const recentName = document.createElement("span");
      recentName.className = "project-name";
      recentName.textContent = project.title;
      const revs = Number(project.revision_count ?? 0);
      const when = relativeTime(project.updated_at);
      const meta = document.createElement("span");
      meta.className = "recent-meta";
      meta.textContent = [revs ? revs + (revs === 1 ? " version" : " versions") : "Directions only", when].filter(Boolean).join(" · ");
      recent.append(recentName, meta);
      $("#recent-list").append(recent);
    }
    const searchInput = $("#project-search");
    renderProjectNav(searchInput ? searchInput.value : "");
  }

  function drawDirections() {
    const grid = $("#directions-grid");
    grid.replaceChildren();
    const result = state.project && state.project.latest_directions;
    if (!result || !Array.isArray(result.directions) || result.directions.length === 0) {
      const empty = document.createElement("div");
      empty.className = "direction-empty";
      const number = document.createElement("span");
      number.className = "empty-number";
      number.textContent = "01 — 03";
      const copy = document.createElement("p");
      copy.textContent = "Your first directions will appear here.";
      const action = makeButton("", "Explore three directions ↗", () => requestDirections(""));
      empty.append(number, copy, action);
      grid.append(empty);
      return;
    }
    const operationId = state.project.latest_directions_operation_id;
    for (const direction of result.directions) grid.append(directionCard(direction, operationId));
  }

  function directionCard(direction, operationId) {
    const card = document.createElement("article");
    card.className = "direction-card";
    const axis = document.createElement("span");
    axis.className = "card-axis";
    axis.textContent = direction.axis;
    const title = document.createElement("h3");
    title.textContent = direction.title;
    const thesis = document.createElement("p");
    thesis.className = "card-thesis";
    thesis.textContent = direction.thesis;
    const style = document.createElement("div");
    style.className = "card-style";
    if (Array.isArray(direction.palette) && direction.palette.length) {
      const strip = document.createElement("span");
      strip.className = "card-palette";
      if (operationId) paletteButtons(strip, direction, operationId);
      else {
        strip.setAttribute("role", "img");
        strip.setAttribute("aria-label", "Palette: " + direction.palette.map((item) => item.name).join(", "));
        for (const color of direction.palette) {
          const chip = document.createElement("i");
          chip.style.backgroundColor = color.hex;
          chip.title = color.name + " " + color.hex;
          strip.append(chip);
        }
      }
      style.append(strip);
    }
    if (direction.type && direction.type.display) {
      const type = document.createElement("span");
      type.className = "card-type";
      const sample = document.createElement("b");
      sample.textContent = "Aa";
      sample.style.fontFamily = direction.type.display;
      const family = (stack) => (stack.split(",")[0] || "").trim().replace(/^["']|["']$/g, "");
      type.append(sample, document.createTextNode(family(direction.type.display) + " / " + family(direction.type.body)));
      style.append(type);
    }
    const points = document.createElement("div");
    points.className = "card-points";
    for (const [label, value] of [["Benefit", direction.benefit], ["Tradeoff", direction.tradeoff]]) {
      const point = document.createElement("p");
      point.className = "card-point";
      const lead = document.createElement("b");
      lead.textContent = label + " · ";
      point.append(lead, document.createTextNode(value));
      points.append(point);
    }
    const inference = document.createElement("p");
    inference.className = "card-inference";
    inference.textContent = "Behavior assumption · inferred: " + direction.behavior_assumption;
    const footer = document.createElement("div");
    footer.className = "card-footer";
    if (operationId) {
      const choose = makeButton("card-choose", "", () => chooseDirection(operationId, direction.id));
      const text = document.createElement("span");
      text.textContent = "Build this";
      const arrow = document.createElement("span");
      arrow.textContent = "↗";
      arrow.setAttribute("aria-hidden", "true");
      choose.append(text, arrow);
      footer.append(choose);
      const builtAlt = (state.project && state.project.alternatives || []).find(
        (alt) => alt.direction && (alt.direction.id === direction.id || alt.direction.title === direction.title)
          && Array.isArray(alt.revisions) && alt.revisions.length > 0
      );
      if (builtAlt) {
        const badge = document.createElement("span");
        badge.className = "card-built-badge";
        badge.textContent = "Built · " + builtAlt.revisions.length + "v";
        footer.append(badge);
      }
    } else {
      card.classList.add("is-streamed");
      const wait = document.createElement("span");
      wait.className = "card-wait";
      wait.textContent = "Saving with the other directions…";
      footer.append(wait);
    }
    card.append(axis, title, thesis);
    if (direction.signature) {
      const signature = document.createElement("p");
      signature.className = "card-signature";
      const lead = document.createElement("b");
      lead.textContent = "Signature · ";
      signature.append(lead, document.createTextNode(direction.signature));
      card.append(signature);
    }
    if (Array.isArray(direction.techniques) && direction.techniques.length) {
      const list = document.createElement("ul");
      list.className = "card-techniques";
      for (const technique of direction.techniques) {
        const item = document.createElement("li");
        item.textContent = technique;
        list.append(item);
      }
      card.append(list);
    }
    if (style.children.length) card.append(style);
    card.append(points, inference, footer);
    return card;
  }

  function relativeTime(iso) {
    const then = Date.parse(iso);
    if (Number.isNaN(then)) return "";
    const minutes = Math.round((Date.now() - then) / 60000);
    if (minutes < 1) return "just now";
    if (minutes < 60) return minutes + " min ago";
    const hours = Math.round(minutes / 60);
    if (hours < 24) return hours + " h ago";
    return new Date(then).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }

  function drawHistory() {
    const project = state.project;
    const wrap = $("#history-wrap");
    const list = $("#history-list");
    list.replaceChildren();
    if (!project) {
      wrap.hidden = true;
      return;
    }
    wrap.hidden = false;
    $("#history-count").textContent = String(project.alternatives.length).padStart(2, "0");
    if (project.alternatives.length === 0) {
      const empty = document.createElement("p");
      empty.className = "history-empty";
      empty.textContent = "Choose a direction to begin a path.";
      list.append(empty);
      return;
    }
    const retryable = new Map();
    for (const operation of project.operations || []) {
      if (operation.kind === "prototype" && ["failed", "interrupted"].includes(operation.status) && operation.alternative_id) {
        retryable.set(operation.alternative_id, operation);
      }
    }
    const failed = [];
    for (const alternative of project.alternatives) {
      if (!alternative.revisions.length && retryable.has(alternative.id)) {
        failed.push(alternative);
        continue;
      }
      const group = document.createElement("details");
      group.className = "history-alternative";
      group.open = alternative.id === state.activeAlternativeId || alternative.revisions.length === 0;
      const heading = document.createElement("summary");
      heading.className = "history-alt-button";
      const name = document.createElement("strong");
      name.textContent = alternative.direction.title;
      const number = document.createElement("span");
      number.textContent = alternative.revisions.length ? "v" + alternative.revisions.length : "…";
      heading.append(name, number);
      group.append(heading);
      if (alternative.revisions.length) {
        const revisions = document.createElement("div");
        revisions.className = "history-revisions";
        alternative.revisions.forEach((revision, index) => {
          const button = makeButton(
            "history-revision" + (revision.id === state.activeRevisionId ? " active" : ""),
            "",
            () => openRevision(revision.id),
          );
          const head = document.createElement("span");
          head.className = "history-revision-head";
          const version = document.createElement("b");
          version.textContent = "v" + (alternative.revisions.length - index);
          const time = document.createElement("time");
          time.dateTime = revision.created_at;
          time.textContent = relativeTime(revision.created_at);
          head.append(version, time);
          const label = document.createElement("span");
          label.className = "history-revision-text";
          label.textContent = revision.instruction ? shortText(revision.instruction, 90) : "Starting prototype";
          button.append(head, label);
          if (revision.model) {
            const model = document.createElement("small");
            model.textContent = revision.model;
            button.append(model);
          }
          revisions.append(button);
        });
        group.append(revisions);
      } else {
        const status = document.createElement("p");
        status.className = "history-state";
        status.textContent = "Prototype in progress";
        group.append(status);
      }
      list.append(group);
    }
    if (failed.length) {
      const group = document.createElement("details");
      group.className = "history-failed";
      const summary = document.createElement("summary");
      summary.textContent = failed.length + (failed.length === 1 ? " failed attempt" : " failed attempts");
      group.append(summary);
      for (const alternative of failed) {
        const operation = retryable.get(alternative.id);
        const row = document.createElement("div");
        row.className = "history-failed-row";
        const text = document.createElement("span");
        text.textContent = alternative.direction.title
          + (operation.status === "interrupted" ? " · stopped after restart" : " · not saved");
        row.append(text, makeButton("history-retry", "Retry ↗", () => retryAlternative(alternative.id)));
        group.append(row);
      }
      list.append(group);
    }
  }

  function shortText(text, limit) {
    const clean = String(text || "").replace(/\s+/g, " ").trim();
    return clean.length > limit ? clean.slice(0, limit - 1) + "…" : clean;
  }

  function formatFileSize(size) {
    const bytes = Number(size) || 0;
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + " KB";
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }

  function drawProjectAssets() {
    const list = $("#project-assets-list");
    if (!list) return;
    list.replaceChildren();
    const assets = state.project && Array.isArray(state.project.assets) ? state.project.assets : [];
    if (!assets.length) {
      const empty = document.createElement("li");
      empty.className = "asset-empty";
      empty.textContent = "No prototype assets attached yet.";
      list.append(empty);
      return;
    }
    for (const asset of assets) {
      const item = document.createElement("li");
      item.className = "asset-item";
      const name = document.createElement("strong");
      name.textContent = asset.name || "Untitled asset";
      const meta = document.createElement("small");
      meta.textContent = (asset.media_type || "File") + " · " + formatFileSize(asset.size);
      item.append(name, meta);
      list.append(item);
    }
  }

  function assetMediaType(file) {
    const extension = String(file.name || "").split(".").pop().toLowerCase();
    const types = {
      png: "image/png",
      jpg: "image/jpeg",
      jpeg: "image/jpeg",
      webp: "image/webp",
      mp4: "video/mp4",
      webm: "video/webm",
      glb: "model/gltf-binary",
    };
    return types[extension] || file.type || "application/octet-stream";
  }

  async function uploadAssetFiles(projectId, files, onProgress = () => {}) {
    let uploaded = 0;
    for (const file of files) {
      onProgress("Uploading " + file.name + " · " + (uploaded + 1) + " of " + files.length + "…");
      try {
        await api("/api/projects/" + encodeURIComponent(projectId) + "/assets?name=" + encodeURIComponent(file.name), {
          method: "POST",
          headers: { "Content-Type": assetMediaType(file) },
          body: file,
        });
        uploaded += 1;
      } catch (error) {
        const remaining = uploaded ? " " + uploaded + " earlier file(s) were uploaded." : "";
        throw new Error("Could not upload “" + file.name + "”: " + error.message + remaining);
      }
    }
    return uploaded;
  }

  function setAssetUploadStatus(message, error = false) {
    const status = $("#asset-upload-status");
    status.textContent = message || "";
    status.classList.toggle("error", error);
    status.hidden = !message;
  }

  async function refreshProjectAssets(projectId, epoch = state.viewEpoch) {
    const result = await api("/api/projects/" + encodeURIComponent(projectId) + "/assets");
    if (epoch !== state.viewEpoch || projectId !== state.projectId || !state.project) return;
    state.project.assets = Array.isArray(result.assets) ? result.assets : [];
    drawProjectAssets();
  }

  function reportText(value) {
    if (typeof value === "string" || typeof value === "number") return String(value);
    if (typeof value === "boolean") return value ? "yes" : "no";
    if (Array.isArray(value)) return value.length ? value.map(reportText).join("; ") : "none recorded";
    if (value && typeof value === "object") {
      if (value.detail || value.message || value.request || value.assumption) {
        return String(value.detail || value.message || value.request || value.assumption);
      }
      return Object.entries(value).map(([key, item]) => key.replace(/_/g, " ") + ": " + reportText(item)).join("; ");
    }
    return String(value ?? "");
  }

  function addReportItem(list, label, value) {
    const item = document.createElement("li");
    if (label) {
      const badge = document.createElement("span");
      badge.className = "report-label";
      badge.textContent = label;
      item.append(badge);
    }
    item.append(document.createTextNode(reportText(value)));
    list.append(item);
  }

  function requirementStatusLabel(status) {
    const labels = {
      implemented: "Reported · implemented",
      needs_asset: "Reported · needs asset",
      unsupported: "Reported · unsupported",
    };
    return labels[status] || "Reported · " + String(status || "status not provided").replace(/_/g, " ");
  }

  function drawRevisionReport(revision) {
    const panel = $("#revision-report");
    const requirements = Array.isArray(revision.requirements) ? revision.requirements : [];
    const assumptions = Array.isArray(revision.assumptions) ? revision.assumptions : [];
    const checks = revision.checks && typeof revision.checks === "object" ? revision.checks : null;
    const requirementList = $("#requirement-report");
    const assumptionList = $("#assumption-report");
    const checkList = $("#browser-check-report");
    requirementList.replaceChildren();
    assumptionList.replaceChildren();
    checkList.replaceChildren();

    if (requirements.length) {
      for (const requirement of requirements) {
        addReportItem(requirementList, requirementStatusLabel(requirement.status), requirement.request || requirement.detail || "Requirement");
        if (requirement.detail && requirement.request) addReportItem(requirementList, "Model detail", requirement.detail);
      }
    } else {
      addReportItem(requirementList, "", "No requirement report was saved for this version.");
    }
    if (assumptions.length) assumptions.forEach((assumption) => addReportItem(assumptionList, "", assumption));
    else addReportItem(assumptionList, "", "No assumptions were reported.");

    const status = checks && checks.status ? String(checks.status) : "unavailable";
    const statusLabel = status.replace(/_/g, " ");
    const checkStatus = $("#browser-check-status");
    checkStatus.classList.toggle("unavailable", !checks || status === "unavailable" || status === "not_run");
    checkStatus.textContent = checks ? "Browser checks · " + statusLabel : "Browser checks · unavailable for this version";
    if (!checks) {
      addReportItem(checkList, "", "No browser observations were saved for this version.");
    } else {
      const errors = [
        ...(Array.isArray(checks.errors) ? checks.errors : []),
        ...(Array.isArray(checks.console_errors) ? checks.console_errors : []),
        ...(Array.isArray(checks.runtime_errors) ? checks.runtime_errors : []),
      ];
      if (errors.length) errors.forEach((error) => addReportItem(checkList, "Observed issue", error));
      for (const key of ["canvas", "video", "overflow", "desktop", "narrow", "browser", "repair_attempted"]) {
        if (Object.prototype.hasOwnProperty.call(checks, key)) {
          addReportItem(checkList, key.replace(/_/g, " "), checks[key]);
        }
      }
      if (!errors.length && !["canvas", "video", "overflow", "desktop", "narrow", "browser", "repair_attempted"].some((key) => Object.prototype.hasOwnProperty.call(checks, key))) {
        addReportItem(checkList, "", "No additional browser details were recorded.");
      }
    }
    const implemented = requirements.filter((item) => item.status === "implemented").length;
    $("#panel-tab-report").classList.toggle("has-issue", status === "failed");
    $("#report-summary").textContent = requirements.length
      ? implemented + " of " + requirements.length + " requirements reported · browser checks " + (checks ? statusLabel : "unavailable")
      : "Browser checks " + (checks ? statusLabel : "unavailable");
    panel.hidden = false;
  }

  function syncView() {
    document.body.dataset.view = !state.project ? "start"
      : state.boardActive && !state.showDirections ? "build"
        : state.revision && !state.showDirections ? "shape" : "pick";
    $("#back-to-canvas").hidden = !state.revision && !state.boardActive;
    if (document.body.dataset.view !== "shape") setFocus(false);
  }

  function formatBriefPreview(brief) {
    return String(brief || "").replace(/^#{1,6}\s+/gm, "").trim();
  }

  function populateDetailsDialog() {
    const project = state.project;
    if (!project) return;
    $("#details-project-title").value = project.title || "";
    $("#details-project-brief").value = project.brief || "";
    $("#details-error").hidden = true;
    state.deleteArmed = false;
    $("#delete-project-button").textContent = "Delete study";
    const alt = state.activeAlternativeId
      ? (project.alternatives || []).find((a) => a.id === state.activeAlternativeId)
      : null;
    const dirBox = $("#details-direction");
    if (alt && alt.direction) {
      $("#details-direction-title").textContent = alt.direction.title || "";
      $("#details-direction-thesis").textContent = alt.direction.thesis || "";
      dirBox.hidden = false;
    } else {
      dirBox.hidden = true;
    }
  }

  function showProject() {
    const project = state.project;
    syncView();
    $("#welcome-view").hidden = Boolean(project);
    $("#project-view").hidden = !project;
    if (!project) return;
    $("#active-project-title").textContent = project.title;
    const canvasTitle = $("#canvas-project-title");
    if (canvasTitle) canvasTitle.textContent = project.title;
    $("#active-project-brief").textContent = formatBriefPreview(project.brief);
    $("#active-project-brief").classList.remove("is-open");
    $("#active-project-brief").title = "Click to expand or collapse the full brief";
    $("#project-reference-label").textContent = project.reference_url ? "· visual reference attached" : "";
    const reference = $("#reference-preview");
    reference.hidden = !project.reference_url;
    if (project.reference_url) {
      $("#reference-thumbnail").src = project.reference_url + "?v=" + encodeURIComponent(project.updated_at);
      $("#reference-intent-label").textContent = project.reference_intent === "reconstruct"
        ? "Reconstruct intent"
        : "Inspiration intent";
    }
    drawProjectAssets();
    const guidance = $("#image-guidance");
    const hasReference = Boolean(project.reference_url);
    guidance.hidden = !hasReference || state.settings.vision_supported;
    guidance.textContent = guidance.hidden
      ? ""
      : "A reference is attached. Turn on the explicit image-input setting if you want to send it to the configured model.";
    modeBadge();
    syncRefineEye();
    drawDirections();
    drawHistory();
  }

  async function openProject(projectId) {
    if (state.assetsUploading || state.creatingProject) {
      showToast("Wait for this setup to finish before changing studies.");
      return;
    }
    detachWatchers();
    const epoch = ++state.viewEpoch;
    setActivity(null, epoch);
    setActivity({
      key: "opening:" + projectId,
      status: "opening",
      title: "Opening saved study",
      detail: "Loading its brief and checking saved work.",
    }, epoch);
    state.projectId = projectId;
    state.showDirections = false;
    state.boardActive = false;
    loadProjectDrafts();
    setAssetUploadStatus("");
    state.project = null;
    state.activeRevisionId = null;
    state.revision = null;
    state.activeAlternativeId = null;
    setBusy(false, epoch);
    setBanner("Opening this study…", false, true, epoch);
    showProject();
    try {
      savePref("studio-project-id", projectId);
      const project = await api("/api/projects/" + encodeURIComponent(projectId));
      if (epoch !== state.viewEpoch || state.projectId !== projectId) return;
      state.project = project;
      state.project.assets = Array.isArray(project.assets) ? project.assets : [];
      showProject();
      $("#board-panel").hidden = true;
      $("#preview-empty").hidden = false;
      $("#canvas-actions").hidden = true;
      $("#canvas-meta").hidden = true;
      $("#preview-panel").hidden = true;
      $("#source-panel").hidden = true;
      $("#refine-section").hidden = true;
      $("#sandbox-note").hidden = true;
      $("#preview-error").hidden = true;
      $("#revision-report").hidden = true;
      $("#operation-banner").hidden = true;
      await loadProjects();
      if (epoch !== state.viewEpoch || state.projectId !== projectId) return;
      if (state.project.latest_revision_id) {
        await openRevision(state.project.latest_revision_id, false, { projectId, epoch });
      }
      const saved = readActiveOperation(projectId);
      const operations = state.project.operations || [];
      const pending = saved && saved.projectId === projectId
        ? saved
        : operations.find((item) => ["queued", "running"].includes(item.status))
          || (operations[0] && operations[0].status === "interrupted" ? operations[0] : null);
      if (pending) {
        watchOperation({
          id: pending.id,
          kind: pending.kind,
          alternativeId: pending.alternativeId || pending.alternative_id || null,
          slot: pending.slot || null,
          projectId,
          epoch,
        });
      } else {
        setActivity(null, epoch);
        setBanner("", false, false, epoch);
      }
    } catch (error) {
      if (epoch === state.viewEpoch && state.projectId === projectId) {
        if (error.status === 404) {
          try { localStorage.removeItem("studio-project-id"); } catch { /* ignore */ }
          showWelcome();
          showToast("That study could not be found.");
          return;
        }
        setActivity({
          key: "open-failed:" + projectId,
          status: "failed",
          title: "Could not open this study",
          detail: error.message,
        }, epoch);
        setBanner(error.message, true, false, epoch);
        showToast(error.message);
      }
    }
  }

  function operationStorageKey(projectId) {
    return "studio-active-operation:" + projectId;
  }

  function readActiveOperation(projectId) {
    try {
      return JSON.parse(sessionStorage.getItem(operationStorageKey(projectId)) || "null")
        || JSON.parse(sessionStorage.getItem("studio-active-operation") || "null");
    }
    catch { return null; }
  }

  function readActiveOperationLegacy() {
    try { return JSON.parse(sessionStorage.getItem("studio-active-operation") || "null"); }
    catch { return null; }
  }

  async function openRevision(revisionId, refreshHistory = true, expected = null) {
    const projectId = expected ? expected.projectId : state.projectId;
    const epoch = expected ? expected.epoch : state.viewEpoch;
    const isCurrent = () => epoch === state.viewEpoch && projectId === state.projectId;
    try {
      const revision = await api("/api/revisions/" + encodeURIComponent(revisionId));
      if (!isCurrent()) return;
      state.revision = revision;
      state.activeRevisionId = revision.id;
      if (state.colors) state.colors.invalidate();
      state.activeAlternativeId = revision.alternative_id;
      state.showDirections = false;
      state.boardActive = false;
      syncView();
      $("#board-panel").hidden = true;
      $("#board-tab").classList.remove("active");
      $("#board-tab").setAttribute("aria-selected", "false");
      $("#preview-empty").hidden = true;
      $("#canvas-actions").hidden = false;
      $("#canvas-meta").hidden = false;
      $("#preview-panel").hidden = false;
      $("#source-panel").hidden = true;
      $("#refine-section").hidden = false;
      fitField($("#refine-instruction"));
      $("#sandbox-note").hidden = false;
      $("#preview-error").hidden = true;
      drawRevisionReport(revision);
      renderSuggestions(revision);
      const alt = state.project && (state.project.alternatives || []).find((a) => a.id === revision.alternative_id);
      const revList = alt && Array.isArray(alt.revisions) ? alt.revisions : [];
      const revIdx = revList.findIndex((r) => r.id === revision.id);
      const vNum = revIdx >= 0 ? revList.length - revIdx : null;
      const vPrefix = vNum ? "v" + vNum + " · " : "";
      $("#revision-label").textContent = shortText(
        vPrefix + (revision.instruction ? revision.instruction : "Starting prototype"),
        76,
      );
      $("#revision-model").textContent = revision.model
        || (String(revision.instruction || "").startsWith("Colors:") ? "Color edit" : "Local edit");
      const rawHtml = revision.source_html || "";
      $("#source-code").textContent = rawHtml;
      $("#source-code").dataset.lit = "";
      const sizeEl = $("#source-size");
      if (sizeEl) {
        const kb = (new Blob([rawHtml]).size / 1024).toFixed(1);
        const lines = rawHtml ? rawHtml.split("\n").length : 0;
        sizeEl.textContent = kb + " KB · " + lines + " lines";
      }
      if (!$("#source-panel").hidden) highlightSource();
      clearTargets();
      if (state.setInspecting) state.setInspecting(false);
      $("#prototype-frame").src = revision.preview_url + "?v=" + encodeURIComponent(revision.created_at);
      $("#export-link").href = revision.export_url;
      state.review = null;
      $("#review-chip").hidden = true;
      loadReview(revision.id);
      switchView("preview");
      if (refreshHistory && state.projectId) {
        const refreshed = await api("/api/projects/" + encodeURIComponent(projectId));
        if (!isCurrent()) return;
        state.project = refreshed;
        showProject();
      }
      if (!isCurrent()) return;
      drawHistory();
      if (window.matchMedia("(max-width: 820px)").matches) {
        $("#prototype-title").scrollIntoView({ block: "start", behavior: "smooth" });
      }
    } catch (error) {
      if (isCurrent()) showToast(error.message);
    }
  }

  async function createProject(event) {
    event.preventDefault();
    const epoch = state.viewEpoch;
    const form = event.currentTarget;
    const errorBox = $("#create-error");
    errorBox.hidden = true;
    const file = $("#reference-image").files[0];
    const assetFiles = Array.from($("#initial-assets").files || []);
    let createdProject = null;
    let initialAssetUploadStarted = false;
    try {
      if (!state.settings.ready) {
        showToast("Configure a provider and model first, then generate directions.");
        await openSettings();
        return;
      }
      if (file && file.size > 10 * 1024 * 1024) throw new Error("The reference image is larger than 10 MB.");
      const brief = $("#project-brief").value.trim();
      if (!brief) throw new Error("Add a short creative brief first.");
      state.creatingProject = true;
      setActivity({
        key: "create-study:" + epoch,
        status: "submitting",
        title: "Saving this study",
        detail: file ? "Saving the brief and visual reference before directions start." : "Saving the brief before directions start.",
      }, epoch);
      setBusy(true, epoch);
      createdProject = await api("/api/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: $("#project-title").value.trim() || null,
          brief,
          reference_intent: $("#reference-intent").value,
        }),
      });
      if (file) {
        await api("/api/projects/" + encodeURIComponent(createdProject.id) + "/reference", {
          method: "PUT",
          headers: { "Content-Type": file.type },
          body: file,
        });
      }
      if (assetFiles.length) {
        initialAssetUploadStarted = true;
        setActivity({
          key: "create-assets:" + createdProject.id,
          status: "submitting",
          title: "Uploading study assets",
          detail: "Adding the selected files before requesting directions.",
        }, epoch);
        await uploadAssetFiles(createdProject.id, assetFiles, (message) => {
          setActivity({
            key: "create-assets:" + createdProject.id,
            status: "submitting",
            title: "Uploading study assets",
            detail: message,
          }, epoch);
        });
      }
      state.creatingProject = false;
      form.reset();
      $("#upload-name").textContent = "＋ Reference image";
      $("#initial-assets-name").textContent = "＋ Files";
      await openProject(createdProject.id);
      await requestDirections("");
    } catch (error) {
      state.creatingProject = false;
      if (createdProject) {
        await openProject(createdProject.id);
        setBanner("Study saved; its initial setup stopped: " + error.message, true, false);
        if (initialAssetUploadStarted) setAssetUploadStatus(error.message, true);
        showToast(error.message);
        await loadProjects().catch(() => {});
        return;
      }
      setBusy(false, epoch);
      setActivity({
        key: "create-failed:" + epoch,
        status: "failed",
        title: "Study was not created",
        detail: error.message,
      }, epoch);
      errorBox.textContent = error.message;
      errorBox.hidden = false;
      await loadProjects().catch(() => {});
    }
  }

  async function uploadProjectAssets(event) {
    event.preventDefault();
    if (!state.projectId || !state.project) return;
    if (state.busy || state.assetsUploading) {
      setAssetUploadStatus("Wait for the current operation to finish before adding assets.", true);
      return;
    }
    const input = $("#project-assets-input");
    const files = Array.from(input.files || []);
    if (!files.length) {
      setAssetUploadStatus("Choose one or more files first.", true);
      return;
    }
    const projectId = state.projectId;
    const epoch = state.viewEpoch;
    state.assetsUploading = true;
    setBusy(true, epoch);
    setAssetUploadStatus("Preparing to upload " + files.length + " file(s)…");
    try {
      await uploadAssetFiles(projectId, files, setAssetUploadStatus);
      await refreshProjectAssets(projectId, epoch);
      input.value = "";
      setAssetUploadStatus("Added " + files.length + " file(s) to this study.");
    } catch (error) {
      await refreshProjectAssets(projectId, epoch).catch(() => {});
      input.value = "";
      setAssetUploadStatus(error.message, true);
      showToast(error.message);
    } finally {
      state.assetsUploading = false;
      setBusy(false, state.viewEpoch);
    }
  }

  async function startRequest({ path, body = {}, slot, kind, alternativeId = null, method = "POST" }) {
    if (state.assetsUploading) {
      showToast("Wait for the asset upload to finish before starting an operation.");
      return;
    }
    if (state.busy) return;
    const projectId = state.projectId;
    const epoch = state.viewEpoch;
    const key = idempotencyKey(slot);
    const isDirections = kind === "directions";
    setActivity({
      key: "submission:" + projectId + ":" + hashText(slot),
      status: "submitting",
      title: isDirections ? "Submitting directions request" : kind === "skill" ? "Submitting skill request" : "Submitting prototype request",
      detail: "Saving the request before generation starts.",
    }, epoch);
    setBusy(true, epoch);
    setBanner("Saving this operation before it starts…", false, true, epoch);
    try {
      const payload = await api(path, {
        method,
        headers: { "Content-Type": "application/json", "Idempotency-Key": key },
        body: JSON.stringify(body),
      });
      const operation = {
        id: payload.operation_id,
        kind,
        alternativeId: alternativeId || payload.alternative_id || null,
        projectId,
        slot,
        epoch,
      };
      if (projectId) sessionStorage.setItem(operationStorageKey(projectId), JSON.stringify(operation));
      return await watchOperation(operation);
    } catch (error) {
      setBusy(false, epoch);
      setActivity({
        key: "request-failed:" + projectId + ":" + hashText(slot),
        status: "failed",
        title: "Request not started",
        detail: error.message,
      }, epoch);
      setBanner(error.message, true, false, epoch);
      if (epoch === state.viewEpoch && projectId === state.projectId) showToast(error.message);
      return null;
    }
  }

  function hashText(value) {
    let hash = 2166136261;
    for (const character of String(value)) {
      hash ^= character.codePointAt(0);
      hash = Math.imul(hash, 16777619);
    }
    return (hash >>> 0).toString(36);
  }

  async function requestDirections(steer = "") {
    if (!state.projectId) return null;
    const slot = state.projectId + ":directions:" + hashText(steer);
    return startRequest({
      path: "/api/projects/" + encodeURIComponent(state.projectId) + "/directions",
      body: { steer },
      slot,
      kind: "directions",
    });
  }

  function paletteButtons(strip, direction, operationId) {
    const key = operationId + ":" + direction.id;
    const colors = (state.cardPalettes[key] || direction.palette).map((item) => ({ name: item.name, hex: item.hex }));
    strip.setAttribute("role", "group");
    strip.setAttribute("aria-label", "Palette. Click a color to change it before you build.");
    strip.classList.toggle("is-edited", Boolean(state.cardPalettes[key]));
    colors.forEach((color, index) => {
      const chip = document.createElement("button");
      chip.type = "button";
      const label = () => {
        chip.style.backgroundColor = color.hex;
        chip.title = color.name + " " + color.hex + " · click to change";
        chip.setAttribute("aria-label", "Change " + color.name + ", now " + color.hex);
      };
      label();
      chip.addEventListener("click", (event) => {
        event.stopPropagation();
        StudioPicker.open({
          anchor: chip,
          value: color.hex,
          label: color.name,
          swatches: colors.filter((_, other) => other !== index).map((item) => ({ label: item.name, value: item.hex })),
          onInput: (value) => { chip.style.backgroundColor = value; },
          onCommit: (value) => {
            color.hex = value.slice(0, 7);
            state.cardPalettes[key] = colors.map((item) => ({ name: item.name, hex: item.hex }));
            strip.classList.add("is-edited");
            label();
          },
          onCancel: label,
        });
      });
      strip.append(chip);
    });
  }

  async function chooseDirection(operationId, directionId) {
    if (!operationId || !state.projectId) return;
    const palette = state.cardPalettes[operationId + ":" + directionId] || null;
    const slot = state.projectId + ":select:" + operationId + ":" + directionId + (palette ? ":" + hashText(JSON.stringify(palette)) : "");
    await startRequest({
      path: "/api/projects/" + encodeURIComponent(state.projectId) + "/alternatives",
      body: {
        direction_operation_id: operationId,
        direction_id: directionId,
        additional_instruction: "",
        ...(palette ? { palette } : {}),
      },
      slot,
      kind: "prototype",
    });
  }

  async function retryAlternative(alternativeId) {
    const slot = state.projectId + ":retry:" + alternativeId;
    await startRequest({
      path: "/api/alternatives/" + encodeURIComponent(alternativeId) + "/generate",
      body: {},
      slot,
      kind: "prototype",
      alternativeId,
    });
  }

  function detachWatchers() {
    for (const watcher of state.watchers.values()) {
      watcher.cancelled = true;
      if (watcher.controller) watcher.controller.abort();
    }
    state.watchers.clear();
    resetBuildView();
    state.directionsStream = null;
  }

  async function watchOperation(operationInfo) {
    const { id: operationId, kind, slot, projectId, epoch } = operationInfo;
    const existing = state.watchers.get(operationId);
    if (existing) return existing.promise;
    const watcher = { cancelled: false, controller: null, promise: null };
    const isCurrent = () => !watcher.cancelled
      && epoch === state.viewEpoch
      && projectId === state.projectId;
    watcher.promise = (async () => {
      if (!isCurrent()) return null;
      const operationKey = "operation:" + projectId + ":" + operationId;
      if (!state.activity || state.activity.key !== operationKey) {
        setActivity({
          key: operationKey,
          status: "opening",
          title: "Checking saved operation",
          detail: "Reading its persisted status.",
        }, epoch);
      }
      setBusy(true, epoch);
      setBanner("Working on your " + (kind === "directions" ? "directions" : kind === "skill" ? "skill" : kind === "theme" ? "colors" : "prototype") + "…", false, true, epoch);
      let latestOperation = null;
      for (;;) {
        try {
          watcher.controller = new AbortController();
          const operation = await api("/api/operations/" + encodeURIComponent(operationId), { signal: watcher.controller.signal });
          watcher.controller = null;
          if (!isCurrent()) return null;
          latestOperation = operation;
          setOperationActivity(operation, projectId, epoch);
          if (["queued", "running"].includes(operation.status)) {
            setBanner(operation.status === "queued" ? "Waiting for the studio to begin…" : "Working on your " + (kind === "directions" ? "directions" : kind === "skill" ? "skill" : kind === "theme" ? "colors" : "prototype") + "…", false, true, epoch);
            await delay(900);
            if (!isCurrent()) return null;
            continue;
          }
          const stored = readActiveOperation(projectId);
          if (stored && stored.id === operationId) sessionStorage.removeItem(operationStorageKey(projectId));
          const legacy = readActiveOperationLegacy();
          if (legacy && legacy.id === operationId) sessionStorage.removeItem("studio-active-operation");
          clearIdempotencyKey(slot);
          setBusy(false, epoch);
          if (operation.status !== "succeeded") {
            setBanner(
              operation.error || "This operation stopped before a result was saved.", true, false, epoch,
              operation.has_partial ? "/api/operations/" + encodeURIComponent(operationId) + "/partial" : null,
            );
            await reloadProjectAfterOperation(projectId, epoch);
            return operation;
          }
          setBanner(kind === "directions" ? "Three directions are saved. Choose one to make it runnable."
            : kind === "skill" ? "The skill is saved with this version." : "A new version is saved in exploration history.", false, false, epoch);
          if (kind === "skill" && operation.result && operation.result.skill_id) {
            openSkill(operation.result.skill_id);
            return operation;
          }
          await reloadProjectAfterOperation(projectId, epoch);
          if (!isCurrent()) return operation;
          if (kind !== "directions" && operation.result && operation.result.revision_id) {
            await openRevision(operation.result.revision_id, false, { projectId, epoch });
          }
          if (isCurrent()) await loadProjects();
          return operation;
        } catch (error) {
          watcher.controller = null;
          if (!isCurrent() || error.name === "AbortError") return null;
          if (latestOperation && !["queued", "running"].includes(latestOperation.status)) {
            setOperationActivity(latestOperation, projectId, epoch);
            setBanner("Saved operation; reconnecting to this study… " + error.message, true, true, epoch);
          } else {
            setActivity({
              key: operationKey,
              status: "reconnecting",
              title: "Reconnecting to saved operation",
              detail: error.message,
              createdAt: latestOperation && latestOperation.created_at,
            }, epoch);
            setBanner("Reconnecting to the saved operation… " + error.message, true, true, epoch);
          }
          await delay(1500);
        }
      }
    })().finally(() => {
      if (state.watchers.get(operationId) === watcher) state.watchers.delete(operationId);
    });
    state.watchers.set(operationId, watcher);
    return watcher.promise;
  }

  async function reloadProjectAfterOperation(projectId, epoch) {
    if (epoch !== state.viewEpoch || projectId !== state.projectId) return;
    const project = await api("/api/projects/" + encodeURIComponent(projectId));
    if (epoch !== state.viewEpoch || projectId !== state.projectId) return;
    state.project = project;
    showProject();
  }

  function renderSuggestions(revision) {
    const box = $("#next-steps");
    const list = $("#next-steps-list");
    const status = $("#next-steps-status");
    const retry = $("#next-steps-retry");
    const token = ++state.suggestToken;
    list.replaceChildren();
    status.replaceChildren();
    status.hidden = true;
    retry.hidden = true;
    box.hidden = false;
    if (revision.suggestions_status === "pending") {
      const spinner = document.createElement("span");
      spinner.className = "spinner";
      spinner.setAttribute("aria-hidden", "true");
      const text = document.createElement("span");
      text.textContent = "Thinking of three next steps…";
      status.append(spinner, text);
      status.hidden = false;
      watchSuggestions(revision.id, token);
      return;
    }
    if (revision.suggestions_status === "ready" && revision.suggestions.length === 3) {
      list.replaceChildren(...revision.suggestions.map((suggestion) => {
        const item = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        button.className = "next-step";
        button.disabled = state.busy;
        const kind = document.createElement("span");
        kind.className = "next-step-kind";
        kind.textContent = suggestion.kind;
        const title = document.createElement("b");
        title.textContent = suggestion.title;
        const change = document.createElement("span");
        change.textContent = suggestion.change;
        button.append(kind, title, change);
        button.addEventListener("click", () => chooseSuggestion(suggestion));
        item.append(button);
        return item;
      }));
      return;
    }
    if (revision.suggestions_error) {
      status.textContent = "Next steps could not be made: " + revision.suggestions_error;
      status.hidden = false;
    }
    retry.hidden = false;
  }

  async function watchSuggestions(revisionId, token) {
    for (;;) {
      await delay(2000);
      if (token !== state.suggestToken) return;
      try {
        const revision = await api("/api/revisions/" + encodeURIComponent(revisionId));
        if (token !== state.suggestToken) return;
        if (revision.suggestions_status !== "pending") {
          state.revision = revision;
          renderSuggestions(revision);
          return;
        }
      } catch {
        // The studio may be restarting. The next poll tries again.
      }
    }
  }

  async function requestSuggestions() {
    if (!state.activeRevisionId) return;
    const revisionId = state.activeRevisionId;
    try {
      await api("/api/revisions/" + encodeURIComponent(revisionId) + "/suggestions", { method: "POST" });
      if (revisionId === state.activeRevisionId) renderSuggestions({ id: revisionId, suggestions_status: "pending", suggestions: [] });
    } catch (error) {
      showToast(error.message);
    }
  }

  function chooseSuggestion(suggestion) {
    if (state.busy) return;
    clearTargets();
    setField($("#refine-instruction"), suggestion.change);
    $("#refine-form").requestSubmit();
  }

  async function submitRefinement(event) {
    event.preventDefault();
    if (!state.activeRevisionId) return;
    const instruction = $("#refine-instruction").value.trim();
    if (!instruction) return;
    state.refineInstruction = instruction;
    const projectId = state.projectId;
    const epoch = state.viewEpoch;
    const targets = state.targets.map((item) => ({ ...item }));
    const slot = projectId + ":refine:" + state.activeRevisionId + ":"
      + hashText(instruction + targets.map((item) => item.path).join("|"));
    const result = await startRequest({
      path: "/api/revisions/" + encodeURIComponent(state.activeRevisionId) + "/refine",
      body: { instruction, targets, screenshot: $("#refine-screenshot").checked && !$("#refine-screenshot").disabled },
      slot,
      kind: "refine",
    });
    if (result && result.status === "succeeded" && epoch === state.viewEpoch && projectId === state.projectId
        && $("#refine-instruction").value.trim() === instruction) {
      setField($("#refine-instruction"), "");
      clearTargets();
    }
  }

  function showWelcome() {
    if (state.assetsUploading || state.creatingProject) {
      showToast("Wait for this setup to finish before changing studies.");
      return;
    }
    setFocus(false);
    detachWatchers();
    const epoch = ++state.viewEpoch;
    setActivity(null, epoch);
    setBusy(false, epoch);
    setBanner("", false, false, epoch);
    state.project = null;
    state.projectId = null;
    state.activeRevisionId = null;
    state.revision = null;
    state.activeAlternativeId = null;
    state.showDirections = false;
    try { localStorage.removeItem("studio-project-id"); } catch { /* ignore */ }
    syncView();
    $("#welcome-view").hidden = false;
    $("#project-view").hidden = true;
    drawHistory();
    loadProjects().catch(() => {});
    $("#project-brief").focus();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function presetById(id) {
    return (state.settings.presets || []).find((preset) => preset.id === id);
  }

  function selectedModel() {
    return $("#provider-model").value.trim();
  }

  function fillModelList() {
    const preset = presetById($("#provider-preset").value);
    const suggested = preset ? preset.models : [];
    const byId = new Map(state.providerModels.map((model) => [model.id, model]));
    const rest = state.providerModels
      .filter((model) => !suggested.includes(model.id))
      .map((model) => ({
        value: model.id,
        label: model.name || model.id,
        group: model.id.includes("/") ? model.id.split("/")[0] : "Models",
        vision: Boolean(model.vision),
      }))
      .sort((a, b) => a.group.localeCompare(b.group) || a.label.localeCompare(b.label));
    state.modelItems = [
      ...suggested.map((id) => {
        const meta = byId.get(id);
        return { value: id, label: (meta && meta.name) || id, group: "Suggested", vision: Boolean(meta && meta.vision) };
      }),
      ...rest,
    ];
    state.combos.forEach((combo) => combo.refresh());
  }

  function setupCombo(input) {
    const box = input.closest(".combo");
    const list = box.querySelector(".combo-list");
    const LIMIT = 200;
    let shown = [];
    let active = -1;
    let typed = false;

    function render() {
      const terms = typed ? input.value.trim().toLowerCase().split(/\s+/).filter(Boolean) : [];
      const all = state.modelItems;
      const matches = all.filter((item) => {
        const text = (item.value + " " + item.label).toLowerCase();
        return terms.every((term) => text.includes(term));
      });
      shown = matches.slice(0, LIMIT);
      const rows = [];
      let group = null;
      shown.forEach((item, index) => {
        if (item.group !== group) {
          group = item.group;
          const head = document.createElement("li");
          head.className = "combo-group";
          head.setAttribute("role", "presentation");
          head.textContent = group;
          rows.push(head);
        }
        const option = document.createElement("li");
        option.id = list.id + "-" + index;
        option.className = "combo-option";
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", String(index === active));
        option.dataset.index = String(index);
        option.classList.toggle("is-current", item.value === input.value.trim());
        const name = document.createElement("b");
        name.textContent = item.label;
        if (item.vision) {
          const badge = document.createElement("span");
          badge.className = "combo-vision";
          badge.textContent = "vision";
          name.append(badge);
        }
        option.append(name);
        if (item.label !== item.value) {
          const id = document.createElement("small");
          id.textContent = item.value;
          option.append(id);
        }
        rows.push(option);
      });
      const note = document.createElement("li");
      note.className = "combo-note";
      note.setAttribute("role", "presentation");
      const value = input.value.trim();
      if (!all.length) note.textContent = "No list from this provider. Type a model ID.";
      else if (!matches.length) note.textContent = "No match. Press Enter to use \u201c" + value + "\u201d.";
      else if (matches.length > LIMIT) note.textContent = (matches.length - LIMIT) + " more. Keep typing to narrow the list.";
      else note.textContent = matches.length + (matches.length === 1 ? " model" : " models");
      rows.push(note);
      list.replaceChildren(...rows);
    }

    function setActive(index) {
      active = index;
      for (const option of list.querySelectorAll(".combo-option")) {
        option.setAttribute("aria-selected", String(Number(option.dataset.index) === index));
      }
      const current = list.querySelector("#" + CSS.escape(list.id + "-" + index));
      if (current) {
        input.setAttribute("aria-activedescendant", current.id);
        current.scrollIntoView({ block: "nearest" });
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }

    function place() {
      const dialog = box.closest("dialog");
      if (!dialog || matchMedia("(max-width: 560px)").matches) return box.classList.remove("is-up");
      const field = input.getBoundingClientRect();
      const frame = dialog.getBoundingClientRect();
      const below = frame.bottom - field.bottom;
      box.classList.toggle("is-up", below < 260 && field.top - frame.top > below);
    }

    function open(fromTyping) {
      typed = fromTyping;
      active = -1;
      render();
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      place();
      const current = fromTyping ? 0 : shown.findIndex((item) => item.value === input.value.trim());
      if (current >= 0 && shown.length) setActive(current);
    }

    function close() {
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
      active = -1;
    }

    function choose(index) {
      const item = shown[index];
      if (!item) return;
      input.value = item.value;
      close();
      input.dispatchEvent(new Event("change", { bubbles: true }));
    }

    input.addEventListener("input", () => open(true));
    input.addEventListener("click", () => (list.hidden ? open(false) : close()));
    input.addEventListener("blur", close);
    input.addEventListener("keydown", (event) => {
      const isOpen = !list.hidden;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (!isOpen) return open(false);
        if (!shown.length) return;
        const step = event.key === "ArrowDown" ? 1 : -1;
        setActive(Math.min(shown.length - 1, Math.max(0, active + step)));
      } else if (event.key === "Enter" && isOpen) {
        event.preventDefault();
        if (active >= 0) choose(active);
        else close();
      } else if (event.key === "Escape" && isOpen) {
        event.preventDefault();
        event.stopPropagation();
        close();
      }
    });
    list.addEventListener("mousedown", (event) => event.preventDefault());
    list.addEventListener("click", (event) => {
      const option = event.target.closest(".combo-option");
      if (option) choose(Number(option.dataset.index));
    });
    box.querySelector(".combo-toggle").addEventListener("click", () => {
      if (list.hidden) {
        input.focus();
        open(false);
      } else {
        close();
      }
    });
    return {
      refresh() { if (!list.hidden) render(); },
      close,
      isOpen() { return !list.hidden; },
    };
  }

  async function loadProviderModels(forceRefresh = false) {
    const url = $("#provider-url").value.trim();
    const hint = $("#provider-model-hint");
    const urlHint = $("#provider-url-hint");
    const refreshBtn = $("#refresh-models");
    state.providerModels = [];
    fillModelList();
    urlHint.hidden = true;
    hint.textContent = url ? "Loading this provider's models…" : "";
    if (!url) return;
    if (refreshBtn) refreshBtn.disabled = true;
    let result;
    try {
      const key = $("#provider-key").value.trim();
      result = await api("/api/provider-models", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider_url: url,
          api_key: key || null,
          refresh: Boolean(forceRefresh),
        }),
      });
    } catch (error) {
      result = { models: [], error: error.message };
    } finally {
      if (refreshBtn) refreshBtn.disabled = false;
    }
    if ($("#provider-url").value.trim() !== url) return;
    if (result.normalized_url && result.normalized_url !== url) {
      urlHint.textContent = "Will connect to " + result.normalized_url;
      urlHint.hidden = false;
    }
    state.providerModels = result.models || [];
    fillModelList();
    hint.textContent = state.providerModels.length
      ? state.providerModels.length + " models from this provider. Type to search."
      : result.error || result.detail || "The provider's model list is unavailable. Type a model ID.";
  }

  function syncTokenPresets() {
    const current = Number.parseInt($("#code-max-tokens").value, 10);
    document.querySelectorAll(".token-preset").forEach((button) => {
      button.classList.toggle("is-active", Number(button.dataset.tokens) === current);
    });
  }

  async function loadHealthStatus() {
    const note = $("#settings-browser-status");
    if (!note) return;
    try {
      state.health = await api("/api/health");
      if (state.health.browser_checks_available) {
        note.textContent = "Headless browser checks and screenshots are ready on this machine.";
      } else {
        note.textContent = "Headless browser checks unavailable. Install Playwright Chromium to enable automatic repair and visual reviews.";
      }
      note.hidden = false;
    } catch {
      note.hidden = true;
    }
  }

  function selectPreset() {
    const preset = presetById($("#provider-preset").value);
    if (preset && preset.url) $("#provider-url").value = preset.url;
    if (preset && preset.models.length && !preset.models.includes(selectedModel())) {
      $("#provider-model").value = preset.models[0];
    }
    $("#settings-test-result").hidden = true;
    loadProviderModels(false);
  }

  function fillSettingsForm() {
    const presets = state.settings.presets || [];
    $("#provider-preset").replaceChildren(...presets.map((preset) => new Option(preset.label, preset.id)));
    const savedUrl = state.settings.provider_url || "";
    const match = presets.find((preset) => preset.url && preset.url === savedUrl);
    if (!savedUrl && presets.length) {
      const starter = presets.find((preset) => preset.id === "openrouter") || presets.find((preset) => preset.url) || presets[0];
      $("#provider-preset").value = starter.id;
      $("#provider-url").value = starter.url || "";
      $("#provider-model").value = state.settings.model || (starter.models && starter.models[0]) || "";
    } else {
      $("#provider-preset").value = match ? match.id : "custom";
      $("#provider-url").value = savedUrl;
      $("#provider-model").value = state.settings.model || "";
    }
    fillModelList();
    $("#code-max-tokens").value = state.settings.code_max_tokens || 12000;
    syncTokenPresets();
    $("#request-timeout").value = state.settings.request_timeout || 180;
    $("#reasoning-effort").value = state.settings.reasoning_effort || "";
    const keyInput = $("#provider-key");
    keyInput.value = "";
    keyInput.type = "password";
    keyInput.placeholder = state.settings.key_configured ? "Leave blank to keep the saved key" : "Paste your API key";
    const keyToggle = $("#toggle-key-visibility");
    if (keyToggle) {
      keyToggle.textContent = "Show";
      keyToggle.setAttribute("aria-pressed", "false");
      keyToggle.setAttribute("aria-label", "Show API key");
    }
    $("#key-state").textContent = state.settings.key_configured ? "Saved on this machine" : "Not configured";
    $("#vision-supported").checked = Boolean(state.settings.vision_supported);
    $("#auto-repair").checked = state.settings.auto_repair !== false;
    $("#review-enabled").checked = state.settings.review_enabled !== false;
    $("#auto-improve").checked = Boolean(state.settings.auto_improve);
    $("#review-model").value = state.settings.review_model || "";
    $("#settings-warning").textContent = state.settings.configuration_error || "";
    $("#settings-error").hidden = true;
    $("#settings-test-result").hidden = true;
    $("#provider-url-hint").hidden = true;
    $("#clear-key-button").disabled = !state.settings.key_configured;
    state.clearKeyNext = false;
  }

  async function openSettings() {
    await loadSettings();
    fillSettingsForm();
    $("#settings-dialog").showModal();
    loadProviderModels(false);
    loadHealthStatus();
  }

  async function testSettingsConnection() {
    const button = $("#test-settings-button");
    const box = $("#settings-test-result");
    const url = $("#provider-url").value.trim();
    const model = selectedModel();
    if (!url || !model) {
      box.textContent = "Enter both an endpoint URL and a model ID before testing.";
      box.classList.add("is-error");
      box.hidden = false;
      return;
    }
    button.disabled = true;
    button.textContent = "Testing…";
    box.classList.remove("is-error");
    box.textContent = "Sending a minimal probe to " + model + "…";
    box.hidden = false;
    try {
      const body = {
        provider_url: url,
        model,
        clear_api_key: state.clearKeyNext,
        request_timeout: Math.min(60, Number.parseInt($("#request-timeout").value, 10) || 30),
      };
      const key = $("#provider-key").value;
      if (key) body.api_key = key;
      const result = await api("/api/settings/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (result.ok) {
        box.classList.remove("is-error");
        box.textContent = "Connected to " + result.model + " in " + result.latency_ms + "ms.";
      } else {
        box.classList.add("is-error");
        box.textContent = result.error || "Connection test failed.";
      }
    } catch (error) {
      box.classList.add("is-error");
      box.textContent = error.message;
    } finally {
      button.disabled = false;
      button.textContent = "Test connection";
    }
  }

  async function saveSettings(event) {
    event.preventDefault();
    const body = {
      provider_url: $("#provider-url").value.trim(),
      model: selectedModel(),
      code_max_tokens: Number.parseInt($("#code-max-tokens").value, 10),
      request_timeout: Number.parseInt($("#request-timeout").value, 10),
      reasoning_effort: $("#reasoning-effort").value,
      vision_supported: $("#vision-supported").checked,
      auto_repair: $("#auto-repair").checked,
      review_enabled: $("#review-enabled").checked,
      auto_improve: $("#auto-improve").checked,
      review_model: $("#review-model").value.trim(),
      clear_api_key: state.clearKeyNext,
    };
    const key = $("#provider-key").value;
    if (key) body.api_key = key;
    try {
      state.settings = await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      fillSettingsForm();
      modeBadge();
      $("#settings-dialog").close();
      showToast("Provider settings saved on this machine.");
      if (state.project) showProject();
    } catch (error) {
      $("#settings-error").textContent = error.message;
      $("#settings-error").hidden = false;
    }
  }

  function highlightSource() {
    const code = $("#source-code");
    if (code.dataset.lit === "1" || !window.Prism) return;
    code.innerHTML = window.Prism.highlight(code.textContent, window.Prism.languages.markup, "markup");
    code.dataset.lit = "1";
  }

  function switchView(view) {
    for (const name of ["preview", "source", "board"]) {
      $("#" + name + "-panel").hidden = name !== view;
      $("#" + name + "-tab").classList.toggle("active", name === view);
      $("#" + name + "-tab").setAttribute("aria-selected", String(name === view));
    }
    const isPreview = view === "preview";
    $("#viewport-controls").hidden = !isPreview;
    $("#zoom-controls").hidden = !isPreview;
    $("#inspect-toggle").hidden = !isPreview;
    if (!isPreview && state.setInspecting) state.setInspecting(false);
    if (isPreview && state.refitPreview) requestAnimationFrame(() => state.refitPreview());
    if (view === "source") highlightSource();
    if (view === "board" && state.revision) {
      state.board.showSaved(boardMeta(state.revision.alternative_id), state.revision.source_html);
      requestAnimationFrame(() => state.board.refit());
    }
  }

  function bindEvents() {
    $("#create-project-form").addEventListener("submit", createProject);
    $("#new-project-button").addEventListener("click", showWelcome);
    $(".wordmark").addEventListener("click", (event) => {
      event.preventDefault();
      showWelcome();
    });
    $("#project-search").addEventListener("input", (event) => {
      renderProjectNav(event.target.value);
    });
    $("#explore-form").addEventListener("submit", (event) => {
      event.preventDefault();
      const steer = $("#direction-steer").value.trim();
      const projectId = state.projectId;
      const epoch = state.viewEpoch;
      requestDirections(steer).then((result) => {
        if (result && result.status === "succeeded" && epoch === state.viewEpoch && projectId === state.projectId
            && $("#direction-steer").value.trim() === steer) {
          setField($("#direction-steer"), "");
        }
      });
    });
    $("#first-explore").addEventListener("click", () => requestDirections(""));
    $("#refine-form").addEventListener("submit", submitRefinement);
    $("#next-steps-retry").addEventListener("click", requestSuggestions);
    $("#open-settings").addEventListener("click", openSettings);
    $("#settings-form").addEventListener("submit", saveSettings);
    $("#provider-preset").addEventListener("change", selectPreset);
    $("#provider-url").addEventListener("change", () => loadProviderModels(false));
    $("#provider-key").addEventListener("change", () => {
      if ($("#provider-url").value.trim() && $("#provider-key").value.trim() && !state.providerModels.length) {
        loadProviderModels(true);
      }
    });
    $("#refresh-models").addEventListener("click", () => loadProviderModels(true));
    $("#toggle-key-visibility").addEventListener("click", () => {
      const input = $("#provider-key");
      const button = $("#toggle-key-visibility");
      const showing = input.type === "text";
      input.type = showing ? "password" : "text";
      button.textContent = showing ? "Show" : "Hide";
      button.setAttribute("aria-pressed", String(!showing));
      button.setAttribute("aria-label", showing ? "Show API key" : "Hide API key");
    });
    document.querySelectorAll(".token-preset").forEach((button) => {
      button.addEventListener("click", () => {
        $("#code-max-tokens").value = button.dataset.tokens;
        syncTokenPresets();
      });
    });
    $("#code-max-tokens").addEventListener("input", syncTokenPresets);
    $("#test-settings-button").addEventListener("click", testSettingsConnection);
    state.combos = [setupCombo($("#provider-model")), setupCombo($("#review-model"))];
    $("#settings-dialog").addEventListener("cancel", (event) => {
      if (state.combos.some((combo) => combo.isOpen())) {
        event.preventDefault();
        state.combos.forEach((combo) => combo.close());
      }
    });
    $("#clear-key-button").addEventListener("click", () => {
      if (!state.settings.key_configured) return;
      state.clearKeyNext = true;
      $("#provider-key").value = "";
      $("#key-state").textContent = "Will be cleared when saved";
      $("#settings-warning").textContent = "Save settings to clear the stored key.";
    });
    $("#back-to-directions").addEventListener("click", () => {
      state.showDirections = true;
      syncView();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
    $("#back-to-canvas").addEventListener("click", () => {
      state.showDirections = false;
      if (state.boardActive && !state.build && state.activeRevisionId) {
        openRevision(state.activeRevisionId, false);
        return;
      }
      syncView();
    });
    const detailsDialog = $("#details-dialog");
    const openDetails = () => {
      populateDetailsDialog();
      detailsDialog.showModal();
    };
    $("#open-details").addEventListener("click", openDetails);
    $("#open-files").addEventListener("click", openDetails);
    bindBackdropClose(detailsDialog);
    $("#study-edit-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!state.projectId) return;
      const errBox = $("#details-error");
      errBox.hidden = true;
      const title = $("#details-project-title").value.trim();
      const brief = $("#details-project-brief").value.trim();
      if (!title || !brief) {
        errBox.textContent = "Enter both a title and a brief.";
        errBox.hidden = false;
        return;
      }
      try {
        const updated = await api("/api/projects/" + encodeURIComponent(state.projectId), {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title, brief }),
        });
        state.project = updated;
        showProject();
        populateDetailsDialog();
        loadProjects().catch(() => {});
        showToast("Study details saved.");
      } catch (error) {
        errBox.textContent = error.message;
        errBox.hidden = false;
      }
    });
    let deleteTimer = null;
    $("#delete-project-button").addEventListener("click", async () => {
      if (!state.projectId) return;
      const button = $("#delete-project-button");
      if (!state.deleteArmed) {
        state.deleteArmed = true;
        button.textContent = "Click again to delete";
        clearTimeout(deleteTimer);
        deleteTimer = setTimeout(() => {
          state.deleteArmed = false;
          button.textContent = "Delete study";
        }, 5000);
        return;
      }
      clearTimeout(deleteTimer);
      state.deleteArmed = false;
      button.textContent = "Delete study";
      try {
        await api("/api/projects/" + encodeURIComponent(state.projectId), { method: "DELETE" });
        detailsDialog.close();
        showWelcome();
        showToast("Study deleted.");
      } catch (error) {
        showToast(error.message);
      }
    });
    $("#activity-cancel").addEventListener("click", async () => {
      const opId = state.activeOperationId;
      if (!opId) return;
      const projectId = state.projectId;
      const epoch = state.viewEpoch;
      try {
        await api("/api/operations/" + encodeURIComponent(opId) + "/cancel", { method: "POST" });
        detachWatchers();
        if (projectId) sessionStorage.removeItem(operationStorageKey(projectId));
        setBusy(false, epoch);
        setActivity(null, epoch);
        setBanner("Stopped the running operation.", false, false, epoch);
        if (projectId) await reloadProjectAfterOperation(projectId, epoch);
        showToast("Operation stopped.");
      } catch (error) {
        showToast(error.message);
      }
    });
    $("#setup-open-settings").addEventListener("click", openSettings);
    $("#fullscreen-button").addEventListener("click", () => {
      const shell = $("#preview-shell");
      if (document.fullscreenElement) document.exitFullscreen();
      else if (shell.requestFullscreen) shell.requestFullscreen().catch((error) => showToast(error.message));
    });
    $("#preview-tab").addEventListener("click", () => switchView("preview"));
    $("#source-tab").addEventListener("click", () => switchView("source"));
    $("#board-tab").addEventListener("click", () => switchView("board"));
    $("#source-copy").addEventListener("click", async () => {
      const html = (state.revision && state.revision.source_html) || $("#source-code").textContent || "";
      if (!html) return;
      const button = $("#source-copy");
      try {
        await navigator.clipboard.writeText(html);
        button.textContent = "Copied!";
        setTimeout(() => { button.textContent = "Copy HTML"; }, 1800);
      } catch {
        showToast("Could not copy HTML to clipboard.");
      }
    });
    $("#source-wrap").addEventListener("click", () => {
      const panel = $("#source-panel");
      const button = $("#source-wrap");
      const wrapped = panel.classList.toggle("no-wrap");
      button.setAttribute("aria-pressed", String(!wrapped));
    });
    $("#active-project-brief").addEventListener("click", () => {
      const el = $("#active-project-brief");
      const opened = el.classList.toggle("is-open");
      el.title = opened ? "Click to collapse" : "Click to read the full brief";
    });
    $("#reference-image").addEventListener("change", () => {
      const file = $("#reference-image").files[0];
      $("#upload-name").textContent = file ? file.name : "＋ Reference image";
    });
    $("#initial-assets").addEventListener("change", () => {
      const files = Array.from($("#initial-assets").files || []);
      $("#initial-assets-name").textContent = files.length === 0 ? "＋ Files"
        : files.length === 1 ? files[0].name : files.length + " files selected";
    });
    $("#asset-upload-form").addEventListener("submit", uploadProjectAssets);
    window.addEventListener("message", (event) => {
      const frame = $("#prototype-frame");
      if (event.source !== frame.contentWindow || event.origin !== "null") return;
      const data = event.data || {};
      if (data.type === "possibility-studio-pick") addTarget(data);
      if (data.type === "possibility-studio-inspect-toggle") $("#inspect-toggle").click();
      if (data.type === "possibility-studio-inspect-exit" && $("#inspect-toggle").getAttribute("aria-pressed") === "true") {
        $("#inspect-toggle").click();
      }
      if (data.type === "possibility-studio-escape") {
        if ($("#inspect-toggle").getAttribute("aria-pressed") === "true") {
          $("#inspect-toggle").click();
        } else if (document.body.classList.contains("focus-mode")) {
          setFocus(false);
        }
      }
      if (data.type === "possibility-studio-focus-toggle" && document.body.dataset.view === "shape") {
        setFocus(!document.body.classList.contains("focus-mode"));
      }
      if (event.data && event.data.type === "possibility-studio-preview-error") {
        const message = typeof event.data.message === "string" ? event.data.message : "Runtime error";
        $("#preview-error").textContent = "Observed preview runtime error: " + message;
        $("#preview-error").hidden = false;
      }
    });
    bindBackdropClose($("#settings-dialog"));
  }

  const MAX_TARGETS = 5;

  function renderTargets() {
    const list = $("#target-list");
    list.replaceChildren(...state.targets.map((target, index) => {
      const chip = document.createElement("li");
      chip.className = "target-chip";
      const label = document.createElement("span");
      label.textContent = (target.name || target.tag) + (target.text ? ": " + shortText(target.text, 30) : "");
      label.title = target.path;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "×";
      remove.setAttribute("aria-label", "Remove " + (target.name || target.tag));
      remove.addEventListener("click", () => {
        state.targets.splice(index, 1);
        renderTargets();
      });
      chip.append(label, remove);
      return chip;
    }));
    list.hidden = state.targets.length === 0;
    const focusBadge = $("#focus-target-badge");
    if (focusBadge) {
      focusBadge.textContent = state.targets.length === 1 ? "1 part picked" : state.targets.length + " parts picked";
      focusBadge.hidden = state.targets.length === 0;
    }
  }

  function clearTargets() {
    state.targets = [];
    renderTargets();
  }

  function addTarget(pick) {
    if (typeof pick.path !== "string" || !pick.path) return;
    if (state.targets.some((item) => item.path === pick.path)) return;
    if (state.targets.length >= MAX_TARGETS) {
      showToast("Pick up to " + MAX_TARGETS + " parts. Remove one to add another.");
      return;
    }
    state.targets.push({
      name: String(pick.name || "").slice(0, 100),
      tag: String(pick.tag || "").slice(0, 30),
      path: pick.path.slice(0, 300),
      text: String(pick.text || "").slice(0, 120),
    });
    renderTargets();
    if (document.body.classList.contains("focus-mode")) {
      $("#focus-instruction").focus();
    } else {
      if (state.panel) state.panel.show("edit");
      $("#refine-instruction").focus();
    }
  }

  const ZOOM_STEPS = [0.25, 0.33, 0.5, 0.67, 0.75, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2];
  const VIEWPORTS = { fill: null, desktop: [1280, 800], tablet: [768, 1024], phone: [390, 844] };

  function syncRefineEye() {
    const box = $("#refine-screenshot");
    const vision = Boolean(state.settings.vision_supported);
    box.disabled = !vision;
    box.checked = vision && readPref("studio-refine-screenshot") !== "off";
    $("#refine-eye-note").textContent = vision
      ? "A screenshot of the current version, plus close-ups of parts you picked, goes with the edit."
      : "Turn on image input in Provider settings to send screenshots.";
  }

  function setupZoom() {
    const panel = $("#preview-panel");
    const scroller = $("#preview-zoom");
    const wrap = $("#preview-frame-wrap");
    const frame = $("#prototype-frame");
    const badge = $("#canvas-viewport-badge");
    const flipButton = $("#viewport-flip");
    const savedZoom = Number(readPref("studio-preview-zoom"));
    let zoom = ZOOM_STEPS.includes(savedZoom) ? savedZoom : 1;
    let autoFit = false;
    let baseFillW = 0;
    let baseFillH = 0;

    const computeFit = (w, h) => {
      const availW = Math.max(200, (panel.clientWidth || scroller.clientWidth || window.innerWidth) - 44);
      const availH = Math.max(200, (panel.clientHeight || scroller.clientHeight || window.innerHeight) - 44);
      return Math.max(0.25, Math.min(1, Math.floor(Math.min(availW / w, availH / h) * 100) / 100));
    };

    const apply = () => {
      const mode = state.viewportMode;
      const preset = VIEWPORTS[mode];
      document.querySelectorAll("#viewport-controls [data-vp]").forEach((button) => {
        const active = button.dataset.vp === mode;
        button.classList.toggle("active", active);
        button.setAttribute("aria-pressed", String(active));
      });
      flipButton.disabled = !preset;
      flipButton.setAttribute("aria-pressed", String(Boolean(preset && state.viewportFlipped)));

      if (!preset) {
        scroller.classList.remove("is-device");
        badge.hidden = true;
        if (Math.abs(zoom - 1) < 0.001) {
          scroller.classList.remove("is-zoomed");
          wrap.style.width = "100%";
          wrap.style.height = "100%";
          frame.style.width = "100%";
          frame.style.height = "100%";
          frame.style.transform = "";
          baseFillW = scroller.clientWidth || panel.clientWidth || 0;
          baseFillH = scroller.clientHeight || panel.clientHeight || 0;
        } else {
          scroller.classList.add("is-zoomed");
          const w = baseFillW || panel.clientWidth || scroller.clientWidth || 1024;
          const h = baseFillH || panel.clientHeight || scroller.clientHeight || 640;
          wrap.style.width = Math.round(w * zoom) + "px";
          wrap.style.height = Math.round(h * zoom) + "px";
          frame.style.width = w + "px";
          frame.style.height = h + "px";
          frame.style.transform = "scale(" + zoom + ")";
        }
        savePref("studio-preview-zoom", String(zoom));
      } else {
        const w = state.viewportFlipped ? preset[1] : preset[0];
        const h = state.viewportFlipped ? preset[0] : preset[1];
        if (autoFit) zoom = computeFit(w, h);
        scroller.classList.add("is-device");
        scroller.classList.remove("is-zoomed");
        wrap.style.width = Math.round(w * zoom) + "px";
        wrap.style.height = Math.round(h * zoom) + "px";
        frame.style.width = w + "px";
        frame.style.height = h + "px";
        frame.style.transform = "scale(" + zoom + ")";
        badge.textContent = w + " × " + h + (state.viewportFlipped ? " landscape" : "");
        badge.hidden = false;
      }
      $("#zoom-reset").textContent = Math.round(zoom * 100) + "%";
      $("#zoom-out").disabled = zoom <= ZOOM_STEPS[0] + 0.001;
      $("#zoom-in").disabled = zoom >= ZOOM_STEPS[ZOOM_STEPS.length - 1] - 0.001;
    };

    const stepOut = () => {
      autoFit = false;
      const lower = [...ZOOM_STEPS].reverse().find((step) => step < zoom - 0.005);
      zoom = lower ?? ZOOM_STEPS[0];
      apply();
    };
    const stepIn = () => {
      autoFit = false;
      const higher = ZOOM_STEPS.find((step) => step > zoom + 0.005);
      zoom = higher ?? ZOOM_STEPS[ZOOM_STEPS.length - 1];
      apply();
    };
    const resetZoom = () => {
      if (state.viewportMode === "fill") {
        autoFit = false;
        zoom = 1;
      } else if (autoFit) {
        autoFit = false;
        zoom = 1;
      } else {
        autoFit = true;
      }
      apply();
    };

    document.querySelectorAll("#viewport-controls [data-vp]").forEach((button) => {
      button.addEventListener("click", () => {
        const nextMode = button.dataset.vp;
        state.viewportMode = nextMode;
        state.viewportFlipped = false;
        if (nextMode === "fill") {
          autoFit = false;
          zoom = 1;
        } else {
          autoFit = true;
        }
        apply();
      });
    });
    flipButton.addEventListener("click", () => {
      if (!VIEWPORTS[state.viewportMode]) return;
      state.viewportFlipped = !state.viewportFlipped;
      autoFit = true;
      apply();
    });
    $("#zoom-out").addEventListener("click", stepOut);
    $("#zoom-in").addEventListener("click", stepIn);
    $("#zoom-reset").addEventListener("click", resetZoom);
    document.addEventListener("keydown", (event) => {
      if (!(event.metaKey || event.ctrlKey) || event.altKey) return;
      if (document.body.dataset.view !== "shape" || panel.hidden || document.querySelector("dialog[open]")) return;
      if (event.target && event.target.closest && event.target.closest("input, textarea, select, [contenteditable]")) return;
      if (event.key === "=" || event.key === "+") {
        event.preventDefault();
        stepIn();
      } else if (event.key === "-") {
        event.preventDefault();
        stepOut();
      } else if (event.key === "0") {
        event.preventDefault();
        resetZoom();
      }
    });
    if (window.ResizeObserver) {
      new ResizeObserver(() => {
        if (!panel.hidden && (autoFit || (state.viewportMode === "fill" && Math.abs(zoom - 1) < 0.001))) {
          apply();
        }
      }).observe(panel);
    }
    state.refitPreview = apply;
    apply();
  }

const VERDICTS = { ship: "Ready to ship", improve: "Worth improving", broken: "Broken" };

  async function fetchReview(revisionId) {
    const response = await fetch("/api/revisions/" + encodeURIComponent(revisionId) + "/review", { credentials: "same-origin" });
    if (response.status === 404) return null;
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.detail || "The review could not be loaded.");
    return payload;
  }

  async function loadReview(revisionId) {
    clearTimeout(state.reviewTimer);
    if (!revisionId) return;
    let review = null;
    try {
      review = await fetchReview(revisionId);
    } catch {
      review = null;
    }
    if (state.activeRevisionId !== revisionId) return;
    state.review = review;
    drawReviewChip(review);
    if (review && ["pending", "running"].includes(review.status)) {
      state.reviewTimer = setTimeout(() => loadReview(revisionId), 3000);
    } else if (review && review.status === "ready") {
      if ($("#review-dialog").open) drawReview(review);
      if (review.auto_improve_operation_id && !state.autoImproveWatched.has(review.auto_improve_operation_id)) {
        state.autoImproveWatched.add(review.auto_improve_operation_id);
        watchOperation({
          id: review.auto_improve_operation_id,
          kind: "refine",
          slot: null,
          projectId: state.projectId,
          epoch: state.viewEpoch,
        });
      }
    }
  }

  function drawReviewChip(review) {
    const chip = $("#review-chip");
    const canReview = Boolean(state.settings.vision_supported || state.settings.review_model);
    chip.className = "review-chip";
    if (!review) {
      chip.hidden = !canReview;
      chip.textContent = "Review this version";
      return;
    }
    chip.hidden = false;
    if (["pending", "running"].includes(review.status)) {
      chip.classList.add("is-pending");
      chip.textContent = "Reviewing…";
    } else if (review.status === "failed") {
      chip.classList.add("is-failed");
      chip.textContent = "Review failed · retry";
      chip.title = review.error || "";
    } else {
      chip.classList.add("is-" + review.verdict);
      chip.textContent = (VERDICTS[review.verdict] || "Reviewed") + " · " + Number(review.score).toFixed(1);
      chip.title = review.summary || "";
    }
  }

  async function startReview() {
    const revisionId = state.activeRevisionId;
    if (!revisionId) return;
    try {
      await api("/api/revisions/" + encodeURIComponent(revisionId) + "/review", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
    } catch (error) {
      showToast(error.message);
    }
    loadReview(revisionId);
  }

  function element(tag, className, text) {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (text !== undefined && text !== null) item.textContent = text;
    return item;
  }

  function drawReview(review) {
    state.reviewShown = review;
    const score = Math.max(0, Math.min(10, Number(review.score) || 0));
    $("#review-score-value").textContent = score.toFixed(1);
    const ring = $("#review-ring");
    const circumference = 2 * Math.PI * 52;
    ring.style.strokeDasharray = String(circumference);
    ring.style.strokeDashoffset = String(circumference);
    $("#review-score").dataset.verdict = review.verdict || "";
    requestAnimationFrame(() => requestAnimationFrame(() => {
      ring.style.strokeDashoffset = String(circumference * (1 - score / 10));
    }));
    $("#review-dialog-model").textContent = review.model ? "· " + review.model : "";
    $("#review-title").textContent = VERDICTS[review.verdict] || "Review";
    $("#review-verdict").textContent = (review.criteria || []).filter((item) => item.status === "pass").length
      + " of " + (review.criteria || []).length + " criteria pass";
    $("#review-summary").textContent = review.summary || "";
    const adjusted = review.adjusted || [];
    $("#review-adjusted").hidden = !adjusted.length;
    $("#review-adjusted").textContent = adjusted.length
      ? "Score adjusted by observed facts: " + adjusted.map((item) => typeof item === "string" ? item : item.reason || JSON.stringify(item)).join(" · ")
      : "";

    $("#review-frames").replaceChildren(...(review.shots || []).map((shot, index) => {
      const figure = element("figure", "review-frame" + (/390|narrow|phone/i.test(shot.label) ? " is-phone" : ""));
      figure.style.animationDelay = index * 90 + "ms";
      const bar = element("div", "frame-bar");
      bar.append(element("i"), element("i"), element("i"), element("span", "", shot.label));
      const image = element("img");
      image.src = shot.url;
      image.alt = shot.label;
      image.loading = "lazy";
      figure.append(bar, image);
      figure.tabIndex = 0;
      const toggle = () => figure.classList.toggle("is-zoomed");
      figure.addEventListener("click", toggle);
      figure.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); toggle(); } });
      return figure;
    }));

    const icons = { pass: "✓", partial: "◐", fail: "✕", unclear: "?" };
    $("#criteria-grid").replaceChildren(...(review.criteria || []).map((criterion, index) => {
      const card = element("article", "criterion-card is-" + criterion.status);
      card.style.animationDelay = index * 50 + "ms";
      const head = element("div", "criterion-head");
      head.append(element("span", "criterion-icon", icons[criterion.status] || "?"), element("p", "criterion-text", criterion.text));
      const evidence = element("p", "criterion-evidence", criterion.evidence || "");
      const meta = element("div", "criterion-meta");
      meta.append(element("span", "", [criterion.area, criterion.source].filter(Boolean).join(" · ")));
      const pick = element("label", "pick");
      const box = element("input");
      box.type = "checkbox";
      box.dataset.criterion = criterion.id;
      box.checked = ["fail", "partial"].includes(criterion.status);
      box.disabled = criterion.status === "pass";
      pick.append(box, element("span", "", "Fix"));
      meta.append(pick);
      card.append(head, evidence, meta);
      return card;
    }));

    $("#craft-bars").replaceChildren(...(review.craft || []).map((item, index) => {
      const row = element("div", "craft-row");
      const fill = element("span", "craft-fill");
      const bar = element("div", "craft-bar");
      bar.append(fill);
      row.append(element("b", "", item.dimension), bar, element("span", "craft-score", item.score + "/5"), element("p", "craft-note", item.note || ""));
      setTimeout(() => { fill.style.width = (Number(item.score) / 5) * 100 + "%"; }, 120 + index * 70);
      return row;
    }));

    $("#improve-grid").replaceChildren(...(review.improvements || []).map((item, index) => {
      const card = element("article", "improve-card is-" + item.impact);
      card.style.animationDelay = index * 60 + "ms";
      const top = element("div", "improve-top");
      top.append(element("span", "impact", item.impact + " impact"));
      const pick = element("label", "pick");
      const box = element("input");
      box.type = "checkbox";
      box.dataset.improvement = String(item.index ?? index);
      box.checked = item.impact === "high";
      pick.append(box, element("span", "", "Apply"));
      top.append(pick);
      card.append(top, element("h4", "", item.title), element("p", "", item.change));
      return card;
    }));

    const observed = observedLines(review.metrics);
    $("#review-observed-block").hidden = !observed.length;
    $("#review-observed").replaceChildren(...observed.map((line) => element("li", "", line)));
    $("#review-error").hidden = true;
    drawCriteriaChips(review.criteria || []);
    updateImproveButton();
  }

  function updateImproveButton() {
    const button = $("#review-improve");
    if (!button) return;
    const count = document.querySelectorAll("#criteria-grid input[data-criterion]:checked, #improve-grid input[data-improvement]:checked").length;
    button.disabled = count === 0;
    button.textContent = count === 0
      ? "Select items to improve"
      : "Improve with " + count + " selected ↗";
  }

  function observedLines(metrics) {
    if (!metrics || typeof metrics !== "object") return [];
    const lines = [];
    for (const [name, view] of Object.entries(metrics)) {
      const visual = view && view.visual ? view.visual : null;
      if (visual) {
        if (visual.blank_canvases) lines.push(name + ": " + visual.blank_canvases + " blank canvas" + (visual.blank_canvases > 1 ? "es" : ""));
        for (const text of visual.fallback_text || []) lines.push(name + ": fallback text “" + text + "”");
        if ((visual.clipped_text || []).length) lines.push(name + ": " + visual.clipped_text.length + " clipped text element(s)");
        if ((visual.low_contrast || []).length) lines.push(name + ": " + visual.low_contrast.length + " low-contrast text element(s)");
      }
    }
    const interaction = metrics.interaction;
    if (interaction && Array.isArray(interaction.clicked)) {
      interaction.clicked.forEach((label, index) => {
        lines.push("Clicked “" + label + "”: " + ((interaction.changed || [])[index] ? "the page changed" : "no visible change"));
      });
      for (const error of interaction.errors || []) lines.push("Click error: " + error);
    }
    return lines;
  }

  function drawCriteriaChips(criteria) {
    state.criteriaDraft = criteria.map((item) => ({ text: item.text, source: item.source || "user" }));
    renderCriteriaChips();
  }

  function renderCriteriaChips() {
    $("#criteria-chips").replaceChildren(...state.criteriaDraft.map((item, index) => {
      const chip = element("li", "criteria-chip");
      chip.append(element("span", "", item.text));
      chip.append(makeButton("criteria-remove", "×", () => {
        state.criteriaDraft.splice(index, 1);
        renderCriteriaChips();
      }));
      chip.lastChild.setAttribute("aria-label", "Remove criterion: " + item.text);
      return chip;
    }));
  }

  async function openReview() {
    const review = state.review;
    if (!review || review.status === "failed") return startReview();
    if (review.status !== "ready") return showToast("The review is still running.");
    $("#criteria-editor").hidden = true;
    drawReview(review);
    $("#review-dialog").showModal();
  }

  function setupReview() {
    const dialog = $("#review-dialog");
    $("#review-chip").addEventListener("click", openReview);
    bindBackdropClose(dialog);
    $("#criteria-grid").addEventListener("change", updateImproveButton);
    $("#improve-grid").addEventListener("change", updateImproveButton);
    $("#review-rerun").addEventListener("click", () => { dialog.close(); startReview(); });
    $("#criteria-edit").addEventListener("click", () => { $("#criteria-editor").hidden = !$("#criteria-editor").hidden; });
    $("#criteria-add").addEventListener("submit", (event) => {
      event.preventDefault();
      const text = $("#criteria-input").value.trim();
      if (!text) return;
      state.criteriaDraft.push({ text, source: "user" });
      $("#criteria-input").value = "";
      renderCriteriaChips();
    });
    $("#criteria-save").addEventListener("click", async () => {
      const alternativeId = state.revision && state.revision.alternative_id;
      if (!alternativeId) return;
      try {
        await api("/api/alternatives/" + encodeURIComponent(alternativeId) + "/criteria", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ criteria: state.criteriaDraft }),
        });
        showToast("Criteria saved. Review again to grade them.");
        $("#criteria-editor").hidden = true;
      } catch (error) {
        $("#review-error").textContent = error.message;
        $("#review-error").hidden = false;
      }
    });
    $("#review-improve").addEventListener("click", async () => {
      const review = state.reviewShown;
      const revisionId = state.activeRevisionId;
      if (!review || !revisionId) return;
      const criterionIds = [...document.querySelectorAll("#criteria-grid input[data-criterion]:checked")].map((box) => box.dataset.criterion);
      const improvementIndexes = [...document.querySelectorAll("#improve-grid input[data-improvement]:checked")].map((box) => Number(box.dataset.improvement));
      dialog.close();
      state.refineInstruction = "Improve from the independent review";
      await startRequest({
        path: "/api/revisions/" + encodeURIComponent(revisionId) + "/improve",
        body: { review_id: review.id, improvement_indexes: improvementIndexes, criterion_ids: criterionIds },
        slot: state.projectId + ":improve:" + review.id + ":" + hashText(criterionIds.join("|") + "/" + improvementIndexes.join("|")),
        kind: "refine",
      });
    });
  }

  function setupEnhancer() {
    const dialog = $("#enhance-dialog");
    const output = $("#enhance-output");
    const status = $("#enhance-status");
    let target = null;
    let mode = "brief";
    let text = "";
    let level = readPref("studio-enhance-level") || "bold";
    let controller = null;
    let result = "";

    const levelButtons = [...dialog.querySelectorAll("[data-level]")];
    const markLevel = () => levelButtons.forEach((button) => button.setAttribute("aria-checked", String(button.dataset.level === level)));
    markLevel();
    levelButtons.forEach((button) => button.addEventListener("click", () => {
      level = button.dataset.level;
      savePref("studio-enhance-level", level);
      markLevel();
      run();
    }));

    const fail = (message) => {
      $("#enhance-error").textContent = message;
      $("#enhance-error").hidden = false;
      status.textContent = "";
    };

    const handle = (event) => {
      if (event.type === "thinking") {
        status.textContent = "Thinking it through · " + event.chunks;
      } else if (event.type === "delta") {
        status.textContent = "Writing";
        result += event.text;
        const piece = element("span", "enhance-new", event.text);
        output.append(piece);
        output.scrollTop = output.scrollHeight;
      } else if (event.type === "done") {
        result = event.text;
        output.textContent = result;
        output.contentEditable = "true";
        status.textContent = "Ready. Edit it here or use it as is.";
        $("#enhance-use").disabled = false;
      } else if (event.type === "error") {
        fail(event.message);
      }
    };

    async function run() {
      if (controller) controller.abort();
      controller = new AbortController();
      result = "";
      output.replaceChildren();
      output.contentEditable = "false";
      output.classList.add("is-streaming");
      $("#enhance-use").disabled = true;
      $("#enhance-error").hidden = true;
      status.textContent = "Starting";
      try {
        const response = await fetch("/api/enhance", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text, mode, level, revision_id: mode === "edit" ? state.activeRevisionId : undefined }),
          signal: controller.signal,
        });
        if (!response.ok) {
          const payload = await response.json().catch(() => ({}));
          throw new Error(typeof payload.detail === "string" ? payload.detail : "The enhancer request failed (" + response.status + ").");
        }
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let index;
          while ((index = buffer.indexOf("\n")) >= 0) {
            const line = buffer.slice(0, index).trim();
            buffer = buffer.slice(index + 1);
            if (line) handle(JSON.parse(line));
          }
        }
      } catch (error) {
        if (error.name !== "AbortError") fail(error.message);
      } finally {
        output.classList.remove("is-streaming");
      }
    }

    const open = (field, nextMode) => {
      const value = field.value.trim();
      if (!value) {
        showToast("Write a few words first, then enhance them.");
        field.focus();
        return;
      }
      target = field;
      mode = nextMode;
      text = value;
      $("#enhance-original").textContent = value;
      $("#enhance-title").textContent = mode === "edit" ? "Enhance this edit" : "Enhance the brief";
      dialog.showModal();
      run();
    };

    $("#enhance-brief").addEventListener("click", () => open($("#project-brief"), "brief"));
    $("#enhance-edit").addEventListener("click", () => open($("#refine-instruction"), "edit"));
    $("#enhance-again").addEventListener("click", run);
    $("#enhance-use").addEventListener("click", () => {
      const value = output.innerText.trim() || result;
      dialog.close();
      if (target && value) {
        setField(target, value.slice(0, Number(target.maxLength) > 0 ? Number(target.maxLength) : value.length));
        fitField(target);
        target.focus();
      }
    });
    dialog.addEventListener("close", () => { if (controller) controller.abort(); });
    bindBackdropClose(dialog);
  }

  function setupSkillExport() {
    const dialog = $("#skill-dialog");
    $("#export-skill").addEventListener("click", openSkillExport);
    $("#skill-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const revisionId = state.activeRevisionId;
      if (!revisionId) return;
      const body = {
        include_lineage: $("#skill-lineage").checked,
        include_reference: $("#skill-reference").checked,
        include_screenshot: $("#skill-screenshot").checked,
        focus: $("#skill-focus").value.trim(),
      };
      dialog.close();
      await startRequest({
        path: "/api/revisions/" + encodeURIComponent(revisionId) + "/skill",
        body,
        slot: state.projectId + ":skill:" + revisionId + ":" + hashText(JSON.stringify(body)),
        kind: "skill",
      });
    });
    $("#skill-save").addEventListener("click", saveSkillEdit);
    bindBackdropClose(dialog);
  }

  function handoffUrl() {
    const params = new URLSearchParams({
      history: String($("#handoff-history").checked),
      versions: String($("#handoff-versions").checked),
      reference: String($("#handoff-reference").checked && !$("#handoff-reference").disabled),
    });
    if ($("#handoff-skill").value) params.set("skill_id", $("#handoff-skill").value);
    return "/api/revisions/" + encodeURIComponent(state.activeRevisionId) + "/handoff?" + params;
  }

  function setupProjectExport() {
    const dialog = $("#handoff-dialog");
    $("#export-project").addEventListener("click", openProjectExport);
    for (const id of ["handoff-history", "handoff-versions", "handoff-reference", "handoff-skill"]) {
      $("#" + id).addEventListener("change", () => { $("#handoff-download").href = handoffUrl(); });
    }
    bindBackdropClose(dialog);
  }

  async function openProjectExport() {
    const revisionId = state.activeRevisionId;
    if (!revisionId) return;
    const select = $("#handoff-skill");
    select.replaceChildren(new Option("No skill", ""));
    $("#handoff-error").hidden = true;
    $("#handoff-skill-hint").textContent = "";
    $("#handoff-download").href = handoffUrl();
    $("#handoff-dialog").showModal();
    try {
      const options = await api("/api/revisions/" + encodeURIComponent(revisionId) + "/handoff-options");
      if (state.activeRevisionId !== revisionId) return;
      $("#handoff-reference").disabled = !options.has_reference;
      $("#handoff-summary").textContent = options.versions + (options.versions === 1 ? " version" : " versions") + " in this line";
      for (const skill of options.skills) {
        select.append(new Option(skill.name + " · " + relativeTime(skill.created_at), skill.id));
      }
      if (options.skills.length) select.value = options.skills[0].id;
      $("#handoff-skill-hint").textContent = options.skills.length
        ? "The newest skill is included. An agent can follow it to make new pieces in this style."
        : "No skill yet. Use Export skill first if you want style guidance in the project.";
      $("#handoff-download").href = handoffUrl();
    } catch (error) {
      $("#handoff-error").textContent = error.message;
      $("#handoff-error").hidden = false;
    }
  }

  async function openSkillExport() {
    const revisionId = state.activeRevisionId;
    if (!revisionId) return;
    $("#skill-form").hidden = false;
    $("#skill-result").hidden = true;
    $("#skill-error").hidden = true;
    for (const id of ["skill-lineage", "skill-reference", "skill-screenshot"]) $("#" + id).checked = false;
    $("#skill-reference").disabled = !(state.project && state.project.reference_url);
    const earlier = $("#skill-earlier");
    earlier.replaceChildren();
    $("#skill-dialog").showModal();
    try {
      const list = await api("/api/revisions/" + encodeURIComponent(revisionId) + "/skills");
      if (state.activeRevisionId !== revisionId || !list.skills.length) return;
      earlier.append(makeButton("button-text", "Open the last skill (" + list.skills[0].name + ")", () => openSkill(list.skills[0].id)));
    } catch {
      // The earlier-skill shortcut is optional.
    }
  }

  async function openSkill(skillId) {
    try {
      const skill = await api("/api/skills/" + encodeURIComponent(skillId));
      state.skill = skill;
      $("#skill-form").hidden = true;
      $("#skill-result").hidden = false;
      $("#skill-edit-error").hidden = true;
      $("#skill-name").textContent = skill.name;
      const files = skill.files.some((item) => item.path === "SKILL.md")
        ? skill.files : [{ path: "SKILL.md", size: skill.skill_md.length }, ...skill.files];
      $("#skill-files").replaceChildren(...files.map((item) => {
        const entry = document.createElement("li");
        entry.textContent = item.path + " · " + formatFileSize(item.size);
        return entry;
      }));
      $("#skill-md").value = skill.skill_md;
      $("#skill-download").href = "/api/skills/" + encodeURIComponent(skill.id) + "/bundle";
      if (!$("#skill-dialog").open) $("#skill-dialog").showModal();
    } catch (error) {
      showToast(error.message);
    }
  }

  async function saveSkillEdit() {
    if (!state.skill) return;
    const errorBox = $("#skill-edit-error");
    errorBox.hidden = true;
    try {
      const result = await api("/api/skills/" + encodeURIComponent(state.skill.id) + "/edit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ skill_md: $("#skill-md").value }),
      });
      await openSkill(result.skill_id);
      showToast("Saved as a new skill version.");
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    }
  }

  function setupInspector() {
    const toggle = $("#inspect-toggle");
    let inspecting = false;

    function tellFrame() {
      const frame = $("#prototype-frame");
      if (frame.contentWindow) frame.contentWindow.postMessage({ type: "possibility-studio-inspect", on: inspecting }, "*");
    }

    $("#prototype-frame").addEventListener("load", tellFrame);

    function setInspecting(on) {
      inspecting = on;
      tellFrame();
      toggle.setAttribute("aria-pressed", String(on));
    }
    state.setInspecting = setInspecting;

    toggle.addEventListener("click", () => setInspecting(!inspecting));
    document.addEventListener("keydown", (event) => {
      if (document.querySelector("dialog[open]")) return;
      if (event.altKey && event.code === "KeyI") setInspecting(!inspecting);
      if (event.key === "Escape" && inspecting) setInspecting(false);
    });
  }

  function setupTheme() {
    const query = window.matchMedia("(prefers-color-scheme: dark)");
    const toggle = $("#theme-toggle");
    const current = () => document.documentElement.dataset.theme || (query.matches ? "dark" : "light");
    const paint = () => {
      const dark = current() === "dark";
      toggle.setAttribute("aria-pressed", String(dark));
      toggle.textContent = "Theme: " + (dark ? "Dark" : "Light");
      document.querySelector('meta[name="theme-color"]').content = dark ? "#1b2130" : "#f2eee5";
    };
    toggle.addEventListener("click", () => {
      const next = current() === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("studio-theme", next); } catch { /* the choice lasts for this visit */ }
      paint();
    });
    query.addEventListener("change", paint);
    paint();
  }

  function placeMenu(menu) {
    const panel = menu.querySelector(".menu-panel");
    if (!panel || !menu.open) return;
    const gap = 12;
    panel.style.translate = "";
    panel.style.maxHeight = "";
    const box = panel.getBoundingClientRect();
    let shift = 0;
    if (box.right > innerWidth - gap) shift = innerWidth - gap - box.right;
    if (box.left + shift < gap) shift = gap - box.left;
    if (shift) panel.style.translate = Math.round(shift) + "px 0";
    panel.style.maxHeight = Math.max(180, Math.floor(innerHeight - box.top - gap)) + "px";
  }

  function setupMenus() {
    const menus = Array.from(document.querySelectorAll("details.menu"));
    menus.forEach((menu) => menu.addEventListener("toggle", () => placeMenu(menu)));
    addEventListener("resize", () => menus.forEach(placeMenu));
    document.addEventListener("click", (event) => {
      for (const menu of menus) {
        if (!menu.open) continue;
        const inside = menu.contains(event.target);
        if (!inside || event.target.closest(".menu-panel button, .menu-panel a")) menu.open = false;
      }
    });
    document.addEventListener("keydown", (event) => {
      if (document.querySelector("dialog[open]")) return;
      if (event.key === "Escape") menus.forEach((menu) => { menu.open = false; });
    });
  }

  const narrowQuery = window.matchMedia("(max-width: 820px)");
  const SNAPS = ["peek", "half", "full"];
  const PANEL_MIN = 300;

  function readPref(key) {
    try { return localStorage.getItem(key); } catch { return null; }
  }

  function savePref(key, value) {
    try { localStorage.setItem(key, value); } catch { /* the choice lasts for this visit */ }
  }

  function setFocus(on) {
    const body = document.body;
    if (on && body.dataset.view !== "shape") return;
    if (on) {
      $("#focus-instruction").value = $("#refine-instruction").value;
    } else if (body.classList.contains("focus-mode")) {
      const val = $("#focus-instruction").value;
      if (val !== $("#refine-instruction").value) setField($("#refine-instruction"), val);
    }
    body.classList.toggle("focus-mode", on);
    $("#focus-bar").hidden = !on;
    $("#focus-button").setAttribute("aria-pressed", String(on));
    $("#focus-button").textContent = on ? "Exit focus" : "Focus";
    if (on && !narrowQuery.matches) $("#focus-instruction").focus();
    if (state.refitPreview) requestAnimationFrame(() => state.refitPreview());
  }

  function setupColors() {
    const page = $("#panel-colors");
    let loadedFor = null;
    let theme = null;
    state.cardPalettes = {};
    const message = (text) => {
      const note = document.createElement("p");
      note.className = "theme-empty";
      note.textContent = text;
      page.replaceChildren(note);
    };
    const preview = (data) => {
      const frame = $("#prototype-frame");
      if (frame && frame.contentWindow) frame.contentWindow.postMessage(Object.assign({ type: "possibility-studio-theme" }, data), "*");
    };
    async function load(force) {
      const revisionId = state.activeRevisionId;
      if (!revisionId || (!force && loadedFor === revisionId)) return theme;
      loadedFor = revisionId;
      theme = null;
      message("Reading this version's colors…");
      try {
        const data = await api("/api/revisions/" + encodeURIComponent(revisionId) + "/theme");
        if (state.activeRevisionId !== revisionId) return null;
        theme = StudioPicker.mountTheme(page, {
          theme: data,
          onPreview: preview,
          onSave: (changes) => startRequest({
            path: "/api/revisions/" + encodeURIComponent(revisionId) + "/theme",
            body: { changes },
            slot: state.projectId + ":theme:" + revisionId + ":" + hashText(JSON.stringify(changes)),
            kind: "theme",
          }),
        });
      } catch (error) {
        loadedFor = null;
        message(error.message || "The colors of this version could not be read.");
      }
      return theme;
    }
    $("#panel-tab-colors").addEventListener("click", () => load(false));
    $("#board-panel").addEventListener("click", (event) => {
      const swatch = event.target.closest(".board-swatch");
      if (swatch && !state.busy && state.activeRevisionId) state.colors.openValue(swatch.dataset.value);
    });
    state.colors = {
      invalidate() {
        loadedFor = null;
        theme = null;
        if (!page.hidden) load(true);
      },
      async openValue(value) {
        if (!state.activeRevisionId || state.busy) return;
        if (state.boardActive && !$("#back-to-canvas").hidden) $("#back-to-canvas").click();
        if ($("#preview-panel").hidden) $("#preview-tab").click();
        state.panel.show("colors");
        const panel = await load(false);
        const key = panel && panel.findByValue(value);
        if (key) panel.openKey(key);
      },
    };
  }

  function setupWorkspace() {
    const body = document.body;
    const panel = $("#tool-panel");
    const handle = $("#panel-handle");
    const fold = $("#panel-fold");
    const focusInput = $("#focus-instruction");

    const setWidth = (px, save) => {
      const width = Math.max(PANEL_MIN, Math.min(Math.floor(innerWidth / 2), Math.round(px)));
      body.style.setProperty("--panel-w", width + "px");
      if (save) savePref("studio-panel-w", String(width));
    };
    const setFolded = (on) => {
      body.classList.toggle("panel-folded", on);
      fold.setAttribute("aria-expanded", String(!on));
      const label = on ? "Unfold the tool panel" : "Fold the tool panel";
      fold.setAttribute("aria-label", label);
      fold.title = label;
      savePref("studio-panel-folded", on ? "1" : "0");
    };
    const setSnap = (snap) => {
      body.dataset.snap = snap;
      savePref("studio-sheet-snap", snap);
      if (snap === "peek") setTab("edit");
    };
    const setTab = (name) => {
      for (const tab of document.querySelectorAll(".panel-tab")) {
        const on = tab.dataset.tab === name;
        tab.setAttribute("aria-selected", String(on));
        $("#panel-" + tab.dataset.tab).hidden = !on;
      }
    };
    const snapHeights = () => [122, innerHeight * 0.5, innerHeight * 0.88];
    const measureDock = () => {
      let dock = 0;
      if (body.classList.contains("focus-mode")) dock = $("#focus-bar").offsetHeight + 16;
      else if (narrowQuery.matches && body.dataset.view === "shape") dock = panel.offsetHeight;
      body.style.setProperty("--dock-h", dock + "px");
    };

    setWidth(Number(readPref("studio-panel-w")) || 380, false);
    setFolded(readPref("studio-panel-folded") === "1");
    const savedSnap = readPref("studio-sheet-snap");
    setSnap(SNAPS.includes(savedSnap) ? savedSnap : "peek");
    state.panel = {
      show(name) {
        if (body.classList.contains("panel-folded")) setFolded(false);
        setTab(name);
        if (narrowQuery.matches && body.dataset.snap === "peek") setSnap("half");
      },
    };

    for (const tab of document.querySelectorAll(".panel-tab")) {
      tab.addEventListener("click", () => {
        if (body.classList.contains("panel-folded")) setFolded(false);
        if (narrowQuery.matches && body.dataset.snap === "peek") setSnap("half");
        setTab(tab.dataset.tab);
      });
    }
    fold.addEventListener("click", () => setFolded(!body.classList.contains("panel-folded")));
    handle.addEventListener("dblclick", () => {
      if (!narrowQuery.matches) setWidth(380, true);
    });
    handle.addEventListener("keydown", (event) => {
      if (narrowQuery.matches) {
        if (event.key === "ArrowUp" || event.key === "ArrowDown" || event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          const current = SNAPS.indexOf(body.dataset.snap);
          const delta = event.key === "ArrowDown" ? -1 : 1;
          setSnap(SNAPS[(current + delta + SNAPS.length) % SNAPS.length]);
        }
        return;
      }
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        const delta = event.key === "ArrowLeft" ? 20 : -20;
        setWidth((panel.offsetWidth || 380) + delta, true);
      }
    });

    let drag = null;
    handle.addEventListener("pointerdown", (event) => {
      if (event.button) return;
      event.preventDefault();
      handle.setPointerCapture(event.pointerId);
      panel.classList.add("is-dragging");
      drag = { x: event.clientX, y: event.clientY, width: panel.offsetWidth, height: panel.offsetHeight, moved: false };
    });
    handle.addEventListener("pointermove", (event) => {
      if (!drag) return;
      if (narrowQuery.matches) {
        const dy = event.clientY - drag.y;
        if (Math.abs(dy) > 4) drag.moved = true;
        const heights = snapHeights();
        panel.style.height = Math.max(heights[0], Math.min(heights[2], drag.height - dy)) + "px";
      } else {
        setWidth(drag.width - (event.clientX - drag.x), false);
      }
    });
    const release = () => {
      if (!drag) return;
      const state = drag;
      drag = null;
      panel.classList.remove("is-dragging");
      if (!narrowQuery.matches) {
        savePref("studio-panel-w", String(panel.offsetWidth));
        return;
      }
      const current = SNAPS.indexOf(body.dataset.snap);
      let next = (current + 1) % SNAPS.length;
      if (state.moved) {
        const heights = snapHeights();
        const height = panel.offsetHeight;
        next = heights.reduce((best, value, index) => (Math.abs(value - height) < Math.abs(heights[best] - height) ? index : best), 0);
      }
      panel.style.height = "";
      setSnap(SNAPS[next]);
    };
    handle.addEventListener("pointerup", release);
    handle.addEventListener("pointercancel", release);

    $("#focus-button").addEventListener("click", () => setFocus(!body.classList.contains("focus-mode")));
    $("#focus-exit").addEventListener("click", () => setFocus(false));
    $("#refine-instruction").addEventListener("input", () => { focusInput.value = $("#refine-instruction").value; });
    focusInput.addEventListener("input", () => {
      if ($("#refine-instruction").value !== focusInput.value) setField($("#refine-instruction"), focusInput.value);
    });
    $("#focus-bar").addEventListener("submit", (event) => {
      event.preventDefault();
      const text = focusInput.value.trim();
      if (!text) {
        showToast("Describe what you would like to change.");
        focusInput.focus();
        return;
      }
      setField($("#refine-instruction"), text);
      $("#refine-form").requestSubmit();
    });
    document.addEventListener("keydown", (event) => {
      if (document.querySelector("dialog[open]")) return;
      if (event.key === "Escape" && body.classList.contains("focus-mode")) {
        setFocus(false);
      } else if (event.key.toLowerCase() === "f" && !event.ctrlKey && !event.metaKey && !event.altKey
          && body.dataset.view === "shape" && !(event.target.closest && event.target.closest("input, textarea, select, [contenteditable]"))) {
        event.preventDefault();
        setFocus(!body.classList.contains("focus-mode"));
      }
    });

    addEventListener("resize", () => {
      if (!narrowQuery.matches && body.dataset.view === "shape" && !body.classList.contains("panel-folded") && panel.offsetWidth > 0) {
        setWidth(panel.offsetWidth, false);
      }
      measureDock();
    });
    if (window.ResizeObserver) {
      const observer = new ResizeObserver(measureDock);
      observer.observe(panel);
      observer.observe($("#focus-bar"));
    }
    new MutationObserver(measureDock).observe(body, { attributes: true, attributeFilter: ["class", "data-view", "data-snap"] });
    measureDock();
  }

  const FIELD_DRAFT_PREFIX = "studio-draft:";

  function draftKey(field) {
    return FIELD_DRAFT_PREFIX + field.id + (field.id === "project-brief" || field.id === "project-title" ? "" : ":" + (state.projectId || ""));
  }

  function fitField(field) {
    if (!field.classList.contains("grow")) return;
    field.style.height = "auto";
    const limit = Math.round(window.innerHeight * 0.4);
    field.style.height = Math.min(field.scrollHeight + 2, limit) + "px";
    field.style.overflowY = field.scrollHeight + 2 > limit ? "auto" : "hidden";
  }

  function setField(field, value) {
    field.value = value;
    field.dispatchEvent(new Event("input"));
  }

  function loadProjectDrafts() {
    for (const id of ["#refine-instruction", "#direction-steer"]) {
      const field = $(id);
      field.value = "";
      if (field.restoreDraft) field.restoreDraft();
    }
  }

  function setupFields() {
    document.querySelectorAll("textarea[maxlength], #project-title").forEach((field) => {
      const max = Number(field.getAttribute("maxlength"));
      const counter = document.createElement("small");
      counter.className = "field-counter";
      counter.hidden = true;
      field.insertAdjacentElement("afterend", counter);
      const update = () => {
        fitField(field);
        const near = field.value.length >= max * 0.8;
        counter.hidden = !near;
        counter.textContent = field.value.length + " / " + max;
      };
      field.addEventListener("input", () => {
        update();
        try {
          if (field.value) localStorage.setItem(draftKey(field), field.value);
          else localStorage.removeItem(draftKey(field));
        } catch { /* drafts are optional */ }
      });
      field.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" || !(event.metaKey || event.ctrlKey) || !field.form) return;
        event.preventDefault();
        field.form.requestSubmit();
      });
      field.restoreDraft = () => {
        try {
          const saved = localStorage.getItem(draftKey(field));
          if (saved && !field.value) field.value = saved;
        } catch { /* drafts are optional */ }
        update();
      };
      field.restoreDraft();
      if (field.form) field.form.addEventListener("reset", () => setTimeout(() => field.dispatchEvent(new Event("input")), 0));
    });
    window.addEventListener("resize", () => document.querySelectorAll("textarea.grow").forEach(fitField));
  }

  async function boot() {
    bindEvents();
    setupFields();
    setupInspector();
    setupZoom();
    $("#refine-screenshot").addEventListener("change", () => {
      savePref("studio-refine-screenshot", $("#refine-screenshot").checked ? "on" : "off");
    });
    setupSkillExport();
    setupProjectExport();
    setupReview();
    setupEnhancer();
    setupBuildView();
    state.board = window.StudioBoard.create($("#board-panel"));
    window.addEventListener("resize", () => state.board.refit());
    setupTheme();
    setupMenus();
    setupWorkspace();
    setupColors();
    await loadSettings();
    try {
      await loadProjects();
      const projectId = readPref("studio-project-id");
      if (projectId) await openProject(projectId);
    } catch (error) {
      showToast(error.message);
    }
  }

  boot();
})();
