"""Named provider credentials and role resolution."""
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .provider import ProviderSettings, normalize_provider_url, settings, validate_settings
from .store import connect, now

Role = Literal["main", "review", "auxiliary"]
ROLES = ("main", "review", "auxiliary")
Rate = Annotated[int, Field(strict=True, ge=0, le=1_000_000_000_000)]


@dataclass(frozen=True)
class ResolvedProfile:
    settings: ProviderSettings
    profile_id: str | None
    profile_name: str | None
    role: Role
    input_usd_micros_per_million: int | None
    output_usd_micros_per_million: int | None


def resolve_role(root: Path, role: Role) -> ResolvedProfile:
    if role not in ROLES:
        raise ValueError("Unknown provider role.")
    legacy = settings(root)
    with connect(root) as db:
        row = db.execute(
            """SELECT p.* FROM provider_roles r JOIN provider_profiles p ON p.id=r.profile_id
               WHERE r.role IN (?, 'main') ORDER BY (r.role=?) DESC LIMIT 1""",
            (role, role),
        ).fetchone()
    if row is None:
        config = replace(legacy, model=legacy.review_model, review_model="") if (
            role == "review" and legacy.review_model
        ) else legacy
        return ResolvedProfile(config, None, None, role, None, None)
    config = replace(
        legacy, provider_url=row["provider_url"], model=row["model"], api_key=row["api_key"],
        vision_supported=bool(row["vision_supported"]), code_max_tokens=row["code_max_tokens"],
        reasoning_effort=row["reasoning_effort"], request_timeout=row["request_timeout"],
        review_model="",
    )
    return ResolvedProfile(
        config, row["id"], row["name"], role,
        row["input_usd_micros_per_million"], row["output_usd_micros_per_million"],
    )


def suggest_pricing(provider_url: str, model: str) -> tuple[int, int] | None:
    """Return indicative USD micros per million tokens. Never use hints for admission."""
    try:
        url = urlsplit(provider_url)
        host = url.hostname
    except ValueError:
        return None
    if url.scheme not in {"http", "https"}:
        return None
    if host in {"localhost", "127.0.0.1", "::1"}:
        return (0, 0)
    if host == "api.openai.com":
        # https://developers.openai.com/api/docs/pricing (standard text rates).
        return {
            "gpt-4.1": (2_000_000, 8_000_000),
            "gpt-4.1-mini": (400_000, 1_600_000),
            "gpt-4.1-nano": (100_000, 400_000),
        }.get(model)
    return None


class ClosedInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Pricing(ClosedInput):
    input_usd_micros_per_million: Rate
    output_usd_micros_per_million: Rate


class ProfilePatch(ClosedInput):
    name: str | None = Field(default=None, max_length=80)
    provider_url: str | None = Field(default=None, max_length=2048)
    model: str | None = Field(default=None, max_length=200)
    api_key: SecretStr | None = None
    vision_supported: Annotated[bool, Field(strict=True)] | None = None
    code_max_tokens: Annotated[int, Field(strict=True)] | None = None
    reasoning_effort: str | None = None
    request_timeout: Annotated[int, Field(strict=True)] | None = None
    pricing: Pricing | None = None


class ProfileCreate(ProfilePatch):
    name: str = Field(max_length=80)
    provider_url: str = Field(max_length=2048)
    model: str = Field(max_length=200)
    vision_supported: Annotated[bool, Field(strict=True)]
    code_max_tokens: Annotated[int, Field(strict=True)] = 12000
    reasoning_effort: str = ""
    request_timeout: Annotated[int, Field(strict=True)] = 180


class RoleAssignments(ClosedInput):
    main: str | None
    review: str | None
    auxiliary: str | None


PROFILE_FIELDS = (
    "name", "provider_url", "model", "api_key", "vision_supported", "code_max_tokens",
    "reasoning_effort", "request_timeout", "input_usd_micros_per_million",
    "output_usd_micros_per_million",
)
RATE_FIELDS = PROFILE_FIELDS[-2:]


def _profile_values(body: ProfilePatch, existing=None) -> dict:
    values = {key: existing[key] for key in PROFILE_FIELDS} if existing else {
        "api_key": "", **dict.fromkeys(RATE_FIELDS),
    }
    for field in PROFILE_FIELDS[:-2]:
        if existing and field not in body.model_fields_set:
            continue
        if field == "api_key":
            if body.api_key is None:
                values[field] = ""
                continue
            key = body.api_key.get_secret_value()
            if not key.strip():
                raise HTTPException(422, "Omit the API key to keep it, or send null to clear it.")
            values[field] = key
        else:
            value = getattr(body, field)
            if value is None:
                raise HTTPException(422, "Profile fields other than api_key and pricing cannot be null.")
            values[field] = value.strip() if isinstance(value, str) else value
    if "pricing" in body.model_fields_set:
        values.update(body.pricing.model_dump() if body.pricing else dict.fromkeys(RATE_FIELDS))
    values["provider_url"] = normalize_provider_url(values["provider_url"])
    if not values["name"]:
        raise HTTPException(422, "Enter a profile name.")
    try:
        validate_settings(
            values["provider_url"], values["model"], values["api_key"],
            bool(values["vision_supported"]), values["code_max_tokens"],
            values["reasoning_effort"], request_timeout=values["request_timeout"],
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return values


def _public(row) -> dict:
    public = {key: row[key] for key in (
        "id", "name", "provider_url", "model", "code_max_tokens", "reasoning_effort",
        "request_timeout", "created_at", "updated_at",
    )}
    public["vision_supported"] = bool(row["vision_supported"])
    public["has_api_key"] = bool(row["api_key"])
    public["pricing"] = (
        {key: row[key] for key in RATE_FIELDS} if row[RATE_FIELDS[0]] is not None else None
    )
    return public


def _check_name(db, name: str, profile_id: str) -> None:
    if db.execute(
        "SELECT 1 FROM provider_profiles WHERE name=? AND id<>?", (name, profile_id),
    ).fetchone():
        raise HTTPException(409, "A provider profile already uses that name.")


def register_routes(app: FastAPI) -> None:
    # Parse profile bodies explicitly so validation errors cannot echo submitted credentials.
    async def read_body(request: Request, schema):
        try:
            return schema.model_validate(await request.json())
        except ValueError:
            raise HTTPException(422, "Invalid provider profile settings.") from None

    @app.get("/api/provider-profiles")
    def list_profiles(request: Request):
        with connect(request.app.state.data_dir) as db:
            db.execute("BEGIN")
            profiles = db.execute("SELECT * FROM provider_profiles ORDER BY name").fetchall()
            roles = dict.fromkeys(ROLES)
            roles.update(dict(db.execute("SELECT role, profile_id FROM provider_roles").fetchall()))
        return {"profiles": [_public(row) for row in profiles], "roles": roles}

    @app.post("/api/provider-profiles", status_code=201)
    async def create_profile(request: Request):
        values = _profile_values(await read_body(request, ProfileCreate))
        profile_id, stamp = str(uuid4()), now()
        with connect(request.app.state.data_dir, immediate=True) as db:
            _check_name(db, values["name"], profile_id)
            columns = ", ".join(PROFILE_FIELDS)
            placeholders = ", ".join("?" for _ in PROFILE_FIELDS)
            row = db.execute(
                f"""INSERT INTO provider_profiles (id, created_at, updated_at, {columns})
                    VALUES (?, ?, ?, {placeholders}) RETURNING *""",
                (profile_id, stamp, stamp, *(values[key] for key in PROFILE_FIELDS)),
            ).fetchone()
        return _public(row)

    @app.patch("/api/provider-profiles/{profile_id}")
    async def patch_profile(profile_id: str, request: Request):
        body = await read_body(request, ProfilePatch)
        if not body.model_fields_set:
            raise HTTPException(422, "Send at least one profile field to update.")
        with connect(request.app.state.data_dir, immediate=True) as db:
            existing = db.execute(
                "SELECT * FROM provider_profiles WHERE id=?", (profile_id,),
            ).fetchone()
            if existing is None:
                raise HTTPException(404, "Provider profile not found.")
            values = _profile_values(body, existing)
            _check_name(db, values["name"], profile_id)
            assignments = ", ".join(f"{key}=?" for key in PROFILE_FIELDS)
            row = db.execute(
                f"UPDATE provider_profiles SET updated_at=?, {assignments} WHERE id=? RETURNING *",
                (now(), *(values[key] for key in PROFILE_FIELDS), profile_id),
            ).fetchone()
        return _public(row)

    @app.delete("/api/provider-profiles/{profile_id}", status_code=204)
    def delete_profile(profile_id: str, request: Request):
        with connect(request.app.state.data_dir, immediate=True) as db:
            if db.execute(
                "SELECT 1 FROM provider_roles WHERE profile_id=?", (profile_id,),
            ).fetchone():
                raise HTTPException(409, "Unassign the provider profile before deleting it.")
            if not db.execute("DELETE FROM provider_profiles WHERE id=?", (profile_id,)).rowcount:
                raise HTTPException(404, "Provider profile not found.")
        return Response(status_code=204)

    @app.put("/api/provider-roles")
    async def assign_roles(request: Request):
        roles = (await read_body(request, RoleAssignments)).model_dump()
        assigned = [(role, value) for role, value in roles.items() if value is not None]
        with connect(request.app.state.data_dir, immediate=True) as db:
            for _, profile_id in assigned:
                if not db.execute(
                    "SELECT 1 FROM provider_profiles WHERE id=?", (profile_id,),
                ).fetchone():
                    raise HTTPException(404, "Provider profile not found.")
            db.execute("DELETE FROM provider_roles")
            db.executemany("INSERT INTO provider_roles (role, profile_id) VALUES (?, ?)", assigned)
        return {"roles": roles}
