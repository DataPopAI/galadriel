"""Day-type router, 5-minute direction filter and the confirmed 5-minute ORB (agents/daytype.py, agents/orb.py;
owner 2026-12-12 15:22)."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from agents.daytype import bars5, bvc_buy_share, context_from_days, day_type, direction_5m, route
from agents.orb import live_checks, oi_baseline, orb_signal

D = dt.date(2026, 12, 14)


def minute_bars(path: list[float], vol: list[float] | None = None, start: dt.time = dt.time(9, 15)) -> list[dict]:
    t0 = dt.datetime.combine(D, start)
    out, prev = [], path[0]
    for i, c in enumerate(path):
        o = prev
        out.append({"t": t0 + dt.timedelta(minutes=i), "o": o, "h": max(o, c) + 1, "l": min(o, c) - 1, "c": c,
                    "v": (vol or [1000.0] * len(path))[i]})  # fmt: skip
        prev = c
    return out


def flat_days(n: int = 14, base: float = 26000.0) -> list[list[dict[str, Any]]]:
    days = []
    for k in range(n):
        p = [base + 30 * ((i // 20) % 2) + (i % 3) for i in range(375)]
        b = minute_bars(p)
        for x in b:
            x["t"] = x["t"] - dt.timedelta(days=n - k)
        days.append(b)
    return days


CTX = context_from_days(flat_days())


def test_bars5_only_closed_buckets() -> None:
    b = minute_bars([100.0 + i for i in range(12)])
    assert [x["t"].strftime("%H:%M") for x in bars5(b)] == ["09:15", "09:20"]  # 09:25 has 2 of 5 minutes
    now = dt.datetime.combine(D, dt.time(9, 30))
    assert len(bars5(b, now)) == 3  # the clock passed the bucket's end
    assert bars5(b)[0]["h"] == max(x["h"] for x in b[:5])


def test_direction_filter_needs_vwap_side_and_ema_order() -> None:
    up = bars5(minute_bars([26000.0 + 2 * i for i in range(60)]))
    assert direction_5m(up, 26010.0)["dir"] == 1
    assert direction_5m(up, 26500.0)["dir"] == 0  # below VWAP: no direction
    dn = bars5(minute_bars([26000.0 - 2 * i for i in range(60)]))
    assert direction_5m(dn, 25990.0)["dir"] == -1


@pytest.mark.parametrize("base", [18000.0, 26000.0, 52000.0])
def test_day_type_trend_range_wide_open_at_any_level(base: float) -> None:
    trend = bars5(minute_bars([base + (i % 5) - 2 if i < 5 else base + 3 * i for i in range(60)]))
    assert day_type(trend, base, 200.0)["type"] == "TREND_UP"
    failed = bars5(minute_bars([base] * 5 + [base + 10 + i for i in range(10)] + [base - 1] * 20))
    r = day_type(failed, base, 200.0)
    assert r["type"] == "RANGE"
    assert "failed" in r["range_why"] or "both" in r["range_why"]
    wide = bars5(minute_bars([base, base + 60, base - 60, base + 50, base + 55] + [base + 60 + i for i in range(30)]))
    assert day_type(wide, base, 200.0)["prior"] == "WIDE_OPEN"
    ok, why = route("ORB", "CE", day_type(wide, base, 200.0), {"dir": 1})
    assert not ok
    assert "WIDE_OPEN" in why


def test_router_blocks_trend_and_orb_against_the_day() -> None:
    t_up = {"type": "TREND_UP", "prior": "NORMAL"}
    assert route("ORB", "PE", t_up, {"dir": -1})[0] is False
    assert route("TREND_DAY", "CE", t_up, {"dir": 1})[0] is True
    assert route("TREND_DAY", "CE", {"type": "EARLY"}, {"dir": 1})[0] is False
    assert route("TREND_DAY", "CE", t_up, {"dir": 0})[0] is False
    assert route("LEVEL", "PE", t_up, {"dir": 1})[0] is False  # the shadow verdict for a reversal on a trend day


def _breakout_day(vol_break: float) -> list[dict[str, Any]]:
    path = [26000.0, 26004, 25998, 26003, 26001]  # OR 09:15–09:20: 25997 … 26005
    path += [26002, 26003, 26004, 26006, 26012]  # 09:20 bar closes 26012 beyond the high
    vol = [3000.0] * 5 + [vol_break] * 5
    return minute_bars(path, vol)


def test_orb_first_close_beyond_with_volume_and_flow_passes_price_checks() -> None:
    b1 = _breakout_day(1500.0)
    sig = CTX["sigma_1m"]
    for x in b1:
        x["bvc_buy"] = bvc_buy_share(x["o"], x["c"], sig) * x["v"]
    b5 = bars5(b1)
    s = orb_signal(b5, CTX, 26000.0, checks=("clv", "relvol", "flow", "risk"))
    assert s["trigger"] == "ORB_CLOSE_BEYOND"
    assert s["side"] == "CE"
    assert s["level"] == 26005.0
    assert s["passed"], s["checks"]
    assert s["stop_fut"] <= s["or_low"]


def test_orb_thin_volume_breakout_is_a_fakeout_risk() -> None:
    b1 = _breakout_day(100.0)
    s = orb_signal(bars5(b1), CTX, 26000.0, checks=("clv", "relvol", "flow", "risk"))
    assert s["trigger"] == "ORB_CLOSE_BEYOND"
    assert not s["passed"]
    assert "relative volume" in s["blocked"]


def test_orb_only_the_first_close_beyond() -> None:
    b1 = _breakout_day(1500.0) + minute_bars([26013.0 + i for i in range(5)], [1500.0] * 5, dt.time(9, 25))
    s = orb_signal(bars5(b1), CTX, 26000.0)
    assert s["trigger"] is None
    assert "fresh close" in s["why"]


def _chain(ce_oi: float, pe_oi: float) -> list[dict[str, Any]]:
    rows = []
    for k in range(25800, 26300, 50):
        rows.append({"strike": k, "type": "CE", "symbol": f"CE{k}", "oi": ce_oi})
        rows.append({"strike": k, "type": "PE", "symbol": f"PE{k}", "oi": pe_oi})
    return rows


def _sig() -> dict[str, Any]:
    return {"side": "CE", "level": 26005.0, "risk_pts": 20.0, "close": 26012.0, "or_high": 26005.0,
            "or_low": 25997.0, "bar_delta": 300.0, "bar_volume": 1500.0}  # fmt: skip


def test_call_writers_adding_above_the_breakout_blocks_and_covering_passes() -> None:
    base = oi_baseline({"options": {"rows": _chain(1e6, 1e6)}})
    now = dt.datetime.combine(D, dt.time(9, 25))
    defend = live_checks({"options": {"rows": _chain(1.2e6, 1e6)}, "orderbook": {}}, _sig(), base, now)
    row = next(r for r in defend if "call writers" in r["check"])
    assert not row["ok"]
    assert "defending" in row["why"]
    cover = live_checks({"options": {"rows": _chain(0.9e6, 1.1e6)}, "orderbook": {}}, _sig(), base, now)
    assert all(r["ok"] for r in cover), cover
    assert next(r for r in cover if "call writers" in r["check"])["why"].startswith("writers covering")


def test_no_chain_or_baseline_blocks_and_absorption_at_the_level_blocks() -> None:
    now = dt.datetime.combine(D, dt.time(9, 25))
    rows = live_checks({"options": {"rows": []}, "orderbook": {}}, _sig(), None, now)
    assert not rows[0]["ok"]
    base = oi_baseline({"options": {"rows": _chain(1e6, 1e6)}})
    ob = {"last_price": 26007.0, "absorption": [{"side": "ask", "price": 26006.0}]}
    rows = live_checks({"options": {"rows": _chain(1e6, 1e6)}, "orderbook": ob}, _sig(), base, now)
    assert not next(r for r in rows if "absorption" in r["check"])["ok"]


def _orb_view(now: dt.datetime) -> dict[str, Any]:
    from tests.unit.test_agents import view as aview

    v = aview(now, bid=100.0, ask=101.0)
    t0 = now.replace(hour=9, minute=15, second=0, microsecond=0)
    # 15-minute OR 25499 … 25507 (09:15–09:30), then the 09:30 bar closes 25516 beyond it
    path = [
        25502.0,
        25506,
        25500,
        25505,
        25504,
        25503,
        25505,
        25501,
        25504,
        25502,
        25503,
        25505,
        25504,
        25503,
        25504,
        25506,
        25508,
        25510,
        25512,
        25516,
    ]
    out, prev = [], path[0]
    for i, c in enumerate(path):
        out.append({"t": (t0 + dt.timedelta(minutes=i)).isoformat(), "o": prev, "h": max(prev, c) + 1,
                    "l": min(prev, c) - 1, "c": c, "v": 1000.0, "delta": 600.0 if c >= prev else -100.0,
                    "forming": False})  # fmt: skip
        prev = c
    v["bars"] = out
    v["orderbook"].update(last_price=25516.0, atr_1m=5.0)
    v["live"].update(price=25516.0, data_ts=now.isoformat())
    v["strategies"] = {"eval_ts": now.isoformat(), "eligible": [], "candidates": [], "ineligible": {}}
    return v


def test_hold_to_close_exits_only_at_stop_backstop_loss_or_flat() -> None:
    from agents.supervisor import hold_to_close

    m = {"stop_fut": 25499.0}
    pos = {"side": "CE", "lots": 2, "management": {"style": "HOLD_TO_CLOSE", "backstop_premium": 65.0}}
    now = dt.datetime.combine(D, dt.time(11, 0))
    assert hold_to_close(m, pos, 25560.0, 120.0, now, dt.time(15, 15), False).kind == "HOLD"
    assert hold_to_close(m, pos, 25498.0, 90.0, now, dt.time(15, 15), False).reason == "INDEX_STOP"
    assert hold_to_close(m, pos, 25520.0, 60.0, now, dt.time(15, 15), False).reason == "PREMIUM_BACKSTOP"
    assert hold_to_close(m, pos, 25520.0, 99.0, now, dt.time(15, 15), True).reason == "DAILY_LOSS_LIMIT"
    late = dt.datetime.combine(D, dt.time(15, 15))
    assert hold_to_close(m, pos, 25560.0, 120.0, late, dt.time(15, 15), False).reason == "HARD_FLAT"


def test_end_to_end_confirmed_orb_enters_with_all_desks_and_holds_to_close(tmp_path: Any) -> None:
    from agents.orb import STRATEGY_ID
    from engine.plumbing.clock import IST
    from tests.unit.test_agents import brief_reply, runtime

    def reply(m: str, system: str, u: str) -> dict[str, Any]:
        if "STRATEGIES AGENT" in system:
            return {"setup_valid": False, "strategy": None, "direction": "NEUTRAL", "confidence": 30, "quality": "C",
                    "mandatory_conditions": [], "supporting_evidence": [], "contradictory_evidence": [],
                    "contradiction_explanation": None, "thesis": "no level setup"}  # fmt: skip
        return brief_reply(m, system, u)

    now = dt.datetime(2026, 12, 14, 9, 35, 20, tzinfo=IST)
    rt = runtime(tmp_path, reply)
    assert rt.orch.s.orb_mode == "ACTIVE"
    rt.orch.day = now.date()  # skip the daily DB load; context as the archive would give it
    rt.orch.orb_ctx = {"atr_d": 200.0, "slot_vol": {"09:30": 2000.0}, "prior_closes": [], "sigma_1m": 4.0,
                       "sessions": 14}  # fmt: skip
    rt.view = _orb_view(now)
    plans = rt.orch._plans(rt.view, now)
    op = next(p for p in plans if p["strategy"] == STRATEGY_ID)
    assert not op.get("blocked"), (op.get("blocked"), op.get("desk_checks"), op["orb"]["checks"])
    assert op["management"]["style"] == "HOLD_TO_CLOSE"
    assert op["invalidation"] == pytest.approx(25499.0)
    rt.think(now)
    rt.tick(now)
    dec = rt.orch.decision or {}
    assert dec.get("strategy") == STRATEGY_ID, dec.get("reasoning")
    assert dec.get("decision") == "LONG"
    pos = rt.book.position
    assert pos is not None
    assert pos["strategy"] == STRATEGY_ID
    assert rt.orch.orb_state.get("taken") is True
