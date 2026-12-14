"""Regression tests for the full-system audit of 2026-12-12 (docs/AUDIT_2026-12-12.md). One test per finding."""

from __future__ import annotations

import copy
import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from engine.plumbing.clock import IST


def test_c1_risk_recheck_never_advances_the_analysis_state(tmp_path: Path, monkeypatch: Any) -> None:
    """C1: the approval's plan re-check runs on the code-loop thread; it must read, not step, the stateful engines
    (direction / lifecycle / regime hysteresis, ORB day state, router record) that the agent thread owns."""
    from tests.unit.test_agents import runtime
    from tests.unit.test_daytype_orb import _orb_view

    now = dt.datetime(2026, 12, 14, 9, 35, 20, tzinfo=IST)
    rt = runtime(tmp_path)
    rt.orch.day = now.date()
    rt.orch.orb_ctx = {"atr_d": 200.0, "slot_vol": {"09:30": 2000.0}, "prior_closes": [], "sigma_1m": 4.0,
                       "sessions": 14}  # fmt: skip
    view = _orb_view(now)
    rt.orch._plans(view, now)  # the agent thread's cycle: state is computed here
    before = (copy.deepcopy(rt.orch.orb_state), copy.deepcopy(rt.orch.router), rt.orch.direction,
              rt.orch.lifecycle_eng.__dict__.copy())  # fmt: skip

    def boom(*_a: Any, **_k: Any) -> None:
        raise AssertionError("the re-check stepped the price-state engines")

    monkeypatch.setattr(rt.orch, "_price_state", boom)
    plans = rt.orch._plans(view, now + dt.timedelta(seconds=1), recheck=True)
    assert plans  # the re-check still sees the plans
    assert rt.orch.orb_state == before[0]
    assert rt.orch.router == before[1]
    assert rt.orch.direction is before[2]
    assert rt.orch.lifecycle_eng.__dict__ == before[3]


def test_m2_think_uses_one_view_for_analysis_and_health(tmp_path: Path) -> None:
    """M2: the desks' data health handed to the orchestrator describes the same view the cycle analyses."""
    from tests.unit.test_agents import runtime, view

    now = dt.datetime(2026, 12, 14, 10, 0, 0, tzinfo=IST)
    rt = runtime(tmp_path)
    seen: dict[str, Any] = {}

    def spy(now_: dt.datetime, v: Any, armed: bool, health: Any, *_a: Any) -> None:
        seen["view"], seen["health"] = v, health

    rt.orch.think = spy  # type: ignore[method-assign]
    rt.view = view(now)
    rt.think(now)
    assert seen["view"] is rt.view
    assert seen["health"] == dict((rt.view.get("live") or {}).get("desks") or {})


@pytest.mark.parametrize("missing", [True])
def test_m2_no_view_fails_every_desk(tmp_path: Path, missing: bool) -> None:
    from tests.unit.test_agents import runtime

    rt = runtime(tmp_path)
    seen: dict[str, Any] = {}
    rt.orch.think = lambda now_, v, armed, health, *_a: seen.update(h=health)  # type: ignore[method-assign]
    rt.view = None
    rt.think(dt.datetime(2026, 12, 14, 10, 0, tzinfo=IST))
    assert seen["h"]
    assert all(not h.get("ok", True) for h in seen["h"].values())


def test_trace_links_snapshot_decision_approval_and_order(tmp_path: Path) -> None:
    """The decision trace: one trace id (the snapshot) through CYCLE → DECISION → RISK → ORDER, ids chained, every
    enqueued decision processed, stage latencies recorded."""
    import json

    from tests.unit.test_agents import brief_reply, runtime
    from tests.unit.test_daytype_orb import _orb_view

    def reply(m: str, system: str, u: str) -> dict[str, Any]:
        if "STRATEGIES AGENT" in system:
            return {"setup_valid": False, "strategy": None, "direction": "NEUTRAL", "confidence": 30, "quality": "C",
                    "mandatory_conditions": [], "supporting_evidence": [], "contradictory_evidence": [],
                    "contradiction_explanation": None, "thesis": "no level setup"}  # fmt: skip
        return brief_reply(m, system, u)

    now = dt.datetime(2026, 12, 14, 9, 35, 20, tzinfo=IST)
    rt = runtime(tmp_path, reply)
    rt.orch.tracer.directory = tmp_path / "trace"
    rt.orch.day = now.date()
    rt.orch.orb_ctx = {"atr_d": 200.0, "slot_vol": {"09:30": 2000.0}, "prior_closes": [], "sigma_1m": 4.0,
                       "sessions": 14}  # fmt: skip
    rt.view = _orb_view(now)
    rt.think(now)
    rt.tick(now)
    assert rt.book.position is not None
    ev = [json.loads(x) for x in (tmp_path / "trace" / "2026-12-14.jsonl").read_text().splitlines()]
    kinds = [e["kind"] for e in ev]
    assert kinds[:4] == ["CYCLE", "DECISION", "RISK", "ORDER"]
    assert len({e["trace_id"] for e in ev[:4]}) == 1  # one snapshot id through the chain
    d, r, o = ev[1], ev[2], ev[3]
    assert r["decision_id"] == d["decision_id"]
    assert o["approval_id"] == r["approval_id"]
    assert o["filled"] > 0
    assert not o["duplicate"]
    # the market-data → desk → view → agent leg rides on the same trace id (owner 2026-12-14)
    inp = ev[0]["inputs"]
    assert {"newest_record", "view_written", "orderbook_received", "option_chain", "ingest_to_view_ms",
            "view_to_agent_ms"} <= set(inp)  # fmt: skip
    s = rt.orch.tracer.summary()
    assert s["integrity"]["decisions_enqueued"] == s["integrity"]["decisions_processed"] == 1
    assert s["integrity"]["decisions_lost"] == 0
    for stage in ("plans", "mrtie", "selection", "specialists", "strategies_agent", "decision", "risk_review",
                  "order", "decision_to_risk_ms"):  # fmt: skip
        assert s["latency_ms"][stage]["n"] >= 1, stage


def test_tracer_percentiles() -> None:
    from agents.trace import pct

    xs = [float(i) for i in range(1, 101)]
    assert pct(xs, 50) == 50.0
    assert pct(xs, 95) == 95.0
    assert pct(xs, 99) == 99.0
    assert pct([], 50) is None


def test_m3_exit_costs_do_not_charge_the_spread_twice(tmp_path: Path) -> None:
    """M3: a PAPER sell fills at the bid (the spread is in the price); the booked cost is the fee schedule only."""
    from agents.risk import Quote
    from engine.opt.economics import round_trip_cost
    from tests.unit.test_agents import runtime

    now = dt.datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    rt = runtime(tmp_path)
    sup = rt.orch.supervisor
    pos = {"trade_id": "T1", "symbol": "NSE:NIFTY-CE", "side": "CE", "strike": 25500.0, "lots": 1, "units": 65,
           "entry": 100.0, "stop": 80.0, "target": 130.0, "opened": now.isoformat(),
           "mgmt": {"state": "OPEN"}}  # fmt: skip
    rt.book.st["position"] = pos
    rt.broker.st["positions"]["NSE:NIFTY-CE"] = 65  # the broker holds what the book holds
    q = Quote("NSE:NIFTY-CE", 25500.0, "CE", bid=109.0, ask=111.0, ltp=110.0, age_sec=0.0, ask_qty5=5000)
    sup._sell(pos, 1, "TARGET", q, now)
    t = rt.book.st["trades_today"][-1]
    assert t["exit"] == 109.0
    assert t["costs"] == pytest.approx(round_trip_cost(100.0, 109.0, 65, 0.0, rt.guard.cost), abs=0.01)


def test_h1_slow_analysis_cycle_decides_no_trade(tmp_path: Path, monkeypatch: Any) -> None:
    """H1: when the analysis cycle takes longer than decision_max_cycle_sec the entry becomes NO_TRADE and nothing
    is queued for risk approval (stale evidence never reaches execution)."""
    from dataclasses import replace

    from tests.unit.test_agents import brief_reply, runtime
    from tests.unit.test_daytype_orb import _orb_view

    def reply(m: str, system: str, u: str) -> dict[str, Any]:
        if "STRATEGIES AGENT" in system:
            return {"setup_valid": False, "strategy": None, "direction": "NEUTRAL", "confidence": 30, "quality": "C",
                    "mandatory_conditions": [], "supporting_evidence": [], "contradictory_evidence": [],
                    "contradiction_explanation": None, "thesis": "no level setup"}  # fmt: skip
        return brief_reply(m, system, u)

    now = dt.datetime(2026, 12, 14, 9, 35, 20, tzinfo=IST)
    rt = runtime(tmp_path, reply)
    rt.orch.s = replace(rt.orch.s, decision_max_cycle_sec=0.0)  # every cycle is "too slow"
    rt.orch.day = now.date()
    rt.orch.orb_ctx = {"atr_d": 200.0, "slot_vol": {"09:30": 2000.0}, "prior_closes": [], "sigma_1m": 4.0,
                       "sessions": 14}  # fmt: skip
    rt.view = _orb_view(now)
    rt.think(now)
    rt.tick(now)
    dec = rt.orch.decision or {}
    assert dec.get("decision") == "NO_TRADE"
    assert dec.get("rejected_decision") == "LONG"
    assert rt.book.position is None
    assert rt.orch.tracer.counters["decisions_rejected_slow_cycle"] == 1
    assert rt.orch.tracer.counters.get("decisions_enqueued", 0) == 0


def test_h2_unreadable_command_queue_blocks_entries_without_flattening(tmp_path: Path) -> None:
    """H2: a database blip (command queue unreadable) must not be read as the owner's STOP: no forced sale."""
    from tests.unit.test_agents import runtime

    now = dt.datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    rt = runtime(tmp_path)
    rt.set_armed(True, now)
    pos = {"trade_id": "T1", "symbol": "NSE:NIFTY-CE", "side": "CE", "strike": 25500.0, "lots": 1, "units": 65,
           "entry": 100.0, "stop": 80.0, "target": 130.0, "opened": now.isoformat(),
           "mgmt": {"state": "OPEN"}}  # fmt: skip
    rt.book.st["position"] = pos
    rt.set_armed(None, now + dt.timedelta(seconds=5))
    assert rt.armed is False  # no new entries
    assert rt.book.position is pos  # nothing sold
    assert any(a["kind"] == "COMMAND_QUEUE_UNREADABLE" for a in rt.alerts)
    rt.set_armed(True, now + dt.timedelta(seconds=10))  # readable again, START still newest
    assert rt.armed is True
    assert rt.book.position is pos


def test_veto_scorecard_matches_simulated_trades_to_agent_cycles(tmp_path: Path) -> None:
    import json

    from tools.agents_replay import veto_scorecard

    tr = tmp_path / "t.jsonl"
    ev = [
        {"ts": "2026-12-08T09:40:00+05:30", "kind": "CYCLE", "trace_id": "S1", "live_plans": ["sweep_reversal"]},
        {"ts": "2026-12-08T09:40:01+05:30", "kind": "DECISION", "trace_id": "S1", "decision": "NO_TRADE",
         "why": ["stage 5: strategies agent: no valid setup"]},
        {"ts": "2026-12-08T11:00:00+05:30", "kind": "CYCLE", "trace_id": "S2", "live_plans": ["retest_entry"]},
        {"ts": "2026-12-08T11:00:01+05:30", "kind": "DECISION", "trace_id": "S2", "decision": "LONG", "why": []},
    ]  # fmt: skip
    tr.write_text("\n".join(json.dumps(e) for e in ev))
    items = [
        {"kind": "SIGNAL", "strategy": "sweep_reversal", "signal_ts": "2026-12-08T09:41:00+05:30", "status": "TARGET",
         "pnl_net": 3000.0},
        {"kind": "SIGNAL", "strategy": "retest_entry", "signal_ts": "2026-12-08T11:01:00+05:30", "status": "STOP",
         "pnl_net": -1200.0},
        {"kind": "SIGNAL", "strategy": "vp_ib_extension", "signal_ts": "2026-12-08T13:00:00+05:30", "status": "STOP",
         "pnl_net": -800.0},
        {"kind": "SIGNAL", "strategy": "x", "signal_ts": "2026-12-08T14:00:00+05:30", "status": "OPEN"},
    ]  # fmt: skip
    out, card = veto_scorecard(items, tr)
    assert [o["agents_verdict"] for o in out] == ["VETOED", "DECIDED_ENTRY", "NOT_EVALUATED"]
    assert card["vetoed_winners"] == 1
    assert card["vetoed_winners_pnl"] == 3000.0
    assert card["decided_entry"] == 1
    assert card["not_evaluated"] == 1
    assert out[0]["source"] == "LIVE_SIM"
    assert "no valid setup" in out[0]["agents_reason"]


def test_m5_a_refiring_setup_is_the_same_opportunity() -> None:
    """M5: a plan re-firing at the same level with a new signal time does not start a new model cycle."""
    from agents.orchestrator import _opportunity_key

    a = {"strategy": "sweep_reversal", "side": "CE", "level_price": 25788.0, "signal_ts": "09:40:02"}
    b = {**a, "level_price": 25790.5, "signal_ts": "09:40:47"}  # same level within rounding, new signal time
    c = {**a, "level_price": 25850.0}  # a different level: a new opportunity
    d = {**a, "side": "PE"}
    assert _opportunity_key(a) == _opportunity_key(b)
    assert _opportunity_key(a) != _opportunity_key(c)
    assert _opportunity_key(a) != _opportunity_key(d)
    assert _opportunity_key({"strategy": "flow_ofi_thin_book", "side": "CE", "level_price": None})[2] == "-"


def test_journal_mode_follows_the_broker_that_fills(tmp_path: Path) -> None:
    """Owner 2026-12-14: paper AND live trades are journalled; every journal row was hard-coded PAPER before."""
    import json

    from agents.broker import LiveBroker, PaperBroker
    from agents.risk import Quote
    from agents.supervisor import Supervisor
    from tests.unit.test_agents import runtime
    from tools.journal_backfill import rows_for, trades_from

    rt = runtime(tmp_path)
    sup = rt.orch.supervisor
    assert isinstance(rt.broker, PaperBroker)
    assert sup.mode == "PAPER"
    assert sup.fill_model == "PAPER_V1"
    live = Supervisor(sup.cfg, sup.s, sup.guard, rt.book, LiveBroker(), sup.store, sup.lot, sup.alert)
    assert live.mode == "LIVE"
    assert live.fill_model == "BROKER_FILL"
    assert rt.book.mode == "LIVE"  # the book's FILL rows carry the same mode
    rt.book.mode = "PAPER"
    now = dt.datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    pos = {"trade_id": "T2", "symbol": "NSE:NIFTY2612225500CE", "side": "CE", "strike": 25500.0, "lots": 1,
           "units": 65, "entry": 100.0, "stop": 80.0, "target": 130.0, "opened": now.isoformat(),
           "mgmt": {"state": "OPEN"}}  # fmt: skip
    rt.book.st["position"] = pos
    rt.broker.st["positions"][pos["symbol"]] = 65
    q = Quote(pos["symbol"], 25500.0, "CE", bid=109.0, ask=111.0, ltp=110.0, age_sec=0.0, ask_qty5=5000)
    sup._sell(pos, 1, "TARGET", q, now)
    rows = [json.loads(x) for x in rt.book.journal.read_text().splitlines()]
    assert {r["mode"] for r in rows if r.get("event", "").startswith("FILL")} == {"PAPER"}
    t = {
        "buy": {**pos, "mode": "LIVE", "expiry": "2026-12-22"},
        "sell": {"closed": now.isoformat(), "lots": 1, "exit": 109.0, "pnl": 500.0, "costs": 85.0},
        "parts": [],
    }
    x = rows_for(t, "h")
    assert x is not None
    assert x["trade"]["mode"] == "LIVE"
    assert trades_from([]) == []


def test_view_inputs_measures_ingest_and_handoff_delays() -> None:
    from agents.trace import view_inputs

    now = dt.datetime(2026, 12, 14, 10, 0, 5, tzinfo=IST)
    v = {"live": {"data_ts": "2026-12-14T10:00:03+05:30", "ts": "2026-12-14T10:00:04+05:30"},
         "orderbook": {"ts_receive": int(dt.datetime(2026, 12, 14, 10, 0, 2, tzinfo=IST).timestamp() * 1e9)},
         "options": {"snapshot_ts": "2026-12-14T09:59:59+05:30"}, "strategies": {"eval_ts": None}}  # fmt: skip
    x = view_inputs(v, now)
    assert x["ingest_to_view_ms"] == 1000
    assert x["view_to_agent_ms"] == 1000
    assert x["orderbook_received_age_ms"] == 3000
    assert x["option_chain_age_ms"] == 6000
    assert x["strategy_eval"] is None
    assert view_inputs(None, now)["view_to_agent_ms"] is None


def test_a_decision_that_fails_processing_is_traced_not_lost(tmp_path: Path, monkeypatch: Any) -> None:
    import json

    from tests.unit.test_agents import runtime

    rt = runtime(tmp_path)
    o = rt.orch
    o.tracer.directory = tmp_path / "trace"
    now = dt.datetime(2026, 12, 14, 10, 0, tzinfo=IST)

    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("forced")

    monkeypatch.setattr(o, "_approve_and_execute", boom)
    for i in range(2):
        o.queue.put({"decision": {"decision_id": f"D{i}"}, "setup": {}, "snapshot": {"id": "S1"}, "t_enq": None})
    o.tick(now, None, None, None, True, dt.time(9, 15), dt.time(15, 30))
    assert o.queue.qsize() == 0  # the second decision was still processed after the first failed
    assert o.tracer.summary()["integrity"]["decisions_failed"] == 2
    ev = [json.loads(x) for x in (tmp_path / "trace" / "2026-12-14.jsonl").read_text().splitlines()]
    assert [e["decision_id"] for e in ev if e["kind"] == "NOT_SENT"] == ["D0", "D1"]


def test_a_one_step_strike_shift_is_repriced_not_rejected() -> None:
    """Owner 2026-12-14 10:41: STRIKE_NOT_PLAN_STRIKE at 09:36 was a timing flaw (the delta band moved one strike)."""
    from agents.orchestrator import reprice_to_plan
    from agents.risk import RiskGuard  # noqa: F401  (the guard's strike check is unchanged)

    dec = {
        "decision": "SHORT",
        "decision_id": "D1",
        "plan": {
            "strategy": "flow_ofi_thin_book",
            "side": "PE",
            "strike": 26000.0,
            "entry_premium": 150.0,
            "stop_premium": 120.0,
            "target_premium": 200.0,
            "paid_premium": 160.0,
            "level_price": 25990.0,
        },
    }
    now_plan = {"strategy": "flow_ofi_thin_book", "side": "PE", "strike": 25950.0, "symbol": "NSE:NIFTY26D1525950PE",
                "entry_premium": 130.0, "stop_premium": 104.0, "target_premium": 175.0, "paid_premium": 139.0,
                "delta": 0.45}  # fmt: skip
    out, info = reprice_to_plan(dec, now_plan)
    assert info is not None
    assert info["from_strike"] == 26000.0
    assert info["to_strike"] == 25950.0
    assert out["plan"]["strike"] == 25950.0
    assert out["plan"]["stop_premium"] == 104.0  # the new strike's own premiums: sizing and R/R re-checked on them
    assert out["plan"]["level_price"] == 25990.0  # the opportunity (strategy, side, level) is the same one
    assert dec["plan"]["strike"] == 26000.0  # the original decision is not mutated
    for bad in (
        {**now_plan, "strike": 25900.0},  # two steps: the market ran — still rejected by Risk
        {**now_plan, "blocked": "NOT_AT_KEY_LEVEL"},
        {**now_plan, "side": "CE"},
        None,
    ):
        assert reprice_to_plan(dec, bad)[1] is None
    assert reprice_to_plan(dec, {**now_plan, "strike": 26000.0})[1] is None  # unchanged strike
