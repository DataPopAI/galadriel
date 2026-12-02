"""Strike selection, greeks verification, expiry selection and affordability (Options §6, §7.A, §8.A).

The delta band is the owner's anti-far-OTM rule and nothing moves it: below 0.35 is never selected,
under any gate combination, for any signal or any capital (§6.2, §8.A.5, test 3). The score has six
terms and spread lives **only** in ``w6`` (§6.5, §7.A.1). An IV-rich strike (``z̄_ε ≥ 2``) is rejected
when another strike in the band passes (§4.12.5). Tie-break toward intrinsic: lower strike for CE,
higher for PE.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from engine.core import assert_weights, black76_greeks, clamp, norm_by_max
from engine.opt.chain import Leg

__all__ = [
    "Scored",
    "StrikeParams",
    "affordable",
    "delta_band",
    "delta_fit",
    "expiry_select",
    "greeks_verify",
    "score_strikes",
]


@dataclass(frozen=True, slots=True)
class StrikeParams:
    delta_min: float
    target_low: float
    target_high: float
    delta_max: float
    max_theta_frac: float
    max_rmr: float
    min_score: float
    spread_hard_max: float
    iv_rich_z: float
    weights: Mapping[str, float]


def delta_band(d: float | None, p: StrikeParams) -> str:
    if d is None:
        return "UNKNOWN"
    a = abs(d)
    if a > p.delta_max:
        return "EXCLUDED_DEEP_ITM"
    if a < p.delta_min:
        return "EXCLUDED_FAR_OTM"
    if a < p.target_low:
        return "ACCEPTABLE"
    return "CORE" if a <= p.target_high else "UPPER"


def delta_fit(d: float, p: StrikeParams) -> float:
    """1.0 inside the core band, linearly to 0 at the band edges (0.35 and 0.75)."""
    a = abs(d)
    if p.target_low <= a <= p.target_high:
        return 1.0
    if p.delta_min <= a < p.target_low:
        return (a - p.delta_min) / (p.target_low - p.delta_min)
    if p.target_high < a <= p.delta_max:
        return (p.delta_max - a) / (p.delta_max - p.target_high)
    return 0.0


@dataclass(frozen=True, slots=True)
class Scored:
    leg: Leg
    delta: float
    mid: float
    spread_frac: float
    theta_frac: float
    breakeven: float
    required_move: float
    required_move_ratio: float
    score: float
    z_bar: float | None
    band: str
    greeks_source: str  # FEED | COMPUTED


def score_strikes(  # noqa: PLR0917
    legs: Sequence[Leg],
    kind: str,
    ref: float,
    em_hold: float | None,
    spread_med: Mapping[str, float | None],
    z_bar: Mapping[float, float],
    strong_momentum: bool,
    dte: int,
    p: StrikeParams,
    greeks: Mapping[str, tuple[float, float, float]] | None = None,
) -> tuple[list[Scored], list[dict[str, object]]]:
    """Every surviving strike of ``kind`` scored, best first; rejections carry their reason.

    ``greeks`` overrides the feed's (delta, gamma, theta/day) per symbol where §6.6 preferred the computed set.
    """
    assert_weights(list(p.weights.values()), "STRIKE_SCORE_WEIGHTS")
    rejected: list[dict[str, object]] = []
    stage: list[tuple[Leg, float, float, float, float, float, float, str, str]] = []
    if em_hold is None:
        return [], [{"reason": "EM_UNAVAILABLE"}]  # the breakeven test cannot run: fail closed
    for x in legs:
        if x.kind != kind:
            continue
        src = "FEED"
        d, g, th = x.delta, x.gamma, x.theta
        if greeks and x.symbol in greeks:
            d, g, th = greeks[x.symbol]
            src = "COMPUTED"
        band = delta_band(d, p)
        mid, sp = x.mid, spread_med.get(x.symbol)
        reason = None
        if band in ("EXCLUDED_FAR_OTM", "EXCLUDED_DEEP_ITM", "UNKNOWN"):
            reason = band
        elif band == "ACCEPTABLE" and not (strong_momentum and dte >= 2):
            reason = "ACCEPTABLE_BAND_NEEDS_MOMENTUM_AND_DTE2"
        elif mid is None or sp is None or g is None or th is None:
            reason = "INPUTS_MISSING"
        if reason:
            rejected.append({"strike": x.strike, "reason": reason})
            continue
        assert d is not None
        assert mid is not None
        assert sp is not None
        assert g is not None
        assert th is not None
        theta_frac = abs(th) / mid
        if theta_frac > p.max_theta_frac:
            rejected.append({"strike": x.strike, "reason": f"THETA_{theta_frac:.3f}"})
            continue
        be = x.strike + mid if kind == "CE" else x.strike - mid
        req = abs(be - ref)
        rmr = req / em_hold if em_hold > 0 else float("inf")
        if rmr > p.max_rmr:
            rejected.append({"strike": x.strike, "reason": f"REQUIRED_MOVE_RATIO_{rmr:.2f}"})
            continue
        stage.append((x, d, g, th, mid, sp, theta_frac, band, src))
    if not stage:
        return [], rejected
    vols = [s[0].volume or 0.0 for s in stage]
    ois = [s[0].oi or 0.0 for s in stage]
    gams = [s[2] for s in stage]
    w = p.weights
    out: list[Scored] = []
    for x, d, g, _th, mid, sp, tf, band, src in stage:
        be = x.strike + mid if kind == "CE" else x.strike - mid
        req = abs(be - ref)
        rmr = req / em_hold
        liq = 0.5 * (norm_by_max(x.volume or 0.0, vols) or 0.0) + 0.5 * (norm_by_max(x.oi or 0.0, ois) or 0.0)
        score = (
            w["w1"] * delta_fit(d, p)
            + w["w2"] * (1 - (clamp(tf / p.max_theta_frac, 0, 1) or 0.0))
            + w["w3"] * liq
            + w["w4"] * (1 - (clamp(rmr, 0, 1) or 0.0))
            + w["w5"] * (norm_by_max(g, gams) or 0.0)
            + w["w6"] * (1 - (clamp(sp / p.spread_hard_max, 0, 1) or 0.0))
        )
        if score < p.min_score:
            rejected.append({"strike": x.strike, "reason": f"SCORE_{score:.3f}"})
            continue
        out.append(Scored(x, d, mid, sp, tf, be, req, rmr, score, z_bar.get(x.strike), band, src))
    # IV-rich strikes are avoided when an alternative passes (§4.12.5)
    plain = [s for s in out if s.z_bar is None or s.z_bar < p.iv_rich_z]
    if plain and len(plain) < len(out):
        rejected += [{"strike": s.leg.strike, "reason": "IV_RICH"} for s in out if s not in plain]
        out = plain
    out.sort(key=lambda s: (-round(s.score, 9), s.leg.strike if kind == "CE" else -s.leg.strike))
    return out, rejected


def affordable(
    scored: Sequence[Scored], lot: int, budget: float | None, p: StrikeParams
) -> tuple[Scored | None, dict[str, object] | None]:
    """§8.A.2: the HIGHEST delta that fits inside 0.45–0.65, else widen down to 0.35, never below.

    Returns (strike, None) or (None, {NO_AFFORDABLE_STRIKE, cheapest qualifying strike and its cost})."""
    if budget is None:
        return (scored[0] if scored else None), None
    core = sorted((s for s in scored if p.target_low <= abs(s.delta) <= p.target_high), key=lambda s: -abs(s.delta))
    wide = sorted((s for s in scored if p.delta_min <= abs(s.delta) < p.target_low), key=lambda s: -abs(s.delta))
    for s in [*core, *wide]:
        if s.mid * lot <= budget:
            return s, None
    cheapest = min(scored, key=lambda s: s.mid, default=None)
    return None, {
        "reason": "NO_AFFORDABLE_STRIKE",
        "cheapest_strike": None if cheapest is None else cheapest.leg.strike,
        "cheapest_cost_per_lot": None if cheapest is None else cheapest.mid * lot,
        "budget": budget,
    }


def greeks_verify(  # noqa: PLR0917
    leg: Leg, ref: float | None, t: float, r: float, tol: float, ref_branch: str
) -> tuple[tuple[float, float, float] | None, list[str], dict[str, object]]:
    """§6.6: recompute Black-76 from the per-expiry reference and the feed's IV; > tolerance → prefer ours.

    Returns (computed (delta, gamma, theta/day) or None, flags, report). theta per CALENDAR day (V8: the
    model's per-year θ / 365)."""
    if ref is None or leg.iv is None or t <= 0:
        return None, [], {"computed": None}
    g = black76_greeks(leg.kind, ref, leg.strike, t, leg.iv, r)  # type: ignore[arg-type]
    if g is None:
        return None, [], {"computed": None}
    comp = (g.delta, g.gamma, g.theta / 365.0)
    rep: dict[str, object] = {
        "feed_delta": leg.delta, "computed_delta": g.delta, "reference": ref_branch, "model": "BLACK76",
        "day_count": "calendar minutes / 525,600; theta per calendar day",
    }  # fmt: skip
    if leg.delta is None or abs(leg.delta - g.delta) > tol:
        return comp, ["GREEKS_DISAGREE"], rep
    return None, [], rep


def expiry_select(  # noqa: PLR0917
    expiries: Sequence[dt.date], today: dt.date, min_dte: int, now: dt.time, cutoff: dt.time, expiry_strategy: bool
) -> tuple[dt.date | None, list[str]]:
    """§6.7: the nearest expiry with ``DTE ≥ MIN_DTE``; DTE counts trading days loosely as calendar days
    to the expiry date. On an expiry day after the cutoff, today's series is refused (S4 is disabled)."""
    flags: list[str] = []
    for e in sorted(expiries):
        dte = (e - today).days
        if dte < 0:
            continue
        if dte == 0 and now >= cutoff and not expiry_strategy:
            flags.append("EXPIRY_CUTOFF")
            continue
        if dte >= min_dte:
            return e, flags
    return None, [*flags, "NO_ELIGIBLE_EXPIRY"]
