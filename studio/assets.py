from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import struct
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse

from .store import connect, now


MAX_ASSET_BYTES = 20 * 1024 * 1024
MAX_JSON_ASSET_BYTES = 5 * 1024 * 1024
MAX_PROJECT_ASSETS_BYTES = 50 * 1024 * 1024
MAX_RENDER_ASSET_BYTES = 2 * MAX_PROJECT_ASSETS_BYTES
ASSET_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "model/gltf-binary": ".glb",
    "audio/mpeg": ".mp3",
    "audio/ogg": ".ogg",
    "font/woff2": ".woff2",
    "application/json": ".json",
}
ASSET_TYPE_ALIASES = {
    "audio/mp3": "audio/mpeg",
    "application/ogg": "audio/ogg",
    "application/font-woff2": "font/woff2",
    "text/json": "application/json",
}
EXT_MEDIA_TYPES = {
    ".glb": "model/gltf-binary",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".woff2": "font/woff2",
    ".json": "application/json",
}
SUPPORTED_ASSET_MESSAGE = (
    "Attach a PNG, JPEG, WebP, MP4, WebM, GLB, MP3, OGG, WOFF2, or JSON asset."
)
ASSET_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def canonicalize_media_type(media_type: str, name: str = "") -> str:
    canonical = (media_type or "").split(";", 1)[0].strip().lower()
    canonical = ASSET_TYPE_ALIASES.get(canonical, canonical)
    if canonical in {"", "application/octet-stream"}:
        lower_name = (name or "").strip().lower()
        for ext, mapped in EXT_MEDIA_TYPES.items():
            if lower_name.endswith(ext):
                return mapped
    return canonical


def clean_asset_name(value: str) -> str:
    name = value.replace("\\", "/").split("/")[-1]
    name = "".join(char for char in name if char >= " " and char != "\x7f").strip()
    name = name[:255]
    return name or "Untitled asset"


def _valid_mp3(data: bytes) -> bool:
    if len(data) >= 10 and data[:3] == b"ID3":
        return all(b < 0x80 for b in data[6:10])
    if len(data) >= 4 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0:
        version = (data[1] >> 3) & 0x03
        layer = (data[1] >> 1) & 0x03
        return version != 1 and layer != 0
    return False


def _valid_ogg(data: bytes) -> bool:
    return len(data) >= 28 and data[:4] == b"OggS"


def _valid_woff2(data: bytes) -> bool:
    if len(data) < 48 or data[:4] != b"wOF2":
        return False
    declared_length = struct.unpack_from(">I", data, 8)[0]
    return declared_length == len(data)


def _valid_json(data: bytes) -> bool:
    try:
        json.loads(data.decode("utf-8"))
        return True
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False


def validate_asset(media_type: str, name: str, data: bytes) -> tuple[str, str]:
    canonical = canonicalize_media_type(media_type, name)
    extension = ASSET_TYPES.get(canonical)
    if not extension:
        raise ValueError(SUPPORTED_ASSET_MESSAGE)
    if not data or len(data) > MAX_ASSET_BYTES:
        raise ValueError("Each asset must be smaller than 20 MB.")
    if canonical == "application/json" and len(data) > MAX_JSON_ASSET_BYTES:
        raise ValueError("JSON data assets must be smaller than 5 MB.")
    if canonical == "image/png":
        valid = data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24 and b"IEND" in data[-16:]
    elif canonical == "image/jpeg":
        valid = data.startswith(b"\xff\xd8\xff") and len(data) >= 4 and (b"\xff\xd9" in data[-128:] or b"\xff\xd9" in data[2:])
    elif canonical == "image/webp":
        valid = len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    elif canonical == "video/mp4":
        valid = len(data) >= 12 and data[4:8] == b"ftyp"
    elif canonical == "video/webm":
        valid = data.startswith(b"\x1a\x45\xdf\xa3")
    elif canonical == "model/gltf-binary":
        valid = _valid_glb(data)
    elif canonical == "audio/mpeg":
        valid = _valid_mp3(data)
    elif canonical == "audio/ogg":
        valid = _valid_ogg(data)
    elif canonical == "font/woff2":
        valid = _valid_woff2(data)
    elif canonical == "application/json":
        valid = _valid_json(data)
    else:
        valid = False
    if not valid:
        raise ValueError("The file content does not match its declared asset type.")
    return canonical, extension


def _valid_glb(data: bytes) -> bool:
    if len(data) < 20:
        return False
    magic, version, declared_size = struct.unpack_from("<4sII", data)
    if magic != b"glTF" or version != 2 or declared_size != len(data):
        return False
    offset = 12
    document = None
    chunk_index = 0
    while offset + 8 <= len(data):
        chunk_size, chunk_type = struct.unpack_from("<II", data, offset)
        offset += 8
        end = offset + chunk_size
        if end > len(data) or chunk_size % 4:
            return False
        chunk = data[offset:end]
        if chunk_index == 0 and chunk_type != 0x4E4F534A:
            return False
        if chunk_type == 0x4E4F534A:
            if document is not None:
                return False
            try:
                document = json.loads(chunk.rstrip(b" \t\r\n\0").decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return False
        offset = end
        chunk_index += 1
    if offset != len(data) or not isinstance(document, dict):
        return False
    if not isinstance(document.get("asset"), dict) or document["asset"].get("version") != "2.0":
        return False

    def only_embedded_uris(value: Any) -> bool:
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "uri" and not (isinstance(child, str) and child.startswith("data:")):
                    return False
                if not only_embedded_uris(child):
                    return False
        elif isinstance(value, list):
            return all(only_embedded_uris(child) for child in value)
        return True

    if not only_embedded_uris(document):
        return False
    return True


def asset_snapshot(root: Path, project_id: str) -> list[dict[str, Any]]:
    with connect(root) as db:
        rows = db.execute(
            "SELECT id,project_id,name,media_type,size,path,sha256 FROM assets "
            "WHERE project_id=? AND retired_at IS NULL ORDER BY created_at,id",
            (project_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def public_assets(assets: list[dict[str, Any]], project_id: str | None = None) -> list[dict[str, Any]]:
    out = []
    for item in assets:
        entry: dict[str, Any] = {
            "id": item["id"],
            "name": item["name"],
            "media_type": item["media_type"],
            "size": item["size"],
        }
        pid = project_id or item.get("project_id")
        if pid:
            entry["url"] = f"/api/projects/{pid}/assets/{item['id']}"
        out.append(entry)
    return out


def project_quota(root: Path, project_id: str) -> dict[str, int]:
    with connect(root) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
            raise HTTPException(404, "Project not found.")
        return _quota_in_db(db, project_id)


def _quota_in_db(db, project_id: str) -> dict[str, int]:
    active_bytes = int(
        db.execute(
            "SELECT COALESCE(SUM(size),0) FROM assets WHERE project_id=? AND retired_at IS NULL",
            (project_id,),
        ).fetchone()[0]
    )
    retired_bytes = int(
        db.execute(
            "SELECT COALESCE(SUM(size),0) FROM assets WHERE project_id=? AND retired_at IS NOT NULL",
            (project_id,),
        ).fetchone()[0]
    )
    return {
        "active_bytes": active_bytes,
        "limit_bytes": MAX_PROJECT_ASSETS_BYTES,
        "remaining_bytes": max(0, MAX_PROJECT_ASSETS_BYTES - active_bytes),
        "retired_bytes": retired_bytes,
        "asset_limit_bytes": MAX_ASSET_BYTES,
    }


def retire_asset(root: Path, project_id: str, asset_id: str) -> dict[str, Any]:
    stamp = now()
    with connect(root, immediate=True) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
            raise HTTPException(404, "Project not found.")
        row = db.execute(
            "SELECT id, retired_at FROM assets WHERE id=? AND project_id=?",
            (asset_id, project_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Asset not found.")
        if row["retired_at"] is None:
            db.execute(
                "UPDATE assets SET retired_at=? WHERE id=? AND project_id=?",
                (stamp, asset_id, project_id),
            )
            db.execute("UPDATE projects SET updated_at=? WHERE id=?", (stamp, project_id))
        quota = _quota_in_db(db, project_id)
    return {"id": asset_id, "deleted": True, "quota": quota}


def replace_asset(
    root: Path,
    project_id: str,
    asset_id: str,
    name: str,
    media_type: str,
    data: bytes,
) -> dict[str, Any]:
    clean_name = clean_asset_name(name)
    try:
        canonical_type, extension = validate_asset(media_type, clean_name, data)
    except ValueError as exc:
        raise HTTPException(415, str(exc)) from exc
    new_id = str(uuid.uuid4())
    relative = Path("assets") / project_id / (new_id + extension)
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, target)
    digest = hashlib.sha256(data).hexdigest()
    stamp = now()
    try:
        with connect(root, immediate=True) as db:
            if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
                raise HTTPException(404, "Project not found.")
            existing = db.execute(
                "SELECT id, size, retired_at FROM assets WHERE id=? AND project_id=?",
                (asset_id, project_id),
            ).fetchone()
            if not existing or existing["retired_at"] is not None:
                raise HTTPException(404, "Asset not found.")
            active_total = int(
                db.execute(
                    "SELECT COALESCE(SUM(size),0) FROM assets WHERE project_id=? AND retired_at IS NULL",
                    (project_id,),
                ).fetchone()[0]
            )
            projected = active_total - int(existing["size"]) + len(data)
            if projected > MAX_PROJECT_ASSETS_BYTES:
                raise HTTPException(413, "This project has reached its 50 MB asset limit.")
            db.execute(
                "UPDATE assets SET retired_at=? WHERE id=? AND project_id=?",
                (stamp, asset_id, project_id),
            )
            db.execute(
                "INSERT INTO assets(id,project_id,name,media_type,size,path,sha256,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    new_id,
                    project_id,
                    clean_name,
                    canonical_type,
                    len(data),
                    relative.as_posix(),
                    digest,
                    stamp,
                ),
            )
            db.execute("UPDATE projects SET updated_at=? WHERE id=?", (stamp, project_id))
            quota = _quota_in_db(db, project_id)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    asset = {
        "id": new_id,
        "name": clean_name,
        "media_type": canonical_type,
        "size": len(data),
        "url": f"/api/projects/{project_id}/assets/{new_id}",
    }
    return {"asset": asset, "replaced_id": asset_id, "quota": quota}


def clear_reference(root: Path, project_id: str) -> dict[str, bool]:
    stamp = now()
    with connect(root, immediate=True) as db:
        row = db.execute("SELECT id FROM projects WHERE id=?", (project_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Project not found.")
        db.execute(
            "UPDATE projects SET reference_path=NULL,reference_type=NULL,reference_sha256=NULL,updated_at=? WHERE id=?",
            (stamp, project_id),
        )
    return {"attached": False}


def register_lifecycle_routes(app: FastAPI) -> None:
    @app.get("/api/projects/{project_id}/assets/quota")
    async def get_project_asset_quota(project_id: str, request: Request):
        return project_quota(request.app.state.data_dir, project_id)

    @app.get("/api/projects/{project_id}/assets/{asset_id}")
    @app.get("/api/projects/{project_id}/assets/{asset_id}/content")
    async def get_project_asset_content(project_id: str, asset_id: str, request: Request):
        root: Path = request.app.state.data_dir
        with connect(root) as db:
            row = db.execute(
                """SELECT path, media_type, sha256 FROM assets
                   WHERE project_id=? AND (id=? OR id=(
                       SELECT asset_id FROM asset_aliases WHERE project_id=? AND alias_id=?
                   )) ORDER BY (id=?) DESC LIMIT 1""",
                (project_id, asset_id, project_id, asset_id, asset_id),
            ).fetchone()
        if not row:
            raise HTTPException(404, "Asset not found.")
        file_path = (root / row["path"]).resolve()
        if not file_path.is_relative_to(root.resolve()) or not file_path.is_file():
            raise HTTPException(404, "Asset file not found.")
        return FileResponse(
            file_path,
            media_type=row["media_type"],
            headers={
                "Cache-Control": "private, max-age=3600",
                "ETag": f'"{row["sha256"]}"',
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    @app.put("/api/projects/{project_id}/assets/{asset_id}")
    async def put_project_asset(
        project_id: str,
        asset_id: str,
        request: Request,
        name: str = Query(default="Asset", max_length=1024),
    ):
        root: Path = request.app.state.data_dir
        clean_name = clean_asset_name(name)
        media_type = canonicalize_media_type(request.headers.get("content-type", ""), clean_name)
        if media_type not in ASSET_TYPES:
            raise HTTPException(415, SUPPORTED_ASSET_MESSAGE)
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                declared_length = int(content_length)
            except ValueError as exc:
                raise HTTPException(400, "The asset size was invalid.") from exc
            if declared_length < 0:
                raise HTTPException(400, "The asset size was invalid.")
            if declared_length > MAX_ASSET_BYTES:
                raise HTTPException(413, "Each asset must be smaller than 20 MB.")
        data = bytearray()
        async for piece in request.stream():
            data.extend(piece)
            if len(data) > MAX_ASSET_BYTES:
                raise HTTPException(413, "Each asset must be smaller than 20 MB.")
        return replace_asset(root, project_id, asset_id, clean_name, media_type, bytes(data))

    @app.delete("/api/projects/{project_id}/assets/{asset_id}")
    async def delete_project_asset(project_id: str, asset_id: str, request: Request):
        return retire_asset(request.app.state.data_dir, project_id, asset_id)

    @app.delete("/api/projects/{project_id}/reference")
    async def delete_project_reference(project_id: str, request: Request):
        return clear_reference(request.app.state.data_dir, project_id)


def render_assets(
    root: Path,
    source_html: str,
    assets: list[dict[str, Any]],
    *,
    vendor_path: Path,
    needs_asset: bool | str = False,
) -> str:
    by_id = {item["id"]: item for item in assets}
    raw_references = re.findall(r"studio-asset:([^\s\"'<>),;]+)", source_html, re.IGNORECASE)
    referenced = {reference.lower() for reference in raw_references}
    for asset_id in referenced:
        if not ASSET_ID_RE.fullmatch(asset_id) or asset_id not in by_id:
            raise ValueError("The prototype refers to an asset that is not in this revision.")
    literal_keys = re.findall(
        r"STUDIO_ASSETS\s*\[\s*['\"]([^'\"]+)['\"]\s*\]",
        source_html,
        re.IGNORECASE,
    )
    if any(not ASSET_ID_RE.fullmatch(key) or key.lower() not in by_id for key in literal_keys):
        raise ValueError("The prototype refers to an asset that is not in this revision.")

    data_literal_keys = re.findall(
        r"STUDIO_DATA\s*\[\s*['\"]([^'\"]+)['\"]\s*\]",
        source_html,
        re.IGNORECASE,
    )
    if any(
        not ASSET_ID_RE.fullmatch(key)
        or key.lower() not in by_id
        or by_id[key.lower()].get("media_type") != "application/json"
        for key in data_literal_keys
    ):
        raise ValueError("The prototype refers to a JSON data asset that is not in this revision.")

    uses_dynamic_dict = bool(
        re.search(r"\bSTUDIO_ASSETS\b", source_html)
        and (
            not literal_keys
            or re.search(r"\bSTUDIO_ASSETS\s*(?:\.(?!hasOwnProperty)|\[[^'\"])|Object\.(?:keys|values|entries)\s*\(\s*STUDIO_ASSETS", source_html)
        )
    )
    uses_dynamic_data = bool(
        re.search(r"\bSTUDIO_DATA\b", source_html)
        and (
            not data_literal_keys
            or re.search(r"\bSTUDIO_DATA\s*(?:\.(?!hasOwnProperty)|\[[^'\"])|Object\.(?:keys|values|entries)\s*\(\s*STUDIO_DATA", source_html)
        )
    )
    needed_ids = {item["id"] for item in assets} if uses_dynamic_dict else (referenced | {key.lower() for key in literal_keys})
    needed_json_ids = (
        {item["id"] for item in assets if item.get("media_type") == "application/json"}
        if uses_dynamic_data
        else {key.lower() for key in data_literal_keys}
    )

    all_needed_ids = needed_ids | needed_json_ids
    if sum(by_id[asset_id]["size"] for asset_id in all_needed_ids) > MAX_RENDER_ASSET_BYTES:
        raise ValueError("The version exceeds the combined render asset limit.")
    data_urls: dict[str, str] = {}
    parsed_json_data: dict[str, Any] = {}
    for item in assets:
        if item["id"] not in all_needed_ids:
            continue
        relative = Path(item["path"])
        file_path = root / relative
        try:
            if not file_path.resolve().is_relative_to(root.resolve()):
                raise ValueError("The saved asset path is invalid.")
            content = file_path.read_bytes()
        except OSError as exc:
            raise ValueError("A saved asset is missing; this revision cannot be rendered.") from exc
        if len(content) != item["size"] or hashlib.sha256(content).hexdigest() != item["sha256"]:
            raise ValueError("A saved asset changed; this revision cannot be rendered.")
        if item["id"] in needed_ids:
            data_urls[item["id"]] = (
                "data:" + item["media_type"] + ";base64," + base64.b64encode(content).decode("ascii")
            )
        if item["id"] in needed_json_ids:
            try:
                parsed_json_data[item["id"]] = json.loads(content.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("A saved JSON asset could not be decoded.") from exc

    rendered = re.sub(
        r"studio-asset:([0-9a-f-]{36})",
        lambda match: data_urls[match.group(1).lower()],
        source_html,
        flags=re.IGNORECASE,
    )
    serialized = json.dumps(data_urls, ensure_ascii=True, separators=(",", ":"))
    serialized = serialized.replace("</", "<\\/")
    injections = []
    if data_urls or re.search(r"\bSTUDIO_ASSETS\b", source_html):
        injections.append('<script>window.STUDIO_ASSETS=Object.freeze(' + serialized + ');</script>')
    if parsed_json_data or re.search(r"\bSTUDIO_DATA\b", source_html):
        serialized_data = json.dumps(parsed_json_data, ensure_ascii=True, separators=(",", ":"))
        serialized_data = serialized_data.replace("</", "<\\/")
        injections.append('<script>window.STUDIO_DATA=Object.freeze(' + serialized_data + ');</script>')
    if re.search(r"\bTHREE\b", source_html):
        try:
            vendor = vendor_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError("The bundled 3D renderer is unavailable.") from exc
        injections.append("<script>" + re.sub(r"(?i)</script", r"<\\/script", vendor) + "</script>")
    head_injection = "".join(injections)
    rendered_with_head = re.sub(
        r"(?i)(<head\b[^>]*>)",
        lambda match: match.group(1) + head_injection,
        rendered,
        count=1,
    )
    if rendered_with_head == rendered:
        rendered = re.sub(
            r"(?i)(<body\b[^>]*>)",
            lambda match: match.group(1) + head_injection,
            rendered,
            count=1,
        )
    else:
        rendered = rendered_with_head
    if needs_asset:
        message = html.escape(needs_asset if isinstance(needs_asset, str) else "This request needs a compatible video asset before it can play.")
        notice = (
            '<aside role="status" style="margin:1rem;padding:1rem;border:1px solid #a65;'
            'background:#fff4dd;color:#342719">' + message + "</aside>"
        )
        rendered = re.sub(
            r"(?i)(<body\b[^>]*>)",
            lambda match: match.group(1) + notice,
            rendered,
            count=1,
        )
    return rendered
