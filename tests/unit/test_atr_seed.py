"""Continuous ATR across sessions, as charting platforms compute it (owner 2026-12-21 03:42)."""

from __future__ import annotations

import datetime as dt

from engine.ind import sr_battle
from engine.opt.atr import WilderAtr, continuous_seed

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _session(day: str, start: float, n: int = 375, rng: float = 4.0):
    t0 = dt.datetime.fromisoformat(f"{day}T09:15:00+05:30")
    out, p = [], start
    for i in range(n):
        out.append({"t": (t0 + dt.timedelta(minutes=i)).isoformat(), "h": p + rng / 2, "l": p - rng / 2, "c": p,
                    "session": day})  # fmt: skip
    return out


def test_continuous_seed_matches_one_wilder_series_with_overnight_gap():
    bars = _session("2026-12-17", 100.0) + _session("2026-12-18", 130.0)  # a 30-point gap up
    seed = continuous_seed(bars, 14, 5)
    w = WilderAtr(14)
    for day in ("2026-12-17", "2026-12-18"):  # the same thing by hand: 5-minute buckets, previous close carried
        rows = [b for b in bars if b["session"] == day]
        for i in range(0, len(rows), 5):
            g = rows[i : i + 5]
            w.update(max(x["h"] for x in g), min(x["l"] for x in g), g[-1]["c"])
    assert abs(seed["value"] - w.value) < 1e-9
    assert seed["close"] == 130.0
    # the gap bar's true range (32) entered the series: the seed is above the plain 4-point bar range
    assert seed["value"] > 4.0


def test_roll_does_not_bridge_contracts():
    bars = _session("2026-12-17", 100.0) + _session("2026-12-18", 230.0, n=10)
    rolled = continuous_seed(bars, 14, 5, {"2026-12-17": "OLD", "2026-12-18": "NEW"})
    same = continuous_seed(bars, 14, 5, {"2026-12-17": "X", "2026-12-18": "X"})
    assert rolled["value"] < 5.0 < same["value"]
    assert rolled["symbol"] == "NEW"


def test_range5_exists_from_the_first_candle_with_a_seed():
    try:
        sr_battle.set_atr_seed(None)
        first = [{"h": 105.0, "l": 100.0, "c": 104.0}]
        assert sr_battle.range5(first) is None  # no seed: today's candles only
        sr_battle.set_atr_seed({"value": 14.0, "close": 90.0})
        a = sr_battle.range5(first)
        assert a == (14.0 * 13 + 15.0) / 14  # the gap from 90 to 105 is the first candle's true range
        assert sr_battle.range5([]) == 14.0
        assert sr_battle.range5_series(first) == [a]
    finally:
        sr_battle.set_atr_seed(None)
