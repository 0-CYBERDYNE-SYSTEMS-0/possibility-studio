(() => {
  "use strict";

  const RECENT_KEY = "studio-picker-recent";
  const THEMES_KEY = "studio-picker-themes";
  const probe = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  probe.canvas.width = probe.canvas.height = 1;

  const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
  const round = (value, places = 0) => Number(value.toFixed(places));

  function parse(text) {
    const value = String(text || "").trim();
    if (!value || !CSS.supports("color", value) || /var\(|currentcolor|inherit|initial|unset/i.test(value)) return null;
    probe.clearRect(0, 0, 1, 1);
    probe.fillStyle = "#000";
    probe.fillStyle = value;
    probe.fillRect(0, 0, 1, 1);
    const [r, g, b, a] = probe.getImageData(0, 0, 1, 1).data;
    return { r, g, b, a: round(a / 255, 3) };
  }

  const hex2 = (value) => Math.round(clamp(value, 0, 255)).toString(16).padStart(2, "0");
  function toHex({ r, g, b, a }) {
    return "#" + hex2(r) + hex2(g) + hex2(b) + (a < 1 ? hex2(a * 255) : "");
  }

  function rgbToHsv({ r, g, b }) {
    const red = r / 255, green = g / 255, blue = b / 255;
    const max = Math.max(red, green, blue), min = Math.min(red, green, blue), delta = max - min;
    let h = 0;
    if (delta) {
      if (max === red) h = ((green - blue) / delta) % 6;
      else if (max === green) h = (blue - red) / delta + 2;
      else h = (red - green) / delta + 4;
      h = (h * 60 + 360) % 360;
    }
    return { h, s: max ? delta / max : 0, v: max };
  }

  function hsvToRgb({ h, s, v }) {
    const f = (n) => {
      const k = (n + h / 60) % 6;
      return v - v * s * Math.max(0, Math.min(k, 4 - k, 1));
    };
    return { r: f(5) * 255, g: f(3) * 255, b: f(1) * 255 };
  }

  const hexOf = (hsv) => toHex({ ...hsvToRgb(hsv), a: hsv.a });

  function rgbToHsl({ r, g, b }) {
    const red = r / 255, green = g / 255, blue = b / 255;
    const max = Math.max(red, green, blue), min = Math.min(red, green, blue), l = (max + min) / 2;
    const delta = max - min;
    const s = delta ? delta / (1 - Math.abs(2 * l - 1)) : 0;
    return { h: rgbToHsv({ r, g, b }).h, s, l };
  }

  const toLinear = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  const fromLinear = (c) => (c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055);

  function rgbToOklch({ r, g, b }) {
    const lr = toLinear(r / 255), lg = toLinear(g / 255), lb = toLinear(b / 255);
    const l = Math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb);
    const m = Math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb);
    const s = Math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb);
    const L = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s;
    const A = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s;
    const B = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;
    return { l: L, c: Math.hypot(A, B), h: (Math.atan2(B, A) * 180 / Math.PI + 360) % 360 };
  }

  function oklchToRgb({ l: L, c, h }) {
    const A = c * Math.cos(h * Math.PI / 180), B = c * Math.sin(h * Math.PI / 180);
    const l = (L + 0.3963377774 * A + 0.2158037573 * B) ** 3;
    const m = (L - 0.1055613458 * A - 0.0638541728 * B) ** 3;
    const s = (L - 0.0894841775 * A - 1.291485548 * B) ** 3;
    const lr = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s;
    const lg = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s;
    const lb = -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s;
    return { r: clamp(fromLinear(lr), 0, 1) * 255, g: clamp(fromLinear(lg), 0, 1) * 255, b: clamp(fromLinear(lb), 0, 1) * 255 };
  }

  function adjust(text, change) {
    const color = parse(text);
    if (!color) return text;
    const lch = rgbToOklch(color);
    const next = change(lch);
    return toHex({ ...oklchToRgb({ l: clamp(next.l, 0, 1), c: clamp(next.c, 0, 0.4), h: (next.h + 360) % 360 }), a: color.a });
  }

  function luminance({ r, g, b }) {
    return 0.2126 * toLinear(r / 255) + 0.7152 * toLinear(g / 255) + 0.0722 * toLinear(b / 255);
  }

  function contrast(first, second) {
    const one = parse(first), two = parse(second);
    if (!one || !two) return null;
    const a = luminance(one), b = luminance(two);
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  }

  function formats(color) {
    const hsl = rgbToHsl(color), lch = rgbToOklch(color);
    const alpha = color.a < 1 ? " / " + round(color.a, 2) : "";
    return {
      HEX: toHex(color),
      RGB: "rgb(" + Math.round(color.r) + " " + Math.round(color.g) + " " + Math.round(color.b) + alpha + ")",
      HSL: "hsl(" + Math.round(hsl.h) + " " + Math.round(hsl.s * 100) + "% " + Math.round(hsl.l * 100) + "%" + alpha + ")",
      OKLCH: "oklch(" + round(lch.l * 100, 1) + "% " + round(lch.c, 3) + " " + Math.round(lch.h) + alpha + ")",
    };
  }

  function readStore(key, fallback = "") {
    try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; }
  }
  function writeStore(key, value) {
    try { localStorage.setItem(key, value); } catch { /* ignore storage errors */ }
  }
  function readList(key) {
    try { const value = JSON.parse(readStore(key, "[]") || "[]"); return Array.isArray(value) ? value : []; }
    catch { return []; }
  }

  function remember(value) {
    const list = [value, ...readList(RECENT_KEY).filter((item) => item !== value)].slice(0, 12);
    writeStore(RECENT_KEY, JSON.stringify(list));
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function chip(value, label, onPick) {
    const button = el("button", "picker-chip");
    button.type = "button";
    button.style.setProperty("--chip", value);
    button.title = (label ? label + " " : "") + value;
    button.setAttribute("aria-label", button.title);
    button.addEventListener("click", () => onPick(value));
    return button;
  }

  function drag(target, onMove) {
    target.addEventListener("pointerdown", (event) => {
      event.preventDefault();
      target.setPointerCapture(event.pointerId);
      target.classList.add("is-dragging");
      const move = (pointer) => {
        const box = target.getBoundingClientRect();
        onMove(clamp((pointer.clientX - box.left) / box.width, 0, 1), clamp((pointer.clientY - box.top) / box.height, 0, 1));
      };
      move(event);
      const up = () => {
        target.classList.remove("is-dragging");
        target.removeEventListener("pointermove", move);
        target.removeEventListener("pointerup", up);
        target.removeEventListener("pointercancel", up);
        target.dispatchEvent(new CustomEvent("dragend"));
      };
      target.addEventListener("pointermove", move);
      target.addEventListener("pointerup", up);
      target.addEventListener("pointercancel", up);
    });
  }

  let current = null;

  function close(commit) {
    if (!current) return;
    const { root, options, state, original, onKey, onDown, onReflow, cancelRaf } = current;
    current = null;
    cancelRaf?.();
    document.removeEventListener("keydown", onKey, true);
    document.removeEventListener("pointerdown", onDown, true);
    window.removeEventListener("resize", onReflow);
    window.removeEventListener("scroll", onReflow, true);
    root.remove();
    const value = hexOf(state);
    if (commit && value !== original) {
      options.onInput?.(value);
      remember(value);
      options.onCommit?.(value);
    } else if (!commit) {
      options.onInput?.(original);
      options.onCancel?.();
    } else {
      options.onNoChange?.();
    }
    options.anchor?.focus?.({ preventScroll: true });
  }

  function open(options) {
    close(true);
    const start = parse(options.value) || { r: 128, g: 128, b: 128, a: 1 };
    const original = toHex(start);
    const state = { ...rgbToHsv(start), a: start.a };
    let format = readStore("studio-picker-format", "HEX") || "HEX";

    const root = el("div", "picker");
    root.setAttribute("role", "dialog");
    root.setAttribute("aria-modal", "true");
    root.setAttribute("aria-label", "Color picker" + (options.label ? " for " + options.label : ""));

    const head = el("div", "picker-head");
    const compare = el("div", "picker-compare");
    const before = el("button", "picker-before");
    before.type = "button";
    before.title = "Back to " + original;
    before.style.setProperty("--chip", original);
    const after = el("span", "picker-after");
    compare.append(before, after);
    const title = el("div", "picker-title");
    title.append(el("strong", "", options.label || "Color"), el("span", "picker-sub", original));
    const closeButton = el("button", "picker-close", "×");
    closeButton.type = "button";
    closeButton.setAttribute("aria-label", "Close color picker");
    head.append(compare, title, closeButton);

    const area = el("div", "picker-area");
    area.tabIndex = 0;
    area.setAttribute("aria-label", "Saturation and brightness. Arrow keys adjust.");
    const areaKnob = el("i", "picker-knob");
    area.append(areaKnob);
    const hue = el("div", "picker-track picker-hue");
    hue.tabIndex = 0;
    hue.setAttribute("aria-label", "Hue. Arrow keys adjust.");
    const hueKnob = el("i", "picker-knob");
    hue.append(hueKnob);
    const alpha = el("div", "picker-track picker-alpha");
    alpha.tabIndex = 0;
    alpha.setAttribute("aria-label", "Opacity. Arrow keys adjust.");
    const alphaFill = el("span", "picker-alpha-fill");
    const alphaKnob = el("i", "picker-knob");
    alpha.append(alphaFill, alphaKnob);

    const fieldRow = el("div", "picker-fields");
    const tabs = el("div", "picker-formats");
    const input = el("input", "picker-input");
    input.spellcheck = false;
    input.setAttribute("aria-label", "Color value");
    for (const name of ["HEX", "RGB", "HSL", "OKLCH"]) {
      const tab = el("button", "picker-format", name);
      tab.type = "button";
      tab.dataset.format = name;
      tab.addEventListener("click", () => { format = name; writeStore("studio-picker-format", name); paint(true); });
      tabs.append(tab);
    }
    const tools = el("div", "picker-tools");
    if ("EyeDropper" in window) {
      const dropper = el("button", "picker-tool", "Pick from screen");
      dropper.type = "button";
      dropper.addEventListener("click", async () => {
        try {
          const result = await new window.EyeDropper().open();
          setColor(parse(result.sRGBHex));
        } catch { /* closed */ }
      });
      tools.append(dropper);
    }
    const copy = el("button", "picker-tool", "Copy");
    copy.type = "button";
    copy.addEventListener("click", () => navigator.clipboard?.writeText(input.value).then(() => { copy.textContent = "Copied"; setTimeout(() => { copy.textContent = "Copy"; }, 1200); }));
    tools.append(copy);
    fieldRow.append(tabs, input, tools);

    const contrastRow = el("div", "picker-contrast");
    const contrastSelect = el("select", "picker-contrast-select");
    contrastSelect.setAttribute("aria-label", "Compare contrast with");
    const others = (options.swatches || []).filter((item) => parse(item.value));
    for (const item of others) {
      const opt = el("option", "", item.label + " " + item.value);
      opt.value = item.value;
      contrastSelect.append(opt);
    }
    if (others.length) {
      const best = others.reduce((top, item) => ((contrast(original, item.value) || 0) > (contrast(original, top.value) || 0) ? item : top), others[0]);
      contrastSelect.value = best.value;
    }
    const contrastValue = el("span", "picker-contrast-value");
    contrastRow.append(el("span", "picker-label", "Contrast with"), contrastSelect, contrastValue);
    contrastSelect.addEventListener("change", () => paint());

    const harmonies = el("div", "picker-row");
    const shades = el("div", "picker-row");
    const pageRow = el("div", "picker-row");
    const recentRow = el("div", "picker-row");
    const section = (label, row) => { const box = el("div", "picker-section"); box.append(el("span", "picker-label", label), row); return box; };

    const foot = el("div", "picker-foot");
    const cancel = el("button", "button-secondary picker-cancel", "Cancel");
    cancel.type = "button";
    const done = el("button", "button-primary picker-done", "Use color");
    done.type = "button";
    foot.append(cancel, done);

    root.append(head, area, hue, alpha, fieldRow);
    if (others.length) root.append(contrastRow);
    root.append(section("Harmonies", harmonies), section("Lighter and darker", shades));
    if (others.length) root.append(section("This page", pageRow));
    const recentList = readList(RECENT_KEY);
    if (recentList.length) root.append(section("Recent", recentRow));
    root.append(foot);
    document.body.append(root);

    function rgba() { return { ...hsvToRgb(state), a: state.a }; }

    let inputRaf = 0;
    const emitInput = () => {
      if (inputRaf) return;
      inputRaf = requestAnimationFrame(() => {
        inputRaf = 0;
        options.onInput?.(hexOf(state));
      });
    };

    function setColor(color, fromInput) {
      if (!color) return;
      const hsv = rgbToHsv(color);
      if (hsv.s === 0 || hsv.v === 0) hsv.h = state.h;
      Object.assign(state, hsv, { a: color.a });
      paint(!fromInput);
      emitInput();
    }

    function fillRow(row, values, label) {
      if (row.children.length === values.length) {
        values.forEach((item, index) => {
          const btn = row.children[index];
          const val = item.value || item;
          const lbl = item.label || label;
          const titleText = (lbl ? lbl + " " : "") + val;
          btn.style.setProperty("--chip", val);
          btn.dataset.value = val;
          btn.title = titleText;
          btn.setAttribute("aria-label", titleText);
        });
        return;
      }
      row.replaceChildren(...values.map((item) => {
        const val = item.value || item;
        const btn = chip(val, item.label || label, () => setColor(parse(btn.dataset.value)));
        btn.dataset.value = val;
        return btn;
      }));
    }

    if (others.length) fillRow(pageRow, others);
    if (recentList.length) fillRow(recentRow, recentList, "Recent");

    function paint(syncInput = true) {
      const color = rgba();
      const hex = toHex(color);
      const opaque = toHex({ ...color, a: 1 });
      area.style.setProperty("--hue", "hsl(" + state.h + " 100% 50%)");
      areaKnob.style.left = state.s * 100 + "%";
      areaKnob.style.top = (1 - state.v) * 100 + "%";
      hueKnob.style.left = state.h / 360 * 100 + "%";
      alpha.style.setProperty("--solid", opaque);
      alphaKnob.style.left = state.a * 100 + "%";
      after.style.setProperty("--chip", hex);
      root.querySelectorAll(".picker-format").forEach((tab) => tab.classList.toggle("is-on", tab.dataset.format === format));
      if (syncInput) input.value = formats(color)[format];
      input.classList.remove("is-bad");
      if (others.length) {
        const ratio = contrast(opaque, contrastSelect.value) || 1;
        const grade = ratio >= 7 ? "AAA" : ratio >= 4.5 ? "AA" : ratio >= 3 ? "AA large" : "Low";
        contrastValue.textContent = ratio.toFixed(2) + ":1 · " + grade;
        contrastValue.dataset.grade = grade === "Low" ? "low" : "ok";
      }
      const lch = rgbToOklch(color);
      fillRow(harmonies, [
        { label: "Complement", value: adjust(hex, (c) => ({ ...c, h: lch.h + 180 })) },
        { label: "Analogous −30°", value: adjust(hex, (c) => ({ ...c, h: lch.h - 30 })) },
        { label: "Analogous +30°", value: adjust(hex, (c) => ({ ...c, h: lch.h + 30 })) },
        { label: "Triad −120°", value: adjust(hex, (c) => ({ ...c, h: lch.h - 120 })) },
        { label: "Triad +120°", value: adjust(hex, (c) => ({ ...c, h: lch.h + 120 })) },
        { label: "Split −150°", value: adjust(hex, (c) => ({ ...c, h: lch.h - 150 })) },
        { label: "Split +150°", value: adjust(hex, (c) => ({ ...c, h: lch.h + 150 })) },
      ]);
      const steps = [-0.3, -0.2, -0.1, 0.1, 0.2, 0.3];
      fillRow(shades, steps.map((step) => ({ label: (step > 0 ? "Lighter " : "Darker ") + Math.abs(step * 100) + "%", value: adjust(hex, (c) => ({ ...c, l: lch.l + step })) })));
    }

    drag(area, (x, y) => { state.s = x; state.v = 1 - y; paint(); emitInput(); });
    drag(hue, (x) => { state.h = x * 360; paint(); emitInput(); });
    drag(alpha, (x) => { state.a = round(x, 2); paint(); emitInput(); });
    const keys = (target, apply) => target.addEventListener("keydown", (event) => {
      const step = event.shiftKey ? 10 : 1;
      const dx = event.key === "ArrowRight" ? step : event.key === "ArrowLeft" ? -step : 0;
      const dy = event.key === "ArrowUp" ? step : event.key === "ArrowDown" ? -step : 0;
      if (!dx && !dy) return;
      event.preventDefault();
      apply(dx, dy);
      paint();
      options.onInput?.(hexOf(state));
    });
    keys(area, (dx, dy) => { state.s = clamp(state.s + dx / 100, 0, 1); state.v = clamp(state.v + dy / 100, 0, 1); });
    keys(hue, (dx, dy) => { state.h = (state.h + dx + dy + 360) % 360; });
    keys(alpha, (dx, dy) => { state.a = round(clamp(state.a + (dx + dy) / 100, 0, 1), 2); });
    input.addEventListener("input", () => {
      const color = parse(input.value);
      if (color) setColor(color, true); else input.classList.add("is-bad");
    });
    input.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); close(true); } });
    before.addEventListener("click", () => setColor(parse(original)));
    closeButton.addEventListener("click", () => close(false));
    cancel.addEventListener("click", () => close(false));
    done.addEventListener("click", () => close(true));

    function place() {
      if (matchMedia("(max-width: 560px)").matches) { root.classList.add("is-sheet"); return; }
      root.classList.remove("is-sheet");
      const gap = 12, box = root.getBoundingClientRect();
      const anchor = options.anchor?.getBoundingClientRect() || { left: innerWidth / 2, right: innerWidth / 2, bottom: innerHeight / 3, top: innerHeight / 3 };
      let left = anchor.left - box.width - 10;
      if (left < gap) left = anchor.right + 10;
      if (left + box.width > innerWidth - gap) left = innerWidth - gap - box.width;
      let top = anchor.top;
      if (top + box.height > innerHeight - gap) top = innerHeight - gap - box.height;
      root.style.left = Math.max(gap, left) + "px";
      root.style.top = Math.max(gap, top) + "px";
    }

    const onKey = (event) => {
      if (event.key === "Escape") { event.stopPropagation(); close(false); return; }
      if (event.key === "Tab") {
        const focusable = [...root.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex]:not([tabindex="-1"])')];
        if (!focusable.length) return;
        const first = focusable[0], last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    };
    const onDown = (event) => { if (!root.contains(event.target) && event.target !== options.anchor) close(true); };
    const onReflow = () => place();
    document.addEventListener("keydown", onKey, true);
    document.addEventListener("pointerdown", onDown, true);
    window.addEventListener("resize", onReflow);
    window.addEventListener("scroll", onReflow, true);
    const cancelRaf = () => { if (inputRaf) { cancelAnimationFrame(inputRaf); inputRaf = 0; } };
    current = { root, options, state, original, onKey, onDown, onReflow, cancelRaf };
    paint();
    place();
    area.focus({ preventScroll: true });
  }

  // Theme panel: edits a saved version's colors, previews them live, saves a new version.
  function mountTheme(container, config) {
    const vars = (config.theme.vars || []).filter((item) => parse(item.value));
    const literals = (config.theme.literals || []).filter((item) => parse(item.value));
    const entries = [
      ...vars.map((item) => ({ key: item.name, kind: "var", label: item.name.replace(/^--/, ""), base: item.value, note: item.declarations > 1 ? item.declarations + " places" : "" })),
      ...literals.map((item) => ({
        key: item.value, kind: "literal", label: item.value, base: item.value, links: item.var_names || [],
        note: item.uses + " uses" + ((item.var_names || []).length ? " · follows " + item.var_names.map((name) => name.replace(/^--/, "")).join(", ") : ""),
      })),
    ];
    const values = new Map(entries.map((entry) => [entry.key, entry.base]));
    const history = [];
    const future = [];
    const buttons = [];

    container.replaceChildren();
    if (!entries.length) {
      container.append(el("p", "theme-empty", "This version has no colors the studio can edit."));
      return { reset() {} };
    }

    const intro = el("p", "theme-intro", "Click a color to edit live, or right-click to copy hex. Canvas and 3D colors update after you save.");
    const strip = el("div", "theme-strip");
    strip.setAttribute("role", "presentation");
    const stripBands = new Map();
    const varGrid = el("div", "theme-grid");
    const literalGrid = el("div", "theme-grid");
    const toolsRow = el("div", "theme-tools");
    const themesRow = el("div", "theme-saved");
    const foot = el("div", "theme-foot");
    const count = el("span", "theme-count");
    const discard = el("button", "button-secondary", "Discard");
    discard.type = "button";
    const save = el("button", "button-primary", "Save as new version");
    save.type = "button";
    foot.append(count, discard, save);

    const swatches = () => entries.map((entry) => ({ label: entry.label, value: values.get(entry.key) }));
    const changed = () => entries.filter((entry) => toHex(parse(values.get(entry.key))) !== toHex(parse(entry.base)));

    function snapshot() { history.push(new Map(values)); if (history.length > 60) history.shift(); future.length = 0; }

    function send() {
      const varMap = {}, literalList = [];
      for (const entry of entries) {
        const value = values.get(entry.key);
        if (entry.kind === "var") varMap[entry.key] = value;
        else if (value !== entry.base) literalList.push({ from: entry.base, to: value });
      }
      config.onPreview?.({ vars: varMap, literals: literalList });
    }

    function tile(entry) {
      const button = el("button", "theme-swatch");
      button.type = "button";
      button.dataset.key = entry.key;
      const sample = el("span", "theme-sample");
      const text = el("span", "theme-text");
      const name = el("strong", "", entry.label);
      const value = el("code", "");
      text.append(name, value);
      if (entry.note) text.append(el("small", "", entry.note));
      button.append(sample, text);
      buttons.push([button, entry]);
      button.addEventListener("click", () => {
        snapshot();
        open({
          anchor: button,
          value: values.get(entry.key),
          label: entry.label,
          swatches: swatches().filter((item) => item.label !== entry.label),
          onInput: (next) => {
            values.set(entry.key, next);
            if (entry.kind === "var") entries.forEach((other) => { if ((other.links || []).includes(entry.key)) values.set(other.key, next); });
            paint();
            send();
          },
          onCommit: () => paint(),
          onCancel: () => { history.pop(); paint(); send(); },
          onNoChange: () => { history.pop(); paint(); },
        });
      });
      button.addEventListener("contextmenu", (event) => {
        event.preventDefault();
        const hex = values.get(entry.key);
        navigator.clipboard?.writeText(hex).then(() => {
          const codeEl = button.querySelector("code");
          if (codeEl) {
            codeEl.textContent = "Copied!";
            setTimeout(() => { codeEl.textContent = values.get(entry.key); }, 1100);
          }
        });
      });
      const band = el("i");
      band.title = entry.label + " · click to edit";
      band.addEventListener("click", () => button.click());
      stripBands.set(entry.key, band);
      strip.append(band);
      return button;
    }

    function paint() {
      if (!buttons.length || !container.contains(buttons[0][0])) return;
      buttons.forEach(([button, entry]) => {
        const value = values.get(entry.key);
        button.querySelector(".theme-sample").style.setProperty("--chip", value);
        button.querySelector("code").textContent = value;
        button.classList.toggle("is-changed", toHex(parse(value)) !== toHex(parse(entry.base)));
        const band = stripBands.get(entry.key);
        if (band) {
          band.style.backgroundColor = value;
          band.title = entry.label + " (" + value + ") · click to edit";
        }
      });
      const total = changed().length;
      count.textContent = total ? total + (total === 1 ? " change" : " changes") : "No changes";
      save.disabled = !total;
      discard.disabled = !total;
      undo.disabled = !history.length;
      redo.disabled = !future.length;
    }

    function everything(change) {
      snapshot();
      for (const entry of entries) values.set(entry.key, adjust(values.get(entry.key), change));
      paint();
      send();
    }

    const action = (label, run, title) => {
      const button = el("button", "theme-tool", label);
      button.type = "button";
      if (title) button.title = title;
      button.addEventListener("click", run);
      toolsRow.append(button);
      return button;
    };
    const undo = action("Undo", () => { if (!history.length) return; future.push(new Map(values)); const prev = history.pop(); prev.forEach((v, k) => values.set(k, v)); paint(); send(); });
    const redo = action("Redo", () => { if (!future.length) return; history.push(new Map(values)); const next = future.pop(); next.forEach((v, k) => values.set(k, v)); paint(); send(); });
    action("Warmer", () => everything((c) => ({ ...c, h: c.h + (c.h > 60 && c.h < 240 ? -12 : 12) })), "Move every hue toward orange");
    action("Cooler", () => everything((c) => ({ ...c, h: c.h + (c.h > 60 && c.h < 240 ? 12 : -12) })), "Move every hue toward blue");
    action("Shift hue", () => everything((c) => ({ ...c, h: c.h + 30 })), "Turn every hue 30 degrees");
    action("More color", () => everything((c) => ({ ...c, c: c.c * 1.2 })));
    action("Less color", () => everything((c) => ({ ...c, c: c.c * 0.8 })));
    action("Lighter", () => everything((c) => ({ ...c, l: c.l + 0.05 })));
    action("Darker", () => everything((c) => ({ ...c, l: c.l - 0.05 })));
    action("Flip light/dark", () => everything((c) => ({ ...c, l: 1 - c.l })), "Swap light and dark, keep the hues");
    const copyCssBtn = action("Copy CSS", () => {
      const varsOut = entries.filter((e) => e.kind === "var").map((e) => "  " + e.key + ": " + values.get(e.key) + ";");
      const litsOut = !varsOut.length
        ? entries.map((e, i) => "  --color-" + (i + 1) + ": " + values.get(e.key) + "; /* " + e.key + " */")
        : [];
      const css = ":root {\n" + [...varsOut, ...litsOut].join("\n") + "\n}";
      navigator.clipboard?.writeText(css).then(() => {
        copyCssBtn.textContent = "Copied!";
        setTimeout(() => { copyCssBtn.textContent = "Copy CSS"; }, 1400);
      });
    }, "Copy the theme colors as CSS");

    function paintThemes() {
      const saved = readList(THEMES_KEY);
      themesRow.replaceChildren(el("span", "picker-label", "Saved themes"));
      for (const theme of saved) {
        const button = el("button", "theme-chip");
        button.type = "button";
        const strip = el("span", "theme-chip-strip");
        Object.values(theme.values).slice(0, 6).forEach((value) => { const dot = el("i"); dot.style.background = value; strip.append(dot); });
        button.append(strip, el("span", "", theme.name));
        button.title = "Apply " + theme.name + " (matching names only)";
        button.addEventListener("click", () => {
          snapshot();
          const ordered = Object.values(theme.values);
          entries.forEach((entry, index) => {
            const value = theme.values[entry.key] || (theme.byOrder ? ordered[index] : null);
            if (value && parse(value)) values.set(entry.key, value);
          });
          paint();
          send();
        });
        const remove = el("button", "theme-chip-remove", "×");
        remove.type = "button";
        remove.setAttribute("aria-label", "Delete theme " + theme.name);
        remove.addEventListener("click", () => {
          writeStore(THEMES_KEY, JSON.stringify(readList(THEMES_KEY).filter((item) => item.name !== theme.name)));
          paintThemes();
        });
        const wrap = el("span", "theme-chip-wrap");
        wrap.append(button, remove);
        themesRow.append(wrap);
      }
      const add = el("button", "theme-tool", "Save these colors as a theme");
      add.type = "button";
      add.addEventListener("click", () => {
        if (themesRow.querySelector(".theme-save-inline")) return;
        const form = el("form", "theme-save-inline");
        const nameInput = el("input", "theme-save-input");
        nameInput.type = "text";
        nameInput.maxLength = 40;
        nameInput.placeholder = "Theme name…";
        nameInput.setAttribute("aria-label", "Theme name");
        const ok = el("button", "theme-tool", "Save");
        ok.type = "submit";
        const cancelBtn = el("button", "theme-tool", "Cancel");
        cancelBtn.type = "button";
        cancelBtn.addEventListener("click", () => form.remove());
        form.addEventListener("submit", (event) => {
          event.preventDefault();
          const name = nameInput.value.trim().slice(0, 40);
          if (!name) return;
          const theme = { name, byOrder: true, values: Object.fromEntries(entries.map((entry) => [entry.key, values.get(entry.key)])) };
          writeStore(THEMES_KEY, JSON.stringify([theme, ...readList(THEMES_KEY).filter((item) => item.name !== name)].slice(0, 24)));
          paintThemes();
        });
        form.append(nameInput, ok, cancelBtn);
        themesRow.append(form);
        nameInput.focus();
      });
      themesRow.append(add);
    }

    discard.addEventListener("click", () => { snapshot(); entries.forEach((entry) => values.set(entry.key, entry.base)); paint(); send(); });
    save.addEventListener("click", async () => {
      const changes = changed().map((entry) => entry.kind === "var"
        ? { kind: "var", name: entry.key, value: toHex(parse(values.get(entry.key))) }
        : { kind: "literal", from: entry.base, value: toHex(parse(values.get(entry.key))) });
      if (!changes.length) return;
      save.disabled = true;
      save.textContent = "Saving…";
      try { await config.onSave(changes); }
      finally { save.textContent = "Save as new version"; paint(); }
    });

    varGrid.append(...entries.filter((e) => e.kind === "var").map(tile));
    literalGrid.append(...entries.filter((e) => e.kind === "literal").map(tile));
    container.append(intro, strip);
    if (varGrid.children.length) container.append(el("h3", "theme-heading", "Theme colors"), varGrid);
    if (literalGrid.children.length) container.append(el("h3", "theme-heading", "Other colors in the code"), literalGrid);
    container.append(el("h3", "theme-heading", "Change all"), toolsRow, themesRow, foot);
    paintThemes();
    paint();

    return {
      reset() { entries.forEach((entry) => values.set(entry.key, entry.base)); history.length = 0; future.length = 0; paint(); send(); },
      openKey(key) { container.querySelector('.theme-swatch[data-key="' + CSS.escape(key) + '"]')?.click(); },
      findByValue(value) {
        const target = toHex(parse(value) || { r: 0, g: 0, b: 0, a: 1 });
        return entries.find((entry) => toHex(parse(entry.base)) === target)?.key || null;
      },
      dirty() { return changed().length > 0; },
    };
  }

  function broadcastPreview(data) {
    const payload = Object.assign({ type: "possibility-studio-theme" }, data || {});
    document.querySelectorAll('iframe[sandbox="allow-scripts"]').forEach((frame) => {
      try {
        if (frame.contentWindow) frame.contentWindow.postMessage(payload, "*");
      } catch {
        // Ignore unloaded frames
      }
    });
  }

  window.StudioPicker = { open, close, mountTheme, broadcastPreview, parse, toHex, contrast };
})();
