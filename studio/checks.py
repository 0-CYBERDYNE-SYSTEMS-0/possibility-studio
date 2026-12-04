from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import struct
import zlib
from typing import Any

BLANK_SHARE = 0.02
PIXEL_DELTA = 24
FALLBACK_PATTERN = (
    r"(could not start|failed to load|flat preview|something went wrong|error loading|"
    r"(?:webgl|3d|three\.?js|canvas|video|audio|browser|device|gpu|hardware)[^.!\n]{0,40}"
    r"(?:not supported|unavailable|fallback))"
)


async def browser_check(source: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": "unavailable",
        "errors": [],
        "desktop": None,
        "narrow": None,
        "browser": "chromium",
        "repair_attempted": False,
    }
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        async_playwright = None

    errors: list[str] = []
    try:
        observations = await asyncio.wait_for(_check_in_chromium(async_playwright, source, errors), timeout=60)
        unique_errors = list(dict.fromkeys(errors))[:20]
        result.update(observations)
        result["errors"] = unique_errors
        views = {name: item for name, item in observations.items() if name in ("desktop", "narrow")}
        has_overflow = any(item["horizontal_overflow"] for item in views.values())
        visual_errors = _visual_errors(observations)
        result["status"] = "failed" if unique_errors or has_overflow or visual_errors else "passed"
        result["errors"].extend(visual_errors)
        for name, item in views.items():
            if item["horizontal_overflow"]:
                result["errors"].append(
                    _format_overflow_error(
                        name, item["viewport_width"], item.get("overflow_culprits", [])
                    )
                )
        return result
    except ImportError:
        result["errors"] = ["Playwright is not installed."]
        return result
    except Exception as exc:
        result["status"] = "unavailable"
        result["errors"] = ["Browser check unavailable: " + str(exc)[:250]]
        return result


async def _check_in_chromium(async_playwright, source: str, errors: list[str]) -> dict[str, Any]:
    if async_playwright is None:
        raise ImportError("Playwright is not installed.")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            context = await browser.new_context()
            async def block_network(route):
                await route.abort()
            await context.route("**/*", block_network)
            observations: dict[str, Any] = {}
            instrumented_source = _instrument_webgl(source)
            for name, width, height in (("desktop", 1280, 800), ("narrow", 390, 844)):
                page = await context.new_page()
                await page.set_viewport_size({"width": width, "height": height})
                page.on("pageerror", lambda error: errors.append(str(error)[:300]))
                page.on(
                    "console",
                    lambda message: errors.append(message.text[:300])
                    if message.type == "error"
                    else None,
                )
                await page.set_content(instrumented_source, wait_until="load", timeout=8000)
                try:
                    await page.wait_for_function(
                        "() => [...document.querySelectorAll('video')].every(video => video.readyState >= 2)",
                        timeout=1800,
                    )
                except Exception:
                    pass
                has_canvas = await page.evaluate("() => document.querySelectorAll('canvas').length > 0")
                await page.wait_for_timeout(700 if has_canvas else 250)
                observations[name] = await page.evaluate(
                    """() => {
                      const root = document.documentElement;
                      const body = document.body;
                      const videos = [...document.querySelectorAll('video')];
                      const overflowCulprits = (() => {
                        const viewport = root.clientWidth;
                        const rootClipsX = ['auto', 'scroll', 'hidden', 'clip'].includes(getComputedStyle(root).overflowX)
                          || ['auto', 'scroll', 'hidden', 'clip'].includes(getComputedStyle(body).overflowX);
                        const candidates = [...body.querySelectorAll('*')].flatMap(element => {
                          const rect = element.getBoundingClientRect();
                          if (!rect.width || !rect.height) return [];
                          if (rootClipsX) return [];
                          for (let ancestor = element.parentElement; ancestor; ancestor = ancestor.parentElement) {
                            if (['auto', 'scroll', 'hidden', 'clip'].includes(getComputedStyle(ancestor).overflowX)) return [];
                          }
                          const style = getComputedStyle(element);
                          const scale = element.offsetWidth ? rect.width / element.offsetWidth : 1;
                          const paintedRight = style.overflowX === 'visible'
                            ? Math.max(rect.right, rect.right + Math.max(0, element.scrollWidth - element.clientWidth) * scale)
                            : rect.right;
                          if (paintedRight <= viewport + 1 && rect.left >= -1) return [];
                          const classes = [...element.classList].slice(0, 4).map(name => '.' + name).join('');
                          const selector = element.tagName.toLowerCase() + (element.id ? '#' + element.id : '') + classes;
                          const text = (element.innerText || element.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
                          return [{
                            selector: selector.slice(0, 140),
                            width: Math.round(rect.width),
                            right: Math.round(paintedRight),
                            left: Math.round(rect.left),
                            text
                          }];
                        });
                        const seen = new Set();
                        return candidates
                          .sort((a, b) => Math.max(b.right - viewport, -b.left) - Math.max(a.right - viewport, -a.left))
                          .filter(item => {
                            const key = item.selector + ':' + item.left + ':' + item.right;
                            if (seen.has(key)) return false;
                            seen.add(key);
                            return true;
                          })
                          .slice(0, 5);
                      })();
                      return {
                        canvas_count: document.querySelectorAll('canvas').length,
                        webgl_context_count: window.__STUDIO_WEBGL_CANVASES?.length || 0,
                        video_count: videos.length,
                        video_ready_count: videos.filter(video => video.readyState >= 2).length,
                        video_data_source_count: videos.filter(video => video.currentSrc.startsWith('data:')).length,
                        viewport_width: window.innerWidth,
                        horizontal_overflow: Math.max(root.scrollWidth, body.scrollWidth) > root.clientWidth + 1 || overflowCulprits.length > 0,
                        overflow_culprits: overflowCulprits
                      };
                    }"""
                )
                observations[name]["visual"] = await _visual_pass(page)
                if name == "desktop":
                    observations["interaction"] = await _interaction_pass(page, errors)
                await page.close()
            await context.close()
            return observations
        finally:
            try:
                await asyncio.wait_for(browser.close(), timeout=3)
            except Exception:
                pass


VISUAL_JS = """(fallbackPattern) => {
  const visible = element => {
    const rect = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none' && Number(style.opacity) > 0;
  };
  const ownText = element => [...element.childNodes].filter(node => node.nodeType === 3).map(node => node.textContent).join(' ').replace(/\\s+/g, ' ').trim();
  const selectorOf = element => element.tagName.toLowerCase() + (element.id ? '#' + element.id : '') + [...element.classList].slice(0, 3).map(name => '.' + name).join('');
  const parse = value => {
    const match = value.match(/rgba?\\(([^)]+)\\)/);
    if (!match) return null;
    const parts = match[1].split(/[ ,\\/]+/).filter(Boolean).map(Number);
    return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
  };
  const canvases = [...document.querySelectorAll('canvas')]
    .map((element, index) => ({element, index}))
    .filter(item => {
      if (!visible(item.element)) return false;
      const st = getComputedStyle(item.element);
      // Skip decorative subtle grain/texture overlays (aria-hidden + pointer-events: none + low opacity)
      if (item.element.getAttribute('aria-hidden') === 'true' && st.pointerEvents === 'none' && Number(st.opacity) < 0.35) return false;
      return true;
    })
    .slice(0, 4)
    .map(item => ({index: item.index, width: Math.round(item.element.getBoundingClientRect().width), height: Math.round(item.element.getBoundingClientRect().height)}));
  const fallback = new RegExp(fallbackPattern, 'i');
  const fallbackText = [];
  const clipped = [];
  const contrast = [];
  for (const element of document.body.querySelectorAll('*')) {
    if (['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(element.tagName)) continue;
    const text = ownText(element);
    if (!text || !visible(element)) continue;
    const style = getComputedStyle(element);
    if (fallbackText.length < 3 && fallback.test(text)) fallbackText.push(text.slice(0, 120));
    const hidden = ['hidden', 'clip'].includes(style.overflowX) || ['hidden', 'clip'].includes(style.overflowY);
    if (clipped.length < 5 && hidden && style.textOverflow !== 'ellipsis' && (element.scrollWidth > element.clientWidth + 2 || element.scrollHeight > element.clientHeight + 2)) {
      clipped.push({selector: selectorOf(element).slice(0, 140), text: text.slice(0, 80)});
    }
    if (contrast.length < 300 && parseFloat(style.fontSize) >= 10) {
      const layers = [];
      let skip = false;
      for (let node = element; node; node = node.parentElement) {
        const nodeStyle = getComputedStyle(node);
        if (nodeStyle.backgroundImage !== 'none') { skip = true; break; }
        const color = parse(nodeStyle.backgroundColor);
        if (color && color[3] > 0) {
          layers.push(color);
          if (color[3] >= 0.999) break;
        }
      }
      // Composite semi-transparent backgrounds from bottom (white canvas or deepest opaque layer) up
      let background = [255, 255, 255, 1];
      for (let i = layers.length - 1; i >= 0; i--) {
        const layer = layers[i];
        const a = layer[3];
        background = [
          layer[0] * a + background[0] * (1 - a),
          layer[1] * a + background[1] * (1 - a),
          layer[2] * a + background[2] * (1 - a),
          1,
        ];
      }
      const foreground = parse(style.color);
      if (!skip && foreground) contrast.push({selector: selectorOf(element).slice(0, 140), text: text.slice(0, 80), foreground, background});
    }
  }
  return {canvases, fallbackText, clipped, contrast};
}"""

INTERACTION_JS = "button => !button.disabled && button.type !== 'submit' && (button.innerText || '').trim().length > 0 && button.getBoundingClientRect().width > 0 && getComputedStyle(button).visibility !== 'hidden'"


def decode_png(data: bytes) -> tuple[int, int, int, list[bytearray]]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    position, header, compressed = 8, None, []
    while position < len(data):
        length, kind = struct.unpack(">I4s", data[position:position + 8])
        body = data[position + 8:position + 8 + length]
        position += 12 + length
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            compressed.append(body)
        elif kind == b"IEND":
            break
    if header is None:
        raise ValueError("missing header")
    width, height, depth, color, _, _, interlace = header
    if depth != 8 or color not in (2, 6) or interlace != 0:
        raise ValueError("unsupported PNG format")
    channels = 3 if color == 2 else 4
    stride = width * channels
    raw = zlib.decompress(b"".join(compressed))
    if len(raw) != height * (stride + 1):
        raise ValueError("bad PNG data")
    rows: list[bytearray] = []
    previous = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        kind = raw[start]
        row = bytearray(raw[start + 1:start + 1 + stride])
        if kind == 1:
            for i in range(channels, stride):
                row[i] = (row[i] + row[i - channels]) & 255
        elif kind == 2:
            for i in range(stride):
                row[i] = (row[i] + previous[i]) & 255
        elif kind == 3:
            for i in range(stride):
                left = row[i - channels] if i >= channels else 0
                row[i] = (row[i] + ((left + previous[i]) >> 1)) & 255
        elif kind == 4:
            for i in range(stride):
                a = row[i - channels] if i >= channels else 0
                b = previous[i]
                c = previous[i - channels] if i >= channels else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                predictor = a if pa <= pb and pa <= pc else b if pb <= pc else c
                row[i] = (row[i] + predictor) & 255
        elif kind != 0:
            raise ValueError("bad PNG filter")
        rows.append(row)
        previous = row
    return width, height, channels, rows


def changed_share(data: bytes) -> float:
    width, height, channels, rows = decode_png(data)
    corner = rows[0][:3]
    cache: dict[bytes, int] = {}
    changed = 0
    for row in rows:
        key = bytes(row)
        if key not in cache:
            cache[key] = sum(
                1
                for i in range(0, width * channels, channels)
                if abs(row[i] - corner[0]) > PIXEL_DELTA
                or abs(row[i + 1] - corner[1]) > PIXEL_DELTA
                or abs(row[i + 2] - corner[2]) > PIXEL_DELTA
            )
        changed += cache[key]
    return changed / (width * height)


def contrast_ratio(foreground: list[float], background: list[float]) -> float:
    def luminance(color: list[float]) -> float:
        channels = []
        for value in color[:3]:
            value = value / 255
            channels.append(value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4)
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

    alpha = foreground[3] if len(foreground) > 3 else 1
    blended = [foreground[i] * alpha + background[i] * (1 - alpha) for i in range(3)]
    lighter, darker = sorted((luminance(blended), luminance(background)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


CHANGED_SHARE_JS = """async (encoded) => {
  const bytes = Uint8Array.from(atob(encoded), (char) => char.charCodeAt(0));
  const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
  const width = Math.max(1, Math.min(256, bitmap.width));
  const height = Math.max(1, Math.round(bitmap.height * width / bitmap.width));
  const canvas = new OffscreenCanvas(width, height);
  const context = canvas.getContext("2d");
  context.imageSmoothingEnabled = false;
  context.drawImage(bitmap, 0, 0, width, height);
  const pixels = context.getImageData(0, 0, width, height).data;
  const [red, green, blue] = [pixels[0], pixels[1], pixels[2]];
  let changed = 0;
  for (let index = 0; index < pixels.length; index += 4) {
    if (Math.abs(pixels[index] - red) > 24 || Math.abs(pixels[index + 1] - green) > 24
        || Math.abs(pixels[index + 2] - blue) > 24) changed += 1;
  }
  return changed / (width * height);
}"""


async def _visual_pass(page) -> dict[str, Any]:
    found = await page.evaluate(VISUAL_JS, FALLBACK_PATTERN)
    canvases = []
    viewport = page.viewport_size or {"width": 1280, "height": 800}
    for item in found["canvases"]:
        try:
            canvas = page.locator("canvas").nth(item["index"])
            await canvas.evaluate("element => element.scrollIntoView({block: 'center'})")
            box = await canvas.bounding_box()
            if not box:
                continue
            left, top = max(0.0, box["x"]), max(0.0, box["y"])
            right = min(float(viewport["width"]), box["x"] + box["width"])
            bottom = min(float(viewport["height"]), box["y"] + box["height"])
            if right - left < 2 or bottom - top < 2:
                continue
            # Clip the page instead of shooting the element, which waits for animation to stop.
            data = await page.screenshot(
                type="png", clip={"x": left, "y": top, "width": right - left, "height": bottom - top}
            )
            try:
                share = float(await page.evaluate(CHANGED_SHARE_JS, base64.b64encode(data).decode("ascii")))
            except Exception:
                share = changed_share(data)
        except Exception:
            continue
        canvases.append({**item, "changed_share": round(share, 4)})
    await page.evaluate("() => window.scrollTo(0, 0)")
    low_contrast = []
    for item in found["contrast"]:
        ratio = contrast_ratio(item["foreground"], item["background"])
        if ratio < 3.0 and len(low_contrast) < 5:
            low_contrast.append({"selector": item["selector"], "text": item["text"], "ratio": round(ratio, 2)})
    return {
        "canvases": canvases,
        "blank_canvases": sum(1 for item in canvases if item["changed_share"] < BLANK_SHARE),
        "fallback_text": found["fallbackText"],
        "clipped_text": found["clipped"],
        "low_contrast": low_contrast,
    }


async def _interaction_pass(page, errors: list[str]) -> dict[str, Any]:
    clicked: list[str] = []
    changed: list[bool] = []
    click_errors: list[str] = []
    try:
        handles = await page.query_selector_all("button")
        buttons = []
        for handle in handles:
            if len(buttons) >= 4:
                break
            if await handle.evaluate(INTERACTION_JS):
                buttons.append(handle)
        before = hashlib.sha256(await page.screenshot(type="jpeg", quality=40)).hexdigest() if buttons else ""
        for handle in buttons:
            label = " ".join((await handle.inner_text()).split())[:60]
            seen = len(errors)
            try:
                # Click through script so a canvas layered over the button cannot block it.
                await handle.evaluate("element => element.click()")
            except Exception:
                continue
            await page.wait_for_timeout(500)
            after = hashlib.sha256(await page.screenshot(type="jpeg", quality=40)).hexdigest()
            clicked.append(label)
            changed.append(before != after)
            before = after
            click_errors.extend(f'Clicking "{label}" threw: {message}'[:300] for message in errors[seen:])
    except Exception:
        pass
    return {"clicked": clicked, "changed": changed, "errors": click_errors}


def _visual_errors(observations: dict[str, Any]) -> list[str]:
    lines = []
    for name in ("desktop", "narrow"):
        visual = (observations.get(name) or {}).get("visual") or {}
        for item in visual.get("canvases", []):
            if item["changed_share"] < BLANK_SHARE:
                lines.append(
                    f"Canvas {item['index'] + 1} at {name} is blank: "
                    f"{item['changed_share'] * 100:.1f}% of its pixels differ from the background."
                )
        for text in visual.get("fallback_text", []):
            lines.append(f'The page shows fallback text at {name}: "{text}"')
    lines.extend((observations.get("interaction") or {}).get("errors", []))
    return lines


async def screenshot_page(source: str) -> tuple[bytes | None, str | None]:
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return None, "Playwright is not installed."
    try:
        return await asyncio.wait_for(_shoot(async_playwright, source), timeout=25), None
    except Exception as exc:
        return None, "Screenshot unavailable: " + str(exc)[:250]


async def _shoot(async_playwright, source: str) -> bytes:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            context = await browser.new_context(viewport={"width": 1280, "height": 800})
            async def block_network(route):
                await route.abort()
            await context.route("**/*", block_network)
            page = await context.new_page()
            await page.set_content(source, wait_until="load", timeout=8000)
            await page.wait_for_timeout(600)
            return await page.screenshot(type="png")
        finally:
            try:
                await asyncio.wait_for(browser.close(), timeout=3)
            except Exception:
                pass


async def capture_views(
    source: str, targets: list[dict], *, include_narrow: bool = False
) -> tuple[list[dict], str | None]:
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return [], "Playwright is not installed."
    try:
        return await asyncio.wait_for(
            _capture(async_playwright, source, targets, include_narrow=include_narrow), timeout=35
        ), None
    except Exception as exc:
        return [], "Screenshot unavailable: " + str(exc)[:250]


async def _capture(
    async_playwright, source: str, targets: list[dict], *, include_narrow: bool = False
) -> list[dict]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            context = await browser.new_context(viewport={"width": 1280, "height": 800})
            async def block_network(route):
                await route.abort()
            await context.route("**/*", block_network)
            page = await context.new_page()
            await page.set_content(source, wait_until="load", timeout=8000)
            await page.wait_for_timeout(1200)
            views = [{
                "label": "Current version at 1280x800",
                "media_type": "image/jpeg",
                "bytes": await page.screenshot(type="jpeg", quality=72),
            }]
            for target in targets[:3]:
                try:
                    element = page.locator(target["path"]).first
                    if not await element.is_visible():
                        continue
                    box = await element.bounding_box()
                    scroll_y = await page.evaluate("window.scrollY")
                    options: dict[str, Any] = {"type": "jpeg", "quality": 80}
                    if box and (box["width"] > 1280 or box["height"] > 800):
                        options["full_page"] = True
                        options["clip"] = {
                            "x": max(box["x"], 0),
                            "y": max(box["y"] + scroll_y, 0),
                            "width": min(box["width"], 1280),
                            "height": min(box["height"], 800),
                        }
                        data = await page.screenshot(**options)
                    else:
                        data = await element.screenshot(**options)
                except Exception:
                    continue
                views.append({
                    "label": "Close-up of the picked part: " + (target.get("name") or target.get("tag") or "element"),
                    "media_type": "image/jpeg",
                    "bytes": data,
                })
            if include_narrow and len(views) < 4:
                narrow_page = await context.new_page()
                await narrow_page.set_viewport_size({"width": 390, "height": 844})
                await narrow_page.set_content(source, wait_until="load", timeout=8000)
                await narrow_page.wait_for_timeout(900)
                views.append({
                    "label": "Current version at 390x844 (narrow/mobile)",
                    "media_type": "image/jpeg",
                    "bytes": await narrow_page.screenshot(type="jpeg", quality=72),
                })
                await narrow_page.close()
            return views
        finally:
            try:
                await asyncio.wait_for(browser.close(), timeout=3)
            except Exception:
                pass


def _instrument_webgl(source: str) -> str:
    script = """<script>(() => {
      const original = HTMLCanvasElement.prototype.getContext;
      const canvases = [];
      window.__STUDIO_WEBGL_CANVASES = canvases;
      HTMLCanvasElement.prototype.getContext = function(type, ...args) {
        const context = original.call(this, type, ...args);
        if (context && /^(webgl2?|experimental-webgl)$/i.test(type) && !canvases.includes(this)) canvases.push(this);
        return context;
      };
    })();</script>"""
    instrumented = re.sub(r"(?i)(<head\b[^>]*>)", lambda match: match.group(1) + script, source, count=1)
    if instrumented == source:
        instrumented = re.sub(r"(?i)(<body\b[^>]*>)", lambda match: match.group(1) + script, source, count=1)
    return instrumented


def _format_overflow_error(viewport: str, width: int, culprits: list[dict[str, Any]]) -> str:
    if not culprits:
        return f"Horizontal overflow at {viewport} viewport ({width}px); no single element was identified."
    details = []
    for item in culprits[:5]:
        detail = (
            f"{str(item.get('selector', 'element'))[:140]} "
            f"(width={int(item.get('width', 0))}px, right={int(item.get('right', 0))}px"
        )
        left = item.get("left")
        if left is not None:
            detail += f", left={int(left)}px"
        text = re.sub(r"\s+", " ", str(item.get("text", ""))).strip()[:80]
        if text:
            detail += ", text='" + text.replace("'", "’") + "'"
        details.append(detail + ")")
    return f"Horizontal overflow at {viewport} viewport ({width}px): " + "; ".join(details)
