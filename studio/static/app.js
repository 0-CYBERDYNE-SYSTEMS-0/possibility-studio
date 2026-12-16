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
    selectedProfileSnapshot: null,
    notifiedFailedReviews: new Set(),
    toastTimer: null,
    deleteArmed: false,
    viewportMode: "fill",
    viewportFlipped: false,
    canvasView: "preview",
    compareAgainst: null,
    compare: null,
    lineageMap: null,
    editor: null,
    stage: null,
    telemetry: null,
    assetsStudio: null,
    router: null,
    tweaker: null,
    share: null,
    batchOps: new Map(),
    batchWatchers: new Map(),
    skillVerifyTimer: null,
    recoveryOperation: null,
    currentModelRec: null,
    modelRecReqSerial: 0,
    lastComboPickedModel: "",
    projectCache: new Map(),
    revisionCache: new Map(),
    inflightPrefetch: new Map(),
    refPreviewUrl: null,
    sliderUpdaters: [],
  };

  const IS_MAC = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || "");
  const MOD_GLYPH = IS_MAC ? "⌘" : "Ctrl+";

  function cacheSet(map, key, value, maxSize) {
    if (map.has(key)) map.delete(key);
    map.set(key, value);
    if (map.size > maxSize) map.delete(map.keys().next().value);
  }

  let progressTimer = null;
  function setTopProgress(active) {
    const bar = $("#top-progress");
    if (!bar) return;
    clearTimeout(progressTimer);
    if (active) {
      bar.classList.remove("is-done");
      void bar.offsetWidth;
      bar.classList.add("is-loading");
    } else if (bar.classList.contains("is-loading")) {
      bar.classList.remove("is-loading");
      bar.classList.add("is-done");
      progressTimer = setTimeout(() => { bar.classList.remove("is-done"); }, 460);
    }
  }

  function prefetchProject(projectId) {
    if (!projectId || state.projectCache.has(projectId)) return;
    const key = "p:" + projectId;
    if (state.inflightPrefetch.has(key)) return;
    const req = api("/api/projects/" + encodeURIComponent(projectId))
      .then((project) => {
        project.assets = Array.isArray(project.assets) ? project.assets : [];
        cacheSet(state.projectCache, projectId, project, 24);
        if (project.latest_revision_id) prefetchRevision(project.latest_revision_id);
      })
      .catch(() => {})
      .finally(() => { state.inflightPrefetch.delete(key); });
    state.inflightPrefetch.set(key, req);
  }

  function prefetchRevision(revisionId) {
    if (!revisionId || state.revisionCache.has(revisionId)) return;
    const key = "r:" + revisionId;
    if (state.inflightPrefetch.has(key)) return;
    const req = api("/api/revisions/" + encodeURIComponent(revisionId))
      .then((revision) => { cacheSet(state.revisionCache, revisionId, revision, 40); })
      .catch(() => {})
      .finally(() => { state.inflightPrefetch.delete(key); });
    state.inflightPrefetch.set(key, req);
  }

  function syncDocumentTitle() {
    const act = state.activity;
    const base = state.project && state.project.title ? state.project.title + " — Possibility Studio" : "Possibility Studio";
    if (act && ["queued", "running", "submitting"].includes(act.status)) {
      document.title = "● " + act.title + " — Possibility Studio";
    } else if (act && act.status === "ready" && document.hidden) {
      document.title = "✓ " + act.title + " — Possibility Studio";
    } else {
      document.title = base;
    }
  }

  function syncAllSliders() {
    requestAnimationFrame(() => state.sliderUpdaters.forEach((fn) => fn()));
  }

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
    const payload = response.status === 204
      ? null
      : type.includes("application/json") ? await response.json() : await response.text();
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
      if (payload && typeof payload === "object") {
        err.code = payload.code || null;
        err.scope = payload.scope || null;
        err.limit_usd_micros = payload.limit_usd_micros;
        err.available_usd_micros = payload.available_usd_micros;
        err.detail = message || payload.detail || "";
      }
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
    toast.style.animation = "none";
    void toast.offsetWidth;
    toast.style.animation = "";
    if (typeof toast.showPopover === "function") {
      try { toast.hidePopover(); } catch { /* not open */ }
      try { toast.showPopover(); } catch { /* fallback to normal flow */ }
    }
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => hideToast(), 4200);
  }

  function hideToast() {
    const toast = $("#toast");
    clearTimeout(state.toastTimer);
    if (typeof toast.hidePopover === "function") {
      try { toast.hidePopover(); } catch { /* ignore */ }
    }
    toast.hidden = true;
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
    document.querySelectorAll(".card-choose, #first-explore, #create-project-form button, #explore-form button, #refine-form button, #focus-bar button[type='submit'], .next-step, .history-retry, .banner-continue-btn, #activity-continue").forEach((button) => {
      button.disabled = busy;
      button.setAttribute("aria-disabled", String(busy));
    });
    $("#project-assets-input").disabled = busy || state.assetsUploading;
    $("#asset-upload-submit").disabled = busy || state.assetsUploading;
  }

  function continueActionLabel(operation) {
    if (!operation || !operation.can_continue) return "";
    if (operation.continue_mode === "continue_draft") return "Continue generating ↗";
    if (operation.error_code === "reasoning_limit") return "Continue with Reasoning Off ↗";
    return "Retry with safe settings ↗";
  }

  function setBanner(message, error = false, loading = false, epoch = state.viewEpoch, rawUrl = null, recoveryOp = null) {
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
    const canRecover = Boolean(recoveryOp && recoveryOp.can_continue);
    if (rawUrl || canRecover) {
      const actions = document.createElement("span");
      actions.className = "banner-actions";
      if (rawUrl) {
        const link = document.createElement("a");
        link.href = rawUrl;
        link.target = "_blank";
        link.rel = "noopener";
        link.textContent = "View cut-off draft ↗";
        actions.append(link);
      }
      if (canRecover) {
        const contBtn = document.createElement("button");
        contBtn.type = "button";
        contBtn.className = "button-primary banner-continue-btn";
        contBtn.textContent = continueActionLabel(recoveryOp);
        contBtn.disabled = state.busy;
        contBtn.addEventListener("click", () => continueOperation(recoveryOp));
        actions.append(contBtn);
      }
      banner.append(actions);
    }
  }

  function stopActivityTimer() {
    if (state.activityTimer !== null) {
      clearInterval(state.activityTimer);
      state.activityTimer = null;
    }
  }

  function elapsedLabel(createdAtMs, endAtMs = null) {
    const now = Number.isFinite(endAtMs) ? endAtMs : Date.now();
    const seconds = Math.max(0, Math.floor((now - createdAtMs) / 1000));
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
    const active = ["opening", "submitting", "queued", "running", "reconnecting"].includes(activity.status);
    const label = elapsedLabel(activity.createdAtMs, active ? null : activity.updatedAtMs);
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
      state.recoveryOperation = null;
      const recWrap = $("#activity-recovery");
      if (recWrap) recWrap.hidden = true;
      panel.hidden = true;
      document.body.classList.remove("has-activity");
      syncDocumentTitle();
      return;
    }

    const previous = state.activity;
    const sameActivity = previous && previous.key === next.key && previous.epoch === epoch;
    if (!sameActivity) stopActivityTimer();
    const parsedCreatedAt = next.createdAt ? Date.parse(next.createdAt) : NaN;
    const createdAtMs = Number.isFinite(parsedCreatedAt)
      ? parsedCreatedAt
      : sameActivity ? previous.createdAtMs : null;
    const parsedUpdatedAt = next.updatedAt ? Date.parse(next.updatedAt) : NaN;
    const updatedAtMs = Number.isFinite(parsedUpdatedAt)
      ? parsedUpdatedAt
      : sameActivity ? previous.updatedAtMs : null;
    const activity = { ...(sameActivity ? previous : {}), ...next, epoch, createdAtMs, updatedAtMs };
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
    const recoveryWrap = $("#activity-recovery");
    const continueBtn = $("#activity-continue");
    const partialLink = $("#activity-partial-link");
    const terminalFailure = ["failed", "interrupted"].includes(activity.status);
    const recOp = terminalFailure && activity.recoveryOp && activity.recoveryOp.can_continue
      ? activity.recoveryOp
      : null;
    state.recoveryOperation = recOp;
    const partialUrl = terminalFailure
      ? (activity.partialUrl || (recOp && recOp.has_partial ? "/api/operations/" + encodeURIComponent(recOp.id) + "/partial" : null))
      : null;
    if (recoveryWrap && continueBtn) {
      continueBtn.hidden = !recOp;
      if (recOp) {
        continueBtn.textContent = continueActionLabel(recOp);
        continueBtn.disabled = state.busy;
      }
      if (partialLink) {
        partialLink.hidden = !partialUrl;
        if (partialUrl) partialLink.href = partialUrl;
      }
      recoveryWrap.hidden = !recOp && !partialUrl;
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
    syncDocumentTitle();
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
    if (operation.kind === "source_edit") {
      title = { queued: "Queued · code edit", running: "Saving code edit", succeeded: "Code edit saved", interrupted: "Code edit interrupted" }[operation.status] || "Code edit failed";
      if (operation.status === "running") detail = operation.stage === "saving" ? "Publishing the edited HTML as a child version." : "Checking the edited page in the browser.";
      else if (operation.status === "succeeded") detail = "Saved as a new version with zero model calls.";
    }
    if (operation.kind === "visual_tweak") {
      title = { queued: "Queued · visual tweak", running: "Saving visual tweak", succeeded: "Visual tweak saved", interrupted: "Visual tweak interrupted" }[operation.status] || "Visual tweak failed";
      if (operation.status === "running") detail = operation.stage === "saving" ? "Publishing the tweaked HTML as a child version." : "Applying visual style and copy tweaks.";
      else if (operation.status === "succeeded") detail = "Saved as a new version ($0 model cost).";
    }
    if (operation.kind === "fork") {
      title = { queued: "Queued · branch fork", running: "Forking branch", succeeded: "Branch ready", interrupted: "Fork interrupted" }[operation.status] || "Fork failed";
      if (operation.status === "running") detail = operation.stage === "saving" ? "Saving forked direction and version." : "Preparing the forked branch.";
      else if (operation.status === "succeeded") detail = "Forked into a new direction lane.";
    }
    if (operation.kind === "remix") {
      title = { queued: "Queued · synthesis", running: "Synthesizing hybrid direction", succeeded: "Hybrid direction ready", interrupted: "Synthesis interrupted" }[operation.status] || "Synthesis failed";
      if (operation.status === "running") detail = "Cross-pollinating the two selected directions.";
      else if (operation.status === "succeeded") detail = "Ready to build from the directions grid.";
    }
    setActivity({
      key: "operation:" + projectId + ":" + operation.id,
      operationId: operation.id,
      status: operation.status === "succeeded" ? "ready" : operation.status,
      title,
      detail,
      createdAt: operation.created_at || null,
      updatedAt: operation.updated_at || null,
      recoveryOp: operation.can_continue ? operation : null,
      partialUrl: operation.has_partial ? "/api/operations/" + encodeURIComponent(operation.id) + "/partial" : null,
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

  const PARTIAL_DRAFT_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; form-action 'none'; base-uri 'none'";

  function sanitizePartialDraftHtml(rawCode) {
    const doc = new DOMParser().parseFromString(String(rawCode || ""), "text/html");
    const out = document.implementation.createHTMLDocument("");
    for (const attr of doc.documentElement.attributes) {
      if (!attr.name.toLowerCase().startsWith("on")) out.documentElement.setAttribute(attr.name, attr.value);
    }
    for (const attr of doc.body.attributes) {
      if (!attr.name.toLowerCase().startsWith("on")) out.body.setAttribute(attr.name, attr.value);
    }
    const meta = out.createElement("meta");
    meta.httpEquiv = "Content-Security-Policy";
    meta.content = PARTIAL_DRAFT_CSP;
    const rawStyle = Array.from(doc.querySelectorAll("style"), (s) => s.textContent || "").join("\n")
      .replace(/@import\b[^;]*;?/gi, "")
      .replace(/\burl\(\s*(['"]?)(?!data:|#)[^)]*\1\s*\)/gi, "none");
    const style = out.createElement("style");
    style.textContent = rawStyle;
    out.head.append(meta, style);
    for (const child of doc.body.childNodes) out.body.append(out.importNode(child, true));
    for (const elNode of out.body.querySelectorAll("script, link, base, meta, form, iframe, frame, object, embed, portal, applet, audio, video, source, track")) {
      elNode.remove();
    }
    for (const elNode of out.body.querySelectorAll("*")) {
      for (const attr of [...elNode.attributes]) {
        const lower = attr.name.toLowerCase();
        const val = (attr.value || "").trim();
        if (lower.startsWith("on") || ["srcset", "poster", "ping", "action", "formaction", "background", "xlink:href"].includes(lower)) {
          elNode.removeAttribute(attr.name);
        } else if (lower === "href" && !val.startsWith("#") && !val.toLowerCase().startsWith("data:")) {
          elNode.removeAttribute(attr.name);
        } else if (lower === "style") {
          elNode.setAttribute("style", val.replace(/\burl\(\s*(['"]?)(?!data:|#)[^)]*\1\s*\)/gi, "none"));
        }
      }
      if (elNode.tagName === "IMG") {
        const src = (elNode.getAttribute("src") || "").trim();
        if (!src.toLowerCase().startsWith("data:")) {
          const stand = out.createElement("div");
          stand.textContent = "img · loads after the build";
          stand.setAttribute(
            "style",
            "display:grid;place-items:center;min-height:96px;width:100%;border:1px dashed #9a9a90;background:#efede6;color:#5f6962;font:12px system-ui,sans-serif"
          );
          elNode.replaceWith(stand);
        }
      }
    }
    return "<!doctype html>" + out.documentElement.outerHTML;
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
        $("#build-preview").srcdoc = sanitizePartialDraftHtml(build.code);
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
    if (["directions", "skill", "theme", "source_edit", "visual_tweak", "remix"].includes(operation.kind) || operation.status !== "running") {
      if (state.build && state.build.board && state.build.id === operation.id && operation.status !== "queued") {
        state.board.stop(operation.status === "succeeded" ? "done" : "failed");
      }
      resetBuildView();
      return;
    }
    if (!state.build || state.build.id !== operation.id) {
      resetBuildView();
      state.build = { id: operation.id, acc: {}, current: null, since: 0, serial: 0, code: "", fetching: false, lastPreview: 0, board: ["prototype", "refine", "fork"].includes(operation.kind), thinking: "", thinkSerial: 0, thinkFetching: false };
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
    for (const id of ["preview-empty", "preview-panel", "compare-panel", "source-panel", "canvas-actions", "canvas-meta", "sandbox-note", "preview-error"]) {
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
        $("#build-preview").srcdoc = sanitizePartialDraftHtml(state.build.code);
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
      button.addEventListener("pointerenter", () => prefetchProject(project.id));
      button.addEventListener("focus", () => prefetchProject(project.id));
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
      recent.addEventListener("pointerenter", () => prefetchProject(project.id));
      recent.addEventListener("focus", () => prefetchProject(project.id));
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

  function findBuiltAlternativeForDirection(project, direction) {
    if (!project || !direction) return null;
    return (project.alternatives || []).find(
      (alt) => alt.direction && (alt.direction.id === direction.id || alt.direction.title === direction.title)
        && Array.isArray(alt.revisions) && alt.revisions.length > 0
    ) || null;
  }

  function unbuiltLatestDirections(project) {
    const result = project && project.latest_directions;
    const dirs = (result && Array.isArray(result.directions)) ? result.directions : [];
    return dirs.filter((d) => {
      if (findBuiltAlternativeForDirection(project, d)) return false;
      const b = state.batchOps.get(d.id);
      if (b && ["queued", "running"].includes(b.status)) return false;
      return true;
    });
  }

  function batchStageLabel(entry) {
    if (!entry) return "";
    if (entry.status === "queued") return "Queued";
    if (entry.status === "running") {
      if (entry.stage === "checking") return "Checking…";
      if (entry.stage === "repairing") return "Repairing…";
      if (entry.stage === "saving") return "Saving…";
      return "Generating…";
    }
    if (entry.status === "succeeded") return "Ready · Open ↗";
    return "Failed";
  }

  function drawDirections() {
    const grid = $("#directions-grid");
    const toolsBar = $("#directions-tools");
    const buildAllBtn = $("#build-all-directions-btn");
    const cmpDirsBtn = $("#compare-directions-btn");
    const remixBar = $("#remix-bar");
    grid.replaceChildren();
    const project = state.project;
    const result = project && project.latest_directions;
    const dirs = (result && Array.isArray(result.directions)) ? result.directions : [];
    const unbuiltOriginAlts = (project && Array.isArray(project.alternatives) ? project.alternatives : [])
      .filter((alt) => alt.origin && (!alt.revisions || alt.revisions.length === 0) && !["generating", "failed", "interrupted"].includes(alt.status));
    const builtAlts = (project && Array.isArray(project.alternatives) ? project.alternatives : [])
      .filter((alt) => Array.isArray(alt.revisions) && alt.revisions.length > 0);
    const operationId = project && project.latest_directions_operation_id;
    const unbuiltDirs = operationId ? unbuiltLatestDirections(project) : [];
    const activeBatchCount = Array.from(state.batchOps.values()).filter((b) => ["queued", "running"].includes(b.status)).length;

    if (buildAllBtn) {
      const showBuildAll = Boolean(operationId) && (unbuiltDirs.length >= 2 || activeBatchCount > 0);
      buildAllBtn.hidden = !showBuildAll;
      if (activeBatchCount > 0) {
        buildAllBtn.disabled = true;
        buildAllBtn.textContent = `Building ${activeBatchCount} in parallel…`;
      } else if (showBuildAll) {
        buildAllBtn.disabled = state.busy;
        buildAllBtn.replaceChildren(
          document.createTextNode(unbuiltDirs.length === 3 ? "Build all 3 " : `Build remaining ${unbuiltDirs.length} `)
        );
        const arrow = document.createElement("span");
        arrow.setAttribute("aria-hidden", "true");
        arrow.textContent = "↗";
        buildAllBtn.append(arrow);
      }
    }
    if (cmpDirsBtn) {
      cmpDirsBtn.hidden = builtAlts.length < 2;
      cmpDirsBtn.classList.toggle("is-ready-highlight", builtAlts.length >= 2 && state.batchOps.size > 0);
    }
    if (toolsBar) {
      const totalDirs = dirs.length + (project && project.alternatives ? project.alternatives.length : 0);
      toolsBar.hidden = totalDirs < 2;
    }
    if (remixBar && !remixBar.hidden && window.StudioLineage) {
      window.StudioLineage.mountRemix(remixBar, { project, onSubmitRemix: submitDirectionRemix });
    }

    if (dirs.length === 0 && unbuiltOriginAlts.length === 0) {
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
    for (const alt of unbuiltOriginAlts) {
      grid.append(directionCard(alt.direction, null, alt));
    }
    for (const direction of dirs) grid.append(directionCard(direction, operationId, null));
  }

  function directionCard(direction, operationId, unbuiltAlt = null) {
    const card = document.createElement("article");
    card.className = "direction-card";
    if (unbuiltAlt && unbuiltAlt.origin && window.StudioLineage) {
      const badgeTxt = window.StudioLineage.originBadgeText(unbuiltAlt.origin);
      if (badgeTxt) {
        const ob = document.createElement("span");
        ob.className = "card-origin-badge";
        ob.textContent = badgeTxt;
        card.append(ob);
      }
    }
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
    if (unbuiltAlt) {
      const choose = makeButton("card-choose", "", () => retryAlternative(unbuiltAlt.id));
      const text = document.createElement("span");
      text.textContent = "Build this";
      const arrow = document.createElement("span");
      arrow.textContent = "↗";
      arrow.setAttribute("aria-hidden", "true");
      choose.append(text, arrow);
      footer.append(choose);
    } else if (operationId) {
      const batchEntry = state.batchOps.get(direction.id) || null;
      const builtAlt = findBuiltAlternativeForDirection(state.project, direction);
      const isRunningBatch = Boolean(batchEntry && ["queued", "running"].includes(batchEntry.status));
      const choose = makeButton("card-choose", "", () => chooseDirection(operationId, direction.id));
      if (isRunningBatch || state.busy) {
        choose.disabled = true;
        choose.setAttribute("aria-disabled", "true");
      }
      const text = document.createElement("span");
      text.textContent = isRunningBatch ? batchStageLabel(batchEntry) : "Build this";
      const arrow = document.createElement("span");
      arrow.textContent = "↗";
      arrow.setAttribute("aria-hidden", "true");
      choose.append(text, arrow);
      footer.append(choose);

      if (batchEntry) {
        if (batchEntry.status === "succeeded" || builtAlt) {
          const targetRevId = (builtAlt && builtAlt.revisions[0] && builtAlt.revisions[0].id) || batchEntry.revisionId;
          if (targetRevId) {
            const readyBtn = document.createElement("button");
            readyBtn.type = "button";
            readyBtn.className = "card-batch-badge is-ready";
            readyBtn.textContent = "Ready · Open ↗";
            readyBtn.addEventListener("click", (event) => {
              event.stopPropagation();
              openRevision(targetRevId, false);
            });
            footer.append(readyBtn);
          }
        } else if (["queued", "running"].includes(batchEntry.status)) {
          const pill = document.createElement("span");
          pill.className = "card-batch-badge" + (batchEntry.status === "running" ? " is-running" : "");
          pill.textContent = batchStageLabel(batchEntry);
          footer.append(pill);
        } else if (batchEntry.canContinue && batchEntry.fullOp) {
          const recBtn = document.createElement("button");
          recBtn.type = "button";
          recBtn.className = "card-batch-badge is-failed";
          recBtn.textContent = continueActionLabel(batchEntry.fullOp);
          if (batchEntry.error) recBtn.title = batchEntry.error;
          recBtn.addEventListener("click", (event) => {
            event.stopPropagation();
            continueOperation(batchEntry.fullOp);
          });
          footer.append(recBtn);
        } else {
          const failPill = document.createElement("span");
          failPill.className = "card-batch-badge is-failed";
          failPill.textContent = "Failed";
          if (batchEntry.error) failPill.title = batchEntry.error;
          footer.append(failPill);
        }
      } else if (builtAlt) {
        const badge = document.createElement("button");
        badge.type = "button";
        badge.className = "card-built-badge";
        badge.textContent = "Built · " + builtAlt.revisions.length + "v";
        badge.title = "Open latest built prototype";
        badge.addEventListener("click", (event) => {
          event.stopPropagation();
          const latest = builtAlt.revisions[0];
          if (latest) openRevision(latest.id, false);
        });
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
    if (window.StudioLineage) {
      window.StudioLineage.renderHistoryTree(list, {
        project,
        activeRevisionId: state.activeRevisionId,
        activeAlternativeId: state.activeAlternativeId,
        hooks: {
          onOpenRevision: (revId) => openRevision(revId, false),
          onPrefetchRevision: prefetchRevision,
          onBuildAlternative: retryAlternative,
          onCompareWith: (revId) => openCompareWith(revId),
          onOpenMap: (autoForkRevId) => state.lineageMap && state.lineageMap.open(state.project, state.activeRevisionId, autoForkRevId),
        },
      });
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
    if (state.assetsStudio) {
      state.assetsStudio.renderAssetList(state.project, state.revision);
      return;
    }
    const list = $("#project-assets-list");
    if (!list) return;
    list.replaceChildren();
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
      mp3: "audio/mpeg",
      ogg: "audio/ogg",
      woff2: "font/woff2",
      json: "application/json",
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
    syncDocumentTitle();
    syncAllSliders();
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
    if (state.assetsStudio) {
      state.assetsStudio.renderReferenceStudio(project);
      state.assetsStudio.renderAssetList(project, state.revision);
    }
    if (state.telemetry) state.telemetry.refreshStudyBudget(project.id);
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
    state.projectId = projectId;
    state.showDirections = false;
    state.boardActive = false;
    loadProjectDrafts();
    setAssetUploadStatus("");
    setBusy(false, epoch);
    savePref("studio-project-id", projectId);

    const cached = state.projectCache.get(projectId) || null;
    if (cached) {
      setActivity(null, epoch);
      setBanner("", false, false, epoch);
      state.project = cached;
      state.activeRevisionId = null;
      state.revision = null;
      state.activeAlternativeId = null;
      showProject();
      if (cached.latest_revision_id) {
        openRevision(cached.latest_revision_id, false, { projectId, epoch });
      } else {
        resetStageEmpty();
      }
    } else {
      setTopProgress(true);
    }

    try {
      const project = await api("/api/projects/" + encodeURIComponent(projectId));
      if (epoch !== state.viewEpoch || state.projectId !== projectId) return;
      project.assets = Array.isArray(project.assets) ? project.assets : [];
      cacheSet(state.projectCache, projectId, project, 24);
      const changedLatest = !cached || project.latest_revision_id !== state.activeRevisionId;
      state.project = project;
      showProject();
      if (!project.latest_revision_id) {
        resetStageEmpty();
        syncRouterUrl(false);
      }
      loadProjects().catch(() => {});
      if (epoch !== state.viewEpoch || state.projectId !== projectId) return;
      if (project.latest_revision_id && changedLatest) {
        await openRevision(project.latest_revision_id, false, { projectId, epoch });
      }
      const saved = readActiveOperation(projectId);
      const operations = state.project.operations || [];
      const activeProtoOps = operations.filter((item) => item.kind === "prototype" && ["queued", "running"].includes(item.status));
      if (activeProtoOps.length >= 2) {
        const altById = new Map((state.project.alternatives || []).map((a) => [a.id, a]));
        const items = activeProtoOps.map((op) => {
          const alt = altById.get(op.alternative_id);
          return {
            direction_id: (alt && alt.direction && alt.direction.id) || op.id,
            alternative_id: op.alternative_id,
            operation_id: op.id,
            status: op.status,
          };
        });
        watchBatchOperations(projectId, items, epoch);
      } else {
        const pending = saved && saved.projectId === projectId
          ? saved
          : operations.find((item) => ["queued", "running"].includes(item.status));
        const latestOp = operations[0] || null;
        if (pending) {
          watchOperation({
            id: pending.id,
            kind: pending.kind,
            alternativeId: pending.alternativeId || pending.alternative_id || null,
            slot: pending.slot || null,
            projectId,
            epoch,
          });
        } else if (
          latestOp &&
          (latestOp.status === "interrupted" || (latestOp.status === "failed" && latestOp.can_continue))
        ) {
          presentFailedOperation(latestOp, projectId, epoch);
        } else {
          setActivity(null, epoch);
          setBanner("", false, false, epoch);
        }
      }
    } catch (error) {
      if (epoch === state.viewEpoch && state.projectId === projectId) {
        if (error.status === 404) {
          state.projectCache.delete(projectId);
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
    } finally {
      if (epoch === state.viewEpoch) setTopProgress(false);
    }
  }

  function resetStageEmpty() {
    if (state.compare) state.compare.deactivate();
    if (state.editor) state.editor.deactivate();
    if (state.stage) state.stage.deactivateMatrix();
    $("#board-panel").hidden = true;
    $("#compare-panel").hidden = true;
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

  let frameLoadFallback = null;

  function activeRevisionList() {
    const alt = state.project && (state.project.alternatives || []).find((a) => a.id === state.activeAlternativeId);
    return alt && Array.isArray(alt.revisions) ? alt.revisions : [];
  }

  function updateRevisionStepper() {
    const stepper = $("#rev-stepper");
    const revList = activeRevisionList();
    const revIdx = revList.findIndex((r) => r.id === state.activeRevisionId);
    if (!stepper || revList.length < 2 || revIdx < 0) {
      if (stepper) stepper.hidden = true;
      return;
    }
    const vNum = revList.length - revIdx;
    stepper.hidden = false;
    $("#rev-pos").textContent = "v" + vNum + "/" + revList.length;
    $("#rev-prev").disabled = revIdx >= revList.length - 1;
    $("#rev-next").disabled = revIdx <= 0;
    if (revList[revIdx + 1]) prefetchRevision(revList[revIdx + 1].id);
    if (revList[revIdx - 1]) prefetchRevision(revList[revIdx - 1].id);
  }

  function stepRevision(delta) {
    // delta = -1 -> older (higher index); delta = +1 -> newer (lower index)
    const revList = activeRevisionList();
    const revIdx = revList.findIndex((r) => r.id === state.activeRevisionId);
    if (revIdx < 0) return;
    const nextIdx = revIdx - delta;
    if (nextIdx < 0 || nextIdx >= revList.length) return;
    openRevision(revList[nextIdx].id, false);
  }

  async function openRevision(revisionId, refreshHistory = true, expected = null) {
    const projectId = expected ? expected.projectId : state.projectId;
    const epoch = expected ? expected.epoch : state.viewEpoch;
    const isCurrent = () => epoch === state.viewEpoch && projectId === state.projectId;
    const cached = state.revisionCache.get(revisionId) || null;
    if (!cached) setTopProgress(true);
    try {
      const revision = cached || await api("/api/revisions/" + encodeURIComponent(revisionId));
      cacheSet(state.revisionCache, revision.id, revision, 40);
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
      const revList = activeRevisionList();
      const revIdx = revList.findIndex((r) => r.id === revision.id);
      const vNum = revIdx >= 0 ? revList.length - revIdx : null;
      const showStepper = revList.length >= 2 && revIdx >= 0;
      const vPrefix = !showStepper && vNum ? "v" + vNum + " · " : "";
      $("#revision-label").textContent = shortText(
        vPrefix + (revision.instruction ? revision.instruction : "Starting prototype"),
        76,
      );
      $("#revision-label").title = revision.instruction || "Starting prototype";
      updateRevisionStepper();
      $("#revision-model").textContent = revision.model
        || (revision.kind === "visual_tweak" ? "Live tweak ($0)"
          : String(revision.instruction || "").startsWith("Colors:") ? "Color edit" : "Local edit");
      if (state.telemetry) state.telemetry.renderUsageChip(revision);
      const isBranchPoint = Boolean(window.StudioLineage && window.StudioLineage.hasChildren(state.project, revision.id));
      const branchCue = $("#branch-cue");
      if (branchCue) {
        branchCue.hidden = !isBranchPoint;
        branchCue.textContent = isBranchPoint
          ? "⑂ Viewing an earlier version — applying a change creates a parallel branch alongside newer versions."
          : "";
      }
      const rawHtml = revision.source_html || "";
      $("#source-code").textContent = rawHtml;
      $("#source-code").dataset.lit = "";
      if (state.editor) state.editor.loadRevision(revision);
      if (state.assetsStudio && state.project) state.assetsStudio.renderAssetList(state.project, revision);
      if (state.clearSourceSearch) state.clearSourceSearch();
      const sizeEl = $("#source-size");
      if (sizeEl) {
        const kb = (new Blob([rawHtml]).size / 1024).toFixed(1);
        const lines = rawHtml ? rawHtml.split("\n").length : 0;
        sizeEl.textContent = kb + " KB · " + lines + " lines";
      }
      if (!$("#source-panel").hidden) highlightSource();
      clearTargets();
      if (state.setInspecting) state.setInspecting(false);
      const frame = $("#prototype-frame");
      const wrap = $("#preview-frame-wrap");
      const nextSrc = revision.preview_url + "?v=" + encodeURIComponent(revision.created_at);
      if (frame.getAttribute("src") !== nextSrc) {
        wrap.classList.add("is-loading");
        clearTimeout(frameLoadFallback);
        frameLoadFallback = setTimeout(() => wrap.classList.remove("is-loading"), 2500);
        frame.src = nextSrc;
      }
      $("#export-link").href = revision.export_url;
      state.review = null;
      $("#review-chip").hidden = true;
      loadReview(revision.id);
      if (state.stage && state.stage.isMatrixActive()) {
        state.stage.activateMatrix(revision);
      }
      switchView(state.canvasView === "compare" ? "compare" : "preview");
      const knownInProject = revIdx >= 0;
      if (refreshHistory && !knownInProject && state.projectId) {
        const refreshed = await api("/api/projects/" + encodeURIComponent(projectId));
        if (!isCurrent()) return;
        refreshed.assets = Array.isArray(refreshed.assets) ? refreshed.assets : [];
        cacheSet(state.projectCache, projectId, refreshed, 24);
        state.project = refreshed;
        showProject();
        updateRevisionStepper();
      }
      if (!isCurrent()) return;
      drawHistory();
      syncRouterUrl(false);
      if (window.matchMedia("(max-width: 820px)").matches) {
        $("#prototype-title").scrollIntoView({ block: "start", behavior: "smooth" });
      }
    } catch (error) {
      if (isCurrent()) showToast(error.message);
    } finally {
      if (!cached && isCurrent()) setTopProgress(false);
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
      updateReferencePreview(null);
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
      const handledBudget = state.telemetry && state.telemetry.handleBudgetError(error);
      setActivity({
        key: "request-failed:" + projectId + ":" + hashText(slot),
        status: "failed",
        title: "Request not started",
        detail: error.message,
      }, epoch);
      setBanner(error.message, true, false, epoch);
      if (!handledBudget && epoch === state.viewEpoch && projectId === state.projectId) showToast(error.message);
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

  async function buildAllDirections() {
    const project = state.project;
    const projectId = state.projectId;
    const operationId = project && project.latest_directions_operation_id;
    if (!project || !projectId || !operationId || state.busy) return;
    if (state.assetsUploading) {
      showToast("Wait for the asset upload to finish before starting builds.");
      return;
    }
    const unbuilt = unbuiltLatestDirections(project);
    if (!unbuilt.length) return;
    const epoch = state.viewEpoch;
    const directionIds = unbuilt.map((d) => d.id);
    const palettes = {};
    for (const dirId of directionIds) {
      const edited = state.cardPalettes[operationId + ":" + dirId];
      if (edited) palettes[dirId] = edited;
    }
    const slot = projectId + ":batch:" + operationId + ":" + hashText(directionIds.join(",") + JSON.stringify(palettes));
    const key = idempotencyKey(slot);
    const btn = $("#build-all-directions-btn");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Starting parallel builds…";
    }
    try {
      const payload = await api("/api/projects/" + encodeURIComponent(projectId) + "/alternatives/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": key },
        body: JSON.stringify({
          direction_operation_id: operationId,
          direction_ids: directionIds,
          additional_instruction: "",
          palettes,
        }),
      });
      clearIdempotencyKey(slot);
      const items = Array.isArray(payload.items) ? payload.items : [];
      if (!items.length) return;
      watchBatchOperations(projectId, items, epoch);
    } catch (error) {
      const handledBudget = state.telemetry && state.telemetry.handleBudgetError(error);
      setBanner(error.message, true, false, epoch);
      if (!handledBudget) showToast(error.message);
      drawDirections();
    }
  }

  function syncBatchSummaryActivity(projectId, epoch) {
    if (epoch !== state.viewEpoch || projectId !== state.projectId) return;
    const entries = Array.from(state.batchOps.values());
    if (!entries.length) return;
    const total = entries.length;
    const ready = entries.filter((e) => e.status === "succeeded").length;
    const failed = entries.filter((e) => ["failed", "interrupted"].includes(e.status)).length;
    const active = entries.filter((e) => ["queued", "running"].includes(e.status));
    if (active.length > 0) {
      const msg = `Building ${total} directions in parallel · ${ready} of ${total} ready`;
      setBanner(msg + (ready > 0 ? " — open any finished card while others complete." : "…"), false, true, epoch);
      setActivity({
        key: "batch:" + projectId,
        status: "running",
        title: `Parallel build (${ready}/${total} ready)`,
        detail: ready > 0 ? "You can open or compare finished builds right away." : "Generating standalone HTML prototypes concurrently.",
        createdAt: new Date().toISOString(),
      }, epoch);
    } else {
      if (ready > 0) {
        setBanner(
          ready >= 2
            ? `${ready} directions built in parallel — click Compare built directions ⇄ or open any card.`
            : `${ready} direction built${failed ? ` (${failed} failed)` : ""}.`,
          failed > 0 && ready === 0,
          false,
          epoch
        );
      } else if (failed > 0) {
        const firstErr = entries.find((e) => e.error) || entries.find((e) => ["failed", "interrupted"].includes(e.status));
        const recOp = (entries.find((e) => e.canContinue && e.fullOp) || {}).fullOp || null;
        setBanner(
          (firstErr && firstErr.error) || "Parallel builds stopped before saving.",
          true,
          false,
          epoch,
          recOp && recOp.has_partial ? "/api/operations/" + encodeURIComponent(recOp.id) + "/partial" : null,
          recOp
        );
      }
      const firstRecOp = (entries.find((e) => e.canContinue && e.fullOp) || {}).fullOp || null;
      setActivity({
        key: "batch:" + projectId,
        status: ready > 0 ? "ready" : "failed",
        title: ready > 0 ? `${ready} of ${total} directions ready` : "Parallel build failed",
        detail: ready >= 2 ? "Compare built directions side-by-side or inspect each version." : (failed ? `${failed} build(s) failed.` : "Saved in exploration history."),
        updatedAt: new Date().toISOString(),
        recoveryOp: ready === 0 ? firstRecOp : null,
      }, epoch);
    }
  }

  function watchBatchOperations(projectId, items, epoch) {
    for (const item of items) {
      state.batchOps.set(item.direction_id, {
        directionId: item.direction_id,
        alternativeId: item.alternative_id,
        operationId: item.operation_id,
        status: item.status || "queued",
        stage: null,
        revisionId: null,
        error: null,
      });
    }
    drawDirections();
    syncBatchSummaryActivity(projectId, epoch);

    for (const item of items) {
      const opId = item.operation_id;
      const dirId = item.direction_id;
      if (!opId || state.batchWatchers.has(opId)) continue;
      const bw = { cancelled: false, controller: null };
      state.batchWatchers.set(opId, bw);
      (async () => {
        const isCurrent = () => !bw.cancelled && epoch === state.viewEpoch && projectId === state.projectId;
        while (isCurrent()) {
          try {
            bw.controller = new AbortController();
            const op = await api("/api/operations/" + encodeURIComponent(opId), { signal: bw.controller.signal });
            bw.controller = null;
            if (!isCurrent()) return;
            const prev = state.batchOps.get(dirId) || {};
            const nextEntry = {
              ...prev,
              status: op.status,
              stage: op.stage || null,
              revisionId: (op.result && op.result.revision_id) || prev.revisionId || null,
              error: op.error || null,
              canContinue: Boolean(op.can_continue),
              fullOp: op,
            };
            const changed = prev.status !== nextEntry.status || prev.stage !== nextEntry.stage;
            state.batchOps.set(dirId, nextEntry);
            if (!["queued", "running"].includes(op.status)) {
              if (op.status !== "succeeded") {
                const errCode = op.error_code || (op.result && op.result.error_code);
                if (errCode && state.telemetry) {
                  state.telemetry.handleBudgetError({
                    code: errCode,
                    scope: op.result && op.result.scope,
                    limit_usd_micros: op.result && op.result.limit_usd_micros,
                    available_usd_micros: op.result && op.result.available_usd_micros,
                    detail: op.error || "",
                  });
                }
              } else if (state.router) {
                state.router.broadcast("study-changed", {
                  projectId,
                  revisionId: nextEntry.revisionId,
                });
              }
              await reloadProjectAfterOperation(projectId, epoch);
              if (!isCurrent()) return;
              loadProjects().catch(() => {});
              drawDirections();
              syncBatchSummaryActivity(projectId, epoch);
              return;
            }
            if (changed) {
              drawDirections();
              syncBatchSummaryActivity(projectId, epoch);
            }
            await delay(950);
          } catch (error) {
            bw.controller = null;
            if (!isCurrent() || error.name === "AbortError") return;
            await delay(1500);
          }
        }
      })().finally(() => {
        if (state.batchWatchers.get(opId) === bw) state.batchWatchers.delete(opId);
      });
    }
  }

  function detachWatchers() {
    for (const watcher of state.watchers.values()) {
      watcher.cancelled = true;
      if (watcher.controller) watcher.controller.abort();
    }
    state.watchers.clear();
    for (const bw of state.batchWatchers.values()) {
      bw.cancelled = true;
      if (bw.controller) bw.controller.abort();
    }
    state.batchWatchers.clear();
    state.batchOps.clear();
    clearTimeout(state.skillVerifyTimer);
    resetBuildView();
    state.directionsStream = null;
  }

  async function presentFailedOperation(opSummary, projectId, epoch) {
    let op = opSummary;
    if (op && op.id && (op.has_partial === undefined || (!op.error && op.status === "failed"))) {
      try {
        op = await api("/api/operations/" + encodeURIComponent(op.id));
      } catch {
        op = opSummary;
      }
    }
    if (epoch !== state.viewEpoch || projectId !== state.projectId || !op) return;
    setOperationActivity(op, projectId, epoch);
    const defaultMsg = op.status === "interrupted"
      ? "This operation stopped when the studio restarted."
      : "This operation stopped before a result was saved.";
    setBanner(
      op.error || defaultMsg,
      true,
      false,
      epoch,
      op.has_partial ? "/api/operations/" + encodeURIComponent(op.id) + "/partial" : null,
      op.can_continue ? op : null,
    );
  }

  async function continueOperation(failedOp) {
    if (!failedOp || !failedOp.id || state.busy) return;
    if (state.assetsUploading) {
      showToast("Wait for the asset upload to finish before continuing.");
      return;
    }
    const projectId = state.projectId;
    const epoch = state.viewEpoch;
    if (!projectId) return;
    const slot = projectId + ":continue:" + failedOp.id;
    const key = idempotencyKey(slot);
    const isDraftResume = failedOp.continue_mode === "continue_draft";
    setActivity({
      key: "continue-submit:" + projectId + ":" + failedOp.id,
      status: "submitting",
      title: isDraftResume ? "Resuming cut-off generation" : "Retrying with safe settings",
      detail: isDraftResume
        ? "Continuing HTML output seamlessly from the saved draft."
        : "Applying safe token budget and reasoning settings.",
    }, epoch);
    setBusy(true, epoch);
    setBanner(
      isDraftResume ? "Resuming generation from the saved partial draft…" : "Retrying operation with safe model settings…",
      false,
      true,
      epoch,
    );
    try {
      const payload = await api("/api/operations/" + encodeURIComponent(failedOp.id) + "/continue", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": key },
        body: JSON.stringify({ mode: "auto", boost_tokens: true }),
      });
      const nextOp = {
        id: payload.operation_id,
        kind: payload.kind || failedOp.kind || "prototype",
        alternativeId: payload.alternative_id || failedOp.alternative_id || null,
        projectId,
        slot,
        epoch,
      };
      sessionStorage.setItem(operationStorageKey(projectId), JSON.stringify(nextOp));
      await watchOperation(nextOp);
    } catch (error) {
      setBusy(false, epoch);
      const handledBudget = state.telemetry && state.telemetry.handleBudgetError(error);
      setActivity({
        key: "continue-failed:" + projectId + ":" + failedOp.id,
        status: "failed",
        title: "Could not continue operation",
        detail: error.message,
        recoveryOp: failedOp,
      }, epoch);
      setBanner(
        error.message,
        true,
        false,
        epoch,
        failedOp.has_partial ? "/api/operations/" + encodeURIComponent(failedOp.id) + "/partial" : null,
        failedOp,
      );
      if (!handledBudget && epoch === state.viewEpoch && projectId === state.projectId) {
        showToast(error.message);
      }
    }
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
            const errCode = operation.error_code || (operation.result && operation.result.error_code);
            if (errCode && state.telemetry) {
              state.telemetry.handleBudgetError({
                code: errCode,
                scope: operation.result && operation.result.scope,
                limit_usd_micros: operation.result && operation.result.limit_usd_micros,
                available_usd_micros: operation.result && operation.result.available_usd_micros,
                detail: operation.error || "",
              });
            }
            setBanner(
              operation.error || "This operation stopped before a result was saved.", true, false, epoch,
              operation.has_partial ? "/api/operations/" + encodeURIComponent(operationId) + "/partial" : null,
              operation.can_continue ? operation : null,
            );
            await reloadProjectAfterOperation(projectId, epoch);
            return operation;
          }
          if (state.router) {
            state.router.broadcast("study-changed", {
              projectId,
              revisionId: (operation.result && operation.result.revision_id) || null,
            });
          }
          if (kind === "remix") {
            setBanner("Hybrid direction synthesized. Click Build this on the card to generate it.", false, false, epoch);
            await reloadProjectAfterOperation(projectId, epoch);
            state.showDirections = true;
            syncView();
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
    project.assets = Array.isArray(project.assets) ? project.assets : [];
    cacheSet(state.projectCache, projectId, project, 24);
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
        button.dataset.kind = String(suggestion.kind || "").toLowerCase();
        button.disabled = state.busy;
        button.title = "Click to apply · Shift+Click to edit first";
        const head = document.createElement("span");
        head.className = "next-step-head";
        const kind = document.createElement("span");
        kind.className = "next-step-kind";
        kind.textContent = suggestion.kind;
        const hint = document.createElement("span");
        hint.className = "next-step-fill-hint";
        hint.textContent = "⇧Click to edit";
        head.append(kind, hint);
        const title = document.createElement("b");
        title.textContent = suggestion.title;
        const change = document.createElement("span");
        change.textContent = suggestion.change;
        button.append(head, title, change);
        button.addEventListener("click", (event) => chooseSuggestion(suggestion, event.shiftKey));
        item.append(button);
        return item;
      }));
      return;
    }
    if (revision.suggestions_status === "disabled") {
      retry.hidden = false;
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
          cacheSet(state.revisionCache, revision.id, revision, 40);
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

  function chooseSuggestion(suggestion, editOnly = false) {
    if (state.busy) return;
    clearTargets();
    setField($("#refine-instruction"), suggestion.change);
    if (editOnly) {
      const field = $("#refine-instruction");
      fitField(field);
      field.focus();
      field.setSelectionRange(field.value.length, field.value.length);
      return;
    }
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
    if (state.compare) state.compare.deactivate();
    if (state.editor) state.editor.deactivate();
    if (state.stage) state.stage.deactivateMatrix();
    syncView();
    syncRouterUrl(false);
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
    const recNote = (meta) => {
      if (!meta || !meta.recommendation) return "";
      if (typeof meta.recommendation === "string") return meta.recommendation;
      return meta.recommendation.summary || "";
    };
    const rest = state.providerModels
      .filter((model) => !suggested.includes(model.id))
      .map((model) => ({
        value: model.id,
        label: model.name || model.id,
        group: model.id.includes("/") ? model.id.split("/")[0] : "Models",
        vision: Boolean(model.vision),
        recHint: recNote(model),
      }))
      .sort((a, b) => a.group.localeCompare(b.group) || a.label.localeCompare(b.label));
    state.modelItems = [
      ...suggested.map((id) => {
        const meta = byId.get(id);
        return {
          value: id,
          label: (meta && meta.name) || id,
          group: "Suggested",
          vision: Boolean(meta && meta.vision),
          recHint: recNote(meta),
        };
      }),
      ...rest,
    ];
    state.combos.forEach((combo) => combo.refresh());
  }

  function setupCombo(input, opts = {}) {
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
        if (item.label !== item.value || item.recHint) {
          const id = document.createElement("small");
          id.textContent = [item.label !== item.value ? item.value : "", item.recHint || ""].filter(Boolean).join(" · ");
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
      if (opts && typeof opts.onExplicitPick === "function") {
        opts.onExplicitPick(item);
      }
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

  function unchangedProfileForModels() {
    const snap = state.selectedProfileSnapshot;
    if (!snap || !snap.id) return null;
    if ($("#provider-url").value.trim() !== snap.provider_url) return null;
    if ($("#provider-key").value.trim() || state.clearKeyNext) return null;
    return snap.id;
  }

  function unchangedProfileForTest() {
    const profId = unchangedProfileForModels();
    if (!profId) return null;
    if (selectedModel() !== state.selectedProfileSnapshot.model) return null;
    return profId;
  }

  async function loadProviderModels(forceRefresh = false) {
    const url = $("#provider-url").value.trim();
    const hint = $("#provider-model-hint");
    const urlHint = $("#provider-url-hint");
    const refreshBtn = $("#refresh-models");
    const profileId = unchangedProfileForModels();
    state.providerModels = [];
    fillModelList();
    urlHint.hidden = true;
    hint.textContent = (url || profileId) ? "Loading this provider's models…" : "";
    if (!url && !profileId) return;
    if (refreshBtn) refreshBtn.disabled = true;
    let result;
    try {
      const key = $("#provider-key").value.trim();
      const reqBody = profileId
        ? { profile_id: profileId, refresh: Boolean(forceRefresh) }
        : { provider_url: url, api_key: key || null, refresh: Boolean(forceRefresh) };
      result = await api("/api/provider-models", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(reqBody),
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
    if (state.providerModels.length) refreshModelRecommendation({ autoApply: false });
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

  function formatModelRecSummary(model, rec, applied = false) {
    if (!rec || !model) return "";
    const shortModel = String(model).split("/").pop() || model;
    const tok = Number(rec.code_max_tokens) || 0;
    const tokStr = tok >= 1000 ? Math.round(tok / 1000) + "k tokens" : tok > 0 ? tok + " tokens" : "";
    const r = rec.reasoning_effort ?? "";
    const rStr = r === "none"
      ? "Reasoning Off"
      : r
        ? "Reasoning " + r.charAt(0).toUpperCase() + r.slice(1)
        : "Reasoning Default";
    const tSec = Number(rec.request_timeout) || 0;
    const tStr = tSec > 0 ? tSec + "s timeout" : "";
    const visStr = rec.vision_supported ? "Vision On" : "";
    const parts = [tokStr, rStr, tStr, visStr].filter(Boolean).join(" · ");
    const lead = applied
      ? `Loaded recommended settings for ${shortModel}`
      : `Recommended for ${shortModel}`;
    return parts ? `${lead}: ${parts}` : (rec.summary || lead);
  }

  function syncModelRecButtonState() {
    const bar = $("#settings-model-rec");
    const applyBtn = $("#settings-apply-rec");
    const textEl = $("#settings-model-rec-text");
    const cur = state.currentModelRec;
    if (!bar || !applyBtn || !cur || !cur.rec) return;
    const rec = cur.rec;
    const curTokens = Number.parseInt($("#code-max-tokens").value, 10) || 0;
    const curReasoning = $("#reasoning-effort").value || "";
    const curTimeout = Number.parseInt($("#request-timeout").value, 10) || 0;
    const curVision = $("#vision-supported").checked;

    const recTokens = Number(rec.code_max_tokens) || 0;
    const recReasoning = rec.reasoning_effort != null ? String(rec.reasoning_effort) : "";
    const recTimeout = Number(rec.request_timeout) || 0;
    const recVision = Boolean(rec.vision_supported);

    const coreMismatch = (recTokens > 0 && curTokens !== recTokens) || (curReasoning !== recReasoning);
    const anyMismatch = coreMismatch || (recTimeout > 0 && curTimeout !== recTimeout) || (curVision !== recVision);

    bar.classList.toggle("is-mismatch", coreMismatch);
    applyBtn.classList.toggle("is-recommended-highlight", coreMismatch);
    if (!anyMismatch) {
      applyBtn.disabled = true;
      applyBtn.textContent = "✓ Using recommended";
    } else {
      applyBtn.disabled = false;
      applyBtn.textContent = "Apply recommended";
      if (cur.appliedNote && textEl) {
        cur.appliedNote = false;
        textEl.textContent = formatModelRecSummary(cur.model, rec, false);
      }
    }
  }

  function renderModelRecBar(rec, modelName = selectedModel(), appliedNote = false) {
    const bar = $("#settings-model-rec");
    const textEl = $("#settings-model-rec-text");
    const badgeEl = $("#settings-model-rec-learned");
    const applyBtn = $("#settings-apply-rec");
    const resetBtn = $("#settings-reset-compat");
    if (!bar || !textEl || !applyBtn) return;
    if (!rec || !modelName) {
      state.currentModelRec = null;
      bar.hidden = true;
      bar.classList.remove("is-mismatch");
      return;
    }
    state.currentModelRec = { rec, model: modelName, appliedNote };
    bar.hidden = false;
    textEl.textContent = formatModelRecSummary(modelName, rec, appliedNote);
    textEl.title = [rec.summary, rec.learned_reason].filter(Boolean).join(" — ");
    if (badgeEl) {
      badgeEl.hidden = !rec.learned;
      badgeEl.title = rec.learned_reason || "Learned runtime compatibility override";
    }
    if (resetBtn) {
      resetBtn.hidden = !rec.learned;
    }
    syncModelRecButtonState();
  }

  function applyModelRecToForm(rec, modelName = selectedModel(), announce = true) {
    if (!rec) return;
    if (Number(rec.code_max_tokens) > 0) {
      $("#code-max-tokens").value = Number(rec.code_max_tokens);
      syncTokenPresets();
    }
    if (rec.reasoning_effort !== undefined && rec.reasoning_effort !== null) {
      $("#reasoning-effort").value = String(rec.reasoning_effort);
    }
    if (Number(rec.request_timeout) > 0) {
      $("#request-timeout").value = Number(rec.request_timeout);
    }
    if (typeof rec.vision_supported === "boolean") {
      $("#vision-supported").checked = rec.vision_supported;
    }
    syncMultiplierNotice();
    renderModelRecBar(rec, modelName, announce);
  }

  async function refreshModelRecommendation({ autoApply = false, useSavedSnapshot = false } = {}) {
    const url = $("#provider-url").value.trim();
    const model = selectedModel();
    if (!model) {
      renderModelRecBar(null, "");
      return null;
    }
    if (
      useSavedSnapshot &&
      !autoApply &&
      state.settings &&
      state.settings.model_recommendation &&
      (state.settings.provider_url || "") === url &&
      (state.settings.model || "") === model
    ) {
      renderModelRecBar(state.settings.model_recommendation, model, false);
      return state.settings.model_recommendation;
    }
    const serial = ++state.modelRecReqSerial;
    try {
      const params = new URLSearchParams({ provider_url: url, model });
      const rec = await api("/api/model-recommendations?" + params.toString());
      if (serial !== state.modelRecReqSerial) return null;
      if (selectedModel() !== model || $("#provider-url").value.trim() !== url) return null;
      if (autoApply) {
        applyModelRecToForm(rec, model, true);
      } else {
        renderModelRecBar(rec, model, false);
      }
      return rec;
    } catch {
      if (serial === state.modelRecReqSerial) renderModelRecBar(null, "");
      return null;
    }
  }

  async function resetLearnedModelCompat() {
    const url = $("#provider-url").value.trim();
    const model = selectedModel();
    if (!model) return;
    const btn = $("#settings-reset-compat");
    if (btn) btn.disabled = true;
    try {
      const params = new URLSearchParams({ provider_url: url, model });
      await api("/api/model-compat?" + params.toString(), { method: "DELETE" });
      showToast("Cleared learned compatibility overrides for " + (model.split("/").pop() || model) + ".");
      await refreshModelRecommendation({ autoApply: false });
    } catch (error) {
      showToast(error.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function selectPreset() {
    state.selectedProfileSnapshot = null;
    const preset = presetById($("#provider-preset").value);
    const prevModel = selectedModel();
    if (preset && preset.url) $("#provider-url").value = preset.url;
    if (preset && preset.models.length && !preset.models.includes(prevModel)) {
      $("#provider-model").value = preset.models[0];
    }
    $("#settings-test-result").hidden = true;
    loadProviderModels(false);
    refreshModelRecommendation({ autoApply: selectedModel() !== prevModel });
  }

  function fillSettingsForm() {
    state.selectedProfileSnapshot = null;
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
    if ($("#settings-concurrency")) {
      $("#settings-concurrency").value = state.settings.max_concurrent_builds || 3;
    }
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
    if ($("#auto-suggestions")) $("#auto-suggestions").checked = state.settings.auto_suggestions !== false;
    $("#review-model").value = state.settings.review_model || "";
    syncMultiplierNotice();
    $("#settings-warning").textContent = state.settings.configuration_error || "";
    $("#settings-error").hidden = true;
    $("#settings-test-result").hidden = true;
    $("#provider-url-hint").hidden = true;
    $("#clear-key-button").disabled = !state.settings.key_configured;
    state.clearKeyNext = false;
    refreshModelRecommendation({ autoApply: false, useSavedSnapshot: true });
  }

  async function openSettings() {
    const dialog = $("#settings-dialog");
    const refreshTelemetryUI = () => {
      if (state.telemetry) {
        state.telemetry.refreshProfiles();
        state.telemetry.refreshDailyBudget();
      }
    };
    if (state.settings && Array.isArray(state.settings.presets) && state.settings.presets.length) {
      fillSettingsForm();
      if (!dialog.open) dialog.showModal();
      loadProviderModels(false);
      loadHealthStatus();
      refreshTelemetryUI();
      const beforeUrl = $("#provider-url").value;
      const beforeModel = $("#provider-model").value;
      await loadSettings();
      if (dialog.open && $("#provider-url").value === beforeUrl && $("#provider-model").value === beforeModel) {
        $("#key-state").textContent = state.settings.key_configured ? "Saved on this machine" : "Not configured";
        $("#clear-key-button").disabled = !state.settings.key_configured;
        refreshModelRecommendation({ autoApply: false, useSavedSnapshot: true });
      }
      return;
    }
    await loadSettings();
    fillSettingsForm();
    if (!dialog.open) dialog.showModal();
    loadProviderModels(false);
    loadHealthStatus();
    refreshTelemetryUI();
  }

  async function testSettingsConnection() {
    const button = $("#test-settings-button");
    const box = $("#settings-test-result");
    const profileId = unchangedProfileForTest();
    const url = $("#provider-url").value.trim();
    const model = selectedModel();
    if (!profileId && (!url || !model)) {
      box.textContent = "Enter both an endpoint URL and a model ID before testing.";
      box.classList.add("is-error");
      box.hidden = false;
      return;
    }
    button.disabled = true;
    button.textContent = "Testing…";
    box.classList.remove("is-error");
    box.textContent = "Sending a minimal probe to " + (model || "profile") + "…";
    box.hidden = false;
    try {
      let body;
      if (profileId) {
        body = { profile_id: profileId };
      } else {
        body = {
          provider_url: url,
          model,
          clear_api_key: state.clearKeyNext,
          request_timeout: Math.min(60, Number.parseInt($("#request-timeout").value, 10) || 30),
        };
        const key = $("#provider-key").value;
        if (key) body.api_key = key;
      }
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
      if (state.telemetry) state.telemetry.handleBudgetError(error);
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
      max_concurrent_builds: $("#settings-concurrency")
        ? Math.max(1, Math.min(4, Number.parseInt($("#settings-concurrency").value, 10) || 3))
        : 3,
      vision_supported: $("#vision-supported").checked,
      auto_repair: $("#auto-repair").checked,
      review_enabled: $("#review-enabled").checked,
      auto_improve: $("#auto-improve").checked,
      auto_suggestions: $("#auto-suggestions") ? $("#auto-suggestions").checked : true,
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
      if (state.router) state.router.broadcast("settings-changed");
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

  function syncMultiplierNotice() {
    if (!state.telemetry) return;
    state.telemetry.updateMultiplierHint({
      autoRepair: $("#auto-repair") && $("#auto-repair").checked,
      reviewEnabled: $("#review-enabled") && $("#review-enabled").checked,
      autoImprove: $("#auto-improve") && $("#auto-improve").checked,
      autoSuggestions: !$("#auto-suggestions") || $("#auto-suggestions").checked,
    });
  }

  function syncRouterUrl(replace = false) {
    if (!state.router) return;
    state.router.syncUrl({
      projectId: state.projectId,
      revisionId: state.activeRevisionId,
      showDirections: state.showDirections,
      canvasView: state.canvasView,
      viewportMode: state.viewportMode,
      compareAgainst: state.compareAgainst,
    }, replace);
  }

  function openCompareWith(againstRevisionId = null, initialMode = null) {
    if (!state.project) return;
    state.showDirections = false;
    state.compareAgainst = againstRevisionId;
    syncView();
    switchView("compare", { againstRevisionId, initialMode });
  }

  function switchView(view, opts = {}) {
    state.canvasView = view;
    for (const name of ["preview", "compare", "source", "board"]) {
      $("#" + name + "-panel").hidden = name !== view;
      $("#" + name + "-tab").classList.toggle("active", name === view);
      $("#" + name + "-tab").setAttribute("aria-selected", String(name === view));
    }
    if (view !== "compare" && state.compare) state.compare.deactivate();
    if (view !== "source" && state.editor) state.editor.deactivate();
    if (view !== "preview" && state.stage && state.stage.isMatrixActive()) state.stage.deactivateMatrix();

    const isPreview = view === "preview";
    const isMatrix = isPreview && state.viewportMode === "matrix";
    $("#viewport-controls").hidden = !isPreview;
    $("#zoom-controls").hidden = !isPreview || isMatrix;
    $("#inspect-toggle").hidden = !isPreview || isMatrix;
    if ((!isPreview || isMatrix) && state.setInspecting) state.setInspecting(false);
    if (isPreview) {
      if (isMatrix && state.stage && state.revision) {
        $("#preview-zoom").hidden = true;
        state.stage.activateMatrix(state.revision);
      } else {
        $("#preview-zoom").hidden = false;
        if (state.refitPreview) requestAnimationFrame(() => state.refitPreview());
      }
    }
    if (view === "compare" && state.compare && state.project) {
      state.compare.open({
        projectData: state.project,
        currentRevisionId: state.activeRevisionId,
        againstRevisionId: opts.againstRevisionId !== undefined ? opts.againstRevisionId : state.compareAgainst,
        initialMode: opts.initialMode || null,
      });
    }
    if (view === "source") highlightSource();
    if (view === "board" && state.revision) {
      state.board.showSaved(boardMeta(state.revision.alternative_id), state.revision.source_html);
      requestAnimationFrame(() => state.board.refit());
    }
    syncAllSliders();
    syncRouterUrl(true);
  }

  function updateReferencePreview(file) {
    const chip = $("#ref-preview-chip");
    const thumb = $("#ref-preview-thumb");
    const label = $("#ref-preview-label");
    if (state.refPreviewUrl) {
      URL.revokeObjectURL(state.refPreviewUrl);
      state.refPreviewUrl = null;
    }
    if (!file) {
      chip.hidden = true;
      thumb.removeAttribute("src");
      $("#upload-name").textContent = "＋ Reference image";
      return;
    }
    $("#upload-name").textContent = file.name;
    label.textContent = file.name + " · " + formatFileSize(file.size);
    state.refPreviewUrl = URL.createObjectURL(file);
    thumb.src = state.refPreviewUrl;
    chip.hidden = false;
  }

  function assignFileToInput(input, files) {
    try {
      const dt = new DataTransfer();
      for (const f of files) dt.items.add(f);
      input.files = dt.files;
      input.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    } catch {
      return false;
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
    $("#provider-url").addEventListener("change", () => {
      loadProviderModels(false);
      refreshModelRecommendation({ autoApply: false });
    });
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
        syncModelRecButtonState();
      });
    });
    $("#code-max-tokens").addEventListener("input", () => {
      syncTokenPresets();
      syncModelRecButtonState();
    });
    $("#request-timeout").addEventListener("input", syncModelRecButtonState);
    $("#reasoning-effort").addEventListener("change", syncModelRecButtonState);
    $("#vision-supported").addEventListener("change", syncModelRecButtonState);
    $("#settings-apply-rec").addEventListener("click", () => {
      if (state.currentModelRec && state.currentModelRec.rec) {
        applyModelRecToForm(state.currentModelRec.rec, state.currentModelRec.model, true);
      }
    });
    $("#settings-reset-compat").addEventListener("click", resetLearnedModelCompat);
    $("#activity-continue").addEventListener("click", () => {
      if (state.recoveryOperation) continueOperation(state.recoveryOperation);
    });
    $("#test-settings-button").addEventListener("click", testSettingsConnection);
    state.combos = [
      setupCombo($("#provider-model"), {
        onExplicitPick: (item) => {
          state.lastComboPickedModel = item.value;
          refreshModelRecommendation({ autoApply: true });
        },
      }),
      setupCombo($("#review-model")),
    ];
    $("#provider-model").addEventListener("change", () => {
      const m = selectedModel();
      if (state.lastComboPickedModel && state.lastComboPickedModel === m) {
        state.lastComboPickedModel = "";
        return;
      }
      state.lastComboPickedModel = "";
      refreshModelRecommendation({ autoApply: false });
    });
    $("#provider-model").addEventListener("input", () => {
      if (!selectedModel()) renderModelRecBar(null, "");
    });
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
      syncRouterUrl(false);
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
    $("#back-to-canvas").addEventListener("click", () => {
      state.showDirections = false;
      if (state.boardActive && !state.build && state.activeRevisionId) {
        openRevision(state.activeRevisionId, false);
        return;
      }
      syncView();
      syncRouterUrl(false);
    });
    $("#toggle-remix-btn").addEventListener("click", () => {
      const bar = $("#remix-bar");
      const btn = $("#toggle-remix-btn");
      const opening = bar.hidden;
      bar.hidden = !opening;
      btn.setAttribute("aria-expanded", String(opening));
      if (opening && window.StudioLineage) {
        window.StudioLineage.mountRemix(bar, { project: state.project, onSubmitRemix: submitDirectionRemix });
      }
    });
    $("#build-all-directions-btn").addEventListener("click", buildAllDirections);
    $("#compare-directions-btn").addEventListener("click", () => {
      const built = (state.project && state.project.alternatives || [])
        .filter((a) => Array.isArray(a.revisions) && a.revisions.length > 0);
      if (built.length < 2) return;
      const candId = built[0].revisions[0].id;
      const baseId = built[1].revisions[0].id;
      openRevision(candId, false).then(() => openCompareWith(baseId, "split"));
    });
    $("#open-lineage-map").addEventListener("click", () => {
      if (state.lineageMap && state.project) state.lineageMap.open(state.project, state.activeRevisionId);
    });
    const detailsDialog = $("#details-dialog");
    const openDetails = () => {
      populateDetailsDialog();
      detailsDialog.showModal();
    };
    $("#open-details").addEventListener("click", openDetails);
    $("#open-files").addEventListener("click", openDetails);
    $("#reference-preview").addEventListener("click", openDetails);
    for (const boxId of ["auto-repair", "review-enabled", "auto-improve", "auto-suggestions"]) {
      const cb = $("#" + boxId);
      if (cb) cb.addEventListener("change", syncMultiplierNotice);
    }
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
        updated.assets = Array.isArray(updated.assets) ? updated.assets : [];
        cacheSet(state.projectCache, state.projectId, updated, 24);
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
        const deletedId = state.projectId;
        await api("/api/projects/" + encodeURIComponent(deletedId), { method: "DELETE" });
        state.projectCache.delete(deletedId);
        if (state.router) state.router.broadcast("study-deleted", { projectId: deletedId });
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
    document.addEventListener("fullscreenchange", () => {
      const label = $("#fullscreen-button span");
      if (label) label.textContent = document.fullscreenElement ? "Exit fullscreen" : "Fullscreen";
    });
    $("#rev-prev").addEventListener("click", () => stepRevision(-1));
    $("#rev-next").addEventListener("click", () => stepRevision(1));
    $("#toast").addEventListener("click", hideToast);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) syncDocumentTitle();
    });
    $("#preview-tab").addEventListener("click", () => switchView("preview"));
    $("#compare-tab").addEventListener("click", () => openCompareWith(state.compareAgainst));
    $("#source-tab").addEventListener("click", () => switchView("source"));
    $("#board-tab").addEventListener("click", () => switchView("board"));
    $("#export-snapshot-desktop").addEventListener("click", () => {
      if (state.stage && state.revision) state.stage.exportDesktopPng(state.revision, currentStudySlug());
    });
    $("#export-showcase").addEventListener("click", () => {
      if (!state.stage || !state.revision) return;
      const alt = (state.project && state.project.alternatives || []).find((a) => a.id === state.activeAlternativeId);
      state.stage.openShowcase({
        project: state.project,
        revision: state.revision,
        alternative: alt || null,
        review: state.review || null,
        slug: currentStudySlug(),
      });
    });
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
      const file = $("#reference-image").files[0] || null;
      updateReferencePreview(file);
    });
    $("#ref-preview-clear").addEventListener("click", () => {
      $("#reference-image").value = "";
      updateReferencePreview(null);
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
      if (data.type === "possibility-studio-command" && state.openCommandPalette) {
        state.openCommandPalette();
      }
      if (data.type === "possibility-studio-step-rev" && document.body.dataset.view === "shape") {
        stepRevision(data.delta === 1 ? 1 : -1);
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

  function postToPreview(payload) {
    const frame = $("#prototype-frame");
    if (frame && frame.contentWindow) {
      try { frame.contentWindow.postMessage(payload, "*"); } catch { /* ignore */ }
    }
  }

  function renderTargets() {
    const list = $("#target-list");
    const activeTweakerPath = state.tweaker ? state.tweaker.activePath() : null;
    list.replaceChildren(...state.targets.map((target, index) => {
      const chip = document.createElement("li");
      chip.className = "target-chip" + (activeTweakerPath === target.path ? " is-active" : "");
      const label = document.createElement("span");
      label.textContent = (target.name || target.tag) + (target.text ? ": " + shortText(target.text, 30) : "");
      label.title = target.path + " · click to tweak live";
      label.style.cursor = "pointer";
      label.addEventListener("click", () => {
        if (state.tweaker) {
          state.tweaker.inspectTarget(target);
          renderTargets();
        }
      });
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "×";
      remove.setAttribute("aria-label", "Remove " + (target.name || target.tag));
      remove.addEventListener("click", () => {
        const [removed] = state.targets.splice(index, 1);
        if (state.tweaker && removed) {
          state.tweaker.removePath(removed.path);
          if (state.targets.length > 0 && !state.tweaker.activePath()) {
            state.tweaker.inspectTarget(state.targets[state.targets.length - 1]);
          }
        }
        renderTargets();
      });
      if (state.editor) {
        const jumpCode = document.createElement("button");
        jumpCode.type = "button";
        jumpCode.textContent = "</>";
        jumpCode.title = "Jump to this element in Live Code Studio";
        jumpCode.addEventListener("click", () => {
          switchView("source");
          state.editor.setEditing(true);
          requestAnimationFrame(() => state.editor.jumpToPick(target));
        });
        chip.append(label, jumpCode, remove);
      } else {
        chip.append(label, remove);
      }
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
    if (state.tweaker) state.tweaker.clear(true);
    renderTargets();
  }

  function addTarget(pick) {
    if (typeof pick.path !== "string" || !pick.path) return;
    const existing = state.targets.find((item) => item.path === pick.path);
    if (existing) {
      if (pick.computed && typeof pick.computed === "object") existing.computed = pick.computed;
      if (state.tweaker) state.tweaker.inspectTarget(existing);
      renderTargets();
      return;
    }
    if (state.targets.length >= MAX_TARGETS) {
      showToast("Pick up to " + MAX_TARGETS + " parts. Remove one to add another.");
      return;
    }
    const newTarget = {
      name: String(pick.name || "").slice(0, 100),
      tag: String(pick.tag || "").slice(0, 30),
      path: pick.path.slice(0, 300),
      text: String(pick.text || "").slice(0, 120),
      computed: (pick.computed && typeof pick.computed === "object") ? pick.computed : null,
    };
    state.targets.push(newTarget);
    if (state.tweaker) state.tweaker.inspectTarget(newTarget);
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
      const isMatrix = mode === "matrix";
      const preset = VIEWPORTS[mode];
      document.querySelectorAll("#viewport-controls [data-vp]").forEach((button) => {
        const active = button.dataset.vp === mode;
        button.classList.toggle("active", active);
        button.setAttribute("aria-pressed", String(active));
      });
      flipButton.disabled = !preset;
      flipButton.setAttribute("aria-pressed", String(Boolean(preset && state.viewportFlipped)));

      if (isMatrix) {
        scroller.hidden = true;
        $("#zoom-controls").hidden = true;
        $("#inspect-toggle").hidden = true;
        if (state.setInspecting) state.setInspecting(false);
        badge.textContent = "1280 · 768 · 390 live matrix";
        badge.hidden = false;
        if (state.stage && state.revision && state.canvasView === "preview") {
          state.stage.activateMatrix(state.revision);
        }
        syncAllSliders();
        syncRouterUrl(true);
        return;
      }

      if (state.stage && state.stage.isMatrixActive()) state.stage.deactivateMatrix();
      scroller.hidden = false;
      if (state.canvasView === "preview") {
        $("#zoom-controls").hidden = false;
        $("#inspect-toggle").hidden = false;
      }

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
      syncAllSliders();
      syncRouterUrl(true);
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
    let lastWheelZoom = 0;
    scroller.addEventListener("wheel", (event) => {
      if (!(event.ctrlKey || event.metaKey)) return;
      event.preventDefault();
      const now = performance.now();
      if (now - lastWheelZoom < 90) return;
      lastWheelZoom = now;
      if (event.deltaY < 0) stepIn();
      else if (event.deltaY > 0) stepOut();
    }, { passive: false });
    state.zoom = { stepIn, stepOut, resetZoom, setViewport(nextMode) {
      state.viewportMode = nextMode;
      state.viewportFlipped = false;
      autoFit = nextMode !== "fill";
      if (nextMode === "fill") zoom = 1;
      apply();
    }, flip() {
      if (!VIEWPORTS[state.viewportMode]) return;
      state.viewportFlipped = !state.viewportFlipped;
      autoFit = true;
      apply();
    } };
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
    } else if (review && review.status === "failed" && review.error_code && review.id && !state.notifiedFailedReviews.has(review.id)) {
      state.notifiedFailedReviews.add(review.id);
      if (state.telemetry) {
        state.telemetry.handleBudgetError({
          code: review.error_code,
          detail: review.error || "",
        });
      }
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
      chip.textContent = review.error_code ? "Review blocked by budget · retry" : "Review failed · retry";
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

    const levelSwitch = dialog.querySelector(".level-switch");
    const levelButtons = [...dialog.querySelectorAll("[data-level]")];
    const markLevel = () => {
      levelButtons.forEach((button) => button.setAttribute("aria-checked", String(button.dataset.level === level)));
      if (levelSwitch) levelSwitch.dataset.activeLevel = level;
      syncAllSliders();
    };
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
        if (event.code && state.telemetry) {
          state.telemetry.handleBudgetError({
            code: event.code,
            scope: event.scope || null,
            limit_usd_micros: event.limit_usd_micros,
            available_usd_micros: event.available_usd_micros,
            detail: event.message || "",
          });
        }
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
      const studyBriefProjectId = mode === "brief" && target === $("#details-project-brief") && state.projectId
        ? state.projectId
        : undefined;
      try {
        const response = await fetch("/api/enhance", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            text,
            mode,
            level,
            revision_id: mode === "edit" ? state.activeRevisionId : undefined,
            project_id: studyBriefProjectId,
          }),
          signal: controller.signal,
        });
        if (!response.ok) {
          const payload = await response.json().catch(() => ({}));
          const err = new Error(typeof payload.detail === "string" ? payload.detail : "The enhancer request failed (" + response.status + ").");
          if (payload && typeof payload === "object") {
            err.code = payload.code || null;
            err.scope = payload.scope || null;
            err.limit_usd_micros = payload.limit_usd_micros;
            err.available_usd_micros = payload.available_usd_micros;
            err.detail = payload.detail || "";
          }
          if (state.telemetry) state.telemetry.handleBudgetError(err);
          throw err;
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
    $("#enhance-study-brief").addEventListener("click", () => open($("#details-project-brief"), "brief"));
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

  function resetSkillVerifyUI() {
    clearTimeout(state.skillVerifyTimer);
    const statusEl = $("#skill-verify-status");
    const summaryEl = $("#skill-verify-summary");
    const checksEl = $("#skill-verify-checks");
    const wrapEl = $("#skill-verify-preview-wrap");
    const frameEl = $("#skill-verify-frame");
    const btnEl = $("#skill-verify-btn");
    const hintEl = $("#skill-recipe-hint");
    if (statusEl) {
      statusEl.hidden = true;
      statusEl.className = "lineage-kind-tag";
      statusEl.textContent = "";
    }
    if (summaryEl) {
      summaryEl.hidden = true;
      summaryEl.textContent = "";
    }
    if (checksEl) {
      checksEl.hidden = true;
      checksEl.replaceChildren();
    }
    if (wrapEl) wrapEl.hidden = true;
    if (frameEl) frameEl.removeAttribute("src");
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = "Test skill ↗";
    }
    if (hintEl) {
      hintEl.textContent = "Untested recipe. Edit SKILL.md below if you want, save, then download the bundle.";
    }
  }

  function formatSkillVerifyCheckPills(v) {
    const pills = [];
    const checks = v && v.checks && typeof v.checks === "object" ? v.checks : null;
    if (checks) {
      for (const [k, val] of Object.entries(checks)) {
        if (val == null) continue;
        const label = k.replace(/_/g, " ");
        if (typeof val === "boolean") {
          pills.push(`${val ? "✓" : "✕"} ${label}`);
        } else if (typeof val === "string" || typeof val === "number") {
          pills.push(`${label}: ${val}`);
        } else if (typeof val === "object") {
          if (typeof val.passed === "boolean") {
            pills.push(`${val.passed ? "✓" : "✕"} ${label}`);
          } else if (typeof val.ok === "boolean") {
            pills.push(`${val.ok ? "✓" : "✕"} ${label}`);
          } else if (val.status) {
            pills.push(`${label}: ${val.status}`);
          }
        }
      }
    }
    if (v && v.review && v.review.score != null) {
      pills.push(`Review: ${Number(v.review.score).toFixed(1)}/10 (${v.review.verdict || "graded"})`);
    }
    return pills.slice(0, 10);
  }

  function renderSkillVerification(v) {
    if (!v) return;
    const statusEl = $("#skill-verify-status");
    const summaryEl = $("#skill-verify-summary");
    const checksEl = $("#skill-verify-checks");
    const wrapEl = $("#skill-verify-preview-wrap");
    const frameEl = $("#skill-verify-frame");
    const btnEl = $("#skill-verify-btn");
    const hintEl = $("#skill-recipe-hint");
    const running = ["pending", "running"].includes(v.status);

    if (statusEl) {
      statusEl.hidden = false;
      statusEl.className =
        "lineage-kind-tag" +
        (v.status === "passed" ? " is-pass" : ["failed", "error"].includes(v.status) ? " is-fail" : "");
      statusEl.textContent =
        {
          pending: "Queued…",
          running: "Testing skill…",
          passed: "✓ Verified",
          failed: "✕ Check failed",
          error: "✕ Error",
        }[v.status] || v.status;
    }
    if (hintEl && v.status === "passed") {
      hintEl.textContent = "Verified recipe — built and checked on a fresh subject. Edit SKILL.md or download the bundle.";
    }
    if (btnEl) {
      btnEl.disabled = running;
      btnEl.textContent = running ? "Testing skill…" : "Test skill ↗";
    }
    const summaryTxt =
      v.error ||
      v.summary ||
      (running ? "Generating a fresh standalone prototype from SKILL.md and running check_page.py + browser checks…" : "");
    if (summaryEl) {
      summaryEl.textContent = summaryTxt;
      summaryEl.hidden = !summaryTxt;
    }
    const pills = formatSkillVerifyCheckPills(v);
    if (checksEl) {
      checksEl.replaceChildren(...pills.map((txt) => element("li", "", txt)));
      checksEl.hidden = pills.length === 0;
    }
    if (wrapEl && frameEl) {
      if (v.has_preview && v.preview_url) {
        wrapEl.hidden = false;
        const nextSrc = v.preview_url + (v.updated_at ? "?v=" + encodeURIComponent(v.updated_at) : "");
        if (frameEl.getAttribute("src") !== nextSrc) frameEl.src = nextSrc;
      } else {
        wrapEl.hidden = true;
        frameEl.removeAttribute("src");
      }
    }
  }

  function pollSkillVerification(verificationId, skillId) {
    clearTimeout(state.skillVerifyTimer);
    state.skillVerifyTimer = setTimeout(async () => {
      if (!state.skill || state.skill.id !== skillId || !$("#skill-dialog").open) return;
      try {
        const item = await api("/api/skill-verifications/" + encodeURIComponent(verificationId));
        if (!state.skill || state.skill.id !== skillId || !$("#skill-dialog").open) return;
        renderSkillVerification(item);
        if (["pending", "running"].includes(item.status)) {
          pollSkillVerification(verificationId, skillId);
        }
      } catch {
        // Ignore transient poll errors while modal stays open
      }
    }, 1300);
  }

  async function loadLatestSkillVerification(skillId) {
    try {
      const res = await api("/api/skills/" + encodeURIComponent(skillId) + "/verifications");
      if (!state.skill || state.skill.id !== skillId) return;
      const list = Array.isArray(res.verifications) ? res.verifications : [];
      if (!list.length) return;
      const latest = list[0];
      renderSkillVerification(latest);
      if (["pending", "running"].includes(latest.status)) {
        pollSkillVerification(latest.id, skillId);
      }
    } catch {
      // Verification history is optional when opening skill
    }
  }

  async function runSkillVerification() {
    if (!state.skill) return;
    const skillId = state.skill.id;
    const brief = ($("#skill-verify-brief") && $("#skill-verify-brief").value.trim()) || "";
    const runReview = Boolean($("#skill-verify-review") && !$("#skill-verify-review").disabled && $("#skill-verify-review").checked);
    const btnEl = $("#skill-verify-btn");
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = "Starting test…";
    }
    try {
      const res = await api("/api/skills/" + encodeURIComponent(skillId) + "/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ brief, run_review: runReview }),
      });
      const verId = res.verification_id || res.id;
      renderSkillVerification({
        id: verId,
        skill_id: skillId,
        status: res.status || "pending",
        brief: res.brief || brief,
        summary: "",
        checks: null,
        has_preview: false,
      });
      if (verId) pollSkillVerification(verId, skillId);
    } catch (error) {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = "Test skill ↗";
      }
      if (!(state.telemetry && state.telemetry.handleBudgetError(error))) {
        showToast(error.message);
      }
    }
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
    $("#skill-verify-btn").addEventListener("click", runSkillVerification);
    dialog.addEventListener("close", () => {
      clearTimeout(state.skillVerifyTimer);
      const frameEl = $("#skill-verify-frame");
      if (frameEl) frameEl.removeAttribute("src");
    });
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
      resetSkillVerifyUI();
      const revCheck = $("#skill-verify-review");
      if (revCheck) {
        const canVision = Boolean(state.settings.vision_supported || state.settings.review_model);
        revCheck.disabled = !canVision;
        if (!canVision) revCheck.checked = false;
      }
      if (!$("#skill-dialog").open) $("#skill-dialog").showModal();
      loadLatestSkillVerification(skill.id);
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
    const hud = $("#inspect-hud");
    let inspecting = false;

    function tellFrame() {
      const frame = $("#prototype-frame");
      if (frame.contentWindow) frame.contentWindow.postMessage({ type: "possibility-studio-inspect", on: inspecting }, "*");
    }

    $("#prototype-frame").addEventListener("load", () => {
      clearTimeout(frameLoadFallback);
      $("#preview-frame-wrap").classList.remove("is-loading");
      tellFrame();
    });

    function setInspecting(on) {
      inspecting = on;
      tellFrame();
      toggle.setAttribute("aria-pressed", String(on));
      if (hud) hud.hidden = !on;
    }
    state.setInspecting = setInspecting;

    toggle.addEventListener("click", () => setInspecting(!inspecting));
    $("#inspect-hud-exit").addEventListener("click", () => setInspecting(false));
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
      if (state.router) state.router.broadcast("theme-changed", { theme: next });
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
    const focusLabel = $("#focus-button span");
    if (focusLabel) focusLabel.textContent = on ? "Exit focus" : "Focus";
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
      const payload = Object.assign({ type: "possibility-studio-theme" }, data);
      const wins = new Set();
      const frame = $("#prototype-frame");
      if (frame && frame.contentWindow) wins.add(frame.contentWindow);
      if (state.stage) state.stage.getMatrixWindows().forEach((w) => wins.add(w));
      if (state.compare) state.compare.getPreviewWindows().forEach((w) => wins.add(w));
      if (state.editor) state.editor.getPreviewWindows().forEach((w) => wins.add(w));
      wins.forEach((win) => { try { win.postMessage(payload, "*"); } catch { /* ignore */ } });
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

    const widthTip = $("#panel-width-tip");
    const setWidth = (px, save) => {
      const width = Math.max(PANEL_MIN, Math.min(Math.floor(innerWidth / 2), Math.round(px)));
      body.style.setProperty("--panel-w", width + "px");
      if (widthTip) widthTip.textContent = width + "px";
      if (save) savePref("studio-panel-w", String(width));
    };
    const setFolded = (on) => {
      body.classList.toggle("panel-folded", on);
      fold.setAttribute("aria-expanded", String(!on));
      const label = on ? "Unfold the tool panel" : "Fold the tool panel";
      fold.setAttribute("aria-label", label);
      fold.title = label + " (" + MOD_GLYPH + "\\)";
      savePref("studio-panel-folded", on ? "1" : "0");
      syncAllSliders();
    };
    const setSnap = (snap) => {
      body.dataset.snap = snap;
      savePref("studio-sheet-snap", snap);
      if (snap === "peek") setTab("edit");
    };
    const setTab = (name) => {
      for (const tab of document.querySelectorAll(".panel-tab")) {
        const on = tab.dataset.tab === name;
        tab.classList.toggle("active", on);
        tab.setAttribute("aria-selected", String(on));
        $("#panel-" + tab.dataset.tab).hidden = !on;
      }
      syncAllSliders();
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
      toggleFold() { setFolded(!body.classList.contains("panel-folded")); },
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
      if (!narrowQuery.matches) body.classList.add("is-resizing-panel");
      if (widthTip) widthTip.textContent = panel.offsetWidth + "px";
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
      body.classList.remove("is-resizing-panel");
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

  function setupSliders() {
    document.querySelectorAll(".seg-group").forEach((group) => {
      const slider = document.createElement("span");
      slider.className = "seg-slider";
      slider.setAttribute("aria-hidden", "true");
      group.prepend(slider);
      const update = () => {
        const active = group.querySelector("[aria-selected='true'], [aria-checked='true']") || group.querySelector(".active");
        if (!active || active.offsetWidth === 0 || group.offsetParent === null) {
          group.classList.remove("has-slider");
          slider.style.setProperty("--seg-o", "0");
          return;
        }
        group.classList.add("has-slider");
        slider.style.setProperty("--seg-x", active.offsetLeft + "px");
        slider.style.setProperty("--seg-w", active.offsetWidth + "px");
        slider.style.setProperty("--seg-o", "1");
      };
      state.sliderUpdaters.push(update);
      if (window.ResizeObserver) new ResizeObserver(update).observe(group);
      requestAnimationFrame(update);
    });
  }

  function setupBriefDropAndPaste() {
    const form = $("#create-project-form");
    const refInput = $("#reference-image");
    const assetsInput = $("#initial-assets");
    const REF_TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);
    let dragDepth = 0;

    const attachDropped = (fileList) => {
      const files = Array.from(fileList || []);
      if (!files.length) return;
      const images = files.filter((f) => REF_TYPES.has(f.type));
      const others = files.filter((f) => !REF_TYPES.has(f.type));
      if (images.length === 1 && !others.length && !refInput.files.length) {
        if (assignFileToInput(refInput, [images[0]])) {
          showToast("Attached " + images[0].name + " as visual reference.");
        }
        return;
      }
      const existing = Array.from(assetsInput.files || []);
      if (assignFileToInput(assetsInput, [...existing, ...files])) {
        showToast("Attached " + files.length + (files.length === 1 ? " file" : " files") + " to this study.");
      }
    };

    form.addEventListener("dragenter", (event) => {
      if (!event.dataTransfer || !Array.from(event.dataTransfer.types || []).includes("Files")) return;
      event.preventDefault();
      dragDepth += 1;
      form.classList.add("is-dragover");
    });
    form.addEventListener("dragover", (event) => {
      if (!event.dataTransfer || !Array.from(event.dataTransfer.types || []).includes("Files")) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
    });
    form.addEventListener("dragleave", () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) form.classList.remove("is-dragover");
    });
    form.addEventListener("drop", (event) => {
      dragDepth = 0;
      form.classList.remove("is-dragover");
      if (!event.dataTransfer || !event.dataTransfer.files || !event.dataTransfer.files.length) return;
      event.preventDefault();
      attachDropped(event.dataTransfer.files);
    });

    $("#project-brief").addEventListener("paste", (event) => {
      const items = Array.from((event.clipboardData && event.clipboardData.items) || []);
      const imgItem = items.find((item) => item.kind === "file" && REF_TYPES.has(item.type));
      if (!imgItem) return;
      const blob = imgItem.getAsFile();
      if (!blob) return;
      event.preventDefault();
      const ext = blob.type.split("/")[1] || "png";
      const named = new File([blob], "pasted-reference." + ext, { type: blob.type });
      if (assignFileToInput(refInput, [named])) {
        showToast("Attached pasted image as visual reference.");
      }
    });
  }

  function setupSourceSearch() {
    const input = $("#source-search");
    const countEl = $("#source-match-count");
    const prevBtn = $("#source-find-prev");
    const nextBtn = $("#source-find-next");
    const code = $("#source-code");
    let hits = [];
    let activeIdx = -1;

    const focusHit = (index) => {
      if (!hits.length) return;
      activeIdx = (index + hits.length) % hits.length;
      hits.forEach((mark, i) => mark.classList.toggle("is-active", i === activeIdx));
      hits[activeIdx].scrollIntoView({ block: "center", behavior: "smooth" });
      countEl.textContent = (activeIdx + 1) + " / " + hits.length;
    };

    const runSearch = () => {
      const raw = (state.revision && state.revision.source_html) || "";
      const query = input.value;
      hits = [];
      activeIdx = -1;
      if (!query) {
        countEl.hidden = true;
        prevBtn.hidden = true;
        nextBtn.hidden = true;
        code.textContent = raw;
        code.dataset.lit = "";
        if (!$("#source-panel").hidden) highlightSource();
        return;
      }
      const lowerRaw = raw.toLowerCase();
      const lowerQ = query.toLowerCase();
      const frag = document.createDocumentFragment();
      let pos = 0;
      let found = 0;
      const MAX_HITS = 400;
      while (found < MAX_HITS) {
        const at = lowerRaw.indexOf(lowerQ, pos);
        if (at < 0) break;
        if (at > pos) frag.append(document.createTextNode(raw.slice(pos, at)));
        const mark = document.createElement("mark");
        mark.className = "source-hit";
        mark.textContent = raw.slice(at, at + query.length);
        frag.append(mark);
        hits.push(mark);
        pos = at + query.length;
        found += 1;
      }
      if (pos < raw.length) frag.append(document.createTextNode(raw.slice(pos)));
      code.replaceChildren(frag);
      code.dataset.lit = "search";
      countEl.hidden = false;
      prevBtn.hidden = hits.length < 2;
      nextBtn.hidden = hits.length < 2;
      if (!hits.length) {
        countEl.textContent = "0 matches";
      } else {
        focusHit(0);
      }
    };

    let timer = null;
    input.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(runSearch, 90);
    });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && hits.length) {
        event.preventDefault();
        focusHit(activeIdx + (event.shiftKey ? -1 : 1));
      } else if (event.key === "Escape") {
        input.value = "";
        runSearch();
        input.blur();
      }
    });
    prevBtn.addEventListener("click", () => focusHit(activeIdx - 1));
    nextBtn.addEventListener("click", () => focusHit(activeIdx + 1));
    state.clearSourceSearch = () => {
      input.value = "";
      hits = [];
      activeIdx = -1;
      countEl.hidden = true;
      prevBtn.hidden = true;
      nextBtn.hidden = true;
    };
  }

  function setupCommandPalette() {
    const dialog = $("#command-dialog");
    const input = $("#command-input");
    const list = $("#command-list");
    let items = [];
    let active = 0;

    const buildCommands = () => {
      const cmds = [];
      const inShape = document.body.dataset.view === "shape";
      const hasProject = Boolean(state.project);

      if (inShape) {
        cmds.push(
          { group: "Canvas", label: "Preview view", hint: "Show runnable prototype", run: () => switchView("preview") },
          { group: "Canvas", label: "Compare studio (Curtain / Split / Diff)", hint: "Side-by-side live wipe & semantic diff", kbd: "C", run: () => openCompareWith(state.compareAgainst) },
          { group: "Canvas", label: "Live Code studio", hint: "Edit HTML/CSS/JS live & save as child version", kbd: MOD_GLYPH + "E", run: () => { switchView("source"); if (state.editor) state.editor.setEditing(true); } },
          { group: "Canvas", label: "Build board", hint: "Tokens, palette, and components", run: () => switchView("board") },
          { group: "Canvas", label: "Point at a part", hint: "Target an element for edits", kbd: "Alt+I", run: () => $("#inspect-toggle").click() },
          { group: "Canvas", label: document.body.classList.contains("focus-mode") ? "Exit focus mode" : "Enter focus mode", hint: "Distraction-free canvas", kbd: "F", run: () => setFocus(!document.body.classList.contains("focus-mode")) },
          { group: "Canvas", label: "Viewport: Responsive Matrix (1280 + 768 + 390)", hint: "Simultaneous 3-device live stage wall", kbd: "M", run: () => { switchView("preview"); state.zoom && state.zoom.setViewport("matrix"); } },
          { group: "Canvas", label: "Viewport: Fill stage", hint: "Responsive full width", run: () => { switchView("preview"); state.zoom && state.zoom.setViewport("fill"); } },
          { group: "Canvas", label: "Viewport: Desktop 1280×800", hint: "Standard desktop frame", run: () => { switchView("preview"); state.zoom && state.zoom.setViewport("desktop"); } },
          { group: "Canvas", label: "Viewport: Tablet 768×1024", hint: "Tablet frame", run: () => { switchView("preview"); state.zoom && state.zoom.setViewport("tablet"); } },
          { group: "Canvas", label: "Viewport: Phone 390×844", hint: "Mobile frame", run: () => { switchView("preview"); state.zoom && state.zoom.setViewport("phone"); } },
          { group: "Canvas", label: "Flip portrait / landscape", hint: "Rotate device viewport", run: () => { switchView("preview"); state.zoom && state.zoom.flip(); } },
          { group: "Canvas", label: "Toggle fullscreen", hint: "Expand stage to full screen", run: () => $("#fullscreen-button").click() },
        );
        cmds.push(
          { group: "Tools", label: "Edit panel", hint: "Refine instructions & suggestions", run: () => state.panel && state.panel.show("edit") },
          { group: "Tools", label: "Colors panel", hint: "Live palette & OKLCH color editor", run: () => { state.panel && state.panel.show("colors"); $("#panel-tab-colors").click(); } },
          { group: "Tools", label: "Report panel", hint: "Implementation claims & browser checks", run: () => state.panel && state.panel.show("report") },
          { group: "Tools", label: document.body.classList.contains("panel-folded") ? "Unfold tool panel" : "Fold tool panel", hint: "Expand canvas space", kbd: MOD_GLYPH + "\\", run: () => state.panel && state.panel.toggleFold() },
          { group: "Tools", label: "Independent visual review", hint: "Grade screenshots against criteria", run: () => openReview() },
          { group: "Tools", label: "Back to directions", hint: "View, synthesize, or generate directions", run: () => $("#back-to-directions").click() },
          { group: "Tools", label: "Share live link (Tailnet / here.now)", hint: "Copy revocable studio URL or publish instant public site", run: () => state.share && state.share.open() },
          { group: "Tools", label: "Showcase presentation card", hint: "2× Retina board with palette, desktop & mobile", run: () => $("#export-showcase").click() },
          { group: "Tools", label: "Export 2× PNG snapshot", hint: "Crisp 2560 × 1600 capture", run: () => $("#export-snapshot-desktop").click() },
          { group: "Tools", label: "Export HTML file", hint: "Standalone runnable page", run: () => $("#export-link").click() },
          { group: "Tools", label: "Export skill bundle", hint: "Reusable style & build skill", run: () => openSkillExport() },
          { group: "Tools", label: "Export project handoff", hint: "Zip for developers & coding agents", run: () => openProjectExport() },
        );
      }

      if (hasProject) {
        if (state.project && state.project.latest_directions_operation_id && unbuiltLatestDirections(state.project).length >= 2) {
          cmds.push({
            group: "Tools",
            label: "Build all directions in parallel",
            hint: "Generate runnable prototypes for unbuilt directions concurrently",
            run: () => buildAllDirections(),
          });
        }
        cmds.push(
          { group: "Tools", label: "Spatial lineage map & branches", hint: "Visual DAG, forks & direction synthesis", kbd: "G", run: () => state.lineageMap && state.lineageMap.open(state.project, state.activeRevisionId) },
          { group: "Tools", label: "Study details, reference & files", hint: "Edit title, reference image, quota & assets", run: () => $("#open-details").click() },
          { group: "Tools", label: "Token & spend usage ledger", hint: "Metered token counts & cost breakdown", run: () => state.telemetry && state.telemetry.openUsageLedger(state.projectId) },
          { group: "Tools", label: "Export portable study archive (.zip)", hint: "Backup all versions, branches & media", run: () => state.router && state.router.exportStudyArchive(state.projectId, currentStudySlug()) },
        );
        const revList = activeRevisionList();
        revList.forEach((rev, index) => {
          const vNum = revList.length - index;
          cmds.push({
            group: "Versions in this direction",
            label: "v" + vNum + " · " + shortText(rev.instruction || "Starting prototype", 56),
            hint: [rev.id === state.activeRevisionId ? "Current" : "", relativeTime(rev.created_at)].filter(Boolean).join(" · "),
            run: () => openRevision(rev.id, false),
          });
        });
      }

      if (state.telemetry) {
        const roles = state.telemetry.getRoles();
        for (const prof of state.telemetry.getProfiles()) {
          cmds.push({
            group: "Provider profiles",
            label: "Use Main profile: " + prof.name,
            hint: (roles.main === prof.id ? "Active Main · " : "") + prof.model,
            run: () => state.telemetry.assignMainProfile(prof.id).then(() => showToast(`Switched Main role to ${prof.name}.`)),
          });
        }
      }

      cmds.push(
        { group: "Studio", label: "New exploration", hint: "Start a fresh brief", run: () => showWelcome() },
        { group: "Studio", label: "Import study archive (.zip)", hint: "Restore a portable study backup", run: () => state.router && state.router.triggerImport() },
        { group: "Studio", label: "Toggle Light / Dark theme", hint: "Switch archival paper or dark slate", run: () => $("#theme-toggle").click() },
        { group: "Studio", label: "Provider settings & profiles", hint: "Models, roles, pricing & spend caps", run: () => openSettings() },
        { group: "Studio", label: "Keyboard shortcuts", hint: "View all quick keys", kbd: "?", run: () => $("#shortcuts-dialog").showModal() },
      );

      for (const project of state.projects || []) {
        const revs = Number(project.revision_count ?? 0);
        cmds.push({
          group: "Studies",
          label: project.title,
          hint: [project.id === state.projectId ? "Open now" : "", revs ? revs + (revs === 1 ? " version" : " versions") : "Directions only", relativeTime(project.updated_at)].filter(Boolean).join(" · "),
          run: () => openProject(project.id),
        });
      }
      return cmds;
    };

    const scoreMatch = (query, item) => {
      if (!query) return 1;
      const hay = (item.label + " " + (item.hint || "") + " " + item.group).toLowerCase();
      const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
      let score = 0;
      for (const term of terms) {
        const idx = hay.indexOf(term);
        if (idx < 0) return 0;
        score += idx === 0 ? 4 : hay[idx - 1] === " " ? 3 : 1;
      }
      if (item.label.toLowerCase().startsWith(query.toLowerCase())) score += 5;
      return score;
    };

    const setSelected = (index) => {
      active = index;
      const nodes = list.querySelectorAll(".command-item");
      nodes.forEach((node) => {
        const on = Number(node.dataset.index) === active;
        node.setAttribute("aria-selected", String(on));
        if (on) node.scrollIntoView({ block: "nearest" });
      });
    };

    const render = () => {
      const q = input.value.trim();
      const all = buildCommands();
      items = q
        ? all.map((c) => ({ c, s: scoreMatch(q, c) })).filter((x) => x.s > 0).sort((a, b) => b.s - a.s).map((x) => x.c).slice(0, 40)
        : all.slice(0, 40);
      active = 0;
      if (!items.length) {
        const empty = document.createElement("li");
        empty.className = "command-empty";
        empty.textContent = "No matching study or action.";
        list.replaceChildren(empty);
        return;
      }
      const rows = [];
      let lastGroup = null;
      items.forEach((item, index) => {
        if (item.group !== lastGroup) {
          lastGroup = item.group;
          const head = document.createElement("li");
          head.className = "command-group";
          head.setAttribute("role", "presentation");
          head.textContent = item.group;
          rows.push(head);
        }
        const row = document.createElement("li");
        row.className = "command-item";
        row.setAttribute("role", "option");
        row.setAttribute("aria-selected", String(index === 0));
        row.dataset.index = String(index);
        const copy = document.createElement("div");
        copy.className = "command-item-copy";
        const b = document.createElement("b");
        b.textContent = item.label;
        copy.append(b);
        if (item.hint) {
          const small = document.createElement("small");
          small.textContent = item.hint;
          copy.append(small);
        }
        row.append(copy);
        if (item.kbd) {
          const k = document.createElement("kbd");
          k.textContent = item.kbd;
          row.append(k);
        }
        row.addEventListener("pointerenter", () => setSelected(index));
        row.addEventListener("click", () => execute(index));
        rows.push(row);
      });
      list.replaceChildren(...rows);
    };

    const execute = (index) => {
      const item = items[index];
      if (!item) return;
      dialog.close();
      item.run();
    };

    const open = () => {
      if (dialog.open) return;
      input.value = "";
      render();
      dialog.showModal();
      input.focus();
    };
    state.openCommandPalette = open;

    $("#open-command").addEventListener("click", open);
    input.addEventListener("input", render);
    input.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (!items.length) return;
        const step = event.key === "ArrowDown" ? 1 : -1;
        setSelected((active + step + items.length) % items.length);
      } else if (event.key === "Enter") {
        event.preventDefault();
        execute(active);
      }
    });
    bindBackdropClose(dialog);
  }

  function setupShortcuts() {
    const shortcutsDialog = $("#shortcuts-dialog");
    bindBackdropClose(shortcutsDialog);
    $("#open-shortcuts").addEventListener("click", () => shortcutsDialog.showModal());
    if (!IS_MAC) {
      $("#command-kbd").textContent = "Ctrl+K";
      document.querySelectorAll(".kbd-inline").forEach((el) => { el.textContent = "Ctrl↵"; });
    }
    document.addEventListener("keydown", (event) => {
      const key = event.key.toLowerCase();
      const inField = Boolean(event.target && event.target.closest && event.target.closest("input, textarea, select, [contenteditable]"));
      if ((event.metaKey || event.ctrlKey) && !event.altKey && key === "k") {
        event.preventDefault();
        const openDialog = document.querySelector("dialog[open]");
        if (openDialog && openDialog.id === "command-dialog") { openDialog.close(); return; }
        if (openDialog) return;
        if (state.openCommandPalette) state.openCommandPalette();
        return;
      }
      if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key === "\\" && document.body.dataset.view === "shape") {
        if (document.querySelector("dialog[open]")) return;
        event.preventDefault();
        if (state.panel) state.panel.toggleFold();
        return;
      }
      if ((event.metaKey || event.ctrlKey) && !event.altKey && key === "e" && document.body.dataset.view === "shape") {
        if (document.querySelector("dialog[open]")) return;
        event.preventDefault();
        if (state.canvasView !== "source") {
          switchView("source");
          if (state.editor) state.editor.setEditing(true);
        } else if (state.editor) {
          state.editor.setEditing(!state.editor.isEditing());
        }
        return;
      }
      if (document.querySelector("dialog[open]") || inField) return;
      if (event.key === "?" && !event.metaKey && !event.ctrlKey && !event.altKey) {
        event.preventDefault();
        shortcutsDialog.showModal();
        return;
      }
      if (key === "g" && !event.metaKey && !event.ctrlKey && !event.altKey && state.project && state.lineageMap) {
        event.preventDefault();
        state.lineageMap.open(state.project, state.activeRevisionId);
        return;
      }
      if (document.body.dataset.view === "shape" && !event.metaKey && !event.ctrlKey && !event.altKey) {
        if (key === "c") {
          event.preventDefault();
          if (state.canvasView === "compare") switchView("preview");
          else openCompareWith(state.compareAgainst);
          return;
        }
        if (key === "m" && state.zoom) {
          event.preventDefault();
          switchView("preview");
          state.zoom.setViewport(state.viewportMode === "matrix" ? "fill" : "matrix");
          return;
        }
      }
      if (document.body.dataset.view === "shape" && !event.metaKey && !event.ctrlKey) {
        if ((event.key === "[" && !event.altKey) || (event.altKey && event.key === "ArrowLeft")) {
          event.preventDefault();
          stepRevision(-1);
          return;
        }
        if ((event.key === "]" && !event.altKey) || (event.altKey && event.key === "ArrowRight")) {
          event.preventDefault();
          stepRevision(1);
          return;
        }
      }
      if (document.body.dataset.view === "pick" && !event.metaKey && !event.ctrlKey && !event.altKey && ["1", "2", "3"].includes(event.key)) {
        const cards = document.querySelectorAll("#directions-grid .direction-card .card-choose");
        const target = cards[Number(event.key) - 1];
        if (target) {
          event.preventDefault();
          target.focus();
          target.scrollIntoView({ block: "nearest", behavior: "smooth" });
        }
      }
    });
  }

  function projectHasRevision(project, revisionId) {
    if (!project || !revisionId || !Array.isArray(project.alternatives)) return false;
    return project.alternatives.some(
      (alt) => Array.isArray(alt.revisions) && alt.revisions.some((rev) => rev.id === revisionId)
    );
  }

  function currentStudySlug() {
    const raw = (state.project && state.project.title) || "possibility";
    return String(raw).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 48) || "possibility";
  }

  async function submitDirectionRemix(payload, validationError) {
    if (validationError) {
      showToast(validationError);
      return;
    }
    if (!payload || !state.projectId) return;
    const slot = state.projectId + ":remix:" + hashText(JSON.stringify(payload));
    $("#remix-bar").hidden = true;
    $("#toggle-remix-btn").setAttribute("aria-expanded", "false");
    await startRequest({
      path: "/api/projects/" + encodeURIComponent(state.projectId) + "/directions/remix",
      body: payload,
      slot,
      kind: "remix",
    });
  }

  async function submitForkRevision(revisionId, { title = "", steer = "" }) {
    if (!revisionId || !state.projectId) return;
    const slot = state.projectId + ":fork:" + revisionId + ":" + hashText(title + "|" + steer);
    await startRequest({
      path: "/api/revisions/" + encodeURIComponent(revisionId) + "/fork",
      body: {
        title,
        steer,
        browser_check: false,
        screenshot: Boolean(steer && state.settings.vision_supported),
      },
      slot,
      kind: "fork",
    });
  }

  async function submitDirectCodeEdit({ revisionId, sourceHtml, instruction, browserCheck }) {
    if (!revisionId || !state.projectId) return;
    const slot = state.projectId + ":source_edit:" + revisionId + ":" + hashText(sourceHtml + "|" + instruction);
    await startRequest({
      path: "/api/revisions/" + encodeURIComponent(revisionId) + "/edit",
      body: {
        source_html: sourceHtml,
        instruction,
        browser_check: browserCheck,
      },
      slot,
      kind: "source_edit",
    });
  }

  async function submitVisualTweak(tweakPayload) {
    const revisionId = state.activeRevisionId;
    if (!revisionId || !state.projectId) return;
    const body = {
      selector_path: tweakPayload.selector_path,
      component_name: tweakPayload.component_name || "",
      tag: tweakPayload.tag || "",
      text_before: tweakPayload.text_before || "",
      changes: tweakPayload.changes || {},
      instruction: "",
      browser_check: false,
    };
    const slot = state.projectId + ":tweak:" + revisionId + ":" + hashText(JSON.stringify(body));
    await startRequest({
      path: "/api/revisions/" + encodeURIComponent(revisionId) + "/tweak",
      body,
      slot,
      kind: "visual_tweak",
    });
  }

  function setupWorkbenchModules() {
    const lineageDialog = $("#lineage-dialog");
    const showcaseDialog = $("#showcase-dialog");
    const usageDialog = $("#usage-dialog");
    bindBackdropClose(lineageDialog);
    bindBackdropClose(showcaseDialog);
    bindBackdropClose(usageDialog);

    if (window.StudioCompare) {
      state.compare = window.StudioCompare.create($("#compare-panel"), {
        api,
        onOpenRevision: (revId) => {
          state.canvasView = "preview";
          openRevision(revId, false);
        },
        onStateChange: ({ baseId }) => {
          state.compareAgainst = baseId || null;
          syncRouterUrl(true);
        },
      });
    }

    if (window.StudioLineage) {
      state.lineageMap = window.StudioLineage.setupMapDialog({
        dialog: lineageDialog,
        controlsEl: $("#lineage-map-controls"),
        viewportEl: $("#lineage-map-viewport"),
        canvasEl: $("#lineage-map-canvas"),
        hooks: {
          api,
          getProject: () => state.project,
          getActiveRevisionId: () => state.activeRevisionId,
          onRefreshProject: () => reloadProjectAfterOperation(state.projectId, state.viewEpoch),
          onOpenRevision: (revId) => openRevision(revId, false),
          onCompareWith: (revId) => openCompareWith(revId),
          onBuildAlternative: retryAlternative,
          onForkRevision: submitForkRevision,
        },
      });
    }

    if (window.StudioEditor) {
      state.editor = window.StudioEditor.create({
        panelEl: $("#source-panel"),
        toggleBtn: $("#source-edit-toggle"),
        mountEl: $("#live-editor-mount"),
        sizeEl: $("#source-size"),
        hooks: {
          api,
          showToast,
          onSaveSourceEdit: submitDirectCodeEdit,
        },
      });
    }

    if (window.StudioStage) {
      state.stage = window.StudioStage.create({
        matrixEl: $("#stage-matrix"),
        showcaseDialog,
        showcaseToolbar: $("#showcase-toolbar"),
        showcaseWrap: $("#showcase-canvas-wrap"),
        showcaseError: $("#showcase-error"),
        hooks: {
          api,
          showToast,
          onSoloViewport: (vp) => {
            if (state.zoom) state.zoom.setViewport(vp);
          },
        },
      });
    }

    if (window.StudioTelemetry) {
      state.telemetry = window.StudioTelemetry.create({
        profilesMount: $("#profiles-studio"),
        dailyBudgetMount: $("#daily-budget-box"),
        studyBudgetMount: $("#study-budget-box"),
        profilePill: $("#profile-pill"),
        profilePillText: $("#profile-pill-text"),
        usageChip: $("#usage-chip"),
        usageDialog,
        usageLedgerMount: $("#usage-ledger-mount"),
        multiplierHint: $("#multiplier-hint"),
        hooks: {
          api,
          showToast,
          getProjectId: () => state.projectId,
          onOpenSettings: openSettings,
          broadcastChange: (kind) => state.router && state.router.broadcast(kind),
          readSettingsFormValues: () => ({
            provider_url: $("#provider-url").value.trim(),
            model: selectedModel(),
            api_key: $("#provider-key").value,
            clear_api_key: state.clearKeyNext,
            vision_supported: $("#vision-supported").checked,
            code_max_tokens: Number.parseInt($("#code-max-tokens").value, 10),
            reasoning_effort: $("#reasoning-effort").value,
            request_timeout: Number.parseInt($("#request-timeout").value, 10),
          }),
          applyProfileToSettingsForm: (prof) => {
            const keyInput = $("#provider-key");
            keyInput.value = "";
            keyInput.type = "password";
            state.clearKeyNext = false;
            const keyToggle = $("#toggle-key-visibility");
            if (keyToggle) {
              keyToggle.textContent = "Show";
              keyToggle.setAttribute("aria-pressed", "false");
            }
            if (!prof) {
              state.selectedProfileSnapshot = null;
              return;
            }
            state.selectedProfileSnapshot = {
              id: prof.id,
              provider_url: prof.provider_url || "",
              model: prof.model || "",
            };
            $("#provider-preset").value = "custom";
            $("#provider-url").value = prof.provider_url || "";
            $("#provider-model").value = prof.model || "";
            $("#vision-supported").checked = Boolean(prof.vision_supported);
            $("#code-max-tokens").value = prof.code_max_tokens || 12000;
            syncTokenPresets();
            $("#reasoning-effort").value = prof.reasoning_effort || "";
            $("#request-timeout").value = prof.request_timeout || 180;
            $("#key-state").textContent = prof.has_api_key ? "Saved on profile" : "No key on profile";
            $("#settings-test-result").hidden = true;
            loadProviderModels(false);
            refreshModelRecommendation({ autoApply: false });
          },
          applyRecommendedForProfileModel: async (providerUrl, modelId) => {
            const url = (providerUrl || $("#provider-url").value || "").trim();
            const model = (modelId || selectedModel() || "").trim();
            if (!model) return null;
            const params = new URLSearchParams({ provider_url: url, model });
            const rec = await api("/api/model-recommendations?" + params.toString());
            applyModelRecToForm(rec, model, true);
            return rec;
          },
        },
      });
    }

    if (window.StudioAssets) {
      state.assetsStudio = window.StudioAssets.create({
        quotaMount: $("#asset-quota-mount"),
        assetsListEl: $("#project-assets-list"),
        referenceBoxEl: $("#details-reference-box"),
        refineAssetBtn: $("#refine-insert-asset"),
        refineAssetPopover: $("#refine-asset-popover"),
        hooks: {
          api,
          showToast,
          onInsertAssetInPrompt: (asset) => {
            const details = $("#details-dialog");
            if (details.open) details.close();
            if (state.panel) state.panel.show("edit");
            const field = $("#refine-instruction");
            const isJson = String(asset.media_type || "") === "application/json";
            const token = isJson
              ? `Use attached JSON dataset "${asset.name}" (STUDIO_DATA["${asset.id}"] or studio-asset:${asset.id})`
              : `Use attached file "${asset.name}" (studio-asset:${asset.id})`;
            const nextVal = field.value.trim() ? field.value.trim() + "\n" + token : token;
            setField(field, nextVal.slice(0, 2000));
            fitField(field);
            field.focus();
          },
          onAssetsMutated: async (pid) => {
            await refreshProjectAssets(pid, state.viewEpoch);
            if (state.router) state.router.broadcast("study-changed", { projectId: pid });
          },
          onReferenceMutated: async (pid) => {
            await reloadProjectAfterOperation(pid, state.viewEpoch);
            populateDetailsDialog();
            if (state.router) state.router.broadcast("study-changed", { projectId: pid });
          },
        },
      });
    }

    if (window.StudioTweaker) {
      state.tweaker = window.StudioTweaker.create({
        mountEl: $("#visual-tweaker"),
        hooks: {
          postToPreview,
          onCommitTweak: submitVisualTweak,
        },
      });
    }

    const shareDialog = $("#share-dialog");
    if (shareDialog) bindBackdropClose(shareDialog);
    if (window.StudioShare && shareDialog) {
      state.share = window.StudioShare.create({
        dialog: shareDialog,
        openTriggerBtn: $("#export-share"),
        localBtn: $("#share-local-btn"),
        herenowBtn: $("#share-herenow-btn"),
        herenowNoteEl: $("#share-herenow-note"),
        statusEl: $("#share-status"),
        errorEl: $("#share-error"),
        listEl: $("#share-list"),
        hooks: {
          api,
          showToast,
          getActiveRevisionId: () => state.activeRevisionId,
          getStudyTitle: () => (state.project && state.project.title) || "",
        },
      });
    }

    if (window.StudioRouter) {
      state.router = window.StudioRouter.create({
        exportArchiveBtn: $("#export-archive"),
        importWelcomeBtn: $("#import-study-welcome"),
        importMenuBtn: $("#import-project-menu-btn"),
        importInputEl: $("#import-archive-input"),
        hooks: {
          showToast,
          getProjectId: () => state.projectId,
          getProjectSlug: currentStudySlug,
          onArchiveImported: async (payload) => {
            await loadProjects().catch(() => {});
            if (payload && payload.project_id) {
              await openProject(payload.project_id);
              showToast(`Imported study “${payload.title || "Restored study"}”.`);
            }
          },
          onRouteNavigate: async (routeInfo) => {
            if (routeInfo.route === "welcome") {
              showWelcome();
              return;
            }
            if (routeInfo.projectId && routeInfo.projectId !== state.projectId) {
              await openProject(routeInfo.projectId);
            }
            if (routeInfo.route === "study") {
              state.showDirections = Boolean(routeInfo.directions || !state.activeRevisionId);
              syncView();
              return;
            }
            if (routeInfo.revisionId && routeInfo.revisionId !== state.activeRevisionId) {
              if (projectHasRevision(state.project, routeInfo.revisionId)) {
                await openRevision(routeInfo.revisionId, false);
              } else {
                syncRouterUrl(true);
                return;
              }
            }
            if (routeInfo.vp && state.zoom) state.zoom.setViewport(routeInfo.vp);
            if (routeInfo.view && ["preview", "compare", "source", "board"].includes(routeInfo.view)) {
              if (routeInfo.view === "compare") openCompareWith(routeInfo.against);
              else switchView(routeInfo.view);
            }
          },
          onBroadcastMessage: async (msg) => {
            if (msg.type === "theme-changed" && (msg.theme === "light" || msg.theme === "dark")) {
              document.documentElement.dataset.theme = msg.theme;
              const dark = msg.theme === "dark";
              $("#theme-toggle").setAttribute("aria-pressed", String(dark));
              $("#theme-toggle").textContent = "Theme: " + (dark ? "Dark" : "Light");
            } else if (msg.type === "settings-changed") {
              await loadSettings();
              if (state.telemetry) state.telemetry.refreshProfiles();
            } else if (msg.type === "study-deleted") {
              state.projectCache.delete(msg.projectId);
              await loadProjects().catch(() => {});
              if (msg.projectId && msg.projectId === state.projectId) showWelcome();
            } else if (msg.type === "study-changed") {
              state.projectCache.delete(msg.projectId);
              await loadProjects().catch(() => {});
              if (msg.projectId && msg.projectId === state.projectId && !state.busy) {
                await reloadProjectAfterOperation(msg.projectId, state.viewEpoch);
                if (msg.revisionId && msg.revisionId !== state.activeRevisionId) {
                  await openRevision(msg.revisionId, false);
                }
              }
            }
          },
        },
      });
    }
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
    setupWorkbenchModules();
    setupSliders();
    setupBriefDropAndPaste();
    setupSourceSearch();
    setupCommandPalette();
    setupShortcuts();
    await loadSettings();
    if (state.telemetry) state.telemetry.refreshProfiles();
    try {
      await loadProjects();
      const initialRoute = state.router ? state.router.parseInitialRoute() : { route: "welcome" };
      if (initialRoute.route === "revision" && initialRoute.projectId) {
        await state.router.withSuppressedPush(async () => {
          await openProject(initialRoute.projectId);
          if (initialRoute.revisionId && initialRoute.revisionId !== state.activeRevisionId) {
            if (projectHasRevision(state.project, initialRoute.revisionId)) {
              await openRevision(initialRoute.revisionId, false);
            }
          }
          if (initialRoute.vp && state.zoom) state.zoom.setViewport(initialRoute.vp);
          if (initialRoute.view === "compare") openCompareWith(initialRoute.against);
          else if (initialRoute.view && ["preview", "source", "board"].includes(initialRoute.view)) {
            switchView(initialRoute.view);
          }
        });
        syncRouterUrl(true);
      } else if (initialRoute.route === "study" && initialRoute.projectId) {
        await state.router.withSuppressedPush(async () => {
          await openProject(initialRoute.projectId);
          if (initialRoute.directions) {
            state.showDirections = true;
            syncView();
          }
        });
      } else {
        const projectId = readPref("studio-project-id");
        if (projectId) await openProject(projectId);
      }
    } catch (error) {
      showToast(error.message);
    }
  }

  boot();
})();
