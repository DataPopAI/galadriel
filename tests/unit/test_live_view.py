"""Live view: follows a recording while it is written and builds the dashboard payload (owner 2026-12-03)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from engine.plumbing.live_view import LiveView, read_live_view
from engine.plumbing.recorder import Recorder, Tail, read_stream
from shared.config import startup

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
S = 1_000_000_000
DAY = "2026-12-03"
META = {"future": {"ticker": "NSE:NIFTY26DECFUT", "tick": 0.1, "lot_size": 65, "trading_session": "0915-1530"}}


def at(h: int, m: int, s: int = 0) -> int:
    return int(dt.datetime(2026, 12, 3, h, m, s, tzinfo=IST).timestamp()) * S


def quotes(rec: Recorder, start: int, n: int, vol0: int) -> int:
    vol = vol0
    for i in range(n):
        t = start + i * 2 * S
        vol += 65
        px = 25900.0 + (i % 20) * 0.5
        rec.json("data", t, t, {"symbol": "NSE:NIFTY26DECFUT", "ltp": px, "vol_traded_today": vol,
                                "last_traded_time": t // S, "avg_trade_price": 25901.0})  # fmt: skip
    rec.flush()
    return vol


def test_tail_sees_only_flushed_frames(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, DAY)
    t = Tail(tmp_path / DAY / "data.galrec")
    assert t.poll() == []
    rec.json("data", 1, 1, {"a": 1})
    assert t.poll() == []  # buffered, not flushed
    rec.flush()
    assert [r.json() for r in t.poll()] == [{"a": 1}]
    rec.json("data", 2, 2, {"a": 2})
    rec.flush()
    assert [r.json() for r in t.poll()] == [{"a": 2}]
    rec.close()
    assert len(list(read_stream(tmp_path / DAY / "data.galrec"))) == 2


def test_live_view_follows_a_growing_recording(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, DAY)
    rec.meta("data", at(9, 0), META)
    vol = quotes(rec, at(9, 15), 120, 0)  # 4 minutes
    lv = LiveView(startup(), tmp_path / DAY, META, {"session_type": "NORMAL"})
    assert lv.poll() > 0
    first = lv.payload(dt.datetime(2026, 12, 3, 9, 20, tzinfo=IST), 1.0)
    n1 = len(first["bars"])
    assert n1 >= 3
    assert first["bars"][-1]["forming"]
    assert first["indicators"]["vwap"] is not None
    assert first["vwap_curve"]["tier"] in {"TICK", "MIXED", "CANDLE", "PRINTS"}
    assert len(first["vwap_curve"]["values"]) == n1
    quotes(rec, at(9, 19), 150, vol)  # the recorder keeps writing
    lv.poll()
    second = lv.payload(dt.datetime(2026, 12, 3, 9, 25, tzinfo=IST), 1.0)
    assert len(second["bars"]) > n1
    assert second["live"]["records"] > first["live"]["records"]
    assert sum(r["bought"] + r["sold"] + r["uncl"] for r in second["ladder"]) > 0
    assert second["session"]["date"] == DAY
    ob = second["orderbook"]
    assert ob["rows_per_side"] == 11
    assert ob["bucket"] == 5.0
    assert isinstance(ob["per_row"], list)
    assert "imbalance" in ob
    assert "magnets" in ob
    assert second["history"] == []
    # the Strategies desk's code runs live: every ENTRY_EVAL_SEC inside the session
    st = second["strategies"]
    assert st["evaluations"] > 0
    assert st["eval_ts"] is not None
    assert isinstance(st["eligible"], list)
    assert isinstance(st["candidates"], list)
    assert isinstance(second["quotes"], dict)
    assert isinstance(second["sr"], list)
    rec.close()


def test_read_live_view_rejects_stale_or_other_day(tmp_path: Path) -> None:
    p = tmp_path / "v.json"
    p.write_text('{"live": {"ts": "2026-12-03T11:00:00+05:30"}}')
    now = dt.datetime(2026, 12, 3, 11, 0, 10, tzinfo=IST)
    assert read_live_view(now, p) is not None
    assert read_live_view(now + dt.timedelta(minutes=5), p) is None
    assert read_live_view(now + dt.timedelta(days=1), p) is None


def test_drain_feeds_the_holdback(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, DAY)
    rec.meta("data", at(9, 0), META)
    quotes(rec, at(9, 15), 60, 0)
    lv = LiveView(startup(), tmp_path / DAY, META, {"session_type": "NORMAL"})
    fed = lv.poll()
    assert lv.pending  # the last 1.5 s wait for the other streams
    assert lv.drain() > 0
    assert not lv.pending
    assert lv.records == 61  # the META and all 60 quotes
    assert fed < 61
    rec.close()


def test_live_view_runs_the_options_desk_on_the_chain(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, DAY)
    rec.meta("data", at(9, 0), {**META, "spot": "NSE:NIFTY50-INDEX"})
    quotes(rec, at(9, 15), 30, 0)
    legs = []
    for k in (25850, 25900, 25950):
        for kind, ltp in (("CE", 120.0 - (k - 25900) / 2), ("PE", 110.0 + (k - 25900) / 2)):
            legs.append({"symbol": f"NSE:NIFTY{k}{kind}", "option_type": kind, "strike_price": k, "ltp": ltp,
                         "bid": ltp - 0.5, "ask": ltp + 0.5, "oi": 100000, "oich": 500, "prev_oi": 99500,
                         "volume": 5000, "greeks": {"iv": 12.0, "delta": 0.5, "gamma": 0.001, "theta": -9.0,
                                                    "vega": 12.0}})  # fmt: skip
    resp = {"s": "ok", "data": {"expiryData": [{"date": "09-12-2026", "expiry": "1796800000"}],
                                "optionsChain": [{"symbol": "NSE:NIFTY50-INDEX", "option_type": "", "strike_price": -1,
                                                  "ltp": 25905.0, "fp": 25920.0}, *legs],
                                "callOi": 300000, "putOi": 300000}}  # fmt: skip
    rec.json("chain", at(9, 15, 20), 0, {"expiry_epoch": None, "resp": resp})
    rec.flush()
    lv = LiveView(startup(), tmp_path / DAY, {**META, "spot": "NSE:NIFTY50-INDEX"}, {"session_type": "NORMAL"})
    lv.poll()
    lv.drain()
    out = lv.payload(dt.datetime(2026, 12, 3, 9, 16, tzinfo=IST), 1.0)
    assert len(out["options"]["rows"]) == 6
    assert out["options"]["rows"][0]["iv"] == 0.12
    assert "desk" in out["options"]
    ex = out["options"]["expiries"]
    assert ex
    assert ex[0]["rows"]
    assert ex[0]["expiry"] == out["options"]["expiry"]
    rec.close()


def test_exchange_candles_override_print_bars(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, DAY)
    rec.meta("data", at(9, 0), META)
    quotes(rec, at(9, 16), 120, 0)  # prints 09:16–09:19; the sign-in came late
    t0, t1 = at(9, 15) // S, at(9, 16) // S
    rec.json("candles", at(9, 17, 4), 0, {"resolution": "1", "resp": {"s": "ok", "candles": [
        [t0, 25880.0, 25930.0, 25870.0, 25899.0, 9100], [t1, 25899.5, 25999.0, 25801.0, 25905.0, 6500]]}})  # fmt: skip
    rec.flush()
    lv = LiveView(startup(), tmp_path / DAY, META, {"session_type": "NORMAL"})
    lv.poll()
    out = lv.payload(dt.datetime(2026, 12, 3, 9, 21, tzinfo=IST), 1.0)
    b915, b916 = out["bars"][0], out["bars"][1]
    assert (b915["src"], b915["o"], b915["h"], b915["delta"]) == ("EXCHANGE", 25880.0, 25930.0, None)  # pre-print
    assert (b916["src"], b916["h"], b916["l"], b916["v"]) == ("EXCHANGE", 25999.0, 25801.0, 6500.0)
    assert b916["delta"] is not None  # aggressor delta still from the prints
    assert out["bars"][-1]["src"] == "LIVE"
    assert out["bars"][-1]["forming"]
    assert len(out["vwap_curve"]["values"]) == len(out["bars"])
    assert out["indicators"]["high"] == 25999.0
    rec.close()


def test_data_state_lines_never_crash_and_are_debounced(tmp_path: Path) -> None:
    """2026-12-04: a DEGRADED line used a category outside the terminal catalogue and crashed the live view
    every time thin coverage held 30 s (12 restarts, chain frozen at 10:29). Every state path is exercised."""
    rec = Recorder(tmp_path, DAY)
    rec.meta("data", at(9, 0), META)
    lv = LiveView(startup(), tmp_path / DAY, META, {"session_type": "NORMAL"})
    s = 1_000_000_000
    t0 = int(dt.datetime(2026, 12, 3, 9, 5, tzinfo=IST).timestamp()) * s
    seq = [(0, "NO_TRADE"), (40, "NO_TRADE"), (900, "OK"), (935, "OK"), (1000, "DEGRADED"), (1010, "OK"),
           (1100, "DEGRADED"), (1135, "DEGRADED"), (1200, "NO_TRADE"), (1235, "NO_TRADE"), (1300, "OK"),
           (1335, "OK")]  # fmt: skip
    for dt_s, st in seq:
        lv._data_state_event(t0 + dt_s * s, st, {"data_quality_flags": ["COVERAGE_INSUFFICIENT"]})
    msgs = [ln.message for ln in lv.ob.terminal.lines]
    assert any("Feeds connected" in m for m in msgs)
    assert any("DEGRADED" in m for m in msgs)
    assert sum("DEGRADED" in m for m in msgs) == 1  # the 10 s blip at 1000 s is not printed
    assert any("NO_TRADE" in m for m in msgs)
    assert any("back to OK" in m for m in msgs)


def test_each_desk_checks_its_own_data_and_the_close_cuts_the_charts(tmp_path: Path) -> None:
    """Owner 2026-12-04: Orderbook / Indicators / Options / Strategies / Memory each check their own input;
    a backlog after a restart is CATCHING_UP (every desk DATA UPDATE FAILED); nothing after 15:30 reaches
    the desks or the charts."""
    from engine.plumbing.live_view import CATCHUP_LAG_SEC

    rec = Recorder(tmp_path, DAY)
    rec.meta("data", at(9, 0), META)
    vol = quotes(rec, at(15, 25), 150, 0)  # 15:25:00 - 15:29:58
    quotes(rec, at(15, 31), 60, vol)  # after the close: must be ignored
    lv = LiveView(startup(), tmp_path / DAY, META, {"session_type": "NORMAL", "previous": [{"poc": 1.0}]})
    lv.drain()
    p = lv.payload(dt.datetime(2026, 12, 3, 15, 40, tzinfo=IST), None)
    assert p["bars"]
    assert max(b["t"] for b in p["bars"]) < "2026-12-03T15:30"
    assert lv.last_ns <= at(15, 30) + 2 * S

    # in session: futures quotes fresh, no depth, no chain → Orderbook and Options fail, Indicators ok
    now = dt.datetime.fromtimestamp((at(15, 29, 58) + S) / S, tz=IST)
    h = lv.health(now, rec_ns=at(15, 29, 58))
    assert h["status"] == "LIVE"
    assert h["desks"]["indicators"]["ok"]
    assert not h["desks"]["orderbook"]["ok"]
    assert "no order-book depth" in h["desks"]["orderbook"]["reason"]
    assert not h["desks"]["options"]["ok"]
    assert not h["desks"]["strategies"]["ok"]  # its inputs failed
    assert h["desks"]["memory"]["ok"]

    # the recording is far ahead of what was processed: catching up, every desk failed, view withheld
    h2 = lv.health(now, rec_ns=lv.last_ns + int((CATCHUP_LAG_SEC + 50) * S))
    assert h2["status"] == "CATCHING_UP"
    assert all(not d["ok"] and "catching up" in d["reason"] for d in h2["desks"].values())

    # the recorder stopped writing 60 s ago: STALLED
    h3 = lv.health(now, rec_ns=lv.last_ns - 60 * S)
    assert h3["status"] == "STALLED"

    # after the close: CLOSED, nothing flagged
    h4 = lv.health(dt.datetime(2026, 12, 3, 15, 40, tzinfo=IST), rec_ns=lv.last_ns)
    assert h4["status"] == "CLOSED"
    assert all(d["ok"] for d in h4["desks"].values())
    pv = lv.payload(now, 3.0, h)
    assert pv["live"]["status"] == "LIVE"
    assert pv["live"]["desks"]["options"]["ok"] is False


def test_restart_resumes_from_a_checkpoint_identically(tmp_path: Path) -> None:
    """Owner 2026-12-04 16:42: a restart must not replay the day. A view saved, reloaded and fed the rest of
    the recording ends exactly where an uninterrupted one does; other code or config is never resumed."""
    from engine.plumbing import checkpoint

    cfg = startup()
    rec = Recorder(tmp_path, DAY)
    rec.meta("data", at(9, 0), META)
    vol = quotes(rec, at(9, 15), 150, 0)
    a = LiveView(cfg, tmp_path / DAY, META, {"session_type": "NORMAL"})
    a.poll()
    ck = tmp_path / "live_checkpoint.pkl"
    checkpoint.save_now(a, cfg, ck, "fp1")
    assert checkpoint.load(ck, cfg, "other-code") is None
    b = checkpoint.load(ck, cfg, "fp1")
    assert isinstance(b, LiveView)
    assert b.cfg is cfg  # re-bound to the running config, never stored
    quotes(rec, at(9, 20, 2), 150, vol)  # what was recorded after the checkpoint
    full = LiveView(cfg, tmp_path / DAY, META, {"session_type": "NORMAL"})
    for v in (b, full):
        v.drain()
    now = dt.datetime(2026, 12, 3, 9, 30, tzinfo=IST)
    pb, pf = b.payload(now, None), full.payload(now, None)
    assert b.records == full.records
    assert pb["bars"] == pf["bars"]
    assert pb["indicators"] == pf["indicators"]
    assert pb["orderbook"]["cvd"] == pf["orderbook"]["cvd"]


def test_atrs_carry_on_from_the_previous_sessions(tmp_path: Path) -> None:
    """Owner 2026-12-21 03:42: the 5-minute S/R ATR, the swing ATR and the 1-minute ATR continue from earlier
    sessions as on a charting platform, so they exist at 09:15; on a futures roll the old contract's close is used."""
    from engine.ind import sr_battle

    hist = []
    for k, day in enumerate(("2026-12-01", "2026-12-02")):
        t0 = dt.datetime.fromisoformat(f"{day}T09:15:00+05:30")
        hist += [{"t": (t0 + dt.timedelta(minutes=i)).isoformat(), "h": 25010.0 + k, "l": 24990.0 + k,
                  "c": 25000.0 + k, "v": 100.0, "o": 25000.0 + k, "session": day} for i in range(375)]  # fmt: skip
    try:
        syms = {"2026-12-01": "NSE:NIFTY26DECFUT", "2026-12-02": "NSE:NIFTY26DECFUT"}
        lv = LiveView(startup(), tmp_path / DAY, META, {"session_type": "NORMAL", "history": hist,
                                                         "session_symbols": syms})  # fmt: skip
        assert lv.atr_seed["atr5"] is not None
        assert abs(lv.atr_seed["atr5"] - 20.0) < 0.5
        assert sr_battle.range5([]) == lv.atr_seed["atr5"]
        assert sr_battle.ATR_SEED["close"] == 25001.0
        assert lv.ob.swing_atr.value is not None
        # VWAP continuous from the previous session (owner 2026-12-21 03:52): the desk's window opens with
        # yesterday's last session of minutes and the history bars carry the continuous value
        assert len(lv.ind.cont.groups) == lv.ind.cont_size
        assert abs(lv.ind.cont.acc().value() - 25001.0) < 1e-6
        assert hist[-1]["vwap"] == 25001.0
        assert hist[375]["vwap"] == round((374 * 25000.0 + 25001.0) / 375, 2)  # no reset at the open
        assert lv.ob.atr_1m is None or lv.ob.atr_1m.value is not None
        rolled = {"2026-12-01": "NSE:NIFTY26NOVFUT", "2026-12-02": "NSE:NIFTY26NOVFUT"}
        LiveView(
            startup(), tmp_path / DAY, META, {"session_type": "NORMAL", "history": hist, "session_symbols": rolled}
        )
        assert sr_battle.ATR_SEED["close"] == 25001.0  # a roll: the old contract's close (owner 2026-12-21 03:52)
        LiveView(startup(), tmp_path / DAY, META, {"session_type": "NORMAL"})
        assert sr_battle.ATR_SEED is None
    finally:
        sr_battle.set_atr_seed(None)


def test_watchlist_stock_quotes_are_dropped_as_read(tmp_path: Path) -> None:
    """2026-12-28: the data stream carries every watchlist stock's quotes; the (Nifty) live view keeps only Nifty
    and India VIX records, so a catch-up never holds the stocks' quotes in memory (OOM-killed at every restart)."""
    rec = Recorder(tmp_path, DAY)
    rec.meta("data", at(9, 0), META)
    quotes(rec, at(9, 15), 60, 0)
    for i in range(300):  # stock quotes interleaved with the future's
        t = at(9, 15) + i * 400_000_000
        rec.json("data", t, t, {"symbol": "NSE:HDFCBANK-EQ", "ltp": 980.0, "bid_price": 979.9, "ask_price": 980.1})
    rec.json("data", at(9, 16), at(9, 16), {"symbol": "NSE:INDIAVIX-INDEX", "ltp": 11.2})
    rec.flush()
    lv = LiveView(startup(), tmp_path / DAY, META, {"session_type": "NORMAL"})
    lv.poll()
    lv.drain()
    assert lv.records == 62  # the META, the future's 60 quotes and VIX — none of the stock's 300
    assert "NSE:HDFCBANK-EQ" not in lv.quotes
    assert lv.quotes["NSE:INDIAVIX-INDEX"]["ltp"] == 11.2
    rec.close()
