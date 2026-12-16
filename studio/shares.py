"""One-click shareable prototype URLs: local/Tailnet immutable links and optional here.now publish."""
from __future__ import annotations

import hashlib
import os
import secrets
import uuid
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import app as core
from . import skills
from .artifact import PREVIEW_CSP, validate_html
from .assets import render_assets
from .provider import settings as provider_settings
from .store import connect, json_load, now

HERENOW_API_BASE = "https://here.now/api/v1"
HERENOW_CLIENT_HEADER = "possibility-studio/1.0"
HERENOW_TIMEOUT = 60.0


class ShareInput(BaseModel):
    mode: Literal["local", "herenow"] = "local"
    title: str = Field(default="", max_length=120)


def _herenow_api_key() -> str:
    env_key = os.environ.get("HERENOW_API_KEY", "").strip()
    if env_key:
        return env_key
    creds = Path.home() / ".herenow" / "credentials"
    try:
        if creds.is_file():
            for line in creds.read_text(encoding="utf-8").splitlines():
                cleaned = line.strip()
                if cleaned and not cleaned.startswith("#"):
                    return cleaned
    except OSError:
        return ""
    return ""


def _collect_secret_markers(root: Path) -> list[str]:
    config = provider_settings(root)
    markers = list(skills.secret_markers(config.api_key, config.provider_url, root))
    with connect(root) as db:
        for row in db.execute("SELECT api_key, provider_url FROM provider_profiles").fetchall():
            markers.extend(skills.secret_markers(row["api_key"] or "", row["provider_url"] or "", root))
    herenow_key = _herenow_api_key()
    if herenow_key:
        markers.append(herenow_key)
    return [item for item in dict.fromkeys(markers) if item]


def _render_standalone_for_share(root: Path, revision: dict[str, Any]) -> str:
    assets = json_load(revision.get("assets_json")) or []
    allowed_ids = {str(item["id"]).lower() for item in assets}
    cleaned = validate_html(revision["source_html"], allowed_asset_ids=allowed_ids)
    return render_assets(
        root,
        cleaned,
        assets,
        vendor_path=core.STATIC_DIR / "vendor" / "studio-three.js",
        needs_asset=core._video_notice(json_load(revision.get("requirements_json")) or []),
    )


async def publish_to_herenow(
    html_text: str,
    *,
    title: str,
    description: str = "",
) -> dict[str, Any]:
    """Execute the 3-step here.now REST publish flow (create -> presigned PUT -> finalize)."""
    api_key = _herenow_api_key()
    auth_mode = "authenticated" if api_key else "anonymous"
    raw = html_text.encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()

    headers: dict[str, str] = {"X-HereNow-Client": HERENOW_CLIENT_HEADER}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    create_payload: dict[str, Any] = {
        "files": [
            {
                "path": "index.html",
                "size": len(raw),
                "contentType": "text/html; charset=utf-8",
                "hash": digest,
            }
        ],
        "viewer": {
            "title": (title.strip() or "Possibility Studio Prototype")[:120],
        },
    }
    if description.strip():
        create_payload["viewer"]["description"] = description.strip()[:240]

    async with httpx.AsyncClient(timeout=HERENOW_TIMEOUT) as client:
        step1 = await client.post(
            f"{HERENOW_API_BASE}/publish",
            headers={**headers, "Content-Type": "application/json"},
            json=create_payload,
        )
        if step1.status_code >= 400:
            raise RuntimeError(f"here.now returned HTTP {step1.status_code} when creating the publish.")
        created = step1.json()
        if isinstance(created, dict) and created.get("error"):
            raise RuntimeError(f"here.now publish failed: {str(created['error'])[:200]}")

        upload_block = created.get("upload") or {}
        version_id = str(upload_block.get("versionId") or "")
        finalize_url = str(upload_block.get("finalizeUrl") or "")
        uploads = upload_block.get("uploads") or []
        site_url = str(created.get("siteUrl") or "")
        slug = str(created.get("slug") or "")
        if not version_id or not finalize_url or not site_url:
            raise RuntimeError("here.now returned an incomplete upload response.")

        for entry in uploads:
            put_url = str(entry.get("url") or "")
            if not put_url:
                raise RuntimeError("here.now upload entry was missing a target URL.")
            put_headers = {}
            raw_headers = entry.get("headers") or {}
            if isinstance(raw_headers, dict) and raw_headers.get("Content-Type"):
                put_headers["Content-Type"] = str(raw_headers["Content-Type"])
            else:
                put_headers["Content-Type"] = "text/html; charset=utf-8"
            step2 = await client.put(put_url, headers=put_headers, content=raw)
            if step2.status_code >= 400:
                raise RuntimeError(f"here.now file upload failed (HTTP {step2.status_code}).")

        step3 = await client.post(
            finalize_url,
            headers={**headers, "Content-Type": "application/json"},
            json={"versionId": version_id},
        )
        if step3.status_code >= 400:
            raise RuntimeError(f"here.now finalize failed (HTTP {step3.status_code}).")
        finalized = step3.json() if step3.content else {}
        if isinstance(finalized, dict) and finalized.get("error"):
            raise RuntimeError(f"here.now finalize failed: {str(finalized['error'])[:200]}")

    return {
        "url": site_url,
        "slug": slug or None,
        "version_id": version_id,
        "claim_token": str(created.get("claimToken") or "") or None,
        "expires_at": str(created.get("expiresAt") or "") or None,
        "auth_mode": auth_mode,
    }


def _public_share(row) -> dict[str, Any]:
    kind = row["kind"]
    return {
        "id": row["id"],
        "revision_id": row["revision_id"],
        "kind": kind,
        "title": row["title"],
        "url": row["url"],
        "path": f"/share/{row['token']}" if kind == "local" else None,
        "slug": row["slug"],
        "auth_mode": row["auth_mode"] or ("local" if kind == "local" else "anonymous"),
        "expires_at": row["expires_at"],
        "created_at": row["created_at"],
        "revoked_at": row["revoked_at"],
    }


def register_routes(app: FastAPI) -> None:
    @app.get("/api/revisions/{revision_id}/shares")
    async def list_revision_shares(revision_id: str, request: Request):
        root: Path = request.app.state.data_dir
        with connect(root) as db:
            if not db.execute("SELECT 1 FROM revisions WHERE id=?", (revision_id,)).fetchone():
                raise HTTPException(404, "Revision not found.")
            rows = db.execute(
                """SELECT * FROM revision_shares
                   WHERE revision_id=? AND revoked_at IS NULL
                   ORDER BY created_at DESC, id DESC""",
                (revision_id,),
            ).fetchall()
        return {
            "shares": [_public_share(row) for row in rows],
            "herenow_configured": bool(_herenow_api_key()),
        }

    @app.post("/api/revisions/{revision_id}/shares", status_code=201)
    async def create_revision_share(revision_id: str, body: ShareInput, request: Request):
        root: Path = request.app.state.data_dir
        revision = core._get_revision(root, revision_id)
        if not revision:
            raise HTTPException(404, "Revision not found.")
        project = core._get_project(root, revision["project_id"]) or {}
        title = (body.title.strip() or project.get("title") or "Possibility Studio Prototype")[:120]

        try:
            rendered = _render_standalone_for_share(root, revision)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

        markers = _collect_secret_markers(root)
        if skills.has_secret(rendered, markers):
            raise HTTPException(
                400,
                "This version appears to contain credentials or local file paths and cannot be shared.",
            )

        share_id = str(uuid.uuid4())
        stamp = now()
        token = secrets.token_urlsafe(18)

        if body.mode == "local":
            path = f"/share/{token}"
            base = str(request.base_url).rstrip("/")
            url = base + path
            slug = None
            version_id = None
            claim_token = None
            auth_mode = "local"
            expires_at = None
        else:
            try:
                published = await publish_to_herenow(
                    rendered,
                    title=title,
                    description=str(revision.get("instruction") or ""),
                )
            except (httpx.HTTPError, RuntimeError, ValueError) as exc:
                raise HTTPException(502, str(exc)[:300]) from exc
            url = published["url"]
            slug = published.get("slug")
            version_id = published.get("version_id")
            claim_token = published.get("claim_token")
            auth_mode = published.get("auth_mode") or "anonymous"
            expires_at = published.get("expires_at")

        with connect(root, immediate=True) as db:
            db.execute(
                """INSERT INTO revision_shares(
                       id, revision_id, project_id, token, kind, title, url,
                       slug, version_id, claim_token, auth_mode, expires_at, created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    share_id,
                    revision_id,
                    revision["project_id"],
                    token,
                    body.mode,
                    title,
                    url,
                    slug,
                    version_id,
                    claim_token,
                    auth_mode,
                    expires_at,
                    stamp,
                ),
            )
            row = db.execute("SELECT * FROM revision_shares WHERE id=?", (share_id,)).fetchone()
        return _public_share(row)

    @app.delete("/api/shares/{share_id}")
    async def revoke_share(share_id: str, request: Request):
        root: Path = request.app.state.data_dir
        stamp = now()
        with connect(root, immediate=True) as db:
            row = db.execute("SELECT id, revoked_at FROM revision_shares WHERE id=?", (share_id,)).fetchone()
            if not row:
                raise HTTPException(404, "Share link not found.")
            if row["revoked_at"] is None:
                db.execute("UPDATE revision_shares SET revoked_at=? WHERE id=?", (stamp, share_id))
        return {"id": share_id, "revoked": True}

    @app.get("/share/{token}", include_in_schema=False)
    async def open_shared_prototype(token: str, request: Request):
        root: Path = request.app.state.data_dir
        with connect(root) as db:
            row = db.execute(
                """SELECT revision_id FROM revision_shares
                   WHERE token=? AND kind='local' AND revoked_at IS NULL""",
                (token,),
            ).fetchone()
        if not row:
            raise HTTPException(404, "Shared link not found or revoked.")
        revision = core._get_revision(root, row["revision_id"])
        if not revision:
            raise HTTPException(404, "Shared version is no longer available.")
        try:
            rendered = _render_standalone_for_share(root, revision)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return HTMLResponse(
            rendered,
            headers={
                "Content-Security-Policy": PREVIEW_CSP,
                "Cache-Control": "no-store",
            },
        )
