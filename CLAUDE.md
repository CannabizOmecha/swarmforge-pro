# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

SwarmForge Pro is a FastAPI service deployed on Render (`srv-d53b0rjuibrs73fohp0g`, free plan, one instance). Every response reports only what the server actually knows: nothing is hard-coded or simulated. `/revenue` returns `null` until a real data source exists, and `/deploy` returns 501.

**Pushing or merging to `main` deploys to Render automatically.** Work on a branch and open a pull request. Merging, deploying and Render settings or environment variables need the owner's yes.

## Commands

```bash
pip install --require-hashes -r requirements-dev.txt   # hash-locked runtime + test deps
python -m pytest                         # full suite; CI runs it 3 times
python -m compileall -q main.py swarmforge tests
uvicorn main:app --reload                # local server (Render: --host 0.0.0.0 --port $PORT)
```

## Architecture

- `main.py`: entry point; calls `swarmforge.app.create_app()`. Render's start command is `uvicorn main:app --host 0.0.0.0 --port $PORT`. Don't change it without updating Render.
- `swarmforge/app.py`: app factory and routes. Errors all share the shape `{"error": {status, code, message, request_id}}` and never include internals.
- `swarmforge/config.py`: typed `SWARMFORGE_*` settings. An invalid value stops startup (fail closed). Unknown `SWARMFORGE_*` names are logged as warnings.
- `swarmforge/middleware.py`: one pure ASGI guard, which adds the request ID, the per-client rate limit, the body size limit (streamed bodies too), security headers and CSP, HSTS only on HTTPS, a catch-all 500 and the access log.
- `swarmforge/ratelimit.py`: in-memory token bucket for one instance. IPv6 is grouped per /64.
- `swarmforge/logs.py`: JSON logs with an allowlist of fields. Exception text is never logged.
- `swarmforge/{swarm,llm,schemas,audit,runs}.py`: the expert swarm engine. Five experts propose, a critic scores each, a judge picks one, and irreversible plans wait for a human decision. Runs go one at a time in a background thread (POST /runs returns 202, then poll). Every decision goes to a hash-chained audit log before it takes effect.
- `swarmforge/budget.py`: the daily spend cap. It reserves a run's worst case up front and charges actual usage per call. Calls that may have been billed (timeouts, 5xx) are charged in full. In live mode the ledger is a checksummed JSON file that fails closed. A new ledger counts the rest of that UTC day as spent, and an exclusive lock allows one process per file. With `SWARMFORGE_SPEND_LEDGER_URL` set, `KeyValueLedgerStore` keeps the same record in Redis-compatible storage with compare-and-set writes; it fails closed the same way (tests in `tests/test_kv_ledger.py` use fakeredis).
- `swarmforge/static/`: same-origin dashboard. CSP blocks inline scripts and styles, so keep JS and CSS in their own files.
- `tests/`: pytest with `SyncASGIClient` (`tests/conftest.py`), an httpx ASGI transport. Don't use Starlette's deprecated `TestClient`.

## Conventions

- Write actions need `X-API-Key` (`SWARMFORGE_API_KEY`, 32+ characters). With it unset, writes are off (503), not open. Check auth before reading the body, and never echo request input in errors.
- Client IP comes from `X-Forwarded-For` only when `SWARMFORGE_TRUSTED_PROXY_HOPS` > 0. Render sends 3 entries and is set to 3. Access logs show `forwarded_hops`, `client_bucket` and `peer_bucket` (keyed hashes, never IPs); for normal visits the two buckets should match.
- Dependencies: edit `requirements.in` / `requirements-dev.in`, then regenerate the hash locks with `uv pip compile --universal --python-version 3.13 --generate-hashes <file>.in -o <file>.txt`. Dependabot's Python PRs re-lock for Linux only, so re-lock them with uv before merging.
- CI jobs `test`, `audit` (pip-audit), `install-check` (Windows) and CodeQL `Analyze (python)` must stay green. Actions are pinned to full commit SHAs.
- The engine stays `off` in production unless the owner says otherwise. Never add model API keys or turn it on yourself.
- Python version is pinned in `.python-version` (3.13).
- Don't add fabricated numbers or success claims. A test scans the shipped code for the old fake values.

## Owner's open steps

- Render health check path `/healthz` (not set yet).
- A spend limit in the Anthropic Console: it is the one cap this code cannot reset.
- `governance/Install-BranchProtection.ps1` (requires the four CI checks on `main`) and turning on the dependency graph and private vulnerability reporting. Not applied yet.
