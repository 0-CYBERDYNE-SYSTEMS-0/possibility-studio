from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import zlib
import uuid
import zipfile
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import Response

from . import skills as skill_tools
from .artifact import validate_html
from .assets import ASSET_TYPES, MAX_PROJECT_ASSETS_BYTES, clean_asset_name, validate_asset
from .provider import settings as provider_settings
from .store import connect, json_dump, json_load, now

ARCHIVE_FORMAT = "possibility-studio-study"
ARCHIVE_VERSION = 1
MAX_ARCHIVE_UPLOAD_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_EXPANDED_BYTES = 512 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 10_000
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
IMAGE_EXTS = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
SECRET_REJECT_MESSAGE = "The study archive contained credentials and was not created."


def _all_secret_markers(root: Path) -> tuple[list[str], list[str]]:
    config = provider_settings(root)
    keys: list[str] = []
    if config.api_key:
        keys.append(config.api_key)
    with connect(root) as db:
        for row in db.execute("SELECT api_key FROM provider_profiles WHERE api_key != ''").fetchall():
            if row["api_key"]:
                keys.append(row["api_key"])
    markers = skill_tools.secret_markers(config.api_key, config.provider_url, root)
    for key in keys:
        if key not in markers:
            markers.append(key)
    return list(dict.fromkeys(keys)), markers


def _contains_secret(text: str, keys: list[str], markers: list[str]) -> bool:
    if not text:
        return False
    if any(key and len(key) >= 6 and key in text for key in keys):
        return True
    return skill_tools.has_secret(text, markers)


def _read_blob(root: Path, rel_path: str) -> bytes | None:
    if not rel_path:
        return None
    candidate = (root / rel_path).resolve()
    if not candidate.is_relative_to(root.resolve()) or not candidate.is_file():
        return None
    return candidate.read_bytes()


def _record_blob(
    blobs: dict[str, bytes],
    meta: dict[str, dict[str, Any]],
    data: bytes,
    media_type: str,
) -> str:
    digest = hashlib.sha256(data).hexdigest()
    if digest not in blobs:
        blobs[digest] = data
        meta[digest] = {"sha256": digest, "size": len(data), "media_type": media_type}
    return digest


def _validate_image_bytes(media_type: str, data: bytes) -> str:
    ext = IMAGE_EXTS.get(media_type)
    if not ext:
        raise ValueError("Unsupported reference image type.")
    validate_asset(media_type, "ref" + ext, data)
    return ext


def _stage_file(root: Path, relative: Path, data: bytes, staged: list[Path]) -> str:
    target = (root / relative).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError("Invalid target path.")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    staged.append(target)
    return relative.as_posix()


def export_study_archive(root: Path, project_id: str) -> tuple[bytes, str]:
    with connect(root, immediate=True) as db:
        return _export_study_archive(root, project_id, db)


def _export_study_archive(root: Path, project_id: str, db) -> tuple[bytes, str]:
    project_row = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if not project_row:
        raise HTTPException(404, "Project not found.")
    active_op = db.execute(
        "SELECT 1 FROM operations WHERE project_id=? AND status IN ('queued','running') LIMIT 1",
        (project_id,),
    ).fetchone()
    if active_op:
        raise HTTPException(409, "Wait for active work on this study to finish before exporting an archive.")
    active_review = db.execute(
        """
        SELECT 1 FROM reviews
        WHERE revision_id IN (SELECT id FROM revisions WHERE project_id=?)
          AND status IN ('pending','running')
        LIMIT 1
        """,
        (project_id,),
    ).fetchone()
    if active_review:
        raise HTTPException(409, "Wait for active reviews on this study to finish before exporting an archive.")
    if db.execute(
        "SELECT 1 FROM revisions WHERE project_id=? AND suggestions_status='pending' LIMIT 1", (project_id,),
    ).fetchone():
        raise HTTPException(409, "Wait for active suggestions to finish before exporting an archive.")

    project = dict(project_row)
    alternatives = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM alternatives WHERE project_id=? ORDER BY created_at, id",
            (project_id,),
        ).fetchall()
    ]
    revisions = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM revisions WHERE project_id=? ORDER BY created_at, id",
            (project_id,),
        ).fetchall()
    ]
    operations = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM operations WHERE project_id=? AND status NOT IN ('queued','running') ORDER BY created_at, id",
            (project_id,),
        ).fetchall()
    ]
    assets = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM assets WHERE project_id=? ORDER BY created_at, id",
            (project_id,),
        ).fetchall()
    ]
    aliases = [
        dict(r)
        for r in db.execute(
            "SELECT alias_id, asset_id FROM asset_aliases WHERE project_id=?",
            (project_id,),
        ).fetchall()
    ]
    reviews = [
        dict(r)
        for r in db.execute(
            """
            SELECT * FROM reviews
            WHERE revision_id IN (SELECT id FROM revisions WHERE project_id=?)
              AND status NOT IN ('pending','running')
            ORDER BY created_at, id
            """,
            (project_id,),
        ).fetchall()
    ]
    criteria = [
        dict(r)
        for r in db.execute(
            """
            SELECT * FROM alternative_criteria
            WHERE alternative_id IN (SELECT id FROM alternatives WHERE project_id=?)
            """,
            (project_id,),
        ).fetchall()
    ]
    skills = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM skills WHERE project_id=? ORDER BY created_at, id",
            (project_id,),
        ).fetchall()
    ]
    usage_rows = [
        dict(r)
        for r in db.execute(
            """
            SELECT purpose, role, model, reported_model, status,
                   prompt_tokens, completion_tokens, reasoning_tokens,
                   estimated_usd_micros, created_at, finished_at
            FROM provider_attempts
            WHERE project_id=?
            ORDER BY created_at, id
            """,
            (project_id,),
        ).fetchall()
    ]

    for operation in operations:
        if operation["kind"] == "archive_import":
            original = json_load(operation["request_json"]) or {}
            usage_rows.extend(original.get("historical_usage") or [])

    blobs: dict[str, bytes] = {}
    blob_meta: dict[str, dict[str, Any]] = {}

    def export_reference(record: dict) -> str | None:
        if not record.get("reference_path"):
            return None
        raw = _read_blob(root, record["reference_path"])
        sha = record.get("reference_sha256")
        if raw is None or hashlib.sha256(raw).hexdigest() != sha or not record.get("reference_type"):
            raise HTTPException(409, "A saved reference image is missing or has changed.")
        return _record_blob(blobs, blob_meta, raw, record["reference_type"])

    def export_asset(asset: dict) -> dict:
        raw = _read_blob(root, asset.get("path", ""))
        if raw is None or hashlib.sha256(raw).hexdigest() != asset.get("sha256") or len(raw) != asset["size"]:
            raise HTTPException(409, "A saved asset is missing or has changed.")
        sha = _record_blob(blobs, blob_meta, raw, asset["media_type"])
        return {key: asset[key] for key in ("id", "name", "media_type", "size")} | {"sha256": sha}

    proj_ref_sha = export_reference(project)

    study_assets = []
    for item in assets:
        study_assets.append(export_asset(item) | {
            "created_at": item["created_at"], "retired_at": item.get("retired_at"),
        })

    study_revisions = []
    for rev in revisions:
        rev_ref_sha = export_reference(rev)
        snap_assets = [export_asset(asset) for asset in json_load(rev.get("assets_json")) or []]
        study_revisions.append(
            {
                "id": rev["id"],
                "alternative_id": rev["alternative_id"],
                "parent_revision_id": rev["parent_revision_id"],
                "operation_id": rev["operation_id"],
                "source_html": rev["source_html"],
                "instruction": rev["instruction"],
                "model": rev.get("model"),
                "reference_type": rev.get("reference_type") if rev_ref_sha else None,
                "reference_sha256": rev_ref_sha,
                "assets": snap_assets,
                "requirements": json_load(rev.get("requirements_json")) or [],
                "assumptions": json_load(rev.get("assumptions_json")) or [],
                "checks": json_load(rev.get("checks_json")) or {},
                "suggestions": json_load(rev.get("suggestions_json")),
                "suggestions_status": rev.get("suggestions_status"),
                "suggestions_error": rev.get("suggestions_error"),
                "created_at": rev["created_at"],
            }
        )

    study_operations = []
    for op in operations:
        if op["kind"] == "archive_import":
            continue
        req = json_load(op.get("request_json")) or {}
        sanitized_req = {k: v for k, v in req.items() if k not in ("_reference", "_assets")}
        if isinstance(req.get("_reference"), dict):
            ref = req["_reference"]
            sha = export_reference(ref)
            sanitized_req["_reference"] = {
                "reference_type": ref.get("reference_type") if sha else None, "reference_sha256": sha,
            }
        if isinstance(req.get("_assets"), list):
            sanitized_req["_assets"] = [export_asset(asset) for asset in req["_assets"]]
        study_operations.append(
            {
                "id": op["id"],
                "alternative_id": op.get("alternative_id"),
                "kind": op["kind"],
                "status": op["status"],
                "request": sanitized_req,
                "result": json_load(op.get("result_json")),
                "error": op.get("error"),
                "model": op.get("model"),
                "created_at": op["created_at"],
                "updated_at": op["updated_at"],
            }
        )

    study_reviews = []
    for revw in reviews:
        shots_portable = []
        for shot in json_load(revw.get("shots_json")) or []:
            shot_file = shot.get("file") or shot.get("path")
            shot_bytes = None
            if shot_file:
                shot_bytes = _read_blob(root, f"reviews/{revw['id']}/{shot_file}") or _read_blob(root, shot_file)
            if shot_bytes is not None:
                media_type = "image/jpeg" if shot_bytes.startswith(bytes.fromhex("ffd8ff")) else "image/png"
                _validate_image_bytes(media_type, shot_bytes)
                sha = _record_blob(blobs, blob_meta, shot_bytes, media_type)
                shots_portable.append(
                    {
                        "label": shot.get("label") or shot.get("name") or "Screenshot",
                        "media_type": media_type,
                        "file": shot.get("file", f"{shot.get('name', 'shot')}.png"),
                        "sha256": sha,
                        "width": shot.get("width"),
                        "height": shot.get("height"),
                    }
                )
        study_reviews.append(
            {
                "id": revw["id"],
                "revision_id": revw["revision_id"],
                "alternative_id": revw["alternative_id"],
                "status": revw["status"],
                "error": revw.get("error"),
                "error_code": revw.get("error_code"),
                "model": revw.get("model"),
                "score": revw.get("score"),
                "verdict": revw.get("verdict"),
                "summary": revw.get("summary"),
                "criteria": json_load(revw.get("criteria_json")),
                "craft": json_load(revw.get("craft_json")),
                "improvements": json_load(revw.get("improvements_json")),
                "metrics": json_load(revw.get("metrics_json")),
                "shots": shots_portable,
                "adjusted": json_load(revw.get("adjusted_json")),
                "created_at": revw["created_at"],
                "updated_at": revw["updated_at"],
            }
        )

    study_skills = []
    for sk in skills:
        files_portable: dict[str, Any] = {}
        for fpath, entry in (json_load(sk.get("files_json")) or {}).items():
            if entry.get("kind") == "text":
                files_portable[fpath] = {"kind": "text", "text": entry.get("text", "")}
            elif entry.get("path"):
                raw = _read_blob(root, entry["path"])
                if raw is not None:
                    mtype = entry.get("media_type") or "application/octet-stream"
                    sha = _record_blob(blobs, blob_meta, raw, mtype)
                    files_portable[fpath] = {"kind": "blob", "sha256": sha, "media_type": mtype}
        study_skills.append(
            {
                "id": sk["id"],
                "revision_id": sk["revision_id"],
                "parent_skill_id": sk.get("parent_skill_id"),
                "operation_id": sk.get("operation_id"),
                "name": sk["name"],
                "skill_md": sk["skill_md"],
                "files": files_portable,
                "options": json_load(sk.get("options_json")) or {},
                "model": sk.get("model"),
                "created_at": sk["created_at"],
            }
        )

    manifest = {
        "format": ARCHIVE_FORMAT,
        "version": ARCHIVE_VERSION,
        "study": {
            "project": {
                "id": project["id"],
                "title": project["title"],
                "brief": project["brief"],
                "reference_intent": project["reference_intent"],
                "reference_type": project.get("reference_type") if proj_ref_sha else None,
                "reference_sha256": proj_ref_sha,
                "created_at": project["created_at"],
                "updated_at": project["updated_at"],
            },
            "alternatives": [
                {
                    "id": alt["id"],
                    "direction": json_load(alt["direction_json"]),
                    "status": alt["status"],
                    "origin": json_load(alt.get("origin_json")),
                    "created_at": alt["created_at"],
                }
                for alt in alternatives
            ],
            "revisions": study_revisions,
            "operations": study_operations,
            "assets": study_assets,
            "asset_aliases": aliases,
            "reviews": study_reviews,
            "criteria": [
                {
                    "alternative_id": c["alternative_id"],
                    "criteria": json_load(c["criteria_json"]) or [],
                    "updated_at": c["updated_at"],
                }
                for c in criteria
            ],
            "skills": study_skills,
            "usage": usage_rows,
        },
        "blobs": [blob_meta[k] for k in sorted(blob_meta)],
    }

    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2)
    keys, markers = _all_secret_markers(root)
    if _contains_secret(manifest_text, keys, markers):
        raise HTTPException(422, SECRET_REJECT_MESSAGE)
    for raw in blobs.values():
        if any(key and len(key) >= 6 and key.encode("utf-8") in raw for key in keys):
            raise HTTPException(422, SECRET_REJECT_MESSAGE)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest_text.encode("utf-8"))
        for sha in sorted(blobs):
            zf.writestr(f"blobs/{sha}", blobs[sha])

    slug = skill_tools.slugify(project["title"]) or "study"
    return buffer.getvalue(), f"{slug}-study.zip"


def _read_safe_zip(raw_zip: bytes) -> tuple[dict[str, Any], dict[str, bytes]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_zip), "r")
    except zipfile.BadZipFile as exc:
        raise HTTPException(422, "The uploaded file is not a valid ZIP archive.") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_MEMBERS:
            raise HTTPException(413, "Archive contains too many members.")
        seen: set[str] = set()
        expanded = 0
        manifest_bytes: bytes | None = None
        blobs: dict[str, bytes] = {}
        for info in infos:
            name = info.filename
            if name in seen:
                raise HTTPException(422, "Archive contains duplicate entries.")
            seen.add(name)
            if info.flag_bits & 0x1:
                raise HTTPException(422, "Encrypted archives are not supported.")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise HTTPException(422, "Archive cannot contain symbolic links.")
            if mode not in {0, 0o100000}:
                raise HTTPException(422, "Archive must contain only regular files.")
            if name.startswith("/") or ".." in Path(name).parts:
                raise HTTPException(422, "Archive contains an invalid path.")
            if name != "manifest.json":
                if not name.startswith("blobs/") or not SHA256_RE.fullmatch(name[6:]):
                    raise HTTPException(422, "Archive contains an unexpected entry.")
            if info.file_size > MAX_ARCHIVE_EXPANDED_BYTES:
                raise HTTPException(413, "Archive exceeds expanded size limit.")
            chunks = bytearray()
            with zf.open(info, "r") as stream:
                while True:
                    piece = stream.read(65536)
                    if not piece:
                        break
                    chunks.extend(piece)
                    expanded += len(piece)
                    if expanded > MAX_ARCHIVE_EXPANDED_BYTES:
                        raise HTTPException(413, "Archive exceeds expanded size limit.")
            payload = bytes(chunks)
            if name == "manifest.json":
                manifest_bytes = payload
            else:
                expected_sha = name[6:]
                actual_sha = hashlib.sha256(payload).hexdigest()
                if actual_sha != expected_sha:
                    raise HTTPException(422, "Archive blob failed integrity check.")
                blobs[expected_sha] = payload

    if manifest_bytes is None:
        raise HTTPException(422, "Archive is missing manifest.json.")
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(422, "Archive manifest.json is not valid UTF-8 JSON.") from exc
    if not isinstance(manifest, dict):
        raise HTTPException(422, "Archive manifest must be a JSON object.")
    if manifest.get("format") != ARCHIVE_FORMAT or manifest.get("version") != ARCHIVE_VERSION:
        raise HTTPException(422, "Unsupported study archive format or version.")
    declared = manifest.get("blobs")
    if not isinstance(declared, list):
        raise HTTPException(422, "Archive manifest blobs list is invalid.")
    declared_map: dict[str, dict[str, Any]] = {}
    for entry in declared:
        if not isinstance(entry, dict) or not SHA256_RE.fullmatch(str(entry.get("sha256", ""))):
            raise HTTPException(422, "Archive manifest contains an invalid blob entry.")
        sha = entry["sha256"]
        if sha not in blobs or len(blobs[sha]) != entry.get("size"):
            raise HTTPException(422, "Archive blob size or hash does not match manifest.")
        if sha in declared_map:
            raise HTTPException(422, "Archive declares the same blob more than once.")
        declared_map[sha] = entry
    if set(declared_map) != set(blobs):
        raise HTTPException(422, "Archive contains undeclared blobs.")
    return manifest, blobs


def import_study_archive(
    root: Path,
    raw_zip: bytes,
    idempotency_key: str,
) -> dict[str, Any]:
    if not raw_zip:
        raise HTTPException(422, "Archive upload is empty.")
    if len(raw_zip) > MAX_ARCHIVE_UPLOAD_BYTES:
        raise HTTPException(413, "Study archive exceeds the 256 MB limit.")
    upload_sha = hashlib.sha256(raw_zip).hexdigest()
    fingerprint = hashlib.sha256(f"archive_import:{upload_sha}".encode("utf-8")).hexdigest()

    # Fast idempotency check
    with connect(root) as db:
        existing_op = db.execute(
            "SELECT fingerprint, result_json, project_id FROM operations WHERE idempotency_key=?",
            (idempotency_key,),
        ).fetchone()
        if existing_op:
            if existing_op["fingerprint"] != fingerprint:
                raise HTTPException(409, "This idempotency key was already used for a different import.")
            receipt = json_load(existing_op["result_json"])
            if isinstance(receipt, dict) and receipt.get("project_id"):
                return receipt

    try:
        manifest, blobs = _read_safe_zip(raw_zip)
    except (zipfile.BadZipFile, EOFError, NotImplementedError, RuntimeError, ValueError, zlib.error):
        raise HTTPException(422, "The uploaded ZIP could not be read.") from None
    keys, markers = _all_secret_markers(root)
    manifest_raw = json.dumps(manifest, ensure_ascii=False)
    if _contains_secret(manifest_raw, keys, markers):
        raise HTTPException(422, "The imported study archive contained credentials and was rejected.")
    for blob_bytes in blobs.values():
        if any(key and len(key) >= 6 and key.encode("utf-8") in blob_bytes for key in keys):
            raise HTTPException(422, "The imported study archive contained credentials and was rejected.")

    study = manifest.get("study")
    if not isinstance(study, dict) or not isinstance(study.get("project"), dict):
        raise HTTPException(422, "Archive manifest is missing project metadata.")

    proj = study["project"]
    title = str(proj.get("title") or "").strip()[:100]
    brief = str(proj.get("brief") or "").strip()[:5000]
    ref_intent = str(proj.get("reference_intent") or "inspire")
    if not title or not brief:
        raise HTTPException(422, "Imported study is missing a title or brief.")
    if ref_intent not in ("inspire", "reconstruct"):
        ref_intent = "inspire"

    def entries(name: str, identity: str = "id") -> list[dict]:
        items = study.get(name, [])
        if not isinstance(items, list) or any(
            not isinstance(item, dict) or not isinstance(item.get(identity), str) or not item[identity]
            for item in items
        ):
            raise HTTPException(422, "Archive contains malformed study entries.")
        if len(items) != len({item[identity] for item in items}):
            raise HTTPException(422, "Archive contains duplicate study entries.")
        return items

    alternatives_in = entries("alternatives")
    revisions_in = entries("revisions")
    operations_in = entries("operations")
    assets_in = entries("assets")
    reviews_in = entries("reviews")
    criteria_in = entries("criteria", "alternative_id")
    skills_in = entries("skills")
    aliases_in = entries("asset_aliases", "alias_id")
    if any(op.get("status") in {"queued", "running"} for op in operations_in) or any(
        review.get("status") in {"pending", "running"} for review in reviews_in
    ) or any(rev.get("suggestions_status") == "pending" for rev in revisions_in):
        raise HTTPException(422, "Archive contains unfinished background work.")

    # Validate structure & graph integrity
    alt_ids_in = {str(a["id"]) for a in alternatives_in if isinstance(a, dict) and a.get("id")}
    rev_ids_in = {str(r["id"]) for r in revisions_in if isinstance(r, dict) and r.get("id")}
    rev_by_id_in = {str(r["id"]): r for r in revisions_in if isinstance(r, dict) and r.get("id")}

    # Check acyclic lineage, parent locality, and at most one root per alternative
    roots_per_alt: dict[str, int] = {}
    for rev in revisions_in:
        if not isinstance(rev, dict) or not rev.get("id") or not rev.get("alternative_id"):
            raise HTTPException(422, "Imported revision entry is malformed.")
        alt_id = str(rev["alternative_id"])
        if alt_id not in alt_ids_in:
            raise HTTPException(422, "Imported revision references an unknown alternative.")
        parent_id = rev.get("parent_revision_id")
        if parent_id is None:
            roots_per_alt[alt_id] = roots_per_alt.get(alt_id, 0) + 1
            if roots_per_alt[alt_id] > 1:
                raise HTTPException(422, "Imported alternative has more than one root revision.")
        else:
            if str(parent_id) not in rev_ids_in:
                raise HTTPException(422, "Imported revision references an unknown parent revision.")
            if str(rev_by_id_in[str(parent_id)]["alternative_id"]) != alt_id:
                raise HTTPException(422, "Imported revision parent belongs to a different alternative.")
            # Acyclic check
            seen_chain = {str(rev["id"])}
            cur = str(parent_id)
            while cur:
                if cur in seen_chain:
                    raise HTTPException(422, "Imported revision lineage contains a cycle.")
                seen_chain.add(cur)
                ancestor = rev_by_id_in.get(cur)
                if ancestor is None:
                    raise HTTPException(422, "Imported revision references an unknown parent revision.")
                nxt = ancestor.get("parent_revision_id")
                cur = str(nxt) if nxt is not None else ""

    # Remap IDs cleanly
    new_project_id = str(uuid.uuid4())
    alt_map = {old: str(uuid.uuid4()) for old in alt_ids_in}
    rev_map = {old: str(uuid.uuid4()) for old in rev_ids_in}
    op_ids_in = {str(o["id"]) for o in operations_in if isinstance(o, dict) and o.get("id")}
    for rev in revisions_in:
        if rev.get("operation_id"):
            op_ids_in.add(str(rev["operation_id"]))
    op_map = {old: str(uuid.uuid4()) for old in op_ids_in}
    asset_map = {str(a["id"]): str(uuid.uuid4()) for a in assets_in if isinstance(a, dict) and a.get("id")}
    review_map = {str(rv["id"]): str(uuid.uuid4()) for rv in reviews_in if isinstance(rv, dict) and rv.get("id")}
    skill_map = {str(sk["id"]): str(uuid.uuid4()) for sk in skills_in if isinstance(sk, dict) and sk.get("id")}

    staged_files: list[Path] = []
    stamp = now()
    try:
        # Stage project reference
        proj_ref_path = None
        proj_ref_type = proj.get("reference_type")
        proj_ref_sha = proj.get("reference_sha256")
        if proj_ref_sha and proj_ref_type:
            if proj_ref_sha not in blobs:
                raise HTTPException(422, "Project reference blob is missing.")
            ext = _validate_image_bytes(proj_ref_type, blobs[proj_ref_sha])
            proj_ref_path = _stage_file(root, Path("references") / (str(uuid.uuid4()) + ext), blobs[proj_ref_sha], staged_files)

        # Stage assets
        staged_asset_rows = []
        active_asset_bytes = 0
        staged_path_by_sha: dict[str, str] = {}
        for item in assets_in:
            old_id = str(item["id"])
            new_id = asset_map[old_id]
            sha = str(item.get("sha256") or "")
            if sha not in blobs:
                raise HTTPException(422, "Asset blob is missing from archive.")
            raw = blobs[sha]
            name = clean_asset_name(str(item.get("name") or "Asset"))
            mtype = str(item.get("media_type") or "")
            canonical_type, ext = validate_asset(mtype, name, raw)
            rel = _stage_file(root, Path("assets") / new_project_id / (new_id + ext), raw, staged_files)
            if item.get("retired_at") is None:
                active_asset_bytes += len(raw)
                if active_asset_bytes > MAX_PROJECT_ASSETS_BYTES:
                    raise HTTPException(413, "Imported active assets exceed the study quota.")
            staged_path_by_sha[sha] = rel
            staged_asset_rows.append(
                (
                    new_id,
                    new_project_id,
                    name,
                    canonical_type,
                    len(raw),
                    rel,
                    sha,
                    str(item.get("created_at") or stamp),
                    item.get("retired_at"),
                )
            )

        def import_assets(items: list[dict]) -> list[dict]:
            snap_entries = []
            for snap in items:
                snap_id = str(snap["id"])
                sha = str(snap.get("sha256") or "")
                if sha not in blobs:
                    raise HTTPException(422, "Frozen revision asset blob is missing.")
                raw = blobs[sha]
                name = clean_asset_name(str(snap.get("name") or "Asset"))
                canonical_type, ext = validate_asset(str(snap.get("media_type") or ""), name, raw)
                rel = staged_path_by_sha.get(sha)
                if not rel:
                    rel = _stage_file(root, Path("assets") / new_project_id / (str(uuid.uuid4()) + ext), raw, staged_files)
                    staged_path_by_sha[sha] = rel
                snap_entries.append(
                    {
                        "id": snap_id,
                        "project_id": new_project_id,
                        "name": name,
                        "media_type": canonical_type,
                        "size": len(raw),
                        "path": rel,
                        "sha256": sha,
                    }
                )
            return snap_entries

        # Prepare revisions (validate HTML + stage frozen assets/refs)
        prepared_revisions = []
        for rev in revisions_in:
            old_rev_id = str(rev["id"])
            new_rev_id = rev_map[old_rev_id]
            rev_ref_path = None
            rev_ref_type = rev.get("reference_type")
            rev_ref_sha = rev.get("reference_sha256")
            if rev_ref_sha and rev_ref_type:
                if rev_ref_sha not in blobs:
                    raise HTTPException(422, "Revision reference blob is missing.")
                ext = _validate_image_bytes(rev_ref_type, blobs[rev_ref_sha])
                rev_ref_path = _stage_file(root, Path("references") / (str(uuid.uuid4()) + ext), blobs[rev_ref_sha], staged_files)
            snap_entries = import_assets(rev.get("assets") or [])
            allowed_ids = {asset["id"].lower() for asset in snap_entries}
            source_html = validate_html(str(rev.get("source_html") or ""), allowed_asset_ids=allowed_ids)
            old_op_id = str(rev.get("operation_id") or uuid.uuid4())
            if old_op_id not in op_map:
                op_map[old_op_id] = str(uuid.uuid4())
            prepared_revisions.append(
                {
                    "id": new_rev_id,
                    "alternative_id": alt_map[str(rev["alternative_id"])],
                    "parent_revision_id": rev_map[str(rev["parent_revision_id"])] if rev.get("parent_revision_id") else None,
                    "operation_id": op_map[old_op_id],
                    "source_html": source_html,
                    "instruction": str(rev.get("instruction") or ""),
                    "model": rev.get("model"),
                    "reference_path": rev_ref_path,
                    "reference_type": rev_ref_type if rev_ref_path else None,
                    "reference_sha256": rev_ref_sha if rev_ref_path else None,
                    "assets_json": json_dump(snap_entries),
                    "requirements_json": json_dump(rev.get("requirements") or []),
                    "assumptions_json": json_dump(rev.get("assumptions") or []),
                    "checks_json": json_dump(rev.get("checks") or {}),
                    "suggestions_json": json_dump(rev["suggestions"]) if rev.get("suggestions") is not None else None,
                    "suggestions_status": rev.get("suggestions_status"),
                    "suggestions_error": rev.get("suggestions_error"),
                    "created_at": str(rev.get("created_at") or stamp),
                }
            )

        # Stage review shots
        prepared_reviews = []
        for rv in reviews_in:
            old_rv_id = str(rv["id"])
            new_rv_id = review_map[old_rv_id]
            if str(rv.get("revision_id")) not in rev_map or str(rv.get("alternative_id")) not in alt_map:
                continue
            shots_saved = []
            for shot in rv.get("shots") or []:
                sha = str(shot.get("sha256") or "")
                if sha not in blobs:
                    continue
                raw = blobs[sha]
                media_type = "image/jpeg" if raw.startswith(bytes.fromhex("ffd8ff")) else "image/png"
                extension = _validate_image_bytes(media_type, raw)
                fname = f"{len(shots_saved)}{extension}"
                _stage_file(root, Path("reviews") / new_rv_id / fname, blobs[sha], staged_files)
                shots_saved.append(
                    {
                        "label": shot.get("label") or shot.get("name") or "Screenshot",
                        "media_type": media_type,
                        "file": fname,
                        "width": shot.get("width"),
                        "height": shot.get("height"),
                    }
                )
            prepared_reviews.append((new_rv_id, rv, shots_saved))

        # Stage skill files
        prepared_skills = []
        for sk in skills_in:
            old_sk_id = str(sk["id"])
            new_sk_id = skill_map[old_sk_id]
            if str(sk.get("revision_id")) not in rev_map:
                continue
            saved_files: dict[str, Any] = {}
            for fpath, entry in (sk.get("files") or {}).items():
                if (not fpath or Path(fpath).is_absolute() or ".." in Path(fpath).parts
                        or chr(92) in fpath or fpath == "SKILL.md"):
                    raise HTTPException(422, "Archive contains an invalid skill bundle path.")
                if not isinstance(entry, dict):
                    continue
                if entry.get("kind") == "text":
                    saved_files[fpath] = {"kind": "text", "text": str(entry.get("text") or "")}
                elif entry.get("kind") == "blob" and entry.get("sha256") in blobs:
                    sha = entry["sha256"]
                    mtype = str(entry.get("media_type") or "image/png")
                    ext = ASSET_TYPES.get(mtype, ".bin")
                    rel = _stage_file(root, Path("skills") / new_sk_id / (sha[:16] + ext), blobs[sha], staged_files)
                    saved_files[fpath] = {"kind": "file", "path": rel, "media_type": mtype}
            prepared_skills.append((new_sk_id, sk, saved_files))

        receipt = {
            "project_id": new_project_id,
            "title": title,
            "counts": {
                "alternatives": len(alternatives_in),
                "revisions": len(prepared_revisions),
                "assets": len(staged_asset_rows),
                "reviews": len(prepared_reviews),
                "skills": len(prepared_skills),
            },
        }

        historical_usage = study.get("usage", [])
        if not isinstance(historical_usage, list) or any(not isinstance(row, dict) for row in historical_usage):
            raise HTTPException(422, "Archive contains invalid historical usage.")

        def import_request(op: dict) -> dict:
            request = dict(op.get("request") or {})
            for key, mapping in (
                ("project_id", {str(proj.get("id")): new_project_id}),
                ("source_revision_id", rev_map), ("parent_revision_id", rev_map),
                ("revision_id", rev_map), ("alternative_id", alt_map),
                ("left_alternative_id", alt_map), ("right_alternative_id", alt_map),
                ("direction_operation_id", op_map), ("_retry_of", op_map),
                ("_improve_from_review", review_map),
            ):
                if key in request and request[key] is not None:
                    request[key] = mapping.get(str(request[key]))
            if "_assets" in request:
                request["_assets"] = import_assets(request["_assets"])
            if "_reference" in request:
                ref = request["_reference"] or {}
                sha, media_type = ref.get("reference_sha256"), ref.get("reference_type")
                path = None
                if sha or media_type:
                    if sha not in blobs:
                        raise HTTPException(422, "Frozen operation reference blob is missing.")
                    extension = _validate_image_bytes(media_type, blobs[sha])
                    path = _stage_file(root, Path("references") / (str(uuid.uuid4()) + extension),
                                       blobs[sha], staged_files)
                request["_reference"] = {
                    "reference_path": path, "reference_type": media_type, "reference_sha256": sha,
                }
            return request

        prepared_requests = {op["id"]: import_request(op) for op in operations_in}
        with connect(root, immediate=True) as db:
            existing = db.execute(
                "SELECT fingerprint, result_json FROM operations WHERE idempotency_key=?", (idempotency_key,),
            ).fetchone()
            if existing is not None:
                if existing["fingerprint"] != fingerprint:
                    raise HTTPException(409, "This idempotency key was already used for a different import.")
                for path in staged_files:
                    path.unlink(missing_ok=True)
                return json_load(existing["result_json"])
            db.execute(
                """
                INSERT INTO projects (
                    id, title, brief, reference_intent, reference_path, reference_type, reference_sha256,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_project_id,
                    title,
                    brief,
                    ref_intent,
                    proj_ref_path,
                    proj_ref_type if proj_ref_path else None,
                    proj_ref_sha if proj_ref_path else None,
                    str(proj.get("created_at") or stamp),
                    stamp,
                ),
            )
            for alt in alternatives_in:
                old_id = str(alt["id"])
                origin = alt.get("origin")
                if isinstance(origin, dict):
                    origin = dict(origin)
                    if origin.get("source_revision_id") in rev_map:
                        origin["source_revision_id"] = rev_map[origin["source_revision_id"]]
                    if isinstance(origin.get("source_alternative_ids"), list):
                        origin["source_alternative_ids"] = [
                            alt_map.get(x, x) for x in origin["source_alternative_ids"]
                        ]
                db.execute(
                    "INSERT INTO alternatives(id, project_id, direction_json, status, origin_json, created_at) VALUES(?,?,?,?,?,?)",
                    (
                        alt_map[old_id],
                        new_project_id,
                        json_dump(alt.get("direction") or {}),
                        str(alt.get("status") or "ready"),
                        json_dump(origin) if origin is not None else None,
                        str(alt.get("created_at") or stamp),
                    ),
                )
            inserted_ops: set[str] = set()
            for op in operations_in:
                old_op_id = str(op["id"])
                new_op_id = op_map[old_op_id]
                inserted_ops.add(new_op_id)
                res = op.get("result")
                if isinstance(res, dict):
                    res = dict(res)
                    if res.get("revision_id") in rev_map:
                        res["revision_id"] = rev_map[res["revision_id"]]
                    if res.get("alternative_id") in alt_map:
                        res["alternative_id"] = alt_map[res["alternative_id"]]
                db.execute(
                    """
                    INSERT INTO operations(
                        id, idempotency_key, fingerprint, project_id, alternative_id,
                        kind, status, stage, request_json, result_json, error, model, provider_url,
                        created_at, updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        new_op_id,
                        f"import:{new_project_id}:{new_op_id}",
                        hashlib.sha256(new_op_id.encode()).hexdigest(),
                        new_project_id,
                        alt_map.get(str(op["alternative_id"])) if op.get("alternative_id") else None,
                        str(op.get("kind") or "prototype"),
                        str(op.get("status") or "succeeded"),
                        None,
                        json_dump(prepared_requests[old_op_id]),
                        json_dump(res) if res is not None else None,
                        op.get("error"),
                        op.get("model"),
                        None,
                        str(op.get("created_at") or stamp),
                        str(op.get("updated_at") or stamp),
                    ),
                )
            # Ensure every revision has its referenced operation row
            for rev in prepared_revisions:
                if rev["operation_id"] not in inserted_ops:
                    inserted_ops.add(rev["operation_id"])
                    db.execute(
                        """
                        INSERT INTO operations(
                            id, idempotency_key, fingerprint, project_id, alternative_id,
                            kind, status, stage, request_json, result_json, error, model, provider_url,
                            created_at, updated_at
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            rev["operation_id"],
                            f"import:{new_project_id}:{rev['operation_id']}",
                            hashlib.sha256(rev["operation_id"].encode()).hexdigest(),
                            new_project_id,
                            rev["alternative_id"],
                            "prototype" if rev["parent_revision_id"] is None else "refine",
                            "succeeded",
                            None,
                            json_dump({}),
                            json_dump({"revision_id": rev["id"]}),
                            None,
                            rev["model"],
                            None,
                            rev["created_at"],
                            rev["created_at"],
                        ),
                    )
            for row in staged_asset_rows:
                db.execute(
                    "INSERT INTO assets(id,project_id,name,media_type,size,path,sha256,created_at,retired_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    row,
                )
            for old_id, new_id in asset_map.items():
                db.execute(
                    "INSERT OR IGNORE INTO asset_aliases(project_id, alias_id, asset_id) VALUES(?,?,?)",
                    (new_project_id, old_id, new_id),
                )
            for alias_entry in aliases_in:
                old_target = str(alias_entry.get("asset_id") or "")
                alias_id = str(alias_entry.get("alias_id") or "")
                if alias_id and old_target in asset_map:
                    db.execute(
                        "INSERT OR IGNORE INTO asset_aliases(project_id, alias_id, asset_id) VALUES(?,?,?)",
                        (new_project_id, alias_id, asset_map[old_target]),
                    )
            # Insert revisions in topological parent-first order
            remaining = list(prepared_revisions)
            inserted_revs: set[str] = set()
            while remaining:
                progressed = False
                next_remaining = []
                for rev in remaining:
                    if rev["parent_revision_id"] is None or rev["parent_revision_id"] in inserted_revs:
                        db.execute(
                            """
                            INSERT INTO revisions(
                                id, project_id, alternative_id, parent_revision_id, source_html,
                                instruction, model, provider_url, reference_path, reference_type,
                                reference_sha256, assets_json, requirements_json, assumptions_json,
                                checks_json, suggestions_json, suggestions_status, suggestions_error,
                                operation_id, created_at
                            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                            """,
                            (
                                rev["id"],
                                new_project_id,
                                rev["alternative_id"],
                                rev["parent_revision_id"],
                                rev["source_html"],
                                rev["instruction"],
                                rev["model"],
                                None,
                                rev["reference_path"],
                                rev["reference_type"],
                                rev["reference_sha256"],
                                rev["assets_json"],
                                rev["requirements_json"],
                                rev["assumptions_json"],
                                rev["checks_json"],
                                rev["suggestions_json"],
                                rev["suggestions_status"],
                                rev["suggestions_error"],
                                rev["operation_id"],
                                rev["created_at"],
                            ),
                        )
                        inserted_revs.add(rev["id"])
                        progressed = True
                    else:
                        next_remaining.append(rev)
                if not progressed:
                    raise HTTPException(422, "Imported revisions could not be ordered cleanly.")
                remaining = next_remaining

            for c in criteria_in:
                old_alt = str(c.get("alternative_id") or "")
                if old_alt in alt_map:
                    db.execute(
                        "INSERT INTO alternative_criteria(alternative_id, criteria_json, updated_at) VALUES(?,?,?)",
                        (alt_map[old_alt], json_dump(c.get("criteria") or []), str(c.get("updated_at") or stamp)),
                    )
            for new_rv_id, rv, shots_saved in prepared_reviews:
                db.execute(
                    """
                    INSERT INTO reviews(
                        id, revision_id, alternative_id, status, error, model, score, verdict,
                        summary, criteria_json, craft_json, improvements_json, metrics_json,
                        shots_json, adjusted_json, auto_improve_operation_id, created_at, updated_at, error_code
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        new_rv_id,
                        rev_map[str(rv["revision_id"])],
                        alt_map[str(rv["alternative_id"])],
                        str(rv.get("status") or "succeeded"),
                        rv.get("error"),
                        rv.get("model"),
                        rv.get("score"),
                        rv.get("verdict"),
                        rv.get("summary"),
                        json_dump(rv["criteria"]) if rv.get("criteria") is not None else None,
                        json_dump(rv["craft"]) if rv.get("craft") is not None else None,
                        json_dump(rv["improvements"]) if rv.get("improvements") is not None else None,
                        json_dump(rv["metrics"]) if rv.get("metrics") is not None else None,
                        json_dump(shots_saved),
                        json_dump(rv["adjusted"]) if rv.get("adjusted") is not None else None,
                        None,
                        str(rv.get("created_at") or stamp),
                        str(rv.get("updated_at") or stamp),
                        rv.get("error_code"),
                    ),
                )
            for new_sk_id, sk, saved_files in prepared_skills:
                db.execute(
                    """
                    INSERT INTO skills(
                        id, project_id, revision_id, parent_skill_id, operation_id,
                        name, skill_md, files_json, options_json, model, created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        new_sk_id,
                        new_project_id,
                        rev_map[str(sk["revision_id"])],
                        skill_map.get(str(sk["parent_skill_id"])) if sk.get("parent_skill_id") else None,
                        op_map.get(str(sk["operation_id"])) if sk.get("operation_id") else None,
                        str(sk.get("name") or "imported-skill"),
                        str(sk.get("skill_md") or ""),
                        json_dump(saved_files),
                        json_dump(sk.get("options") or {}),
                        sk.get("model"),
                        str(sk.get("created_at") or stamp),
                    ),
                )
            # Persist idempotent receipt operation
            receipt_op_id = str(uuid.uuid4())
            db.execute(
                """
                INSERT INTO operations(
                    id, idempotency_key, fingerprint, project_id, alternative_id,
                    kind, status, stage, request_json, result_json, error, model, provider_url,
                    created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    receipt_op_id,
                    idempotency_key,
                    fingerprint,
                    new_project_id,
                    None,
                    "archive_import",
                    "succeeded",
                    None,
                    json_dump({"upload_sha256": upload_sha, "historical_usage": historical_usage}),
                    json_dump(receipt),
                    None,
                    None,
                    None,
                    stamp,
                    stamp,
                ),
            )
    except Exception:
        for path in staged_files:
            path.unlink(missing_ok=True)
        raise

    return receipt


def register_routes(app: FastAPI) -> None:
    @app.get("/api/projects/{project_id}/archive")
    async def get_project_archive(project_id: str, request: Request):
        data, filename = export_study_archive(request.app.state.data_dir, project_id)
        return Response(
            content=data,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/projects/import", status_code=201)
    async def post_project_import(
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        key = (idempotency_key or str(uuid.uuid4())).strip()
        if not key or len(key) > 120:
            raise HTTPException(422, "Invalid Idempotency-Key header.")
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                declared = int(content_length)
            except ValueError as exc:
                raise HTTPException(400, "Invalid archive size.") from exc
            if declared > MAX_ARCHIVE_UPLOAD_BYTES:
                raise HTTPException(413, "Study archive exceeds the 256 MB limit.")
        chunks = bytearray()
        async for piece in request.stream():
            chunks.extend(piece)
            if len(chunks) > MAX_ARCHIVE_UPLOAD_BYTES:
                raise HTTPException(413, "Study archive exceeds the 256 MB limit.")
        try:
            return import_study_archive(request.app.state.data_dir, bytes(chunks), key)
        except (AttributeError, KeyError, OverflowError, RecursionError, TypeError, ValueError,
                sqlite3.IntegrityError, sqlite3.ProgrammingError):
            raise HTTPException(422, "Archive contains invalid study data.") from None
