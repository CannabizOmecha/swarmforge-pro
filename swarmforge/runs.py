"""HTTP routes for the expert swarm.

Every route needs the API key: run goals can be sensitive, and a live run spends
money on model calls. The swarm only recommends; it never acts. A plan with an
irreversible step stays `awaiting_approval` until a person decides.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Callable

from fastapi import Depends, FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from .audit import AuditLog
from .config import Settings
from .llm import ClaudeLLM, FakeLLM
from .schemas import RunResult, RunStatus
from .swarm import MAX_GOAL_CHARS, Swarm

MAX_STORED_RUNS = 500  # in-memory only; oldest runs are dropped first


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=1, max_length=MAX_GOAL_CHARS)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool
    note: str = Field(default="", max_length=2000)


def build_swarm(settings: Settings) -> Swarm | None:
    if settings.swarm_backend == "off":
        return None
    llm = FakeLLM() if settings.swarm_backend == "demo" else ClaudeLLM(model=settings.swarm_model)
    return Swarm(llm, AuditLog(settings.swarm_audit_path))


def _validation_message(exc: ValidationError) -> str:
    fields = "; ".join(
        f"{'.'.join(str(p) for p in err['loc']) or 'body'}: {err['msg']}"
        for err in exc.errors(include_input=False)
    )
    return f"Request did not validate: {fields}"


def register_run_routes(app: FastAPI, swarm: Swarm | None, require_api_key: Callable,
                        api_error: type[Exception]) -> None:
    runs: OrderedDict[str, RunResult] = OrderedDict()
    lock = threading.Lock()
    auth = [Depends(require_api_key)]

    def need_swarm() -> Swarm:
        if swarm is None:
            raise api_error(503, "swarm_disabled",
                            "The swarm is switched off. Set SWARMFORGE_SWARM_BACKEND to demo or claude.")
        return swarm

    async def parse(request: Request, model: type[BaseModel]) -> BaseModel:
        # Read the body only after the API key check has passed (same rule as /deploy).
        raw = await request.body()
        try:
            return model.model_validate_json(raw or b"{}")
        except ValidationError as exc:
            raise api_error(422, "invalid_request", _validation_message(exc))

    def get_run(run_id: str) -> RunResult:
        with lock:
            res = runs.get(run_id)
        if res is None:
            raise api_error(404, "not_found", "No run with that id.")
        return res

    @app.post("/runs", dependencies=auth, response_model=RunResult,
              openapi_extra={"requestBody": {"required": True, "content": {
                  "application/json": {"schema": RunRequest.model_json_schema()}}}})
    async def create_run(request: Request) -> RunResult:
        s = need_swarm()
        body = await parse(request, RunRequest)
        try:
            res = await run_in_threadpool(s.run, body.goal)
        except ValueError as exc:
            raise api_error(422, "invalid_request", str(exc))
        with lock:
            runs[res.id] = res
            while len(runs) > MAX_STORED_RUNS:
                runs.popitem(last=False)
        return res

    @app.get("/runs/{run_id}", dependencies=auth, response_model=RunResult)
    def read_run(run_id: str) -> RunResult:
        need_swarm()
        return get_run(run_id)

    @app.post("/runs/{run_id}/decision", dependencies=auth, response_model=RunResult,
              openapi_extra={"requestBody": {"required": True, "content": {
                  "application/json": {"schema": Decision.model_json_schema()}}}})
    async def decide(run_id: str, request: Request) -> RunResult:
        s = need_swarm()
        body = await parse(request, Decision)
        with lock:
            res = runs.get(run_id)
            if res is None:
                raise api_error(404, "not_found", "No run with that id.")
            if res.status != RunStatus.awaiting_approval:
                raise api_error(409, "not_awaiting_approval",
                                f"Run is {res.status.value}; only runs awaiting approval take a decision.")
            res.status = RunStatus.approved if body.approve else RunStatus.rejected
            res.decided_by = "human"
        s.audit.append("human_decision", {"id": run_id, "approve": body.approve, "note": body.note})
        return res

