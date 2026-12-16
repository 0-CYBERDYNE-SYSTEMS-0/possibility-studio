(() => {
  "use strict";

  const KIND_LABELS = {
    prototype: "✦ Build",
    refine: "✎ Refine",
    theme: "◐ Colors",
    source_edit: "</> Code",
    visual_tweak: "✦ Tweak",
    fork: "⑂ Fork",
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function shortText(text, limit = 64) {
    const clean = String(text || "").replace(/\s+/g, " ").trim();
    return clean.length > limit ? clean.slice(0, limit - 1) + "…" : clean;
  }

  function formatUsageTag(usage) {
    if (!usage || !usage.attempts) return "";
    const tok = (Number(usage.prompt_tokens) || 0) + (Number(usage.completion_tokens) || 0);
    const tokStr = tok >= 1000 ? (tok / 1000).toFixed(1) + "k tok" : tok > 0 ? tok + " tok" : "";
    let costStr = "";
    if (usage.estimated_usd_micros != null) {
      const usd = usage.estimated_usd_micros / 1_000_000;
      costStr = usd === 0 ? "$0" : usd < 0.01 ? "<$0.01" : "$" + usd.toFixed(2);
    }
    return [tokStr, costStr].filter(Boolean).join(" · ");
  }

  // Build topological tree & DAG coordinates for an alternative's revisions.
  function buildRevisionDag(revisions) {
    const chrono = [...(revisions || [])].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
    const byId = new Map(chrono.map((r) => [r.id, r]));
    const children = new Map(chrono.map((r) => [r.id, []]));
    const roots = [];

    for (const r of chrono) {
      if (r.parent_revision_id && byId.has(r.parent_revision_id)) {
        children.get(r.parent_revision_id).push(r);
      } else {
        roots.push(r);
      }
    }

    const nodes = [];
    let maxCol = 0;
    let maxRow = 0;

    function walk(rev, col, branchRow, labelPrefix, siblingIndex, siblingTotal) {
      const vBadge = siblingTotal > 1
        ? labelPrefix + String.fromCharCode(97 + (siblingIndex % 26))
        : labelPrefix;
      const kids = children.get(rev.id) || [];
      const node = {
        rev,
        id: rev.id,
        parentId: rev.parent_revision_id && byId.has(rev.parent_revision_id) ? rev.parent_revision_id : null,
        col,
        row: branchRow,
        vBadge,
        childCount: kids.length,
        depth: col,
      };
      nodes.push(node);
      if (col > maxCol) maxCol = col;
      if (branchRow > maxRow) maxRow = branchRow;

      kids.forEach((kid, idx) => {
        const nextRow = idx === 0 ? branchRow : ++maxRow;
        const stepMatch = vBadge.match(/^v(\d+)/);
        const nextNum = stepMatch ? Number(stepMatch[1]) + 1 : col + 2;
        walk(kid, col + 1, nextRow, "v" + nextNum, idx, kids.length);
      });
    }

    roots.forEach((rootRev, rIdx) => {
      const startRow = rIdx === 0 ? 0 : ++maxRow;
      walk(rootRev, 0, startRow, "v1", rIdx, roots.length);
    });

    return { nodes, maxCol, maxRow, byId, children };
  }

  function hasChildren(project, revisionId) {
    if (!project || !revisionId) return false;
    for (const alt of project.alternatives || []) {
      for (const rev of alt.revisions || []) {
        if (rev.parent_revision_id === revisionId) return true;
      }
    }
    return false;
  }

  function originBadgeText(origin) {
    if (!origin || typeof origin !== "object") return "";
    if (origin.kind === "fork") return "Origin · Forked branch";
    if (origin.kind === "remix") {
      const w = Number.isFinite(origin.left_weight) ? origin.left_weight : 50;
      return `Origin · Hybrid ${w}/${100 - w}`;
    }
    return "";
  }

  function paletteMicroStrip(direction) {
    const pal = direction && Array.isArray(direction.palette) ? direction.palette : [];
    if (!pal.length) return null;
    const strip = el("span", "lineage-mini-palette");
    for (const c of pal.slice(0, 6)) {
      const dot = el("i");
      dot.style.backgroundColor = c.hex;
      strip.append(dot);
    }
    return strip;
  }

  function renderHistoryTree(container, { project, activeRevisionId, activeAlternativeId, hooks }) {
    container.replaceChildren();
    if (!project || !Array.isArray(project.alternatives) || project.alternatives.length === 0) {
      container.append(el("p", "history-empty", "Choose a direction to begin a path."));
      return;
    }

    const retryable = new Map();
    for (const op of project.operations || []) {
      if (op.kind === "prototype" && ["failed", "interrupted"].includes(op.status) && op.alternative_id) {
        retryable.set(op.alternative_id, op);
      }
    }

    const failedAlts = [];
    for (const alt of project.alternatives) {
      const revs = alt.revisions || [];
      if (!revs.length && retryable.has(alt.id)) {
        failedAlts.push(alt);
        continue;
      }
      const block = el("div", "lineage-alt-block");
      const head = el("div", "lineage-alt-head");
      const titleWrap = el("span", "lineage-alt-title");
      const strip = paletteMicroStrip(alt.direction);
      if (strip) titleWrap.append(strip);
      titleWrap.append(el("span", "", (alt.direction && alt.direction.title) || "Direction"));
      head.append(titleWrap);

      const originLabel = originBadgeText(alt.origin);
      if (originLabel) head.append(el("span", "lineage-kind-tag", originLabel.replace("Origin · ", "")));
      block.append(head);

      if (!revs.length) {
        if (alt.status !== "generating") {
          const buildRow = el("div", "history-failed-row");
          buildRow.append(el("span", "", alt.origin ? "Unbuilt synthesized direction" : "Unbuilt direction"));
          const buildBtn = el("button", "history-retry", "Build this ↗");
          buildBtn.type = "button";
          buildBtn.addEventListener("click", () => hooks.onBuildAlternative(alt.id));
          buildRow.append(buildBtn);
          block.append(buildRow);
        } else {
          block.append(el("p", "history-state", "Prototype in progress…"));
        }
        container.append(block);
        continue;
      }

      const dag = buildRevisionDag(revs);
      const ul = el("ul", "lineage-tree-list");
      // Show newest-first per branch while preserving branch indentation cues
      const ordered = [...dag.nodes].reverse();
      for (const node of ordered) {
        const rev = node.rev;
        const li = el("li", "lineage-tree-row" + (rev.id === activeRevisionId ? " is-active" : ""));
        const indent = el("span", "lineage-indent");
        if (node.row > 0) indent.textContent = "└─".padStart(Math.min(node.row, 3) * 2, " ");
        else if (node.childCount > 1) indent.textContent = "⑂";
        else indent.textContent = "•";

        const mainBtn = el("button", "lineage-node-main");
        mainBtn.type = "button";
        mainBtn.addEventListener("click", () => hooks.onOpenRevision(rev.id));
        if (hooks.onPrefetchRevision) {
          mainBtn.addEventListener("pointerenter", () => hooks.onPrefetchRevision(rev.id));
        }

        const top = el("span", "lineage-node-top");
        top.append(el("span", "lineage-vbadge", node.vBadge));
        const kindKey = rev.kind || (String(rev.instruction || "").startsWith("Colors:") ? "theme" : "refine");
        top.append(el("span", "lineage-kind-tag", KIND_LABELS[kindKey] || kindKey));

        if (rev.review_summary && rev.review_summary.score != null) {
          const scorePill = el(
            "span",
            "lineage-score-pill is-" + (rev.review_summary.verdict || ""),
            Number(rev.review_summary.score).toFixed(1)
          );
          top.append(scorePill);
        }
        const usageStr = formatUsageTag(rev.usage);
        if (usageStr) top.append(el("small", "asset-card-meta", usageStr));

        const desc = el("span", "lineage-node-desc", shortText(rev.instruction || "Starting prototype", 68));
        mainBtn.append(top, desc);

        const acts = el("div", "lineage-row-actions");
        if (activeRevisionId && rev.id !== activeRevisionId) {
          const cmpBtn = el("button", "lineage-act-btn", "⇄");
          cmpBtn.type = "button";
          cmpBtn.title = "Compare with active version";
          cmpBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            hooks.onCompareWith(rev.id);
          });
          acts.append(cmpBtn);
        }
        const forkBtn = el("button", "lineage-act-btn", "⑂");
        forkBtn.type = "button";
        forkBtn.title = "Fork into a new direction branch";
        forkBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          hooks.onOpenMap(rev.id);
        });
        acts.append(forkBtn);

        li.append(indent, mainBtn, acts);
        ul.append(li);
      }
      block.append(ul);
      container.append(block);
    }

    if (failedAlts.length) {
      const failDetails = el("details", "history-failed");
      failDetails.append(
        el("summary", "", failedAlts.length + (failedAlts.length === 1 ? " failed attempt" : " failed attempts"))
      );
      for (const alt of failedAlts) {
        const op = retryable.get(alt.id);
        const row = el("div", "history-failed-row");
        row.append(
          el("span", "", ((alt.direction && alt.direction.title) || "Direction") + (op.status === "interrupted" ? " · interrupted" : " · failed"))
        );
        const retryBtn = el("button", "history-retry", "Retry ↗");
        retryBtn.type = "button";
        retryBtn.addEventListener("click", () => hooks.onBuildAlternative(alt.id));
        row.append(retryBtn);
        failDetails.append(row);
      }
      container.append(failDetails);
    }
  }

  function setupMapDialog({ dialog, controlsEl, viewportEl, canvasEl, hooks }) {
    let scale = 1;
    let panDrag = null;
    let capturingThumbs = false;

    const applyZoom = () => {
      canvasEl.style.transform = `scale(${scale.toFixed(2)})`;
    };

    viewportEl.addEventListener("pointerdown", (event) => {
      if (event.button || event.target.closest("button, input, a, select")) return;
      panDrag = { x: event.clientX, y: event.clientY, sl: viewportEl.scrollLeft, st: viewportEl.scrollTop };
      viewportEl.classList.add("is-panning");
    });
    window.addEventListener("pointermove", (event) => {
      if (!panDrag) return;
      viewportEl.scrollLeft = panDrag.sl - (event.clientX - panDrag.x);
      viewportEl.scrollTop = panDrag.st - (event.clientY - panDrag.y);
    });
    window.addEventListener("pointerup", () => {
      if (!panDrag) return;
      panDrag = null;
      viewportEl.classList.remove("is-panning");
    });

    async function captureMissingThumbnails(project) {
      if (capturingThumbs || !project) return;
      capturingThumbs = true;
      render(project, hooks.getActiveRevisionId(), null);
      try {
        const missing = [];
        for (const alt of project.alternatives || []) {
          for (const rev of alt.revisions || []) {
            if (!rev.card_snapshot_url) missing.push(rev.id);
          }
        }
        const queued = [];
        for (const revId of missing.slice(0, 12)) {
          try {
            const snap = await hooks.api("/api/revisions/" + encodeURIComponent(revId) + "/snapshots", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ preset: "card" }),
            });
            if (snap && snap.status === "pending") queued.push(revId);
          } catch {
            break;
          }
        }
        const deadline = Date.now() + 35_000;
        let pendingIds = queued;
        while (pendingIds.length > 0 && Date.now() < deadline && dialog.open) {
          await new Promise((r) => setTimeout(r, 900));
          const stillPending = [];
          for (const revId of pendingIds) {
            try {
              const st = await hooks.api("/api/revisions/" + encodeURIComponent(revId) + "/snapshots/card");
              if (st && st.status === "pending") stillPending.push(revId);
            } catch {
              // Settled or unavailable
            }
          }
          pendingIds = stillPending;
        }
        await hooks.onRefreshProject();
      } finally {
        capturingThumbs = false;
        if (dialog.open) render(hooks.getProject(), hooks.getActiveRevisionId(), null);
      }
    }

    function openForkForm(cardEl, rev, directionTitle) {
      const existing = cardEl.querySelector(".lineage-fork-popover");
      if (existing) { existing.remove(); return; }
      const pop = el("form", "lineage-fork-popover");
      const titleInput = el("input");
      titleInput.type = "text";
      titleInput.maxLength = 100;
      titleInput.placeholder = (directionTitle || "Direction") + " (Fork)";
      titleInput.setAttribute("aria-label", "New branch direction title");

      const steerInput = el("input");
      steerInput.type = "text";
      steerInput.maxLength = 2000;
      steerInput.placeholder = "Optional steer (blank = instant $0 clone)";
      steerInput.setAttribute("aria-label", "Optional AI steer instruction");

      const row = el("div", "profiles-actions");
      const submit = el("button", "button-primary", "Fork branch ↗");
      submit.type = "submit";
      submit.style.minHeight = "28px";
      const cancel = el("button", "button-secondary", "Cancel");
      cancel.type = "button";
      cancel.style.minHeight = "28px";
      cancel.addEventListener("click", () => pop.remove());
      row.append(submit, cancel);

      pop.append(titleInput, steerInput, row);
      pop.addEventListener("submit", async (e) => {
        e.preventDefault();
        dialog.close();
        await hooks.onForkRevision(rev.id, {
          title: titleInput.value.trim(),
          steer: steerInput.value.trim(),
        });
      });
      cardEl.append(pop);
      steerInput.focus();
    }

    function render(project, activeRevId, autoForkRevId = null) {
      controlsEl.replaceChildren();
      canvasEl.replaceChildren();
      if (!project) return;

      const zOut = el("button", "button-secondary", "−");
      zOut.type = "button";
      zOut.addEventListener("click", () => { scale = Math.max(0.55, scale - 0.15); applyZoom(); });
      const zReset = el("button", "button-secondary", "100%");
      zReset.type = "button";
      zReset.addEventListener("click", () => { scale = 1; applyZoom(); });
      const zIn = el("button", "button-secondary", "+");
      zIn.type = "button";
      zIn.addEventListener("click", () => { scale = Math.min(1.4, scale + 0.15); applyZoom(); });
      const zFit = el("button", "button-secondary", "Fit");
      zFit.type = "button";
      zFit.title = "Fit widest branch tree to viewport";
      zFit.addEventListener("click", () => fitMapWidth());

      const snapBtn = el("button", "button-secondary", capturingThumbs ? "Capturing previews…" : "Capture missing previews");
      snapBtn.type = "button";
      snapBtn.disabled = capturingThumbs;
      snapBtn.addEventListener("click", () => captureMissingThumbnails(project));

      controlsEl.append(snapBtn, zOut, zReset, zIn, zFit);

      const lanesWrap = el("div", "lineage-lanes");
      const alts = project.alternatives || [];
      if (!alts.length) {
        lanesWrap.append(el("p", "field-hint", "No directions have been built yet. Pick or synthesize a direction first."));
        canvasEl.append(lanesWrap);
        return;
      }

      const CARD_W = 224;
      const CARD_H = 196;
      const GAP_X = 48;
      const GAP_Y = 26;

      for (const alt of alts) {
        const lane = el("section", "lineage-lane");
        const lHead = el("div", "lineage-lane-header");
        const left = el("div", "lineage-alt-title");
        const strip = paletteMicroStrip(alt.direction);
        if (strip) left.append(strip);
        left.append(el("strong", "", (alt.direction && alt.direction.title) || "Direction"));
        const originTxt = originBadgeText(alt.origin);
        if (originTxt) left.append(el("span", "card-origin-badge", originTxt));
        lHead.append(left);

        if (!alt.revisions || !alt.revisions.length) {
          const buildBtn = el("button", "button-primary", "Build this direction ↗");
          buildBtn.type = "button";
          buildBtn.addEventListener("click", () => {
            dialog.close();
            hooks.onBuildAlternative(alt.id);
          });
          lHead.append(buildBtn);
          lane.append(lHead, el("p", "field-hint", (alt.direction && alt.direction.thesis) || ""));
          lanesWrap.append(lane);
          continue;
        }

        lane.append(lHead);
        const dag = buildRevisionDag(alt.revisions);
        const stageW = (dag.maxCol + 1) * (CARD_W + GAP_X);
        const stageH = (dag.maxRow + 1) * (CARD_H + GAP_Y);

        const scrollWrap = el("div", "lineage-dag-scroll");
        const dagStage = el("div", "lineage-dag-stage");
        dagStage.style.width = stageW + "px";
        dagStage.style.height = stageH + "px";

        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("class", "lineage-dag-svg");
        svg.setAttribute("width", String(stageW));
        svg.setAttribute("height", String(stageH));

        const posById = new Map();
        for (const node of dag.nodes) {
          posById.set(node.id, {
            x: node.col * (CARD_W + GAP_X),
            y: node.row * (CARD_H + GAP_Y),
          });
        }

        for (const node of dag.nodes) {
          if (!node.parentId || !posById.has(node.parentId)) continue;
          const from = posById.get(node.parentId);
          const to = posById.get(node.id);
          const x1 = from.x + CARD_W;
          const y1 = from.y + 64;
          const x2 = to.x;
          const y2 = to.y + 64;
          const midX = (x1 + x2) / 2;
          const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
          path.setAttribute("d", `M ${x1} ${y1} C ${midX} ${y1}, ${midX} ${y2}, ${x2} ${y2}`);
          path.setAttribute("fill", "none");
          path.setAttribute("stroke", node.row > 0 ? "var(--orange)" : "var(--line-strong)");
          path.setAttribute("stroke-width", "1.75");
          svg.append(path);
        }
        dagStage.append(svg);

        for (const node of dag.nodes) {
          const rev = node.rev;
          const pos = posById.get(node.id);
          const card = el("article", "lineage-dag-card" + (rev.id === activeRevId ? " is-current" : ""));
          card.style.left = pos.x + "px";
          card.style.top = pos.y + "px";

          const thumb = el("div", "lineage-card-thumb");
          if (rev.card_snapshot_url) {
            const img = el("img");
            img.src = rev.card_snapshot_url;
            img.alt = node.vBadge + " preview";
            img.loading = "lazy";
            thumb.append(img);
          } else {
            const fb = el("div", "lineage-thumb-fallback");
            const st = paletteMicroStrip(alt.direction);
            if (st) fb.append(st);
            fb.append(el("span", "", node.vBadge + " · " + shortText(rev.instruction || "Starting prototype", 34)));
            thumb.append(fb);
          }

          const metaTop = el("div", "lineage-node-top");
          metaTop.append(el("span", "lineage-vbadge", node.vBadge));
          const kindKey = rev.kind || "refine";
          metaTop.append(el("span", "lineage-kind-tag", KIND_LABELS[kindKey] || kindKey));
          if (rev.review_summary && rev.review_summary.score != null) {
            metaTop.append(
              el("span", "lineage-score-pill is-" + (rev.review_summary.verdict || ""), Number(rev.review_summary.score).toFixed(1))
            );
          }

          const desc = el("div", "lineage-node-desc", shortText(rev.instruction || "Starting prototype", 44));
          desc.title = rev.instruction || "Starting prototype";

          const actions = el("div", "lineage-row-actions");
          const openBtn = el("button", "lineage-act-btn", "Open");
          openBtn.type = "button";
          openBtn.addEventListener("click", () => {
            dialog.close();
            hooks.onOpenRevision(rev.id);
          });
          actions.append(openBtn);

          if (activeRevId && rev.id !== activeRevId) {
            const cmpBtn = el("button", "lineage-act-btn", "Compare");
            cmpBtn.type = "button";
            cmpBtn.addEventListener("click", () => {
              dialog.close();
              hooks.onCompareWith(rev.id);
            });
            actions.append(cmpBtn);
          }

          const forkBtn = el("button", "lineage-act-btn", "⑂ Fork");
          forkBtn.type = "button";
          forkBtn.addEventListener("click", () => openForkForm(card, rev, alt.direction && alt.direction.title));
          actions.append(forkBtn);

          card.append(thumb, metaTop, desc, actions);
          dagStage.append(card);
          if (autoForkRevId && rev.id === autoForkRevId) {
            openForkForm(card, rev, alt.direction && alt.direction.title);
            requestAnimationFrame(() => card.scrollIntoView({ block: "center", inline: "center" }));
          }
        }

        scrollWrap.append(dagStage);
        lane.append(scrollWrap);
        lanesWrap.append(lane);
      }
      canvasEl.append(lanesWrap);
    }

    function fitMapWidth() {
      const stages = canvasEl.querySelectorAll(".lineage-dag-stage");
      let widest = 0;
      stages.forEach((st) => { widest = Math.max(widest, st.offsetWidth || 0); });
      const avail = Math.max(320, (viewportEl.clientWidth || 800) - 96);
      scale = widest > avail ? Math.max(0.55, Math.min(1, avail / widest)) : 1;
      applyZoom();
      viewportEl.scrollLeft = 0;
    }

    return {
      open(project, activeRevId, autoForkRevId = null) {
        scale = 1;
        applyZoom();
        render(project, activeRevId, autoForkRevId);
        if (!dialog.open) dialog.showModal();
        requestAnimationFrame(() => {
          const targetCard = canvasEl.querySelector(".lineage-dag-card.is-current");
          if (targetCard) {
            const scroller = targetCard.closest(".lineage-dag-scroll");
            if (scroller) {
              const targetLeft = targetCard.offsetLeft + targetCard.offsetWidth - scroller.clientWidth + 24;
              if (targetLeft > 0) scroller.scrollLeft = targetLeft;
            }
            targetCard.scrollIntoView({ block: "nearest", inline: "nearest" });
          }
        });
      },
    };
  }

  function mountRemix(container, { project, onSubmitRemix }) {
    container.replaceChildren();
    if (!project) return;

    const candidates = [];
    const seenTitles = new Set();
    for (const alt of project.alternatives || []) {
      if (!alt.direction) continue;
      seenTitles.add(alt.direction.title);
      candidates.push({
        key: "alt:" + alt.id,
        alternativeId: alt.id,
        direction: alt.direction,
        label: alt.direction.title + (alt.revisions && alt.revisions.length ? " (Built)" : ""),
      });
    }
    const latestDirs = (project.latest_directions && project.latest_directions.directions) || [];
    for (const dir of latestDirs) {
      if (seenTitles.has(dir.title)) continue;
      candidates.push({
        key: "dir:" + dir.id,
        alternativeId: null,
        direction: dir,
        label: dir.title,
      });
    }

    if (candidates.length < 2) {
      container.append(el("p", "field-hint", "Generate at least two directions to synthesize a hybrid direction."));
      return;
    }

    const head = el("div", "remix-head");
    const headCopy = el("div");
    headCopy.append(el("p", "overline", "Cross-pollinate"), el("h3", "", "Combine two directions"));
    head.append(headCopy);

    const form = el("form");
    const grid = el("div", "remix-grid");

    const makeSelect = (labelText, selectedIdx) => {
      const wrap = el("div");
      wrap.append(el("label", "field-label", labelText));
      const sel = el("select");
      candidates.forEach((c, idx) => sel.append(new Option(c.label, String(idx), false, idx === selectedIdx)));
      wrap.append(sel);
      return { wrap, sel };
    };

    const leftPick = makeSelect("Primary direction", 0);
    const rightPick = makeSelect("Secondary direction", 1);

    const balBox = el("div", "remix-balance-box");
    const balLabels = el("div", "remix-balance-labels");
    const leftPctEl = el("span", "", "60% Left");
    const rightPctEl = el("span", "", "40% Right");
    balLabels.append(leftPctEl, rightPctEl);
    const range = el("input", "remix-range");
    range.type = "range";
    range.min = "10";
    range.max = "90";
    range.step = "5";
    range.value = "60";
    range.setAttribute("aria-label", "Direction synthesis balance");
    range.addEventListener("input", () => {
      const v = Number(range.value);
      leftPctEl.textContent = v + "% Left";
      rightPctEl.textContent = (100 - v) + "% Right";
    });
    balBox.append(balLabels, range);

    grid.append(leftPick.wrap, balBox, rightPick.wrap);

    const foot = el("div", "remix-foot");
    const steerInput = el("input");
    steerInput.type = "text";
    steerInput.maxLength = 1000;
    steerInput.placeholder = "Optional synthesis note (e.g. keep Direction A's typography with Direction B's spatial mechanics)";
    steerInput.setAttribute("aria-label", "Synthesis guidance");
    const submitBtn = el("button", "button-primary", "Synthesize hybrid ↗");
    submitBtn.type = "submit";
    foot.append(steerInput, submitBtn);

    form.append(grid, foot);
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const left = candidates[Number(leftPick.sel.value)];
      const right = candidates[Number(rightPick.sel.value)];
      if (!left || !right || left.key === right.key) {
        onSubmitRemix(null, "Choose two distinct directions to combine.");
        return;
      }
      const payload = {
        left_weight: Number(range.value),
        steer: steerInput.value.trim(),
      };
      if (left.alternativeId && right.alternativeId) {
        payload.left_alternative_id = left.alternativeId;
        payload.right_alternative_id = right.alternativeId;
      } else {
        payload.left_direction = left.direction;
        payload.right_direction = right.direction;
      }
      onSubmitRemix(payload, null);
    });

    container.append(head, form);
  }

  window.StudioLineage = {
    buildRevisionDag,
    hasChildren,
    originBadgeText,
    renderHistoryTree,
    setupMapDialog,
    mountRemix,
  };
})();
