"""The swing view's bars (owner 2026-12-21 13:55): 30m / 1H / 4H aligned on 09:15, weekly from daily."""

from __future__ import annotations

import datetime as dt

from engine.plumbing.clock import IST
from engine.plumbing.swing_view import aggregate


def _min(day: dt.date, n: int) -> list[tuple]:
    t0 = dt.datetime.combine(day, dt.time(9, 15), IST)
    return [(t0 + dt.timedelta(minutes=k), 100.0 + k, 101.0 + k, 99.0 + k, 100.5 + k, 10.0) for k in range(n)]


def test_intraday_bars_align_on_the_open() -> None:
    rows = _min(dt.date(2026, 12, 21), 375)
    h4 = aggregate(rows, "4h")
    assert [b["t"][11:16] for b in h4] == ["09:15", "13:15"]
    assert h4[0]["v"] == 2400.0
    h1 = aggregate(rows, "1h")
    assert len(h1) == 7  # 09:15 … 15:15 (the last is 15 minutes)
    assert h1[-1]["t"][11:16] == "15:15"
    m30 = aggregate(rows, "30m")
    assert len(m30) == 13
    assert m30[0]["o"] == 100.0
    assert m30[0]["c"] == 129.5
    assert m30[0]["h"] == 130.0


def test_weekly_from_daily() -> None:
    days = [
        dt.date(2026, 12, 14) + dt.timedelta(days=k)
        for k in range(12)
        if (dt.date(2026, 12, 14) + dt.timedelta(days=k)).weekday() < 5
    ]
    rows = [(dt.datetime.combine(d, dt.time(0, 0), IST), 10.0, 12.0 + k, 9.0, 11.0, 5.0) for k, d in enumerate(days)]
    w = aggregate(rows, "1w")
    assert [b["t"][:10] for b in w] == ["2026-12-14", "2026-12-21"]
    assert w[0]["h"] == 16.0
    assert w[0]["v"] == 25.0
