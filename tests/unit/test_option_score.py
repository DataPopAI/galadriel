"""Choosing the CE and PE from the chain and greeks (engine/opt/option_score.py)."""

from __future__ import annotations

from engine.core.black76 import black76_greeks, black76_price
from engine.opt.option_score import atm_iv, positioning, score_options

T = 7 / 365


def _rows(spot: float = 1000.0, iv: float = 0.22, rich_strike: float | None = None) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for k in range(900, 1110, 10):
        for kind in ("CE", "PE"):
            v = iv * (1.6 if k == rich_strike else 1.0)
            p = black76_price(kind, spot, k, T, v)
            g = black76_greeks(kind, spot, k, T, v)
            assert p is not None
            assert g is not None
            out.append({"type": kind, "strike": float(k), "ltp": round(p, 2), "bid": round(p * 0.995, 2),
                        "ask": round(p * 1.005, 2), "delta": g.delta, "gamma": g.gamma, "theta": g.theta / 365,
                        "vega": g.vega, "iv": v * 100, "oi": 1e5, "volume": 1e4, "oi_change": 100,
                        "ltp_ch": 1.0})  # fmt: skip
    return out


def test_ranks_by_gain_per_rupee_inside_the_filters() -> None:
    rows = _rows()
    ce = score_options(rows, "CE", 1000.0, 15.0, 1.0)
    assert ce
    assert all(0.30 <= abs(x["delta"]) <= 0.70 for x in ce)
    assert ce == sorted(ce, key=lambda x: -x["score"])
    assert ce[0]["gain"] > 0 > ce[0]["loss"]
    assert "move" in ce[0]["reason"]
    pe = score_options(rows, "PE", 1000.0, 15.0, 1.0)
    assert pe
    assert all(x["delta"] < 0 for x in pe)


def test_rich_iv_and_wide_spread_are_marked_down() -> None:
    rows = _rows(rich_strike=1020)
    ce = score_options(rows, "CE", 1000.0, 15.0, 1.0)
    rich = next((x for x in ce if x["strike"] == 1020), None)
    assert rich is None or rich["factors"]["iv"] == 0.85
    wide = [dict(r, bid=float(r["ask"]) * 0.8) if r["strike"] == 1000 else r for r in rows]  # type: ignore[arg-type]
    assert all(x["strike"] != 1000 for x in score_options(wide, "CE", 1000.0, 15.0, 1.0))


def test_atm_iv_and_positioning() -> None:
    assert abs((atm_iv(_rows(), 1003.0) or 0) - 22.0) < 1e-6
    assert positioning(1.0, 5) == "LONG BUILDUP"
    assert positioning(-1.0, 5) == "SHORT BUILDUP"
    assert positioning(1.0, -5) == "SHORT COVERING"
    assert positioning(-1.0, -5) == "LONG UNWINDING"
