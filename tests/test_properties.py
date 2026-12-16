"""Property-based fuzzing tests (Hypothesis) encoding past bug classes as permanent invariants."""
from __future__ import annotations

import json
import re
import string
import tempfile
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from hypothesis import assume, given, settings as h_settings, strategies as st

from studio import app as _studio_app  # noqa: F401
from studio import assets as assets_mod
from studio import model_meta, provider, skills, theme, tweaks
from studio.artifact import validate_html
from studio.formatter import format_html
from studio.store import connect, init_db, now

SAFE_TEXT = st.text(
    alphabet=string.ascii_letters + string.digits + " -.,!?():",
    min_size=1,
    max_size=48,
).filter(lambda s: s.strip() and not re.search(r"(?i)\b(?:fetch|location)\b", s))

HEX_COLOR = st.builds(
    lambda r, g, b: f"#{r:02x}{g:02x}{b:02x}",
    st.integers(0, 255),
    st.integers(0, 255),
    st.integers(0, 255),
)


# 1. Formatter invariant: valid HTML stays valid, <pre> & data: URLs stay intact, idempotent
@h_settings(max_examples=35, deadline=None)
@given(
    title=SAFE_TEXT,
    heading=SAFE_TEXT,
    pre_body=st.text(alphabet=string.ascii_letters + string.digits + " \n", min_size=1, max_size=40),
    c1=HEX_COLOR,
    c2=HEX_COLOR,
    loop_n=st.integers(1, 9),
)
def test_property_formatter_preserves_validity_pre_and_idempotence(title, heading, pre_body, c1, c2, loop_n):
    raw = (
        f'<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>'
        f'<style>:root{{--bg:{c1};--ink:{c2}}}body{{background:url("data:image/svg+xml;utf8,<svg></svg>");color:var(--ink)}}</style>'
        f'</head><body><main><h1>{heading}</h1><pre>{pre_body}</pre></main>'
        f'<script>(function(){{for(let i=0;i<{loop_n};i++){{const s="a;b";}}}})();</script></body></html>'
    )
    validate_html(raw)
    once = format_html(raw)
    validate_html(once)
    assert f"<pre>{pre_body}</pre>" in once
    assert 'url("data:image/svg+xml;utf8,<svg></svg>")' in once
    twice = format_html(once)
    assert twice == once


# 2. Artifact security invariant: forbidden tags, inline handlers, and network APIs always blocked
@h_settings(max_examples=35, deadline=None)
@given(
    bad_tag=st.sampled_from(["form", "iframe", "frame", "object", "embed", "base", "portal"]),
    body_text=SAFE_TEXT,
)
def test_property_validate_html_blocks_forbidden_tags(bad_tag, body_text):
    doc = f"<!doctype html><html><head></head><body><{bad_tag}>{body_text}</{bad_tag}></body></html>"
    with pytest.raises(ValueError):
        validate_html(doc)


@h_settings(max_examples=30, deadline=None)
@given(
    api=st.sampled_from(["fetch", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "importScripts"]),
    body_text=SAFE_TEXT,
)
def test_property_validate_html_blocks_network_apis_in_scripts(api, body_text):
    doc = f"<!doctype html><html><head></head><body><p>{body_text}</p><script>const x = {api};</script></body></html>"
    with pytest.raises(ValueError):
        validate_html(doc)


# 3. Theme parser invariant: JS PRNG hex seeds are never extracted as CSS colors; valid CSS vars round-trip
@h_settings(max_examples=35, deadline=None)
@given(
    seed_hex=st.sampled_from(["5eed1a", "c0ffee", "beef01", "deadbe", "bada55", "cafe00"]),
    css_color=HEX_COLOR,
    next_color=HEX_COLOR,
)
def test_property_theme_ignores_prng_seeds_and_roundtrips_css_vars(seed_hex, css_color, next_color):
    doc = (
        "<!doctype html><html><head><style>:root{--accent:" + css_color + ";}"
        "body{color:var(--accent);}</style></head><body><h1>Hi</h1>"
        "<script>function mulberry32(a){let seed=0x" + seed_hex + ";return (a^0x" + seed_hex + ")>>>0;}</script>"
        "</body></html>"
    )
    parsed = theme.parse_theme(doc)
    literal_hexes = {item["value"].lower() for item in parsed["literals"]}
    assert f"#{seed_hex}" not in literal_hexes
    assert any(v["name"] == "--accent" and v["value"].lower() == css_color.lower() for v in parsed["vars"])
    updated = theme.apply_changes(doc, [{"kind": "var", "name": "--accent", "value": next_color}])
    parsed2 = theme.parse_theme(updated)
    assert any(v["name"] == "--accent" and v["value"].lower() == next_color.lower() for v in parsed2["vars"])
    validate_html(updated)


# 4. Visual tweaker security invariant: injection payloads always rejected; valid tweaks always pass validate_html
@h_settings(max_examples=35, deadline=None)
@given(
    bad_char=st.sampled_from(["{", "}", ";", "@", '"', "'", "<", "/"]),
    prefix=st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=8),
    suffix=st.text(alphabet=string.ascii_lowercase, min_size=0, max_size=8),
)
def test_property_tweak_selector_rejects_injection(bad_char, prefix, suffix):
    with pytest.raises(HTTPException) as exc:
        tweaks.validate_selector_path(f"{prefix}{bad_char}{suffix}")
    assert exc.value.status_code == 422


@h_settings(max_examples=35, deadline=None)
@given(
    font_px=st.integers(8, 120),
    pad_px=st.integers(0, 64),
    rad_px=st.integers(0, 48),
    opacity=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    color=HEX_COLOR,
    new_text=st.text(alphabet=string.ascii_letters + string.digits + " <>&'\"-", min_size=1, max_size=60),
)
def test_property_valid_tweak_always_validates_and_escapes_html(font_px, pad_px, rad_px, opacity, color, new_text):
    base = "<!doctype html><html><head><style>h1{color:#111;}</style></head><body><main><h1 id='hero'>Old</h1></main></body></html>"
    changes = tweaks.clean_tweak_changes(
        tweaks.TweakChanges(
            text=new_text,
            font_size=f"{font_px}px",
            padding=f"{pad_px}px",
            border_radius=f"{rad_px}px",
            color=color,
            opacity=f"{opacity:.2f}",
        )
    )
    patched = tweaks.apply_visual_tweak(base, selector_path="h1#hero", changes=changes)
    validate_html(patched)
    if "<" in new_text:
        assert "&lt;" in patched


# 5. Secret scanner invariant: arbitrary keys/paths always caught; prose words never false-positive
@h_settings(max_examples=35, deadline=None)
@given(
    secret_key=st.text(alphabet=string.ascii_letters + string.digits + "_-", min_size=18, max_size=36),
    prose=SAFE_TEXT,
)
def test_property_secret_scan_catches_keys_and_allows_ordinary_prose(secret_key, prose):
    assume(secret_key not in prose)
    assume(not re.search(r"(?i)authorization\s*:|bearer\s+\S{10,}|sk-", prose))
    markers = skills.secret_markers(secret_key, "http://localhost:11434/v1/chat/completions", Path("/tmp/studio-test"))
    assert skills.has_secret(f"<p>{prose} {secret_key}</p>", markers) is True
    assert skills.has_secret(f"<p>Localhost authorization and bearer guidance for {prose}.</p>", markers) is False


# 6. Asset validator & quota state machine invariant
@h_settings(max_examples=40, deadline=None)
@given(
    media_type=st.sampled_from(list(assets_mod.ASSET_TYPES.keys())),
    payload=st.binary(min_size=1, max_size=64).filter(
        lambda b: not b.startswith((b"\x89PNG", b"\xff\xd8\xff", b"RIFF", b"\x1a\x45\xdf\xa3", b"glTF", b"ID3", b"OggS", b"wOF2"))
        and not (len(b) >= 8 and b[4:8] == b"ftyp")
        and not (len(b) >= 4 and b[0] == 0xFF and (b[1] & 0xE0) == 0xE0)
    ),
)
def test_property_asset_validator_rejects_random_garbage(media_type, payload):
    if media_type == "application/json":
        try:
            json.loads(payload.decode("utf-8"))
            return  # accidentally valid JSON bytes (e.g. b"1")
        except Exception:
            pass
    with pytest.raises(ValueError):
        assets_mod.validate_asset(media_type, "file.bin", payload)


@h_settings(max_examples=20, deadline=None)
@given(
    ops=st.lists(
        st.tuples(
            st.sampled_from(["upload", "retire"]),
            st.integers(min_value=10, max_value=500),
        ),
        min_size=1,
        max_size=12,
    )
)
def test_property_asset_quota_accounting_stays_nonnegative_and_exact(ops):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        init_db(root)
        pid = str(uuid.uuid4())
        stamp = now()
        with connect(root, immediate=True) as db:
            db.execute(
                "INSERT INTO projects(id,title,brief,reference_intent,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (pid, "Quota Prop", "Test", "inspire", stamp, stamp),
            )
        active_sizes: dict[str, int] = {}
        retired_total = 0
        for action, sz in ops:
            if action == "upload":
                aid = str(uuid.uuid4())
                data = json.dumps({"p": "a" * sz}).encode("utf-8")
                rel = Path("assets") / pid / f"{aid}.json"
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                with connect(root, immediate=True) as db:
                    db.execute(
                        "INSERT INTO assets(id,project_id,name,media_type,size,path,sha256,created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (aid, pid, f"{aid}.json", "application/json", len(data), rel.as_posix(), "0" * 64, now()),
                    )
                active_sizes[aid] = len(data)
            elif action == "retire" and active_sizes:
                victim = next(iter(active_sizes))
                assets_mod.retire_asset(root, pid, victim)
                retired_total += active_sizes.pop(victim)
            q = assets_mod.project_quota(root, pid)
            assert q["active_bytes"] == sum(active_sizes.values())
            assert q["retired_bytes"] == retired_total
            assert q["remaining_bytes"] == max(0, assets_mod.MAX_PROJECT_ASSETS_BYTES - q["active_bytes"])


# 7. Provider URL normalizer, model recommendations, and continuation stitcher invariants
@h_settings(max_examples=40, deadline=None)
@given(
    host=st.sampled_from(["api.openai.com", "openrouter.ai", "api.commandcode.ai", "localhost:11434", "opencode.ai"]),
    suffix=st.sampled_from(["", "/", "/v1", "/v1/", "/v1/chat/completions", "/api/v1"]),
    model_name=st.sampled_from([
        "deepseek/deepseek-v4.1-flash",
        "deepseek-reasoner",
        "glm-5.3-flash",
        "kimi-k3",
        "hy4",
        "qwen3.7-max",
        "gemini-2.5-pro",
        "gpt-5",
        "claude-sonnet-4",
        "brand-new-unknown-model-9000",
    ]),
)
def test_property_url_normalizer_and_model_meta_bounds(host, suffix, model_name):
    scheme = "http" if host.startswith("localhost") else "https"
    raw = f"{scheme}://{host}{suffix}"
    once = provider.normalize_provider_url(raw)
    twice = provider.normalize_provider_url(once)
    assert twice == once

    rec = model_meta.recommend_model_settings(once, model_name)
    assert 2000 <= rec["code_max_tokens"] <= 128000
    assert model_meta.MIN_REASONING_CAP <= rec["reasoning_cap_tokens"] <= model_meta.MAX_REASONING_CAP
    assert 30 <= rec["request_timeout"] <= 3600
    assert rec["reasoning_effort"] in provider.REASONING_EFFORTS


@h_settings(max_examples=40, deadline=None)
@given(
    head=st.text(alphabet=string.ascii_letters + string.digits + "<>/=\"' \n", min_size=20, max_size=120),
    overlap_len=st.integers(min_value=12, max_value=40),
    tail=st.text(alphabet=string.ascii_letters + string.digits + "<>/=\"' \n", min_size=1, max_size=80),
)
def test_property_stitch_continuation_deduplicates_boundary_overlap(head, overlap_len, tail):
    k = min(overlap_len, len(head))
    if k < 12:
        return
    echoed = head[-k:] + tail
    stitched = provider._stitch_continuation(head, echoed)
    assert stitched.startswith(head)
    assert stitched.endswith(tail)
    assert len(stitched) <= len(head) + len(tail)
