"""Tests for the expert swarm engine ported from PR #8, its spend cap and its API routes.

No test calls a real model: ClaudeLLM is exercised with a stand-in client.
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from swarmforge.app import create_app
from swarmforge.audit import AuditLog
from swarmforge.budget import CONSERVATIVE_PRICE, BudgetExceeded, SpendLedger, cost_of
from swarmforge.config import ConfigError, load_settings
from swarmforge.llm import ClaudeLLM, FakeLLM, Usage, UsageError, strict_schema
from swarmforge.runs import RunManager
from swarmforge.schemas import Proposal, RunStatus, Verdict
from swarmforge.swarm import Swarm, calls_per_run
from tests.conftest import API_KEY, SyncASGIClient

EXPERTS = {"first_principles", "pragmatist", "contrarian", "safety_engineer", "user_advocate"}


def make_swarm(tmp_path, ledger=None, **kw):
    return Swarm(FakeLLM(**kw), AuditLog(tmp_path / "a.jsonl"), ledger=ledger, demo=True)


def settings(tmp_path, **env):
    base = {"SWARMFORGE_ENVIRONMENT": "test", "SWARMFORGE_API_KEY": API_KEY,
            "SWARMFORGE_AUDIT_PATH": str(tmp_path / "audit.jsonl")}
    base.update({f"SWARMFORGE_{k.upper()}": v for k, v in env.items()})
    return load_settings(base)


def api(tmp_path, llm=None, env=None, **cfg):
    s = settings(tmp_path, **cfg)
    engine = RunManager(s, llm=llm, env=env if env is not None else {})
    return SyncASGIClient(create_app(s, engine=engine)), engine


H = {"X-API-Key": API_KEY}


# ---- swarm logic (ported from PR #8) -----------------------------------------

def test_reversible_plan_completes(tmp_path):
    r = make_swarm(tmp_path).run("Validate demand for a reskilling newsletter")
    assert r.status == RunStatus.completed
    assert len(r.proposals) == 5 and r.chosen is not None and r.demo


def test_irreversible_plan_requires_human(tmp_path):
    assert make_swarm(tmp_path, irreversible=True).run("Launch paid ads").status == RunStatus.awaiting_approval


def test_partial_expert_failure_is_contained(tmp_path):
    r = make_swarm(tmp_path, fail_experts={"contrarian", "pragmatist"}).run("x")
    assert len([p for p in r.proposals if p.error]) == 2 and r.status == RunStatus.completed


def test_all_fail_reports_failure(tmp_path):
    r = make_swarm(tmp_path, fail_experts=EXPERTS).run("x")
    assert r.status == RunStatus.failed and r.error


@pytest.mark.parametrize("goal", ["", "   ", "x" * 5000])
def test_bad_goal_rejected(tmp_path, goal):
    with pytest.raises(ValueError):
        make_swarm(tmp_path).run(goal)


def test_invalid_judge_index_is_reported_honestly(tmp_path):
    r = make_swarm(tmp_path, judge_index=99).run("x")
    assert r.verdict.chosen_index in range(5)
    assert "was not on the slate" in r.verdict.why


def test_every_call_slot_is_settled(tmp_path):
    s = make_swarm(tmp_path, fail_experts={"contrarian"})
    s.run("x")
    assert s.take_charged_calls() == calls_per_run(5)
    s.run("y")
    s2 = make_swarm(tmp_path, fail_experts=EXPERTS)
    s2.run("z")
    assert s2.take_charged_calls() == calls_per_run(5)


def test_strict_schema_closes_objects():
    s = strict_schema(Proposal)
    assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])


# ---- audit log -----------------------------------------------------------------

def test_audit_chain_detects_tampering(tmp_path):
    s = make_swarm(tmp_path)
    s.run("a")
    s.run("b")
    assert s.audit.verify()
    lines = s.audit.path.read_text().splitlines()
    rec = json.loads(lines[0])
    rec["data"]["goal"] = "tampered"
    lines[0] = json.dumps(rec, sort_keys=True)
    s.audit.path.write_text("\n".join(lines) + "\n")
    assert not s.audit.verify()


def test_audit_corrupt_line_is_reported_not_raised(tmp_path):
    log = AuditLog(tmp_path / "c.jsonl")
    log.append("x", {})
    with log.path.open("a") as f:
        f.write("{not json\n")
    assert log.verify() is False
    AuditLog(log.path).append("y", {})  # appending after corruption still works


# ---- spend cap ------------------------------------------------------------------

def test_reservation_blocks_a_run_that_could_exceed_the_limit():
    ledger = SpendLedger(daily_limit_usd=1.0, model="claude-opus-5-5", max_tokens_per_call=16_000)
    per_call = ledger.per_call_reservation()
    assert per_call == pytest.approx((20_000 * 4 + 16_000 * 20) / 1e6)
    with pytest.raises(BudgetExceeded):
        ledger.reserve(11)


def test_charge_settles_actual_usage_and_frees_reservation():
    ledger = SpendLedger(daily_limit_usd=10.0, model="claude-opus-5-5", max_tokens_per_call=16_000)
    reserved = ledger.reserve(11)
    per_call = ledger.per_call_reservation()
    for _ in range(11):
        ledger.charge(Usage(input_tokens=1_000, output_tokens=1_000, model="claude-opus-5-5"), per_call)
    snap = ledger.snapshot()
    assert snap["spent_usd"] == pytest.approx(11 * (1_000 * 4 + 1_000 * 20) / 1e6)
    assert snap["reserved_usd"] == pytest.approx(0.0, abs=1e-9)
    assert reserved > snap["spent_usd"]


def test_fallback_and_unknown_models_are_priced_conservatively():
    u = Usage(output_tokens=1_000_000, model="claude-opus-5-5", fallback=True)
    assert cost_of(u) == pytest.approx(CONSERVATIVE_PRICE[1])
    assert cost_of(Usage(output_tokens=1_000_000, model="some-new-model")) == pytest.approx(CONSERVATIVE_PRICE[1])


def test_ledger_resets_each_utc_day():
    now = [time.mktime((2026, 12, 12, 23, 0, 0, 0, 0, 0))]
    ledger = SpendLedger(daily_limit_usd=5.0, model="claude-opus-5-5", max_tokens_per_call=2_048,
                         clock=lambda: now[0])
    ledger.charge(Usage(output_tokens=200_000, model="claude-opus-5-5"), 0)
    assert ledger.snapshot()["spent_usd"] == pytest.approx(4.0)
    now[0] += 2 * 86_400
    assert ledger.snapshot()["spent_usd"] == 0


# ---- ClaudeLLM with a stand-in client -----------------------------------------

class FakeAnthropicClient:
    def __init__(self, resp):
        self.resp, self.kwargs = resp, None
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.kwargs = kwargs
        return self.resp


def _resp(stop="end_turn", text=None, fallback=False):
    content = [SimpleNamespace(type="thinking", thinking=""),
               SimpleNamespace(type="text", text=text)] if text is not None else []
    iterations = [SimpleNamespace(type="fallback_message")] if fallback else []
    usage = SimpleNamespace(input_tokens=100, output_tokens=50, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0, iterations=iterations)
    return SimpleNamespace(stop_reason=stop, content=content, usage=usage, model="claude-opus-5-5",
                           stop_details=SimpleNamespace(category="cyber"))


VERDICT = {"chosen_index": 0, "why": "w", "next_step": "n", "success_metric": "m", "dissent": "d"}


def test_claude_llm_sends_expected_request():
    pytest.importorskip("anthropic")
    fake = FakeAnthropicClient(_resp(text=json.dumps(VERDICT)))
    llm = ClaudeLLM(model="claude-opus-5-5", effort="medium", max_tokens=8_000, client=fake)
    verdict, usage = llm.structured("sys", "prompt", Verdict)
    k = fake.kwargs
    assert verdict.why == "w" and usage.output_tokens == 50
    assert k["model"] == "claude-opus-5-5" and k["max_tokens"] == 8_000
    assert k["thinking"] == {"type": "adaptive"}
    assert k["output_config"]["effort"] == "medium"
    assert k["output_config"]["format"]["type"] == "json_schema"
    assert k["fallbacks"] == "default" and k["betas"] == ["server-side-fallback-2026-07-01"]


def test_claude_llm_without_fallback_sends_no_beta():
    pytest.importorskip("anthropic")
    fake = FakeAnthropicClient(_resp(text=json.dumps(VERDICT)))
    ClaudeLLM(model="claude-opus-5-5", effort="low", max_tokens=4_000, refusal_fallback=False,
              client=fake).structured("s", "p", Verdict)
    assert "fallbacks" not in fake.kwargs and "betas" not in fake.kwargs


@pytest.mark.parametrize("resp,match", [
    (_resp(stop="refusal"), "declined"),
    (_resp(stop="max_tokens"), "truncated"),
    (_resp(text="{not json"), "schema validation"),
    (_resp(text=json.dumps({"why": "missing fields"})), "schema validation"),
])
def test_claude_llm_failures_still_report_usage(resp, match):
    pytest.importorskip("anthropic")
    llm = ClaudeLLM(model="claude-opus-5-5", effort="low", max_tokens=4_000, client=FakeAnthropicClient(resp))
    with pytest.raises(UsageError, match=match) as info:
        llm.structured("s", "p", Verdict)
    assert info.value.usage.input_tokens == 100


def test_claude_llm_marks_fallback_usage():
    pytest.importorskip("anthropic")
    fake = FakeAnthropicClient(_resp(text=json.dumps(VERDICT), fallback=True))
    _, usage = ClaudeLLM(model="claude-opus-5-5", effort="low", max_tokens=4_000,
                         client=fake).structured("s", "p", Verdict)
    assert usage.fallback is True


# ---- configuration -----------------------------------------------------------------

def test_engine_settings_default_off_and_validate():
    s = load_settings({})
    assert s.engine == "off" and s.model == "claude-opus-5-5" and s.daily_spend_limit_usd == 5.0
    for bad in ({"SWARMFORGE_ENGINE": "turbo"}, {"SWARMFORGE_MODEL": "gpt-5"},
                {"SWARMFORGE_DAILY_SPEND_LIMIT_USD": "-1"}, {"SWARMFORGE_MAX_TOKENS_PER_CALL": "100"},
                {"SWARMFORGE_REFUSAL_FALLBACK": "maybe"}):
        with pytest.raises(ConfigError):
            load_settings(bad)


# ---- API routes -------------------------------------------------------------------

def wait_for(c, run_id, engine):
    assert engine.wait_idle()
    return c.get(f"/runs/{run_id}", headers=H).json()


def test_engine_off_by_default(tmp_path):
    c, _ = api(tmp_path)
    status = c.get("/engine").json()
    assert status["mode"] == "off" and status["available"] is False
    r = c.post("/runs", json={"goal": "x"}, headers=H)
    assert r.status_code == 503 and r.json()["error"]["code"] == "engine_unavailable"


def test_live_without_model_key_is_unavailable_not_crashing(tmp_path):
    c, _ = api(tmp_path, engine="live", env={})
    status = c.get("/engine").json()
    assert status["available"] is False and "ANTHROPIC_API_KEY" in status["reason"]
    assert c.post("/runs", json={"goal": "x"}, headers=H).status_code == 503


def test_runs_need_the_api_key(tmp_path):
    c, _ = api(tmp_path, engine="demo")
    assert c.post("/runs", json={"goal": "x"}).status_code == 401
    assert c.get("/runs/abc").status_code == 401
    assert c.post("/runs/abc/decision", json={"approve": True}).status_code == 401


def test_demo_run_end_to_end_with_approval(tmp_path):
    c, engine = api(tmp_path, llm=FakeLLM(irreversible=True), engine="demo")
    r = c.post("/runs", json={"goal": "Sign a lease"}, headers=H)
    assert r.status_code == 202 and r.json()["status"] == "running"
    run = wait_for(c, r.json()["id"], engine)
    assert run["status"] == "awaiting_approval" and len(run["proposals"]) == 5
    d = c.post(f"/runs/{run['id']}/decision", json={"approve": True, "note": "ok"}, headers=H)
    assert d.json()["status"] == "approved" and d.json()["decided_by"] == "human"
    again = c.post(f"/runs/{run['id']}/decision", json={"approve": True}, headers=H)
    assert again.status_code == 409
    assert c.get("/runs/nope", headers=H).status_code == 404
    assert c.get("/engine").json()["audit_intact"] is True


def test_run_input_is_validated_without_echo(tmp_path):
    c, _ = api(tmp_path, engine="demo")
    for body in ({"goal": ""}, {"goal": "x" * 5000}, {"goal": "x", "extra": "<b>evil</b>"}, {}):
        r = c.post("/runs", json=body, headers=H)
        assert r.status_code == 422 and "evil" not in r.text


def test_budget_exhausted_returns_429(tmp_path):
    c, _ = api(tmp_path, engine="demo", daily_spend_limit_usd="0")
    r = c.post("/runs", json={"goal": "x"}, headers=H)
    assert r.status_code == 429 and r.json()["error"]["code"] == "budget_exhausted"


def test_one_run_at_a_time(tmp_path):
    import threading

    gate = threading.Event()

    class SlowLLM(FakeLLM):
        def structured(self, system, prompt, schema):
            gate.wait(5)
            return super().structured(system, prompt, schema)

    c, engine = api(tmp_path, llm=SlowLLM(), engine="demo")
    first = c.post("/runs", json={"goal": "a"}, headers=H)
    assert first.status_code == 202
    second = c.post("/runs", json={"goal": "b"}, headers=H)
    assert second.status_code == 409 and second.json()["error"]["code"] == "engine_busy"
    gate.set()
    assert wait_for(c, first.json()["id"], engine)["status"] == "completed"


def test_crashing_run_is_marked_failed_and_releases_budget(tmp_path):
    class Boom(FakeLLM):
        def structured(self, system, prompt, schema):
            raise RuntimeError("secret internal detail")

    c, engine = api(tmp_path, llm=Boom(), engine="demo")
    rid = c.post("/runs", json={"goal": "a"}, headers=H).json()["id"]
    run = wait_for(c, rid, engine)
    assert run["status"] == "failed" and "secret" not in json.dumps(run)
    assert engine.ledger.snapshot()["reserved_usd"] == pytest.approx(0.0, abs=1e-9)


def test_stored_runs_are_bounded(tmp_path):
    c, engine = api(tmp_path, engine="demo", max_stored_runs="2")
    ids = []
    for g in ("a", "b", "c"):
        ids.append(c.post("/runs", json={"goal": g}, headers=H).json()["id"])
        engine.wait_idle()
    assert c.get(f"/runs/{ids[0]}", headers=H).status_code == 404
    assert c.get(f"/runs/{ids[2]}", headers=H).status_code == 200
