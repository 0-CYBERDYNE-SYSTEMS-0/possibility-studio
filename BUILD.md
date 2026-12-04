# Possibility Studio — first build

This is a separate application inside the existing repository. Do not modify the CYOA app, its settings, data, dependencies, or guidance. No runtime imports from `cyoa`. Use independent Python package/configuration, data directory, and port 8310. Keep dependencies minimal: FastAPI, uvicorn, httpx, SQLite and static HTML/CSS/JavaScript are sufficient for this slice. A later React artifact contract does not require a React workbench today.

## Goal

Brief + optional PNG/JPEG/WebP reference → AI creative directions → choose one → executable standalone HTML prototype → freeform refinement → preserved versions → reopen and export. Actual AI requests must work with a configured OpenAI-compatible endpoint and vision-capable model. An explicitly labelled sample/demo mode may exercise the workbench offline, but must never masquerade as AI generation.

## UX and design

Make a distinctive editorial design studio: warm paper, dark ink, orange/coral accents, generous actual preview canvas, compact project/revision rail, concise creative direction cards. Accessible controls, keyboard focus, loading/error/empty states, responsive layout, reduced motion. Avoid a fiction/book wrapper. Show a real sandboxed preview, source inspection and standalone HTML download. Visual reference intent is a plain-language choice: inspire or reconstruct. Identify inferred behavior; screenshots do not specify it.

User can create/list/reopen projects, attach an optional reference, generate 3 distinct direction cards with axis/tradeoff, select one to generate a prototype, request a custom refinement, revisit the previous immutable revision, and export either. New exploration creates an alternative; refinement creates a revision in that alternative. Do not confuse clicks inside a prototype with history. Preserve source, reference, instruction, parent, model provenance, and failed/generating/ready/interrupted status.

Provider settings belong to this app and stay server-side (key never returned). User sets URL/model/key and vision support explicitly. Support environment configuration using STUDIO_* variables, no hard-coded current provider/model claims. Read any existing CYOA settings only if the lead explicitly authorizes a one-time private bootstrap; never share live writes. No multi-model council runtime, image generation, automatic merging, package execution, or React export in this slice.

## Runtime and isolation

Persist work identity/status before requests; bound generation concurrency; commit artifacts atomically; after restart mark unfinished operations interrupted. Reopening never generates. Retry publishes a new operation/revision deliberately, without duplicating a successful request identity. Avoid a distributed queue.

All mutating workbench APIs must reject requests from opaque preview origins and unauthorized cross-site requests. Sandbox generated HTML with scripts allowed but no same-origin capability; enforce response/meta CSP to block network, forms, navigation tricks and external assets. Never put secrets in artifacts. Images supplied to the model must have validated type/size and safe stored references; optional imagery embedded in exported HTML may be data URLs. Strictly validate complete code responses and report failures honestly; do not execute incomplete streaming fragments. Preview runtime failures should be visible or recorded if supported, with checks clearly distinguished from model claims.

## Verification

- Offline meaningful API/provider tests: direction generation, revision creation/immutability, reopen with zero calls, reference handling, provider key redaction, restart interruption, preview policy, duplicate identity handling.
- Actual browser: create project, generate/sample directions, preview interaction, refine, revisit previous source, export, reload, narrow viewport and console checks.
- Configure and test a real provider if credentials available; clearly disclose if live validation is blocked. Do not spend unboundedly on retries.
- Serve and verify `http://100.72.41.118:8310` from this host. The lead owns final browser QA and council review.

## Ownership

Primary worker: GPT-6-Luna, max reasoning. Own all implementation under `possibility-studio/`, excluding this BUILD.md which is lead-owned. No child delegation. Council gets bounded read-only reviews after concrete implementation. Preserve pre-existing root changes. Do not commit or push.
