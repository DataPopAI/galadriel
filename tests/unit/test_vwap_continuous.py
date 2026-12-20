"""The fund's VWAP is continuous from one session to the next (owner 2026-12-21 03:52)."""

from __future__ import annotations

import datetime as dt

from engine.ind.desk import IndicatorsDesk
from engine.ind.vwap import VwapAcc, WindowVwap, continuous_vwap_series
from shared.config import startup

S = 1_000_000_000
MIN = 60 * S
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAY = dt.date(2026, 12, 2)
OPEN = int(dt.datetime(2026, 12, 2, 9, 15, tzinfo=IST).timestamp()) * S
PREV = int(dt.datetime(2026, 12, 1, 9, 15, tzinfo=IST).timestamp()) * S


def test_window_rolls_yesterday_off_minute_by_minute() -> None:
    w = WindowVwap(3)
    for i, px in enumerate((100.0, 100.0, 100.0)):
        g = VwapAcc()
        g.add(px, 10, i)
        w.push(i * MIN, g)
    assert w.acc().value() == 100.0
    g = VwapAcc()
    g.add(130.0, 10, 99)
    w.push(10 * MIN, g)  # after the overnight gap: counted in traded minutes, so 2 of yesterday's stay
    assert abs(w.acc().value() - 110.0) < 1e-9
    g.add(130.0, 20, 100)  # the open minute keeps filling
    assert abs(w.acc().value() - (2000 + 3900) / 50) < 1e-9


def test_series_is_continuous_across_sessions_and_equals_the_day_vwap_after_a_full_session() -> None:
    day1 = [{"h": 101.0, "l": 99.0, "c": 100.0, "v": 10.0} for _ in range(5)]
    day2 = [{"h": 121.0, "l": 119.0, "c": 120.0, "v": 10.0} for _ in range(5)]
    vals = continuous_vwap_series([*day1, *day2], 5)
    assert vals[4] == 100.0
    assert vals[5] == 104.0  # no reset at the open: one of five minutes is today's
    assert vals[-1] == 120.0  # a full session later: today's own VWAP


def test_desk_publishes_the_continuous_vwap_and_keeps_the_daily_one() -> None:
    d = IndicatorsDesk(startup(), "NSE:NIFTY26DECFUT", 0.1, DAY, dt.time(9, 15), dt.time(15, 30))
    d.seed_previous([(PREV + i * MIN, 100.0, 101.0, 99.0, 100.0, 10.0) for i in range(375)])
    d.on_print(1200, 10, "BUY", OPEN + 5 * S)  # 120.0 × 10 at 09:15
    out = d.snapshot(OPEN + 30 * S)
    vw = out["vwap"]
    assert vw["session"]["continuous"] is True
    assert abs(vw["session"]["value"] - (374 * 10 * 100.0 + 10 * 120.0) / 3750) < 1e-6  # carries on from yesterday
    assert vw["daily"]["value"] == 120.0  # today's own VWAP, as the exchange's ATP reports it
    st = d.to_state()
    d2 = IndicatorsDesk(startup(), "NSE:NIFTY26DECFUT", 0.1, DAY, dt.time(9, 15), dt.time(15, 30))
    d2.restore(st)
    assert abs(d2.snapshot(OPEN + 30 * S)["vwap"]["session"]["value"] - vw["session"]["value"]) < 1e-9
