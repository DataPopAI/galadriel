"""Day trend vs immediate pressure (agents/trend_lifecycle.py; owner 2026-12-12 17:08: "The system should never confuse
an immediate bearish move with a bearish trend for the day")."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

import pytest

from agents.daytype import bars5, context_from_days
from agents.selection import _trend_soft
from agents.trend_lifecycle import TrendLifecycle, bars_n, immediate_pressure

D = dt.date(2026, 12, 14)


def session(drift: list[float], base: float, day: dt.date = D, vol: float = 1000.0) -> list[dict[str, Any]]:
    t0 = dt.datetime.combine(day, dt.time(9, 15))
    out, p = [], base
    for i, dd in enumerate(drift):
        o = p
        p = p + dd + 1.5 * math.sin(i / 1.7)
        out.append({"t": t0 + dt.timedelta(minutes=i), "o": o, "h": max(o, p) + 1, "l": min(o, p) - 1, "c": p,
                    "v": vol})  # fmt: skip
    return out


def ctx_at(base: float) -> dict[str, Any]:
    # previous sessions with a realistic daily range (≈ 0.8 % of the index)
    amp = 2.2 * base / 26000.0
    days = [
        session([amp * math.sin(i / 40) for i in range(375)], base, D - dt.timedelta(days=30 - k)) for k in range(25)
    ]
    return context_from_days(days)


def run(drift: list[float], base: float = 26000.0, upto: int | None = None) -> list[dict[str, Any]]:
    ctx = ctx_at(base)
    bars = session(drift, base)
    tl = TrendLifecycle()
    f5 = bars5(bars)
    reps = []
    for k in range(3, len(f5) if upto is None else upto):
        end = f5[k]["t"] + dt.timedelta(minutes=5)
        reps.append(tl.update(ctx, [b for b in bars if b["t"] < end], end, 0.0, None, f5[: k + 1]))
    return reps


@pytest.mark.parametrize("base", [18000.0, 26000.0, 52000.0])
def test_a_sharp_one_minute_selloff_is_a_pullback_not_a_bearish_day(base: float) -> None:
    k = base / 26000.0
    drift = [0.9 * k] * 150 + [-4.0 * k] * 6 + [0.9 * k] * 60  # a 6-minute drop inside a steady uptrend
    reps = run(drift, base)
    dips = [r for r in reps if r["immediate"]["pressure"] == "SELLING"]
    assert dips, "the drop must register as immediate selling pressure"
    assert all(r["day"]["direction"] == "BULLISH" for r in reps[10:])  # the day's trend never flips on it
    assert any(r["immediate"]["relation_to_day"] in ("PULLBACK", "COUNTER_TREND_THREAT") for r in dips)


def test_a_structure_break_with_a_weak_score_ends_the_day_trend() -> None:
    drift = [1.0] * 90 + [-1.6] * 120  # the uptrend gives back everything and makes lower lows
    reps = run(drift)
    assert reps[12]["day"]["direction"] == "BULLISH"
    assert reps[-1]["day"]["direction"] in ("NEUTRAL", "BEARISH")
    assert any(r["day"]["health"] in ("FADING", "REVERSING", "SLOWING") for r in reps if r["day"]["direction"]
               == "BULLISH")  # fmt: skip


def test_strength_and_neutral_days() -> None:
    clean = run([1.2] * 180)
    assert clean[-1]["day"]["strength"] in ("STRONG", "VERY_STRONG")
    flat = run([0.0] * 180)
    assert flat[-1]["day"]["direction"] == "NEUTRAL"
    assert flat[-1]["day"]["strength"] == "NONE"


def test_fifteen_minute_bars_are_complete_only() -> None:
    b5 = bars5(session([1.0] * 40, 26000.0))  # 09:15 … 09:54 → 8 five-minute bars → 2 complete 15-minute bars
    b15 = bars_n(b5, 3)
    assert [b["t"].strftime("%H:%M") for b in b15] == ["09:15", "09:30"]
    assert b15[0]["h"] == max(b["h"] for b in b5[:3])


def test_immediate_pressure_uses_ofi_when_published() -> None:
    bars = session([0.0] * 20, 26000.0)
    flat = immediate_pressure(bars)
    buy = immediate_pressure(bars, ofi=5000.0, ofi_scale=1000.0)
    assert buy["parts"]["ofi"] > 0.99
    assert (buy["score"] or 0) > (flat["score"] or 0)


def test_lifecycle_softly_adjusts_selection_never_vetoes() -> None:
    day = {"day": {"direction": "BULLISH", "strength": "STRONG", "health": "CONTINUING"}}
    assert _trend_soft(day, "PE", "FADE") == ["FADING_A_HEALTHY_DAY_TREND"]
    assert _trend_soft(day, "CE", "DIRECTIONAL_MOVE") == []
    tired = {"day": {"direction": "BULLISH", "strength": "STRONG", "health": "EXHAUSTED"}}
    assert _trend_soft(tired, "CE", "DIRECTIONAL_MOVE") == ["DAY_TREND_EXHAUSTED"]
    assert _trend_soft({"day": {"direction": "NEUTRAL"}}, "CE", "DIRECTIONAL_MOVE") == []
