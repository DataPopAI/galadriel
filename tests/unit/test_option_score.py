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


def test_fast_rank_picks_the_liquid_in_the_money_put_not_the_cheap_one() -> None:
    """LT, 24 Dec 2026 open (spot 4254.8, 29-Dec expiry, IV ~19 %): the 4300 PE (+78 % by the close) must rank
    first, not the cheap 4200 / 4250 PE (owner 2026-12-25 12:52); volumes are the day's."""
    spot, t, iv = 4254.8, 5 / 365, 0.19
    vols = {("PE", 4150): 485275, ("PE", 4200): 1492575, ("PE", 4250): 556850, ("PE", 4300): 401975,
            ("PE", 4350): 24675, ("PE", 4400): 5075, ("CE", 4100): 40950, ("CE", 4150): 65450,
            ("CE", 4200): 634200, ("CE", 4250): 1317400, ("CE", 4300): 2462250, ("CE", 4350): 720475}  # fmt: skip
    rows: list[dict[str, object]] = []
    for (kind, k), v in vols.items():
        p = black76_price(kind, spot, k, t, iv)  # type: ignore[arg-type]
        g = black76_greeks(kind, spot, k, t, iv)  # type: ignore[arg-type]
        assert p is not None
        assert g is not None
        rows.append({"type": kind, "strike": float(k), "ltp": p, "bid": p * 0.995, "ask": p * 1.005,
                     "delta": g.delta, "gamma": g.gamma, "theta": g.theta / 365, "vega": g.vega, "iv": 19.0,
                     "oi": 2e5, "volume": v})  # fmt: skip
    move = spot * 0.19 / 252**0.5
    pe = score_options(rows, "PE", spot, move, 1.0, rank="fast")
    assert pe[0]["strike"] == 4300
    assert all(0.45 <= abs(x["delta"]) <= 0.85 for x in pe)
    assert "follows" in pe[0]["reason"]
    ce = score_options(rows, "CE", spot, move, 1.0, rank="fast")
    assert ce
    assert ce[0]["delta"] >= 0.45


def test_fast_rank_keeps_stock_option_spreads_of_a_few_percent() -> None:
    """LT's closing quotes on 24 Dec were 5–7 % wide: such contracts are ranked (marked down), not dropped."""
    row = {"type": "CE", "strike": 4200.0, "bid": 22.25, "ask": 23.55, "delta": 0.57, "gamma": 0.004,
           "theta": -1.95, "iv": 10.08, "oi": 860475, "volume": 635600}  # fmt: skip
    out = score_options([row], "CE", 4220.0, 27.0, 1.0, rank="fast", atm=10.08)
    assert len(out) == 1
    assert out[0]["factors"]["spread"] < 0.9


def test_fast_rank_drops_idle_strikes_and_rewards_gamma_pace() -> None:
    """Owner 2026-12-30: strikes that move quickly (gamma, % move) with heavy volume — an in-band strike traded
    under 10 % of the side's top volume is not offered; each pick reports its gamma share and convexity."""
    base = {"type": "PE", "iv": 19.0, "oi": 2e5, "theta": -2.0}
    rows = [
        {**base, "strike": 4250.0, "bid": 35.4, "ask": 35.6, "delta": -0.48, "gamma": 0.0042, "volume": 556850},
        {**base, "strike": 4350.0, "bid": 103.5, "ask": 103.8, "delta": -0.84, "gamma": 0.0026, "volume": 24675},
        {**base, "strike": 4200.0, "bid": 16.3, "ask": 16.4, "delta": -0.28, "gamma": 0.0035, "volume": 1492575},
    ]
    out = score_options(rows, "PE", 4254.8, 51.0, 1.0, rank="fast")
    assert [x["strike"] for x in out] == [4250.0]  # 4350: idle; 4200: outside the delta band
    assert out[0]["factors"]["pace"] == 1.0
    assert out[0]["gex_share"] is not None
    assert "gamma adds" in out[0]["reason"]
    assert score_options(rows, "PE", 4254.8, 51.0, 1.0, rank="fast", min_vol_frac=0.0)[1]["strike"] == 4350.0
