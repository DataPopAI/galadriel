"""engine/ind/touch_analysis.py: 5-minute touches, final only after the candle closed, who won, the level table."""

from __future__ import annotations

import datetime as dt
from typing import Any

from engine.ind.touch_analysis import TouchAnalyzer, bars_5m

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
T0 = dt.datetime(2026, 12, 17, 9, 15, tzinfo=IST)
SUP = {"id": "PRE-25900", "price": 25900.0, "low": 25897.5, "high": 25902.5, "role": "SUPPORT", "state": "TESTED",
       "flips": 0, "label": "S1"}  # fmt: skip


def _bar(  # noqa: PLR0917
    i: int, o: float, h: float, lo: float, c: float, delta: float, cells: Any = None, forming: bool = False
) -> dict[str, Any]:
    return {"t": (T0 + dt.timedelta(minutes=i)).isoformat(), "o": o, "h": h, "l": lo, "c": c, "v": 1000.0,
            "delta": delta, "cells": cells or [], "forming": forming}  # fmt: skip


def _session(n_touch_minutes: int, forming_last: bool) -> list[dict[str, Any]]:
    bars = []
    for i in range(20):  # four 5-minute candles above the level, small mixed delta
        bars.append(_bar(i, 25950 - i, 25952 - i, 25945 - i, 25948 - i, 50 if i % 2 else -50))
    # the touching candle 09:35: dips into the support, heavy selling at the bid inside the band, closes high
    for k in range(n_touch_minutes):
        i = 20 + k
        cells = [[25895.0, 900, 200, 0], [25900.0, 700, 150, 0]] if k == 2 else []
        low = 25899 if k == 2 else 25905 - 5 * k
        bars.append(_bar(i, 25920 - 5 * k, 25922 - 5 * k, low, 25915 if k < 4 else 25925, 300 if k == 4 else -100,
                         cells=cells, forming=forming_last and k == n_touch_minutes - 1))  # fmt: skip
    return bars


def test_five_minute_aggregation_aligned_to_0915() -> None:
    b5 = bars_5m(_session(5, False))
    assert [x["t"][11:16] for x in b5] == ["09:15", "09:20", "09:25", "09:30", "09:35"]
    assert b5[-1]["l"] == 25885
    assert b5[-1]["cells"][25895.0] == [900.0, 200.0]


def test_forming_touch_is_live_only_and_final_after_close() -> None:
    ta = TouchAnalyzer()
    now = T0 + dt.timedelta(minutes=24)
    out = ta.update(now, _session(4, True), [SUP], None, None, None)
    assert out["touches"] == []  # no bubble while the candle forms
    assert out["live"]
    assert out["live"][0]["level_id"] == "PRE-25900"
    bars = [*_session(5, False), _bar(25, 25925, 25930, 25922, 25928, 40, forming=True)]  # 09:40 has started
    out = ta.update(now + dt.timedelta(minutes=2), bars, [SUP], None, None, None)
    t = out["touches"][-1]
    assert t["t"][11:16] == "09:35"
    assert t["winner"] == "BUYERS"
    assert t["outcome"] == "HELD"
    assert t["footprint"]["absorption"] is True  # sellers' aggression inside the band held
    row = next(r for r in out["levels"] if r["id"] == "PRE-25900")
    assert row["touches"] == 1
    assert row["buyers_won"] == 1
    assert row["dominant"] == "BUYERS"
    assert row["delta_since_first_touch"] is not None
    assert row["flipped"] is False


def test_flipped_level_and_option_writers() -> None:
    ta = TouchAnalyzer()
    flipped = {**SUP, "role": "RESISTANCE", "state": "FLIPPED", "flips": 1}
    rows = [{"strike": 25850.0, "type": "PE", "symbol": "P", "ltp": 80.0, "ltp_ch": -12.0, "oi": 5e6, "oi_change": 9e5,
             "bid": 79.5, "ask": 80.5, "delta": -0.45, "gamma": 0.001, "expiry": None},
            {"strike": 25850.0, "type": "CE", "symbol": "C", "ltp": 120.0, "ltp_ch": 10.0, "oi": 4e6, "oi_change": 1e5,
             "bid": 119.5, "ask": 120.5, "delta": 0.55, "gamma": 0.001, "expiry": None}]  # fmt: skip
    opts = {"rows": rows, "desk": {"basis": 50.0}}
    out = ta.update(T0 + dt.timedelta(minutes=30), _session(5, False), [flipped], opts, None, None)
    row = out["levels"][0]
    assert row["flipped"] is True
    assert row["writers"]["state"] == "PUT_WRITERS_WINNING"


def test_body_on_level_and_near_candles_count_as_touches() -> None:
    bars = [_bar(i, 25950 - i, 25952 - i, 25945 - i, 25948 - i, 20) for i in range(20)]
    # 09:35: a candle whose body sits on the 25900 level (open 25903, close 25899, wicks inside ±3)
    bars += [_bar(20 + k, 25903 - k, 25904 - k, 25898 - k, 25902 - k, -10) for k in range(5)]
    # 09:40: a candle 1.5 points above the band without reaching it (NEAR)
    bars += [_bar(25 + k, 25906, 25910, 25904, 25907, 10) for k in range(5)]
    bars += [_bar(30, 25907, 25909, 25905, 25908, 5, forming=True)]
    out = TouchAnalyzer().update(T0 + dt.timedelta(minutes=31), bars, [SUP], None, None, None)
    types = {t["t"][11:16]: t["touch_type"] for t in out["touches"]}
    assert types["09:35"] == "BODY_ON_LEVEL"
    assert types["09:40"] == "NEAR"
