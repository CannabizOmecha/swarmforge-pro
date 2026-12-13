# SwarmForge Pro 3.0 — honest foundation

A small FastAPI service built to be reliable and safe before any agent or
self-improvement work is added on top. Every response states only what the
server actually knows; nothing is simulated.

## Endpoints

| Method | Path | What it does |
|---|---|---|
| GET | `/` | Service name, version, status |
| GET | `/healthz` | Liveness check (use as Render's health check path) |
| GET | `/readyz` | Readiness: config and assets loaded |
| GET | `/version` | Version, environment, uptime |
| GET | `/agents` | Agent list with honest status (`not_implemented` today) |
| GET | `/revenue` | `null` until a real revenue data source is connected |
| POST | `/deploy` | Needs `X-API-Key`. Returns 501: agent runs are not built yet |
| POST | `/runs` `{"goal": "..."}` | Needs `X-API-Key`. Runs the expert swarm (see below); 503 while the swarm is off |
| GET | `/runs/{id}` | Needs `X-API-Key`. Fetch a run (kept in memory, newest 500) |
| POST | `/runs/{id}/decision` `{"approve": true}` | Needs `X-API-Key`. Human sign-off for a plan awaiting approval |
| GET | `/dashboard` | Status page served by the app itself (same origin) |
| GET | `/docs` | Interactive API docs (off in production unless `SWARMFORGE_ENABLE_DOCS=true`) |

All errors share one shape:
`{"error": {"status", "code", "message", "request_id"}}`.

## Settings (environment variables)

| Variable | Default | Notes |
|---|---|---|
| `SWARMFORGE_API_KEY` | unset | 32+ characters. Unset means write actions are **off**. |
| `SWARMFORGE_ENVIRONMENT` | `production` | `development`, `test` or `production` |
| `SWARMFORGE_LOG_LEVEL` | `INFO` | JSON logs, one line per request |
| `SWARMFORGE_RATE_LIMIT_PER_MINUTE` | `60` | Per client |
| `SWARMFORGE_GLOBAL_RATE_LIMIT_PER_MINUTE` | `0` (off) | Optional ceiling for the whole instance |
| `SWARMFORGE_TRUSTED_PROXY_HOPS` | `0` | Trust forwarded client IP/protocol headers only when the exact proxy chain is known; zero ignores them |
| `SWARMFORGE_MAX_BODY_BYTES` | `65536` | Larger bodies get 413 |
| `SWARMFORGE_ALLOWED_ORIGINS` | empty | Comma list of https origins for browser calls from other sites |
| `SWARMFORGE_ENABLE_DOCS` | unset | Unset: on except in production |
| `SWARMFORGE_SWARM_BACKEND` | `off` | `off`, `demo` (offline stand-in, clearly labelled) or `claude` (needs `ANTHROPIC_API_KEY`) |
| `SWARMFORGE_SWARM_MODEL` | `claude-opus-5-5` | Model used when the backend is `claude` |
| `SWARMFORGE_SWARM_AUDIT_PATH` | `audit/log.jsonl` | Hash-chained audit log of runs and human decisions |

An invalid value stops the app at startup instead of running with a guess.

## Safety and reliability built in

- Typed, validated config; secrets only from the environment.
- API key on write actions, compared in constant time and checked before the body is read; off when unset.
- Per-client rate limit (in memory, one instance; IPv6 grouped per /64); health checks exempt.
- Request body size limit, including streamed bodies.
- Security headers and a strict Content-Security-Policy on every response.
- Request IDs on every response and on the app's JSON log lines (uvicorn's own access line has none).
- HSTS is emitted only on HTTPS (or HTTPS asserted through an explicitly trusted proxy).
- Forwarded client-IP headers are ignored unless trusted proxy hops are explicitly configured; malformed addresses fall back to the socket peer.
  On Render, with the default of 0, every visitor arrives from Render's proxy and so shares one
  rate-limit bucket. Before relying on per-visitor limits, confirm the proxy chain on the live
  service and set `SWARMFORGE_TRUSTED_PROXY_HOPS` to match.
- Structured logs use an allowlist of fields and omit exception messages to reduce accidental secret/PII leakage.
- Unhandled errors return a plain 500 with no internals; exception type is logged without exception text.
- Every runtime dependency pinned (top-level and transitive), pinned Python (`.python-version`),
  CI that runs the tests and boots the server with Render's start command.

## Run locally

```bash
pip install -r requirements-dev.txt
python -m pytest
uvicorn main:app --reload
```

## Deploying on Render (needs the owner's go-ahead)

The start command is unchanged: `uvicorn main:app --host 0.0.0.0 --port $PORT`.
Recommended settings once merged:
1. Health check path: `/healthz`.
2. Set `SWARMFORGE_API_KEY` only when write actions are needed.

## Expert swarm (`/runs`)

```
goal ─▶ 5 experts propose in parallel ─▶ red team critiques each ─▶ judge picks + states dissent
                                                                      │
                                   reversible? ── yes ─▶ completed (recommendation)
                                               └─ no ──▶ awaiting_approval ─▶ a person approves/rejects
```

- The swarm **recommends; it never acts**. Plans with an irreversible step (spending money,
  publishing, contacting people, signing) wait for `POST /runs/{id}/decision`.
- Every model answer is schema-constrained and re-validated; invalid output is rejected.
- One expert failing (or missing credentials) is contained; if nothing survives critique the run says so.
- With `claude`, Claude's server-side refusal fallback is on (`fallbacks: "default"` in `swarmforge/llm.py`).
- `/deploy` is unchanged and still returns 501.

## Lean verification suite (`rh_verification_suite/`)

A separate, self-contained tool (Apache-2.0) for checking very large Lean 4 formalizations:
compilation, `#print axioms` audit, statement identity, proof export, multiple independent
kernels, and hash-chained certificates. It **does not prove anything by itself**; it checks the
mechanical claims around a given proof. The files under `examples/expected_output/` are
illustrative shapes, not results. See `rh_verification_suite/README.md`. CI runs its tests.

## Branch protection (`governance/`)

`governance/Install-AEGIS-MoE-Governance.ps1` (Windows PowerShell, needs `gh` signed in as a
repository admin) creates a ruleset that blocks deletion and force-pushes, requires a pull
request with 1 approval, and requires the `test` check (the job in `.github/workflows/ci.yml`).
Read before running:
- With **1 required approval and no bypass**, a sole maintainer cannot merge their own PRs.
  Lower `required_approving_review_count` to 0 or add yourself as a bypass actor if that applies.
- It also targets an `aegis-moe-foundation` branch, which does not exist yet; the script stops
  unless that branch has a passing `test` run. Pass `-Branches main` to protect only `main`.

## What comes next (not built)

A self-improvement loop needs something real to measure. The planned order:
1. Real agent runs behind `/deploy`.
2. A fixed evaluation set that scores their output.
3. Candidate changes (prompts and settings only, never code) kept only when they
   beat the current version on held-out evaluations **and** a human approves.
   Every version recorded, with one-step rollback and a kill switch.
