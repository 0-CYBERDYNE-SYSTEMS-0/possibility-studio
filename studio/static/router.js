(() => {
  "use strict";

  const TAB_ID = Math.random().toString(36).slice(2);

  function safeDecode(segment) {
    try {
      const val = decodeURIComponent(segment || "");
      return val && !val.includes("/") && val !== "." && val !== ".." ? val : null;
    } catch {
      return null;
    }
  }

  function parseLocation(loc = window.location) {
    const path = loc.pathname || "/";
    const params = new URLSearchParams(loc.search || "");
    const revMatch = path.match(/^\/studies\/([^/]+)\/v\/([^/]+)\/?$/);
    if (revMatch) {
      const projectId = safeDecode(revMatch[1]);
      const revisionId = safeDecode(revMatch[2]);
      if (!projectId || !revisionId) return { route: "welcome", projectId: null, revisionId: null };
      return {
        route: "revision",
        projectId,
        revisionId,
        view: params.get("view") || "preview",
        against: params.get("against") || null,
        vp: params.get("vp") || null,
      };
    }
    const studyMatch = path.match(/^\/studies\/([^/]+)\/?$/);
    if (studyMatch) {
      const projectId = safeDecode(studyMatch[1]);
      if (!projectId) return { route: "welcome", projectId: null, revisionId: null };
      return {
        route: "study",
        projectId,
        revisionId: null,
        directions: params.get("directions") === "1",
      };
    }
    return { route: "welcome", projectId: null, revisionId: null };
  }

  function buildUrl({ projectId, revisionId, showDirections, canvasView, viewportMode, compareAgainst }) {
    if (!projectId) return "/";
    if (!revisionId || showDirections) {
      const suffix = showDirections && revisionId ? "?directions=1" : "";
      return `/studies/${encodeURIComponent(projectId)}${suffix}`;
    }
    const base = `/studies/${encodeURIComponent(projectId)}/v/${encodeURIComponent(revisionId)}`;
    const params = new URLSearchParams();
    if (canvasView && canvasView !== "preview") params.set("view", canvasView);
    if (canvasView === "compare" && compareAgainst) params.set("against", compareAgainst);
    if ((!canvasView || canvasView === "preview") && viewportMode && viewportMode !== "fill") {
      params.set("vp", viewportMode);
    }
    const qs = params.toString();
    return qs ? `${base}?${qs}` : base;
  }

  function create({ exportArchiveBtn, importWelcomeBtn, importMenuBtn, importInputEl, hooks }) {
    let suppressPush = false;
    let channel = null;
    let pendingImportKey = null;

    try {
      if ("BroadcastChannel" in window) {
        channel = new BroadcastChannel("possibility-studio");
        channel.addEventListener("message", (event) => {
          const msg = event.data;
          if (!msg || msg.tabId === TAB_ID) return;
          hooks.onBroadcastMessage(msg);
        });
      }
    } catch {
      channel = null;
    }

    function broadcast(type, extra = {}) {
      if (!channel) return;
      try {
        channel.postMessage({ type, tabId: TAB_ID, ...extra });
      } catch {
        // Ignore cross-tab channel errors
      }
    }

    function syncUrl(stateSnapshot, replace = false) {
      if (suppressPush) return;
      const next = buildUrl(stateSnapshot);
      const current = window.location.pathname + window.location.search;
      if (next === current) return;
      try {
        if (replace) window.history.replaceState(null, "", next);
        else window.history.pushState(null, "", next);
      } catch {
        // History API fallback
      }
    }

    window.addEventListener("popstate", async () => {
      const parsed = parseLocation(window.location);
      suppressPush = true;
      try {
        await hooks.onRouteNavigate(parsed);
      } finally {
        suppressPush = false;
      }
    });

    async function exportStudyArchive(projectId, slug = "study") {
      if (!projectId) return;
      hooks.showToast("Packing portable study archive…");
      try {
        const res = await fetch(`/api/projects/${encodeURIComponent(projectId)}/archive`, {
          credentials: "same-origin",
        });
        if (!res.ok) {
          const payload = await res.json().catch(() => ({}));
          throw new Error(payload.detail || `Archive export failed (${res.status}).`);
        }
        const blob = await res.blob();
        const cd = res.headers.get("content-disposition") || "";
        const fnMatch = cd.match(/filename="([^"]+)"/);
        const filename = (fnMatch && fnMatch[1]) || `${slug}.studio.zip`;
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = filename;
        document.body.append(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 2500);
        hooks.showToast("Study archive downloaded.");
      } catch (error) {
        hooks.showToast(error.message);
      }
    }

    async function importStudyArchiveFile(file) {
      if (!file) return;
      hooks.showToast(`Importing “${file.name}”…`);
      const sig = `${file.name}:${file.size}:${file.lastModified}`;
      if (!pendingImportKey || pendingImportKey.sig !== sig) {
        const idem = (globalThis.crypto && crypto.randomUUID)
          ? crypto.randomUUID()
          : Date.now().toString(36) + "-" + Math.random().toString(36).slice(2);
        pendingImportKey = { sig, key: idem };
      }
      try {
        const res = await fetch("/api/projects/import", {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/zip",
            "Idempotency-Key": pendingImportKey.key,
          },
          body: file,
        });
        const payload = await res.json().catch(() => ({}));
        if (!res.ok) {
          if (res.status >= 400 && res.status < 500 && res.status !== 409) {
            pendingImportKey = null;
          }
          throw new Error(payload.detail || `Import failed (${res.status}).`);
        }
        pendingImportKey = null;
        broadcast("study-changed", { projectId: payload.project_id });
        await hooks.onArchiveImported(payload);
      } catch (error) {
        hooks.showToast(error.message);
      }
    }

    const triggerImport = () => {
      if (importInputEl) {
        importInputEl.value = "";
        importInputEl.click();
      }
    };

    if (importWelcomeBtn) importWelcomeBtn.addEventListener("click", triggerImport);
    if (importMenuBtn) importMenuBtn.addEventListener("click", triggerImport);
    if (importInputEl) {
      importInputEl.addEventListener("change", () => {
        const file = importInputEl.files && importInputEl.files[0];
        if (file) importStudyArchiveFile(file);
      });
    }
    if (exportArchiveBtn) {
      exportArchiveBtn.addEventListener("click", () => {
        const pid = hooks.getProjectId();
        const slug = hooks.getProjectSlug();
        if (pid) exportStudyArchive(pid, slug);
      });
    }

    return {
      parseInitialRoute() {
        return parseLocation(window.location);
      },
      syncUrl,
      broadcast,
      exportStudyArchive,
      triggerImport,
      async withSuppressedPush(fn) {
        suppressPush = true;
        try {
          return await fn();
        } finally {
          suppressPush = false;
        }
      },
    };
  }

  window.StudioRouter = { create, parseLocation };
})();
