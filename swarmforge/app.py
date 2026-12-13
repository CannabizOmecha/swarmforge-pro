"""Application factory and routes.

Design rules this file follows:
- Every response states only what the service actually knows. Nothing is faked:
  no hard-coded "SUCCESS", agent health or revenue numbers.
- Write actions need an API key. With no key configured they are switched off.
- Every error is the same JSON shape: {"error": {status, code, message, request_id}}.
"""

from __future__ import annotations

import hmac
import logging
import time
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .config import Settings, load_settings, unknown_settings
from .logs import configure_logging
from .middleware import GuardMiddleware
from .ratelimit import TokenBucketLimiter
from .budget import LedgerExists, LedgerNotUsed, LedgerUnavailable
from .runs import (BudgetExceeded, DecisionConflict, EngineBusy, EngineUnavailable, RunManager,
                   RunNotFound)
from .schemas import RunResult
from .swarm import MAX_GOAL_CHARS

logger = logging.getLogger("swarmforge.app")
STATIC_DIR = Path(__file__).parent / "static"

AgentName = Literal["developer", "marketer", "analyst", "compliance"]

AGENTS: dict[str, str] = {
    "developer": "Writes and reviews code.",
    "marketer": "Drafts launch and listing copy.",
    "analyst": "Sizes markets and tracks results.",
    "compliance": "Checks output against platform rules.",
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        self.status, self.code, self.message, self.headers = status, code, message, headers


class DeployRequest(BaseModel):
    """Body for POST /deploy. Unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")
    agents: list[AgentName] = Field(default_factory=lambda: list(AGENTS), min_length=1, max_length=4)
    dry_run: bool = True


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=1, max_length=MAX_GOAL_CHARS)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool
    note: str = Field(default="", max_length=2000)


async def _parse_body(request: Request, model: type[BaseModel]) -> BaseModel:
    """Validate a JSON body only after auth has passed; never echo input back."""
    raw = await request.body()
    try:
        return model.model_validate_json(raw or b"{}")
    except ValidationError as exc:
        fields = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'body'}: {err['msg']}"
            for err in exc.errors(include_input=False)
        )
        raise ApiError(422, "invalid_request", f"Request did not validate: {fields}")


def _error(request: Request, status: int, code: str, message: str,
           headers: dict[str, str] | None = None) -> JSONResponse:
    request_id = request.scope.get("state", {}).get("request_id", "")
    return JSONResponse(
        {"error": {"status": status, "code": code, "message": message, "request_id": request_id}},
        status_code=status,
        headers=headers,
    )


def create_app(settings: Settings | None = None, engine: RunManager | None = None) -> FastAPI:
    settings = settings or load_settings()
    configure_logging(settings.log_level)
    for name in unknown_settings():
        logger.warning("ignoring unknown setting", extra={"setting": name})

    app = FastAPI(
        title="SwarmForge Pro",
        version=__version__,
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )
    app.state.settings = settings
    app.state.started_at = time.time()
    engine = engine or RunManager(settings)
    app.state.engine = engine

    # ---- auth -------------------------------------------------------------
    def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
        if settings.api_key is None:
            raise ApiError(503, "writes_disabled",
                           "Write actions are switched off until SWARMFORGE_API_KEY is set.")
        expected = settings.api_key.get_secret_value().encode()
        if not x_api_key or not hmac.compare_digest(x_api_key.encode(), expected):
            raise ApiError(401, "unauthorized", "Missing or wrong X-API-Key header.",
                           headers={"WWW-Authenticate": "ApiKey"})

    # ---- error handlers (one shape for every error) ------------------------
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return _error(request, exc.status, exc.code, exc.message, exc.headers)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        safe_errors = {
            400: ("bad_request", "Bad request."),
            401: ("unauthorized", "Authentication required."),
            403: ("forbidden", "Forbidden."),
            404: ("not_found", "Not found."),
            405: ("method_not_allowed", "Method not allowed."),
            413: ("payload_too_large", "Request body is too large."),
            429: ("rate_limited", "Too many requests."),
        }
        code, message = safe_errors.get(
            exc.status_code, ("http_error", "The request could not be completed.")
        )
        return _error(request, exc.status_code, code, message, getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'] if p != 'body') or 'body'}: {err['msg']}"
            for err in exc.errors()
        )
        return _error(request, 422, "invalid_request", f"Request did not validate: {fields}")

    # ---- read-only routes --------------------------------------------------
    @app.get("/")
    def home() -> dict[str, str]:
        return {"service": "swarmforge-pro", "version": __version__, "status": "ok",
                "dashboard": "/dashboard"}

    @app.api_route("/healthz", methods=["GET", "HEAD"])
    def healthz() -> dict[str, str]:
        """Liveness: the process is up and answering."""
        return {"status": "ok"}

    @app.api_route("/readyz", methods=["GET", "HEAD"])
    def readyz() -> dict[str, object]:
        """Readiness: config loaded and static assets present."""
        checks = {
            "config": True,
            "dashboard_html": (STATIC_DIR / "dashboard.html").is_file(),
            "dashboard_css": (STATIC_DIR / "dashboard.css").is_file(),
            "dashboard_js": (STATIC_DIR / "dashboard.js").is_file(),
        }
        ready = all(checks.values())
        body = {"status": "ready" if ready else "not_ready", "checks": checks,
                "writes_enabled": settings.writes_enabled}
        if not ready:
            raise ApiError(503, "not_ready", f"Readiness checks failed: {checks}")
        return body

    @app.get("/version")
    def version() -> dict[str, object]:
        return {"version": __version__, "environment": settings.environment,
                "uptime_seconds": round(time.time() - app.state.started_at, 1)}

    @app.get("/agents")
    def agents() -> dict[str, object]:
        return {"agents": [
            {"name": name, "role": role, "status": "not_implemented"}
            for name, role in AGENTS.items()
        ], "note": "These deploy agents are not built. The expert swarm engine is described at /engine."}

    @app.get("/engine")
    def engine_status() -> dict[str, object]:
        return engine.status()

    @app.post("/engine/ledger", status_code=201, dependencies=[Depends(require_api_key)])
    def initialise_ledger() -> dict[str, object]:
        """Create the on-disk spend ledger. Never overwrites an existing one."""
        try:
            return engine.initialise_ledger()
        except LedgerExists as e:
            raise ApiError(409, "ledger_exists", str(e))
        except LedgerNotUsed as e:
            raise ApiError(409, "ledger_not_used", str(e))
        except EngineBusy as e:
            raise ApiError(409, "engine_busy", str(e))
        except OSError as e:
            raise ApiError(503, "spend_ledger_unavailable",
                           f"The spend ledger could not be created ({type(e).__name__}).")

    @app.get("/revenue")
    def revenue() -> dict[str, object]:
        return {
            "projection": None,
            "currency": "USD",
            "source": None,
            "note": "No revenue data source is connected, so there is no projection to report.",
        }

    # ---- write routes ------------------------------------------------------
    @app.post("/deploy", dependencies=[Depends(require_api_key)],
              openapi_extra={"requestBody": {"required": False, "content": {
                  "application/json": {"schema": DeployRequest.model_json_schema()}}}})
    async def deploy(request: Request) -> JSONResponse:
        # The body is read only after the API key check above has passed, so an
        # unauthenticated caller never gets parser or validation feedback.
        raw = await request.body()
        try:
            body = DeployRequest.model_validate_json(raw) if raw.strip() else DeployRequest()
        except ValidationError as exc:
            fields = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or 'body'}: {err['msg']}"
                for err in exc.errors(include_input=False)
            )
            raise ApiError(422, "invalid_request", f"Request did not validate: {fields}")
        raise ApiError(
            501, "not_implemented",
            f"Agent runs are not built yet. Requested agents: {', '.join(body.agents)}. "
            "Nothing was run.",
        )

    # ---- expert swarm runs (API key required for every route) ------------
    @app.post("/runs", status_code=202, response_model=RunResult,
              dependencies=[Depends(require_api_key)],
              openapi_extra={"requestBody": {"required": True, "content": {
                  "application/json": {"schema": RunRequest.model_json_schema()}}}})
    async def start_run(request: Request) -> RunResult:
        body = await _parse_body(request, RunRequest)
        try:
            return engine.start(body.goal)
        except EngineUnavailable as e:
            raise ApiError(503, "engine_unavailable", str(e))
        except EngineBusy as e:
            raise ApiError(409, "engine_busy", str(e))
        except BudgetExceeded as e:
            raise ApiError(429, "budget_exhausted", str(e))
        except LedgerUnavailable as e:
            raise ApiError(503, "spend_ledger_unavailable", str(e))
        except ValueError as e:
            raise ApiError(422, "invalid_request", str(e))

    @app.get("/runs/{run_id}", response_model=RunResult, dependencies=[Depends(require_api_key)])
    def get_run(run_id: str) -> RunResult:
        try:
            return engine.get(run_id)
        except RunNotFound:
            raise ApiError(404, "not_found", "Run not found.")

    @app.post("/runs/{run_id}/decision", response_model=RunResult,
              dependencies=[Depends(require_api_key)],
              openapi_extra={"requestBody": {"required": True, "content": {
                  "application/json": {"schema": Decision.model_json_schema()}}}})
    async def decide(run_id: str, request: Request) -> RunResult:
        body = await _parse_body(request, Decision)
        try:
            return engine.decide(run_id, body.approve, body.note)
        except RunNotFound:
            raise ApiError(404, "not_found", "Run not found.")
        except DecisionConflict as e:
            raise ApiError(409, "not_awaiting_approval", str(e))

    # ---- dashboard ---------------------------------------------------------
    @app.get("/dashboard", include_in_schema=False)
    def dashboard() -> FileResponse:
        return FileResponse(STATIC_DIR / "dashboard.html", media_type="text/html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # ---- middleware (outermost added last) ---------------------------------
    if settings.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.allowed_origins),
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type", "X-API-Key", "X-Request-ID"],
        )
    app.add_middleware(
        GuardMiddleware,
        per_client=TokenBucketLimiter(settings.rate_limit_per_minute),
        global_limiter=(TokenBucketLimiter(settings.global_rate_limit_per_minute)
                        if settings.global_rate_limit_per_minute else None),
        max_body_bytes=settings.max_body_bytes,
        trusted_proxy_hops=settings.trusted_proxy_hops,
    )
    return app
