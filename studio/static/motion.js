(function () {
  "use strict";

  var doc = document;
  var root = doc.documentElement;
  var reduceQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
  var darkQuery = window.matchMedia("(prefers-color-scheme: dark)");
  var field = null;
  var failedCanvases = new WeakSet();

  function reduced() {
    return reduceQuery.matches;
  }

  function listen(query, fn) {
    if (query.addEventListener) {
      query.addEventListener("change", fn);
      return function () { query.removeEventListener("change", fn); };
    }
    query.addListener(fn);
    return function () { query.removeListener(fn); };
  }

  /* Ambient field */

  var VERT = "#version 300 es\n" +
    "void main() {\n" +
    "  vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));\n" +
    "  gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);\n" +
    "}\n";

  var FRAG = "#version 300 es\n" +
    "precision highp float;\n" +
    "uniform vec2 u_res;\n" +
    "uniform float u_time;\n" +
    "uniform float u_seed;\n" +
    "uniform float u_energy;\n" +
    "uniform float u_bloom;\n" +
    "uniform vec2 u_pointer;\n" +
    "uniform vec3 u_bg;\n" +
    "uniform vec3 u_a;\n" +
    "uniform vec3 u_b;\n" +
    "uniform vec3 u_c;\n" +
    "out vec4 outColor;\n" +
    "float hash(vec2 p) {\n" +
    "  p = fract(p * vec2(123.34, 456.21));\n" +
    "  p += dot(p, p + 45.32);\n" +
    "  return fract(p.x * p.y);\n" +
    "}\n" +
    "float grain(vec2 p) {\n" +
    "  vec3 p3 = fract(vec3(p.xyx) * 0.1031);\n" +
    "  p3 += dot(p3, p3.yzx + 33.33);\n" +
    "  return fract((p3.x + p3.y) * p3.z);\n" +
    "}\n" +
    "float vnoise(vec2 p) {\n" +
    "  vec2 i = floor(p);\n" +
    "  vec2 f = fract(p);\n" +
    "  f = f * f * (3.0 - 2.0 * f);\n" +
    "  float a = hash(i);\n" +
    "  float b = hash(i + vec2(1.0, 0.0));\n" +
    "  float c = hash(i + vec2(0.0, 1.0));\n" +
    "  float d = hash(i + vec2(1.0, 1.0));\n" +
    "  return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);\n" +
    "}\n" +
    "float fbm(vec2 p) {\n" +
    "  float v = 0.0;\n" +
    "  float a = 0.5;\n" +
    "  mat2 m = mat2(0.8, 0.6, -0.6, 0.8);\n" +
    "  for (int i = 0; i < 4; i++) {\n" +
    "    v += a * vnoise(p);\n" +
    "    p = m * p * 2.02 + 7.3;\n" +
    "    a *= 0.5;\n" +
    "  }\n" +
    "  return v;\n" +
    "}\n" +
    "void main() {\n" +
    "  vec2 uv = gl_FragCoord.xy / u_res;\n" +
    "  float aspect = u_res.x / u_res.y;\n" +
    "  vec2 p = uv * vec2(aspect, 1.0) * 1.4;\n" +
    "  float t = u_time;\n" +
    "  vec2 q = vec2(fbm(p + vec2(0.0, t * 0.05)), fbm(p + vec2(5.2, 1.3) - t * 0.04));\n" +
    "  vec2 r = vec2(fbm(p + 3.0 * q + vec2(1.7, 9.2) + t * 0.03),\n" +
    "                fbm(p + 3.0 * q + vec2(8.3, 2.8) - t * 0.035));\n" +
    "  float f = fbm(p + 3.0 * r);\n" +
    "  float wa = smoothstep(0.25, 0.75, f);\n" +
    "  float wb = smoothstep(0.30, 0.80, r.x);\n" +
    "  float wc = smoothstep(0.35, 0.85, q.y);\n" +
    "  vec3 col = u_bg;\n" +
    "  col = mix(col, u_a, wa * 0.55);\n" +
    "  col = mix(col, u_b, wb * 0.45);\n" +
    "  col = mix(col, u_c, wc * 0.40);\n" +
    "  vec2 d = (uv - u_pointer) * vec2(aspect, 1.0);\n" +
    "  float bloom = exp(-dot(d, d) * 7.0) * 0.12 * u_bloom;\n" +
    "  col += (u_a + u_b + u_c) * (1.0 / 3.0) * bloom + vec3(bloom * 0.25);\n" +
    "  col *= 1.0 + 0.15 * u_energy;\n" +
    "  float g = grain(gl_FragCoord.xy + fract(u_seed) * 613.0) - 0.5;\n" +
    "  col += g * 0.045;\n" +
    "  outColor = vec4(clamp(col, 0.0, 1.0), 1.0);\n" +
    "}\n";

  var FALLBACK_DARK = { bg: "#0e0f12", a: "#3b4a7a", b: "#7a3b5c", c: "#2f6b5e" };
  var FALLBACK_LIGHT = { bg: "#f4f1ec", a: "#c9d3ee", b: "#eec9d8", c: "#c4e4d8" };

  function parseHex(value, fallback) {
    var s = String(value || "").trim().replace("#", "");
    if (s.length === 3) {
      s = s.charAt(0) + s.charAt(0) + s.charAt(1) + s.charAt(1) + s.charAt(2) + s.charAt(2);
    }
    if (!/^[0-9a-fA-F]{6}$/.test(s)) {
      return fallback === null ? null : parseHex(fallback, null);
    }
    return [
      parseInt(s.slice(0, 2), 16) / 255,
      parseInt(s.slice(2, 4), 16) / 255,
      parseInt(s.slice(4, 6), 16) / 255
    ];
  }

  function readColors(f) {
    var cs = getComputedStyle(root);
    var fb = darkQuery.matches ? FALLBACK_DARK : FALLBACK_LIGHT;
    f.colors = {
      bg: parseHex(cs.getPropertyValue("--field-bg"), fb.bg),
      a: parseHex(cs.getPropertyValue("--field-a"), fb.a),
      b: parseHex(cs.getPropertyValue("--field-b"), fb.b),
      c: parseHex(cs.getPropertyValue("--field-c"), fb.c)
    };
  }

  function compile(gl, type, src) {
    var sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      return null;
    }
    return sh;
  }

  function buildProgram(gl) {
    var vs = compile(gl, gl.VERTEX_SHADER, VERT);
    var fs = compile(gl, gl.FRAGMENT_SHADER, FRAG);
    if (!vs || !fs) {
      return null;
    }
    var prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      return null;
    }
    return prog;
  }

  function canRun(f) {
    return !doc.hidden && f.onscreen && !reduced();
  }

  function schedule(f) {
    if (f.raf || !canRun(f)) {
      return;
    }
    f.raf = requestAnimationFrame(function (now) { tick(f, now); });
  }

  function draw(f, dt) {
    var gl = f.gl;
    var c = f.colors;
    var ms = Math.min(dt, 100);
    if (!reduced()) {
      f.energy *= Math.pow(0.5, ms / 1200);
      f.px += (f.tx - f.px) * 0.06;
      f.py += (f.ty - f.py) * 0.06;
      f.t += (ms / 1000) * (1 + 0.6 * f.energy);
    }
    f.seed = (f.seed + 1) % 997;
    gl.viewport(0, 0, f.canvas.width, f.canvas.height);
    gl.useProgram(f.prog);
    gl.uniform2f(f.loc.res, f.canvas.width, f.canvas.height);
    gl.uniform1f(f.loc.time, f.t);
    gl.uniform1f(f.loc.seed, f.seed);
    gl.uniform1f(f.loc.energy, reduced() ? 0 : f.energy);
    gl.uniform1f(f.loc.bloom, f.seen && !reduced() ? 1 : 0);
    gl.uniform2f(f.loc.pointer, f.px, f.py);
    gl.uniform3fv(f.loc.bg, c.bg);
    gl.uniform3fv(f.loc.a, c.a);
    gl.uniform3fv(f.loc.b, c.b);
    gl.uniform3fv(f.loc.c, c.c);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  function tick(f, now) {
    f.raf = 0;
    if (field !== f) {
      return;
    }
    if (!canRun(f)) {
      f.last = 0;
      return;
    }
    var dt = f.last ? now - f.last : 33;
    if (f.last && dt < 30) {
      schedule(f);
      return;
    }
    f.last = now;
    draw(f, dt);
    schedule(f);
  }

  function drawStill(f) {
    if (!canRun(f) && !f.raf) {
      draw(f, 0);
    }
  }

  function resizeField(f) {
    var rect = f.canvas.getBoundingClientRect();
    var w = Math.max(1, Math.floor(rect.width * 0.5));
    var h = Math.max(1, Math.floor(rect.height * 0.5));
    if (f.canvas.width !== w || f.canvas.height !== h) {
      f.canvas.width = w;
      f.canvas.height = h;
    }
    if (!f.raf) {
      draw(f, 0);
    }
  }

  function startField(canvas) {
    var gl = null;
    try {
      gl = canvas.getContext("webgl2", {
        antialias: false,
        alpha: false,
        depth: false,
        stencil: false,
        powerPreference: "low-power"
      });
    } catch (err) {
      gl = null;
    }
    if (!gl) {
      failedCanvases.add(canvas);
      return;
    }
    var prog = buildProgram(gl);
    if (!prog) {
      failedCanvases.add(canvas);
      return;
    }
    var f = {
      canvas: canvas,
      gl: gl,
      prog: prog,
      raf: 0,
      last: 0,
      t: 20,
      seed: 0,
      energy: 0,
      px: 0.5,
      py: 0.5,
      tx: 0.5,
      ty: 0.5,
      cx: 0,
      cy: 0,
      seen: false,
      onscreen: true,
      colors: null,
      undo: [],
      loc: {
        res: gl.getUniformLocation(prog, "u_res"),
        time: gl.getUniformLocation(prog, "u_time"),
        seed: gl.getUniformLocation(prog, "u_seed"),
        energy: gl.getUniformLocation(prog, "u_energy"),
        bloom: gl.getUniformLocation(prog, "u_bloom"),
        pointer: gl.getUniformLocation(prog, "u_pointer"),
        bg: gl.getUniformLocation(prog, "u_bg"),
        a: gl.getUniformLocation(prog, "u_a"),
        b: gl.getUniformLocation(prog, "u_b"),
        c: gl.getUniformLocation(prog, "u_c")
      }
    };
    field = f;
    readColors(f);

    function onMove(e) {
      var rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) {
        return;
      }
      f.tx = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
      f.ty = Math.min(1, Math.max(0, 1 - (e.clientY - rect.top) / rect.height));
      f.seen = true;
    }
    function onInput(e) {
      if (e.target && e.target.id === "project-brief") {
        f.energy = Math.min(1, f.energy + 0.12);
      }
    }
    function onFocus(e) {
      if (e.target && e.target.id === "project-brief") {
        f.energy = Math.min(1, f.energy + 0.3);
      }
    }
    function onVisibility() {
      if (canRun(f)) {
        schedule(f);
      } else if (f.raf) {
        cancelAnimationFrame(f.raf);
        f.raf = 0;
      }
    }
    function onMotion() {
      if (reduced()) {
        if (f.raf) {
          cancelAnimationFrame(f.raf);
          f.raf = 0;
        }
        draw(f, 0);
      } else {
        f.last = 0;
        schedule(f);
      }
    }
    function onColors() {
      readColors(f);
      drawStill(f);
    }

    window.addEventListener("pointermove", onMove, { passive: true });
    doc.addEventListener("input", onInput, true);
    doc.addEventListener("focusin", onFocus, true);
    doc.addEventListener("visibilitychange", onVisibility);
    f.undo.push(function () { window.removeEventListener("pointermove", onMove); });
    f.undo.push(function () { doc.removeEventListener("input", onInput, true); });
    f.undo.push(function () { doc.removeEventListener("focusin", onFocus, true); });
    f.undo.push(function () { doc.removeEventListener("visibilitychange", onVisibility); });
    f.undo.push(listen(reduceQuery, onMotion));
    f.undo.push(listen(darkQuery, onColors));

    var themeObserver = new MutationObserver(onColors);
    themeObserver.observe(root, { attributes: true, attributeFilter: ["data-theme"] });
    f.undo.push(function () { themeObserver.disconnect(); });

    if (typeof ResizeObserver === "function") {
      var ro = new ResizeObserver(function () { resizeField(f); });
      ro.observe(canvas);
      f.undo.push(function () { ro.disconnect(); });
    }
    if (typeof IntersectionObserver === "function") {
      var io = new IntersectionObserver(function (entries) {
        var last = entries[entries.length - 1];
        f.onscreen = last.isIntersecting;
        if (f.onscreen) {
          f.last = 0;
          schedule(f);
        } else if (f.raf) {
          cancelAnimationFrame(f.raf);
          f.raf = 0;
        }
      });
      io.observe(canvas);
      f.undo.push(function () { io.disconnect(); });
    }

    resizeField(f);
    schedule(f);
  }

  function destroyField() {
    var f = field;
    if (!f) {
      return;
    }
    field = null;
    if (f.raf) {
      cancelAnimationFrame(f.raf);
      f.raf = 0;
    }
    f.undo.forEach(function (fn) {
      try { fn(); } catch (err) { /* ignore */ }
    });
    try {
      var ext = f.gl.getExtension("WEBGL_lose_context");
      if (ext) {
        ext.loseContext();
      }
    } catch (err) { /* ignore */ }
    if (f.canvas.parentNode) {
      f.canvas.replaceWith(f.canvas.cloneNode(false));
    }
  }

  function syncField() {
    var wantRun = doc.body.dataset.view === "start";
    var canvas = doc.querySelector("#welcome-view canvas[data-field]");
    if (field && (!wantRun || !canvas || field.canvas !== canvas)) {
      destroyField();
      canvas = doc.querySelector("#welcome-view canvas[data-field]");
    }
    if (wantRun && canvas && !field && !failedCanvases.has(canvas)) {
      try {
        startField(canvas);
      } catch (err) {
        failedCanvases.add(canvas);
        field = null;
      }
    }
  }

  /* Pointer spotlight and magnetic */

  var lastPointer = null;
  var pointerQueued = false;
  var activeSpot = null;
  var magnetActive = new Set();

  function setSpot(el, e) {
    var rect = el.getBoundingClientRect();
    el.style.setProperty("--spot-x", (e.clientX - rect.left) + "px");
    el.style.setProperty("--spot-y", (e.clientY - rect.top) + "px");
    el.style.setProperty("--spot-o", "1");
  }

  function clearSpot(el) {
    el.style.setProperty("--spot-o", "0");
  }

  function resetMagnet(el) {
    el.style.setProperty("--mag-x", "0px");
    el.style.setProperty("--mag-y", "0px");
    magnetActive.delete(el);
  }

  function clamp6(v) {
    return Math.max(-6, Math.min(6, v));
  }

  function processPointer() {
    pointerQueued = false;
    var e = lastPointer;
    if (!e) {
      return;
    }
    var target = e.target instanceof Element ? e.target : null;
    var spot = target ? target.closest("[data-spot]") : null;
    if (activeSpot && activeSpot !== spot) {
      clearSpot(activeSpot);
    }
    activeSpot = spot;
    if (spot) {
      setSpot(spot, e);
    }

    if (e.pointerType !== "mouse" || reduced()) {
      return;
    }
    var magnets = doc.querySelectorAll("[data-magnetic]");
    for (var i = 0; i < magnets.length; i++) {
      var el = magnets[i];
      var r = el.getBoundingClientRect();
      var inside = e.clientX >= r.left - 24 && e.clientX <= r.right + 24 &&
        e.clientY >= r.top - 24 && e.clientY <= r.bottom + 24;
      if (inside) {
        var dx = e.clientX - (r.left + r.width / 2);
        var dy = e.clientY - (r.top + r.height / 2);
        el.style.setProperty("--mag-x", clamp6(dx * 0.18) + "px");
        el.style.setProperty("--mag-y", clamp6(dy * 0.18) + "px");
        magnetActive.add(el);
      } else if (magnetActive.has(el)) {
        resetMagnet(el);
      }
    }
  }

  function onPointerMove(e) {
    if (e.pointerType === "touch") {
      return;
    }
    lastPointer = e;
    if (!pointerQueued) {
      pointerQueued = true;
      requestAnimationFrame(processPointer);
    }
  }

  function onPointerLeave(e) {
    var el = e.target;
    if (el instanceof Element && el.hasAttribute("data-spot")) {
      clearSpot(el);
      if (activeSpot === el) {
        activeSpot = null;
      }
    }
  }

  function onPointerOut(e) {
    if (e.relatedTarget) {
      return;
    }
    if (activeSpot) {
      clearSpot(activeSpot);
      activeSpot = null;
    }
    Array.from(magnetActive).forEach(resetMagnet);
  }

  /* Press ink */

  var inkTimers = new WeakMap();

  function onPointerDown(e) {
    var target = e.target instanceof Element ? e.target : null;
    var el = target ? target.closest(".button-primary, .button-secondary, [data-press]") : null;
    if (!el) {
      return;
    }
    var rect = el.getBoundingClientRect();
    el.style.setProperty("--press-x", (e.clientX - rect.left) + "px");
    el.style.setProperty("--press-y", (e.clientY - rect.top) + "px");
    clearTimeout(inkTimers.get(el));
    el.classList.remove("is-inked");
    void el.offsetWidth;
    el.classList.add("is-inked");
    inkTimers.set(el, setTimeout(function () {
      el.classList.remove("is-inked");
    }, 650));
  }

  /* On-view reveal */

  var revealBound = new WeakSet();
  var revealObserver = null;

  function getRevealObserver() {
    if (!revealObserver && typeof IntersectionObserver === "function") {
      revealObserver = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting && entry.intersectionRatio >= 0.12) {
            entry.target.classList.add("is-revealed");
            revealObserver.unobserve(entry.target);
          }
        });
      }, { threshold: [0, 0.12] });
    }
    return revealObserver;
  }

  function bindReveal() {
    var els = doc.querySelectorAll("[data-reveal]");
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      if (revealBound.has(el)) {
        continue;
      }
      revealBound.add(el);
      if (el.classList.contains("is-revealed")) {
        continue;
      }
      var index = 0;
      var parent = el.parentElement;
      if (parent) {
        index = Array.prototype.filter.call(parent.children, function (c) {
          return c.hasAttribute("data-reveal");
        }).indexOf(el);
      }
      el.style.setProperty("--reveal-i", String(Math.min(Math.max(index, 0), 8)));
      var io = reduced() ? null : getRevealObserver();
      if (io) {
        io.observe(el);
      } else {
        el.classList.add("is-revealed");
      }
    }
  }

  function revealAll() {
    Array.prototype.forEach.call(doc.querySelectorAll("[data-reveal]"), function (el) {
      el.classList.add("is-revealed");
      if (revealObserver) {
        revealObserver.unobserve(el);
      }
    });
  }

  /* Segmented indicator */

  var segments = new Map();
  var ACTIVE = '[aria-selected="true"], .active, [aria-pressed="true"]';

  function updateSegment(container, indicator) {
    var active = null;
    var kids = container.children;
    for (var i = 0; i < kids.length; i++) {
      var k = kids[i];
      if (k !== indicator && k.offsetParent !== null && k.matches(ACTIVE)) {
        active = k;
        break;
      }
    }
    if (active) {
      container.style.setProperty("--seg-x", active.offsetLeft + "px");
      container.style.setProperty("--seg-y", active.offsetTop + "px");
      container.style.setProperty("--seg-w", active.offsetWidth + "px");
      container.style.setProperty("--seg-h", active.offsetHeight + "px");
    }
    container.style.setProperty("--seg-o", active ? "1" : "0");
  }

  function updateSegments() {
    segments.forEach(function (rec, container) {
      if (!container.isConnected) {
        rec.mo.disconnect();
        if (rec.ro) {
          rec.ro.disconnect();
        }
        segments.delete(container);
        return;
      }
      updateSegment(container, rec.indicator);
    });
  }

  function bindSegmented() {
    var list = doc.querySelectorAll("[data-segmented]");
    for (var i = 0; i < list.length; i++) {
      var container = list[i];
      if (segments.has(container)) {
        continue;
      }
      var indicator = container.querySelector(":scope > .seg-indicator");
      if (!indicator) {
        indicator = doc.createElement("span");
        indicator.className = "seg-indicator";
        indicator.setAttribute("aria-hidden", "true");
        container.appendChild(indicator);
      }
      container.classList.add("has-indicator");
      var rec = { indicator: indicator, mo: null, ro: null };
      rec.mo = new MutationObserver((function (c, ind) {
        return function () { updateSegment(c, ind); };
      })(container, indicator));
      rec.mo.observe(container, {
        attributes: true,
        attributeFilter: ["class", "aria-selected", "aria-pressed", "hidden"],
        subtree: true
      });
      if (typeof ResizeObserver === "function") {
        rec.ro = new ResizeObserver((function (c, ind) {
          return function () { updateSegment(c, ind); };
        })(container, indicator));
        rec.ro.observe(container);
      }
      segments.set(container, rec);
      updateSegment(container, indicator);
    }
  }

  /* Scan and boot */

  var scanQueued = false;

  function scan() {
    scanQueued = false;
    if (!doc.body) {
      return;
    }
    try { syncField(); } catch (err) { /* ignore */ }
    try { bindReveal(); } catch (err) { /* ignore */ }
    try { bindSegmented(); } catch (err) { /* ignore */ }
  }

  function queueScan() {
    if (!scanQueued) {
      scanQueued = true;
      requestAnimationFrame(scan);
    }
  }

  function init() {
    if (!doc.body) {
      return;
    }
    doc.documentElement.classList.add("motion-ready");
    doc.addEventListener("pointermove", onPointerMove, { passive: true });
    doc.addEventListener("pointerleave", onPointerLeave, true);
    doc.addEventListener("pointerout", onPointerOut);
    doc.addEventListener("pointerdown", onPointerDown, true);
    new MutationObserver(queueScan).observe(doc.body, { childList: true, subtree: true });
    new MutationObserver(queueScan).observe(doc.body, {
      attributes: true,
      attributeFilter: ["data-view"]
    });
    window.addEventListener("resize", updateSegments);
    if (doc.fonts && doc.fonts.ready) {
      doc.fonts.ready.then(updateSegments, function () {});
    }
    listen(reduceQuery, function () {
      if (reduced()) {
        revealAll();
      }
    });
    scan();
  }

  window.StudioMotion = { refresh: scan };

  if (doc.readyState === "loading") {
    doc.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
