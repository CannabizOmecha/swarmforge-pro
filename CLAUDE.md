# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

SwarmForge Pro is a FastAPI service deployed on Render (`srv-d53b0rjuibrs73fohp0g`, free plan, one instance). Every response reports only what the server actually knows: nothing is hard-coded or simulated. `/revenue` returns `null` until a real data source exists, and `/deploy` returns 501.

**Pushing or merging to `main` deploys to Render automatically.** Work on a branch and open a pull request. Merging, deploying and Render settings or environment variables need the owner's yes.

## Commands

```bash
pip install -r requirements-dev.txt      # runtime pins + pytest + httpx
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
- `swarmforge/static/`: same-origin dashboard. CSP blocks inline scripts and styles, so keep JS and CSS in their own files.
- `tests/`: pytest with `SyncASGIClient` (`tests/conftest.py`), an httpx ASGI transport. Don't use Starlette's deprecated `TestClient`.

## Conventions

- Write actions need `X-API-Key` (`SWARMFORGE_API_KEY`, 32+ characters). With it unset, writes are off (503), not open. Check auth before reading the body, and never echo request input in errors.
- Client IP comes from `X-Forwarded-For` only when `SWARMFORGE_TRUSTED_PROXY_HOPS` > 0. Render is set to 1.
- `requirements.txt` pins every runtime package, transitive ones included. After a change, rebuild it from a clean venv with `pip freeze`, then run `pip check`.
- Python version is pinned in `.python-version` (3.13).
- Don't add fabricated numbers or success claims. A test scans the shipped code for the old fake values.

## In progress

- PR #10 adds the expert swarm engine (from the closed PR #8): `swarmforge/{swarm,llm,schemas,audit,budget,runs}.py`. It's off by default (`SWARMFORGE_ENGINE=off|demo|live`), and every run route needs the API key. A daily spend cap (`SWARMFORGE_DAILY_SPEND_LIMIT_USD`) reserves a run's worst case before it starts. Live mode needs `ANTHROPIC_API_KEY`.
