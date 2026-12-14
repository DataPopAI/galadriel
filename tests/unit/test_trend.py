"""Trend-day engine (agents/trend.py) and its decision path (owner 2026-12-12 11:02: catch and ride big moves)."""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import replace
from typing import Any

import pytest

from agents.decision import MarketBias, decide
from agents.protocol import make_snapshot
from agents.trend import STRATEGY_ID, trend_plan, trend_state
from engine.plumbing.clock import IST
from shared.config import startup
from tests.unit.market_pin import market

CFG = startup()
NOW = dt.datetime(2026, 12, 14, 11, 0, tzinfo=IST)


def bars(path: list[float], delta: float = 300.0) -> list[dict[str, Any]]:
    t0 = NOW - dt.timedelta(minutes=len(path) + 1)
    out, prev = [], path[0]
    for i, c in enumerate(path):
        o = prev
        out.append({"t": (t0 + dt.timedelta(minutes=i)).isoformat(), "o": o, "h": max(o, c) + 2, "l": min(o, c) - 2,
                    "c": c, "v": 1000.0, "delta": delta if c >= o else -delta * 0.5, "forming": False})  # fmt: skip
        prev = c
    return out


def uptrend(base: float, k: float = 1.0, n: int = 45) -> list[float]:
    p, x = [], base
    for i in range(n):
        x += k * (3 if i % 7 not in (4, 5) else -4)
        p.append(round(x, 2))
    return p


def chop(base: float, n: int = 45, k: float = 1.0) -> list[float]:
    return [base + 8 * k * math.sin(i / 2.0) for i in range(n)]


@pytest.mark.parametrize(("base", "k"), [(18000.0, 0.7), (25500.0, 1.0), (52000.0, 2.0)])
def test_trend_regime_is_read_from_the_path_at_any_level(base: float, k: float) -> None:
    up = trend_state({"bars": bars(uptrend(base, k)), "indicators": {}})
    assert up["regime"] == "TREND_UP"
    assert up["score"] >= 0.55
    down = trend_state({"bars": bars([2 * base - x for x in uptrend(base, k)], -300.0), "indicators": {}})
    assert down["regime"] == "TREND_DOWN"
    flat = trend_state({"bars": bars(chop(base, k=k)), "indicators": {}})
    assert flat["regime"] == "NONE"
    assert flat["parts"]["er_part"] == 0  # a noisy path adds nothing, in either direction


def test_missing_delta_is_left_out_not_counted_as_neutral() -> None:
    st = trend_state({"bars": bars(uptrend(25500), delta=0.0), "indicators": {}})
    assert st["parts"]["delta_part"] is None
    assert st["regime"] == "TREND_UP"


def test_too_few_bars_is_no_regime() -> None:
    assert trend_state({"bars": bars(uptrend(25500, n=10))})["regime"] == "NONE"


def _tview(path: list[float], atr: float = 6.0) -> dict[str, Any]:
    from tests.unit.test_agents import view as aview

    v = aview(NOW, bid=100.0, ask=101.0)
    v["bars"] = bars(path)
    v["orderbook"].update(last_price=path[-1], atr_1m=atr)
    v["live"]["price"] = path[-1]
    v["indicators"] = {"vwap": sum(path) / len(path)}
    return v


def _pullback_path() -> list[float]:
    # a clean trend (ER ≈ 0.6), a 3-bar pullback toward the 20-bar EMA, then a bar closing above the prior high
    p = [25440 + 2.5 * i + (1.5 if i % 2 else 0) for i in range(40)]
    top = p[-1]
    return [*p, top - 2, top - 5, top - 6, top - 1]


def _session_path() -> list[float]:
    # the same trend from the 09:15 open (the day-type router needs the opening range): 60 bars before, then the
    # pullback path — 104 bars ending at NOW (11:00)
    pre = [25440 - 2.5 * (60 - i) + (1.5 if i % 2 else 0) for i in range(60)]
    return [*pre, *_pullback_path()]


def test_pullback_resumption_in_a_trend_makes_a_plan_with_a_structural_stop() -> None:
    v = _tview(_pullback_path())
    st = trend_state(v, 6.0)
    assert st["regime"] == "TREND_UP"
    p = trend_plan(v, CFG, NOW, st, [])
    assert p is not None
    assert p["trigger"] == "PULLBACK_RESUMPTION", p
    assert not p.get("blocked"), p
    assert p["side"] == "CE"
    assert p["invalidation"] < v["live"]["price"] - 1.5 * 6.0 + 0.01  # never inside the noise band
    assert p["management"]["t1_pts"] >= 1.5 * p["points_to_invalidation"] - 0.01
    assert p["management"]["t2_pts"] == pytest.approx(4 * p["points_to_invalidation"], abs=0.02)
    # cooldown and the day's cap
    assert trend_plan(v, CFG, NOW, st, [NOW - dt.timedelta(minutes=5)])["blocked"] == "TREND_COOLDOWN"
    three = [NOW - dt.timedelta(minutes=m) for m in (100, 80, 60)]
    assert trend_plan(v, CFG, NOW, st, three)["blocked"] == "MAX_TREND_ENTRIES_DAY"


def test_no_regime_no_plan_and_chasing_is_refused() -> None:
    assert trend_plan(_tview(chop(25500)), CFG, NOW) is None
    p = [25440 + 2.5 * i + (1.5 if i % 2 else 0) for i in range(40)]
    spike = [*p, p[-1] + 25, p[-1] + 50]  # a vertical burst far above the 20-bar EMA
    v = _tview(spike)
    plan = trend_plan(v, CFG, NOW)
    assert plan is not None
    assert plan["blocked"] == "EXTENDED_FROM_EMA9"


def _rep(direction: str, conf: float, sid: str, quality: str = "HIGH") -> dict[str, Any]:
    return {"direction": direction, "confidence": conf, "data_quality": quality, "status": "SUCCESS",
            "market_snapshot_id": sid, "valid_until": (NOW + dt.timedelta(seconds=120)).isoformat()}  # fmt: skip


def _decide(reports: dict[str, Any], setup: dict[str, Any] | None) -> dict[str, Any]:
    v = _tview(_pullback_path())
    plan = trend_plan(v, CFG, NOW)
    assert plan is not None
    assert not plan.get("blocked")
    v["live"]["data_ts"] = NOW.isoformat()
    snap = make_snapshot(v, NOW)
    reps = {a: {**r, "market_snapshot_id": snap["id"]} for a, r in reports.items()}
    return decide(snap, reps, setup, [plan], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))


def test_trend_entry_does_not_need_the_strategies_agent_but_the_specialists_can_stop_it() -> None:
    neutral = {a: _rep("NEUTRAL", 30, "") for a in ("orderbook", "options", "indicators")}
    no_setup = {"setup_valid": False, "thesis": "R1 absorption; flow two-sided"}
    # owner 2026-12-14 16:21: no desk with it = no confirmation (the price path alone never authorises an entry)
    d0 = _decide(neutral, no_setup)
    assert d0["decision"] == "NO_TRADE"
    assert d0["reason_code"] == "NO_INDEPENDENT_DESK_CONFIRMATION"
    # the Indicators desk reads the same price path as the trend engine: not independent
    assert _decide({**neutral, "indicators": _rep("LONG", 60, "")}, no_setup)["decision"] == "NO_TRADE"
    with_flow = {**neutral, "orderbook": _rep("LONG", 40, "")}
    d = _decide(with_flow, no_setup)
    assert d["decision"] == "LONG"
    assert d["strategy"] == STRATEGY_ID
    assert "did not choose it" in d["stages"]["5_trend"]["strategies_agent"]
    # the Orderbook agent against at a level is not a veto on its own (the Options desk confirms) …
    ob_against = {**neutral, "orderbook": _rep("SHORT", 65, ""), "options": _rep("LONG", 40, "")}
    assert _decide(ob_against, no_setup)["decision"] == "LONG"
    # … but the Indicators agent reading against the trend is
    ind_against = {**neutral, "indicators": _rep("SHORT", 70, "")}
    assert _decide(ind_against, no_setup)["decision"] == "NO_TRADE"
    # and so are the three specialists broadly against
    all_against = {a: _rep("SHORT", 55, "") for a in ("orderbook", "options", "indicators")}
    assert _decide(all_against, no_setup)["decision"] == "NO_TRADE"
    two_against = {**neutral, "orderbook": _rep("SHORT", 65, ""), "options": _rep("SHORT", 60, "")}
    assert _decide(two_against, no_setup)["decision"] == "NO_TRADE"


def test_a_valid_level_setup_from_the_strategies_agent_keeps_its_own_path() -> None:
    neutral = {a: _rep("NEUTRAL", 30, "") for a in ("orderbook", "options", "indicators")}
    other = {"setup_valid": True, "strategy": "sweep_reversal", "direction": "LONG", "confidence": 70}
    d = _decide(neutral, other)
    assert d["strategy"] != STRATEGY_ID or d["decision"] == "NO_TRADE"


def test_end_to_end_the_runtime_enters_the_trend_when_the_strategies_agent_declines(tmp_path: Any) -> None:
    from tests.unit.test_agents import brief_reply, runtime

    def reply(m: str, system: str, u: str) -> dict[str, Any]:
        if "STRATEGIES AGENT" in system:
            return {"setup_valid": False, "strategy": None, "direction": "NEUTRAL", "confidence": 20, "quality": "C",
                    "mandatory_conditions": [], "supporting_evidence": [], "contradictory_evidence": ["R1 absorption"],
                    "contradiction_explanation": None, "thesis": "two-sided tape at R1"}  # fmt: skip
        return brief_reply(m, system, u)

    rt = runtime(tmp_path, reply)
    rt.s = rt.orch.s = replace(rt.s, trend_mode="ACTIVE")
    v = _tview(_session_path())
    v["live"]["data_ts"] = NOW.isoformat()
    v["strategies"]["eval_ts"] = NOW.isoformat()
    rt.view = v
    rt.think(NOW)
    rt.tick(NOW)
    dec = rt.orch.decision or {}
    # the Strategies agent's refusal is advisory: the selection engine's pick goes on to the desks and Risk
    assert dec.get("decision") == "LONG", dec.get("reasoning")
    assert dec.get("strategy") == (rt.orch.selection.get("selected") or {}).get("strategy")
    assert "advisory" in " ".join(dec.get("reasoning") or []) or "did not choose" in " ".join(
        dec.get("reasoning") or []
    )
    pos = rt.book.position
    assert pos is not None
    if pos["strategy"] == STRATEGY_ID:
        assert rt.orch.trend_entries == [NOW]
        assert pos["mgmt"]["t2_fut"] - pos["mgmt"]["entry_fut"] == pytest.approx(
            4 * (pos["mgmt"]["entry_fut"] - pos["mgmt"]["stop_fut0"]), abs=0.05
        )


def test_shadow_mode_shows_the_trend_signal_but_never_trades(tmp_path: Any) -> None:
    from tests.unit.test_agents import runtime

    rt = runtime(tmp_path)
    assert rt.orch.s.trend_mode == "ACTIVE"  # owner 2026-12-12 21:05: nothing in shadow mode (paper)
    rt.s = rt.orch.s = replace(rt.s, trend_mode="SHADOW")  # the switch still works when set explicitly
    v = _tview(_session_path())
    v["live"]["data_ts"] = NOW.isoformat()
    tp = next(p for p in rt.orch._plans(v, NOW) if p["strategy"] == STRATEGY_ID)
    assert tp["blocked"] == "SHADOW_MODE"
    assert tp["shadow_signal"] is True


def test_router_blocks_the_trend_plan_without_a_trend_day(tmp_path: Any) -> None:
    from tests.unit.test_agents import runtime

    rt = runtime(tmp_path)
    rt.s = rt.orch.s = replace(rt.s, trend_mode="ACTIVE")
    v = _tview(_pullback_path())  # bars from 10:15 only: no opening range, no day type
    v["live"]["data_ts"] = NOW.isoformat()
    tp = next(p for p in rt.orch._plans(v, NOW) if p["strategy"] == STRATEGY_ID)
    assert str(tp["blocked"]).startswith("ROUTER:")
    assert rt.orch.router["day_type"]["type"] == "NO_OPENING_RANGE"
