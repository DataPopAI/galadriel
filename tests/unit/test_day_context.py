"""Day context (owner 2026-12-14): India VIX expected range, the 15-minute opening-range gate, the gamma regime."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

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


def test_gamma_regime_sign_and_strength_from_the_flip_distance() -> None:
    gr = gamma_regime(view([25000.0]), 200.0)
    assert gr["regime"] == "POSITIVE"
    assert gr["g"] == round(math.tanh(100.0 / 100.0), 3)  # (ref − flip) / (0.5 × R)
    assert "ASSUMED_CONVENTION" in gr["flags"]
    neg = {"net_gex": {"C": -3e9}, "flip_level": {"C": 25150.0}, "convention": "C", "validated": False, "flags": []}
    gn = gamma_regime(view([25000.0], gamma=neg), 200.0)
    assert gn["regime"] == "NEGATIVE"
    assert gn["g"] < -0.2
    near = {"net_gex": {"C": 1e9}, "flip_level": {"C": 24990.0}, "convention": "C", "validated": False, "flags": []}
    assert gamma_regime(view([25000.0], gamma=near), 200.0)["regime"] == "NEAR_FLIP"
    stale = {**neg, "flags": ["GEX_OI_STALE"]}
    assert gamma_regime(view([25000.0], gamma=stale), 200.0)["regime"] == "UNKNOWN"


def test_size_factor_penalises_gamma_mismatch_and_a_target_beyond_the_range() -> None:
    ctx = day_context(view([25000.0, 25010.0, 25020.0]), t(9, 20), None, 15.2)
    assert ctx["gamma"]["regime"] == "POSITIVE"
    brk = {"side": "CE", "archetype": "BREAKOUT", "management": {"t1_pts": 30.0}}
    rev = {"side": "CE", "archetype": "REVERSAL", "management": {"t1_pts": 30.0}}
    fb, fr = context_size_factor(brk, ctx, 25020.0), context_size_factor(rev, ctx, 25020.0)
    assert fb["gamma_fit"] < 1.0  # a breakout in positive gamma: dealers dampen the move
    assert fr["gamma_fit"] == 1.0  # a fade in positive gamma fits
    assert fb["gamma_fit"] >= 0.5
    far = {"side": "CE", "archetype": "REVERSAL", "management": {"t1_pts": 400.0}}
    ff = context_size_factor(far, ctx, 25020.0)
    assert ff["range_room"] < 1.0  # T1 lies beyond the expected range
    assert ff["range_room"] >= 0.5
    assert all(0.25 <= x["factor"] <= 1.0 for x in (fb, fr, ff))  # never above full size
