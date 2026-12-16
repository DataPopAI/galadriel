"""agents/prepare.py and its orchestrator wiring: early / developing flags prepare the side's plans in advance, warm
the desks and the Strategies agent, and re-review the prepared plans on the cycle the unchanged gate confirms."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace
from typing import Any

import pytest

from agents import orchestrator as orch
from agents.prepare import ASK_MIN_GAP_SEC, PREP_TTL_SEC, EntryPreparer

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
NOW = dt.datetime(2026, 12, 16, 10, 5, tzinfo=IST)
CE = {"strategy": "vwap_reclaim", "side": "CE", "strike": 26000.0, "entry_premium": 120.0, "stop_premium": 96.0,
      "target_premium": 168.0, "reward_risk": 2.0, "at_level": "R1 26068", "level_price": 26068.0,
      "blocked": "MARKET_DIRECTION_UNCONFIRMED"}  # fmt: skip
PE = {**CE, "strategy": "breakdown_pe", "side": "PE", "strike": 26000.0}


def _early(state: str, direction: str, ev: str = "ET-2026-12-16-3") -> dict[str, Any]:
    return {"state": state, "direction": direction, "trigger_price": 26012.0,
            "events": [{"event_id": ev, "state": state}]}  # fmt: skip


def _prep(p: EntryPreparer, early: dict[str, Any] | None, now: dt.datetime = NOW) -> dict[str, Any]:
    return p.update(now, early, [CE, PE], lambda x: {"ask": 121.0, "age_sec": 0.4},
                    lambda x, q: {"ok": True, "reason": "OK", "lots": 2})  # fmt: skip


def test_a_bullish_flag_prepares_only_the_ce_plans_with_levels_strike_and_sizing() -> None:
    st = _prep(EntryPreparer(), _early("POTENTIAL_BULLISH_TRANSITION", "BULLISH"))
    assert st["status"] == "PREPARED"
    assert st["side"] == "CE"
    assert [c["strategy"] for c in st["candidates"]] == ["vwap_reclaim"]
    c = st["candidates"][0]
    assert c["strike"] == 26000.0
    assert c["level_price"] == 26068.0
    assert c["sizing"]["lots"] == 2
    assert c["quote"]["ask"] == 121.0
    assert st["authorises_trades"] is False
    assert st["ready"] == []  # still blocked by the unconfirmed direction: prepared, not ready


def test_no_flag_or_consolidation_prepares_nothing() -> None:
    p = EntryPreparer()
    assert _prep(p, _early("POTENTIAL_CONSOLIDATION", "NEUTRAL"))["status"] == "IDLE"
    _prep(p, _early("BEARISH_DEVELOPING", "BEARISH"))
    assert _prep(p, {"state": "NO_SIGNIFICANT_CHANGE", "direction": "NEUTRAL"})["status"] == "ENDED"


def test_potential_to_developing_is_the_same_flag_and_asks_once() -> None:
    p = EntryPreparer()
    _prep(p, _early("POTENTIAL_BULLISH_TRANSITION", "BULLISH"))
    assert p.ask_due(NOW)
    p.asked(NOW)
    later = NOW + dt.timedelta(seconds=ASK_MIN_GAP_SEC + 5)
    e = _early("BULLISH_DEVELOPING", "BULLISH", "ET-2026-12-16-4")
    e["events"] = [{"event_id": "ET-2026-12-16-3", "state": "POTENTIAL_BULLISH_TRANSITION"},
                   {"event_id": "ET-2026-12-16-4", "state": "BULLISH_DEVELOPING"}]  # fmt: skip
    st = _prep(p, e, later)
    assert st["flag_key"] == "ET-2026-12-16-3"
    assert not p.ask_due(later)  # asked once per flag
    flip = _prep(p, _early("POTENTIAL_BEARISH_TRANSITION", "BEARISH", "ET-2026-12-16-9"), later)
    assert flip["side"] == "PE"
    assert p.ask_due(later)  # a new flag
    assert not p.ask_due(NOW + dt.timedelta(seconds=1))  # but never closer than ASK_MIN_GAP_SEC to the last ask


def test_confirmation_wakes_the_prepared_side_once_and_only_when_the_gate_is_ok() -> None:
    p = EntryPreparer()
    _prep(p, _early("BULLISH_DEVELOPING", "BULLISH"))
    assert p.confirmed_wake({"status": "WEAK", "direction": "NEUTRAL"}) == []
    assert p.confirmed_wake({"status": "OK", "direction": "BEARISH"}) == []
    woken = p.confirmed_wake({"status": "OK", "direction": "BULLISH"})
    assert [c["strategy"] for c in woken] == ["vwap_reclaim"]
    assert p.confirmed_wake({"status": "OK", "direction": "BULLISH"}) == []  # once per flag


def test_match_reports_the_lead_and_expires() -> None:
    p = EntryPreparer()
    _prep(p, _early("POTENTIAL_BULLISH_TRANSITION", "BULLISH"))
    m = p.match({"strategy": "vwap_reclaim", "side": "CE", "strike": 26050.0}, NOW + dt.timedelta(seconds=40))
    assert m is not None
    assert m["prepared_sec_before"] == 40.0
    assert m["strike_same"] is False  # re-priced at approval: the live plan is used, never the prepared one
    assert p.match(CE, NOW + dt.timedelta(seconds=PREP_TTL_SEC + 1)) is None
    assert p.match(PE, NOW) is None


class _Tr:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def count(self, k: str) -> None:
        pass

    def event(self, now: dt.datetime, kind: str, sid: Any, **kw: Any) -> None:
        self.events.append((kind, kw))


def _stub(early: dict[str, Any], reports: dict[str, Any]) -> SimpleNamespace:
    calls: dict[str, Any] = {"specialists": [], "asks": []}
    st = SimpleNamespace(
        market_state={"early": early}, prep=EntryPreparer(), prep_traced=None, tracer=_Tr(), reports=reports,
        bias=SimpleNamespace(state={}), seen_plans={orch._opportunity_key(CE), orch._opportunity_key(PE)},
        confirm_tries={}, calls=calls,
        _prep_quote=lambda view, p, now: {"ask": 121.0},
        _prep_size=lambda view, p, now, a, b, c: {"ok": True, "lots": 2, "reason": "OK"},
        _specialists=lambda *a, **k: calls["specialists"].append(k.get("only")),
        _strategies_payload=lambda view, plans, mem: {"trade_plans": []},
        _ask_strategies=lambda now, snap, payload, plans, any_live=True, early=False: calls["asks"].append(
            (early, payload.get("early_transition"))) or True,
    )  # fmt: skip
    return st


def _run(st: SimpleNamespace, block: str | None = None) -> None:
    orch.Orchestrator._prepare(st, NOW, {}, {"id": "S1"}, {}, set(), [CE, PE], block, dt.time(9, 20),  # type: ignore[arg-type]
                               dt.time(15, 0), True)  # fmt: skip


def test_orchestrator_prepares_warms_asks_and_wakes_on_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    fresh = {"ts": NOW.isoformat(), "status": "OK", "data_quality": "HIGH", "direction": "BULLISH",
             "confidence": 60, "valid_until": (NOW + dt.timedelta(seconds=10)).isoformat()}  # fmt: skip
    st = _stub(_early("POTENTIAL_BULLISH_TRANSITION", "BULLISH"), {a: dict(fresh) for a in orch.SPECIALISTS})
    monkeypatch.setattr(orch, "overall_direction", lambda ms, b, now: {"status": "WEAK", "direction": "NEUTRAL"})
    _run(st)
    assert st.market_state["early"]["preparation"]["status"] == "PREPARED"
    assert st.market_state["early"]["preparation"]["candidates"][0]["lots"] == 2
    assert [k for k, _ in st.tracer.events] == ["PREPARED"]
    assert st.calls["specialists"]  # reports expiring within the margin are refreshed in the background
    assert st.calls["asks"][0][0] is True  # the Strategies agent asked early, with the flag in its payload
    assert st.calls["asks"][0][1]["direction"] == "BULLISH"
    assert orch._opportunity_key(CE) in st.seen_plans  # not confirmed: nothing woken
    monkeypatch.setattr(orch, "overall_direction", lambda ms, b, now: {"status": "OK", "direction": "BULLISH"})
    _run(st)
    assert orch._opportunity_key(CE) not in st.seen_plans  # due for review on this cycle
    assert orch._opportunity_key(PE) in st.seen_plans  # the other side is untouched
    assert "PREPARED_WAKE" in [k for k, _ in st.tracer.events]
    assert len(st.calls["asks"]) == 1  # once per flag


def test_orchestrator_prepares_but_neither_warms_nor_wakes_while_entries_are_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    st = _stub(_early("BULLISH_DEVELOPING", "BULLISH"), {})
    monkeypatch.setattr(orch, "overall_direction", lambda ms, b, now: {"status": "OK", "direction": "BULLISH"})
    _run(st, block="DAILY_LOSS_LIMIT")
    assert st.market_state["early"]["preparation"]["status"] == "PREPARED"
    assert st.calls["asks"] == []
    assert st.calls["specialists"] == []
    assert orch._opportunity_key(CE) in st.seen_plans
