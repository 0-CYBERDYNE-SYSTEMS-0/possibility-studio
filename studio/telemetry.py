"""Provider-attempt ledger and transactional USD spend admission."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import Connection
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .profiles import ResolvedProfile
from .store import connect, now

MICROS_PER_USD = 1_000_000
MAX_SQLITE_INTEGER = 2**63 - 1
DAILY_LIMIT_KEY = "daily_limit_usd_micros"
MAX_GROUPS = 200

Group = Literal["purpose", "model", "operation", "revision", "review", "day"]
GROUP_COLUMNS = {
    "purpose": "a.purpose", "model": "a.model", "operation": "a.operation_id",
    "revision": "a.revision_id", "review": "a.review_id", "day": "substr(a.created_at, 1, 10)",
}


class BudgetExceededError(Exception):
    def __init__(
        self, code: str, scope: str, limit_usd_micros: int, available_usd_micros: int, detail: str,
    ):
        super().__init__(detail)
        self.code = code
        self.scope = scope
        self.limit_usd_micros = limit_usd_micros
        self.available_usd_micros = available_usd_micros
        self.detail = detail

    def as_payload(self) -> dict:
        return {
            "code": self.code, "scope": self.scope, "limit_usd_micros": self.limit_usd_micros,
            "available_usd_micros": self.available_usd_micros, "detail": self.detail,
        }


def _nonnegative(value) -> int | None:
    return value if type(value) is int and 0 <= value <= MAX_SQLITE_INTEGER else None


def parse_usage_payload(usage_obj) -> dict[str, int | None]:
    usage = usage_obj if isinstance(usage_obj, dict) else {}
    details = usage.get("completion_tokens_details")
    reasoning = _nonnegative(
        details.get("reasoning_tokens") if isinstance(details, dict) else usage.get("reasoning_tokens")
    )
    completion = _nonnegative(usage.get("completion_tokens"))
    if reasoning is not None and completion is not None and reasoning > completion:
        reasoning = None
    return {
        "prompt_tokens": _nonnegative(usage.get("prompt_tokens")),
        "completion_tokens": completion,
        "reasoning_tokens": reasoning,
    }


def estimate_cost_usd_micros(
    prompt_tokens: int | None, completion_tokens: int | None,
    input_usd_micros_per_million: int | None, output_usd_micros_per_million: int | None,
) -> int | None:
    rates = (input_usd_micros_per_million, output_usd_micros_per_million)
    if any(_nonnegative(rate) is None for rate in rates):
        return None
    parts = []
    for tokens, rate in zip((prompt_tokens, completion_tokens), rates):
        count = _nonnegative(tokens)
        if rate and count is None:
            return None
        parts.append((count or 0) * rate)
    return _nonnegative((sum(parts) + MICROS_PER_USD - 1) // MICROS_PER_USD)


def _day_range(day: date) -> tuple[str, str]:
    return tuple(
        datetime.combine(value, datetime.min.time(), timezone.utc).isoformat(timespec="microseconds")
        for value in (day, day + timedelta(days=1))
    )


def _check_exists(db, table: Literal["projects", "revisions"], identifier: str) -> None:
    if not db.execute(f"SELECT 1 FROM {table} WHERE id=?", (identifier,)).fetchone():
        raise HTTPException(404, "Project not found." if table == "projects" else "Revision not found.")


def _limit(db, project_id: str | None) -> int | None:
    row = (
        db.execute("SELECT value FROM settings WHERE key=?", (DAILY_LIMIT_KEY,)).fetchone()
        if project_id is None else
        db.execute(
            "SELECT limit_usd_micros FROM study_budgets WHERE project_id=?", (project_id,),
        ).fetchone()
    )
    return int(row[0]) if row else None


_USED = "a.status='reported' AND a.estimated_usd_micros IS NOT NULL"
_HELD = f"a.status<>'rejected' AND NOT ({_USED})"


def _budget(db, project_id: str | None, stamp: str) -> dict:
    limit = _limit(db, project_id)
    if project_id is None:
        start, resets_at = _day_range(datetime.fromisoformat(stamp).date())
        where, args = "a.created_at>=? AND a.created_at<?", (start, resets_at)
    else:
        where, args = "a.project_id=?", (project_id,)
        resets_at = None
    spent, held, unbounded = db.execute(
        f"""SELECT COALESCE(SUM(CASE WHEN {_USED} THEN a.estimated_usd_micros END), 0),
                   COALESCE(SUM(CASE WHEN {_HELD} THEN a.reserved_usd_micros END), 0),
                   COUNT(CASE WHEN {_HELD} AND a.reserved_usd_micros IS NULL THEN 1 END)
            FROM provider_attempts a WHERE {where}""",
        args,
    ).fetchone()
    return {
        "limit_usd_micros": limit, "used_usd_micros": spent, "reserved_usd_micros": held,
        "available_usd_micros": None if limit is None else max(0, limit - spent - held),
        "unbounded_attempts": unbounded, "resets_at": resets_at,
    }


def _enforce_budget(scope: str, budget: dict, estimate: int | None, *, setting=False) -> None:
    limit = budget["limit_usd_micros"]
    if limit is None:
        return
    available = budget["available_usd_micros"]
    if estimate is None or budget["unbounded_attempts"]:
        raise BudgetExceededError(
            "budget_unpriced", scope, limit, available,
            "A reliable price and token bound are required for this budget.",
        )
    if not setting and (available == 0 or estimate > available):
        raise BudgetExceededError(
            "budget_exceeded", scope, limit, available, "The provider request exceeds the spend budget.",
        )


def reserve_attempt(
    root: Path, profile: ResolvedProfile, *, call_id: str, attempt_no: int,
    purpose: str, prompt_token_bound: int | None = None, completion_token_bound: int | None = None,
    project_id: str | None = None, operation_id: str | None = None, revision_id: str | None = None,
    review_id: str | None = None,
) -> str:
    """Admit one outbound request. Token bounds must cover all billable units for this attempt."""
    input_rate, output_rate = profile.input_usd_micros_per_million, profile.output_usd_micros_per_million
    reserve = estimate_cost_usd_micros(prompt_token_bound, completion_token_bound, input_rate, output_rate)
    attempt_id = str(uuid4())
    with connect(root, immediate=True) as db:
        # Resolve study ownership from existing workflow records so callers cannot accidentally bypass caps.
        if review_id is not None:
            review = db.execute("SELECT revision_id FROM reviews WHERE id=?", (review_id,)).fetchone()
            if review is None or (revision_id is not None and review[0] != revision_id):
                raise ValueError("Attempt review and revision must match.")
            revision_id = review[0]
        for table, identifier in (("operations", operation_id), ("revisions", revision_id)):
            if identifier is None:
                continue
            owner = db.execute(f"SELECT project_id FROM {table} WHERE id=?", (identifier,)).fetchone()
            if owner is None or (project_id is not None and owner[0] != project_id):
                raise ValueError("Attempt records must belong to the same study.")
            project_id = owner[0]
        stamp = now()
        if _limit(db, None) is not None:
            _enforce_budget("daily", _budget(db, None, stamp), reserve)
        if project_id is not None and _limit(db, project_id) is not None:
            _enforce_budget("study", _budget(db, project_id, stamp), reserve)
        db.execute(
            """INSERT INTO provider_attempts (
                   id, call_id, attempt_no, project_id, operation_id, revision_id, review_id,
                   purpose, role, profile_id, profile_name, model, status,
                   input_usd_micros_per_million, output_usd_micros_per_million,
                   reserved_usd_micros, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?, ?)""",
            (attempt_id, call_id, attempt_no, project_id, operation_id, revision_id, review_id,
             purpose, profile.role, profile.profile_id, profile.profile_name, profile.settings.model,
             input_rate, output_rate, reserve, stamp),
        )
    return attempt_id


def complete_attempt(root: Path, attempt_id: str, usage_obj, *, reported_model: str | None = None) -> None:
    usage = parse_usage_payload(usage_obj)
    with connect(root, immediate=True) as db:
        row = db.execute(
            """SELECT input_usd_micros_per_million, output_usd_micros_per_million
               FROM provider_attempts WHERE id=? AND status IN ('reserved', 'unknown')""",
            (attempt_id,),
        ).fetchone()
        if row is None:
            return
        prompt, completion = usage["prompt_tokens"], usage["completion_tokens"]
        has_totals = prompt is not None and completion is not None
        if isinstance(reported_model, str):
            reported_model = reported_model.strip()[:200] or None
        else:
            reported_model = None
        db.execute(
            """UPDATE provider_attempts SET status=?, prompt_tokens=?, completion_tokens=?,
                   reasoning_tokens=?, estimated_usd_micros=?, finished_at=?, reported_model=?
               WHERE id=?""",
            ("reported" if has_totals else "unknown", prompt, completion, usage["reasoning_tokens"],
             estimate_cost_usd_micros(prompt, completion, *row), now(), reported_model, attempt_id),
        )


def mark_attempt_unknown(root: Path, attempt_id: str) -> None:
    with connect(root, immediate=True) as db:
        db.execute(
            "UPDATE provider_attempts SET status='unknown', finished_at=? WHERE id=? AND status='reserved'",
            (now(), attempt_id),
        )


def release_attempt(root: Path, attempt_id: str) -> None:
    """Release the hold on a confirmed pre-generation rejection."""
    with connect(root, immediate=True) as db:
        db.execute(
            """UPDATE provider_attempts SET status='rejected', reserved_usd_micros=NULL, finished_at=?
               WHERE id=? AND status='reserved'""",
            (now(), attempt_id),
        )


def bind_operation_attempts_to_revision(db: Connection, operation_id: str, revision_id: str) -> None:
    """Run in the same transaction that publishes the revision."""
    if not db.execute(
        "SELECT 1 FROM revisions WHERE id=? AND operation_id=?", (revision_id, operation_id),
    ).fetchone():
        raise ValueError("Revision must be published by this operation.")
    db.execute(
        "UPDATE provider_attempts SET revision_id=? WHERE operation_id=? AND revision_id IS NULL",
        (revision_id, operation_id),
    )


def _get_budget(root: Path, project_id: str | None) -> dict:
    with connect(root) as db:
        db.execute("BEGIN")
        if project_id is not None:
            _check_exists(db, "projects", project_id)
        return _budget(db, project_id, now())


def _set_budget(root: Path, project_id: str | None, limit_usd_micros: int | None) -> dict:
    if limit_usd_micros is not None and _nonnegative(limit_usd_micros) is None:
        raise ValueError("Budget must be a nonnegative integer or null.")
    with connect(root, immediate=True) as db:
        if project_id is not None:
            _check_exists(db, "projects", project_id)
            db.execute("DELETE FROM study_budgets WHERE project_id=?", (project_id,))
            if limit_usd_micros is not None:
                db.execute("INSERT INTO study_budgets VALUES (?, ?)", (project_id, limit_usd_micros))
        else:
            db.execute("DELETE FROM settings WHERE key=?", (DAILY_LIMIT_KEY,))
            if limit_usd_micros is not None:
                db.execute("INSERT INTO settings VALUES (?, ?)", (DAILY_LIMIT_KEY, str(limit_usd_micros)))
        budget = _budget(db, project_id, now())
        _enforce_budget("daily" if project_id is None else "study", budget, 0, setting=True)
        return budget


def get_daily_budget(root: Path) -> dict:
    return _get_budget(root, None)


def set_daily_budget(root: Path, limit_usd_micros: int | None) -> dict:
    return _set_budget(root, None, limit_usd_micros)


def get_study_budget(root: Path, project_id: str) -> dict:
    return _get_budget(root, project_id)


def set_study_budget(root: Path, project_id: str, limit_usd_micros: int | None) -> dict:
    return _set_budget(root, project_id, limit_usd_micros)


_USAGE_COLUMNS = f"""
    COUNT(*) AS attempts,
    COUNT(CASE WHEN a.status='reported' THEN 1 END) AS reported_attempts,
    COUNT(CASE WHEN a.status IN ('reserved', 'unknown') THEN 1 END) AS unknown_attempts,
    SUM(a.prompt_tokens) AS prompt_tokens,
    SUM(a.completion_tokens) AS completion_tokens,
    SUM(a.reasoning_tokens) AS reasoning_tokens,
    SUM(CASE WHEN {_USED} THEN a.estimated_usd_micros END) AS estimated_usd_micros,
    COALESCE(SUM(CASE WHEN {_HELD} THEN a.reserved_usd_micros END), 0) AS reserved_usd_micros,
    COUNT(CASE WHEN a.status<>'rejected' AND a.input_usd_micros_per_million IS NULL THEN 1 END) AS unpriced_attempts
"""


def summarize_usage(
    root: Path, *, project_id: str | None = None, revision_id: str | None = None,
    operation_id: str | None = None, review_id: str | None = None, day: date | None = None,
    group_by: Group = "purpose",
) -> dict:
    group = GROUP_COLUMNS[group_by]
    filters, values = [], []
    for column, value in (
        ("project_id", project_id), ("revision_id", revision_id),
        ("operation_id", operation_id), ("review_id", review_id),
    ):
        if value is not None:
            filters.append(f"a.{column}=?")
            values.append(value)
    if day is not None:
        filters.append("a.created_at>=? AND a.created_at<?")
        values.extend(_day_range(day))
    where = "WHERE " + " AND ".join(filters) if filters else ""
    with connect(root) as db:
        db.execute("BEGIN")
        if project_id is not None:
            _check_exists(db, "projects", project_id)
        if revision_id is not None:
            _check_exists(db, "revisions", revision_id)
        total = db.execute(
            f"SELECT {_USAGE_COLUMNS} FROM provider_attempts a {where}", values,
        ).fetchone()
        rows = db.execute(
            f"""SELECT {group} AS key, {_USAGE_COLUMNS} FROM provider_attempts a {where}
                GROUP BY {group} ORDER BY attempts DESC, key LIMIT ?""",
            (*values, MAX_GROUPS + 1),
        ).fetchall()
    return {
        "currency": "USD", "total": dict(total), "truncated": len(rows) > MAX_GROUPS,
        "groups": [
            {"key": row["key"], "usage": {key: row[key] for key in total.keys()}}
            for row in rows[:MAX_GROUPS]
        ],
    }


class BudgetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit_usd_micros: Annotated[int, Field(strict=True, ge=0, le=MAX_SQLITE_INTEGER)] | None


def register_routes(app: FastAPI) -> None:
    @app.get("/api/usage")
    def usage(
        request: Request, project_id: str | None = None, revision_id: str | None = None,
        day: date | None = None, group_by: Group = "purpose",
    ):
        if day == date.max:
            raise HTTPException(422, "Usage day is out of range.")
        return summarize_usage(
            request.app.state.data_dir, project_id=project_id, revision_id=revision_id,
            day=day, group_by=group_by,
        )

    @app.get("/api/budget")
    def daily_budget(request: Request):
        return get_daily_budget(request.app.state.data_dir)

    @app.put("/api/budget")
    def update_daily_budget(body: BudgetInput, request: Request):
        try:
            return set_daily_budget(request.app.state.data_dir, body.limit_usd_micros)
        except BudgetExceededError as exc:
            return JSONResponse(exc.as_payload(), status_code=409)

    @app.get("/api/projects/{project_id}/budget")
    def study_budget(project_id: str, request: Request):
        return get_study_budget(request.app.state.data_dir, project_id)

    @app.put("/api/projects/{project_id}/budget")
    def update_study_budget(project_id: str, body: BudgetInput, request: Request):
        try:
            return set_study_budget(request.app.state.data_dir, project_id, body.limit_usd_micros)
        except BudgetExceededError as exc:
            return JSONResponse(exc.as_payload(), status_code=409)
