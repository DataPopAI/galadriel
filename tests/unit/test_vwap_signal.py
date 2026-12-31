"""VWAP Confluence signal (engine/strat/vwap_signal.py, owner 2027-01-01): playbooks, confirmation, exits, grading."""

from __future__ import annotations

import datetime as dt
from typing import Any

from engine.plumbing.clock import IST
from engine.strat.vwap_signal import Ctx, VwapSignal, grade

DAY = dt.date(2027, 1, 4)


def _t(h: int, m: int) -> dt.datetime:
    return dt.datetime.combine(DAY, dt.time(h, m), IST)


def _session(path: list[float], deltas: list[float]) -> list[tuple[dict[str, Any], float, float]]:
    out = []
    t = _t(9, 15)
    prev = path[0]
    for p, d in zip(path, deltas, strict=True):
        o, c = prev, p
        bar = {"t": t, "o": o, "h": max(o, c) + 0.2, "l": min(o, c) - 0.2, "c": c, "v": 1000.0}
        buy, sell = 500 + d / 2, 500 - d / 2
        out.append((bar, buy, sell))
        prev, t = p, t + dt.timedelta(minutes=1)
    return out


def _reclaim_day() -> tuple[list[float], list[float]]:
    path = [1000.0] * 15  # opening range 09:15–09:29
    path += [1000 - 0.4 * k for k in range(1, 16)]  # 09:30–09:44 drift to 994
    path += [994.5, 995.5]  # 09:45–09:46 turning
    path += [1001.0]  # 09:47 reclaim
    path += [1001.5 + 0.5 * k for k in range(13)]  # 09:48–10:00 holds above and rises
    deltas = [0.0] * 15 + [-80.0] * 15 + [60.0, 60.0, 300.0] + [80.0] * 13
    return path, deltas


def test_reclaim_signals_buy_ce_then_confirms() -> None:
    eng = VwapSignal("X", 1)
    ctx = Ctx(atr=20.0, levels=[{"role": "RESISTANCE", "price": 1012.0, "low": 1011.0, "high": 1013.0,
                                 "gex_cr": -2.0}], gex={"regime": "NEGATIVE"}, bias="CE")  # fmt: skip
    path, deltas = _reclaim_day()
    for bar, buy, sell in _session(path, deltas):
        eng.feed(bar, buy, sell, None, ctx)
    sig = [e for e in eng.events if e["kind"] == "SIGNAL"]
    assert sig, eng.events
    s0 = sig[0]
    assert (s0["side"], s0["option"], s0["playbook"]) == ("BUY", "CE", "B")
    assert s0["t"].startswith("2027-01-04T09:47")
    assert s0["stop"] < s0["price"] < s0["target"]
    kinds = [e["kind"] for e in eng.events]
    assert "CONFIRM" in kinds or "CANCEL" in kinds
    assert eng.state()["vwap"] is not None


def test_premium_bias_against_the_side_blocks_the_reclaim() -> None:
    eng = VwapSignal("X", 1)
    path, deltas = _reclaim_day()
    for bar, buy, sell in _session(path, deltas):
        eng.feed(bar, buy, sell, None, Ctx(atr=20.0, bias="PE"))
    assert not [e for e in eng.events if e["kind"] == "SIGNAL" and e["playbook"] == "B" and e["side"] == "BUY"]


def test_stop_exit_and_grading() -> None:
    eng = VwapSignal("X", 1)
    ctx = Ctx(atr=20.0, bias="CE", gex={"regime": "NEGATIVE"})
    path, deltas = _reclaim_day()
    path = [*path[:33], 990.0, 989.0]  # straight after the signal, price collapses through the stop
    deltas = [*deltas[:33], -400.0, -400.0]
    bars = []
    for bar, buy, sell in _session(path, deltas):
        eng.feed(bar, buy, sell, None, ctx)
        bars.append(bar)
    ex = [e for e in eng.events if e["kind"] in ("EXIT", "CANCEL")]
    assert ex
    trades = grade(eng.events, bars, 20.0)
    assert trades[0]["side"] == "BUY"
    assert trades[0]["exit"] in ("STOP", "VWAP", "CANCELLED")
    assert trades[0]["pts"] < 0


def test_no_entries_before_0930_and_each_minute_once() -> None:
    eng = VwapSignal("X", 1)
    path, deltas = _reclaim_day()
    sess = _session(path, deltas)
    for bar, buy, sell in sess[:15]:
        assert eng.feed(bar, buy, sell, None, Ctx(atr=20.0)) == []
    assert eng.feed(sess[14][0], 1, 1, None, Ctx(atr=20.0)) == []  # a repeated minute is ignored
    assert len(eng.bars) == 15


def test_peek_flags_a_forming_reclaim() -> None:
    eng = VwapSignal("X", 1)
    path, deltas = _reclaim_day()
    sess = _session(path, deltas)
    for bar, buy, sell in sess[:32]:
        eng.feed(bar, buy, sell, None, Ctx(atr=20.0))
    bar, _b, _s = sess[32]
    early = eng.peek(bar, 800, 200, Ctx(atr=20.0))
    assert early is not None
    assert (early["kind"], early["side"]) == ("EARLY", "BUY")
    assert len(eng.bars) == 32  # nothing stored


def test_quoteboard_keeps_live_minute_bars(tmp_path: Any) -> None:
    import json
    from types import SimpleNamespace

    from engine.plumbing.watchlist import QuoteBoard

    it = SimpleNamespace(name="X", fut="NSE:X27JANFUT", eq="NSE:X-EQ", lot=1, tick=0.05)
    qb = QuoteBoard([it], tmp_path / "quotes.json", bar_names=["X"])  # type: ignore[list-item]
    m = int(_t(10, 0).timestamp())
    for k, (px, cum) in enumerate([(100.0, 1000), (101.0, 1300), (99.5, 1450), (100.5, 1500)]):
        qb.update({"symbol": "NSE:X-EQ", "ltp": px, "vol_traded_today": cum, "avg_trade_price": 100.2,
                   "last_traded_time": m + 5 + k}, now=float(m + 5 + k) + (10 if k == 3 else 0))  # fmt: skip
    body = json.loads((tmp_path / "bars_live.json").read_text())
    (row,) = body["stocks"]["X"]
    assert row[:6] == [m, 100.0, 101.0, 99.5, 100.5, 500.0]  # o h l c and the volume traded since the first tick
    assert row[6] == 100.2


def test_live_step_feeds_closed_15_minute_candles_and_saves(tmp_path: Any) -> None:
    import json

    from engine.plumbing import swing_signals as ss

    (tmp_path / "swing").mkdir()
    path, deltas = _reclaim_day()
    rows, mins = [], []
    for bar, buy, sell in _session(path, deltas):
        m = int(bar["t"].timestamp())
        rows.append([m, bar["o"], bar["h"], bar["l"], bar["c"], bar["v"], 0])
        mins.append([m, 1000, buy, sell, 0])
    day = DAY.isoformat()
    (tmp_path / "swing" / "bars_live.json").write_text(json.dumps({"day": day, "stocks": {"X": rows}}))
    (tmp_path / "swing" / "flow_live.json").write_text(json.dumps({"day": day, "stocks": {"X": {"m": mins}}}))
    ss._engines.clear()
    levels = {"atr": 20.0, "levels": [], "gex": {"regime": "NEGATIVE"}}
    now = _t(10, 2)  # 09:15, 09:30 and 09:45 candles closed; 10:00 forming
    got = ss.step(tmp_path, ["X"], now, lambda n: levels)["stocks"]["X"]
    assert got["tf"] == 15
    assert got["fed_to"] == int(_t(9, 45).timestamp())
    eng = ss._engines["X"]
    assert [b["t"] for b in eng.bars] == [_t(9, 15), _t(9, 30), _t(9, 45)]
    assert eng.bars[-1]["delta"] == sum(deltas[30:45])  # the candle's flow is its minutes' flow
    saved = ss.read_signals(tmp_path, DAY)["X"]
    assert saved["fed_to"] == got["fed_to"]
    ss._engines.clear()  # a restart rebuilds silently and keeps the saved events
    again = ss.step(tmp_path, ["X"], now, lambda n: levels)["stocks"]["X"]
    assert again["events"] == got["events"]
    assert len(ss._engines["X"].bars) == 3


def test_candles_join_minutes_on_the_0915_grid() -> None:
    from engine.strat.vwap_signal import candles

    mins = [{"t": _t(9, 15 + k), "o": 100 + k, "h": 101 + k, "l": 99 + k, "c": 100.5 + k, "v": 10, "buy": 6,
             "sell": 4, "cells": [[100 + k, 4, 6, 0]]} for k in range(20)]  # fmt: skip
    c = candles(mins, 15)
    assert [x["t"] for x in c] == [_t(9, 15), _t(9, 30)]
    assert (c[0]["o"], c[0]["h"], c[0]["l"], c[0]["c"], c[0]["v"], c[0]["n"]) == (100, 115, 99, 114.5, 150.0, 15)
    assert (c[0]["buy"], c[0]["sell"], len(c[0]["cells"])) == (90.0, 60.0, 15)
    assert c[1]["n"] == 5


def test_opening_range_break_through_vwap_signals_at_the_second_close() -> None:
    """Owner 2027-01-01 01:52 (HDFCBANK 30 Dec): two closes below VWAP and the opening range with selling → SELL
    (buy PE) at the second close (the 10:00 candle), not hours later."""
    eng = VwapSignal("X", 15)
    rows = [  # 15-minute candles: t, o, h, l, c, delta
        (_t(9, 15), 1001.0, 1002.0, 999.5, 1000.6, -20_000.0),
        (_t(9, 30), 1000.6, 1001.8, 1000.2, 1001.4, 60_000.0),
        (_t(9, 45), 1001.4, 1001.5, 998.6, 999.0, -120_000.0),
        (_t(10, 0), 999.0, 999.4, 997.2, 997.8, -130_000.0),
    ]
    out = []
    for t, o, h, lo, c, d in rows:
        bar = {"t": t, "o": o, "h": h, "l": lo, "c": c, "v": 500_000.0}
        out += eng.feed(bar, 250_000 + d / 2, 250_000 - d / 2, None,
                        Ctx(atr=16.0, gex={"regime": "POSITIVE"}, bias="PE"))  # fmt: skip
    sig = [e for e in out if e["kind"] == "SIGNAL"]
    assert len(sig) == 1
    assert (sig[0]["side"], sig[0]["option"], sig[0]["playbook"]) == ("SELL", "PE", "E")
    assert sig[0]["t"].startswith("2027-01-04T10:00")
    assert sig[0]["stop"] > 999.4  # beyond the two candles' high
