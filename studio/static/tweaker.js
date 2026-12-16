(() => {
  "use strict";

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function parsePxNumber(val, fallback = 16) {
    const m = String(val || "").trim().match(/^(-?\d+(?:\.\d+)?)px$/i);
    if (m) return Math.round(Number(m[1]));
    const n = Number.parseFloat(String(val || ""));
    return Number.isFinite(n) ? Math.round(n) : fallback;
  }

  function normalizeHex(raw) {
    const v = String(raw || "").trim().toLowerCase();
    if (/^#[0-9a-f]{6}$/.test(v)) return v;
    if (/^#[0-9a-f]{3}$/.test(v)) {
      return "#" + v[1] + v[1] + v[2] + v[2] + v[3] + v[3];
    }
    return "";
  }

  function validBoxShorthand(prop, value) {
    const v = String(value || "").trim();
    if (!v) return false;
    if (/[;{}<>]|url\s*\(/i.test(v)) return false;
    return typeof CSS !== "undefined" && CSS.supports ? CSS.supports(prop, v) : /^[\d.pxrem%\s-]+$/i.test(v);
  }

  function create({ mountEl, hooks }) {
    let currentTarget = null;
    let initial = null;
    let draft = null;
    let collapsed = false;
    let rafId = 0;

    function computeDiff() {
      if (!initial || !draft || !currentTarget) return {};
      const out = {};
      if (initial.editable_text && draft.text !== initial.text) {
        out.text = draft.text;
      }
      for (const key of ["font_size", "padding", "margin", "border_radius", "color", "background_color", "opacity"]) {
        const cur = String(draft[key] ?? "").trim();
        const base = String(initial[key] ?? "").trim();
        if (cur && cur !== base) {
          out[key] = cur;
        }
      }
      return out;
    }

    function computePreviewPayload() {
      if (!initial || !draft) return {};
      const out = {};
      if (initial.editable_text) {
        out.text = draft.text;
      }
      for (const key of ["font_size", "padding", "margin", "border_radius", "color", "background_color", "opacity"]) {
        const cur = String(draft[key] ?? "").trim();
        const base = String(initial[key] ?? "").trim();
        // Empty string tells PREVIEW_INSPECTOR to restore original property value
        out[key] = cur !== base ? cur : "";
      }
      return out;
    }

    function sendPreview() {
      if (rafId) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        if (!currentTarget || !currentTarget.path) return;
        hooks.postToPreview({
          type: "possibility-studio-tweak-preview",
          path: currentTarget.path,
          changes: computePreviewPayload(),
        });
      });
    }

    function resetPath(path) {
      hooks.postToPreview(
        path
          ? { type: "possibility-studio-tweak-reset", path }
          : { type: "possibility-studio-tweak-reset" }
      );
    }

    function render() {
      if (!mountEl) return;
      mountEl.replaceChildren();
      if (!currentTarget || !initial || !draft) {
        mountEl.hidden = true;
        return;
      }
      mountEl.hidden = false;

      const head = el("div", "tweaker-head");
      const titleGroup = el("div", "tweaker-title-group");
      const badge = el("span", "tweaker-kicker", "✦ Live tweak · $0");
      const elemName = el(
        "code",
        "tweaker-target-code",
        (currentTarget.name ? currentTarget.name + " · " : "") + "<" + (currentTarget.tag || "el") + ">"
      );
      elemName.title = currentTarget.path || "";
      titleGroup.append(badge, elemName);

      const toggleBtn = el("button", "tweaker-collapse-btn", collapsed ? "Expand ▾" : "Hide ▴");
      toggleBtn.type = "button";
      toggleBtn.setAttribute("aria-expanded", String(!collapsed));
      toggleBtn.addEventListener("click", () => {
        collapsed = !collapsed;
        render();
      });
      head.append(titleGroup, toggleBtn);
      mountEl.append(head);

      if (collapsed) return;

      const body = el("div", "tweaker-body");

      let saveBtn = null;
      let resetBtn = null;
      const syncActionButtons = () => {
        const count = Object.keys(computeDiff()).length;
        if (saveBtn) {
          saveBtn.disabled = count === 0;
          saveBtn.textContent = count > 0
            ? `Save as new version ($0) · ${count}`
            : "Save as new version ($0)";
        }
        if (resetBtn) resetBtn.disabled = count === 0;
      };

      // 1. Text Copy
      const textRow = el("div", "tweaker-field");
      textRow.append(el("label", "field-label", initial.editable_text ? "Text copy" : "Text copy (container)"));
      const textInput = el("input", "tweaker-input");
      textInput.type = "text";
      textInput.maxLength = 400;
      if (initial.editable_text) {
        textInput.value = draft.text;
        textInput.placeholder = "Edit element text live…";
        textInput.addEventListener("input", () => {
          draft.text = textInput.value;
          sendPreview();
          syncActionButtons();
        });
      } else {
        textInput.value = currentTarget.text || "";
        textInput.disabled = true;
        textInput.title = "Has child elements — edit copy via AI instruction or Code tab";
      }
      textRow.append(textInput);
      body.append(textRow);

      // 2. Font size & Border radius sliders
      const makePxSlider = (labelTxt, key, min, max, fallbackPx) => {
        const wrap = el("div", "tweaker-field");
        const startNum = parsePxNumber(draft[key], fallbackPx);
        wrap.append(el("label", "field-label", labelTxt));
        const ctrl = el("div", "tweaker-slider-row");
        const range = el("input", "tweaker-range");
        range.type = "range";
        range.min = String(min);
        range.max = String(max);
        range.step = "1";
        range.value = String(Math.max(min, Math.min(max, startNum)));
        range.setAttribute("aria-label", labelTxt);

        const num = el("input", "tweaker-num");
        num.type = "number";
        num.min = String(min);
        num.max = "320";
        num.step = "1";
        num.value = String(startNum);
        num.setAttribute("aria-label", labelTxt + " in pixels");

        const applyPx = (pxVal) => {
          const clean = Math.max(0, Math.min(400, Math.round(Number(pxVal) || 0)));
          draft[key] = clean + "px";
          range.value = String(Math.max(min, Math.min(max, clean)));
          num.value = String(clean);
          sendPreview();
          syncActionButtons();
        };
        range.addEventListener("input", () => applyPx(range.value));
        num.addEventListener("input", () => {
          if (num.value !== "") applyPx(num.value);
        });
        ctrl.append(range, num, el("span", "tweaker-unit", "px"));
        wrap.append(ctrl);
        return wrap;
      };

      body.append(
        makePxSlider("Font size", "font_size", 8, 120, 16),
        makePxSlider("Corner radius", "border_radius", 0, 64, 0)
      );

      // 3. Padding & Margin shorthand grid
      const boxGrid = el("div", "tweaker-grid-2");
      for (const [labelTxt, key, cssProp, ph] of [
        ["Padding", "padding", "padding", "e.g. 12px 20px"],
        ["Margin", "margin", "margin", "e.g. 0 0 16px 0"],
      ]) {
        const col = el("div", "tweaker-field");
        col.append(el("label", "field-label", labelTxt));
        const inp = el("input", "tweaker-input");
        inp.type = "text";
        inp.maxLength = 64;
        inp.value = draft[key] || "";
        inp.placeholder = ph;
        inp.setAttribute("aria-label", labelTxt);
        inp.addEventListener("input", () => {
          const raw = inp.value.trim();
          const normalized = /^\d+$/.test(raw) ? raw + "px" : raw;
          if (!normalized || validBoxShorthand(cssProp, normalized)) {
            inp.classList.remove("is-bad");
            draft[key] = normalized;
            sendPreview();
            syncActionButtons();
          } else {
            inp.classList.add("is-bad");
          }
        });
        col.append(inp);
        boxGrid.append(col);
      }
      body.append(boxGrid);

      // 4. Text Color & Background Color
      const colorGrid = el("div", "tweaker-grid-2");
      const makeColorControl = (labelTxt, key, allowTransparent) => {
        const col = el("div", "tweaker-field");
        col.append(el("label", "field-label", labelTxt));
        const row = el("div", "tweaker-color-row");
        const swatch = el("button", "tweaker-color-swatch");
        swatch.type = "button";
        swatch.setAttribute("aria-label", "Pick " + labelTxt.toLowerCase());

        const hexInput = el("input", "tweaker-input tweaker-hex-input");
        hexInput.type = "text";
        hexInput.maxLength = 16;
        hexInput.spellcheck = false;
        hexInput.value = draft[key] || "";
        hexInput.placeholder = allowTransparent ? "#hex or transparent" : "#rrggbb";

        const paintSwatch = () => {
          const val = draft[key] || "";
          const isTrans = !val || val === "transparent";
          swatch.classList.toggle("is-transparent", isTrans);
          swatch.style.backgroundColor = isTrans ? "transparent" : val;
        };
        paintSwatch();

        const setColorVal = (nextVal) => {
          draft[key] = nextVal;
          hexInput.value = nextVal;
          hexInput.classList.remove("is-bad");
          paintSwatch();
          sendPreview();
          syncActionButtons();
        };

        swatch.addEventListener("click", () => {
          const startHex = normalizeHex(draft[key]) || "#202b29";
          if (window.StudioPicker) {
            window.StudioPicker.open({
              anchor: swatch,
              value: startHex,
              label: labelTxt,
              onInput: (val) => setColorVal(val.slice(0, 7)),
              onCommit: (val) => setColorVal(val.slice(0, 7)),
              onCancel: () => render(),
            });
          }
        });

        hexInput.addEventListener("input", () => {
          const raw = hexInput.value.trim().toLowerCase();
          if (allowTransparent && raw === "transparent") {
            setColorVal("transparent");
            return;
          }
          const hx = normalizeHex(raw);
          if (hx) {
            draft[key] = hx;
            hexInput.classList.remove("is-bad");
            paintSwatch();
            sendPreview();
            syncActionButtons();
          } else {
            hexInput.classList.add("is-bad");
          }
        });

        row.append(swatch, hexInput);
        if (allowTransparent) {
          const clearBtn = el("button", "tweaker-clear-bg", "×");
          clearBtn.type = "button";
          clearBtn.title = "Set transparent background";
          clearBtn.setAttribute("aria-label", "Set transparent background");
          clearBtn.addEventListener("click", () => setColorVal("transparent"));
          row.append(clearBtn);
        }
        col.append(row);
        return col;
      };

      colorGrid.append(
        makeColorControl("Text color", "color", false),
        makeColorControl("Background", "background_color", true)
      );
      body.append(colorGrid);

      // 5. Opacity slider (0 – 1)
      const opWrap = el("div", "tweaker-field");
      opWrap.append(el("label", "field-label", "Opacity"));
      const opRow = el("div", "tweaker-slider-row");
      const opRange = el("input", "tweaker-range");
      opRange.type = "range";
      opRange.min = "0";
      opRange.max = "1";
      opRange.step = "0.01";
      const startOp = Number.isFinite(Number.parseFloat(draft.opacity))
        ? Math.max(0, Math.min(1, Number.parseFloat(draft.opacity)))
        : 1;
      opRange.value = String(startOp);
      opRange.setAttribute("aria-label", "Element opacity");
      const opVal = el("span", "tweaker-unit", Math.round(startOp * 100) + "%");
      opRange.addEventListener("input", () => {
        const v = Math.max(0, Math.min(1, Number(opRange.value)));
        draft.opacity = String(Number(v.toFixed(2)));
        opVal.textContent = Math.round(v * 100) + "%";
        sendPreview();
        syncActionButtons();
      });
      opRow.append(opRange, opVal);
      opWrap.append(opRow);
      body.append(opWrap);

      // Footer
      const foot = el("div", "tweaker-foot");
      resetBtn = el("button", "button-secondary", "Reset");
      resetBtn.type = "button";
      resetBtn.addEventListener("click", () => {
        if (!currentTarget || !initial) return;
        draft = { ...initial };
        resetPath(currentTarget.path);
        render();
      });

      saveBtn = el("button", "button-primary", "Save as new version ($0)");
      saveBtn.type = "button";
      saveBtn.addEventListener("click", async () => {
        const changes = computeDiff();
        if (!currentTarget || !Object.keys(changes).length) return;
        saveBtn.disabled = true;
        saveBtn.textContent = "Saving…";
        try {
          await hooks.onCommitTweak({
            selector_path: currentTarget.path,
            component_name: currentTarget.name || "",
            tag: currentTarget.tag || "",
            text_before: currentTarget.text || "",
            changes,
          });
        } finally {
          if (mountEl.contains(saveBtn)) syncActionButtons();
        }
      });

      foot.append(resetBtn, saveBtn);
      body.append(foot);
      mountEl.append(body);
      syncActionButtons();
    }

    return {
      inspectTarget(target) {
        if (!target || !target.path) {
          this.clear(false);
          return;
        }
        const comp = target.computed || {};
        currentTarget = target;
        initial = {
          editable_text: Boolean(comp.editable_text),
          text: comp.full_text !== undefined && comp.full_text !== "" ? comp.full_text : (target.text || ""),
          font_size: comp.font_size || "16px",
          padding: comp.padding || "0px",
          margin: comp.margin || "0px",
          border_radius: comp.border_radius || "0px",
          color: normalizeHex(comp.color) || "",
          background_color: comp.background_color === "transparent"
            ? "transparent"
            : (normalizeHex(comp.background_color) || "transparent"),
          opacity: comp.opacity || "1",
        };
        draft = { ...initial };
        render();
      },
      removePath(path) {
        if (path) resetPath(path);
        if (currentTarget && currentTarget.path === path) {
          currentTarget = null;
          initial = null;
          draft = null;
          render();
        }
      },
      clear(resetAll = true) {
        if (rafId) {
          cancelAnimationFrame(rafId);
          rafId = 0;
        }
        if (resetAll && currentTarget) resetPath();
        currentTarget = null;
        initial = null;
        draft = null;
        if (mountEl) {
          mountEl.replaceChildren();
          mountEl.hidden = true;
        }
      },
      activePath() {
        return currentTarget ? currentTarget.path : null;
      },
    };
  }

  window.StudioTweaker = { create };
})();
