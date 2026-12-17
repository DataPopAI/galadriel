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


def _leg(kind: str, ltp: float, oi: float, ltp_ch: float, theta: float = -5.0) -> dict[str, Any]:
    return {"strike": 25850.0, "type": kind, "symbol": kind, "ltp": ltp, "ltp_ch": ltp_ch, "oi": oi, "oi_change": 1e5,
            "bid": ltp - 0.5, "ask": ltp + 0.5, "delta": 0.5 if kind == "CE" else -0.5, "gamma": 0.001, "theta": theta,
            "expiry": None}  # fmt: skip


OPEN_NS = int(T0.timestamp() * 1e9)


def test_flipped_level_and_option_writers_since_open() -> None:
    ta = TouchAnalyzer()
    flipped = {**SUP, "role": "RESISTANCE", "state": "FLIPPED", "flips": 1}
    # since 09:15: puts lost 12 with OI added (writers winning), calls rose
    rows = [_leg("PE", 80.0, 5.9e6, -12.0), _leg("CE", 120.0, 4.1e6, 10.0)]
    base = {"PE": (92.0, 5.0e6), "CE": (110.0, 4.0e6)}
    opts = {"rows": rows, "desk": {"basis": 50.0}}
    base_arg = (OPEN_NS, base)
    out = ta.update(T0 + dt.timedelta(minutes=30), _session(5, False), [flipped], opts, None, None, None, base_arg)
    row = out["levels"][0]
    assert row["flipped"] is True
    assert row["writers"]["state"] == "PUT_WRITERS_WINNING"
    assert row["writers"]["since"] == "09:15"
    assert row["writers"]["strikes"] == [25850.0]


def test_writers_ignore_yesterdays_close_and_pure_decay() -> None:
    """The 17 Dec screenshot: calls below yesterday's close all day (ltp_ch < 0, OI up) while the session rallied.
    Since 09:15 the calls rose, so call writers are not winning; a put that only decayed is not winning either."""
    ta = TouchAnalyzer()
    rows = [_leg("CE", 130.0, 4.4e6, -20.0, theta=-8.0), _leg("PE", 98.0, 5.2e6, 5.0, theta=-8.0)]
    base = {"CE": (100.0, 4.0e6), "PE": (100.0, 5.0e6)}  # put −2 over 3.75 h ≈ the −2 of decay (θ −8 × 0.25 day)
    out = ta.update(T0 + dt.timedelta(minutes=94), _session(5, False), [SUP], {"rows": rows, "desk": {"basis": 50.0}},
                    None, None, None, (OPEN_NS, base))  # fmt: skip
    w = out["levels"][0]["writers"]
    assert w["state"] == "NO_WRITER_WINNING"
    out2 = TouchAnalyzer().update(T0 + dt.timedelta(minutes=30), _session(5, False), [SUP],
                                  {"rows": rows, "desk": {"basis": 50.0}}, None, None)  # fmt: skip
    assert out2["levels"][0]["writers"]["state"] == "NO_BASELINE"


def test_only_drawn_levels_are_listed() -> None:
    """Owner 2026-12-18 00:41: the table lists the six drawn levels only; one that dropped out leaves the table."""
    ta = TouchAnalyzer()
    r_old = {**SUP, "id": "P26000", "price": 26000.0, "low": 25997.5, "high": 26002.5, "role": "RESISTANCE",
             "label": "R3"}  # fmt: skip
    r_new = {**r_old, "id": "P25960", "price": 25960.0, "low": 25957.5, "high": 25962.5}
    ta.update(T0 + dt.timedelta(minutes=10), _session(5, False)[:10], [r_old], None, None, None)
    out = ta.update(T0 + dt.timedelta(minutes=11), _session(5, False)[:11], [r_new], None, None, None)
    labels = {r["id"]: (r["label"], r["drawn"]) for r in out["levels"]}
    assert labels == {"P25960": ("R3", True)}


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


def _rally_then(touch: list[tuple[float, float, float, float, float]]) -> list[dict[str, Any]]:
    """Twelve 5-minute candles of a strong rally (big positive deltas), then the given 1-minute bars."""
    bars = []
    for i in range(60):
        p = 25600 + i * 2
        bars.append(_bar(i, p, p + 3, p - 1, p + 2, 2500.0 if i % 5 else -300.0))
    for k, (o, h, lo, c, d) in enumerate(touch):
        bars.append(_bar(60 + k, o, h, lo, c, d))
    bars.append(_bar(60 + len(touch), touch[-1][3], touch[-1][3] + 1, touch[-1][3] - 1, touch[-1][3], 0.0,
                     forming=True))  # fmt: skip
    return bars


def test_close_at_low_inside_band_with_selling_is_not_a_buyer_win() -> None:
    """17 Dec 13:00: into a support from above, closed at its low inside the band below the level price, selling
    delta (on a rallying day) and selling at the bid in the band → TESTING, sellers; no absorption credit."""
    lv = {**SUP, "id": "P25667", "price": 25667.0, "low": 25657.0, "high": 25677.0}
    cells = [[25660.0, 900, 150, 0], [25665.0, 700, 120, 0]]
    touch = [(25708.0, 25709, 25690, 25692, -1500.0), (25692, 25694, 25675, 25678, -1700.0),
             (25678, 25680, 25664, 25668, -1600.0), (25668, 25670, 25661, 25663, -1500.0),
             (25663, 25665, 25660, 25660, -1435.0)]  # fmt: skip
    bars = _rally_then(touch)
    bars[63]["cells"] = cells
    out = TouchAnalyzer().update(T0 + dt.timedelta(minutes=66), bars, [lv], None, None, None)
    t = next(x for x in out["touches"] if x["t"][11:16] == "10:15")
    assert t["outcome"] == "TESTING"
    assert t["winner"] == "SELLERS"
    assert t["footprint"]["absorption"] is False
    assert t["factors"]["delta"] < -0.4  # scale-only z: a selling candle stays selling on a rallying day


def test_strength_weakens_with_retests_and_shrinking_bounces_and_calls_are_graded() -> None:
    lv = {**SUP, "id": "P25900", "price": 25900.0, "low": 25897.5, "high": 25902.5}
    bars: list[dict[str, Any]] = []
    i = 0
    for up in (40, 30, 20, 12):  # four tests from above, each bounce smaller
        for _ in range(5):  # a candle that dips into the band and closes just above the level
            bars.append(_bar(i, 25905, 25906, 25899, 25901, -400.0))
            i += 1
        for k in range(10):  # the bounce: up to 25900 + up, back down to 25910 (clear of the band)
            p = 25910 + (up - 10) * (1 - abs(k - 4.5) / 4.5)
            bars.append(_bar(i, p, p + 0.5, p - 0.5, p, 100.0))
            i += 1
    bars.append(_bar(i, 25903, 25904, 25902, 25903, 0.0, forming=True))
    ta = TouchAnalyzer()
    out = ta.update(T0 + dt.timedelta(minutes=i), bars, [lv], None, None, None)
    st = out["levels"][0]["strength"]
    assert st["factors"]["bounce"] < 0
    assert st["factors"]["retests"] < 0
    assert {"label", "p_hold", "reasons"} <= set(st)
    # a published STRONG call followed by a break is graded wrong
    ta.pred["P25900"] = ("STRONG", 0.7)
    ta._grade("P25900", {"t": "x", "outcome": "BROKE_DOWN"})
    assert ta.graded[-1]["right"] is False
