"""Day context (owner 2026-12-14): India VIX expected range, the 15-minute opening-range gate, the gamma regime."""

from __future__ import annotations

import datetime as dt
import random
from typing import Any

from engine.opt.gamma_regime import GammaCalibration, variance_ratio, wilson
from engine.plumbing.clock import IST
from engine.strat.day_context import context_size_factor, day_context, expected_range, gamma_regime, opening_gate

D = dt.date(2026, 12, 14)


def t(h: int, m: int) -> dt.datetime:
    return dt.datetime.combine(D, dt.time(h, m), tzinfo=IST)


def bars_from(closes: list[float], start: dt.datetime | None = None, first_open: float | None = None) -> list[dict]:
    start = start or t(9, 15)
    out, prev = [], first_open if first_open is not None else closes[0]
    for i, c in enumerate(closes):
        out.append({"t": (start + dt.timedelta(minutes=i)).isoformat(), "o": prev, "h": max(prev, c) + 1,
                    "l": min(prev, c) - 1, "c": c, "forming": False})  # fmt: skip
        prev = c
    return out


def view(closes: list[float], vix: float = 15.2, gamma: dict[str, Any] | None = None, ref: float = 25000.0) -> dict:
    g = gamma or {"net_gex": {"DEALER_LONG_CALLS_SHORT_PUTS": 5e9}, "flip_level": {"DEALER_LONG_CALLS_SHORT_PUTS":
                  24900.0}, "call_wall": 25200.0, "put_wall": 24800.0, "convention": "DEALER_LONG_CALLS_SHORT_PUTS",
                  "validated": False, "flags": ["UNVALIDATED_CONVENTION"]}  # fmt: skip
    return {"bars": bars_from(closes), "quotes": {"NSE:INDIAVIX-INDEX": {"ltp": vix}},
            "options": {"desk": {"gamma": g, "underlying_ref": ref}}}  # fmt: skip


def test_vix_divided_by_19_is_the_expected_daily_range() -> None:
    # owner's example: VIX / 19 = 0.8 % of 25,000 = 200 points of range for the day
    v = view([25000.0, 25010.0, 25005.0], vix=15.2)
    er = expected_range(v, t(9, 20), prev_close=24950.0, vix_open=None)
    assert er is not None
    assert er["pct"] == 0.8
    assert er["range_pts"] == 200.0
    assert er["gap_pts"] == 50.0
    assert er["up_to"] == round(er["low"] + 200.0, 1)
    assert er["down_to"] == round(er["high"] - 200.0, 1)
    assert er["consumed"] == round((er["high"] - er["low"]) / 200.0, 2)


def test_gamma_scales_the_effective_range() -> None:
    v = view([25000.0, 25010.0])
    pos = expected_range(v, t(9, 20), None, 15.2, g=1.0)
    neg = expected_range(v, t(9, 20), None, 15.2, g=-1.0)
    assert pos is not None
    assert neg is not None
    assert pos["range_eff_pts"] == 150.0  # dampening dealers: narrower expected travel
    assert neg["range_eff_pts"] == 250.0  # amplifying dealers: wider


def test_opening_gate_waits_for_a_5_minute_close_beyond_the_first_15_minutes() -> None:
    inside = [25000.0 + (i % 3) for i in range(15)] + [25001.0] * 10  # 09:15–09:40, never beyond
    g = opening_gate({"bars": bars_from(inside)}, t(9, 40))
    assert g["state"] == "INSIDE"
    assert not g["open"]
    assert opening_gate({"bars": bars_from(inside[:14])}, t(9, 29))["state"] == "FORMING"
    up = [25000.0 + (i % 3) for i in range(15)] + [25003.0, 25006.0, 25009.0, 25012.0, 25015.0]  # 09:30–09:35
    g = opening_gate({"bars": bars_from(up)}, t(9, 35))
    assert g["state"] == "BROKEN_UP"
    assert g["open"]
    # a wick through the high that CLOSES back inside does not open the gate
    wick = [25000.0 + (i % 3) for i in range(15)] + [25009.0, 25012.0, 25004.0, 25002.0, 25001.0]
    assert opening_gate({"bars": bars_from(wick)}, t(9, 35))["state"] == "INSIDE"


def test_missing_opening_bars_do_not_block_the_whole_day() -> None:
    late = bars_from([25000.0] * 20, start=t(10, 0))
    g = opening_gate({"bars": late}, t(10, 20))
    assert g["state"] == "NO_OPENING_RANGE_DATA"
    assert g["open"]


HIST = {"median": 1.0, "iqr": 0.4, "p33": 0.85, "p67": 1.15}


def zigzag(n: int, amp: float = 6.0) -> list[float]:
    """Mean-reverting closes (each move undone): VR well below 1."""
    return [25000.0 + (amp if i % 2 else -amp) + (i % 7) * 0.1 for i in range(n)]


def trend(n: int, phi: float = 0.6) -> list[float]:
    """Positively autocorrelated returns (moves extend): VR above 1."""
    rng = random.Random(7)
    out, r = [25000.0], 0.0
    for _ in range(n - 1):
        r = phi * r + rng.gauss(0.0, 2.0)
        out.append(out[-1] + r)
    return out


def cal(conventions: dict[str, Any] | None = None) -> GammaCalibration:
    c = GammaCalibration(None)
    c.d["vr"] = HIST
    c.d["conventions"] = conventions or {}
    return c


def test_variance_ratio_separates_mean_reversion_from_trend() -> None:
    vr_mr, ac_mr = variance_ratio(zigzag(60))
    vr_tr, _ = variance_ratio(trend(60))
    assert vr_mr is not None
    assert vr_tr is not None
    assert vr_mr < 0.5
    assert vr_tr > 1.0
    assert ac_mr is not None
    assert ac_mr < 0


def test_gamma_regime_is_measured_never_assumed() -> None:
    # no historical VR distribution and no scored convention: nothing measurable → UNKNOWN (no gamma effect anywhere)
    assert gamma_regime(view(zigzag(60)), 200.0)["regime"] == "UNKNOWN"
    # realised mean reversion → POSITIVE; realised trending → NEGATIVE (the chain's GEX has no evidence: weight 0)
    gp = gamma_regime(view(zigzag(60)), 200.0, cal())
    assert gp["regime"] == "POSITIVE"
    assert gp["basis_of_regime"] == "realised"
    assert all(not c["used"] for c in gp["conventions"])
    assert gp["call_wall"] is None  # walls need evidence for their convention
    gn = gamma_regime(view(trend(60)), 200.0, cal())
    assert gn["regime"] == "NEGATIVE"


def test_a_convention_counts_only_after_beating_chance() -> None:
    conv = "DEALER_LONG_CALLS_SHORT_PUTS"
    weak = cal({conv: {"n": 20, "hits": 18}})  # too few scored windows
    assert weak.weights()[conv]["weight"] == 0.0
    chance = cal({conv: {"n": 200, "hits": 104}})  # not better than chance
    assert chance.weights()[conv]["evidence"] == "NOT_BETTER_THAN_CHANCE"
    good = cal({conv: {"n": 120, "hits": 90}})
    w = good.weights()[conv]
    assert w["evidence"] == "BEATS_CHANCE"
    assert w["weight"] == 0.5
    lo, _ = wilson(90, 120)
    assert lo > 0.5
    # the evidenced chain reading (net GEX positive, price 100 pts above the flip) joins the realised reading
    flat = [25000.0] * 2 + zigzag(58, amp=0.0001)
    g = gamma_regime(view(flat), 200.0, good)
    assert g["basis_of_regime"] == "realised + positioning"
    assert g["call_wall"] == 25200.0
    inverse = cal({conv: {"n": 120, "hits": 30}})
    assert inverse.weights()[conv]["orientation"] == -1.0


def test_online_scoring_resolves_after_30_minutes() -> None:
    c = cal()
    t0 = t(10, 0)
    bars = bars_from(zigzag(120), start=t(9, 15))
    c.observe(t0, {"A": 5.0, "B": -5.0}, bars)
    assert len(c.d["pending"]) == 1
    c.observe(t0 + dt.timedelta(minutes=31), {"A": 5.0, "B": -5.0}, bars)
    st = c.d["conventions"]
    assert st["A"] == {"n": 1, "hits": 1}  # positive sign, realised mean reversion
    assert st["B"] == {"n": 1, "hits": 0}


def test_size_factor_penalises_gamma_mismatch_a_target_beyond_the_range_and_the_unbroken_opening_range() -> None:
    ctx = day_context(view(zigzag(60)), t(10, 15), None, 15.2, cal())
    assert ctx["gamma"]["regime"] == "POSITIVE"
    brk = {"side": "CE", "archetype": "BREAKOUT", "management": {"t1_pts": 30.0}}
    rev = {"side": "CE", "archetype": "REVERSAL", "management": {"t1_pts": 30.0}}
    fb, fr = context_size_factor(brk, ctx, 25000.0), context_size_factor(rev, ctx, 25000.0)
    assert fb["gamma_fit"] < 1.0  # a breakout in positive gamma: dealers dampen the move
    assert fr["gamma_fit"] == 1.0  # a fade in positive gamma fits
    assert fb["gamma_fit"] >= 0.5
    far = {"side": "CE", "archetype": "REVERSAL", "management": {"t1_pts": 400.0}}
    ff = context_size_factor(far, ctx, 25000.0)
    assert ff["range_room"] < 1.0  # T1 lies beyond the expected range
    assert ff["range_room"] >= 0.5
    assert all(0.1 <= x["factor"] <= 1.0 for x in (fb, fr, ff))  # never above full size
    # the opening range is soft: no 5-minute close beyond it yet → ×0.75, never a block
    assert ctx["opening_gate"]["state"] == "INSIDE"
    assert fr["opening_range"] == 0.75
    up = {**ctx, "opening_gate": {"state": "BROKEN_UP", "open": True}}
    assert context_size_factor(brk, up, 25000.0)["opening_range"] == 1.0
    pe = {"side": "PE", "archetype": "BREAKOUT", "management": {"t1_pts": 30.0}}
    assert context_size_factor(pe, up, 25000.0)["opening_range"] == 0.75
    assert context_size_factor({**rev, "side": "PE"}, up, 25000.0)["opening_range"] == 1.0  # fades not penalised


def test_breakout_evidence_needs_four_independent_lines_and_none_against() -> None:
    from engine.strat.day_context import breakout_evidence, inside_opening_range

    ms = {"day": {"direction": "BULLISH", "strength": "STRONG"}, "immediate": {"pressure": "BUYING"},
          "fusion": {"families": {"ORDER_FLOW": {"value": 0.4}, "OPTIONS": {"value": 0.3}}}}  # fmt: skip
    up = breakout_evidence("CE", ms, 0.5)
    assert up["strong"]
    assert up["agree"] == 5
    assert not breakout_evidence("PE", ms, 0.5)["strong"]
    weak = {**ms, "day": {"direction": "BULLISH", "strength": "MODERATE"}}  # a moderate trend is not strong evidence
    assert breakout_evidence("CE", weak, 0.0)["agree"] == 3
    assert not breakout_evidence("CE", weak, 0.0)["strong"]
    conflict = {**ms, "fusion": {"families": {"ORDER_FLOW": {"value": 0.4}, "OPTIONS": {"value": -0.3}}}}
    assert not breakout_evidence("CE", conflict, 0.5)["strong"]  # options against: never strong
    assert breakout_evidence("BOTH", ms, 0.5)["direction"] == "UP"  # a straddle: strong either way
    gate = {"state": "INSIDE", "or_high": 25010.0, "or_low": 24990.0}
    assert inside_opening_range(gate, 25000.0) is True
    assert inside_opening_range(gate, 25011.0) is False
    assert inside_opening_range({"state": "FORMING"}, None) is True
    assert inside_opening_range({"state": "NO_OPENING_RANGE_DATA"}, 25000.0) is None
