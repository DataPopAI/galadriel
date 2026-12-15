"""The mandatory entry gate (owner 2026-12-14 16:21): no new entry while the overall market direction is NEUTRAL,
unavailable, stale, unconfirmed, weak or contradictory; the strategy's own trigger must be current; at least one
specialist desk with data independent of the strategy's must confirm; the gate runs again at risk approval on the
state of that moment; an open position is never closed by it. Reconstructions of the 14 Dec 2026 paper trades."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from agents.decision import (
    MarketBias,
    decide,
    entry_gate,
    independent_support,
    overall_direction,
)
from agents.supervisor import exit_class
from tests.unit.market_pin import PinnedBias, market
from tests.unit.test_agents import NOW as RT_NOW
from tests.unit.test_agents import runtime, view
from tests.unit.test_orchestrator import NOW, PLAN, SNAP, rep, setup


# -- the overall market direction ------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("mkt", "bias", "code"),
    [
        (None, "BULLISH", "MARKET_DIRECTION_UNAVAILABLE"),
        ({"ts": (NOW - dt.timedelta(seconds=90)).isoformat(), "day": {"direction": "BULLISH", "confirmed": True,
                                                                     "strength": "STRONG"}}, "BULLISH",
         "MARKET_DIRECTION_STALE"),
        (market("NEUTRAL", NOW), "BULLISH", "MARKET_NEUTRAL"),
        (market("BULLISH", NOW, confirmed=False), "BULLISH", "MARKET_DIRECTION_UNCONFIRMED"),
        (market("BULLISH", NOW, strength="WEAK"), "BULLISH", "MARKET_DIRECTION_WEAK"),
        (market("BEARISH", NOW), "NEUTRAL", "MARKET_NEUTRAL"),  # 14 Dec trades 4-7: MRTIE BEARISH, desks NEUTRAL
        (market("BEARISH", NOW), "BEARISH_WEAKENING", "MARKET_DIRECTION_UNCONFIRMED"),  # trades 2-3
        (market("BULLISH", NOW), "BEARISH", "MARKET_DIRECTION_CONTRADICTED"),
    ],
)  # fmt: skip
def test_overall_direction_refuses_every_unusable_state(mkt: Any, bias: str, code: str) -> None:
    md = overall_direction(mkt, bias, NOW)
    assert md["status"] != "OK"
    assert md["code"] == code
    assert md["direction"] == "NEUTRAL"


def test_overall_direction_ok_only_when_mrtie_and_desks_agree() -> None:
    md = overall_direction(market("BEARISH", NOW), "BEARISH", NOW)
    assert (md["status"], md["direction"], md["code"]) == ("OK", "BEARISH", None)


# -- every entry path refuses a neutral market -------------------------------------------------------------
LONG3 = {a: rep(a, "LONG", 60) for a in ("orderbook", "options", "indicators")}


def test_agent_setup_path_refuses_neutral_market() -> None:
    d = decide(SNAP, LONG3, setup(), [PLAN], MarketBias("BULLISH"), NOW, market=market("NEUTRAL", NOW))
    assert d["decision"] == "NO_TRADE"
    assert d["reason_code"] == "MARKET_NEUTRAL"
    assert d["stages"]["1b_direction"] == "MARKET_NEUTRAL"
    # the same decision on a confirmed bullish market trades
    ok = decide(SNAP, LONG3, setup(), [PLAN], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))
    assert ok["decision"] == "LONG", ok["reasoning"]
    assert ok["market_direction"] == "BULLISH"
    assert ok["evidence_record"]["received_confirmations"]["independent"]


def test_selection_path_refuses_neutral_desks_even_with_mrtie_direction() -> None:
    plan = {**PLAN, "strategy": "vp_ib_extension", "family": "profile", "side": "PE", "selection_score": 66.5,
            "selection_regime": "TRANSITION", "signal_ts": NOW.isoformat()}  # fmt: skip
    neutral = {a: rep(a, "NEUTRAL", 30) for a in ("orderbook", "options", "indicators")}
    d = decide(SNAP, neutral, {"setup_valid": False}, [plan], MarketBias(), NOW, selected=plan,
               market=market("BEARISH", NOW))  # fmt: skip
    assert d["decision"] == "NO_TRADE"
    assert d["reason_code"] == "MARKET_NEUTRAL"


def test_trend_and_straddle_paths_refuse_neutral_market() -> None:
    trend = {**PLAN, "strategy": "trend_day_momentum", "trend": {"score": 0.8, "regime": "TREND"}}
    d = decide(SNAP, LONG3, {"setup_valid": False}, [trend], MarketBias("NEUTRAL"), NOW,
               market=market("BULLISH", NOW))  # fmt: skip
    assert d["decision"] == "NO_TRADE"
    assert d["reason_code"] == "MARKET_NEUTRAL"
    straddle = {"strategy": "straddle_coil", "side": "BOTH", "legs": [{"side": "CE"}, {"side": "PE"}]}
    s = {"setup_valid": True, "strategy": "straddle_coil", "direction": "NEUTRAL", "confidence": 65,
         "mandatory_conditions": []}  # fmt: skip
    neutral = {a: rep(a, "NEUTRAL", 40) for a in ("orderbook", "options", "indicators")}
    d2 = decide(SNAP, neutral, s, [straddle], MarketBias(), NOW, market=market("NEUTRAL", NOW))
    assert d2["decision"] == "NO_TRADE"
    assert d2["reason_code"] == "MARKET_NEUTRAL"


# -- level + confirmation, not level alone -----------------------------------------------------------------
def test_an_expired_strategy_trigger_is_not_an_entry() -> None:
    """14 Dec trades 2, 3, 5: flow_ofi_thin_book entered on a burst the Strategies agent called expired."""
    old = {**PLAN, "signal_ts": (NOW - dt.timedelta(seconds=240)).isoformat()}
    d = decide(SNAP, LONG3, setup(), [old], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))
    assert d["decision"] == "NO_TRADE"
    assert d["reason_code"] == "STRATEGY_TRIGGER_EXPIRED"
    assert "STRATEGY_TRIGGER_EXPIRED" in entry_gate(old, overall_direction(market("BULLISH", NOW), "BULLISH", NOW),
                                                    NOW)  # fmt: skip


def test_same_data_desk_is_not_an_independent_confirmation() -> None:
    """An order-flow strategy confirmed only by the Orderbook desk re-reading that flow is a circular consensus."""
    plan = {**PLAN, "family": "order_flow", "signal_ts": NOW.isoformat()}
    only_ob = {"orderbook": rep("orderbook", "LONG", 70), "options": rep("options", "NEUTRAL", 30),
               "indicators": rep("indicators", "NEUTRAL", 30)}  # fmt: skip
    assert independent_support("CE", plan, only_ob) == ([], ["orderbook"])
    d = decide(SNAP, only_ob, setup(), [plan], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))
    assert d["decision"] == "NO_TRADE"
    assert d["reason_code"] == "NO_INDEPENDENT_DESK_CONFIRMATION"
    with_ind = {**only_ob, "indicators": rep("indicators", "LONG", 50)}
    assert independent_support("CE", plan, with_ind)[0] == ["indicators"]


def test_a_blocked_plan_never_reaches_a_decision_on_any_path() -> None:
    blocked = {**PLAN, "blocked": "NOT_AT_KEY_LEVEL", "selection_score": 70.0}
    d = decide(SNAP, LONG3, {"setup_valid": False}, [blocked], MarketBias("BULLISH"), NOW, selected=blocked,
               market=market("BULLISH", NOW))  # fmt: skip
    assert d["decision"] == "NO_TRADE"
    assert d["reason_code"] == "PLAN_BLOCKED_NOT_AT_KEY_LEVEL"


# -- the gate again at risk approval; open positions are not closed by it ----------------------------------
def test_market_turning_neutral_between_decision_and_approval_sends_nothing(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    rt.think(RT_NOW)
    assert rt.orch.decision is not None
    assert rt.orch.decision["decision"] == "LONG", rt.orch.decision
    rt.orch.bias = PinnedBias("NEUTRAL")  # the desks went neutral before the risk review
    rt.tick(RT_NOW)
    assert rt.book.position is None
    assert rt.orch.risk["verdict"] == "REJECT"
    assert rt.orch.risk["reason"] == "MARKET_NEUTRAL"
    assert rt.orch.execution["status"] == "NOT_SENT"


def test_an_open_position_is_not_closed_because_the_market_turned_neutral(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    rt.think(RT_NOW)
    rt.tick(RT_NOW)
    assert rt.book.position is not None
    rt.orch.bias = PinnedBias("NEUTRAL")
    t = RT_NOW + dt.timedelta(seconds=20)
    rt.view = view(t)
    rt.think(t)
    rt.tick(t)
    assert rt.book.position is not None  # only the Structure Engine / management / risk rules close it


def test_queued_decisions_are_traced_not_sent_at_shutdown(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    rt.think(RT_NOW)
    assert rt.orch.queue.qsize() == 1
    assert rt.orch.drain_queue(RT_NOW, "SHUTDOWN_BEFORE_RISK_REVIEW") == 1
    assert rt.orch.tracer.counters["decisions_lost"] == 1
    rt.tick(RT_NOW)
    assert rt.book.position is None


def test_every_exit_reason_is_classified_and_unknown_is_unexplained() -> None:
    assert exit_class("STRUCTURE_BROKEN_5M") == "STRUCTURE_ENGINE"
    assert exit_class("STOP").startswith("HARD_STOP_LOSS")
    assert exit_class("BREAKEVEN_STOP").startswith("HARD_STOP_LOSS")
    assert exit_class("HARD_FLAT").startswith("RISK_LIMIT")
    assert exit_class("SOMETHING_NEW") == "UNEXPLAINED"


# -- the ORB keeps its own tested direction check (owner 2026-12-15 07:09) -----------------------------------
ORB_PLAN = {**PLAN, "strategy": "orb_15m_confirmed", "family": "price", "side": "CE"}


@pytest.mark.parametrize("mkt", [market("NEUTRAL", NOW), None])
def test_orb_trades_on_its_own_gate_before_mrtie_has_a_direction(mkt: Any) -> None:
    d = decide(SNAP, LONG3, {"setup_valid": False}, [ORB_PLAN], MarketBias("BULLISH"), NOW, market=mkt)
    assert d["decision"] == "LONG", d["reasoning"]
    assert str(d["stages"]["1b_direction"]).startswith("ORB_OWN_GATE")
    assert entry_gate(ORB_PLAN, overall_direction(mkt, "BULLISH", NOW), NOW, LONG3) == []


def test_orb_exemption_keeps_its_desk_check_and_block_and_covers_no_other_plan() -> None:
    short3 = {a: rep(a, "SHORT", 70) for a in ("orderbook", "options", "indicators")}
    d = decide(SNAP, short3, {"setup_valid": False}, [ORB_PLAN], MarketBias("BULLISH"), NOW,
               market=market("NEUTRAL", NOW))  # fmt: skip
    assert d["decision"] == "NO_TRADE"  # desks strongly against: the ORB's own specialist check refuses
    blocked = {**ORB_PLAN, "blocked": "FAKEOUT"}
    d = decide(SNAP, LONG3, {"setup_valid": False}, [blocked], MarketBias("BULLISH"), NOW,
               market=market("NEUTRAL", NOW))  # fmt: skip
    assert (d["decision"], d["reason_code"]) == ("NO_TRADE", "MARKET_NEUTRAL")
    assert entry_gate(blocked, overall_direction(market("NEUTRAL", NOW), "BULLISH", NOW), NOW, LONG3)
    other = {**PLAN, "strategy": "trend_day_momentum", "family": "price", "side": "CE"}
    assert "MARKET_NEUTRAL" in entry_gate(other, overall_direction(market("NEUTRAL", NOW), "BULLISH", NOW), NOW, LONG3)


# -- the fast trend read as the gate (owner 2026-12-15 10:56; agents/trend_read.py) ---------------------------------
def active(read: dict[str, Any], mrtie: str = "NEUTRAL", phase: str | None = None) -> dict[str, Any]:
    m = market(mrtie, NOW)
    if phase:
        m["lifecycle"]["current_lifecycle_phase"] = phase
    return {
        **m,
        "trend_gate": "ACTIVE",
        "trend_read": {
            "status": "OK",
            "p_up": 0.7,
            "p_balance": 0.2,
            "p_down": 0.1,
            "conviction": "EARLY",
            "late": False,
            "move": {},
            **read,
        },
    }


def test_active_gate_trades_the_early_read_while_mrtie_is_still_neutral() -> None:
    md = overall_direction(active({"direction": "UP"}), "NEUTRAL", NOW)
    assert (md["status"], md["direction"]) == ("OK", "BULLISH")  # MRTIE NEUTRAL, desks NEUTRAL: the read decides
    # the lifecycle's slow phases no longer block; the read's side does
    md = overall_direction(active({"direction": "UP"}, phase="BULLISH_TRANSITION"), "NEUTRAL", NOW)
    assert entry_gate({**PLAN, "side": "CE"}, md, NOW, LONG3) == []
    assert "AGAINST_TREND_READ" in entry_gate({**PLAN, "side": "PE"}, md, NOW, LONG3)
    # exhaustion still blocks
    md = overall_direction(active({"direction": "UP"}, phase="BULLISH_EXHAUSTION"), "NEUTRAL", NOW)
    assert "LIFECYCLE_EXHAUSTED_LATE_ENTRY" in entry_gate({**PLAN, "side": "CE"}, md, NOW, LONG3)


@pytest.mark.parametrize(("read", "bias", "code"), [
    ({"direction": "BALANCE"}, "BULLISH", "MARKET_NEUTRAL"),
    ({"direction": "UNCLEAR"}, "BULLISH", "MARKET_DIRECTION_UNCONFIRMED"),
    ({"direction": "UP", "late": True, "move": {"extension_atr": 1.2, "legs": 4, "age_min": 160}}, "BULLISH",
     "MARKET_TREND_LATE"),
    ({"direction": "UP"}, "BEARISH", "MARKET_DIRECTION_CONTRADICTED"),
    ({"status": "NO_DATA", "direction": None}, "BULLISH", "MARKET_DIRECTION_UNAVAILABLE"),
])  # fmt: skip
def test_active_gate_refusals(read: dict[str, Any], bias: str, code: str) -> None:
    md = overall_direction(active(read, "BULLISH"), bias, NOW)
    assert md["status"] != "OK"
    assert md["code"] == code


def test_record_mode_keeps_the_current_gate_and_logs_the_read() -> None:
    m = {**market("NEUTRAL", NOW), "trend_gate": "RECORD",
         "trend_read": {"status": "OK", "direction": "UP", "p_up": 0.8}}  # fmt: skip
    md = overall_direction(m, "BULLISH", NOW)
    assert md["code"] == "MARKET_NEUTRAL"  # unchanged behaviour
    assert md["trend_read"]["direction"] == "UP"  # recorded beside it


# -- the anti-flicker trend nowcast as the gate (owner 2026-12-15 23:43: "new model, if it passes") -------------------
def nowcast(nc: dict[str, Any], passed: bool = True, mrtie: str = "NEUTRAL") -> dict[str, Any]:
    return {**market(mrtie, NOW), "trend_gate": "NOWCAST",
            "trend_nowcast": {"status": "OK", "since": "09:31", "p_up": 0.7, "p_balance": 0.2, "p_down": 0.1,
                              "passed_history_test": passed, **nc}}  # fmt: skip


def test_nowcast_gate_follows_the_nowcast_when_its_model_passed() -> None:
    md = overall_direction(nowcast({"direction": "UP"}), "NEUTRAL", NOW)
    assert (md["status"], md["direction"], md["trend_gate_effective"]) == ("OK", "BULLISH", "ACTIVE")
    assert entry_gate({**PLAN, "side": "CE"}, md, NOW, LONG3) == []
    assert "AGAINST_TREND_NOWCAST" in entry_gate({**PLAN, "side": "PE"}, md, NOW, LONG3)
    md = overall_direction(nowcast({"direction": "BALANCE"}), "BULLISH", NOW)
    assert md["code"] == "MARKET_NEUTRAL"
    md = overall_direction(nowcast({"direction": "DOWN"}), "BULLISH", NOW)
    assert md["code"] == "MARKET_DIRECTION_CONTRADICTED"  # the specialists may still veto


def test_nowcast_gate_falls_back_to_record_when_the_model_did_not_pass() -> None:
    md = overall_direction(nowcast({"direction": "UP"}, passed=False), "BULLISH", NOW)
    assert md["trend_gate_effective"] == "RECORD"
    assert md["code"] == "MARKET_NEUTRAL"  # the unchanged RECORD rules (MRTIE NEUTRAL)
    assert md["trend_nowcast"]["direction"] == "UP"  # logged beside it


def test_orb_keeps_its_own_gate_under_the_nowcast() -> None:
    md = overall_direction(nowcast({"direction": "DOWN"}), "NEUTRAL", NOW)
    orb = {**PLAN, "strategy": "orb_15m_confirmed", "side": "CE"}
    assert "AGAINST_TREND_NOWCAST" not in entry_gate(orb, md, NOW, LONG3)
