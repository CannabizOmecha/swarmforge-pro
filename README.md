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
| GET | `/engine` | Expert swarm status: mode, model, today's spend and limit, audit check |
| POST | `/engine/ledger` | Needs `X-API-Key`. Sets up the on-disk spend ledger (live mode); never replaces one |
| POST | `/runs` | Needs `X-API-Key`. Starts a swarm run in the background; returns 202 and a run id |
| GET | `/runs/{id}` | Needs `X-API-Key`. Run progress and result |
| POST | `/runs/{id}/decision` | Needs `X-API-Key`. Approve or reject a plan that waits for a person |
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

| `SWARMFORGE_ENGINE` | `off` | `off`, `demo` (offline test model, no cost, output labelled demo) or `live` |
| `SWARMFORGE_MODEL` | `claude-opus-5-5` | Model for live runs |
| `SWARMFORGE_EFFORT` | `medium` | `low`, `medium`, `high`, `xhigh` or `max` |
| `SWARMFORGE_MAX_TOKENS_PER_CALL` | `16000` | Token ceiling per model call, thinking included |
| `SWARMFORGE_DAILY_SPEND_LIMIT_USD` | `5.0` | Daily cap on estimated model spend (UTC day) |
| `SWARMFORGE_REFUSAL_FALLBACK` | `true` | Re-run a declined call on another model in the same request |
| `SWARMFORGE_AUDIT_PATH` | `audit/log.jsonl` | Hash-chained audit log of runs and decisions |
| `SWARMFORGE_SPEND_LEDGER_PATH` | `state/spend-ledger.json` | Live mode's record of today's spend; put it on a persistent disk if the host has one |
| `SWARMFORGE_MAX_STORED_RUNS` | `100` | Oldest runs are dropped from memory past this |
| `ANTHROPIC_API_KEY` | unset | Needed only for `live`; without it the engine reports itself unavailable |

An invalid value stops the app at startup instead of running with a guess.

## Expert swarm engine

Ported from PR #8. Five experts (first principles, pragmatist, contrarian,
safety engineer, user advocate) each propose a plan in parallel; a red-team
critic scores every plan; a judge picks one and records the strongest dissent.
The swarm only **recommends**. A plan marked irreversible (spends money,
deletes data, publishes, contacts people, signs anything) stops at
`awaiting_approval` until a person approves or rejects it.

Safety rails:
- Off by default. Every run route needs `X-API-Key`.
- One run at a time; a second start returns 409.
- **Spend cap.** Before a run starts, its worst case (11 calls, each using its
  full token allowance) is reserved against today's limit; the run is refused
  with 429 if it doesn't fit. Actual usage is charged after each call, and calls
  served by a fallback model, or by a model with no known price, are charged at
  the most expensive current rate.
- **The cap survives restarts, and fails closed.** In live mode the ledger is
  saved to `SWARMFORGE_SPEND_LEDGER_PATH` after every change (atomic replace,
  fsync, SHA-256 checksum). A reservation still open when the server stopped is
  counted as spent. If the file is missing, damaged or can't be written, paid
  runs pause (503 `spend_ledger_unavailable`) until a person looks; a missing
  file is created only by **Set up spend ledger** on the dashboard (or
  `POST /engine/ledger`), and a damaged one is never overwritten.
  Render's free plan wipes the disk on every restart, so there the ledger has
  to be set up again after each restart before the next paid run. A Render
  persistent disk (paid plans) avoids that. **Set a spend limit in the
  Anthropic Console as well: it is the one cap this code cannot reset.**
- Every model output is validated against a schema; failures are contained per
  expert and still charged.
- Runs, results and human decisions go to a hash-chained audit log; `/engine`
  reports whether the chain is intact. The log is on local disk, which Render's
  free plan does not keep across deploys.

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
  To check: each access log line carries `forwarded_hops` (how many X-Forwarded-For
  entries arrived), `client_bucket` (the rate-limit key) and `peer_bucket` (the address
  uvicorn reports), as short keyed hashes that cannot be turned back into IP addresses.
  Visitors from different places should show different `client_bucket` values; if
  `client_bucket` and `peer_bucket` disagree for ordinary visits, the hop setting is
  picking a proxy instead of the visitor.
- Structured logs use an allowlist of fields and omit exception messages to reduce accidental secret/PII leakage.
- Unhandled errors return a plain 500 with no internals; exception type is logged without exception text.
- Every dependency locked to an exact version **and SHA-256 hash** for every platform
  (`requirements.txt`, `requirements-dev.txt`); pip refuses any download whose hash
  does not match, on Render, in CI and locally. Pinned Python (`.python-version`).
- CI runs the tests three times, boots the server with Render's start command, audits
  the locked packages for known vulnerabilities (`pip-audit`), and checks the lock installs
  on Windows. Any known vulnerability in a locked package fails the build.
- CodeQL scans the Python code and the workflow files on every pull request and weekly.
- Dependabot opens weekly pull requests for Python packages and GitHub Actions.
  Every GitHub Action is pinned to a full commit SHA.

### Changing dependencies

Edit `requirements.in` (or `requirements-dev.in`), then regenerate the locks:

```bash
uv pip compile --universal --python-version 3.13 --generate-hashes requirements.in -o requirements.txt
uv pip compile --universal --python-version 3.13 --generate-hashes requirements-dev.in -o requirements-dev.txt
```

## Run locally

```bash
pip install --require-hashes -r requirements-dev.txt
python -m pytest
uvicorn main:app --reload
```

## Deploying on Render (needs the owner's go-ahead)

The start command is unchanged: `uvicorn main:app --host 0.0.0.0 --port $PORT`.
Recommended settings once merged:
1. Health check path: `/healthz`.
2. Set `SWARMFORGE_API_KEY` only when write actions are needed.

## What comes next (not built)

A self-improvement loop needs something real to measure. The planned order:
1. Real agent runs (the expert swarm above is the first).
2. A fixed evaluation set that scores their output.
3. Candidate changes (prompts and settings only, never code) kept only when they
   beat the current version on held-out evaluations **and** a human approves.
   Every version recorded, with one-step rollback and a kill switch.

## Protecting main (owner's step)

`governance/Install-BranchProtection.ps1` sets up a GitHub ruleset on `main`:
changes only through a pull request whose required checks passed, no
force-pushes, no deletion, no bypass. Because merging to `main` deploys to
Render, this stops anything from pushing straight to the live site. It needs
no approving review, since GitHub won't let you approve your own pull request.
Run it yourself, signed in to GitHub CLI as the repository admin:

```powershell
pwsh ./governance/Install-BranchProtection.ps1
```
