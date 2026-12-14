"""Hedged option buying (owner 2026-12-12 02:49): the long ATM straddle — plan, decision, two-leg sizing, two
orders, management on the combined bid, STOP, reconciliation."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from agents.decision import MarketBias, decide
from agents.straddle import STRATEGY_ID, step_structure, straddle_plan
from engine.plumbing.clock import IST
from shared.config import startup
from tests.unit.market_pin import market
from tests.unit.test_agents import runtime, view

CFG = startup()
NOW = dt.datetime(2026, 12, 4, 11, 0, 0, tzinfo=IST)
CE, PE = "NSE:NIFTY26D0825500CE", "NSE:X25500PE"


def sview(t: dt.datetime = NOW, ce: tuple[float, float] = (100.0, 101.0), pe: tuple[float, float] = (90.0, 91.0),
          ivp: float = 30.0, coil: bool = True) -> dict[str, Any]:  # fmt: skip
    v = view(t, bid=ce[0], ask=ce[1])
    v["quotes"][PE] = {"bid": pe[0], "ask": pe[1], "ltp": pe[0], "ts": (t - dt.timedelta(seconds=1)).isoformat()}
    for r in v["options"]["rows"]:
        r["expiry"] = "2026-12-08"
    v["vol_gate"] = {"effective_ivp": ivp}
    v["previous"] = [{"session_date": "2026-12-03", "high": 25800.0, "low": 25400.0}]  # 400-pt daily range
    flat = 25530.0
    v["bars"] = [{"t": (t - dt.timedelta(minutes=40 - i)).isoformat(), "o": flat, "h": flat + (5 if coil else 150),
                  "l": flat - 5, "c": flat, "v": 1000.0, "delta": 0.0} for i in range(40)]  # fmt: skip
    v["strategies"]["candidates"] = []
    v["orderbook"]["cvd"] = {"session": 0.0, "slope": 0.0}  # a balanced market: the whole-market read ≈ 0
    return v


def test_plan_conditions_and_blocks() -> None:
    p = straddle_plan(sview(), CFG, NOW, {"score": 0.05})
    assert p is not None
    assert p["strategy"] == STRATEGY_ID
    assert p["side"] == "BOTH"
    assert not p.get("blocked"), p["conditions"]
    assert p["entry_premium"] == 192.0  # 101 + 91
    assert p["stop_premium"] == 153.6
    assert p["target_premium"] == 249.6
    assert p["conditions"]["catalyst"].startswith("compression")
    assert straddle_plan(sview(ivp=70.0), CFG, NOW, {"score": 0.0})["blocked"] == "STRADDLE_CHEAP_IV"
    assert straddle_plan(sview(), CFG, NOW, {"score": 0.6})["blocked"] == "STRADDLE_TWO_SIDED"
    assert straddle_plan(sview(coil=False), CFG, NOW, {"score": 0.0})["blocked"] == "STRADDLE_CATALYST"
    late = NOW.replace(hour=14, minute=45)
    assert straddle_plan(sview(late), CFG, late, {"score": 0.0})["blocked"] == "STRADDLE_TIME"


def _rep(a: str, d: str, c: int) -> dict[str, Any]:
    return {"agent": a, "direction": d, "confidence": c, "data_quality": "HIGH", "status": "SUCCESS",
            "market_snapshot_id": "S1", "valid_until": (NOW + dt.timedelta(minutes=3)).isoformat()}  # fmt: skip


def test_decision_needs_a_market_without_direction() -> None:
    plan = straddle_plan(sview(), CFG, NOW, {"score": 0.0})
    assert plan is not None
    setup = {"setup_valid": True, "strategy": STRATEGY_ID, "direction": "NEUTRAL", "confidence": 65,
             "mandatory_conditions": [{"condition": "coil", "met": True}]}  # fmt: skip
    two = {a: _rep(a, "NEUTRAL", 40) for a in ("orderbook", "options", "indicators")}
    d = decide(
        {"id": "S1", "stale": False}, two, setup, [plan], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW)
    )
    assert d["decision"] == "STRADDLE", d["reasoning"]
    assert d["plan"]["legs"][0]["side"] == "CE"
    strong = {**two, "orderbook": _rep("orderbook", "LONG", 80)}
    d2 = decide(
        {"id": "S1", "stale": False}, strong, setup, [plan], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW)
    )
    assert d2["decision"] == "NO_TRADE"
    assert any("strongly directional" in r for r in d2["reasoning"])
    d3 = decide(
        {"id": "S1", "stale": False},
        two,
        {**setup, "direction": "LONG"},
        [plan],
        MarketBias("BULLISH"),
        NOW,
        market=market("BULLISH", NOW),
    )
    assert d3["decision"] == "NO_TRADE"


def test_two_leg_sizing_splits_capital_by_premium(tmp_path: Path) -> None:
    from agents.risk import Quote

    rt = runtime(tmp_path)
    plan = straddle_plan(sview(), CFG, NOW, {"score": 0.0})
    qce = Quote(CE, 25500, "CE", 100.0, 101.0, 100.5, 1.0, 0.5)
    qpe = Quote(PE, 25500, "PE", 90.0, 91.0, 90.5, 1.0, -0.5)
    v = rt.guard.check_structure(plan, qce, qpe, rt.book, NOW, rt.t_open, rt.t_close, True, 0.65)
    assert v.ok, v
    assert v.entry == 192.0
    assert v.detail["capital_split"] == {"CE": 0.526, "PE": 0.474}
    assert v.lots * 192.0 * 65 <= float(rt.book.st["capital"])  # both legs paid from the capital
    thin = Quote(PE, 25500, "PE", 90.0, 91.0, 90.5, 1.0, -0.5, ask_qty5=40)
    v2 = rt.guard.check_structure(plan, qce, thin, rt.book, NOW, rt.t_open, rt.t_close, True, 0.65)
    assert v2.reason == "OPTION_BOOK_THIN"


def _straddle_rt(tmp_path: Path) -> Any:
    def reply(_m: str, system: str, _u: str) -> dict[str, Any]:
        if "STRATEGIES AGENT" in system:
            return {
                "setup_valid": True,
                "strategy": STRATEGY_ID,
                "direction": "NEUTRAL",
                "confidence": 65,
                "mandatory_conditions": [{"condition": "coil", "met": True}],
                "thesis": "coil, cheap IV",
            }
        if "MEMORY AGENT" in system:
            return {"context": [], "warnings": [], "note": ""}
        return {"bias": "NEUTRAL", "conviction": 0.4, "key_levels": [], "evidence": ["balance"], "data_quality": "HIGH"}

    rt = runtime(tmp_path, responder=reply)
    v = sview()
    v["live"]["data_ts"] = NOW.isoformat()
    rt.view = v
    return rt


def test_full_straddle_cycle_and_management(tmp_path: Path) -> None:
    rt = _straddle_rt(tmp_path)
    rt.think(NOW)
    assert rt.orch.decision["decision"] == "STRADDLE", rt.orch.decision["reasoning"]
    rt.tick(NOW)
    pos = rt.book.position
    assert pos is not None, (rt.orch.risk, rt.orch.execution)
    assert pos["structure"] == "STRADDLE"
    assert [lg["side"] for lg in pos["legs"]] == ["CE", "PE"]
    assert pos["entry"] == 192.0
    units = int(pos["units"])
    assert rt.broker.positions() == {CE: units, PE: units}
    assert rt.book.entries_today() == 1
    # +20 % on the pair: breakeven, then a give-back trail
    t = NOW + dt.timedelta(minutes=5)
    v = sview(t, ce=(150.0, 151.0), pe=(80.5, 81.5))
    v["live"]["data_ts"] = t.isoformat()
    rt.view = v
    rt.tick(t)
    m = rt.book.position["smgmt"]
    assert m["be_done"]
    assert m["stop"] == round(230.5 * 0.9, 2)  # trail 10 % under the best 230.5
    # back down through the trail: both legs sold
    t2 = t + dt.timedelta(minutes=2)
    v2 = sview(t2, ce=(120.0, 121.0), pe=(85.0, 86.0))
    v2["live"]["data_ts"] = t2.isoformat()
    rt.view = v2
    rt.tick(t2)
    assert rt.book.position is None
    tr = rt.book.st["trades_today"][-1]
    assert tr["reason"] == "BREAKEVEN_STOP"
    assert tr["exit"] == 205.0
    assert rt.broker.positions() == {}


def test_straddle_stop_time_stop_and_owner_stop(tmp_path: Path) -> None:
    m = {"entry": 200.0, "stop": 160.0, "tp_frac": 0.3, "be_frac": 0.15, "trail_frac": 0.1, "time_stop_min": 30,
         "paid_frac": 0.1, "cost_unit": 2.0}  # fmt: skip
    hf = dt.time(15, 15)
    assert step_structure(dict(m), 159.0, NOW, hf, NOW) == ("CLOSE", "STOP")
    assert step_structure(dict(m), 261.0, NOW, hf, NOW) == ("CLOSE", "TARGET")
    assert step_structure(dict(m), 205.0, NOW + dt.timedelta(minutes=31), hf, NOW) == ("CLOSE", "TIME_STOP")
    assert step_structure(dict(m), 205.0, NOW + dt.timedelta(minutes=10), hf, NOW) == ("HOLD", "")
    rt = _straddle_rt(tmp_path)
    rt.think(NOW)
    rt.tick(NOW)
    assert rt.book.position is not None
    rt.set_armed(False, NOW + dt.timedelta(seconds=5))  # STOP: both legs out at once
    assert rt.book.position is None
    assert rt.book.st["trades_today"][-1]["reason"] == "STOPPED_BY_OWNER"
    assert rt.broker.positions() == {}


def test_a_leg_that_does_not_fill_unwinds_the_other(tmp_path: Path) -> None:
    rt = _straddle_rt(tmp_path)
    v = rt.view
    v["opt_depth"] = {PE: {"bid": 90.0, "ask": 91.0, "valid": True, "age_sec": 0.2, "ask_qty5": 0}}
    rt.think(NOW)
    rt.tick(NOW)
    assert rt.book.position is None
    assert rt.orch.risk["reason"] == "OPTION_BOOK_THIN"  # risk refuses before any order
    t = NOW + dt.timedelta(seconds=60)
    v2 = sview(t)
    v2["live"]["data_ts"] = t.isoformat()
    v2["opt_depth"] = {PE: {"bid": 90.0, "ask": 91.0, "valid": True, "age_sec": 0.2, "ask_qty5": 65}}
    rt.view = v2  # one lot rests on the put: both legs get one lot
    rt.orch.last_cycle = None
    rt.orch.seen_plans = set()
    rt.think(t)
    rt.tick(t)
    pos = rt.book.position
    assert pos is not None
    assert pos["lots"] == 1
    assert rt.broker.positions() == {CE: 65, PE: 65}


def test_a_refused_leg_unwinds_the_filled_one(tmp_path: Path) -> None:
    from agents.broker import Order

    rt = _straddle_rt(tmp_path)
    real = rt.broker.place

    def place(key: str, symbol: str, side: str, qty: int, lot: int, q: Any, now: dt.datetime) -> Order:  # noqa: PLR0917
        if symbol == PE and side == "BUY":
            o = Order(f"X{key}", key, symbol, side, qty, status="REJECTED", reason="EXCHANGE_REJECT")
            rt.broker.st["orders"][key] = o.__dict__
            return o
        return real(key, symbol, side, qty, lot, q, now)

    rt.broker.place = place  # type: ignore[method-assign]
    rt.think(NOW)
    rt.tick(NOW)
    assert rt.book.position is None
    assert rt.orch.execution["status"] == "LEG_FAILED_UNWOUND"
    assert rt.broker.positions() == {}  # the call that did fill was sold straight back
