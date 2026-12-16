(() => {
  "use strict";

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function formatBytes(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return n + " B";
    return (n / 1024).toFixed(1) + " KB";
  }

  function shortLabel(text, max = 46) {
    const clean = String(text || "").replace(/\s+/g, " ").trim();
    return clean.length > max ? clean.slice(0, max - 1) + "…" : clean;
  }

  function create(mount, hooks) {
    let project = null;
    let activeId = null;
    let leftId = null;
    let rightId = null;
    let mode = "wipe"; // wipe | split | onion | diff
    let splitVp = "desktop"; // auto | desktop | phone
    let wipePct = 50;
    let onionPct = 50;
    let diffBlend = false;
    let syncScroll = true;
    let formatDiff = false;
    let mounted = false;
    let diffCacheKey = "";
    let diffToken = 0;
    let hunkIndex = -1;
    let echoGuardUntil = 0;

    let frameA = null;
    let frameB = null;
    let paneA = null;
    let paneB = null;
    let stageEl = null;
    let framesWrap = null;
    let diffWrap = null;
    let handleEl = null;
    let selectA = null;
    let selectB = null;
    let tagCornerA = null;
    let tagCornerB = null;
    let onionWrap = null;
    let vpGroup = null;
    let prettyBtn = null;
    let syncBtn = null;

    const resizeObs = window.ResizeObserver
      ? new ResizeObserver(() => fitSplitFrames())
      : null;

    function allRevisions() {
      if (!project || !Array.isArray(project.alternatives)) return [];
      const out = [];
      for (const alt of project.alternatives) {
        const dirTitle = (alt.direction && alt.direction.title) || "Direction";
        const revs = Array.isArray(alt.revisions) ? alt.revisions : [];
        revs.forEach((rev, idx) => {
          const vNum = revs.length - idx;
          out.push({
            id: rev.id,
            parent_revision_id: rev.parent_revision_id || null,
            alternative_id: alt.id,
            directionTitle: dirTitle,
            vLabel: "v" + vNum,
            instruction: rev.instruction || "Starting prototype",
            created_at: rev.created_at || "",
            score: rev.review_summary && rev.review_summary.score != null
              ? Number(rev.review_summary.score).toFixed(1)
              : null,
          });
        });
      }
      return out;
    }

    function pickDefaults(revs, currentRevId, explicitBaseId) {
      if (!revs.length) return { a: null, b: null };
      const byId = new Map(revs.map((r) => [r.id, r]));
      const b = (currentRevId && byId.get(currentRevId)) || revs[0];
      if (explicitBaseId && byId.has(explicitBaseId) && explicitBaseId !== b.id) {
        return { a: explicitBaseId, b: b.id };
      }
      if (b.parent_revision_id && byId.has(b.parent_revision_id)) {
        return { a: b.parent_revision_id, b: b.id };
      }
      const otherAlt = revs.find((r) => r.alternative_id !== b.alternative_id);
      if (otherAlt) return { a: otherAlt.id, b: b.id };
      const fallback = revs.find((r) => r.id !== b.id) || b;
      return { a: fallback.id, b: b.id };
    }

    function buildShell() {
      mount.replaceChildren();

      const toolbar = el("div", "compare-toolbar");

      const sideA = el("div", "compare-side-pick");
      sideA.append(el("span", "compare-tag", "A"));
      selectA = el("select", "compare-select");
      selectA.setAttribute("aria-label", "Base version A");
      const openABtn = el("button", "compare-mini-btn", "Open");
      openABtn.type = "button";
      openABtn.title = "Make version A the active version";
      openABtn.addEventListener("click", () => { if (leftId) hooks.onOpenRevision(leftId); });
      sideA.append(selectA, openABtn);

      const swapBtn = el("button", "compare-swap-btn", "⇄");
      swapBtn.type = "button";
      swapBtn.title = "Swap A and B";
      swapBtn.setAttribute("aria-label", "Swap base A and candidate B");
      swapBtn.addEventListener("click", () => {
        const tmp = leftId;
        leftId = rightId;
        rightId = tmp;
        syncSelectValues();
        refreshContent();
      });

      const sideB = el("div", "compare-side-pick");
      sideB.append(el("span", "compare-tag is-b", "B"));
      selectB = el("select", "compare-select");
      selectB.setAttribute("aria-label", "Candidate version B");
      const openBBtn = el("button", "compare-mini-btn", "Open");
      openBBtn.type = "button";
      openBBtn.title = "Make version B the active version";
      openBBtn.addEventListener("click", () => { if (rightId) hooks.onOpenRevision(rightId); });
      sideB.append(selectB, openBBtn);

      const spacer = el("span", "canvas-spacer");

      onionWrap = el("div", "compare-onion-controls");
      onionWrap.hidden = true;
      const onionRange = el("input");
      onionRange.type = "range";
      onionRange.min = "0";
      onionRange.max = "100";
      onionRange.value = String(onionPct);
      onionRange.setAttribute("aria-label", "Overlay opacity");
      const diffBlendBtn = el("button", "compare-mini-btn", "Difference");
      diffBlendBtn.type = "button";
      diffBlendBtn.setAttribute("aria-pressed", String(diffBlend));
      onionRange.addEventListener("input", () => {
        onionPct = Number(onionRange.value);
        if (stageEl) stageEl.style.setProperty("--onion", String(onionPct / 100));
      });
      diffBlendBtn.addEventListener("click", () => {
        diffBlend = !diffBlend;
        diffBlendBtn.setAttribute("aria-pressed", String(diffBlend));
        if (stageEl) stageEl.classList.toggle("is-diff-blend", diffBlend);
      });
      onionWrap.append(el("span", "", "Blend"), onionRange, diffBlendBtn);

      vpGroup = el("div", "compare-side-pick");
      vpGroup.hidden = true;
      for (const [key, label] of [["desktop", "1280"], ["phone", "390"], ["auto", "Fit"]]) {
        const b = el("button", "compare-mini-btn", label);
        b.type = "button";
        b.dataset.svp = key;
        b.setAttribute("aria-pressed", String(splitVp === key));
        b.addEventListener("click", () => {
          splitVp = key;
          vpGroup.querySelectorAll("[data-svp]").forEach((btn) => {
            btn.setAttribute("aria-pressed", String(btn.dataset.svp === splitVp));
          });
          fitSplitFrames();
        });
        vpGroup.append(b);
      }

      prettyBtn = el("button", "compare-mini-btn", "✨ Pretty-format");
      prettyBtn.type = "button";
      prettyBtn.hidden = true;
      prettyBtn.title = "Format minified or dense HTML before diffing";
      prettyBtn.setAttribute("aria-pressed", String(formatDiff));
      prettyBtn.addEventListener("click", () => {
        formatDiff = !formatDiff;
        prettyBtn.setAttribute("aria-pressed", String(formatDiff));
        diffCacheKey = "";
        loadDiff();
      });

      syncBtn = el("button", "compare-mini-btn", "Sync scroll");
      syncBtn.type = "button";
      syncBtn.setAttribute("aria-pressed", String(syncScroll));
      syncBtn.addEventListener("click", () => {
        syncScroll = !syncScroll;
        syncBtn.setAttribute("aria-pressed", String(syncScroll));
        tellFramesSync();
      });

      const modeGroup = el("div", "source-tabs");
      modeGroup.setAttribute("role", "group");
      modeGroup.setAttribute("aria-label", "Compare mode");
      for (const [id, label] of [
        ["wipe", "Curtain"],
        ["split", "Split"],
        ["onion", "Onion"],
        ["diff", "Code diff"],
      ]) {
        const btn = el("button", "source-tab" + (mode === id ? " active" : ""), label);
        btn.type = "button";
        btn.dataset.cmode = id;
        btn.addEventListener("click", () => setMode(id));
        modeGroup.append(btn);
      }

      toolbar.append(sideA, swapBtn, sideB, spacer, onionWrap, vpGroup, prettyBtn, syncBtn, modeGroup);

      stageEl = el("div", "compare-stage");
      stageEl.dataset.mode = mode;
      stageEl.style.setProperty("--wipe", wipePct + "%");
      stageEl.style.setProperty("--onion", String(onionPct / 100));

      framesWrap = el("div", "compare-frames");
      paneA = el("div", "compare-pane compare-pane-a");
      frameA = el("iframe");
      frameA.setAttribute("sandbox", "allow-scripts");
      frameA.title = "Base version A preview";
      tagCornerA = el("span", "compare-corner-tag is-a", "A");
      paneA.append(frameA, tagCornerA);

      paneB = el("div", "compare-pane compare-pane-b");
      frameB = el("iframe");
      frameB.setAttribute("sandbox", "allow-scripts");
      frameB.title = "Candidate version B preview";
      tagCornerB = el("span", "compare-corner-tag is-b", "B");
      paneB.append(frameB, tagCornerB);

      frameA.addEventListener("load", () => tellFramesSync());
      frameB.addEventListener("load", () => tellFramesSync());

      handleEl = el("div", "compare-curtain-handle");
      handleEl.tabIndex = 0;
      handleEl.setAttribute("role", "slider");
      handleEl.setAttribute("aria-label", "Curtain wipe position");
      handleEl.setAttribute("aria-valuemin", "0");
      handleEl.setAttribute("aria-valuemax", "100");
      handleEl.setAttribute("aria-valuenow", String(Math.round(wipePct)));
      const grip = el("span", "compare-curtain-grip", "⇄");
      handleEl.append(grip);
      bindCurtainDrag(handleEl);

      framesWrap.append(paneA, paneB, handleEl);

      diffWrap = el("div", "compare-diff-view");
      diffWrap.hidden = true;

      stageEl.append(framesWrap, diffWrap);
      mount.append(toolbar, stageEl);

      selectA.addEventListener("change", () => {
        leftId = selectA.value;
        refreshContent();
      });
      selectB.addEventListener("change", () => {
        rightId = selectB.value;
        refreshContent();
      });

      if (resizeObs) resizeObs.observe(stageEl);
    }

    function bindCurtainDrag(handle) {
      const updateFromClientX = (clientX) => {
        if (!stageEl) return;
        const rect = stageEl.getBoundingClientRect();
        if (!rect.width) return;
        wipePct = Math.max(0, Math.min(100, ((clientX - rect.left) / rect.width) * 100));
        stageEl.style.setProperty("--wipe", wipePct.toFixed(1) + "%");
        handle.setAttribute("aria-valuenow", String(Math.round(wipePct)));
      };
      handle.addEventListener("pointerdown", (event) => {
        if (event.button) return;
        event.preventDefault();
        handle.setPointerCapture(event.pointerId);
        stageEl.classList.add("is-dragging");
        updateFromClientX(event.clientX);
      });
      handle.addEventListener("pointermove", (event) => {
        if (!stageEl || !stageEl.classList.contains("is-dragging")) return;
        updateFromClientX(event.clientX);
      });
      const stop = () => { if (stageEl) stageEl.classList.remove("is-dragging"); };
      handle.addEventListener("pointerup", stop);
      handle.addEventListener("pointercancel", stop);
      handle.addEventListener("keydown", (event) => {
        const step = event.shiftKey ? 10 : 2;
        if (event.key === "ArrowLeft") { event.preventDefault(); wipePct = Math.max(0, wipePct - step); }
        else if (event.key === "ArrowRight") { event.preventDefault(); wipePct = Math.min(100, wipePct + step); }
        else if (event.key === "Home") { event.preventDefault(); wipePct = 0; }
        else if (event.key === "End") { event.preventDefault(); wipePct = 100; }
        else return;
        stageEl.style.setProperty("--wipe", wipePct.toFixed(1) + "%");
        handle.setAttribute("aria-valuenow", String(Math.round(wipePct)));
      });
    }

    function populateSelectors(revs) {
      const fill = (sel, current) => {
        sel.replaceChildren();
        const groups = new Map();
        for (const r of revs) {
          if (!groups.has(r.alternative_id)) groups.set(r.alternative_id, { title: r.directionTitle, list: [] });
          groups.get(r.alternative_id).list.push(r);
        }
        for (const grp of groups.values()) {
          const optgroup = document.createElement("optgroup");
          optgroup.label = grp.title;
          for (const r of grp.list) {
            const label = r.vLabel + (r.score ? " ★" + r.score : "") + " · " + shortLabel(r.instruction, 38);
            const opt = new Option(label, r.id, false, r.id === current);
            optgroup.append(opt);
          }
          sel.append(optgroup);
        }
      };
      fill(selectA, leftId);
      fill(selectB, rightId);
    }

    function syncSelectValues() {
      if (selectA && leftId) selectA.value = leftId;
      if (selectB && rightId) selectB.value = rightId;
    }

    function setMode(nextMode) {
      mode = nextMode;
      if (!stageEl) return;
      stageEl.dataset.mode = mode;
      mount.querySelectorAll("[data-cmode]").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.cmode === mode);
      });
      const isDiff = mode === "diff";
      framesWrap.hidden = isDiff;
      diffWrap.hidden = !isDiff;
      onionWrap.hidden = mode !== "onion";
      vpGroup.hidden = mode !== "split";
      if (prettyBtn) prettyBtn.hidden = !isDiff;
      if (syncBtn) syncBtn.hidden = isDiff;
      fitSplitFrames();
      refreshContent();
    }

    function fitSplitFrames() {
      if (!paneA || !paneB || !frameA || !frameB) return;
      if (mode !== "split" || splitVp === "auto") {
        for (const f of [frameA, frameB]) {
          f.style.width = "100%";
          f.style.height = "100%";
          f.style.transform = "";
        }
        return;
      }
      const targetW = splitVp === "phone" ? 390 : 1280;
      for (const [pane, frame] of [[paneA, frameA], [paneB, frameB]]) {
        const w = pane.clientWidth || 500;
        const h = pane.clientHeight || 500;
        const scale = Math.min(1, w / targetW);
        frame.style.width = Math.round(w / scale) + "px";
        frame.style.height = Math.round(h / scale) + "px";
        frame.style.transform = "scale(" + scale.toFixed(4) + ")";
      }
    }

    function tellFramesSync() {
      const msg = { type: "possibility-studio-sync-scroll", on: Boolean(syncScroll && mounted && mode !== "diff") };
      if (frameA && frameA.contentWindow) frameA.contentWindow.postMessage(msg, "*");
      if (frameB && frameB.contentWindow) frameB.contentWindow.postMessage(msg, "*");
    }

    function refreshContent() {
      if (!mounted) return;
      const revs = allRevisions();
      const byId = new Map(revs.map((r) => [r.id, r]));
      const infoA = byId.get(leftId);
      const infoB = byId.get(rightId);
      if (tagCornerA) tagCornerA.textContent = infoA ? "A · " + infoA.directionTitle + " " + infoA.vLabel : "A";
      if (tagCornerB) tagCornerB.textContent = infoB ? "B · " + infoB.directionTitle + " " + infoB.vLabel : "B";

      if (mode !== "diff") {
        const srcA = leftId ? "/api/revisions/" + encodeURIComponent(leftId) + "/preview?cmp=a" : "";
        const srcB = rightId ? "/api/revisions/" + encodeURIComponent(rightId) + "/preview?cmp=b" : "";
        if (frameA && srcA && frameA.getAttribute("src") !== srcA) frameA.src = srcA;
        if (frameB && srcB && frameB.getAttribute("src") !== srcB) frameB.src = srcB;
        requestAnimationFrame(() => fitSplitFrames());
      } else {
        loadDiff();
      }
      if (hooks.onStateChange) hooks.onStateChange({ baseId: leftId, candidateId: rightId, mode });
    }

    async function loadDiff() {
      if (!leftId || !rightId || !diffWrap) return;
      const key = leftId + "::" + rightId + "::" + (formatDiff ? "1" : "0");
      if (diffCacheKey === key && diffWrap.children.length > 0) return;
      const token = ++diffToken;
      diffWrap.replaceChildren(
        el("p", "field-hint", formatDiff ? "Pretty-formatting HTML and computing diff…" : "Computing structural, token, and source diff…")
      );
      try {
        const data = await hooks.api(
          "/api/revisions/" +
            encodeURIComponent(rightId) +
            "/diff?against=" +
            encodeURIComponent(leftId) +
            "&context=3" +
            (formatDiff ? "&format=1" : "")
        );
        if (token !== diffToken) return;
        diffCacheKey = key;
        renderDiff(data);
      } catch (error) {
        if (token !== diffToken) return;
        diffWrap.replaceChildren(el("p", "form-error", error.message || "Could not compare these versions."));
      }
    }

    function hasMinifiedHunkLines(data) {
      for (const hunk of data.hunks || []) {
        for (const line of hunk.lines || []) {
          if (String(line.text || "").length > 280) return true;
        }
      }
      return false;
    }

    function renderDiff(data) {
      diffWrap.replaceChildren();
      hunkIndex = -1;

      const strip = el("div", "compare-delta-strip");
      const stats = data.stats || {};
      if (formatDiff) {
        strip.append(el("span", "delta-pill", "✨ Pretty-formatted"));
      }
      strip.append(el("span", "delta-pill", formatBytes(stats.bytes_before) + " → " + formatBytes(stats.bytes_after)));
      if (stats.added_lines != null) strip.append(el("span", "delta-pill is-add", "+" + stats.added_lines + " lines"));
      if (stats.removed_lines != null) strip.append(el("span", "delta-pill is-rem", "−" + stats.removed_lines + " lines"));

      for (const sec of data.sections || []) {
        if (sec.change !== "same") {
          strip.append(el("span", "delta-pill", sec.section + ": " + sec.change));
        }
      }
      for (const m of data.metrics || []) {
        strip.append(el("span", "delta-pill", m.key + ": " + String(m.before ?? "–") + " → " + String(m.after ?? "–")));
      }

      if ((data.hunks || []).length > 1) {
        const spacer = el("span", "canvas-spacer");
        const prevH = el("button", "compare-mini-btn", "↑ Prev hunk");
        prevH.type = "button";
        const nextH = el("button", "compare-mini-btn", "↓ Next hunk");
        nextH.type = "button";
        const jump = (delta) => {
          const hunks = diffWrap.querySelectorAll(".diff-hunk");
          if (!hunks.length) return;
          hunkIndex = (hunkIndex + delta + hunks.length) % hunks.length;
          hunks[hunkIndex].scrollIntoView({ block: "start", behavior: "smooth" });
        };
        prevH.addEventListener("click", () => jump(-1));
        nextH.addEventListener("click", () => jump(1));
        strip.append(spacer, prevH, nextH);
      }
      diffWrap.append(strip);

      if (!formatDiff && hasMinifiedHunkLines(data)) {
        const cue = el("div", "compare-minify-cue");
        cue.append(
          el("span", "", "Minified or single-line HTML detected — pretty-format both versions for a readable structural diff.")
        );
        const cueBtn = el("button", "compare-mini-btn", "✨ Pretty-format");
        cueBtn.type = "button";
        cueBtn.addEventListener("click", () => {
          formatDiff = true;
          if (prettyBtn) prettyBtn.setAttribute("aria-pressed", "true");
          diffCacheKey = "";
          loadDiff();
        });
        cue.append(cueBtn);
        diffWrap.append(cue);
      }

      const isColorVal = (val) => Boolean(val) && /^#|^rgb|^hsl|^oklch/i.test(String(val).split("|")[0].trim());
      const colorTokens = (data.tokens || []).filter(
        (t) => (t.kind === "literal" && isColorVal(t.key)) || isColorVal(t.before) || isColorVal(t.after)
      );
      if (colorTokens.length) {
        const tokBox = el("div", "compare-token-deltas");
        for (const tok of colorTokens.slice(0, 28)) {
          const chip = el("span", "token-delta-chip");
          if (tok.kind === "literal") {
            const sw = el("i", "token-delta-swatch");
            sw.style.backgroundColor = tok.key;
            const bCount = tok.before != null ? tok.before + "×" : "0×";
            const aCount = tok.after != null ? tok.after + "×" : "0×";
            chip.append(sw, el("code", "", tok.key), el("small", "", `${bCount} → ${aCount}`));
          } else {
            chip.append(el("code", "", tok.key));
            if (tok.before) {
              const c1 = String(tok.before).split("|")[0].trim();
              if (isColorVal(c1)) {
                const sw1 = el("i", "token-delta-swatch");
                sw1.style.backgroundColor = c1;
                chip.append(sw1);
              }
              chip.append(el("small", "", tok.before));
            }
            chip.append(el("span", "", "→"));
            if (tok.after) {
              const c2 = String(tok.after).split("|")[0].trim();
              if (isColorVal(c2)) {
                const sw2 = el("i", "token-delta-swatch");
                sw2.style.backgroundColor = c2;
                chip.append(sw2);
              }
              chip.append(el("small", "", tok.after));
            } else {
              chip.append(el("small", "", "removed"));
            }
          }
          tokBox.append(chip);
        }
        diffWrap.append(tokBox);
      }

      if (data.identical) {
        diffWrap.append(el("p", "field-hint", "These two versions have byte-for-byte identical HTML source."));
        return;
      }

      if (data.truncated) {
        diffWrap.append(el("p", "branch-cue", "Diff output was truncated due to file size; showing available hunks and token summary."));
      }

      for (const hunk of data.hunks || []) {
        const box = el("section", "diff-hunk");
        box.append(
          el("div", "diff-hunk-head", `@@ -${hunk.old_start},${hunk.old_count} +${hunk.new_start},${hunk.new_count} @@`)
        );
        const table = el("table", "diff-table");
        const tbody = document.createElement("tbody");
        let oldLine = hunk.old_start;
        let newLine = hunk.new_start;
        for (const line of hunk.lines || []) {
          const tr = el("tr", "diff-row is-" + line.op);
          const tdOld = el("td", "diff-ln", line.op === "add" ? "" : String(oldLine++));
          const tdNew = el("td", "diff-ln", line.op === "remove" ? "" : String(newLine++));
          const tdSig = el("td", "diff-sig", line.op === "add" ? "+" : line.op === "remove" ? "−" : " ");
          const tdCode = el("td", "diff-code", String(line.text || "").replace(/\r?\n$/, ""));
          tr.append(tdOld, tdNew, tdSig, tdCode);
          tbody.append(tr);
        }
        table.append(tbody);
        box.append(table);
        diffWrap.append(box);
      }
    }

    window.addEventListener("message", (event) => {
      if (!mounted || !syncScroll || event.origin !== "null") return;
      const data = event.data;
      if (!data || data.type !== "possibility-studio-scroll") return;
      if (performance.now() < echoGuardUntil) return;
      const fromA = frameA && event.source === frameA.contentWindow;
      const fromB = frameB && event.source === frameB.contentWindow;
      if (!fromA && !fromB) return;
      echoGuardUntil = performance.now() + 65;
      const target = fromA ? frameB : frameA;
      if (target && target.contentWindow) {
        target.contentWindow.postMessage(
          { type: "possibility-studio-scroll-to", xRatio: Number(data.xRatio) || 0, yRatio: Number(data.yRatio) || 0 },
          "*"
        );
      }
    });

    document.addEventListener("keydown", (event) => {
      if (!mounted || mode !== "wipe" || !stageEl || document.querySelector("dialog[open]")) return;
      if (event.code === "Space" && !(event.target && event.target.closest("input, textarea, select, button"))) {
        event.preventDefault();
        stageEl.classList.add("is-peeking");
      }
    });
    document.addEventListener("keyup", (event) => {
      if (event.code === "Space" && stageEl) stageEl.classList.remove("is-peeking");
    });

    return {
      open({ projectData, currentRevisionId, againstRevisionId = null, initialMode = null }) {
        project = projectData;
        activeId = currentRevisionId;
        if (!stageEl) buildShell();
        mounted = true;
        if (initialMode) mode = initialMode;
        const revs = allRevisions();
        const picked = pickDefaults(revs, activeId, againstRevisionId);
        leftId = picked.a;
        rightId = picked.b;
        populateSelectors(revs);
        setMode(mode);
      },
      deactivate() {
        mounted = false;
        diffCacheKey = "";
        if (frameA) frameA.removeAttribute("src");
        if (frameB) frameB.removeAttribute("src");
      },
      isActive() {
        return mounted;
      },
      getPreviewWindows() {
        if (!mounted || mode === "diff") return [];
        const wins = [];
        if (frameA && frameA.contentWindow) wins.push(frameA.contentWindow);
        if (frameB && frameB.contentWindow) wins.push(frameB.contentWindow);
        return wins;
      },
    };
  }

  window.StudioCompare = { create };
})();
