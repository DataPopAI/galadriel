"""The swing watchlist's store (owner 2026-12-21 13:55): instruments, TBT grouping, chains, liquidity, flow rows."""

from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace

from engine.plumbing import swing_store as ss
from engine.plumbing.symbols import Instrument, SymbolMaster
from engine.plumbing.watchlist import StockChainPoller, resolve, tbt_groups

TODAY = dt.date(2026, 12, 21)


def _fut(name: str, exp: dt.date) -> Instrument:
    return Instrument(f"NSE:{name}26DECFUT", name, name, "FUT", 550, 0.1, exp, None, "0915-1530")


def test_resolve_skips_unknown_and_dedupes() -> None:
    m = SymbolMaster([_fut("SBIN", dt.date(2026, 12, 29)), _fut("ITC", dt.date(2026, 12, 29)),
                      Instrument("NSE:SBIN-EQ", "SBIN", "SBIN", "EQ", 1, 0.05, None, None, "0915-1530")])  # fmt: skip
    items = resolve(m, ["SBIN", "sbin", "ITC", "NOPE"], TODAY)
    assert [i.name for i in items] == ["SBIN", "ITC"]
    assert items[0].eq == "NSE:SBIN-EQ"
    assert items[1].eq is None


def test_tbt_groups_fit_prime_3x5() -> None:
    items = [SimpleNamespace(fut=f"F{k}") for k in range(14)]
    g = tbt_groups("NIFTY", items)  # type: ignore[arg-type]
    assert [len(x) for x in g] == [5, 5, 5]
    assert g[-1][-1] == "NIFTY"  # a free slot: the Nifty future
    g15 = tbt_groups("NIFTY", [SimpleNamespace(fut=f"F{k}") for k in range(15)])  # type: ignore[arg-type]
    assert all("NIFTY" not in x for x in g15)  # 15 stocks fill Prime's 15 slots
    assert sum(len(x) for x in g15) == 15
    g2 = tbt_groups("NIFTY", [SimpleNamespace(fut=f"F{k}") for k in range(20)])  # type: ignore[arg-type]
    assert sum(len(x) for x in g2) == 15


def test_stock_chain_poller_three_expiries_and_budget() -> None:
    items = [SimpleNamespace(name=n, eq=f"NSE:{n}-EQ") for n in ("A", "B")]
    exps = [{"date": "30-12-2026", "expiry": "111"}, {"date": "27-01-2027", "expiry": "222"},
            {"date": "24-02-2027", "expiry": "333"}, {"date": "31-03-2027", "expiry": "444"}]  # fmt: skip
    calls, got = [], []

    def fetch(sym: str, ts: str) -> dict:
        calls.append((sym[4], ts))
        return {"s": "ok", "data": {"expiryData": exps, "optionsChain": []}}

    p = StockChainPoller(items, fetch, lambda: True, lambda ns, o: got.append((o["underlying"], o["expiry"])),  # type: ignore[arg-type]
                         120, lambda: True)  # fmt: skip
    for _ in range(12):
        p.step()
    # the first pass learns each stock's expiries from its nearest poll (no timestamp); then one poll per expiry
    assert calls[:1] == [("A", "")]
    assert ("A", "222") in calls
    assert ("A", "333") in calls
    assert ("A", "444") not in calls  # three expiries only
    assert ("B", "") in calls
    assert ("A", "24-02-2027") in got
    assert p.expiries["A"][2] == ("24-02-2027", "333")
    q = StockChainPoller(items[:1], fetch, lambda: False, lambda ns, o: None, 120, lambda: True)  # type: ignore[arg-type]
    q.step()
    assert q.stats["skipped_budget"] == 1


def _resp(spot: float) -> dict:
    rows = [{"option_type": "", "ltp": spot, "strike_price": -1}]
    for k, ce, pe in ((780, 100, 900), (800, 500, 600), (820, 1200, 100)):
        rows += [{"option_type": "CE", "strike_price": k, "oi": ce, "iv": 20.0, "ltp": 5},
                 {"option_type": "PE", "strike_price": k, "oi": pe, "iv": 22.0, "ltp": 5}]  # fmt: skip
    return {"s": "ok", "data": {"optionsChain": rows, "expiryData": [{"date": "30-12-2026", "expiry": "1"}]}}


def test_chain_snapshot_walls_pcr_pain() -> None:
    exp, spot, summ, strikes = ss.chain_snapshot(_resp(805))
    assert exp == dt.date(2026, 12, 30)
    assert spot == 805
    assert summ["call_walls"][0] == 820
    assert summ["put_walls"][0] == 780
    assert summ["pcr"] == round(1600 / 1800, 3)
    assert summ["atm"] == 800
    assert summ["atm_iv"] == 21.0
    assert len(strikes) == 3


def test_chain_rows_one_per_window_per_expiry() -> None:
    base = int(dt.datetime(2026, 12, 21, 10, 0, tzinfo=ss.IST).timestamp()) * 1_000_000_000
    m = 60 * 1_000_000_000
    objs = [(base + k * m, {"underlying": "SBIN", "expiry": "30-12-2026", "resp": _resp(800 + k)}) for k in range(20)]
    objs += [(base + k * m, {"underlying": "SBIN", "expiry": "27-01-2027", "resp": _resp(800 + k)}) for k in range(5)]
    rows = ss.chain_rows(objs, TODAY)
    assert len(rows) == 5  # 5-minute windows (owner 2026-12-23): Dec 10:00, 10:05, 10:10, 10:15; Jan 10:00
    assert {r[1] for r in rows} == {dt.date(2026, 12, 30), dt.date(2027, 1, 27)}
    dec = [r for r in rows if r[1] == dt.date(2026, 12, 30)]
    assert dec[0][4] == 804  # the last poll of the first window


def test_combine_three_expiries_weights_oi_and_gamma() -> None:
    today = dt.date(2026, 12, 21)

    def snap(exp: dt.date, ce: float, pe: float, g: float, iv: float) -> dict:
        return {"expiry": exp, "spot": 800.0, "summary": {"atm_iv": iv},
                "strikes": [{"strike": 800.0, "ce_oi": ce, "pe_oi": pe, "ce_gamma": g, "pe_gamma": g}]}  # fmt: skip

    comb = ss.combine_chains([snap(dt.date(2026, 12, 28), 1000, 1000, 0.02, 30.0),  # 7 days: weight 1/3
                              snap(dt.date(2027, 1, 25), 600, 300, 0.01, 25.0),  # 35 days: 1
                              snap(dt.date(2027, 2, 22), 100, 100, 0.005, 24.0)], today)  # fmt: skip
    k = comb["strikes"][0]
    assert comb["weights"]["2026-12-28"] == round(7 / 21, 3)
    assert k["ce_oi"] == round(1000 * 7 / 21 + 600 + 100)
    # OI × gamma equals the weighted sum across expiries (GEX aggregated over expirations)
    assert abs(k["ce_gamma"] * (1000 * 7 / 21 + 600 + 100) - (1000 * 7 / 21 * 0.02 + 600 * 0.01 + 100 * 0.005)) < 1e-9
    # the 21-day IV sits between the 7-day and the 35-day IV, read in total variance
    assert 25.0 < comb["horizon_iv"] < 30.0
    assert ss.expiry_weight(dt.date(2026, 12, 20), today) == 0.0
    assert ss.expiry_weight(dt.date(2026, 12, 22), today) == ss.EXPIRY_FLOOR


def test_liquidity_grades() -> None:
    assert ss.liquidity(1_500e7, 4, 5e7, 0.1, 1000)[0] == "HIGH"  # 4 ticks of 0.1 at ₹1,000 = 4 bps
    assert ss.liquidity(1_500e7, 14, 5e7, 0.1, 1000)[0] == "MEDIUM"  # 14 bps: one step down
    assert ss.liquidity(400e7, 2, 30e5, 0.05, 300)[0] == "LOW"  # thin top 5: one step down
    assert ss.liquidity(None, None, None)[0] == "LOW"
    assert ss.liquidity(1_500e7, 4, None, 0.1, 1000)[1]["spread_bps"] == 4.0


def test_profile_tick_follows_price() -> None:
    assert ss.profile_tick(1000, 0.1) == 0.5
    assert ss.profile_tick(300, 0.05) == 0.15
    assert ss.profile_tick(50, 0.05) == 0.05


def test_flow_rows_cvd_and_cells() -> None:
    cell = SimpleNamespace(bid_vol=30, ask_vol=70, uncl=0)
    bars = [SimpleNamespace(bar_ts=k * 60 * 1_000_000_000, volume=100, delta=40, unclassified=0, cells={8000: cell})
            for k in range(2)]  # fmt: skip
    rows = ss.flow_rows("SBIN", {"tick": 0.1, "symbol": "NSE:SBIN26DECFUT", "bars": bars}, TODAY)
    assert [r[9] for r in rows] == [40, 80]
    assert rows[0][5] == 70
    assert json.loads(rows[0][10]) == [[800.0, 30, 70, 0]]


def test_replay_watchlist_builds_a_desk_per_stock_from_its_own_frames(tmp_path) -> None:
    from fyers_apiv3.FyersWebsocket import msg_pb2  # spec-lint: allow GAL003 builds a protocol frame to replay

    from engine.plumbing.recorder import Recorder
    from shared.config import startup

    s = 1_000_000_000
    t0 = int(dt.datetime(2026, 12, 3, 9, 15, tzinfo=ss.IST).timestamp()) * s
    rec = Recorder(tmp_path, "2026-12-03")
    fut = "NSE:SBIN26DECFUT"

    def snap(t: int, mid: float) -> bytes:
        m = msg_pb2.SocketMessage()
        m.snapshot = True
        f = m.feeds[fut]
        f.ticker = fut
        f.snapshot = True
        f.feed_time.value = t // 1_000_000
        for k in range(50):
            b, a = f.depth.bids.add(), f.depth.asks.add()
            b.price.value, b.qty.value, b.nord.value, b.num.value = round((mid - 0.1 * (k + 1)) * 100), 750, 3, k
            a.price.value, a.qty.value, a.nord.value, a.num.value = round((mid + 0.1 * (k + 1)) * 100), 750, 3, k
        f.depth.tbq.value, f.depth.tsq.value = 37500, 37500
        return m.SerializeToString()

    rec.raw("tbt", t0, t0, snap(t0, 800.0))
    vol = 0
    for i in range(300):  # 10 minutes of quotes, trading at the ask
        t = t0 + i * 2 * s
        vol += 750
        rec.json("data", t, t, {"symbol": fut, "ltp": 800.1, "vol_traded_today": vol, "last_traded_time": t // s,
                                "avg_trade_price": 800.05, "bid_price": 799.9, "ask_price": 800.1})  # fmt: skip
        if i % 30 == 0:
            rec.raw("tbt", t, t, snap(t, 800.0))
    rec.json("data", t0 + 700 * s, t0 + 700 * s, {"symbol": "NSE:OTHER", "ltp": 1})
    rec.close()
    watch = [{"name": "SBIN", "fut": fut, "tick": 0.1, "lot": 750}, {"name": "ITC", "fut": "NSE:ITC26DECFUT",
                                                                    "tick": 0.05, "lot": 1600}]  # fmt: skip
    res = ss.replay_watchlist(tmp_path / "2026-12-03", watch, startup(), dt.time(9, 15), dt.time(15, 30))
    assert set(res) == {"SBIN"}  # ITC had no frames
    r = res["SBIN"]
    assert r["quality"]["tbt_updates"] > 0
    assert r["summary"]["samples"] > 0
    assert r["summary"]["imbalance"]["I5"]["mean"] == 0.0  # a symmetric book
    assert r["summary"]["spread_ticks_median"] == 2
    rows = ss.flow_rows("SBIN", r, dt.date(2026, 12, 3))
    assert rows
    assert sum(x[4] for x in rows) > 0


def test_fill_greeks_recovers_iv_and_gamma_for_stock_chains() -> None:
    from engine.core.black76 import black76_greeks, black76_price
    from engine.plumbing.clock import IST
    from engine.plumbing.swing_store import fill_greeks

    exp = dt.date(2026, 12, 29)
    at = dt.datetime(2026, 12, 22, 9, 50, tzinfo=IST)
    t = (dt.datetime.combine(exp, dt.time(15, 30), IST) - at).total_seconds() / (365 * 86400)
    f = 1081.0  # forward above the 1078.8 spot (carry)
    strikes = [{"strike": float(k), "ce_oi": 1e5, "pe_oi": 1e5, "ce_ltp": round(black76_price("CE", f, k, t, 0.22), 2),
                "pe_ltp": round(black76_price("PE", f, k, t, 0.22), 2)} for k in range(1000, 1170, 10)]  # fmt: skip
    assert fill_greeks(strikes, 1078.8, exp, at)
    mid = next(k for k in strikes if k["strike"] == 1080.0)
    assert abs(mid["ce_iv"] - 22.0) < 0.5
    assert mid["ce_iv"] == mid["pe_iv"]
    g = black76_greeks("CE", f, 1080.0, t, 0.22)
    assert g is not None
    assert abs(mid["ce_gamma"] - g.gamma) / g.gamma < 0.05
    # vendor greeks are kept
    vend = [{"strike": 1080.0, "ce_ltp": 13.1, "pe_ltp": 12.9, "ce_iv": 30.0}]
    assert not fill_greeks(vend, 1078.8, exp, at)
    assert vend[0]["ce_iv"] == 30.0


def test_chain_snapshot_reads_the_nested_greeks_of_options_chain_v3() -> None:
    from engine.plumbing.swing_store import chain_snapshot, fill_greeks

    resp = {"data": {"expiryData": [{"date": "28-04-2026", "expiry": "1777370400"}], "optionsChain": [
        {"ltp": 2538, "option_type": "", "strike_price": -1, "symbol": "NSE:TCS-EQ"},
        {"ltp": 19.5, "ltpch": -1.3, "oi": 1456350, "oich": -16100, "prev_oi": 1472450, "bid": 19.4, "ask": 19.8,
         "option_type": "PE", "strike_price": 2400, "volume": 421400,
         "greeks": {"delta": -0.21, "gamma": 0.0018, "theta": -1.27, "vega": 1.61, "iv": 28.71}},
        {"ltp": 146, "oi": 644350, "oich": 875, "option_type": "CE", "strike_price": 2400, "volume": 7000,
         "greeks": {"delta": 0.79, "gamma": 0.0018, "theta": -1.27, "vega": 1.61, "iv": 28.71}},
    ]}}  # fmt: skip
    exp, spot, summary, strikes = chain_snapshot(resp)
    assert spot == 2538.0
    k = strikes[0]
    assert k["pe_iv"] == 28.71
    assert k["ce_gamma"] == 0.0018
    assert k["pe_delta"] == -0.21
    assert k["pe_bid"] == 19.4
    assert k["pe_prev_oi"] == 1472450
    assert k["pe_ltpch"] == -1.3
    assert summary["atm_iv"] == 28.71
    # vendor greeks present: nothing is recomputed
    assert not fill_greeks(strikes, spot, exp, dt.datetime(2026, 4, 20, 10, 0, tzinfo=dt.UTC))


def test_stock_chain_poller_two_tiers_and_budget_retry() -> None:
    a = [SimpleNamespace(name="A", eq="NSE:A-EQ")]
    b = [SimpleNamespace(name=n, eq=f"NSE:{n}-EQ") for n in ("B1", "B2")]
    p = StockChainPoller(a, lambda s, t: {}, lambda: True, lambda ns, o: None, 15, lambda: True,  # type: ignore[arg-type]
                         extra=b, extra_every_sec=30)  # type: ignore[arg-type]  # fmt: skip
    pairs = p._pairs()
    assert p.cycle_sec == 30
    assert sum(1 for it, _ in pairs if it.name == "A") == 2 * 3  # Tier A twice per 30 s cycle
    assert sum(1 for it, _ in pairs if it.name == "B1") == 3  # Tier B once
    # a refused budget slot retries the same pair on the next turn
    ok = iter([False, True])
    calls: list[str] = []
    q = StockChainPoller(a, lambda s, t: calls.append(s) or {}, lambda: next(ok), lambda ns, o: None, 15,  # type: ignore[arg-type, func-returns-value]
                         lambda: True)  # fmt: skip
    q.step()
    q.step()
    assert calls == ["NSE:A-EQ"]
    assert q.k == 1


def test_replay_l1_classifies_data_socket_prints(tmp_path) -> None:
    from engine.plumbing.recorder import Recorder

    s = 1_000_000_000
    t0 = int(dt.datetime(2026, 12, 3, 9, 15, tzinfo=ss.IST).timestamp()) * s
    rec = Recorder(tmp_path, "2026-12-03")
    fut = "NSE:TCS26DECFUT"
    vol = 1000
    rec.json("data", t0, t0, {"symbol": fut, "ltp": 3000.0, "vol_traded_today": vol, "last_traded_time": t0 // s,
                              "bid_price": 2999.9, "ask_price": 3000.1, "bid_size": 600, "ask_size": 200})  # fmt: skip
    for i in range(1, 121):  # two minutes: buys at the ask in the first, sells at the bid in the second
        t = t0 + i * s
        vol += 100
        px = 3000.1 if i <= 60 else 2999.9
        q = {"bid_price": 2999.9, "ask_price": 3000.1, "bid_size": 600, "ask_size": 200}
        rec.json("data", t, t, {"symbol": fut, "ltp": px, "vol_traded_today": vol, "last_traded_time": t // s, **q})
    rec.close()
    watch = [{"name": "TCS", "fut": fut, "tick": 0.1, "lot": 175, "tier": "B"}]
    res = ss.replay_l1(tmp_path / "2026-12-03", watch, dt.time(9, 15), dt.time(15, 30))
    r = res["TCS"]
    assert r["summary"]["data_tier"] == "L1"
    assert r["summary"]["spread_ticks_median"] == 2
    assert r["summary"]["imbalance"]["I1"]["mean"] == 0.5
    rows = ss.flow_rows_l1("TCS", r, dt.date(2026, 12, 3))
    assert [(x[5], x[6]) for x in rows] == [(5900, 0), (100, 5900), (0, 100)]  # buys at the ask, then sells at the bid
    assert rows[-1][9] == 6000 - 6000  # CVD back to zero after the selling minute
