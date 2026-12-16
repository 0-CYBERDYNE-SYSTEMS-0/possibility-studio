(() => {
  "use strict";

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function formatSize(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(0) + " KB";
    return (n / (1024 * 1024)).toFixed(1) + " MB";
  }

  function mediaTypeForFile(file) {
    const ext = String(file.name || "").split(".").pop().toLowerCase();
    const map = {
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
    return map[ext] || file.type || "application/octet-stream";
  }

  const ASSET_ACCEPT =
    ".png,.jpg,.jpeg,.webp,.mp4,.webm,.glb,.mp3,.ogg,.woff2,.json," +
    "image/png,image/jpeg,image/webp,video/mp4,video/webm,model/gltf-binary," +
    "audio/mpeg,audio/ogg,font/woff2,application/json";

  function summarizeJsonValue(parsed) {
    if (Array.isArray(parsed)) {
      const count = parsed.length;
      const sampleKeys =
        count > 0 && parsed[0] && typeof parsed[0] === "object" && !Array.isArray(parsed[0])
          ? Object.keys(parsed[0]).slice(0, 4)
          : [];
      return (
        `Array · ${count} ${count === 1 ? "item" : "items"}` +
        (sampleKeys.length ? ` · fields: ${sampleKeys.join(", ")}` : "")
      );
    }
    if (parsed && typeof parsed === "object") {
      const keys = Object.keys(parsed);
      const shown = keys.slice(0, 5).join(", ") + (keys.length > 5 ? "…" : "");
      return `Object · ${keys.length} ${keys.length === 1 ? "key" : "keys"}` + (shown ? `: ${shown}` : "");
    }
    return `JSON ${typeof parsed}`;
  }

  function create({
    quotaMount,
    assetsListEl,
    referenceBoxEl,
    refineAssetBtn,
    refineAssetPopover,
    hooks,
  }) {
    let popoverOpen = false;
    const loadedFontFamilies = new Set();
    const jsonSummaryCache = new Map();

    async function refreshQuota(projectId) {
      if (!quotaMount || !projectId) return;
      try {
        const q = await hooks.api("/api/projects/" + encodeURIComponent(projectId) + "/assets/quota");
        quotaMount.replaceChildren();
        const wrap = el("div", "asset-quota-bar-wrap");
        const labels = el("div", "asset-quota-labels");
        const pct = q.limit_bytes > 0 ? Math.min(100, Math.round((q.active_bytes / q.limit_bytes) * 100)) : 0;
        labels.append(
          el("span", "", `Active quota: ${formatSize(q.active_bytes)} / ${formatSize(q.limit_bytes)}`),
          el("span", "", q.retired_bytes > 0 ? `${formatSize(q.retired_bytes)} preserved in earlier versions` : `${formatSize(q.remaining_bytes)} free`)
        );
        const track = el("div", "asset-quota-track");
        const fill = el("div", "asset-quota-fill");
        fill.style.width = pct + "%";
        track.append(fill);
        wrap.append(labels, track);
        quotaMount.append(wrap);
      } catch {
        quotaMount.replaceChildren();
      }
    }

    function assetUrl(projectId, asset) {
      return asset.url || `/api/projects/${encodeURIComponent(projectId)}/assets/${encodeURIComponent(asset.id)}`;
    }

    function makeThumb(projectId, asset) {
      const box = el("div", "asset-thumb");
      const type = String(asset.media_type || "");
      const url = assetUrl(projectId, asset);
      if (type.startsWith("image/")) {
        const img = el("img");
        img.src = url;
        img.alt = asset.name || "Image asset";
        img.loading = "lazy";
        box.append(img);
      } else if (type.startsWith("video/")) {
        const vid = el("video");
        vid.src = url;
        vid.muted = true;
        vid.playsInline = true;
        vid.preload = "metadata";
        box.addEventListener("pointerenter", () => vid.play().catch(() => {}));
        box.addEventListener("pointerleave", () => { vid.pause(); vid.currentTime = 0; });
        box.append(vid);
      } else if (type.startsWith("audio/")) {
        box.textContent = "AUDIO";
      } else if (type === "font/woff2") {
        box.textContent = "FONT";
      } else if (type === "application/json") {
        box.textContent = "JSON";
      } else {
        box.textContent = "3D GLB";
      }
      return box;
    }

    function buildRichPreview(projectId, asset, card) {
      const type = String(asset.media_type || "");
      const url = assetUrl(projectId, asset);
      if (type.startsWith("audio/")) {
        card.classList.add("is-wide-asset");
        const player = el("audio", "asset-audio-player");
        player.controls = true;
        player.preload = "metadata";
        player.src = url;
        return player;
      }
      if (type === "font/woff2") {
        card.classList.add("is-wide-asset");
        const specimen = el("div", "asset-font-specimen", "Aa Bb Cc 0123");
        const familyName = "StudioAssetFont_" + String(asset.id || "").replace(/[^A-Za-z0-9_]/g, "");
        if (typeof FontFace !== "undefined" && document.fonts) {
          if (loadedFontFamilies.has(familyName)) {
            specimen.style.fontFamily = `"${familyName}", var(--serif, Georgia, serif)`;
          } else {
            loadedFontFamilies.add(familyName);
            const face = new FontFace(familyName, `url("${url}")`);
            face
              .load()
              .then((loaded) => {
                document.fonts.add(loaded);
                specimen.style.fontFamily = `"${familyName}", var(--serif, Georgia, serif)`;
              })
              .catch(() => {
                loadedFontFamilies.delete(familyName);
              });
          }
        }
        return specimen;
      }
      if (type === "application/json") {
        const cacheKey = `${asset.id}:${asset.size || 0}`;
        const summary = el("div", "asset-json-summary", jsonSummaryCache.get(cacheKey) || "Inspecting JSON…");
        if (!jsonSummaryCache.has(cacheKey) && Number(asset.size || 0) <= 5 * 1024 * 1024) {
          fetch(url, { credentials: "same-origin" })
            .then((r) => (r.ok ? r.json() : Promise.reject(new Error("HTTP " + r.status))))
            .then((parsed) => {
              const label = summarizeJsonValue(parsed);
              jsonSummaryCache.set(cacheKey, label);
              summary.textContent = label;
            })
            .catch(() => {
              summary.textContent = "JSON dataset · ready for STUDIO_DATA";
            });
        }
        return summary;
      }
      return null;
    }

    function renderAssetList(project, revision) {
      if (!assetsListEl) return;
      assetsListEl.replaceChildren();
      const assets = (project && Array.isArray(project.assets)) ? project.assets : [];
      syncRefinePicker(project);
      if (project) refreshQuota(project.id);

      if (!assets.length) {
        assetsListEl.append(el("li", "asset-empty", "No active prototype files attached yet."));
        return;
      }

      const sourceHtml = (revision && revision.source_html) || "";

      for (const asset of assets) {
        const inUse = Boolean(sourceHtml && sourceHtml.includes(asset.id));
        const card = el("li", "asset-card" + (inUse ? " is-used" : ""));
        const thumb = makeThumb(project.id, asset);
        const body = el("div", "asset-card-body");
        const nameEl = el("strong", "", asset.name || "Untitled file");
        nameEl.title = asset.name || "";
        const meta = el(
          "span",
          "asset-card-meta",
          `${(asset.media_type || "file").split("/").pop()} · ${formatSize(asset.size)}${inUse ? " · in use" : ""}`
        );

        const type = String(asset.media_type || "");
        const richPreview = buildRichPreview(project.id, asset, card);

        const acts = el("div", "asset-card-actions");

        const useBtn = el("button", "asset-mini-btn", "Use in edit");
        useBtn.type = "button";
        useBtn.addEventListener("click", () => {
          hooks.onInsertAssetInPrompt(asset);
        });

        const copyBtn = el("button", "asset-mini-btn", "Copy ID");
        copyBtn.type = "button";
        copyBtn.addEventListener("click", () => {
          const ref = `studio-asset:${asset.id}`;
          navigator.clipboard?.writeText(ref).then(() => {
            copyBtn.textContent = "Copied!";
            setTimeout(() => { copyBtn.textContent = "Copy ID"; }, 1200);
          });
        });

        let copyDataBtn = null;
        if (type === "application/json") {
          copyDataBtn = el("button", "asset-mini-btn", "Copy STUDIO_DATA");
          copyDataBtn.type = "button";
          copyDataBtn.title = `Copy STUDIO_DATA["${asset.id}"] snippet`;
          copyDataBtn.addEventListener("click", () => {
            const snippet = `STUDIO_DATA["${asset.id}"]`;
            navigator.clipboard?.writeText(snippet).then(() => {
              copyDataBtn.textContent = "Copied!";
              setTimeout(() => { copyDataBtn.textContent = "Copy STUDIO_DATA"; }, 1200);
            });
          });
        }

        const replaceInput = el("input");
        replaceInput.type = "file";
        replaceInput.hidden = true;
        replaceInput.accept = ASSET_ACCEPT;
        const replaceBtn = el("button", "asset-mini-btn", "Replace");
        replaceBtn.type = "button";
        replaceBtn.addEventListener("click", () => replaceInput.click());
        replaceInput.addEventListener("change", async () => {
          const file = replaceInput.files && replaceInput.files[0];
          if (!file) return;
          try {
            await hooks.api(
              `/api/projects/${encodeURIComponent(project.id)}/assets/${encodeURIComponent(asset.id)}?name=${encodeURIComponent(file.name)}`,
              {
                method: "PUT",
                headers: { "Content-Type": mediaTypeForFile(file) },
                body: file,
              }
            );
            await hooks.onAssetsMutated(project.id);
            hooks.showToast(`Replaced “${asset.name}” with “${file.name}”.`);
          } catch (error) {
            hooks.showToast(error.message);
          }
        });

        const delBtn = el("button", "asset-mini-btn is-danger", "Retire");
        delBtn.type = "button";
        delBtn.title = "Remove from active 50 MB quota (keeps earlier versions intact)";
        delBtn.addEventListener("click", async () => {
          try {
            await hooks.api(
              `/api/projects/${encodeURIComponent(project.id)}/assets/${encodeURIComponent(asset.id)}`,
              { method: "DELETE" }
            );
            await hooks.onAssetsMutated(project.id);
            hooks.showToast(`Retired “${asset.name}” and freed ${formatSize(asset.size)}.`);
          } catch (error) {
            hooks.showToast(error.message);
          }
        });

        acts.append(useBtn, copyBtn);
        if (copyDataBtn) acts.append(copyDataBtn);
        acts.append(replaceBtn, replaceInput, delBtn);
        body.append(nameEl, meta);
        if (richPreview) body.append(richPreview);
        body.append(acts);
        card.append(thumb, body);
        assetsListEl.append(card);
      }
    }

    function renderReferenceStudio(project) {
      if (!referenceBoxEl || !project) return;
      referenceBoxEl.replaceChildren();
      referenceBoxEl.append(el("p", "overline", "Visual reference image"));

      const grid = el("div", "details-ref-grid");
      const thumbBox = el("div", "details-ref-thumb");
      if (project.reference_url) {
        const img = el("img");
        img.src = `${project.reference_url}?v=${encodeURIComponent(project.updated_at || Date.now())}`;
        img.alt = "Attached study visual reference";
        thumbBox.append(img);
      } else {
        thumbBox.textContent = "None";
      }

      const right = el("div");
      right.append(
        el(
          "p",
          "field-hint",
          project.reference_url
            ? "Sent with new directions and builds when image input is enabled. Earlier versions retain their frozen snapshot."
            : "Attach a PNG, JPEG, or WebP up to 10 MB to guide new directions or edits."
        )
      );

      const controls = el("div", "details-ref-controls");
      const intentSel = el("select");
      intentSel.setAttribute("aria-label", "Visual reference intent");
      intentSel.append(
        new Option("Inspire the direction", "inspire", false, project.reference_intent !== "reconstruct"),
        new Option("Reconstruct layout", "reconstruct", false, project.reference_intent === "reconstruct")
      );
      intentSel.addEventListener("change", async () => {
        try {
          await hooks.api("/api/projects/" + encodeURIComponent(project.id), {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ reference_intent: intentSel.value }),
          });
          await hooks.onReferenceMutated(project.id);
          hooks.showToast("Updated visual reference intent.");
        } catch (error) {
          hooks.showToast(error.message);
        }
      });

      const fileInput = el("input");
      fileInput.type = "file";
      fileInput.hidden = true;
      fileInput.accept = "image/png,image/jpeg,image/webp";
      const uploadBtn = el("button", "button-secondary", project.reference_url ? "Replace image" : "＋ Attach reference");
      uploadBtn.type = "button";
      uploadBtn.addEventListener("click", () => fileInput.click());
      fileInput.addEventListener("change", async () => {
        const file = fileInput.files && fileInput.files[0];
        if (!file) return;
        if (file.size > 10 * 1024 * 1024) {
          hooks.showToast("Reference image must be 10 MB or smaller.");
          return;
        }
        const mime = mediaTypeForFile(file);
        if (!["image/png", "image/jpeg", "image/webp"].includes(mime)) {
          hooks.showToast("Attach a PNG, JPEG, or WebP reference image.");
          return;
        }
        try {
          await hooks.api(`/api/projects/${encodeURIComponent(project.id)}/reference`, {
            method: "PUT",
            headers: { "Content-Type": mime },
            body: file,
          });
          await hooks.onReferenceMutated(project.id);
          hooks.showToast("Visual reference updated.");
        } catch (error) {
          hooks.showToast(error.message);
        }
      });

      controls.append(intentSel, uploadBtn, fileInput);

      if (project.reference_url) {
        const clearBtn = el("button", "button-text", "Remove reference");
        clearBtn.type = "button";
        clearBtn.addEventListener("click", async () => {
          try {
            await hooks.api(`/api/projects/${encodeURIComponent(project.id)}/reference`, { method: "DELETE" });
            await hooks.onReferenceMutated(project.id);
            hooks.showToast("Removed active visual reference.");
          } catch (error) {
            hooks.showToast(error.message);
          }
        });
        controls.append(clearBtn);
      }

      right.append(controls);
      grid.append(thumbBox, right);
      referenceBoxEl.append(grid);
    }

    function syncRefinePicker(project) {
      if (!refineAssetBtn || !refineAssetPopover) return;
      const assets = (project && Array.isArray(project.assets)) ? project.assets : [];
      refineAssetBtn.hidden = assets.length === 0;
      if (!assets.length) {
        popoverOpen = false;
        refineAssetPopover.hidden = true;
        return;
      }
      refineAssetPopover.replaceChildren();
      for (const asset of assets) {
        const btn = el("button", "refine-asset-pick");
        btn.type = "button";
        if (String(asset.media_type || "").startsWith("image/")) {
          const img = el("img");
          img.src = assetUrl(project.id, asset);
          img.alt = "";
          btn.append(img);
        }
        btn.append(el("span", "", asset.name || "Asset"), el("small", "", formatSize(asset.size)));
        btn.addEventListener("click", () => {
          popoverOpen = false;
          refineAssetPopover.hidden = true;
          hooks.onInsertAssetInPrompt(asset);
        });
        refineAssetPopover.append(btn);
      }
    }

    if (refineAssetBtn && refineAssetPopover) {
      refineAssetBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        popoverOpen = !popoverOpen;
        refineAssetPopover.hidden = !popoverOpen;
      });
      document.addEventListener("click", (e) => {
        if (popoverOpen && !refineAssetPopover.contains(e.target) && e.target !== refineAssetBtn) {
          popoverOpen = false;
          refineAssetPopover.hidden = true;
        }
      });
    }

    return {
      renderAssetList,
      renderReferenceStudio,
      refreshQuota,
    };
  }

  window.StudioAssets = { create, mediaTypeForFile, ASSET_ACCEPT };
})();
