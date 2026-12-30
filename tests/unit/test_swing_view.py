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


def test_five_and_fifteen_minute_bars() -> None:
    rows = _min(dt.date(2026, 12, 21), 375)
    assert len(aggregate(rows, "5m")) == 75
    m15 = aggregate(rows, "15m")
    assert len(m15) == 25
    assert m15[1]["t"][11:16] == "09:30"
    assert m15[0]["v"] == 150.0


def test_flow_per_bar_and_live_minutes(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import json

    from engine.plumbing.swing_view import add_flow, flow_minutes

    day = dt.date(2026, 12, 21)
    bars = aggregate(_min(day, 30), "15m")
    t0 = dt.datetime.combine(day, dt.time(9, 15), IST)
    (tmp_path / "swing").mkdir()
    live = [[int((t0 + dt.timedelta(minutes=k)).timestamp()), 10, 6 if k < 15 else 1, 2 if k < 15 else 7, 2]
            for k in range(30)]  # fmt: skip
    (tmp_path / "swing" / "flow_live.json").write_text(
        json.dumps({"day": day.isoformat(), "stocks": {"X": {"m": live}}})
    )

    class Conn:
        def execute(self, *_a: object) -> Conn:
            return self

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    mins, src = flow_minutes(Conn(), tmp_path, "X", t0, t0 + dt.timedelta(hours=1))
    assert src == "live"
    assert len(mins) == 30
    assert add_flow(bars, mins, "15m") == 2
    assert bars[0]["delta"] == 15 * 4
    assert bars[1]["delta"] == -15 * 6
    assert bars[0]["fv"] == 150


def test_expected_range_uses_the_previous_session_iv() -> None:
    from engine.plumbing.swing_view import expected_ranges

    d1, d2 = dt.date(2026, 12, 21), dt.date(2026, 12, 22)
    rows = _min(d1, 375) + _min(d2, 60)
    out = expected_ranges(rows, {d1: 25.0}, {}, dt.datetime.combine(d2, dt.time(10, 15), IST))
    assert out["days"] == []  # 21 Dec has no earlier IV
    t = out["today"]
    assert t["day"] == "2026-12-22"
    assert t["iv_prev"] == 25.0
    assert t["source"] == "iv"
    assert t["up"]["p50"] > t["open"] > t["down"]["p50"]
    assert t["live"]["minute"] == 60


def test_live_flow_classifies_against_the_quote(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import json

    from engine.plumbing.watchlist import LiveFlow, WatchItem

    lf = LiveFlow([WatchItem("X", "NSE:X26JANFUT", "NSE:X-EQ", 100, 0.05, dt.date(2027, 1, 28))],
                  tmp_path / "flow.json", dt.time(9, 15), dt.time(15, 30))  # fmt: skip
    t = int(dt.datetime.combine(dt.date(2026, 12, 21), dt.time(9, 20), IST).timestamp())
    base = {"symbol": "NSE:X26JANFUT", "bid_price": 99.95, "ask_price": 100.0, "last_traded_time": t}
    lf.update(base | {"ltp": 100.0, "vol_traded_today": 1000}, t * 10**9, now=0)  # the baseline
    lf.update(base | {"ltp": 100.0, "vol_traded_today": 1300}, t * 10**9 + 1, now=1)  # 300 at the ask
    lf.update(base | {"ltp": 99.95, "vol_traded_today": 1400}, t * 10**9 + 2, now=10)  # 100 at the bid → written
    body = json.loads((tmp_path / "flow.json").read_text())
    assert body["day"] == "2026-12-21"
    m = body["stocks"]["X"]["m"]
    assert m == [[t - t % 60, 400, 300, 100, 0]]


def test_live_flow_appends_completed_minute_footprints(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import json

    from engine.plumbing.watchlist import LiveFlow, WatchItem

    lf = LiveFlow([WatchItem("X", "NSE:X26JANFUT", "NSE:X-EQ", 100, 0.05, dt.date(2027, 1, 28))],
                  tmp_path / "flow.json", dt.time(9, 15), dt.time(15, 30))  # fmt: skip
    t = int(dt.datetime.combine(dt.date(2026, 12, 30), dt.time(9, 20), IST).timestamp())
    base = {"symbol": "NSE:X26JANFUT", "bid_price": 99.95, "ask_price": 100.0, "last_traded_time": t}
    lf.update(base | {"ltp": 100.0, "vol_traded_today": 1000}, t * 10**9, now=t)
    lf.update(base | {"ltp": 100.0, "vol_traded_today": 1300}, t * 10**9 + 1, now=t + 1)  # 300 bought at the ask
    lf.update(base | {"ltp": 99.95, "vol_traded_today": 1400}, t * 10**9 + 2, now=t + 2)  # 100 sold at the bid
    lf.write(t + 30)  # the minute is still open: nothing appended
    path = tmp_path / "flow_cells_2026-12-30.jsonl"
    assert not path.exists()
    lf.write(t + 90)  # it has closed
    rec = json.loads(path.read_text().splitlines()[0])
    assert rec["n"] == "X"
    assert rec["m"] == t - t % 60
    assert sorted(rec["c"]) == [[99.95, 100, 0, 0], [100.0, 0, 300, 0]]
