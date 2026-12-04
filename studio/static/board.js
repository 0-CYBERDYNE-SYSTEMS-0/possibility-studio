(() => {
  "use strict";

  const TILE_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:";
  const PHASES = [
    ["plan", "Brief"], ["styles", "Styles"], ["layout", "Components"], ["behavior", "Interactions"],
    ["checking", "Browser check"], ["repairing", "Repair"], ["saving", "Save"],
  ];
  const SERVER_STAGES = ["checking", "repairing", "saving"];
  const COLOR_PROPS = new Set(["color", "background-color", "border-top-color", "border-bottom-color", "fill", "stroke", "outline-color"]);
  const FEATURES = [
    ["requestAnimationFrame", "Animation loop"], ["WebGLRenderer", "3D scene"], ["GLTFLoader", "Loads a 3D model"],
    ["IntersectionObserver", "Reveals on scroll"], ["prefers-reduced-motion", "Respects reduced motion"],
    ["localStorage", "Remembers state"], ["getContext(", "Canvas drawing"], [".animate(", "Web animations"],
    ["setInterval(", "Timed updates"], ["<video", "Video playback"],
  ];
  const WRAPPER_NAME = /^app$|(^|-)(layout|shell|page|main|wrapper|container|content)$/i;
  const ANALYZE_MS = 1200;
  const PAGE_MS = 3000;
  const THINK_MS = 700;
  const THINK_CHARS = 6000;
  const LIVE_TILE_MS = 2500;

  function node(tag, className, text) {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (text !== undefined) item.textContent = text;
    return item;
  }

  function hash(text) {
    let value = 0;
    for (let index = 0; index < text.length; index += 1) value = (value * 31 + text.charCodeAt(index)) | 0;
    return value;
  }

  function firstFamily(stack) {
    return (stack.split(",")[0] || stack).trim().replace(/^["']|["']$/g, "");
  }

  function isColor(value) {
    return Boolean(value) && !value.includes("var(") && !/^(inherit|initial|unset|currentcolor|transparent|none)$/i.test(value)
      && CSS.supports("color", value);
  }

  function readTokens(styleText) {
    const tokens = { palette: [], fonts: [], radii: [], shadows: [] };
    const sheet = new CSSStyleSheet();
    try { sheet.replaceSync(styleText); } catch { return tokens; }
    const vars = new Map();
    const rawColors = new Map();
    const fontValues = [];
    const radii = new Map();
    const shadows = new Map();
    const bump = (map, key) => map.set(key, (map.get(key) || 0) + 1);
    const walk = (rules) => {
      for (const rule of rules) {
        if (rule.cssRules && !rule.style) { walk(rule.cssRules); continue; }
        if (!rule.style) continue;
        for (let index = 0; index < rule.style.length; index += 1) {
          const prop = rule.style[index];
          const value = rule.style.getPropertyValue(prop).trim();
          if (!value) continue;
          if (prop.startsWith("--")) { if (!vars.has(prop)) vars.set(prop, value); }
          else if (prop === "font-family") fontValues.push(value);
          else if (prop.endsWith("-radius") && value !== "0px" && value !== "0") bump(radii, value);
          else if (prop === "box-shadow" && value !== "none") bump(shadows, value);
          else if (COLOR_PROPS.has(prop) && isColor(value)) bump(rawColors, value.toLowerCase());
        }
        if (rule.cssRules) walk(rule.cssRules);
      }
    };
    walk(sheet.cssRules);
    const resolve = (value, depth = 0) => {
      const match = value.match(/^var\(\s*(--[\w-]+)\s*(?:,\s*(.+))?\)$/);
      if (!match || depth > 4) return value;
      const next = vars.get(match[1]) || match[2] || "";
      return resolve(next.trim(), depth + 1);
    };
    const seen = new Set();
    for (const [name, value] of vars) {
      const color = resolve(value);
      if (!isColor(color) || seen.has(color.toLowerCase())) continue;
      seen.add(color.toLowerCase());
      tokens.palette.push({ name: name.slice(2), value: color });
    }
    if (tokens.palette.length < 3) {
      for (const [color] of [...rawColors].sort((a, b) => b[1] - a[1])) {
        if (seen.has(color)) continue;
        seen.add(color);
        tokens.palette.push({ name: color, value: color });
      }
    }
    tokens.palette = tokens.palette.slice(0, 10);
    for (const [name, value] of vars) {
      if (/font|family|serif|sans|mono|display/i.test(name) && value.includes(",")) fontValues.push(value);
    }
    const fonts = new Set();
    for (const value of fontValues) {
      const stack = resolve(value);
      if (stack && !stack.includes("var(")) fonts.add(stack);
    }
    tokens.fonts = [...fonts].slice(0, 4);
    tokens.radii = [...radii].sort((a, b) => b[1] - a[1]).slice(0, 3).map(([value]) => value);
    tokens.shadows = [...shadows].sort((a, b) => b[1] - a[1]).slice(0, 2).map(([value]) => value);
    return tokens;
  }

  function readBehaviors(code) {
    const found = [];
    const pattern = /([\w$]+)(?:\([^()]*\))?\s*\.\s*addEventListener\(\s*["'\x60]([\w:-]+)["'\x60]/g;
    for (const match of code.matchAll(pattern)) {
      const label = match[2] + " · " + match[1];
      if (!found.includes(label)) found.push(label);
    }
    for (const [needle, label] of FEATURES) {
      if (code.includes(needle) && !found.includes(label)) found.push(label);
    }
    return found.slice(0, 18);
  }

  function readAssetIds(code) {
    const ids = new Set();
    for (const match of code.matchAll(/studio-asset:([\w-]+)|STUDIO_ASSETS\[\s*["']([\w-]+)/g)) ids.add(match[1] || match[2]);
    return ids;
  }

  function stripRuntime(root, out) {
    for (const script of root.querySelectorAll("script")) script.remove();
    for (const media of root.querySelectorAll("img, video, audio, iframe, object, embed")) {
      const source = media.getAttribute("src") || "";
      if (media.tagName === "IMG" && source.startsWith("data:")) continue;
      const stand = out.createElement("div");
      stand.textContent = media.tagName.toLowerCase() + " · loads after the build";
      stand.setAttribute("style", "display:grid;place-items:center;min-height:120px;width:100%;height:100%;"
        + "border:1px dashed #9a9a90;background:#efede6;color:#5f6962;font:12px system-ui,sans-serif");
      media.replaceWith(stand);
    }
  }

  function shellDocument(doc, styleText) {
    const out = document.implementation.createHTMLDocument("");
    for (const attr of doc.documentElement.attributes) out.documentElement.setAttribute(attr.name, attr.value);
    for (const attr of doc.body.attributes) out.body.setAttribute(attr.name, attr.value);
    const meta = out.createElement("meta");
    meta.httpEquiv = "Content-Security-Policy";
    meta.content = TILE_CSP;
    const style = out.createElement("style");
    style.textContent = styleText;
    out.head.append(meta, style);
    return out;
  }

  function pageDocument(doc, styleText) {
    const out = shellDocument(doc, styleText);
    for (const child of doc.body.childNodes) out.body.append(out.importNode(child, true));
    stripRuntime(out.body, out);
    return "<!doctype html>" + out.documentElement.outerHTML;
  }

  function tileDocument(doc, element, styleText) {
    const out = shellDocument(doc, styleText);
    let parent = out.body;
    const chain = [];
    for (let up = element.parentElement; up && up !== doc.body; up = up.parentElement) chain.unshift(up);
    for (const ancestor of chain) {
      const copy = out.importNode(ancestor, false);
      parent.append(copy);
      parent = copy;
    }
    const clone = out.importNode(element, true);
    clone.setAttribute("data-board-target", "");
    clone.removeAttribute("hidden");
    if (clone.tagName === "DIALOG") clone.setAttribute("open", "");
    stripRuntime(clone, out);
    parent.append(clone);
    return "<!doctype html>" + out.documentElement.outerHTML;
  }

  function analyze(code) {
    const doc = new DOMParser().parseFromString(code, "text/html");
    const styleText = Array.from(doc.querySelectorAll("style"), (item) => item.textContent).join("\n");
    let last = doc.documentElement;
    while (last.lastChild) last = last.lastChild;
    const lower = code.toLowerCase();
    const bodyAt = lower.indexOf("<body");
    const scriptAt = lower.lastIndexOf("<script");
    const phase = !code.trim() ? "plan"
      : bodyAt >= 0 && scriptAt > bodyAt ? "behavior"
        : bodyAt >= 0 ? "layout" : "styles";
    const nested = (item) => Array.from(item.querySelectorAll("[data-component]"))
      .filter((child) => child.parentElement.closest("[data-component]") === item);
    const isWrapper = (item) => item.tagName === "MAIN" || WRAPPER_NAME.test(item.getAttribute("data-component") || "");
    const expand = (item) => {
      const children = nested(item);
      return children.length >= 2 && isWrapper(item) ? children.flatMap(expand) : [item];
    };
    let roots = Array.from(doc.body.querySelectorAll("[data-component]"))
      .filter((item) => !item.parentElement.closest("[data-component]"))
      .flatMap(expand);
    let named = true;
    if (!roots.length) {
      roots = Array.from(doc.body.children).filter((item) => !["SCRIPT", "STYLE"].includes(item.tagName));
      named = false;
    }
    const counts = new Map();
    const components = roots.map((element) => {
      const base = named ? element.getAttribute("data-component")
        : element.id || element.tagName.toLowerCase();
      const seen = counts.get(base) || 0;
      counts.set(base, seen + 1);
      const html = tileDocument(doc, element, styleText);
      return {
        key: base + "#" + seen,
        name: base,
        done: !element.contains(last),
        parts: Array.from(element.querySelectorAll("[data-component]"), (item) => item.getAttribute("data-component")),
        canvas: Boolean(element.querySelector("canvas")),
        html,
        bodyHash: hash(element.outerHTML),
      };
    });
    const scriptText = Array.from(doc.querySelectorAll("script"), (item) => item.textContent).join("\n");
    return {
      phase,
      tokens: readTokens(styleText),
      components,
      pageHtml: bodyAt >= 0 ? pageDocument(doc, styleText) : "",
      styleHash: hash(styleText),
      scriptHash: hash(scriptText),
      behaviors: readBehaviors(scriptText + "\n" + styleText + "\n" + code.slice(bodyAt >= 0 ? bodyAt : code.length)),
      assets: readAssetIds(code),
    };
  }

  function create(mount) {
    let meta = null;
    let view = null;
    let mode = "live";
    let stage = null;
    let seenRepair = false;
    let serial = 0;
    let firstPass = null;
    let lastResult = null;
    let latestCode = "";
    let analyzedAt = 0;
    let pending = null;
    let announced = "";
    let progress = null;
    let baseline = false;
    let baseHashes = null;
    const stats = { shown: { tokens: 0, rate: 0, words: 0 }, frame: 0 };
    let thinkingText = "";
    let thinkingTimer = null;
    const page = { html: "", at: 0, follow: true };
    const tiles = new Map();
    const resizer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const frame = entry.target.firstElementChild;
        if (frame) entry.target.style.setProperty("--s", String(entry.contentRect.width / Number(entry.target.dataset.vw)));
      }
    });

    function viewport() {
      return mount.clientWidth && mount.clientWidth < 640 ? { w: 390, h: 480, key: "narrow" } : { w: 1280, h: 800, key: "wide" };
    }

    function group(title, className) {
      const wrap = node("section", "board-group " + className);
      wrap.append(node("h4", "board-label", title));
      return wrap;
    }

    function build() {
      resizer.disconnect();
      tiles.clear();
      mount.replaceChildren();
      const root = node("div", "board" + (mode === "saved" ? " is-saved" : ""));
      const head = node("header", "board-head");
      const overline = node("p", "board-overline", mode === "saved" ? "How it was built" : meta.instruction !== undefined ? "Refining" : "Building");
      const title = node("h3", "board-title", (meta.direction && meta.direction.title) || meta.title || "Prototype");
      const thesis = node("p", "board-thesis" + (meta.instruction ? " is-instruction" : ""),
        meta.instruction ? "“" + meta.instruction + "”" : (meta.direction && meta.direction.thesis) || "");
      thesis.hidden = !thesis.textContent;
      const phases = node("ol", "board-phases");
      phases.setAttribute("aria-label", "Build phases");
      phases.hidden = mode === "saved";
      const now = node("p", "board-now");
      const live = node("p", "sr-only");
      live.setAttribute("aria-live", "polite");
      const statLine = node("p", "board-stats");
      statLine.hidden = mode === "saved";
      const ticker = node("pre", "board-ticker");
      ticker.setAttribute("aria-hidden", "true");
      ticker.hidden = true;
      head.append(overline, title, thesis, phases, now, statLine, ticker, live);

      const identity = node("div", "board-identity");
      const palette = group("Palette", "board-palette");
      const type = group("Type", "board-type");
      const shape = group("Shape", "board-shape");
      shape.hidden = true;
      identity.append(palette, type, shape);

      const stage = node("div", "board-stage");
      const thinking = group("Model reasoning", "board-thinking");
      thinking.firstChild.append(node("span", "board-count", "the model's own notes, not verified"));
      const thinkText = node("div", "board-think-text");
      thinking.append(thinkText);
      thinking.hidden = true;
      const pageGroup = group("Page so far", "board-page");
      const pageView = node("div", "board-page-view");
      pageGroup.append(pageView);
      pageGroup.hidden = true;
      const main = group("Components", "board-components");
      const count = node("span", "board-count");
      main.firstChild.append(count);
      const diff = node("p", "board-diff");
      diff.hidden = true;
      main.append(diff);
      const grid = node("div", "board-grid");
      const empty = node("p", "board-empty", "Components appear here as the page is laid out.");
      main.append(empty, grid);

      const behave = group("Interactions", "board-behaviors");
      const chips = node("ul", "board-chips");
      const behaveEmpty = node("p", "board-empty", "Event handlers and motion appear here when the script is written.");
      behave.append(behaveEmpty, chips);

      const mood = group("Brief and materials", "board-mood");
      const brief = node("p", "board-brief", meta.brief || "");
      mood.append(brief);
      if (meta.direction && meta.direction.axis) mood.append(node("p", "board-axis", meta.direction.axis));
      if (meta.referenceUrl) {
        const figure = node("figure", "board-reference");
        const image = node("img");
        image.src = meta.referenceUrl;
        image.alt = "Visual reference for this study";
        figure.append(image, node("figcaption", "", "Reference"));
        mood.append(figure);
      }
      const assets = node("ul", "board-assets");
      for (const asset of meta.assets || []) {
        const item = node("li", "board-asset");
        item.dataset.assetId = asset.id;
        item.append(node("b", "", asset.name || "Asset"), node("span", "", (asset.media_type || "file").split("/").pop()));
        assets.append(item);
      }
      if (assets.children.length) mood.append(assets);

      stage.append(thinking, pageGroup, main);
      root.append(head, identity, stage, behave, mood);
      mount.append(root);
      view = { root, diff: root.querySelector(".board-diff"), phases, now, statLine, ticker, live, palette, type, shape, grid, empty, count, chips, behaveEmpty, assets, thinking, thinkText, pageGroup, pageView };
      page.html = "";
      page.at = 0;
      page.follow = true;
      drawPlanned();
      drawPhases("plan");
    }

    function swatchRow(label, colors) {
      const row = node("div", "board-swatch-row");
      row.append(node("span", "board-row-label", label));
      const list = node("ul", "board-swatches");
      colors.forEach((color, index) => {
        const item = node("li", "board-swatch");
        item.tabIndex = 0;
        item.setAttribute("role", "button");
        item.style.animationDelay = index * 55 + "ms";
        const chip = node("span", "board-chip");
        chip.style.backgroundColor = color.value;
        item.title = color.name + " " + color.value;
        item.setAttribute("aria-label", "Edit color " + color.name + " " + color.value);
        item.dataset.value = color.value.toLowerCase();
        item.addEventListener("keydown", (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            item.click();
          }
        });
        item.append(chip, node("b", "", color.name), node("code", "", color.value));
        list.append(item);
      });
      row.append(list);
      return row;
    }

    function specimen(label, stack, sample, large) {
      const item = node("div", "board-specimen" + (large ? " is-display" : ""));
      const text = node("p", "board-specimen-text", sample);
      text.style.fontFamily = stack;
      item.append(text, node("span", "board-specimen-name", label + " · " + firstFamily(stack)));
      return item;
    }

    function drawPlanned() {
      const direction = meta.direction || {};
      view.palette.querySelectorAll(".is-planned").forEach((item) => item.remove());
      view.type.querySelectorAll(".is-planned").forEach((item) => item.remove());
      if (Array.isArray(direction.palette) && direction.palette.length) {
        const row = swatchRow("Planned", direction.palette.map((item) => ({ name: item.name, value: item.hex })));
        row.classList.add("is-planned");
        view.palette.append(row);
      }
      if (direction.type && direction.type.display) {
        const wrap = node("div", "board-specimens is-planned");
        wrap.append(
          specimen("Display", direction.type.display, direction.title || meta.title || "Aa", true),
          specimen("Body", direction.type.body, direction.thesis || "The quick brown fox jumps over the lazy dog.", false),
        );
        view.type.append(wrap);
      }
      if (!view.palette.querySelector(".board-swatch-row")) view.palette.append(node("p", "board-empty is-planned", "Colors appear when the styles are written."));
      if (!view.type.querySelector(".board-specimens")) view.type.append(node("p", "board-empty is-planned", "Typefaces appear when the styles are written."));
    }

    function drawTokens(tokens) {
      view.palette.querySelector(".is-code")?.remove();
      const planned = new Map(Array.from(view.palette.querySelectorAll(".is-planned .board-swatch"), (item) => [item.dataset.value, item]));
      const extra = [];
      for (const color of tokens.palette) {
        const match = planned.get(color.value.toLowerCase());
        if (match) match.classList.add("is-confirmed");
        else extra.push(color);
      }
      if (extra.length) {
        view.palette.querySelector(".board-empty")?.remove();
        const row = swatchRow(planned.size ? "Also in code" : "In code", extra);
        row.classList.add("is-code");
        view.palette.append(row);
      }
      view.type.querySelector(".is-code")?.remove();
      if (tokens.fonts.length) {
        view.type.querySelector(".board-empty")?.remove();
        const wrap = node("div", "board-specimens is-code");
        tokens.fonts.forEach((stack, index) => wrap.append(
          specimen(index === 0 ? "In code" : "Also", stack, index === 0 ? "Aa Bb Gg 0123" : "Aa Bb Gg", index === 0),
        ));
        view.type.append(wrap);
      }
      const shapes = node("div", "board-shapes");
      for (const value of tokens.radii) {
        const item = node("div", "board-shape-item");
        const box = node("span", "board-shape-box");
        box.style.borderRadius = value;
        item.append(box, node("code", "", value));
        shapes.append(item);
      }
      for (const value of tokens.shadows) {
        const item = node("div", "board-shape-item");
        const box = node("span", "board-shape-box is-shadow");
        box.style.boxShadow = value;
        item.append(box, node("code", "", "shadow"));
        shapes.append(item);
      }
      view.shape.querySelector(".board-shapes")?.remove();
      view.shape.hidden = !shapes.children.length;
      if (shapes.children.length) view.shape.append(shapes);
    }

    function badge(component) {
      if (!firstPass) return "";
      if (!firstPass.has(component.name)) return baseline ? "New" : "New in repair";
      return firstPass.get(component.name) === component.bodyHash ? "" : baseline ? "Changed" : "Changed in repair";
    }

    function drawComponents(components) {
      const vp = viewport();
      const visible = components.filter((item) => !/^(?:skip[-_]?link|sr[-_]?only)$/i.test(item.name));
      const keep = new Set();
      const done = visible.filter((item) => item.done).length;
      view.count.textContent = visible.length ? done + (mode === "saved" ? "" : " of " + visible.length + " finished") : "";
      view.empty.hidden = visible.length > 0;
      const now = Date.now();
      visible.forEach((component, order) => {
        keep.add(component.key);
        let tile = tiles.get(component.key);
        if (!tile) {
          const card = node("article", "board-tile");
          const frameWrap = node("div", "board-tile-view");
          const frame = node("iframe");
          frame.setAttribute("sandbox", "allow-same-origin");
          frame.setAttribute("tabindex", "-1");
          frame.title = "Preview of " + component.name;
          frame.addEventListener("load", () => {
            try {
              const target = frame.contentDocument.querySelector("[data-board-target]");
              const bottom = target ? Math.ceil(target.getBoundingClientRect().bottom) : 0;
              const limit = Number(frameWrap.dataset.vh);
              const height = Math.max(90, Math.min(bottom, limit));
              frameWrap.style.setProperty("--vh", String(height));
              card.classList.toggle("is-wide", height / Number(frameWrap.dataset.vw) < 0.3);
            } catch {
              // Keep the full viewport crop when the tile cannot be measured.
            }
          });
          frameWrap.append(frame);
          const label = node("div", "board-tile-label");
          const name = node("b", "", component.name);
          const status = node("span", "board-tile-status");
          label.append(name, status);
          const parts = node("p", "board-tile-parts");
          card.append(frameWrap, label, parts);
          card.style.animationDelay = (tiles.size % 6) * 70 + "ms";
          tile = { card, frameWrap, frame, status, parts, html: "", vp: "", renderedAt: 0 };
          tiles.set(component.key, tile);
          resizer.observe(frameWrap);
        }
        tile.card.style.order = String(component.done ? order + 1 : 0);
        const drawing = !component.done && mode === "live" && stage !== "failed";
        tile.card.classList.toggle("is-live", drawing);
        const note = badge(component);
        tile.status.textContent = drawing ? "drawing…"
          : note || (component.canvas ? "canvas · draws at runtime" : "");
        tile.card.classList.toggle("is-repaired", Boolean(note));
        tile.card.classList.toggle("is-same", baseline && component.done && !note);
        tile.parts.textContent = component.parts.length ? component.parts.slice(0, 6).join(" · ") + (component.parts.length > 6 ? " …" : "") : "";
        tile.parts.hidden = !component.parts.length;
        const stale = tile.html !== component.html || tile.vp !== vp.key;
        const throttled = !component.done && now - tile.renderedAt < LIVE_TILE_MS && tile.vp === vp.key;
        if (stale && !throttled) {
          tile.html = component.html;
          tile.vp = vp.key;
          tile.renderedAt = now;
          tile.frameWrap.dataset.vw = String(vp.w);
          tile.frameWrap.dataset.vh = String(vp.h);
          tile.frameWrap.style.setProperty("--vw", String(vp.w));
          tile.frameWrap.style.setProperty("--fh", String(vp.h));
          if (!tile.frameWrap.style.getPropertyValue("--vh")) tile.frameWrap.style.setProperty("--vh", String(vp.h));
          tile.frameWrap.style.setProperty("--s", String((tile.frameWrap.clientWidth || 300) / vp.w));
          tile.frame.srcdoc = component.html;
        }
        if (!tile.card.isConnected) view.grid.append(tile.card);
      });
      for (const [key, tile] of tiles) {
        if (keep.has(key)) continue;
        resizer.unobserve(tile.frameWrap);
        tile.card.remove();
        tiles.delete(key);
      }
    }

    function drawBehaviors(behaviors, assetIds) {
      view.chips.replaceChildren(...behaviors.map((label) => node("li", "board-behavior", label)));
      view.behaveEmpty.hidden = behaviors.length > 0;
      for (const item of view.assets.children) item.classList.toggle("is-used", assetIds.has(item.dataset.assetId));
    }

    function currentPhase(codePhase) {
      if (mode === "saved") return "done";
      if (stage === "failed") return "failed";
      if (SERVER_STAGES.includes(stage)) return stage;
      return codePhase;
    }

    function drawPhases(codePhase) {
      const phase = currentPhase(codePhase);
      const order = PHASES.map(([key]) => key);
      const reached = phase === "failed" ? (lastResult ? lastResult.phase : "plan") : phase;
      const at = order.indexOf(reached);
      view.phases.replaceChildren(...PHASES
        .filter(([key]) => key !== "repairing" || seenRepair)
        .map(([key, label]) => {
          const item = node("li", "", key === "plan" && meta.instruction !== undefined ? "Instruction" : label);
          const index = order.indexOf(key);
          item.className = key === reached ? (phase === "failed" ? "is-failed" : "is-current")
            : at > index || phase === "done" ? "is-done" : "";
          return item;
        }));
      const result = lastResult;
      const live = result && result.components.find((item) => !item.done);
      const finished = result ? result.components.filter((item) => item.done).length : 0;
      const thinking = progress && progress.tokens === 0 && progress.reasoning_chunks > 0;
      const waited = progress ? Math.round(progress.elapsed) : 0;
      const text = phase === "plan" ? (thinking ? "Planning the page before writing code · " : "Reading the brief · ")
          + (waited >= 60 ? Math.floor(waited / 60) + "m " + String(waited % 60).padStart(2, "0") + "s" : waited + "s") + "."
        : phase === "styles" ? "Writing styles · " + (result ? result.tokens.palette.length : 0) + " colors, "
          + (result ? result.tokens.fonts.length : 0) + " typefaces so far."
          : phase === "layout" ? (live ? "Laying out " + live.name : "Laying out the page") + " · " + finished + " finished."
            : phase === "behavior" ? "Wiring interactions · " + (result ? result.behaviors.length : 0) + " found."
              : phase === "checking" ? "Opening it in Chromium at desktop and narrow widths."
                : phase === "repairing" ? "Rewriting the page to fix what the browser check found."
                  : phase === "saving" ? "Saving this version to history."
                    : phase === "failed" ? "Stopped before a version was saved." : "";
      view.now.textContent = text;
      view.now.hidden = !text;
      const label = (PHASES.find(([key]) => key === phase) || [null, ""])[1];
      if (label && label !== announced) {
        announced = label;
        view.live.textContent = "Build phase: " + label;
      }
    }

    function render() {
      pending = null;
      analyzedAt = Date.now();
      lastResult = analyze(latestCode);
      drawTokens(lastResult.tokens);
      drawComponents(lastResult.components);
      drawBehaviors(lastResult.behaviors, lastResult.assets);
      drawPhases(lastResult.phase);
      drawPage(false);
      drawTicker();
      drawDiff();
      const compact = lastResult.phase !== "plan";
      if (compact !== view.thinking.classList.contains("is-compact")) {
        view.thinking.classList.toggle("is-compact", compact);
        view.thinkText.scrollTop = view.thinkText.scrollHeight;
      }
    }

    function drawDiff() {
      if (!baseline || !lastResult || !baseHashes) return;
      const changed = lastResult.components.filter((item) => item.done && badge(item)).length;
      const items = [];
      if (changed) items.push(changed + (changed === 1 ? " part" : " parts"));
      if (lastResult.styleHash !== baseHashes.style && lastResult.phase !== "styles") items.push("styles");
      if (lastResult.scriptHash !== baseHashes.script && lastResult.phase === "behavior") items.push("script");
      view.diff.hidden = !items.length;
      view.diff.textContent = "This edit changed: " + items.join(" · ");
    }

    function writing() {
      return mode === "live" && !["checking", "repairing", "saving", "failed"].includes(stage)
        || stage === "repairing";
    }

    function drawTicker() {
      const show = writing() && lastResult && lastResult.phase !== "plan";
      view.ticker.hidden = !show;
      if (!show) return;
      const lines = latestCode.slice(-4000).split("\n").slice(-9);
      view.ticker.textContent = lines.map((line) => line.length > 160 ? line.slice(0, 160) + "…" : line).join("\n");
    }

    function drawPage(force) {
      const html = lastResult ? lastResult.pageHtml : "";
      view.pageGroup.hidden = mode !== "live" || !html;
      view.pageGroup.classList.toggle("is-live", writing());
      if (view.pageGroup.hidden || html === page.html) return;
      const now = Date.now();
      if (!force && page.html && now - page.at < PAGE_MS) return;
      page.html = html;
      page.at = now;
      const vp = viewport();
      const pageHeight = vp.key === "wide" ? 800 : 640;
      const frame = node("iframe", "board-page-frame is-next");
      frame.setAttribute("sandbox", "allow-same-origin");
      frame.setAttribute("tabindex", "-1");
      frame.title = "The page as written so far";
      frame.style.width = vp.w + "px";
      frame.style.height = pageHeight + "px";
      view.pageView.style.aspectRatio = vp.w + " / " + pageHeight;
      view.pageView.dataset.vw = String(vp.w);
      const scale = (view.pageView.clientWidth || 300) / vp.w;
      frame.style.transform = "scale(" + scale + ")";
      resizer.observe(view.pageView);
      frame.addEventListener("load", () => {
        try {
          if (page.follow) frame.contentWindow.scrollTo(0, frame.contentDocument.documentElement.scrollHeight);
        } catch {
          // The page stays at its top when it cannot be scrolled.
        }
        for (const old of view.pageView.querySelectorAll(".board-page-frame:not(.is-next)")) old.remove();
        frame.classList.remove("is-next");
      });
      frame.srcdoc = html;
      view.pageView.append(frame);
    }

    function thinkingNodes(text) {
      return text.split(/(#[0-9a-fA-F]{6}\b)/).map((part, index) => {
        if (index % 2 === 0) return document.createTextNode(part);
        const chip = node("span", "board-think-swatch", part);
        chip.style.setProperty("--swatch", part);
        return chip;
      });
    }

    function drawThinking() {
      thinkingTimer = null;
      if (!view || mode !== "live") return;
      view.thinking.hidden = !thinkingText;
      if (!thinkingText) return;
      const box = view.thinkText;
      const pinned = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
      const shown = Number(box.dataset.shown || 0);
      if (shown && thinkingText.length > shown && shown >= thinkingText.length - THINK_CHARS) {
        const fresh = node("span", "board-think-new");
        fresh.append(...thinkingNodes(thinkingText.slice(shown)));
        box.append(fresh);
        while (box.childNodes.length > 60 && box.textContent.length > THINK_CHARS * 1.5) box.firstChild.remove();
      } else {
        let tail = thinkingText.length > THINK_CHARS ? thinkingText.slice(-THINK_CHARS) : thinkingText;
        if (tail.length < thinkingText.length) tail = "…" + tail.slice(tail.indexOf(" ") + 1);
        box.replaceChildren(...thinkingNodes(tail));
      }
      box.dataset.shown = String(thinkingText.length);
      if (pinned) box.scrollTop = box.scrollHeight;
      drawStats();
    }

    function drawStats() {
      if (!view || mode !== "live") return;
      const target = {
        tokens: progress ? progress.tokens : 0,
        rate: progress && progress.rate ? progress.rate : 0,
        words: thinkingText ? thinkingText.split(/\s+/).length : 0,
      };
      const from = { ...stats.shown };
      const began = performance.now();
      cancelAnimationFrame(stats.frame);
      const step = (now) => {
        const t = Math.min(1, (now - began) / 650);
        const ease = 1 - Math.pow(1 - t, 3);
        for (const key of Object.keys(target)) stats.shown[key] = from[key] + (target[key] - from[key]) * ease;
        const parts = [];
        if (stats.shown.words >= 1) parts.push(Math.round(stats.shown.words).toLocaleString("en-US") + " words of reasoning");
        if (stats.shown.tokens >= 1) parts.push("≈" + Math.round(stats.shown.tokens).toLocaleString("en-US") + " tokens of code");
        if (stats.shown.rate >= 1) parts.push(Math.round(stats.shown.rate) + " tok/s");
        view.statLine.textContent = parts.join(" · ");
        view.statLine.hidden = !parts.length;
        if (t < 1) stats.frame = requestAnimationFrame(step);
      };
      stats.frame = requestAnimationFrame(step);
    }

    function schedule() {
      if (pending) return;
      const wait = Math.max(0, ANALYZE_MS - (Date.now() - analyzedAt));
      pending = setTimeout(render, wait);
    }

    return {
      start(info) {
        meta = info;
        mode = "live";
        stage = null;
        seenRepair = false;
        serial = 0;
        firstPass = null;
        baseline = false;
        if (info.baseline) {
          const base = analyze(info.baseline);
          firstPass = new Map(base.components.map((item) => [item.name, item.bodyHash]));
          baseHashes = { style: base.styleHash, script: base.scriptHash };
          baseline = true;
        }
        stats.shown = { tokens: 0, rate: 0, words: 0 };
        lastResult = null;
        latestCode = "";
        announced = "";
        thinkingText = "";
        cancelAnimationFrame(stats.frame);
        clearTimeout(thinkingTimer);
        thinkingTimer = null;
        clearTimeout(pending);
        pending = null;
        build();
      },
      update(code, codeSerial) {
        if (!view || mode !== "live") return;
        if (codeSerial !== serial) {
          if (serial && lastResult && !baseline) {
            firstPass = new Map(lastResult.components.map((item) => [item.name, item.bodyHash]));
          }
          serial = codeSerial;
        }
        latestCode = code;
        schedule();
      },
      setStage(next) {
        if (!view || mode !== "live" || next === stage) return;
        stage = next;
        if (next === "repairing") seenRepair = true;
        drawPhases(lastResult ? lastResult.phase : "plan");
        if (lastResult) {
          drawPage(true);
          drawTicker();
        }
      },
      stop(outcome) {
        if (!view || mode !== "live") return;
        clearTimeout(pending);
        pending = null;
        if (outcome === "failed") {
          stage = "failed";
          if (lastResult) drawComponents(lastResult.components);
          drawPhases("failed");
        }
      },
      showSaved(info, code) {
        meta = info;
        mode = "saved";
        stage = null;
        firstPass = null;
        latestCode = code;
        clearTimeout(pending);
        build();
        render();
      },
      updateThinking(text) {
        if (!view || mode !== "live" || text === thinkingText) return;
        thinkingText = text;
        if (!thinkingTimer) thinkingTimer = setTimeout(drawThinking, THINK_MS);
      },
      setProgress(next) {
        progress = next || null;
        drawStats();
        if (view && mode === "live" && (!lastResult || lastResult.phase === "plan")) drawPhases("plan");
      },
      refit() {
        if (!view) return;
        if (lastResult) drawComponents(lastResult.components);
        const pw = Number(view.pageView.dataset.vw || 0);
        const pf = view.pageView.querySelector(".board-page-frame");
        if (pw && pf && view.pageView.clientWidth) {
          pf.style.transform = "scale(" + (view.pageView.clientWidth / pw) + ")";
        }
      },
      get active() { return Boolean(view) && mode === "live"; },
    };
  }

  window.StudioBoard = { create, analyze };
})();
