(() => {
  "use strict";

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function resolveShareUrl(share) {
    if (!share) return "";
    if (share.kind === "local" && share.path) {
      try {
        return new URL(share.path, window.location.origin).href;
      } catch {
        return window.location.origin + share.path;
      }
    }
    if (share.url && share.url.startsWith("/")) {
      return window.location.origin + share.url;
    }
    return share.url || "";
  }

  function formatExpiry(share) {
    if (share.kind === "local") return "Served by this studio / Tailnet · Revocable anytime";
    if (share.auth_mode === "authenticated" || !share.expires_at) {
      return "here.now · Permanent live site · Secret-scanned";
    }
    const dt = Date.parse(share.expires_at);
    if (Number.isFinite(dt)) {
      const hours = Math.max(1, Math.round((dt - Date.now()) / 3600000));
      return `here.now · Anonymous 24h preview (~${hours}h left) · Secret-scanned`;
    }
    return "here.now · 24h preview · Secret-scanned";
  }

  function create({
    dialog,
    openTriggerBtn,
    localBtn,
    herenowBtn,
    herenowNoteEl,
    statusEl,
    errorEl,
    listEl,
    hooks,
  }) {
    let activeRevisionId = null;
    let creating = false;

    function setError(msg) {
      if (!errorEl) return;
      errorEl.textContent = msg || "";
      errorEl.hidden = !msg;
    }

    function setStatus(msg) {
      if (!statusEl) return;
      statusEl.textContent = msg || "";
      statusEl.hidden = !msg;
    }

    function renderShares(shares, herenowConfigured) {
      if (herenowNoteEl) {
        herenowNoteEl.textContent = herenowConfigured
          ? "here.now API key detected — published links are permanent. Every share runs a strict secret scan before upload."
          : "No here.now key configured — publishes an instant 24-hour anonymous preview URL. Secret-scanned before upload.";
      }
      if (!listEl) return;
      listEl.replaceChildren();
      const active = (shares || []).filter((s) => !s.revoked_at);
      if (!active.length) {
        listEl.append(el("li", "asset-empty", "No active share links for this version yet."));
        return;
      }

      for (const share of active) {
        const fullUrl = resolveShareUrl(share);
        const item = el("li", "share-item");
        const top = el("div", "share-item-top");
        const badge = el(
          "span",
          "lineage-kind-tag" + (share.kind === "herenow" ? " is-herenow" : ""),
          share.kind === "herenow" ? "here.now" : "Studio / Tailnet"
        );
        const meta = el("small", "asset-card-meta", formatExpiry(share));
        top.append(badge, meta);

        const urlRow = el("div", "share-url-row");
        const urlInput = el("input", "share-url-input");
        urlInput.type = "text";
        urlInput.readOnly = true;
        urlInput.value = fullUrl;
        urlInput.setAttribute("aria-label", "Shareable URL");
        urlInput.addEventListener("click", () => urlInput.select());

        const copyBtn = el("button", "button-secondary", "Copy link");
        copyBtn.type = "button";
        copyBtn.addEventListener("click", () => {
          navigator.clipboard?.writeText(fullUrl).then(() => {
            copyBtn.textContent = "Copied!";
            setTimeout(() => { copyBtn.textContent = "Copy link"; }, 1400);
          });
        });

        const openLink = el("a", "button-secondary", "Open ↗");
        openLink.href = fullUrl;
        openLink.target = "_blank";
        openLink.rel = "noopener";

        const revokeBtn = el("button", "asset-mini-btn is-danger", "Revoke");
        revokeBtn.type = "button";
        revokeBtn.addEventListener("click", async () => {
          revokeBtn.disabled = true;
          try {
            await hooks.api("/api/shares/" + encodeURIComponent(share.id), { method: "DELETE" });
            await refresh();
            hooks.showToast("Share link revoked.");
          } catch (error) {
            revokeBtn.disabled = false;
            setError(error.message);
          }
        });

        urlRow.append(urlInput, copyBtn, openLink, revokeBtn);
        item.append(top, urlRow);
        listEl.append(item);
      }
    }

    async function refresh() {
      if (!activeRevisionId) return;
      setError("");
      try {
        const res = await hooks.api("/api/revisions/" + encodeURIComponent(activeRevisionId) + "/shares");
        renderShares(res.shares || [], Boolean(res.herenow_configured));
      } catch (error) {
        setError(error.message);
      }
    }

    async function createShare(mode) {
      if (creating || !activeRevisionId) return;
      creating = true;
      setError("");
      setStatus(mode === "herenow" ? "Running secret scan & publishing to here.now…" : "Creating local / Tailnet share link…");
      if (localBtn) localBtn.disabled = true;
      if (herenowBtn) herenowBtn.disabled = true;
      try {
        const title = hooks.getStudyTitle() || "";
        const share = await hooks.api("/api/revisions/" + encodeURIComponent(activeRevisionId) + "/shares", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mode, title }),
        });
        const fullUrl = resolveShareUrl(share);
        setStatus("");
        await refresh();
        if (fullUrl && navigator.clipboard) {
          navigator.clipboard.writeText(fullUrl).catch(() => {});
          hooks.showToast("Share link ready and copied to clipboard.");
        } else {
          hooks.showToast("Share link created.");
        }
      } catch (error) {
        setStatus("");
        setError(error.message);
      } finally {
        creating = false;
        if (localBtn) localBtn.disabled = false;
        if (herenowBtn) herenowBtn.disabled = false;
      }
    }

    async function open() {
      const revId = hooks.getActiveRevisionId();
      if (!revId) return;
      activeRevisionId = revId;
      setError("");
      setStatus("");
      if (listEl) listEl.replaceChildren(el("li", "asset-empty", "Loading active links…"));
      if (dialog && !dialog.open) dialog.showModal();
      await refresh();
    }

    if (openTriggerBtn) openTriggerBtn.addEventListener("click", open);
    if (localBtn) localBtn.addEventListener("click", () => createShare("local"));
    if (herenowBtn) herenowBtn.addEventListener("click", () => createShare("herenow"));

    return { open, refresh, resolveShareUrl };
  }

  window.StudioShare = { create, resolveShareUrl };
})();
