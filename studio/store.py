from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def data_path() -> Path:
    configured = os.environ.get("STUDIO_DATA_DIR")
    return Path(configured).expanduser() if configured else Path(__file__).parent.parent / ".studio-data"


def database_path(root: Path) -> Path:
    return root / "studio.sqlite3"


@contextmanager
def connect(root: Path, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
    root.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path(root), timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    if immediate:
        connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_db(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    with connect(root) as db:
        try:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.OperationalError:
            pass
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                brief TEXT NOT NULL,
                reference_intent TEXT NOT NULL,
                reference_path TEXT,
                reference_type TEXT,
                reference_sha256 TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY,
                idempotency_key TEXT NOT NULL UNIQUE,
                fingerprint TEXT NOT NULL,
                project_id TEXT NOT NULL REFERENCES projects(id),
                alternative_id TEXT,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                stage TEXT,
                request_json TEXT NOT NULL,
                result_json TEXT,
                error TEXT,
                model TEXT,
                provider_url TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS operation_project_created
                ON operations(project_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS operation_status
                ON operations(status);
            CREATE TABLE IF NOT EXISTS alternatives (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id),
                direction_json TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS alternative_project_created
                ON alternatives(project_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS revisions (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id),
                alternative_id TEXT NOT NULL REFERENCES alternatives(id),
                parent_revision_id TEXT REFERENCES revisions(id),
                source_html TEXT NOT NULL,
                instruction TEXT NOT NULL,
                model TEXT,
                provider_url TEXT,
                reference_path TEXT,
                reference_type TEXT,
                reference_sha256 TEXT,
                assets_json TEXT NOT NULL DEFAULT '[]',
                requirements_json TEXT NOT NULL DEFAULT '[]',
                assumptions_json TEXT NOT NULL DEFAULT '[]',
                checks_json TEXT NOT NULL DEFAULT '{}',
                operation_id TEXT NOT NULL UNIQUE REFERENCES operations(id),
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS revision_alternative_created
                ON revisions(alternative_id, created_at DESC);
            CREATE UNIQUE INDEX IF NOT EXISTS one_root_revision_per_alternative
                ON revisions(alternative_id) WHERE parent_revision_id IS NULL;
            CREATE TABLE IF NOT EXISTS assets (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id),
                name TEXT NOT NULL,
                media_type TEXT NOT NULL,
                size INTEGER NOT NULL,
                path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS asset_project_created
                ON assets(project_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS skills (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id),
                revision_id TEXT NOT NULL REFERENCES revisions(id),
                parent_skill_id TEXT REFERENCES skills(id),
                operation_id TEXT REFERENCES operations(id),
                name TEXT NOT NULL,
                skill_md TEXT NOT NULL,
                files_json TEXT NOT NULL,
                options_json TEXT NOT NULL,
                model TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS skill_revision_created
                ON skills(revision_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS reviews (
                id TEXT PRIMARY KEY,
                revision_id TEXT NOT NULL REFERENCES revisions(id),
                alternative_id TEXT NOT NULL,
                status TEXT NOT NULL,
                error TEXT,
                model TEXT,
                score REAL,
                verdict TEXT,
                summary TEXT,
                criteria_json TEXT,
                craft_json TEXT,
                improvements_json TEXT,
                metrics_json TEXT,
                shots_json TEXT,
                adjusted_json TEXT,
                auto_improve_operation_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS review_revision_created
                ON reviews(revision_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS alternative_criteria (
                alternative_id TEXT PRIMARY KEY,
                criteria_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS provider_profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                provider_url TEXT NOT NULL,
                model TEXT NOT NULL,
                api_key TEXT NOT NULL DEFAULT '',
                vision_supported INTEGER NOT NULL CHECK (vision_supported IN (0, 1)),
                code_max_tokens INTEGER NOT NULL CHECK (code_max_tokens BETWEEN 2000 AND 128000),
                reasoning_effort TEXT NOT NULL CHECK (reasoning_effort IN ('', 'none', 'low', 'medium', 'high', 'max')),
                request_timeout INTEGER NOT NULL CHECK (request_timeout BETWEEN 30 AND 3600),
                input_usd_micros_per_million INTEGER CHECK (input_usd_micros_per_million >= 0),
                output_usd_micros_per_million INTEGER CHECK (output_usd_micros_per_million >= 0),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK ((input_usd_micros_per_million IS NULL) = (output_usd_micros_per_million IS NULL))
            );
            CREATE TABLE IF NOT EXISTS provider_roles (
                role TEXT PRIMARY KEY CHECK (role IN ('main', 'review', 'auxiliary')),
                profile_id TEXT NOT NULL REFERENCES provider_profiles(id) ON DELETE RESTRICT
            );
            CREATE TABLE IF NOT EXISTS study_budgets (
                project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
                limit_usd_micros INTEGER NOT NULL CHECK (limit_usd_micros >= 0)
            );
            CREATE TABLE IF NOT EXISTS provider_attempts (
                id TEXT PRIMARY KEY,
                call_id TEXT NOT NULL,
                attempt_no INTEGER NOT NULL CHECK (attempt_no > 0),
                project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
                operation_id TEXT REFERENCES operations(id) ON DELETE SET NULL,
                revision_id TEXT REFERENCES revisions(id) ON DELETE SET NULL,
                review_id TEXT REFERENCES reviews(id) ON DELETE SET NULL,
                purpose TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('main', 'review', 'auxiliary')),
                profile_id TEXT,
                profile_name TEXT,
                model TEXT NOT NULL,
                reported_model TEXT,
                status TEXT NOT NULL CHECK (status IN ('reserved', 'reported', 'unknown', 'rejected')),
                prompt_tokens INTEGER CHECK (prompt_tokens >= 0),
                completion_tokens INTEGER CHECK (completion_tokens >= 0),
                reasoning_tokens INTEGER CHECK (reasoning_tokens >= 0),
                input_usd_micros_per_million INTEGER,
                output_usd_micros_per_million INTEGER,
                reserved_usd_micros INTEGER CHECK (reserved_usd_micros >= 0),
                estimated_usd_micros INTEGER CHECK (estimated_usd_micros >= 0),
                created_at TEXT NOT NULL,
                finished_at TEXT,
                UNIQUE(call_id, attempt_no)
            );
            CREATE INDEX IF NOT EXISTS attempt_day ON provider_attempts(created_at);
            CREATE INDEX IF NOT EXISTS attempt_study ON provider_attempts(project_id, created_at);
            CREATE INDEX IF NOT EXISTS attempt_revision ON provider_attempts(revision_id, created_at);
            CREATE INDEX IF NOT EXISTS attempt_operation ON provider_attempts(operation_id);
            CREATE INDEX IF NOT EXISTS attempt_review ON provider_attempts(review_id);
            CREATE TABLE IF NOT EXISTS revision_snapshots (
                revision_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
                preset TEXT NOT NULL CHECK (preset IN ('desktop', 'mobile', 'card')),
                fingerprint TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('pending', 'ready', 'failed')),
                path TEXT,
                sha256 TEXT,
                width INTEGER,
                height INTEGER,
                error TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (revision_id, preset)
            );
            CREATE TABLE IF NOT EXISTS asset_aliases (
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                alias_id TEXT NOT NULL,
                asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
                PRIMARY KEY (project_id, alias_id)
            );
            CREATE TABLE IF NOT EXISTS skill_verifications (
                id TEXT PRIMARY KEY,
                skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'passed', 'failed', 'error')),
                brief TEXT NOT NULL,
                source_html TEXT,
                checks_json TEXT,
                review_json TEXT,
                summary TEXT,
                error TEXT,
                model TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS skill_verification_skill_created
                ON skill_verifications(skill_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS revision_shares (
                id TEXT PRIMARY KEY,
                revision_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                token TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL CHECK (kind IN ('local', 'herenow')),
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                slug TEXT,
                version_id TEXT,
                claim_token TEXT,
                auth_mode TEXT NOT NULL DEFAULT 'local',
                expires_at TEXT,
                created_at TEXT NOT NULL,
                revoked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS share_revision_created
                ON revision_shares(revision_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS model_compat (
                provider_url TEXT NOT NULL,
                model TEXT NOT NULL,
                drop_json_schema INTEGER NOT NULL DEFAULT 0,
                reasoning_effort_override TEXT NOT NULL DEFAULT '',
                reasoning_wire_style TEXT NOT NULL DEFAULT '',
                max_tokens_cap INTEGER,
                reasoning_cap_tokens INTEGER,
                last_reason TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (provider_url, model)
            );
            """
        )
        operation_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(operations)").fetchall()
        }
        if "provider_url" not in operation_columns:
            db.execute("ALTER TABLE operations ADD COLUMN provider_url TEXT")
        if "stage" not in operation_columns:
            db.execute("ALTER TABLE operations ADD COLUMN stage TEXT")
        if "partial_output" not in operation_columns:
            db.execute("ALTER TABLE operations ADD COLUMN partial_output TEXT")
        asset_columns = {row["name"] for row in db.execute("PRAGMA table_info(assets)").fetchall()}
        if "retired_at" not in asset_columns:
            db.execute("ALTER TABLE assets ADD COLUMN retired_at TEXT")
        db.execute(
            "CREATE INDEX IF NOT EXISTS asset_active_project ON assets(project_id) WHERE retired_at IS NULL"
        )
        alternative_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(alternatives)").fetchall()
        }
        if "origin_json" not in alternative_columns:
            db.execute("ALTER TABLE alternatives ADD COLUMN origin_json TEXT")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(revisions)").fetchall()}
        for name in (
            "provider_url", "reference_path", "reference_type", "reference_sha256",
            "suggestions_json", "suggestions_status", "suggestions_error",
        ):
            if name not in columns:
                db.execute("ALTER TABLE revisions ADD COLUMN " + name + " TEXT")
        for name, declaration in (
            ("assets_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("requirements_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("assumptions_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("checks_json", "TEXT NOT NULL DEFAULT '{}'"),
        ):
            if name not in columns:
                db.execute("ALTER TABLE revisions ADD COLUMN " + name + " " + declaration)
        review_columns = {row["name"] for row in db.execute("PRAGMA table_info(reviews)")}
        if "error_code" not in review_columns:
            db.execute("ALTER TABLE reviews ADD COLUMN error_code TEXT")


def mark_unfinished_interrupted(root: Path) -> int:
    stamp = now()
    with connect(root, immediate=True) as db:
        cursor = db.execute(
            """
            UPDATE operations
            SET status = 'interrupted',
                error = 'The server restarted before this operation finished.',
                updated_at = ?
            WHERE status IN ('queued', 'running')
            """,
            (stamp,),
        )
        db.execute(
            """
            UPDATE alternatives
            SET status = 'interrupted'
            WHERE status = 'generating'
            """
        )
        db.execute(
            """
            UPDATE revisions
            SET suggestions_status = 'failed',
                suggestions_error = 'The server restarted before the suggestions finished.'
            WHERE suggestions_status = 'pending'
            """
        )
        db.execute(
            """
            UPDATE reviews
            SET status = 'failed',
                error = 'The studio restarted before the review finished.',
                updated_at = ?
            WHERE status IN ('pending', 'running')
            """,
            (stamp,),
        )
        db.execute(
            """
            UPDATE provider_attempts
            SET status = 'unknown',
                finished_at = ?
            WHERE status = 'reserved'
            """,
            (stamp,),
        )
        db.execute(
            """
            UPDATE revision_snapshots
            SET status = 'failed',
                error = 'The studio restarted before this snapshot finished.',
                updated_at = ?
            WHERE status = 'pending'
            """,
            (stamp,),
        )
        db.execute(
            """
            UPDATE skill_verifications
            SET status = 'error',
                error = 'The studio restarted before this skill verification finished.',
                updated_at = ?
            WHERE status IN ('pending', 'running')
            """,
            (stamp,),
        )
        return cursor.rowcount


def as_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def json_load(value: str | None) -> Any:
    return json.loads(value) if value else None

