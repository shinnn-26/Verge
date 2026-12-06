# Verge

**Self-healing execution runtime for autonomous workflows.**

Verge combines a governed execution layer (signed JWT credentials, policy-driven permissions, virtual spend controls, scoped SQLite state, and structured tool routing) with an integrated five-stage recovery engine (`Detect → Analyze → Plan → Verify → Apply`) that diagnoses workflow failures, proves constrained remediations inside an isolated clone, and awaits operator sign-off before mutating live state.

> **Simulation Notice:** All vendor portal APIs, invoice records, and virtual settlement funds in this repository are simulated locally for safe testing and experimentation.

## Architecture

```text
runtime/        Core execution primitives: SQLite ledger, HS256 JWT credentials,
                policy engine, virtual billing & HMAC receipts, scoped KV store,
                simulated vendor portal, structured ToolRouter, and isolated clone replay.
workers/        Autonomous workflow workers executing exclusively through ToolRouter.
recovery/       Built-in anomaly monitor, trace-diff diagnostician, constrained catalog
                remediation planner, isolated replay verifier (max 3 attempts),
                recovery case manager, and Gemini/cached/rules model client.
faults/         Reproducible fault presets (F1–F4 core suite, F5–F6 blind generalization).
benchmarks/     End-to-end measurement harness outputting benchmarks/report.json.
web/            FastAPI control plane (web/api.py) and single-page Control Room UI
                with live 3D execution theater (web/static/index.html, stage3d.js).
src/three/      Three.js PBR 3D stage source bundled into web/static/stage3d.js.
tests/          End-to-end pytest suite covering runtime, faults, recovery, and API.
```

## Quick Start

```bash
make setup
make warm-cache
make benchmark
make test
make run
```

Then open `http://localhost:8000` (or run `npm run dev` to launch the supervised proxy on `http://localhost:3000`).

## Reasoning Engine Configuration

All model calls pass through `query_json(prompt)` in `recovery/model_client.py`:

| `LLM_PROVIDER` | Behavior |
|---|---|
| `gemini` | Uses the Google Gen AI SDK (`GEMINI_API_KEY`, default `gemini-2.5-flash`), enforces strict JSON with one retry, and caches responses in `model_cache.json`. |
| `cached` | Default when no API key is configured. Replays cached responses by SHA-256 prompt hash from `model_cache.json` with a deterministic rules fallback on cache miss. |
| `rules` | Deterministic structured parser mapping live trace telemetry directly to categories and dynamic remediation parameters. |

## Fault Presets & Constrained Remediation Catalog

Verge never applies arbitrary code patches. Remediations are strictly constrained to six typed catalog actions and must pass full isolated clone assertions before live application:

| Preset | Suite | Fault Category | Catalog Action | Risk |
|---|---|---|---|---|
| `F1` | Core | `credential_expired` | `rotate_credential` | Low |
| `F2` | Core | `permission_denied` | `grant_permission` | Low |
| `F3` | Core | `payload_drift` | `map_payload_field` | Low |
| `F4` | Core | `cap_exceeded` | `raise_spend_cap` | **High** (approval modal) |
| `F5` | Blind | `selector_drift` | `remap_selector` | Low |
| `F6` | Blind | `upstream_timeout` | `adjust_timeout_retry` | Low |

## Key Assumptions

- External services (vendor portal login, invoice lookup, memo storage, archival, and settlement wallets) are simulated locally in Python and SQLite.
- `F5` and `F6` are excluded from all prompt text and examples to evaluate zero-shot generalization on unseen fault classes.
- Both low-risk and high-risk remediations pause for explicit operator approval in the Control Room UI; high-risk financial limit changes require confirmation in a dedicated review modal.
