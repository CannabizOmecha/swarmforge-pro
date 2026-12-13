import json

import pytest

import swarmforge.app as app_module
from swarmforge.audit import AuditLog
from swarmforge.config import ConfigError, load_settings
from swarmforge.llm import FakeLLM, _strict_schema
from swarmforge.schemas import Proposal, RunStatus
from swarmforge.swarm import Swarm

from .conftest import API_KEY, make_client

H = {"X-API-Key": API_KEY}
EXPERTS = {"first_principles", "pragmatist", "contrarian", "safety_engineer", "user_advocate"}


def make(tmp_path, **kw):
    return Swarm(FakeLLM(**kw), AuditLog(tmp_path / "a.jsonl"))


# ---- engine ---------------------------------------------------------------

def test_reversible_plan_completes(tmp_path):
    r = make(tmp_path).run("Validate demand for a reskilling newsletter")
    assert r.status == RunStatus.completed
    assert len(r.proposals) == 5 and r.chosen is not None


def test_irreversible_plan_requires_human(tmp_path):
    assert make(tmp_path, irreversible=True).run("Launch paid ads").status == RunStatus.awaiting_approval


def test_partial_expert_failure_is_contained(tmp_path):
    r = make(tmp_path, fail_experts={"contrarian", "pragmatist"}).run("x")
    assert len([p for p in r.proposals if p.error]) == 2 and r.status == RunStatus.completed


def test_all_fail_reports_failure(tmp_path):
    r = make(tmp_path, fail_experts=EXPERTS).run("x")
    assert r.status == RunStatus.failed and r.error


@pytest.mark.parametrize("goal", ["", "   ", "x" * 5000])
def test_bad_goal_rejected(tmp_path, goal):
    with pytest.raises(ValueError):
        make(tmp_path).run(goal)


def test_audit_chain_detects_tampering(tmp_path):
    s = make(tmp_path)
    s.run("a")
    s.run("b")
    assert s.audit.verify()
    lines = s.audit.path.read_text().splitlines()
    rec = json.loads(lines[0])
    rec["data"]["goal"] = "tampered"
    lines[0] = json.dumps(rec, sort_keys=True)
    s.audit.path.write_text("\n".join(lines) + "\n")
    assert not s.audit.verify()


def test_strict_schema_closes_objects():
    s = _strict_schema(Proposal)
    assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])


def test_claude_client_errors_become_contained_failures(tmp_path):
    from swarmforge.llm import ClaudeLLM

    class NoCredsClient:
        class beta:
            class messages:
                @staticmethod
                def create(**kw):
                    raise TypeError("Could not resolve authentication method")

    r = Swarm(ClaudeLLM(client=NoCredsClient()), AuditLog(tmp_path / "c.jsonl")).run("x")
    assert r.status == RunStatus.failed
    assert all("client error: TypeError" in p.error for p in r.proposals)


# ---- settings ---------------------------------------------------------------

def test_swarm_off_by_default():
    assert load_settings({}).swarm_backend == "off"


def test_bad_swarm_backend_fails_closed():
    with pytest.raises(ConfigError):
        load_settings({"SWARMFORGE_SWARM_BACKEND": "magic"})


# ---- HTTP -------------------------------------------------------------------

def test_runs_need_api_key(tmp_path):
    c = make_client(api_key=API_KEY, swarm_backend="demo", swarm_audit_path=str(tmp_path / "l.jsonl"))
    assert c.post("/runs", json={"goal": "x"}).status_code == 401
    assert c.get("/runs/abc").status_code == 401


def test_runs_disabled_when_backend_off():
    r = make_client(api_key=API_KEY).post("/runs", json={"goal": "x"}, headers=H)
    assert r.status_code == 503 and r.json()["error"]["code"] == "swarm_disabled"


def test_demo_run_roundtrip(tmp_path):
    c = make_client(api_key=API_KEY, swarm_backend="demo", swarm_audit_path=str(tmp_path / "l.jsonl"))
    run = c.post("/runs", json={"goal": "Find 10 cafés who'd pay for a stock report"}, headers=H).json()
    assert run["status"] == "completed"
    assert c.get(f"/runs/{run['id']}", headers=H).json()["id"] == run["id"]
    assert c.post(f"/runs/{run['id']}/decision", json={"approve": True}, headers=H).status_code == 409
    assert c.get("/runs/nope", headers=H).status_code == 404


@pytest.mark.parametrize("body", [{}, {"goal": ""}, {"goal": "x", "extra": 1}, {"goal": "x" * 5000}])
def test_bad_run_body_is_422(tmp_path, body):
    c = make_client(api_key=API_KEY, swarm_backend="demo", swarm_audit_path=str(tmp_path / "l.jsonl"))
    r = c.post("/runs", json=body, headers=H)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_request"


def test_human_approval_flow(tmp_path, monkeypatch):
    audit = AuditLog(tmp_path / "b.jsonl")
    monkeypatch.setattr(app_module, "build_swarm", lambda s: Swarm(FakeLLM(irreversible=True), audit))
    c = make_client(api_key=API_KEY)
    run = c.post("/runs", json={"goal": "Sign a lease"}, headers=H).json()
    assert run["status"] == "awaiting_approval"
    d = c.post(f"/runs/{run['id']}/decision", json={"approve": True}, headers=H).json()
    assert d["status"] == "approved" and d["decided_by"] == "human"
    assert c.post(f"/runs/{run['id']}/decision", json={"approve": True}, headers=H).status_code == 409
    events = [json.loads(line)["event"] for line in audit.path.read_text().splitlines()]
    assert events == ["run_started", "run_finished", "human_decision"] and audit.verify()
