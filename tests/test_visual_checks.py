from __future__ import annotations

import asyncio
import struct
import zlib
from pathlib import Path

import pytest

from studio import app as app_module
from studio import checks
from studio.assets import render_assets

VENDOR = Path(app_module.__file__).parent / "static" / "vendor" / "studio-three.js"


def make_png(width, height, pixel, color=2, filter_kind=0):
    channels = 3 if color == 2 else 4
    rows = b""
    previous = bytes(width * channels)
    for y in range(height):
        raw = bytes(pixel(x, y) for x in range(width) for pixel in [lambda x, y: 0]) if False else b"".join(
            bytes(pixel(x, y))[:channels].ljust(channels, b"\xff") for x in range(width)
        )
        if filter_kind == 2:
            body = bytes((raw[i] - previous[i]) & 255 for i in range(len(raw)))
        elif filter_kind == 1:
            body = bytes((raw[i] - (raw[i - channels] if i >= channels else 0)) & 255 for i in range(len(raw)))
        else:
            body = raw
        rows += bytes([filter_kind]) + body
        previous = raw

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


@pytest.mark.parametrize("color", [2, 6])
@pytest.mark.parametrize("filter_kind", [0, 1, 2])
def test_png_decoder_and_changed_share(color, filter_kind):
    blank = make_png(10, 10, lambda x, y: (10, 20, 30, 255), color, filter_kind)
    assert checks.changed_share(blank) == 0
    half = make_png(10, 10, lambda x, y: (10, 20, 30, 255) if x < 5 else (200, 20, 30, 255), color, filter_kind)
    assert checks.changed_share(half) == pytest.approx(0.5)
    faint = make_png(10, 10, lambda x, y: (10, 20, 30, 255) if x < 5 else (30, 30, 40, 255), color, filter_kind)
    assert checks.changed_share(faint) == 0


def test_png_decoder_rejects_unsupported_input():
    with pytest.raises(ValueError):
        checks.decode_png(b"not a png")


def test_contrast_ratio():
    assert checks.contrast_ratio([0, 0, 0, 1], [255, 255, 255, 1]) == pytest.approx(21.0)
    assert checks.contrast_ratio([255, 255, 255, 1], [255, 255, 255, 1]) == pytest.approx(1.0)
    assert checks.contrast_ratio([119, 119, 119, 1], [255, 255, 255, 1]) < 4.6
    assert checks.contrast_ratio([0, 0, 0, 0.5], [255, 255, 255, 1]) < 21


def observation(visual=None):
    return {
        "canvas_count": 1,
        "webgl_context_count": 1,
        "video_count": 0,
        "video_ready_count": 0,
        "video_data_source_count": 0,
        "viewport_width": 1280,
        "horizontal_overflow": False,
        "overflow_culprits": [],
        "visual": visual or {"canvases": [], "blank_canvases": 0, "fallback_text": [], "clipped_text": [], "low_contrast": []},
    }


def run_check(monkeypatch, observations):
    async def fake(async_playwright, source, errors):
        return observations

    monkeypatch.setattr(checks, "_check_in_chromium", fake)
    return asyncio.run(checks.browser_check("<html></html>"))


def test_clean_observation_passes(monkeypatch):
    result = run_check(monkeypatch, {"desktop": observation(), "narrow": observation(), "interaction": {"clicked": [], "changed": [], "errors": []}})
    assert result["status"] == "passed"


def test_blank_canvas_fails_and_feeds_repair(monkeypatch):
    blank = {"canvases": [{"index": 0, "width": 800, "height": 600, "changed_share": 0.004}], "blank_canvases": 1, "fallback_text": [], "clipped_text": [], "low_contrast": []}
    result = run_check(monkeypatch, {"desktop": observation(blank), "narrow": observation()})
    assert result["status"] == "failed"
    assert "Canvas 1 at desktop is blank: 0.4% of its pixels differ from the background." in result["errors"]
    evidence = app_module._repair_evidence("", [], result, requested_3d=False, requested_video=False)
    assert any("Canvas 1 at desktop is blank" in line for line in evidence)


def test_fallback_text_fails_and_feeds_repair(monkeypatch):
    visual = {"canvases": [], "blank_canvases": 0, "fallback_text": ["The 3D stage could not start"], "clipped_text": [], "low_contrast": []}
    result = run_check(monkeypatch, {"desktop": observation(), "narrow": observation(visual)})
    assert result["status"] == "failed"
    assert 'The page shows fallback text at narrow: "The 3D stage could not start"' in result["errors"]
    evidence = app_module._repair_evidence("", [], result, requested_3d=False, requested_video=False)
    assert any("fallback text" in line for line in evidence)


def test_interaction_error_fails_and_feeds_repair(monkeypatch):
    interaction = {"clicked": ["Flip card"], "changed": [False], "errors": ['Clicking "Flip card" threw: boom']}
    result = run_check(monkeypatch, {"desktop": observation(), "narrow": observation(), "interaction": interaction})
    assert result["status"] == "failed"
    evidence = app_module._repair_evidence("", [], result, requested_3d=False, requested_video=False)
    assert any("Flip card" in line for line in evidence)


def test_clipped_text_and_low_contrast_do_not_fail(monkeypatch):
    visual = {
        "canvases": [{"index": 0, "width": 10, "height": 10, "changed_share": 0.5}],
        "blank_canvases": 0,
        "fallback_text": [],
        "clipped_text": [{"selector": "p.a", "text": "x"}],
        "low_contrast": [{"selector": "p.b", "text": "y", "ratio": 1.2}],
    }
    result = run_check(monkeypatch, {"desktop": observation(visual), "narrow": observation()})
    assert result["status"] == "passed"


def test_three_row_is_unsupported_when_canvas_is_blank():
    visual = {"canvases": [], "blank_canvases": 1, "fallback_text": [], "clipped_text": [], "low_contrast": []}
    checks_result = {"status": "failed", "desktop": observation(visual), "narrow": observation()}
    rows = app_module._feature_report(
        [], "new THREE.WebGLRenderer()", [], checks_result, requested_3d=True, requested_video=False
    )
    row = rows[0]
    assert row["status"] == "unsupported"
    assert "blank canvas" in row["detail"]


def test_video_notice_ignores_model_rows(tmp_path):
    model_row = [{"request": "Show pricing", "status": "needs_asset", "detail": "Needs a logo."}]
    assert app_module._video_notice(model_row) == ""
    html = render_assets(tmp_path, "<html><body><main>x</main></body></html>", [], vendor_path=VENDOR, needs_asset=app_module._video_notice(model_row))
    assert "role=\"status\"" not in html
    video_row = [{"request": app_module.VIDEO_ROW_REQUEST, "status": "needs_asset", "detail": "Upload an MP4 or WebM asset."}]
    html = render_assets(tmp_path, "<html><body><main>x</main></body></html>", [], vendor_path=VENDOR, needs_asset=app_module._video_notice(video_row))
    assert "Upload an MP4 or WebM asset." in html


PAGE = "<html><body><p>The 3D stage could not start</p><canvas width='300' height='150'></canvas></body></html>"


def test_real_chromium_flags_blank_canvas_and_fallback_text():
    pytest.importorskip("playwright")
    result = asyncio.run(checks.browser_check(PAGE))
    if result["status"] == "unavailable":
        pytest.skip("Chromium is unavailable")
    assert result["status"] == "failed"
    assert result["desktop"]["visual"]["blank_canvases"] == 1
    assert any("could not start" in line for line in result["errors"])
