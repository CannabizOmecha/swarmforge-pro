"""The spend ledger kept in a Redis-compatible key-value store (Render Key Value).

fakeredis stands in for the real store; no network is used.
"""
from __future__ import annotations

import json

import fakeredis
import pytest

from swarmforge.budget import (BudgetExceeded, KeyValueLedgerStore, LedgerExists, LedgerUnavailable,
                               SpendLedger, render_ledger_doc)
from swarmforge.config import ConfigError, load_settings
from swarmforge.llm import Usage

OPUS = dict(daily_limit_usd=5.0, model="claude-opus-5-5", max_tokens_per_call=2_048)
KEY = "swarmforge:spend-ledger"


@pytest.fixture
def server():
    return fakeredis.FakeServer()


def client(server):
    return fakeredis.FakeRedis(server=server)


def ledger(server, **kw):
    return SpendLedger(**{**OPUS, **kw}, store=KeyValueLedgerStore("redis://x", client=client(server)))


def seed(server, spent=0.0, reserved=0.0, runs=0, generation=1):
    from datetime import datetime, timezone
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    client(server).set(KEY, render_ledger_doc(
        {"day": day, "spent": spent, "reserved": reserved, "runs": runs}, generation))


def test_missing_record_blocks_runs_and_setup_counts_the_day(server):
    led = ledger(server)
    assert led.snapshot()["usable"] is False and led.snapshot()["store"] == "key_value"
    with pytest.raises(LedgerUnavailable):
        led.reserve(1)
    led.initialise()
    assert led.snapshot()["spent_usd"] == pytest.approx(5.0)
    with pytest.raises(BudgetExceeded):
        led.reserve(1)
    with pytest.raises(LedgerExists):
        led.initialise()


def test_spend_survives_a_web_service_restart(server):
    seed(server)
    first = ledger(server)
    share = first.per_call_reservation()
    first.reserve(1)
    first.charge(Usage(output_tokens=100_000, model="claude-opus-5-5"), share)
    snap = ledger(server).snapshot()  # a new process, same store
    assert snap["usable"] and snap["spent_usd"] == pytest.approx(2.0) and snap["runs_today"] == 1


def test_open_reservation_at_a_crash_counts_as_spent(server):
    seed(server)
    held = ledger(server).reserve(2)  # process dies mid-run
    snap = ledger(server).snapshot()
    assert snap["spent_usd"] == pytest.approx(held, abs=1e-4) and snap["reserved_usd"] == 0


def test_a_second_writer_makes_the_other_process_pause(server):
    seed(server)
    old = ledger(server)       # e.g. the process from before a deploy
    new = ledger(server)       # the new process; its start-up write bumps the generation
    assert new.snapshot()["usable"]
    with pytest.raises(LedgerUnavailable, match="another process"):
        old.reserve(1)         # compare-and-set refuses to overwrite
    assert new.reserve(1) > 0  # the newest process keeps working


def test_record_wiped_by_a_store_restart_pauses_runs(server):
    seed(server)
    led = ledger(server)
    client(server).flushall()  # Render's free store keeps data in memory only
    with pytest.raises(LedgerUnavailable, match="disappeared"):
        led.reserve(1)
    led.initialise()           # set up again: today counts as spent
    assert led.snapshot()["spent_usd"] == pytest.approx(5.0)


def test_unreachable_store_fails_closed():
    class Down:
        def __getattr__(self, name):
            def fail(*a, **k):
                raise ConnectionError("store down")
            return fail

    led = SpendLedger(**OPUS, store=KeyValueLedgerStore("redis://x", client=Down()))
    snap = led.snapshot()
    assert snap["usable"] is False and "cannot be reached" in snap["problem"]
    with pytest.raises(LedgerUnavailable):
        led.reserve(1)


@pytest.mark.parametrize("raw", [b"{not json", b"", json.dumps({"version": 1, "state": {}}).encode()])
def test_damaged_record_fails_closed_and_is_left_untouched(server, raw):
    client(server).set(KEY, raw)
    led = ledger(server)
    assert led.snapshot()["usable"] is False
    with pytest.raises(LedgerExists):
        led.initialise()
    assert client(server).get(KEY) == raw


def test_charge_write_failure_keeps_the_charge_and_pauses(server):
    seed(server)
    led = ledger(server)
    share = led.per_call_reservation()
    led.reserve(1)
    client(server).set(KEY, b"tampered")
    led.charge(Usage(output_tokens=50_000, model="claude-opus-5-5"), share)
    snap = led.snapshot()
    assert snap["spent_usd"] == pytest.approx(1.0) and snap["usable"] is False


def test_ledger_url_setting_is_validated_and_kept_secret():
    base = {"SWARMFORGE_ENVIRONMENT": "test"}
    s = load_settings({**base, "SWARMFORGE_SPEND_LEDGER_URL": "redis://red-abc:6379"})
    assert "red-abc" not in repr(s)
    with pytest.raises(ConfigError):
        load_settings({**base, "SWARMFORGE_SPEND_LEDGER_URL": "http://example.com"})
    assert load_settings({**base, "SWARMFORGE_SPEND_LEDGER_URL": ""}).spend_ledger_url is None


def test_live_engine_uses_the_store_when_the_url_is_set(tmp_path, monkeypatch, server):
    from swarmforge import runs as runs_mod
    from swarmforge.llm import FakeLLM
    from swarmforge.runs import RunManager

    monkeypatch.setattr(runs_mod, "KeyValueLedgerStore",
                        lambda url: KeyValueLedgerStore(url, client=client(server)))
    s = load_settings({"SWARMFORGE_ENVIRONMENT": "test", "SWARMFORGE_ENGINE": "live",
                       "SWARMFORGE_AUDIT_PATH": str(tmp_path / "a.jsonl"),
                       "SWARMFORGE_SPEND_LEDGER_URL": "redis://red-abc:6379"})
    engine = RunManager(s, llm=FakeLLM(), env={})
    budget = engine.status()["budget"]
    assert budget["store"] == "key_value" and budget["usable"] is False
    assert "red-abc" not in json.dumps(engine.status())
