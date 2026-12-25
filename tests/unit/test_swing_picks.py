"""Swing option picks (engine/opt/swing_picks.py) and the live quote board (engine/plumbing/watchlist.QuoteBoard)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from engine.core.black76 import black76_greeks, black76_price
from engine.opt.swing_picks import plan, swing_picks
from engine.plumbing.clock import IST
from engine.plumbing.swing_view import quote
from engine.plumbing.watchlist import QuoteBoard, WatchItem

AT = dt.datetime(2026, 12, 22, 12, 0, tzinfo=IST)


def _lv(s: float, r: float) -> list[dict[str, object]]:
    return [
        {"label": "S1", "role": "SUPPORT", "price": s, "low": s - 3, "high": s + 3, "score": 0.6},
        {"label": "R1", "role": "RESISTANCE", "price": r, "low": r - 3, "high": r + 3, "score": 0.6},
    ]


def _snap(exp: dt.date, spot: float, iv: float = 0.22) -> dict[str, object]:
    t = (dt.datetime.combine(exp, dt.time(15, 30), IST) - AT).total_seconds() / (365 * 86400)
    strikes = []
    for k in range(900, 1260, 20):
        row: dict[str, object] = {"strike": float(k)}
        for side, kind in (("ce", "CE"), ("pe", "PE")):
            p = black76_price(kind, spot, k, t, iv)
            g = black76_greeks(kind, spot, k, t, iv)
            assert p is not None
            assert g is not None
            row |= {f"{side}_ltp": round(p, 2), f"{side}_bid": round(p * 0.99, 2), f"{side}_ask": round(p * 1.01, 2),
                    f"{side}_iv": iv * 100, f"{side}_delta": g.delta, f"{side}_gamma": g.gamma,
                    f"{side}_theta": g.theta / 365, f"{side}_oi": 1e5, f"{side}_vol": 1e4}  # fmt: skip
        strikes.append(row)
    return {"expiry": exp.isoformat(), "spot": spot, "summary": {"atm_iv": iv * 100}, "strikes": strikes}


def test_plan_targets_and_stops_at_the_levels() -> None:
    p = plan(1000.0, 20.0, _lv(990.0, 1080.0))
    ce = p["sides"]["CE"]
    assert ce["target"] == 1077.0
    assert ce["stop"] == 982.0
    assert ce["ok"]
    assert not p["sides"]["PE"]["ok"]


def test_call_near_support_skips_the_near_expiry() -> None:
    snaps = [_snap(dt.date(2026, 12, 29), 1000.0), _snap(dt.date(2027, 1, 25), 1000.0)]
    out = swing_picks(1000.0, 20.0, _lv(990.0, 1080.0), snaps, at=AT, lot=750)
    assert out["bias"] == "CE"
    assert out["expiry"] == "2027-01-25"
    best = out["picks"]["CE"][0]
    assert 0.35 <= best["delta"] <= 0.70
    assert best["value_at_target"] > best["entry"] > best["value_at_stop"]
    assert best["rr"] > 1
    assert out["lot"] == 750


def test_mid_range_is_wait() -> None:
    out = swing_picks(1035.0, 20.0, _lv(990.0, 1080.0), [_snap(dt.date(2027, 1, 25), 1035.0)], at=AT)
    assert out["bias"] == "WAIT"
    assert "mid-range" in out["why"][0]


def test_quote_board_writes_and_reads(tmp_path: Path) -> None:
    items = [WatchItem("SBIN", "NSE:SBIN26DECFUT", "NSE:SBIN-EQ", 750, 0.05, dt.date(2026, 12, 29))]
    path = tmp_path / "swing" / "quotes.json"
    qb = QuoteBoard(items, path)
    qb.update({"symbol": "NSE:SBIN-EQ", "ltp": 1078.5, "high_price": 1082.0, "vol_traded_today": 123}, now=100.0)
    qb.update({"symbol": "NSE:OTHER-EQ", "ltp": 1.0}, now=100.5)
    d = json.loads(path.read_text())
    assert d["stocks"]["SBIN"]["EQ"]["ltp"] == 1078.5
    assert d["stocks"]["SBIN"]["lot"] == 750
    q = quote(tmp_path, "SBIN", now=105.0)
    assert q["EQ"]["ltp"] == 1078.5
    assert q["EQ"]["high"] == 1082.0
    assert q["FUT"] is None
    assert quote(tmp_path, "SBIN", now=200.0)["EQ"] is None  # stale


def test_favourable_has_both_sides_even_when_waiting() -> None:
    out = swing_picks(1035.0, 20.0, _lv(990.0, 1080.0), [_snap(dt.date(2027, 1, 25), 1035.0)], at=AT)
    assert out["bias"] == "WAIT"
    fav = out["favourable"]
    assert set(fav) == {"CE", "PE"}
    assert fav["CE"]["delta"] > 0 > fav["PE"]["delta"]
    assert fav["CE"]["reason"]


def test_favourable_relaxes_when_no_put_passes() -> None:
    """LT after the 24-Dec close: the near puts are 12 % wide or too deep — a relaxed pass still names one."""
    from engine.opt.swing_picks import favourable

    snap = {"expiry": "2026-12-29", "strikes": [
        {"strike": 4200.0, "ce_bid": 22.25, "ce_ask": 23.55, "ce_ltp": 22.9, "ce_delta": 0.57, "ce_gamma": 0.008,
         "ce_theta": -1.95, "ce_iv": 10.08, "ce_oi": 860475, "ce_vol": 635600,
         "pe_bid": 16.0, "pe_ask": 16.95, "pe_ltp": 16.6, "pe_delta": -0.43, "pe_gamma": 0.008, "pe_theta": -1.95,
         "pe_iv": 10.08, "pe_oi": 391300, "pe_vol": 1493800},
        {"strike": 4250.0, "ce_bid": 7.7, "ce_ask": 8.05, "ce_ltp": 7.9, "ce_delta": 0.24, "ce_gamma": 0.006,
         "ce_theta": -1.78, "ce_iv": 11.72, "ce_oi": 240450, "ce_vol": 1322650,
         "pe_bid": 46.1, "pe_ask": 52.0, "pe_ltp": 51.5, "pe_delta": -0.76, "pe_gamma": 0.006, "pe_theta": -1.78,
         "pe_iv": 11.72, "pe_oi": 113750, "pe_vol": 557550},
    ]}  # fmt: skip
    at = dt.datetime(2026, 12, 25, 13, 0, tzinfo=IST)
    fav = favourable([snap], 4220.0, at)
    assert fav["CE"]["strike"] == 4200.0
    assert fav["CE"]["relaxed"] is False
    assert fav["PE"]["relaxed"] is True
    assert fav["PE"]["reason"].startswith("relaxed filters")
