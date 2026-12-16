(() => {
  "use strict";

  const MAX_BYTES = 600_000;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function clientValidateHtml(source) {
    const cleaned = String(source || "").replace(/^[\ufeff \t\r\n]+/, "");
    const bytes = new Blob([cleaned]).size;
    if (!cleaned) return { valid: false, bytes, message: "HTML document is empty." };
    if (bytes > MAX_BYTES) return { valid: false, bytes, message: "Exceeds the 600 KB standalone prototype limit." };
    if (!/^<!doctype\s+html\s*>/i.test(cleaned)) {
      return { valid: false, bytes, message: "Must start with <!doctype html>." };
    }
    if (!/<body\b/i.test(cleaned) || !/<\/body\s*>/i.test(cleaned)) {
      return { valid: false, bytes, message: "Must include a complete <body>…</body>." };
    }
    if (!/<\/html\s*>\s*$/i.test(cleaned)) {
      return { valid: false, bytes, message: "Document must close with </html>." };
    }
    if (/<script\b[^>]*\bsrc\s*=/i.test(cleaned)) {
      return { valid: false, bytes, message: "External <script src> is blocked in standalone prototypes." };
    }
    if (/<link\b[^>]*\bhref\s*=/i.test(cleaned)) {
      return { valid: false, bytes, message: "External <link href> is blocked in standalone prototypes." };
    }
    const blockedTag = cleaned.match(/<\s*(form|iframe|frame|object|embed|base|portal)\b/i);
    if (blockedTag) {
      return { valid: false, bytes, message: `Blocked <${blockedTag[1].toLowerCase()}> element.` };
    }
    const scripts = Array.from(cleaned.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script\s*>/gi), (m) => m[1]).join("\n");
    const netApi = scripts.match(/\b(fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon|importScripts)\b/i);
    if (netApi) {
      return { valid: false, bytes, message: `Network API (${netApi[1]}) is blocked in standalone prototypes.` };
    }
    return { valid: true, bytes, message: `Valid standalone HTML · ${(bytes / 1024).toFixed(1)} KB` };
  }

  function parseLandmarks(source) {
    const out = [];
    const addAt = (label, index) => {
      if (index < 0) return;
      const line = source.slice(0, index).split("\n").length;
      out.push({ label, index, line });
    };
    addAt("<style>", source.search(/<style\b/i));
    addAt("<body>", source.search(/<body\b/i));
    for (const m of source.matchAll(/data-component\s*=\s*["']([^"']{1,32})["']/gi)) {
      if (out.length >= 10) break;
      addAt("§ " + m[1], m.index);
    }
    addAt("<script>", source.search(/<script\b/i));
    return out;
  }

  function create({ panelEl, toggleBtn, mountEl, sizeEl, hooks }) {
    let editing = false;
    let revisionId = null;
    let baseHtml = "";
    let autoRun = true;
    let highlightTimer = null;
    let previewTimer = null;
    let draftReqSerial = 0;

    let landmarksBar = null;
    let gutterEl = null;
    let backdropPre = null;
    let backdropCode = null;
    let textarea = null;
    let draftFrame = null;
    let lintStatus = null;
    let noteInput = null;
    let checkBox = null;
    let saveBtn = null;
    let discardBtn = null;
    let formatBtn = null;

    function buildUI() {
      mountEl.replaceChildren();

      landmarksBar = el("div", "editor-landmarks");

      const split = el("div", "editor-split");
      const codePane = el("div", "editor-code-pane");
      gutterEl = el("pre", "editor-gutter", "1");
      gutterEl.setAttribute("aria-hidden", "true");

      const surface = el("div", "editor-surface");
      backdropPre = el("pre", "editor-backdrop");
      backdropPre.setAttribute("aria-hidden", "true");
      backdropCode = el("code", "language-markup");
      backdropPre.append(backdropCode);

      textarea = el("textarea", "editor-textarea");
      textarea.spellcheck = false;
      textarea.autocomplete = "off";
      textarea.autocapitalize = "off";
      textarea.setAttribute("aria-label", "Live HTML, CSS, and JavaScript source editor");

      surface.append(backdropPre, textarea);
      codePane.append(gutterEl, surface);

      const previewPane = el("div", "editor-preview-pane");
      const previewBar = el("div", "editor-preview-bar");
      previewBar.append(el("strong", "", "Sandboxed hot-preview"));
      const previewBtns = el("div", "profiles-actions");
      formatBtn = el("button", "compare-mini-btn", "✨ Format");
      formatBtn.type = "button";
      formatBtn.title = "Pretty-format HTML, CSS, and JS indentation";
      formatBtn.addEventListener("click", () => formatSource());
      const autoBtn = el("button", "compare-mini-btn", "Auto-run");
      autoBtn.type = "button";
      autoBtn.setAttribute("aria-pressed", String(autoRun));
      autoBtn.addEventListener("click", () => {
        autoRun = !autoRun;
        autoBtn.setAttribute("aria-pressed", String(autoRun));
        if (autoRun) schedulePreview(true, false);
      });
      const runNowBtn = el("button", "compare-mini-btn", "↻ Run");
      runNowBtn.type = "button";
      runNowBtn.addEventListener("click", () => schedulePreview(true, true));
      previewBtns.append(formatBtn, autoBtn, runNowBtn);
      previewBar.append(previewBtns);

      const frameWrap = el("div", "editor-preview-frame-wrap");
      draftFrame = el("iframe");
      draftFrame.setAttribute("sandbox", "allow-scripts");
      draftFrame.title = "Live code draft preview";
      frameWrap.append(draftFrame);
      previewPane.append(previewBar, frameWrap);

      split.append(codePane, previewPane);

      const foot = el("div", "editor-foot");
      lintStatus = el("span", "editor-lint-status", "Ready");
      const spacer = el("span", "canvas-spacer");
      noteInput = el("input", "editor-note-input");
      noteInput.type = "text";
      noteInput.maxLength = 2000;
      noteInput.placeholder = "Version note (optional)…";
      noteInput.setAttribute("aria-label", "Version description for saved code edit");

      const checkLabel = el("label", "editor-check-opt");
      checkBox = el("input");
      checkBox.type = "checkbox";
      checkBox.checked = true;
      checkLabel.append(checkBox, el("span", "", "Browser check"));

      discardBtn = el("button", "source-tool-btn", "Discard");
      discardBtn.type = "button";
      discardBtn.addEventListener("click", () => {
        if (!textarea) return;
        textarea.value = baseHtml;
        syncHighlightNow();
        updateLandmarks();
        schedulePreview(true, true);
      });

      saveBtn = el("button", "button-primary", "Save as new version ↗");
      saveBtn.type = "button";
      saveBtn.style.minHeight = "30px";
      saveBtn.addEventListener("click", () => commitSave());

      foot.append(lintStatus, spacer, noteInput, checkLabel, discardBtn, saveBtn);
      mountEl.append(landmarksBar, split, foot);

      textarea.addEventListener("scroll", () => {
        backdropPre.scrollTop = textarea.scrollTop;
        backdropPre.scrollLeft = textarea.scrollLeft;
        gutterEl.scrollTop = textarea.scrollTop;
      });

      textarea.addEventListener("input", () => {
        scheduleHighlight();
        schedulePreview(false);
      });

      textarea.addEventListener("keydown", (event) => {
        if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === "s") {
          event.preventDefault();
          commitSave();
          return;
        }
        if (event.key === "Tab") {
          event.preventDefault();
          const start = textarea.selectionStart;
          const end = textarea.selectionEnd;
          const val = textarea.value;
          if (start === end && !event.shiftKey) {
            textarea.setRangeText("  ", start, end, "end");
          } else {
            const lineStart = val.lastIndexOf("\n", start - 1) + 1;
            const chunk = val.slice(lineStart, end);
            const transformed = event.shiftKey
              ? chunk.replace(/^ {1,2}/gm, "")
              : chunk.replace(/^/gm, "  ");
            textarea.setRangeText(transformed, lineStart, end, "select");
          }
          scheduleHighlight();
          schedulePreview(false);
        }
      });
    }

    function syncGutter(text) {
      const count = text ? text.split("\n").length : 1;
      const lines = [];
      for (let i = 1; i <= count; i += 1) lines.push(i);
      gutterEl.textContent = lines.join("\n");
      if (sizeEl) {
        const kb = (new Blob([text]).size / 1024).toFixed(1);
        sizeEl.textContent = kb + " KB · " + count + " lines" + (text !== baseHtml ? " · modified" : "");
      }
    }

    function syncHighlightNow() {
      if (!textarea || !backdropCode) return;
      const text = textarea.value;
      syncGutter(text);
      const display = text.endsWith("\n") ? text + " " : text;
      if (window.Prism && window.Prism.languages && window.Prism.languages.markup) {
        backdropCode.innerHTML = window.Prism.highlight(display, window.Prism.languages.markup, "markup");
      } else {
        backdropCode.textContent = display;
      }
      backdropPre.scrollTop = textarea.scrollTop;
      backdropPre.scrollLeft = textarea.scrollLeft;
      const dirty = text !== baseHtml;
      if (discardBtn) discardBtn.disabled = !dirty;
    }

    function scheduleHighlight() {
      clearTimeout(highlightTimer);
      if (!textarea) return;
      if (textarea.value.length < 45_000) {
        requestAnimationFrame(syncHighlightNow);
      } else {
        highlightTimer = setTimeout(syncHighlightNow, 160);
      }
    }

    function updateLandmarks() {
      if (!landmarksBar || !textarea) return;
      const marks = parseLandmarks(textarea.value);
      landmarksBar.replaceChildren(el("span", "asset-card-meta", "Jump:"));
      for (const mk of marks) {
        const btn = el("button", "editor-landmark-pill", `${mk.label} :${mk.line}`);
        btn.type = "button";
        btn.addEventListener("click", () => jumpToOffset(mk.index));
        landmarksBar.append(btn);
      }
    }

    function jumpToOffset(offset) {
      if (!textarea || offset < 0) return;
      textarea.focus();
      const lineEnd = textarea.value.indexOf("\n", offset);
      textarea.setSelectionRange(offset, lineEnd > offset ? lineEnd : offset);
      const lineNum = textarea.value.slice(0, offset).split("\n").length;
      const lineHeight = 19.2;
      textarea.scrollTop = Math.max(0, (lineNum - 5) * lineHeight);
      backdropPre.scrollTop = textarea.scrollTop;
      gutterEl.scrollTop = textarea.scrollTop;
    }

    async function runPreviewDraft(force = false) {
      if (!editing || !textarea || !revisionId) return;
      const check = clientValidateHtml(textarea.value);
      const hardBlocked = !textarea.value.trim() || check.bytes > MAX_BYTES;
      lintStatus.textContent = (check.valid ? "✓ " : "⚠ ") + check.message;
      lintStatus.classList.toggle("is-invalid", !check.valid);
      if (saveBtn) saveBtn.disabled = hardBlocked || textarea.value === baseHtml;
      if (hardBlocked || (!autoRun && !force)) return;
      if (!check.valid && !force) return;

      updateLandmarks();
      const serial = ++draftReqSerial;
      try {
        const res = await hooks.api("/api/revisions/" + encodeURIComponent(revisionId) + "/preview-draft", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source_html: textarea.value }),
        });
        if (serial !== draftReqSerial || !editing) return;
        lintStatus.textContent = `✓ Valid standalone HTML · ${(Number(res.byte_length || check.bytes) / 1024).toFixed(1)} KB`;
        lintStatus.classList.remove("is-invalid");
        if (saveBtn) saveBtn.disabled = textarea.value === baseHtml;
        if (res && res.preview_url && draftFrame) {
          draftFrame.src = res.preview_url;
        }
      } catch (error) {
        if (serial !== draftReqSerial) return;
        lintStatus.textContent = "✕ " + (error.message || "Invalid standalone HTML.");
        lintStatus.classList.add("is-invalid");
      }
    }

    function schedulePreview(immediate, force = false) {
      clearTimeout(previewTimer);
      if (!textarea) return;
      const check = clientValidateHtml(textarea.value);
      const hardBlocked = !textarea.value.trim() || check.bytes > MAX_BYTES;
      lintStatus.textContent = (check.valid ? "✓ " : "⚠ ") + check.message;
      lintStatus.classList.toggle("is-invalid", !check.valid);
      if (saveBtn) saveBtn.disabled = hardBlocked || textarea.value === baseHtml;
      if (immediate) {
        runPreviewDraft(force);
      } else {
        previewTimer = setTimeout(() => runPreviewDraft(false), 320);
      }
    }

    async function formatSource() {
      if (!editing || !textarea || !revisionId || !textarea.value.trim()) return;
      if (formatBtn) formatBtn.disabled = true;
      try {
        const res = await hooks.api("/api/revisions/" + encodeURIComponent(revisionId) + "/format", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source_html: textarea.value }),
        });
        if (!editing || !res || typeof res.formatted_html !== "string") return;
        const changed = res.formatted_html !== textarea.value;
        textarea.value = res.formatted_html;
        textarea.setSelectionRange(0, 0);
        textarea.scrollTop = 0;
        textarea.scrollLeft = 0;
        if (backdropPre) {
          backdropPre.scrollTop = 0;
          backdropPre.scrollLeft = 0;
        }
        if (gutterEl) gutterEl.scrollTop = 0;
        syncHighlightNow();
        updateLandmarks();
        clearTimeout(previewTimer);
        const check = clientValidateHtml(textarea.value);
        const hardBlocked = !textarea.value.trim() || check.bytes > MAX_BYTES;
        if (saveBtn) saveBtn.disabled = hardBlocked || textarea.value === baseHtml;
        const before = res.lines_before != null ? res.lines_before : "?";
        const after = res.lines_after != null ? res.lines_after : textarea.value.split("\n").length;
        const summary = changed
          ? `✓ Formatted · ${before} → ${after} lines`
          : `✓ Already formatted · ${after} lines`;
        lintStatus.textContent = summary;
        lintStatus.classList.remove("is-invalid");

        if (autoRun && changed && !hardBlocked) {
          const serial = ++draftReqSerial;
          hooks
            .api("/api/revisions/" + encodeURIComponent(revisionId) + "/preview-draft", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ source_html: textarea.value }),
            })
            .then((draft) => {
              if (serial !== draftReqSerial || !editing) return;
              if (draft && draft.preview_url && draftFrame) {
                draftFrame.src = draft.preview_url;
              }
              lintStatus.textContent = `${summary} · ${(Number(draft.byte_length || check.bytes) / 1024).toFixed(1)} KB`;
              lintStatus.classList.remove("is-invalid");
            })
            .catch((error) => {
              if (serial !== draftReqSerial || !editing) return;
              lintStatus.textContent = "✕ " + (error.message || "Invalid standalone HTML.");
              lintStatus.classList.add("is-invalid");
            });
        }
      } catch (error) {
        hooks.showToast(error.message || "Could not format HTML.");
      } finally {
        if (formatBtn) formatBtn.disabled = false;
      }
    }

    async function commitSave() {
      if (!editing || !textarea || !revisionId) return;
      const check = clientValidateHtml(textarea.value);
      if (!textarea.value.trim() || check.bytes > MAX_BYTES) {
        hooks.showToast(check.message);
        return;
      }
      if (textarea.value === baseHtml) {
        hooks.showToast("Make an edit in the HTML source before saving a new version.");
        return;
      }
      const note = ((noteInput && noteInput.value.trim()) || "Direct code edit").slice(0, 2000);
      const doBrowserCheck = checkBox ? checkBox.checked : true;
      await hooks.onSaveSourceEdit({
        revisionId,
        sourceHtml: textarea.value,
        instruction: note,
        browserCheck: doBrowserCheck,
      });
    }

    function setEditing(next) {
      editing = Boolean(next);
      panelEl.classList.toggle("is-editing", editing);
      mountEl.hidden = !editing;
      toggleBtn.setAttribute("aria-pressed", String(editing));
      toggleBtn.textContent = editing ? "✓ Exit live studio" : "✎ Edit live";
      if (!editing) {
        clearTimeout(previewTimer);
        if (draftFrame) draftFrame.removeAttribute("src");
        return;
      }
      if (!textarea) buildUI();
      textarea.value = baseHtml;
      textarea.setSelectionRange(0, 0);
      textarea.scrollTop = 0;
      textarea.scrollLeft = 0;
      if (backdropPre) {
        backdropPre.scrollTop = 0;
        backdropPre.scrollLeft = 0;
      }
      if (gutterEl) gutterEl.scrollTop = 0;
      if (noteInput) noteInput.value = "";
      syncHighlightNow();
      updateLandmarks();
      schedulePreview(true);
      requestAnimationFrame(() => {
        textarea.focus({ preventScroll: true });
        textarea.setSelectionRange(0, 0);
        textarea.scrollLeft = 0;
        if (backdropPre) backdropPre.scrollLeft = 0;
      });
    }

    toggleBtn.addEventListener("click", () => setEditing(!editing));

    return {
      loadRevision(rev) {
        revisionId = rev ? rev.id : null;
        baseHtml = (rev && rev.source_html) || "";
        if (editing) {
          textarea.value = baseHtml;
          if (noteInput) noteInput.value = "";
          syncHighlightNow();
          updateLandmarks();
          schedulePreview(true);
        }
      },
      setEditing,
      isEditing() {
        return editing;
      },
      deactivate() {
        if (editing) setEditing(false);
      },
      getPreviewWindows() {
        if (editing && draftFrame && draftFrame.contentWindow) return [draftFrame.contentWindow];
        return [];
      },
      jumpToPick(pick) {
        if (!baseHtml || !pick) return false;
        let idx = -1;
        if (pick.name) {
          idx = baseHtml.indexOf(`data-component="${pick.name}"`);
          if (idx < 0) idx = baseHtml.indexOf(`data-component='${pick.name}'`);
        }
        if (idx < 0 && pick.path) {
          const idMatch = pick.path.match(/#([A-Za-z0-9_-]+)/);
          if (idMatch) {
            idx = baseHtml.indexOf(`id="${idMatch[1]}"`);
            if (idx < 0) idx = baseHtml.indexOf(`id='${idMatch[1]}'`);
          }
        }
        if (idx < 0 && pick.text && pick.text.length >= 4) {
          idx = baseHtml.indexOf(pick.text.slice(0, 28));
        }
        if (idx < 0) return false;
        if (editing && textarea) {
          jumpToOffset(idx);
          return true;
        }
        return idx >= 0;
      },
    };
  }

  window.StudioEditor = { create, clientValidateHtml };
})();
