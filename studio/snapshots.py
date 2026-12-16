"""On-demand, isolated PNG captures of saved revision content."""
import asyncio
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from .artifact import PREVIEW_CSP
from .assets import render_assets
from .store import connect, json_dump, json_load, now

Preset = Literal["desktop", "mobile", "card"]
PRESETS = {"desktop": (1280, 800, 2), "mobile": (390, 844, 2), "card": (800, 500, 1)}
VENDOR_PATH = Path(__file__).parent / "static" / "vendor" / "studio-three.js"
CAPTURE_VERSION = 1
_CAPTURE_ORIGIN = "http://studio-snapshot.invalid"


class SnapshotInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset: Preset


async def capture_snapshot_png(rendered_html: str, preset: str) -> tuple[bytes, int, int]:
    """Render a viewport at its fixed pixel density through a sandboxed offline document."""
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        raise RuntimeError("Playwright is unavailable.") from None

    width, height, scale = PRESETS[preset]
    wrapper = (
        '<!doctype html><html><body style="margin:0;overflow:hidden">'
        '<iframe title="Snapshot" sandbox="allow-scripts" src="/preview" '
        'style="display:block;border:0;width:100vw;height:100vh"></iframe></body></html>'
    )

    async with asyncio.timeout(25), async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            context = await browser.new_context(
                viewport={"width": width, "height": height}, device_scale_factor=scale,
                service_workers="block", accept_downloads=False, offline=True,
            )
            page = await context.new_page()
            served = set()

            async def route_request(route):
                request = route.request
                url = request.url
                if request.is_navigation_request() and url not in served:
                    if url == _CAPTURE_ORIGIN + "/":
                        served.add(url)
                        await route.fulfill(body=wrapper, content_type="text/html; charset=utf-8")
                        return
                    if url == _CAPTURE_ORIGIN + "/preview":
                        served.add(url)
                        await route.fulfill(
                            body=rendered_html,
                            headers={"Content-Security-Policy": PREVIEW_CSP,
                                     "Content-Type": "text/html; charset=utf-8"},
                        )
                        return
                await route.abort()

            async def close_socket(socket):
                await socket.close()

            await context.route("**/*", route_request)
            await context.route_web_socket("**/*", close_socket)
            await page.goto(_CAPTURE_ORIGIN + "/", wait_until="load", timeout=8000)
            preview = page.frame(url=_CAPTURE_ORIGIN + "/preview")
            if preview is None:
                raise RuntimeError("The snapshot document did not load.")
            await preview.evaluate("Promise.race([document.fonts.ready, new Promise(r => setTimeout(r, 1500))])")
            await page.wait_for_timeout(600)
            data = await page.screenshot(type="png", timeout=5000)
            return data, width * scale, height * scale
        finally:
            await asyncio.wait_for(browser.close(), timeout=3)


def _snapshot_path(root: Path, revision_id: str, preset: Preset) -> Path:
    path = root / "snapshots" / revision_id / f"{preset}.png"
    if (
        revision_id in {".", ".."} or Path(revision_id).name != revision_id
        or path.resolve() != root.resolve() / "snapshots" / revision_id / f"{preset}.png"
    ):
        raise HTTPException(404, "Snapshot not found.")
    return path


def _snapshot(db, revision_id, preset):
    return db.execute(
        "SELECT * FROM revision_snapshots WHERE revision_id=? AND preset=?", (revision_id, preset),
    ).fetchone()


def _fingerprint(revision, preset):
    vendor_digest = hashlib.sha256(VENDOR_PATH.read_bytes()).hexdigest()
    payload = json_dump((
        CAPTURE_VERSION, preset, PRESETS[preset], PREVIEW_CSP, vendor_digest,
        revision["source_html"], revision["assets_json"], revision["requirements_json"],
    ))
    return hashlib.sha256(payload.encode()).hexdigest()


def _public(row):
    return {
        "preset": row["preset"], "status": row["status"], "width": row["width"],
        "height": row["height"], "error": row["error"], "updated_at": row["updated_at"],
        "image_url": (
            f"/api/revisions/{row['revision_id']}/snapshots/{row['preset']}/image"
            if row["status"] == "ready" else None
        ),
    }


def _render(root: Path, revision: dict) -> str:
    # Reuse the same rendering inputs and video notice as the existing preview.
    from .app import _video_notice

    return render_assets(
        root, revision["source_html"], json_load(revision["assets_json"]) or [],
        vendor_path=VENDOR_PATH, needs_asset=_video_notice(json_load(revision["requirements_json"]) or []),
    )


def _fail(root: Path, revision_id: str, preset: Preset, fingerprint: str, error: str) -> None:
    with connect(root, immediate=True) as db:
        db.execute(
            """UPDATE revision_snapshots SET status='failed', error=?, updated_at=?
               WHERE revision_id=? AND preset=? AND fingerprint=? AND status='pending'""",
            (error, now(), revision_id, preset, fingerprint),
        )


async def _capture(root, revision, preset, fingerprint, path, capture_lock):
    revision_id = revision["id"]
    temp_path = None
    try:
        async with capture_lock:
            html = await asyncio.to_thread(_render, root, revision)
            data, width, height = await asyncio.wait_for(capture_snapshot_png(html, preset), timeout=30)
        digest = hashlib.sha256(data).hexdigest()
        with connect(root, immediate=True) as db:
            row = _snapshot(db, revision_id, preset)
            if row is None or row["status"] != "pending" or row["fingerprint"] != fingerprint:
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
                temp_path = Path(temporary.name)
                temporary.write(data)
            os.replace(temp_path, path)
            db.execute(
                """UPDATE revision_snapshots SET status='ready', path=?, sha256=?,
                       width=?, height=?, updated_at=?
                   WHERE revision_id=? AND preset=?""",
                (path.relative_to(root).as_posix(), digest, width, height, now(), revision_id, preset),
            )
    except asyncio.CancelledError:
        _fail(root, revision_id, preset, fingerprint, "The snapshot was interrupted.")
        raise
    except Exception:
        _fail(root, revision_id, preset, fingerprint, "The snapshot could not be captured.")
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _image_bytes(row, path: Path) -> bytes | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return data if hashlib.sha256(data).hexdigest() == row["sha256"] else None


def register_routes(app: FastAPI) -> None:
    capture_lock = asyncio.Semaphore(1)
    standalone_tasks = set()

    @app.post("/api/revisions/{revision_id}/snapshots", status_code=202)
    async def start_snapshot(revision_id: str, body: SnapshotInput, request: Request):
        root = request.app.state.data_dir
        preset = body.preset
        path = _snapshot_path(root, revision_id, preset)
        with connect(root, immediate=True) as db:
            revision = db.execute(
                "SELECT id, source_html, assets_json, requirements_json FROM revisions WHERE id=?",
                (revision_id,),
            ).fetchone()
            if revision is None:
                raise HTTPException(404, "Revision not found.")
            row = _snapshot(db, revision_id, preset)
            if row is not None and row["status"] == "pending":
                return JSONResponse(_public(row), status_code=202)
            fingerprint = _fingerprint(revision, preset)
            if (
                row is not None and row["status"] == "ready" and row["fingerprint"] == fingerprint
                and _image_bytes(row, path) is not None
            ):
                return JSONResponse(_public(row), status_code=200)
            row = db.execute(
                """INSERT INTO revision_snapshots (revision_id, preset, fingerprint, status, updated_at)
                   VALUES (?, ?, ?, 'pending', ?)
                   ON CONFLICT(revision_id, preset) DO UPDATE SET
                       fingerprint=excluded.fingerprint, status='pending', updated_at=excluded.updated_at,
                       path=NULL, sha256=NULL, width=NULL, height=NULL, error=NULL
                   RETURNING *""",
                (revision_id, preset, fingerprint, now()),
            ).fetchone()
        tasks = getattr(app.state, "tasks", standalone_tasks)
        task = asyncio.create_task(_capture(root, dict(revision), preset, fingerprint, path, capture_lock))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return _public(row)

    @app.get("/api/revisions/{revision_id}/snapshots/{preset}")
    def get_snapshot(revision_id: str, preset: Preset, request: Request):
        with connect(request.app.state.data_dir) as db:
            row = _snapshot(db, revision_id, preset)
        if row is None:
            raise HTTPException(404, "Snapshot not found.")
        return _public(row)

    @app.get("/api/revisions/{revision_id}/snapshots/{preset}/image")
    def snapshot_image(revision_id: str, preset: Preset, request: Request):
        root = request.app.state.data_dir
        path = _snapshot_path(root, revision_id, preset)
        with connect(root) as db:
            row = _snapshot(db, revision_id, preset)
        if row is None or row["status"] != "ready":
            raise HTTPException(404, "Snapshot image not found.")
        data = _image_bytes(row, path)
        if data is None:
            raise HTTPException(404, "Snapshot image not found.")
        etag = f'"{row["sha256"]}"'
        headers = {"ETag": etag, "Cache-Control": "private, max-age=3600"}
        candidates = request.headers.get("if-none-match", "").split(",")
        if any(candidate.strip().removeprefix("W/") in {"*", etag} for candidate in candidates):
            return Response(status_code=304, headers=headers)
        return Response(data, media_type="image/png", headers=headers)
