"""NIFTYFUT in the TBT watchlist (owner 2027-01-01 00:19): the Nifty future with the index as its cash line."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

from engine.core import black76_greeks
from engine.plumbing.swing_view import chain_gex
from engine.plumbing.symbols import Instrument, SymbolMaster
from engine.plumbing.watchlist import QuoteBoard, cash_symbol, is_index, master_name, resolve, tbt_groups

TODAY = dt.date(2027, 1, 1)


def test_names_and_symbols() -> None:
    assert is_index("niftyfut")
    assert not is_index("SBIN")
    assert cash_symbol("NIFTYFUT") == "NSE:NIFTY50-INDEX"
    assert cash_symbol("SBIN") == "NSE:SBIN-EQ"
    assert master_name("NIFTYFUT") == "NIFTY"


def test_resolve_takes_the_nifty_future_and_the_index_row() -> None:
    m = SymbolMaster([
        Instrument("NSE:NIFTY27JANFUT", "NIFTY", "NIFTY", "FUT", 65, 0.1, dt.date(2027, 1, 27), None, "0915-1530"),
        Instrument("NSE:NIFTY50-INDEX", "NIFTY 50", "NIFTY", "INDEX", 1, 0.05, None, None, "0915-1530"),
    ])  # fmt: skip
    (it,) = resolve(m, ["NIFTYFUT"], TODAY)
    assert (it.name, it.fut, it.eq, it.lot) == ("NIFTYFUT", "NSE:NIFTY27JANFUT", "NSE:NIFTY50-INDEX", 65)


def test_the_nifty_future_takes_one_tbt_slot_once() -> None:
    items = [SimpleNamespace(fut=f"F{k}") for k in range(14)] + [SimpleNamespace(fut="NSE:NIFTY27JANFUT")]
    g = tbt_groups("NSE:NIFTY27JANFUT", items)  # type: ignore[arg-type]
    flat = [x for grp in g for x in grp]
    assert len(flat) == 15
    assert flat.count("NSE:NIFTY27JANFUT") == 1


def test_index_quote_takes_the_future_volume_and_vwap(tmp_path: Path) -> None:
    it = SimpleNamespace(name="NIFTYFUT", fut="NSE:NIFTY27JANFUT", eq="NSE:NIFTY50-INDEX", lot=65, tick=0.1)
    qb = QuoteBoard([it], tmp_path / "quotes.json")  # type: ignore[list-item]
    fut = {"symbol": "NSE:NIFTY27JANFUT", "ltp": 26150.0, "vol_traded_today": 1_200_000, "avg_trade_price": 26120.0}
    qb.update(fut, now=1.0)
    qb.update({"symbol": "NSE:NIFTY50-INDEX", "ltp": 26050.0}, now=2.0)
    qb.write(3.0)
    d = json.loads((tmp_path / "quotes.json").read_text())["stocks"]["NIFTYFUT"]
    assert d["EQ"]["vol"] == 1_200_000
    assert d["EQ"]["atp"] == 26020.0  # the future's VWAP less the 100-point basis
    assert d["fut_symbol"] == "NSE:NIFTY27JANFUT"


def test_chain_gex_signs_walls_and_flip() -> None:
    spot, exp, at = (
        26000.0,
        dt.date(2027, 1, 6),
        dt.datetime(2027, 1, 1, 10, 0, tzinfo=dt.timezone(dt.timedelta(hours=5.5))),
    )
    strikes = [
        {"strike": 25800.0, "ce_oi": 1e6, "pe_oi": 9e6, "ce_iv": 12.0, "pe_iv": 12.0},
        {"strike": 26000.0, "ce_oi": 4e6, "pe_oi": 4e6, "ce_iv": 11.0, "pe_iv": 11.0},
        {"strike": 26200.0, "ce_oi": 9e6, "pe_oi": 1e6, "ce_iv": 11.5, "pe_iv": 11.5},
    ]
    g = chain_gex(strikes, spot, exp, at)
    assert g is not None
    assert g["call_wall"] == 26200.0
    assert g["put_wall"] == 25800.0
    assert g["regime"] in ("POSITIVE", "NEGATIVE")
    assert "UNVALIDATED_CONVENTION" in g["flags"]
    t = (dt.datetime(2027, 1, 6, 15, 30, tzinfo=at.tzinfo) - at).total_seconds() / (365 * 86400)
    want = 0.0
    for k in strikes:
        gm = black76_greeks("CE", spot, k["strike"], t, k["ce_iv"] / 100)
        assert gm is not None
        want += gm.gamma * (k["ce_oi"] - k["pe_oi"]) * spot * spot * 0.01
    assert abs(g["net"] - want) / abs(want) < 1e-6
    assert chain_gex([], spot, exp, at) is None


def test_level_gex_sums_the_strikes_in_the_zone() -> None:
    from engine.plumbing.swing_view import level_gex

    gex = {"step": 50.0, "per": [[25900.0, -3.0], [25950.0, -1.0], [26000.0, 4.0], [26100.0, 2.5]]}
    zones = [{"price": 25950.0, "low": 25920.0, "high": 25960.0}, {"price": 26090.0, "low": 26080.0, "high": 26095.0},
             {"price": 27000.0, "low": 26990.0, "high": 27010.0}]  # fmt: skip
    level_gex(zones, gex)
    assert zones[0]["gex_cr"] == -4.0  # 25900 and 25950 (zone ± half a step): negative, moves amplified
    assert zones[1]["gex_cr"] == 2.5
    assert zones[2]["gex_cr"] is None  # no strike within a step
    level_gex(zones, None)
    assert zones[0]["gex_cr"] is None


def test_nifty_chart_draws_the_current_month_future(tmp_path: Path) -> None:
    from engine.plumbing.swing_view import chart_line, line_quote, shift_chain

    (tmp_path / "swing").mkdir()
    (tmp_path / "swing" / "quotes.json").write_text(json.dumps(
        {"ts": 1, "stocks": {"NIFTYFUT": {"fut_symbol": "NSE:NIFTY27JANFUT"}}}))  # fmt: skip
    assert chart_line(None, tmp_path, "NIFTYFUT") == ("FUT", "NSE:NIFTY27JANFUT")
    assert chart_line(None, tmp_path, "SBIN") == ("EQ", "NSE:SBIN-EQ")
    entry = {"EQ": {"ltp": 26000.0}, "FUT": {"ltp": 26110.0}}
    assert line_quote(entry, "NIFTYFUT")["ltp"] == 26110.0
    assert line_quote(entry, "SBIN")["ltp"] == 26000.0
    moved = shift_chain({"spot": 26000.0, "strikes": [{"strike": 26000.0, "ce_oi": 5}]}, 110.0)
    assert moved["spot"] == 26110.0
    assert moved["strikes"][0] == {"strike": 26110.0, "ce_oi": 5}
