from __future__ import annotations

import re
from html.parser import HTMLParser


MAX_ARTIFACT_BYTES = 600_000
PREVIEW_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; "
    "font-src data:; "
    "media-src data: blob:; "
    "connect-src data: blob:; "
    "form-action 'none'; "
    "base-uri 'none'; "
    "object-src 'none'; "
    "frame-src 'none'; "
    "worker-src 'none'; "
    "manifest-src 'none'; "
    "navigate-to 'none'; "
    "sandbox allow-scripts"
)
PREVIEW_MONITOR = """
<script>
(() => {
  const report = (message) => parent.postMessage(
    { type: "possibility-studio-preview-error", message: String(message).slice(0, 300) },
    "*"
  );
  addEventListener("error", (event) => report(event.message || "Script error"));
  addEventListener("unhandledrejection", (event) => report(event.reason || "Unhandled promise rejection"));
})();
</script>
"""
PREVIEW_INSPECTOR = """
<script>
(() => {
  let on = false;
  let outline = null;
  let badge = null;
  const send = (payload) => parent.postMessage(payload, "*");
  const cssColorToHex = (raw) => {
    if (!raw || raw === "transparent" || raw === "rgba(0, 0, 0, 0)") return "transparent";
    const m = String(raw).match(/^rgba?\\(\\s*(\\d+)\\s*,\\s*(\\d+)\\s*,\\s*(\\d+)(?:\\s*,\\s*([0-9.]+))?\\s*\\)$/i);
    if (!m) return "";
    if (m[4] !== undefined && Number(m[4]) === 0) return "transparent";
    const hex = (v) => Math.max(0, Math.min(255, Number(v) || 0)).toString(16).padStart(2, "0");
    return "#" + hex(m[1]) + hex(m[2]) + hex(m[3]);
  };
  const isLeafText = (node) => {
    if (!node || node.children.length > 0) return false;
    const tag = node.tagName.toLowerCase();
    if (["img", "svg", "canvas", "video", "audio", "input", "textarea", "select", "hr", "br", "script", "style"].includes(tag)) return false;
    return (node.textContent || "").trim().length <= 400;
  };
  const describe = (node) => {
    const parts = [];
    for (let el = node; el && el !== document.documentElement; el = el.parentElement) {
      if (el === document.body) { parts.unshift("body"); break; }
      let part = el.tagName.toLowerCase();
      if (el.id) { parts.unshift(part + "#" + el.id); break; }
      const siblings = [...el.parentElement.children].filter((item) => item.tagName === el.tagName);
      if (siblings.length > 1) part += ":nth-of-type(" + (siblings.indexOf(el) + 1) + ")";
      parts.unshift(part);
    }
    const owner = node.closest("[data-component]");
    const cs = getComputedStyle(node);
    return {
      type: "possibility-studio-pick",
      name: owner ? owner.getAttribute("data-component") : "",
      tag: node.tagName.toLowerCase(),
      path: parts.join(" > ").slice(0, 300),
      text: (node.innerText || node.getAttribute("aria-label") || "").trim().replace(/\\s+/g, " ").slice(0, 120),
      computed: {
        font_size: cs.fontSize || "",
        padding: cs.padding || "",
        margin: cs.margin || "",
        border_radius: cs.borderRadius || "",
        color: cssColorToHex(cs.color),
        background_color: cssColorToHex(cs.backgroundColor),
        opacity: cs.opacity || "1",
        editable_text: isLeafText(node),
        full_text: isLeafText(node) ? (node.textContent || "").trim().slice(0, 400) : "",
      },
    };
  };
  const ensureOverlay = () => {
    if (!outline) {
      outline = document.createElement("div");
      outline.style.cssText = "position:fixed;z-index:2147483647;pointer-events:none;box-sizing:border-box;border:1.5px solid #c75537;background:rgba(199,85,55,.11);box-shadow:0 0 0 1px rgba(255,255,255,.65);transition:top 60ms cubic-bezier(.16,1,.3,1),left 60ms cubic-bezier(.16,1,.3,1),width 60ms cubic-bezier(.16,1,.3,1),height 60ms cubic-bezier(.16,1,.3,1);display:none";
      badge = document.createElement("span");
      badge.style.cssText = "position:absolute;left:-1.5px;top:-22px;display:inline-flex;align-items:center;gap:5px;max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:2px 7px;background:#202b29;color:#fbf9f3;border:1px solid #c75537;font:600 10px/15px ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:.02em;box-shadow:0 4px 12px rgba(0,0,0,.22)";
      outline.append(badge);
      document.documentElement.append(outline);
    }
  };
  const mark = (node) => {
    ensureOverlay();
    const box = node.getBoundingClientRect();
    const owner = node.closest("[data-component]");
    const comp = owner ? owner.getAttribute("data-component") : "";
    const tag = node.tagName.toLowerCase();
    const dims = Math.round(box.width) + "×" + Math.round(box.height);
    badge.textContent = (comp ? comp + " · " : "") + "<" + tag + ">  " + dims;
    badge.style.top = box.top < 28 ? "2px" : "-22px";
    badge.style.left = box.left > window.innerWidth - 220 ? "auto" : "-1.5px";
    badge.style.right = box.left > window.innerWidth - 220 ? "-1.5px" : "auto";
    Object.assign(outline.style, { display: "block", top: box.top + "px", left: box.left + "px", width: box.width + "px", height: box.height + "px" });
  };
  const pulsePick = (node) => {
    const box = node.getBoundingClientRect();
    const flash = document.createElement("div");
    flash.style.cssText = "position:fixed;z-index:2147483647;pointer-events:none;box-sizing:border-box;border:2px solid #c75537;background:rgba(199,85,55,.22);transition:transform 260ms cubic-bezier(.16,1,.3,1),opacity 260ms ease";
    Object.assign(flash.style, { top: box.top + "px", left: box.left + "px", width: box.width + "px", height: box.height + "px" });
    document.documentElement.append(flash);
    requestAnimationFrame(() => { flash.style.transform = "scale(1.03)"; flash.style.opacity = "0"; });
    setTimeout(() => flash.remove(), 290);
  };
  const setOn = (value) => {
    on = value;
    document.documentElement.style.cursor = on ? "crosshair" : "";
    if (outline && !on) outline.style.display = "none";
  };
  const themeSaved = new Map();
  const isHex = (value) => typeof value === "string" && /^#[0-9a-f]{6}([0-9a-f]{2})?$/i.test(value);
  const rgbOf = (hex) => {
    const part = (index) => parseInt(hex.slice(index, index + 2), 16);
    const alpha = hex.length === 9 ? Math.round(part(7) / 255 * 1000) / 1000 : 1;
    return alpha < 1 ? "rgba(" + part(1) + ", " + part(3) + ", " + part(5) + ", " + alpha + ")" : "rgb(" + part(1) + ", " + part(3) + ", " + part(5) + ")";
  };
  const styles = () => {
    const list = [];
    const walk = (rules) => { for (const rule of rules) { if (rule.style) list.push(rule.style); if (rule.cssRules) walk(rule.cssRules); } };
    for (const sheet of document.styleSheets) { try { walk(sheet.cssRules); } catch (error) { /* skip */ } }
    document.querySelectorAll("body [style]").forEach((node) => list.push(node.style));
    return list;
  };
  const applyTheme = (data) => {
    const root = document.documentElement.style;
    for (const [name, value] of Object.entries(data.vars || {})) {
      if (/^--[A-Za-z0-9_-]{1,64}$/.test(name) && typeof value === "string" && CSS.supports("color", value)) root.setProperty(name, value);
    }
    const swaps = [];
    for (const item of data.literals || []) {
      if (!isHex(item.from) || !isHex(item.to)) continue;
      swaps.push([new RegExp(item.from, "gi"), item.to], [new RegExp(rgbOf(item.from.toLowerCase()).replace(/[()]/g, "[$&]"), "g"), item.to]);
    }
    for (const style of styles()) {
      const saved = themeSaved.get(style) || new Map();
      for (let index = 0; index < style.length; index++) {
        const prop = style[index];
        if (prop.startsWith("--")) continue;
        const raw = saved.has(prop) ? saved.get(prop) : style.getPropertyValue(prop);
        let next = raw;
        for (const [pattern, to] of swaps) next = next.replace(pattern, to);
        if (next === raw && !saved.has(prop)) continue;
        if (!saved.has(prop)) saved.set(prop, raw);
        style.setProperty(prop, next, style.getPropertyPriority(prop));
      }
      if (saved.size) themeSaved.set(style, saved);
    }
  };
  let syncScroll = false;
  let ignoreScrollUntil = 0;
  const scrollRatios = () => {
    const doc = document.documentElement;
    const maxX = Math.max(0, doc.scrollWidth - window.innerWidth);
    const maxY = Math.max(0, doc.scrollHeight - window.innerHeight);
    return {
      xRatio: maxX > 0 ? window.scrollX / maxX : 0,
      yRatio: maxY > 0 ? window.scrollY / maxY : 0,
    };
  };
  const applyScrollRatio = (xRatio, yRatio) => {
    const doc = document.documentElement;
    const maxX = Math.max(0, doc.scrollWidth - window.innerWidth);
    const maxY = Math.max(0, doc.scrollHeight - window.innerHeight);
    ignoreScrollUntil = Date.now() + 80;
    window.scrollTo(Math.round((Number(xRatio) || 0) * maxX), Math.round((Number(yRatio) || 0) * maxY));
  };
  addEventListener("scroll", () => {
    if (!syncScroll || Date.now() < ignoreScrollUntil) return;
    send({ type: "possibility-studio-scroll", ...scrollRatios() });
  }, { passive: true });
  const tweakSaved = new Map();
  const TWEAK_PROPS = {
    font_size: "font-size",
    padding: "padding",
    margin: "margin",
    border_radius: "border-radius",
    color: "color",
    background_color: "background-color",
    opacity: "opacity",
  };
  const restoreTweak = (node, snap) => {
    if (!node || !snap) return;
    for (const [cssProp, prev] of Object.entries(snap.styles)) {
      if (prev.value) node.style.setProperty(cssProp, prev.value, prev.priority);
      else node.style.removeProperty(cssProp);
    }
    if (snap.hasText && node.children.length === 0) node.textContent = snap.text;
  };
  const applyTweakPreview = (data) => {
    if (!data || typeof data.path !== "string" || !data.path) return;
    let node = null;
    try { node = document.querySelector(data.path); } catch { return; }
    if (!node) return;
    let snap = tweakSaved.get(data.path);
    if (!snap || snap.node !== node) {
      const stylesSnap = {};
      for (const cssProp of Object.values(TWEAK_PROPS)) {
        stylesSnap[cssProp] = {
          value: node.style.getPropertyValue(cssProp),
          priority: node.style.getPropertyPriority(cssProp),
        };
      }
      snap = { node, styles: stylesSnap, hasText: node.children.length === 0, text: node.textContent || "" };
      tweakSaved.set(data.path, snap);
    }
    const changes = data.changes || {};
    for (const [key, cssProp] of Object.entries(TWEAK_PROPS)) {
      if (changes[key] === undefined) continue;
      const val = String(changes[key]).trim();
      if (!val) {
        const prev = snap.styles[cssProp];
        if (prev && prev.value) node.style.setProperty(cssProp, prev.value, prev.priority);
        else node.style.removeProperty(cssProp);
      } else if (CSS.supports(cssProp, val)) {
        node.style.setProperty(cssProp, val, "important");
      }
    }
    if (typeof changes.text === "string" && snap.hasText && node.children.length === 0) {
      node.textContent = changes.text.slice(0, 400);
    }
  };
  const resetTweakPreview = (data) => {
    if (data && data.path) {
      const snap = tweakSaved.get(data.path);
      if (snap) {
        restoreTweak(snap.node, snap);
        tweakSaved.delete(data.path);
      }
      return;
    }
    for (const snap of tweakSaved.values()) restoreTweak(snap.node, snap);
    tweakSaved.clear();
  };
  addEventListener("message", (event) => {
    if (event.source !== parent || !event.data) return;
    if (event.data.type === "possibility-studio-inspect") setOn(!!event.data.on);
    if (event.data.type === "possibility-studio-theme") applyTheme(event.data);
    if (event.data.type === "possibility-studio-sync-scroll") syncScroll = !!event.data.on;
    if (event.data.type === "possibility-studio-scroll-to") applyScrollRatio(event.data.xRatio, event.data.yRatio);
    if (event.data.type === "possibility-studio-tweak-preview") applyTweakPreview(event.data);
    if (event.data.type === "possibility-studio-tweak-reset") resetTweakPreview(event.data);
  });
  addEventListener("mousemove", (event) => { if (on && event.target.nodeType === 1) mark(event.target); }, true);
  addEventListener("mouseleave", () => { if (outline) outline.style.display = "none"; });
  addEventListener("click", (event) => {
    if (!on || event.target.nodeType !== 1) return;
    event.preventDefault();
    event.stopPropagation();
    pulsePick(event.target);
    send(describe(event.target));
  }, true);
  addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === "k") {
      event.preventDefault();
      send({ type: "possibility-studio-command" });
      return;
    }
    if (event.key === "Escape") {
      if (on) send({ type: "possibility-studio-inspect-exit" });
      else send({ type: "possibility-studio-escape" });
    }
    if (event.altKey && event.code === "KeyI") send({ type: "possibility-studio-inspect-toggle" });
    const tag = (event.target && event.target.tagName || "").toLowerCase();
    const inField = tag === "input" || tag === "textarea" || tag === "select" || !!(event.target && event.target.isContentEditable);
    if (!inField && !event.ctrlKey && !event.metaKey) {
      if (!event.altKey && event.key.toLowerCase() === "f") {
        send({ type: "possibility-studio-focus-toggle" });
      } else if ((!event.altKey && event.key === "[") || (event.altKey && event.key === "ArrowLeft")) {
        event.preventDefault();
        send({ type: "possibility-studio-step-rev", delta: -1 });
      } else if ((!event.altKey && event.key === "]") || (event.altKey && event.key === "ArrowRight")) {
        event.preventDefault();
        send({ type: "possibility-studio-step-rev", delta: 1 });
      }
    }
  }, true);
})();
</script>
"""

FORBIDDEN_TAGS = {"base", "embed", "form", "frame", "iframe", "object", "portal"}
URL_ATTRIBUTES = {"src", "href", "xlink:href", "poster", "srcset"}


class _PolicyParser(HTMLParser):
    def __init__(self, allowed_asset_ids: set[str]) -> None:
        super().__init__(convert_charrefs=False)
        self.errors: list[str] = []
        self.has_body = False
        self.allowed_asset_ids = allowed_asset_ids

    def _allowed_asset_url(self, value: str) -> bool:
        match = re.fullmatch(r"studio-asset:([0-9a-f-]{36})", value, re.IGNORECASE)
        return bool(match and match.group(1).lower() in self.allowed_asset_ids)

    def handle_starttag(self, tag, attrs) -> None:
        self._check(tag, attrs)

    def handle_startendtag(self, tag, attrs) -> None:
        self._check(tag, attrs)

    def _check(self, tag: str, attrs) -> None:
        if tag.lower() in FORBIDDEN_TAGS:
            self.errors.append("contains a blocked <" + tag.lower() + "> element")
        if tag.lower() == "body":
            self.has_body = True
        attributes = dict(attrs)
        if tag.lower() == "meta" and attributes.get("http-equiv", "").lower() == "refresh":
            self.errors.append("contains a meta refresh")
        for name, raw_value in attrs:
            value = (raw_value or "").strip()
            lower_name = (name or "").lower()
            lower_value = value.lower()
            if lower_name.startswith("on"):
                self.errors.append("contains inline event handlers")
            if lower_value.startswith("javascript:"):
                self.errors.append("contains a JavaScript URL")
            if lower_name in URL_ATTRIBUTES:
                if lower_name in {"href", "xlink:href"}:
                    allowed = (
                        value.startswith("#")
                        or value.lower().startswith("data:")
                        or self._allowed_asset_url(value)
                    )
                elif lower_name == "srcset":
                    candidates = [item.strip().split()[0] for item in value.split(",") if item.strip()]
                    allowed = bool(candidates) and all(
                        item.lower().startswith("data:image/") or self._allowed_asset_url(item)
                        for item in candidates
                    )
                else:
                    allowed = value.lower().startswith(("data:", "blob:")) or self._allowed_asset_url(value)
                if not allowed:
                    self.errors.append("contains an external or relative " + lower_name)
            if lower_name == "target":
                self.errors.append("contains a browsing-context target")


def validate_html(source: str, *, allowed_asset_ids: set[str] | None = None) -> str:
    cleaned = source.lstrip("\ufeff \t\r\n")
    if len(cleaned.encode("utf-8")) > MAX_ARTIFACT_BYTES:
        raise ValueError("The HTML prototype is larger than the 600 KB limit.")
    if not re.match(r"(?is)^<!doctype\s+html\s*>", cleaned):
        raise ValueError("The provider response must start with a complete HTML document.")
    if not re.search(r"(?is)</html\s*>\s*$", cleaned):
        raise ValueError("The provider response ended before the HTML document closed.")
    if re.search(r"(?is)<script\b[^>]*\bsrc\s*=", cleaned):
        raise ValueError("External scripts are not allowed in a standalone prototype.")
    if re.search(r"(?is)<link\b[^>]*\bhref\s*=", cleaned):
        raise ValueError("External linked resources are not allowed in a standalone prototype.")
    style_blocks = [m.group(1) for m in re.finditer(r"(?is)<style\b[^>]*>(.*?)</style\s*>", cleaned)]
    style_blocks.extend(m.group(2) for m in re.finditer(r'(?is)\bstyle\s*=\s*(["\'])(.*?)\1', cleaned))
    css_surface = "\n".join(style_blocks)
    if re.search(r"(?is)@import\b", css_surface):
        raise ValueError("External CSS imports are not allowed in a standalone prototype.")
    for match in re.finditer(r"(?is)\burl\(\s*(['\"]?)(.*?)\1\s*\)", css_surface):
        target = match.group(2).strip().lower()
        asset_match = re.fullmatch(r"studio-asset:([0-9a-f-]{36})", target)
        asset_allowed = bool(
            asset_match
            and allowed_asset_ids is not None
            and asset_match.group(1).lower() in allowed_asset_ids
        )
        if not target.startswith(("data:", "blob:", "#")) and not asset_allowed:
            raise ValueError("External CSS resources are not allowed in a standalone prototype.")
    script_surface = "\n".join(m.group(1) for m in re.finditer(r"(?is)<script\b[^>]*>(.*?)</script\s*>", cleaned))
    if re.search(
        r"(?i)\b(?:fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon|importScripts)\b",
        script_surface,
    ):
        raise ValueError("Network-capable browser APIs are not allowed in a standalone prototype.")
    if re.search(r"(?i)(?:window|document|self)\s*\.\s*location\b|\blocation\s*\.\s*(?:assign|replace)\b", script_surface):
        raise ValueError("Programmatic frame navigation is not allowed in a standalone prototype.")
    parser = _PolicyParser(allowed_asset_ids or set())
    try:
        parser.feed(cleaned)
        parser.close()
    except Exception as exc:
        raise ValueError("The HTML prototype could not be parsed completely.") from exc
    if parser.errors:
        raise ValueError("The HTML prototype " + parser.errors[0] + ".")
    if not parser.has_body or not re.search(r"(?is)</body\s*>", cleaned):
        raise ValueError("The provider response must include a complete body.")
    return cleaned


def preview_html(source: str) -> str:
    injection = PREVIEW_MONITOR + PREVIEW_INSPECTOR
    updated = re.sub(
        r"(?i)(<head\b[^>]*>)",
        lambda match: match.group(1) + injection,
        source,
        count=1,
    )
    if updated != source:
        return updated
    updated = re.sub(
        r"(?i)(<body\b[^>]*>)",
        lambda match: injection + match.group(1),
        source,
        count=1,
    )
    return updated if updated != source else injection + source

