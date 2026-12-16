(() => {
  "use strict";

  const DEVICES = [
    { key: "desktop", label: "Desktop", w: 1280, h: 800, checkKey: "desktop", soloVp: "desktop" },
    { key: "tablet", label: "Tablet", w: 768, h: 1024, checkKey: null, soloVp: "tablet" },
    { key: "phone", label: "Mobile", w: 390, h: 844, checkKey: "narrow", soloVp: "phone" },
  ];

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function create({ matrixEl, showcaseDialog, showcaseToolbar, showcaseWrap, showcaseError, hooks }) {
    let matrixActive = false;
    let currentRevision = null;
    let slots = [];
    let echoGuardUntil = 0;
    let showcaseTheme = "light";
    let showcaseAbort = null;

    const resizeObs = window.ResizeObserver
      ? new ResizeObserver(() => fitMatrix())
      : null;

    function checkHealthState(revision, checkKey) {
      if (!checkKey) return "unverified";
      const checks = (revision && revision.checks) || null;
      if (!checks || ["skipped", "unavailable", "not_run"].includes(String(checks.status || ""))) {
        return "unverified";
      }
      const view = checks[checkKey];
      if (!view || typeof view !== "object") return "unverified";
      if (view.horizontal_overflow) return "issue";
      if (view.visual && (view.visual.blank_canvases || (view.visual.fallback_text || []).length)) return "issue";
      return "ok";
    }

    function fitMatrix() {
      if (!matrixActive) return;
      for (const item of slots) {
        const availW = item.slot.clientWidth || 300;
        const scale = Math.min(1, availW / item.dev.w);
        item.slot.style.height = Math.round(item.dev.h * scale) + "px";
        item.frame.style.width = item.dev.w + "px";
        item.frame.style.height = item.dev.h + "px";
        item.frame.style.transform = `scale(${scale.toFixed(4)})`;
      }
    }

    function activateMatrix(revision) {
      currentRevision = revision;
      matrixActive = true;
      matrixEl.hidden = false;
      if (!slots.length) {
        matrixEl.replaceChildren();
        slots = DEVICES.map((dev) => {
          const card = el("article", "matrix-card");
          const head = el("header", "matrix-card-head");
          const title = el("span", "matrix-card-title");
          const dot = el("i", "matrix-health-dot");
          title.append(dot, el("span", "", dev.label));
          const dims = el("span", "matrix-dims", `${dev.w}×${dev.h}`);
          const solo = el("button", "matrix-solo-btn", "Solo ⤢");
          solo.type = "button";
          solo.addEventListener("click", () => hooks.onSoloViewport(dev.soloVp));
          head.append(title, dims, solo);

          const slot = el("div", "matrix-frame-slot");
          const frame = el("iframe");
          frame.setAttribute("sandbox", "allow-scripts");
          frame.title = `${dev.label} ${dev.w}×${dev.h} live preview`;
          frame.addEventListener("load", () => {
            if (frame.contentWindow) {
              frame.contentWindow.postMessage({ type: "possibility-studio-sync-scroll", on: true }, "*");
            }
          });
          slot.append(frame);
          card.append(head, slot);
          matrixEl.append(card);
          if (resizeObs) resizeObs.observe(slot);
          return { dev, card, dot, slot, frame };
        });
      }

      if (revision) {
        const stamp = encodeURIComponent(revision.created_at || "");
        for (const item of slots) {
          const st = checkHealthState(revision, item.dev.checkKey);
          item.dot.classList.toggle("is-issue", st === "issue");
          item.dot.classList.toggle("is-unverified", st === "unverified");
          item.dot.title = st === "ok"
            ? "Observed clean in browser checks"
            : st === "issue"
              ? "Observed layout or visual issue at this width"
              : item.dev.checkKey
                ? "Browser checks not run for this version"
                : "Unverified at 768×1024 (automated checks run at 1280px and 390px)";
          const nextSrc = `${revision.preview_url}?matrix=${item.dev.key}&v=${stamp}`;
          if (item.frame.getAttribute("src") !== nextSrc) item.frame.src = nextSrc;
        }
      }
      requestAnimationFrame(fitMatrix);
    }

    function deactivateMatrix() {
      matrixActive = false;
      matrixEl.hidden = true;
      for (const item of slots) {
        item.frame.removeAttribute("src");
      }
    }

    window.addEventListener("message", (event) => {
      if (!matrixActive || event.origin !== "null") return;
      const data = event.data;
      if (!data || data.type !== "possibility-studio-scroll") return;
      if (performance.now() < echoGuardUntil) return;
      const sender = slots.find((s) => s.frame.contentWindow === event.source);
      if (!sender) return;
      echoGuardUntil = performance.now() + 65;
      for (const peer of slots) {
        if (peer !== sender && peer.frame.contentWindow) {
          peer.frame.contentWindow.postMessage(
            { type: "possibility-studio-scroll-to", xRatio: Number(data.xRatio) || 0, yRatio: Number(data.yRatio) || 0 },
            "*"
          );
        }
      }
    });

    async function ensureSnapshot(revisionId, preset, signal = null) {
      let snap = await hooks.api("/api/revisions/" + encodeURIComponent(revisionId) + "/snapshots", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ preset }),
        signal,
      });
      const started = Date.now();
      while (snap && snap.status === "pending" && Date.now() - started < 45_000) {
        if (signal && signal.aborted) throw new DOMException("Aborted", "AbortError");
        await new Promise((r) => setTimeout(r, 950));
        if (signal && signal.aborted) throw new DOMException("Aborted", "AbortError");
        snap = await hooks.api(
          "/api/revisions/" + encodeURIComponent(revisionId) + "/snapshots/" + encodeURIComponent(preset),
          { signal }
        );
      }
      if (snap && snap.status === "pending") {
        throw new Error("Snapshot is still capturing in the background — reopen in a moment.");
      }
      if (!snap || snap.status !== "ready" || !snap.image_url) {
        throw new Error((snap && snap.error) || "Snapshot capture failed (install Playwright Chromium).");
      }
      return snap.image_url;
    }

    async function exportDesktopPng(revision, slug = "prototype") {
      if (!revision) return;
      hooks.showToast("Capturing 2× Retina PNG snapshot…");
      try {
        const url = await ensureSnapshot(revision.id, "desktop");
        const a = document.createElement("a");
        a.href = url;
        a.download = `${slug}-desktop-2x.png`;
        document.body.append(a);
        a.click();
        a.remove();
        hooks.showToast("PNG snapshot ready.");
      } catch (error) {
        hooks.showToast(error.message);
      }
    }

    function loadImage(url) {
      return new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = () => reject(new Error("Could not load snapshot image."));
        img.src = url;
      });
    }

    function wrapLines(ctx, text, maxWidth, maxLines) {
      const words = String(text || "").trim().split(/\s+/).filter(Boolean);
      const lines = [];
      let cur = "";
      for (const w of words) {
        const test = cur ? cur + " " + w : w;
        if (ctx.measureText(test).width > maxWidth && cur) {
          lines.push(cur);
          cur = w;
          if (lines.length >= maxLines - 1) break;
        } else {
          cur = test;
        }
      }
      if (cur && lines.length < maxLines) lines.push(cur);
      return lines;
    }

    function drawShowcaseCanvas(canvas, { project, direction, review, desktopImg, mobileImg, theme }) {
      const W = 2400;
      const H = 1500;
      canvas.width = W;
      canvas.height = H;
      const ctx = canvas.getContext("2d");
      const dark = theme === "dark";

      const bg = dark ? "#1b2130" : "#f2eee5";
      const cardBg = dark ? "#232b3c" : "#fbf9f3";
      const ink = dark ? "#e6dfcd" : "#202b29";
      const muted = dark ? "#a6a094" : "#616d65";
      const line = dark ? "#38425a" : "#d1ccbf";
      const accent = dark ? "#e2805f" : "#c75537";
      const sage = dark ? "#9ab594" : "#758c70";

      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, W, H);

      // Subtle architectural dot grid
      ctx.fillStyle = dark ? "rgba(255,255,255,0.05)" : "rgba(32,43,41,0.08)";
      for (let x = 48; x < W; x += 36) {
        for (let y = 48; y < H; y += 36) {
          ctx.fillRect(x, y, 2, 2);
        }
      }

      // Outer studio sheet border & top terracotta bar
      ctx.strokeStyle = line;
      ctx.lineWidth = 2;
      ctx.strokeRect(64, 64, W - 128, H - 128);
      ctx.fillStyle = accent;
      ctx.fillRect(64, 62, 160, 6);

      // Header kicker
      ctx.fillStyle = accent;
      ctx.font = "700 21px 'Avenir Next', system-ui, sans-serif";
      ctx.fillText("POSSIBILITY / STUDIO  ·  EXPLORATION SHEET", 112, 132);

      if (review && review.score != null) {
        const badgeTxt = `REVIEW  ${Number(review.score).toFixed(1)} / 10  ·  ${String(review.verdict || "").toUpperCase()}`;
        ctx.font = "700 20px ui-monospace, SFMono-Regular, Menlo, monospace";
        const bw = ctx.measureText(badgeTxt).width + 44;
        ctx.fillStyle = cardBg;
        ctx.fillRect(W - 112 - bw, 102, bw, 44);
        ctx.strokeStyle = review.verdict === "ship" ? sage : accent;
        ctx.strokeRect(W - 112 - bw, 102, bw, 44);
        ctx.fillStyle = review.verdict === "ship" ? sage : accent;
        ctx.fillText(badgeTxt, W - 112 - bw + 22, 131);
      }

      // Left column: Title, Direction, Thesis, Palette, Typography
      const leftX = 112;
      const leftW = 700;
      const titleText = (direction && direction.title) || (project && project.title) || "Prototype Study";
      ctx.fillStyle = ink;
      ctx.font = "400 72px Georgia, 'Iowan Old Style', serif";
      const titleLines = wrapLines(ctx, titleText, leftW, 2);
      let cursorY = 236;
      for (const ln of titleLines) {
        ctx.fillText(ln, leftX, cursorY);
        cursorY += 80;
      }

      if (project && project.title && direction && direction.title && project.title !== direction.title) {
        ctx.fillStyle = muted;
        ctx.font = "600 24px 'Avenir Next', system-ui, sans-serif";
        ctx.fillText("Study: " + project.title.slice(0, 48), leftX, cursorY + 4);
        cursorY += 48;
      }

      const thesis = (direction && direction.thesis) || (project && project.brief) || "";
      ctx.fillStyle = ink;
      ctx.font = "400 28px Georgia, 'Iowan Old Style', serif";
      const thesisLines = wrapLines(ctx, thesis, leftW, 5);
      cursorY += 22;
      for (const ln of thesisLines) {
        ctx.fillText(ln, leftX, cursorY);
        cursorY += 42;
      }

      // Palette swatches
      const palette = (direction && Array.isArray(direction.palette) && direction.palette) || [];
      if (palette.length) {
        cursorY = Math.max(cursorY + 46, 760);
        ctx.fillStyle = muted;
        ctx.font = "700 19px 'Avenir Next', system-ui, sans-serif";
        ctx.fillText("DIRECTION PALETTE", leftX, cursorY);
        cursorY += 24;
        const swW = Math.floor((leftW - (palette.length - 1) * 14) / palette.length);
        palette.slice(0, 6).forEach((sw, idx) => {
          const sx = leftX + idx * (swW + 14);
          ctx.fillStyle = sw.hex || "#888";
          ctx.fillRect(sx, cursorY, swW, 86);
          ctx.strokeStyle = line;
          ctx.strokeRect(sx, cursorY, swW, 86);
          ctx.fillStyle = ink;
          ctx.font = "600 18px ui-monospace, Menlo, monospace";
          ctx.fillText(String(sw.hex || "").toUpperCase(), sx, cursorY + 114);
          ctx.fillStyle = muted;
          ctx.font = "500 16px 'Avenir Next', system-ui, sans-serif";
          ctx.fillText(String(sw.name || "").slice(0, 12), sx, cursorY + 138);
        });
        cursorY += 190;
      }

      if (direction && direction.type && direction.type.display) {
        const cleanFam = (s) => (String(s).split(",")[0] || "").replace(/['"]/g, "").trim();
        ctx.fillStyle = muted;
        ctx.font = "700 19px 'Avenir Next', system-ui, sans-serif";
        ctx.fillText("TYPOGRAPHY", leftX, cursorY + 20);
        ctx.fillStyle = ink;
        ctx.font = "400 34px Georgia, serif";
        ctx.fillText(`${cleanFam(direction.type.display)}  /  ${cleanFam(direction.type.body)}`, leftX, cursorY + 64);
      }

      // Right stage: Desktop 1280×800 frame + overlapping Mobile 390×844 frame
      const deskX = 880;
      const deskY = 196;
      const deskW = 1320;
      const deskH = 825;

      ctx.save();
      ctx.shadowColor = "rgba(0,0,0,0.28)";
      ctx.shadowBlur = 48;
      ctx.shadowOffsetY = 20;
      ctx.fillStyle = cardBg;
      ctx.fillRect(deskX, deskY - 38, deskW, deskH + 38);
      ctx.restore();

      ctx.strokeStyle = line;
      ctx.strokeRect(deskX, deskY - 38, deskW, deskH + 38);
      // Window bar dots
      for (let i = 0; i < 3; i += 1) {
        ctx.fillStyle = i === 0 ? accent : line;
        ctx.beginPath();
        ctx.arc(deskX + 22 + i * 18, deskY - 19, 5, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.fillStyle = muted;
      ctx.font = "600 16px ui-monospace, Menlo, monospace";
      ctx.fillText("1280 × 800  ·  DESKTOP STAGE", deskX + 86, deskY - 13);

      if (desktopImg) {
        ctx.drawImage(desktopImg, deskX, deskY, deskW, deskH);
      } else {
        ctx.fillStyle = cardBg;
        ctx.fillRect(deskX, deskY, deskW, deskH);
        ctx.fillStyle = muted;
        ctx.font = "italic 28px Georgia, serif";
        ctx.fillText("Install Playwright Chromium to embed live screenshots.", deskX + 80, deskY + 410);
      }

      if (mobileImg) {
        const mobW = 312;
        const mobH = 675;
        const mobX = deskX + deskW - mobW + 44;
        const mobY = deskY + deskH - mobH + 250;
        ctx.save();
        ctx.shadowColor = "rgba(0,0,0,0.36)";
        ctx.shadowBlur = 42;
        ctx.shadowOffsetY = 16;
        ctx.fillStyle = cardBg;
        ctx.fillRect(mobX - 10, mobY - 32, mobW + 20, mobH + 44);
        ctx.restore();
        ctx.strokeStyle = accent;
        ctx.lineWidth = 2;
        ctx.strokeRect(mobX - 10, mobY - 32, mobW + 20, mobH + 44);
        ctx.fillStyle = muted;
        ctx.font = "600 14px ui-monospace, Menlo, monospace";
        ctx.fillText("390 × 844", mobX + 4, mobY - 11);
        ctx.drawImage(mobileImg, mobX, mobY, mobW, mobH);
      }

      ctx.fillStyle = muted;
      ctx.font = "600 18px ui-monospace, Menlo, monospace";
      ctx.fillText("STANDALONE HTML PROTOTYPE  ·  BUILT IN POSSIBILITY STUDIO", 112, H - 104);
    }

    showcaseDialog.addEventListener("close", () => {
      if (showcaseAbort) {
        showcaseAbort.abort();
        showcaseAbort = null;
      }
    });

    async function openShowcase({ project, revision, alternative, review, slug = "showcase" }) {
      if (!revision) return;
      if (showcaseAbort) showcaseAbort.abort();
      const controller = new AbortController();
      showcaseAbort = controller;
      showcaseError.hidden = true;
      showcaseToolbar.replaceChildren();
      showcaseWrap.replaceChildren(el("p", "field-hint", "Rendering 2× desktop and mobile frames…"));
      if (!showcaseDialog.open) showcaseDialog.showModal();

      const canvas = document.createElement("canvas");
      let desktopImg = null;
      let mobileImg = null;

      try {
        const [dUrl, mUrl] = await Promise.all([
          ensureSnapshot(revision.id, "desktop", controller.signal),
          ensureSnapshot(revision.id, "mobile", controller.signal),
        ]);
        if (controller.signal.aborted) return;
        [desktopImg, mobileImg] = await Promise.all([loadImage(dUrl), loadImage(mUrl)]);
      } catch (error) {
        if (error && error.name === "AbortError") return;
        showcaseError.textContent = error.message;
        showcaseError.hidden = false;
      }

      const repaint = () => {
        drawShowcaseCanvas(canvas, {
          project,
          direction: alternative && alternative.direction,
          review,
          desktopImg,
          mobileImg,
          theme: showcaseTheme,
        });
      };

      const themeGroup = el("div", "source-tabs");
      for (const [id, label] of [["light", "Archival Paper"], ["dark", "Slate Navy"]]) {
        const b = el("button", "source-tab" + (showcaseTheme === id ? " active" : ""), label);
        b.type = "button";
        b.addEventListener("click", () => {
          showcaseTheme = id;
          themeGroup.querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
          repaint();
        });
        themeGroup.append(b);
      }

      const actions = el("div", "profiles-actions");
      const copyBtn = el("button", "button-secondary", "Copy image");
      copyBtn.type = "button";
      copyBtn.addEventListener("click", () => {
        canvas.toBlob(async (blob) => {
          if (!blob || !navigator.clipboard || !window.ClipboardItem) {
            hooks.showToast("Clipboard image copy is not supported in this browser.");
            return;
          }
          try {
            await navigator.clipboard.write([new window.ClipboardItem({ "image/png": blob })]);
            copyBtn.textContent = "Copied!";
            setTimeout(() => { copyBtn.textContent = "Copy image"; }, 1500);
          } catch {
            hooks.showToast("Could not copy image to clipboard.");
          }
        }, "image/png");
      });

      const dlBtn = el("button", "button-primary", "Download 2× PNG ↓");
      dlBtn.type = "button";
      dlBtn.addEventListener("click", () => {
        canvas.toBlob((blob) => {
          if (!blob) return;
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = `${slug}-showcase.png`;
          document.body.append(a);
          a.click();
          a.remove();
          setTimeout(() => URL.revokeObjectURL(url), 2000);
        }, "image/png");
      });

      actions.append(copyBtn, dlBtn);
      showcaseToolbar.append(themeGroup, actions);
      repaint();
      showcaseWrap.replaceChildren(canvas);
    }

    return {
      activateMatrix,
      deactivateMatrix,
      isMatrixActive() {
        return matrixActive;
      },
      getMatrixWindows() {
        if (!matrixActive) return [];
        return slots.map((s) => s.frame.contentWindow).filter(Boolean);
      },
      exportDesktopPng,
      openShowcase,
    };
  }

  window.StudioStage = { create };
})();
