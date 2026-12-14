"""MRTIE trend lifecycle (owner 2026-12-14 16:57): phases, transitions, fakeouts, pullback vs reversal, recovery,
persistence / rebuild, duplicate and out-of-order bars, eligibility and the entry gate."""

from __future__ import annotations

import datetime as dt
from typing import Any

from agents.decision import entry_gate, overall_direction
from agents.mrtie_lifecycle import LifecycleTracker, eligibility
from engine.plumbing.clock import IST
from tests.unit.market_pin import market

T0 = dt.datetime(2026, 12, 15, 9, 15, tzinfo=IST)
ATR5 = 2.0  # buffer 0.6, displacement 2.0
BULL = {
    "mrtie_direction": "BULLISH",
    "mrtie_confirmed": True,
    "order_flow": 0.2,
    "options": 0.1,
    "health": "CONTINUING",
}
NEUTRAL_EV = {"mrtie_direction": "NEUTRAL", "mrtie_confirmed": False, "order_flow": 0.0, "options": 0.0}


def bar(i: int, c: float, h: float | None = None, lo: float | None = None) -> dict[str, Any]:
    t = T0 + dt.timedelta(minutes=5 * i)
    return {"t": t.isoformat(), "o": c, "h": c + 0.5 if h is None else h, "l": c - 0.5 if lo is None else lo,
            "c": c, "v": 1000.0}  # fmt: skip


def run(tr: LifecycleTracker, closes: list[Any], ev: dict[str, Any] | Any, start: int = 0,
        b5: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:  # fmt: skip
    b5 = b5 if b5 is not None else []
    for k, x in enumerate(closes):
        b = bar(start + k, *x) if isinstance(x, tuple) else bar(start + k, x)
        b5.append(b)
        e = ev(start + k) if callable(ev) else ev
        tr.step(T0 + dt.timedelta(minutes=5 * (start + k + 1)), b5, ATR5, e)
    return b5


def phases(tr: LifecycleTracker) -> list[str]:
    return [h["phase"] for h in tr.history]


SIDEWAYS = [100, 101, 100, 100.5, 101.2, 100.2, 99.8, 100.6, 101.0, 100.4]
# a bullish staircase: impulse, pullback, impulse … (closed 5-minute bars, swings need 2 bars each side)
UP = [
    (103.0, 103.5, 100.8), (103.5, 104.0, 102.4), 105, 107, 108, 106.5, 105.5, 106, 108, 110, 111, 109.5, 108.5,
    109.5, 111.5, 113, 114, 112.5, 111.5, 112.5, 114.5, 116,
]  # fmt: skip


def test_sideways_to_bullish_transition_developing_established() -> None:
    tr = LifecycleTracker()
    b5 = run(tr, SIDEWAYS, NEUTRAL_EV)
    assert tr.s["phase"] == "SIDEWAYS"
    run(tr, UP, BULL, len(SIDEWAYS), b5)
    ph = phases(tr)
    assert ph[:4] == ["SIDEWAYS", "BULLISH_TRANSITION", "BULLISH_DEVELOPING", "BULLISH_ESTABLISHED"], ph
    assert tr.s["confirmed"] == "BULLISH"
    assert "BULLISH_CONTINUATION" in ph
    rep = tr.report(T0 + dt.timedelta(hours=3), BULL, None, "WITH")
    assert rep["confirmed_direction"] == "BULLISH"
    assert rep["trend_maturity"] in ("ESTABLISHED", "MATURE")
    assert eligibility(rep, "CE") == (None, rep["trend_maturity"] == "MATURE")
    assert eligibility(rep, "PE")[0] == "LIFECYCLE_AGAINST_DIRECTION"


def test_failed_breakout_returns_to_sideways_and_is_recorded_as_a_fakeout() -> None:
    tr = LifecycleTracker()
    b5 = run(tr, SIDEWAYS, NEUTRAL_EV)
    hi = tr.s["range"][0]
    run(tr, [(hi + 1.0, hi + 1.5, hi - 1.2), hi - 0.8, hi - 1.0, hi - 1.2], NEUTRAL_EV, len(SIDEWAYS), b5)
    ph = phases(tr)
    assert ph[-4:] == ["BULLISH_TRANSITION", "FAILED_BREAKOUT", "RETURN_TO_CONSOLIDATION", "SIDEWAYS"], ph
    assert tr.s["confirmed"] is None
    assert eligibility(tr.report(T0, NEUTRAL_EV, None), "PE")[0] == "LIFECYCLE_SIDEWAYS"


def test_a_breakout_against_order_flow_is_not_accepted() -> None:
    tr = LifecycleTracker()
    b5 = run(tr, SIDEWAYS, NEUTRAL_EV)
    hi = tr.s["range"][0]
    against = {**NEUTRAL_EV, "order_flow": -0.5}
    run(tr, [(hi + 1.0, hi + 1.5, hi - 1.2), (hi + 1.2, hi + 1.6, hi + 0.2)], against, len(SIDEWAYS), b5)
    assert tr.s["phase"] == "BULLISH_TRANSITION"  # beyond the level, but order flow conflicts: not accepted
    assert eligibility(tr.report(T0, against, None), "CE")[0] == "LIFECYCLE_TRANSITION_UNCONFIRMED"


def _established() -> tuple[LifecycleTracker, list[dict[str, Any]]]:
    tr = LifecycleTracker()
    b5 = run(tr, SIDEWAYS, NEUTRAL_EV)
    run(tr, UP, BULL, len(SIDEWAYS), b5)
    assert tr.s["confirmed"] == "BULLISH"
    return tr, b5


def test_a_price_only_break_is_weakening_not_a_reversal_then_recovery() -> None:
    tr, b5 = _established()
    prot = b5[-1]["c"]
    n = len(b5)
    flat = {**BULL, "order_flow": 0.0, "options": 0.0}
    run(tr, [prot - 6, prot - 6.5], flat, n, b5)  # through the protective swing, order flow / options neutral
    assert tr.s["phase"] == "BULLISH_WEAKENING", phases(tr)
    assert tr.s["confirmed"] == "BULLISH"  # a pullback does not change the confirmed direction
    # recovery: a new accepted high with order flow agreeing → continuation again
    up = [prot - 4, prot - 2, prot, prot + 2, prot + 4, prot + 5, prot + 3.5, prot + 3, prot + 4.5, prot + 6.5,
          prot + 7.5, prot + 8]  # fmt: skip
    run(tr, up, BULL, len(b5), b5)
    assert "BULLISH_CONTINUATION" in phases(tr)[phases(tr).index("BULLISH_WEAKENING") :], phases(tr)


def test_bullish_to_bearish_reversal_developing_then_confirmed_new_lifecycle() -> None:
    tr, b5 = _established()
    lid = tr.s["lifecycle_id"]
    top = b5[-1]["c"]
    bear = {"mrtie_direction": "BULLISH", "mrtie_confirmed": True, "order_flow": -0.4, "options": -0.2,
            "health": "FADING"}  # fmt: skip
    run(tr, [top - 7, top - 8], bear, len(b5), b5)
    assert tr.s["phase"] == "BEARISH_REVERSAL_DEVELOPING", phases(tr)
    rep = tr.report(T0 + dt.timedelta(hours=4), bear, None)
    assert rep["developing_direction"] == "BEARISH"
    assert rep["confirmed_direction"] == "BULLISH"  # not yet changed
    assert eligibility(rep, "PE")[0] == "LIFECYCLE_REVERSAL_DEVELOPING"  # no PE on a developing reversal
    down = [top - 6.5, top - 7.5, top - 9.5, top - 11, top - 12, top - 10.5, top - 9.8, top - 10.5, top - 12.5,
            top - 14, top - 15, top - 13.5, top - 13, top - 14.5, top - 16.5]  # fmt: skip
    run(tr, down, bear, len(b5), b5)
    assert "BEARISH_REVERSAL_CONFIRMED" in phases(tr), phases(tr)
    assert tr.s["confirmed"] == "BEARISH"
    assert tr.s["prev_confirmed"] == "BULLISH"
    assert tr.s["lifecycle_id"] != lid  # a new lifecycle; the old one is kept in the history
    assert any(h["lifecycle_id"] == lid for h in tr.history)


def test_duplicate_and_out_of_order_bars_never_move_the_state_and_rebuild_from_events() -> None:
    tr = LifecycleTracker()
    b5 = run(tr, SIDEWAYS, NEUTRAL_EV)
    events: list[dict[str, Any]] = []
    for k, c in enumerate(UP):
        b5.append(bar(len(SIDEWAYS) + k, *c) if isinstance(c, tuple) else bar(len(SIDEWAYS) + k, c))
        now = T0 + dt.timedelta(minutes=5 * (len(SIDEWAYS) + k + 1))
        events += tr.step(now, b5, ATR5, BULL)
        assert tr.step(now, b5, ATR5, BULL) == []  # the same bar again: nothing
        assert tr.step(now, b5[:-1], ATR5, BULL) == []  # an older bar: nothing
    keys = [e["event_key"] for e in events]
    assert len(keys) == len(set(keys))
    again = LifecycleTracker()
    again.reset(T0.date())
    again.load(events)
    assert again.s["phase"] == tr.s["phase"]
    assert again.s["confirmed"] == tr.s["confirmed"]
    assert [h["phase"] for h in again.history] == [h["phase"] for h in tr.history if h["ts"] >= events[0]["ts"]]


def test_sweep_of_the_range_is_recorded_without_a_transition() -> None:
    tr = LifecycleTracker()
    b5 = run(tr, SIDEWAYS, NEUTRAL_EV)
    hi = tr.s["range"][0]
    b5.append(bar(len(SIDEWAYS), hi - 0.2, h=hi + 1.5))
    ev = tr.step(T0 + dt.timedelta(minutes=5 * (len(SIDEWAYS) + 1)), b5, ATR5, NEUTRAL_EV)
    assert any(e["kind"] == "SWEEP" and e["side"] == "HIGH" for e in ev)
    assert tr.s["phase"] == "SIDEWAYS"


def test_entry_gate_reads_the_lifecycle() -> None:
    now = T0 + dt.timedelta(hours=2)
    reps = {a: {"direction": "LONG", "confidence": 50, "status": "SUCCESS"} for a in ("orderbook", "options")}
    plan = {"strategy": "x", "side": "CE", "family": "profile"}
    side_ok = market("BULLISH", now)
    assert entry_gate(plan, overall_direction(side_ok, "BULLISH", now), now, reps) == []
    sideways = {**side_ok, "lifecycle": {"current_lifecycle_phase": "SIDEWAYS"}}
    assert "LIFECYCLE_SIDEWAYS" in entry_gate(plan, overall_direction(sideways, "BULLISH", now), now, reps)
    weak = {**side_ok, "lifecycle": {"current_lifecycle_phase": "BULLISH_WEAKENING", "trend_maturity": "WEAKENING"}}
    one = {"orderbook": reps["orderbook"]}
    assert "LIFECYCLE_STRICTER_NEEDS_TWO_DESKS" in entry_gate(plan, overall_direction(weak, "BULLISH", now), now, one)
    assert entry_gate(plan, overall_direction(weak, "BULLISH", now), now, reps) == []
    assert "LIFECYCLE_UNAVAILABLE" in entry_gate(plan, overall_direction({**side_ok, "lifecycle": None}, "BULLISH",
                                                                         now), now, reps)  # fmt: skip


def test_the_bearish_lifecycle_mirrors_the_bullish_one() -> None:
    bear = {"mrtie_direction": "BEARISH", "mrtie_confirmed": True, "order_flow": -0.2, "options": -0.1,
            "health": "CONTINUING"}  # fmt: skip
    tr = LifecycleTracker()
    b5 = run(tr, [200 - x for x in SIDEWAYS], NEUTRAL_EV)
    run(
        tr,
        [(200 - x[0], 200 - x[2], 200 - x[1]) if isinstance(x, tuple) else 200 - x for x in UP],
        bear,
        len(SIDEWAYS),
        b5,
    )
    ph = phases(tr)
    assert ph[:4] == ["SIDEWAYS", "BEARISH_TRANSITION", "BEARISH_DEVELOPING", "BEARISH_ESTABLISHED"], ph
    assert tr.s["confirmed"] == "BEARISH"
    tr2 = LifecycleTracker()
    b = run(tr2, SIDEWAYS, NEUTRAL_EV)
    low = tr2.s["range"][1]
    run(tr2, [(low - 1.0, low + 2.5, low - 1.5), low + 0.8], NEUTRAL_EV, len(SIDEWAYS), b)
    assert phases(tr2)[-2:] == ["BEARISH_TRANSITION", "FAILED_BREAKDOWN"]


def test_a_stopped_thesis_needs_new_structure_before_the_same_side_again(tmp_path: Any) -> None:
    from tests.unit.test_agents import runtime

    rt = runtime(tmp_path)
    o = rt.orch
    closed = (T0 + dt.timedelta(hours=1)).isoformat(timespec="seconds")
    o.book.st["trades_today"] = [{"side": "CE", "reason": "STOP", "closed": closed}]
    o.mrtie.lifecycle.history = [{"ts": (T0 + dt.timedelta(minutes=30)).isoformat(timespec="seconds")}]
    assert o._thesis_block("CE") == "SAME_SIDE_THESIS_FAILED_NO_NEW_STRUCTURE"
    assert o._thesis_block("PE") is None
    o.mrtie.lifecycle.history.append({"ts": (T0 + dt.timedelta(hours=2)).isoformat(timespec="seconds")})
    assert o._thesis_block("CE") is None  # a lifecycle transition after the stop: new information
    o.book.st["trades_today"] = [{"side": "CE", "reason": "TARGET", "closed": closed}]
    o.mrtie.lifecycle.history = []
    assert o._thesis_block("CE") is None  # a target is not a failed thesis
