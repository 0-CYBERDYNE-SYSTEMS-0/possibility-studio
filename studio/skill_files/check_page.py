#!/usr/bin/env python3
"""Check one standalone HTML page in Chromium. Usage: check_page.py page.html"""
from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

VIEWPORTS = (("desktop", 1280, 800), ("narrow", 390, 844))
BLANK_SHARE = 0.02
PIXEL_DELTA = 24
INSTALL_HINT = "Playwright is missing. Run: pip install playwright && python3 -m playwright install chromium"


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
    changed = 0
    for row in rows:
        for i in range(0, width * channels, channels):
            if (
                abs(row[i] - corner[0]) > PIXEL_DELTA
                or abs(row[i + 1] - corner[1]) > PIXEL_DELTA
                or abs(row[i + 2] - corner[2]) > PIXEL_DELTA
            ):
                changed += 1
    return changed / (width * height)


def check_viewport(browser, url: str, name: str, width: int, height: int) -> list[str]:
    failures: list[str] = []
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    page.on("pageerror", lambda error: failures.append("page error: " + str(error)[:300]))
    page.on(
        "console",
        lambda message: failures.append("console error: " + message.text[:300])
        if message.type == "error"
        else None,
    )
    page.goto(url, wait_until="load")
    page.wait_for_timeout(600)
    if page.evaluate(
        "Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) > window.innerWidth + 1"
    ):
        failures.append("horizontal overflow")
    canvases = page.locator("canvas")
    for index in range(canvases.count()):
        canvas = canvases.nth(index)
        box = canvas.bounding_box()
        if not canvas.is_visible() or not box or box["width"] < 1 or box["height"] < 1:
            continue
        share = changed_share(canvas.screenshot(type="png"))
        if share < BLANK_SHARE:
            failures.append("blank canvas #" + str(index + 1) + " (" + format(share * 100, ".1f") + "% drawn)")
    context.close()
    print(name + " " + str(width) + "x" + str(height) + ": " + ("ok" if not failures else "FAILED"))
    for failure in failures:
        print("  " + failure)
    return failures


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Usage: check_page.py page.html")
        return 2
    page_path = Path(argv[1]).resolve()
    if not page_path.is_file():
        print("File not found: " + argv[1])
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(INSTALL_HINT)
        return 2
    failed = False
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for name, width, height in VIEWPORTS:
                if check_viewport(browser, page_path.as_uri(), name, width, height):
                    failed = True
        finally:
            browser.close()
    print("FAILED" if failed else "PASSED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
