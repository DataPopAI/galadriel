"""Entry Conviction Score — the five families, supports, damping, ECS, regime multiplier, vetoes and
arbitration (Execution Desk §3, §4, §5; FUNCTION_CATALOG §5.3).

Every function is pure: inputs in, numbers out, no clock and no I/O. ``None`` is unknown and is never
replaced by a neutral value — a family with an unknown component is itself unknown (§4.5), and the
callers refuse rather than guess.

Evaluation order (§4.4B), load-bearing:
    1. F_i          five family scores, none referencing another           §3.1–3.5, §4.2A.3
    2. sup_i(d)     clamp(0.5 + 0.5·d·F_i, 0, 1)  — RAW, kept for every veto §4.2
    3. damp         Flow and Book toward 0.5 by CQ_JOINT                    §4.2B.1
    4. ECS(d)       Π sup^w, weights renormalised over survivors            §4.2, §4.5
    5. × MISSING_PENALTY^k                                                  §4.5
    6. × RM         rm_shape × rm_gamma, direction-neutral                  §4.2A
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

FAMILIES = ("flow", "book", "chain", "trend", "location")
CORE = ("flow", "book")  # §4.5: no substitute — missing either refuses
EPS = 1e-6
# §4.2B.3: share of each family driven by trade classification
CLASSIFICATION_SHARE = {"flow": 0.75, "book": 0.45, "chain": 0.0, "trend": 0.0, "location": 0.0}
# §4.2A.3: the inputs each family may read. A family referencing another family's score HALTs.
FAMILY_INPUTS: dict[str, frozenset[str]] = {
    "flow": frozenset({"cvd_slope", "flow_fi", "ofi_window", "divergence"}),
    "book": frozenset({"i5", "i10", "stacked", "absorption", "dist_buy_magnet", "dist_sell_magnet"}),
    "trend": frozenset({"price", "vwap", "vwap_z", "vwap_slope", "vwap_crosses"}),
    "location": frozenset({"va_position", "nearest_npoc_side"}),
    "chain": frozenset({"nwb", "dist_opposing_major"}),
}


class EcsIndependenceViolatedError(RuntimeError):
    """§4.2A.3 — ECS_INDEPENDENCE_VIOLATED: a family's definition reads another family."""


def assert_family_independence(inputs: Mapping[str, frozenset[str]] = FAMILY_INPUTS) -> None:
    for fam, fields in inputs.items():
        leak = fields & ({f"F_{o}" for o in FAMILIES} | set(FAMILIES))
        if leak:
            raise EcsIndependenceViolatedError(f"{fam} reads {sorted(leak)}")
        for other, ofields in inputs.items():
            if other != fam and fields & ofields:
                raise EcsIndependenceViolatedError(f"{fam} and {other} share {sorted(fields & ofields)}")


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _tanh_scaled(x: float | None, scale: float | None) -> float | None:
    if x is None or scale is None or scale <= 0:
        return None
    return math.tanh(x / scale)


def _sign_state(v: Any, pos: str, neg: str) -> float | None:
    """+1 / −1 / 0 from a published three-state field; None when the field is unknown."""
    if v is None:
        return None
    s = str(v).upper()
    return 1.0 if s == pos else -1.0 if s == neg else 0.0


# --- §3: the five family scores ----------------------------------------------------------------


def f_flow(x: Mapping[str, Any], cvd_slope_scale: float | None, ofi_scale: float | None) -> float | None:
    """§3.1 ``0.35·f1 + 0.30·f2 + 0.25·f3 + 0.10·f4``."""
    f1 = _tanh_scaled(x.get("cvd_slope"), cvd_slope_scale)
    fi = x.get("flow_fi")
    f2 = None if fi is None else clamp(float(fi), -1.0, 1.0)
    f3 = _tanh_scaled(x.get("ofi_window"), ofi_scale)
    f4 = _sign_state(x.get("divergence"), "BULLISH", "BEARISH")
    if f1 is None or f2 is None or f3 is None or f4 is None:
        return None
    return 0.35 * f1 + 0.30 * f2 + 0.25 * f3 + 0.10 * f4


def f_book(x: Mapping[str, Any]) -> float | None:
    """§3.2 ``0.25·b1 + 0.15·b2 + 0.25·b3 + 0.20·b4 + 0.15·b5``; b5 > 0 = more room above."""
    i5, i10 = x.get("i5"), x.get("i10")
    b3 = _sign_state(x.get("stacked"), "BUY", "SELL")
    b4 = _sign_state(x.get("absorption"), "ABSORBED_SELLING", "ABSORBED_BUYING")
    db, ds = x.get("dist_buy_magnet"), x.get("dist_sell_magnet")
    if i5 is None or i10 is None or b3 is None or b4 is None or db is None or ds is None or db + ds <= 0:
        return None
    b5 = (float(ds) - float(db)) / (float(ds) + float(db))
    return 0.25 * clamp(float(i5), -1, 1) + 0.15 * clamp(float(i10), -1, 1) + 0.25 * b3 + 0.20 * b4 + 0.15 * b5


def f_trend(
    x: Mapping[str, Any], vwap_slope_scale: float | None, cross_median: float | None, cross_scale: float | None
) -> float | None:
    """§3.3 ``0.45·t1 + 0.40·t2 + 0.15·t3``; t1 uses the LIVE vwap_z (§2.1)."""
    price, vwap, z = x.get("price"), x.get("vwap"), x.get("vwap_z")
    t2 = _tanh_scaled(x.get("vwap_slope"), vwap_slope_scale)
    crosses = x.get("vwap_crosses")
    if price is None or vwap is None or z is None or t2 is None or crosses is None:
        return None
    if cross_median is None or cross_scale is None or cross_scale <= 0:
        return None
    px, vw = float(price), float(vwap)
    sgn = (px > vw) - (px < vw)
    t1 = sgn * min(abs(float(z)) / 2.0, 1.0)
    t3 = -math.tanh((float(crosses) - cross_median) / cross_scale)
    return 0.45 * t1 + 0.40 * t2 + 0.15 * t3


def f_location(x: Mapping[str, Any]) -> float | None:
    """§3.4 ``clamp(l1 + l3, −1, 1)`` — no shape term (§4.2A)."""
    pos, npoc = x.get("va_position"), x.get("nearest_npoc_side")
    if pos is None:
        return None
    l1 = {"ABOVE_VA": 0.6, "INSIDE_VA": 0.0, "BELOW_VA": -0.6}.get(str(pos))
    if l1 is None:
        return None
    # l3: no naked POC in reach is a fact (0), not an unknown; an unknown list is None
    l3 = {"ABOVE": 0.3, "BELOW": -0.3, "NONE": 0.0}.get(str(npoc)) if npoc is not None else None
    if l3 is None:
        return None
    return clamp(l1 + l3, -1.0, 1.0)


def f_chain(x: Mapping[str, Any], min_room: float) -> float | None:
    """§3.5 ``0.5714·c1 + 0.4286·c3`` — no gamma term (§4.2A); c1 = NWB."""
    nwb, dist = x.get("nwb"), x.get("dist_opposing_major")
    if nwb is None or dist is None or min_room <= 0:
        return None
    c3 = clamp((float(dist) - min_room) / min_room, -1.0, 1.0)
    return 0.5714 * clamp(float(nwb), -1, 1) + 0.4286 * c3


# --- §4: supports, damping, ECS ----------------------------------------------------------------


def support(f: float | None, d: int) -> float | None:
    """§4.2 ``clamp(0.5 + 0.5·d·F, 0, 1)``."""
    return None if f is None else clamp(0.5 + 0.5 * d * f, 0.0, 1.0)


def cq_damp(sup: float | None, cq_joint: float | None) -> float | None:
    """§4.2B.1 shrink toward 0.5 by CQ_JOINT. Unknown CQ_JOINT → unknown support (never undamped)."""
    if sup is None or cq_joint is None:
        return None
    return 0.5 + (sup - 0.5) * clamp(cq_joint, 0.0, 1.0)


def shared_input_fraction(weights: Mapping[str, float]) -> float:
    """§4.2B.3 ``Σ w_i × classification share`` (≈ 0.34 at the defaults)."""
    return sum(weights[f] * CLASSIFICATION_SHARE[f] for f in FAMILIES)


def regime_multiplier(  # noqa: PLR0917 — spec-ordered pure inputs
    shape: str | None,
    shape_null_reason: str | None,
    gamma_regime: str | None,
    rm_shape: Mapping[str, float],
    rm_gamma: Mapping[str, float],
    rm_shape_unknown: float,
) -> float:
    """§4.2A ``rm_shape × rm_gamma`` — never depends on d. §4.2A.4: an immature profile
    (``PRIOR_PROFILE``) is a clock, not a fault → 1.0; any other null shape → RM_SHAPE_UNKNOWN."""
    if shape is None:
        rs = 1.0 if shape_null_reason == "PRIOR_PROFILE" else rm_shape_unknown
    else:
        rs = float(rm_shape.get(shape, rm_shape_unknown))
    g = gamma_regime or "UNVALIDATED"
    rg = float(rm_gamma.get(g, rm_gamma["UNVALIDATED"]))
    return rs * rg


@dataclass(frozen=True)
class EcsResult:
    d: int
    families: dict[str, float | None]
    raw_support: dict[str, float | None]
    damped_support: dict[str, float | None]
    missing: tuple[str, ...]
    ecs: float | None  # step 4 (renormalised geometric mean)
    ecs_final: float | None  # steps 5 and 6
    rm: float
    refused: str | None  # MISSING_CORE / TOO_MANY_MISSING / CQ_UNKNOWN
    veto: tuple[str, ...] = field(default_factory=tuple)  # families with RAW support < VETO_SUP


def ecs(  # noqa: PLR0917 — spec-ordered pure inputs
    families: Mapping[str, float | None],
    d: int,
    weights: Mapping[str, float],
    cq_joint: float | None,
    rm: float,
    missing_penalty: float,
    max_missing: int,
    veto_sup: float,
) -> EcsResult:
    """§4.4B steps 2–6 for one direction, plus the §4.4 veto on the RAW supports."""
    assert d in (1, -1)
    fams = {f: families.get(f) for f in FAMILIES}
    raw = {f: support(fams[f], d) for f in FAMILIES}
    damped = dict(raw)
    for f in CORE:
        damped[f] = cq_damp(raw[f], cq_joint) if raw[f] is not None else None
    missing = tuple(f for f in FAMILIES if fams[f] is None)
    veto = tuple(f for f in FAMILIES if raw[f] is not None and raw[f] < veto_sup)  # type: ignore[operator]
    refused = None
    if any(f in missing for f in CORE):
        refused = "MISSING_CORE"
    elif len(missing) >= max_missing:
        refused = "TOO_MANY_MISSING"
    elif cq_joint is None:
        refused = "CQ_UNKNOWN"
    if refused:
        return EcsResult(d, fams, raw, damped, missing, None, None, rm, refused, veto)
    live = [f for f in FAMILIES if f not in missing]
    wsum = sum(weights[f] for f in live)
    ln = 0.0
    for f in live:
        v = damped[f]
        assert v is not None
        ln += (weights[f] / wsum) * math.log(max(v, EPS))
    e = math.exp(ln)
    final = e * (missing_penalty ** len(missing)) * rm
    return EcsResult(d, fams, raw, damped, missing, e, final, rm, None, veto)


def direction_select(up: EcsResult, down: EcsResult, threshold: float) -> tuple[int | None, str | None]:
    """§4.4 ``argmax_d``, then assert the two directions cannot both clear."""
    if up.ecs_final is None and down.ecs_final is None:
        return None, up.refused or down.refused
    a = up.ecs_final if up.ecs_final is not None else -1.0
    b = down.ecs_final if down.ecs_final is not None else -1.0
    if a >= threshold and b >= threshold:
        raise AssertionError("both directions clear ECS_MIN_eff — supports are not complementary")
    return (1 if a >= b else -1), None


def ecs_min_eff(  # noqa: PLR0917 — spec-ordered pure inputs
    ecs_min: float,
    fill_quality_raise: float,
    context_early: bool,
    early_bump: float,
    selectivity_bump: float,
    ceiling: float,
) -> dict[str, Any]:
    """§4.4A — composed in one place, additive, capped; SELECTIVITY_SATURATED when the cap binds."""
    terms = {
        "ecs_min": ecs_min,
        "fill_quality_raise": fill_quality_raise,
        "context_early_bump": early_bump if context_early else 0.0,
        "selectivity_bump": selectivity_bump,
    }
    uncapped = sum(terms.values())
    return {
        **terms,
        "uncapped": uncapped,
        "value": min(uncapped, ceiling),
        "saturated": uncapped > ceiling,
        "flag": "SELECTIVITY_SATURATED" if uncapped > ceiling else None,
    }


def agreement(families: Mapping[str, float | None], d: int, agree_eps: float) -> float | None:
    """§4.6 share of non-null families with ``d·F > AGREE_EPS`` — reported, never scored."""
    live = [v for v in families.values() if v is not None]
    if not live:
        return None
    return sum(1 for v in live if d * v > agree_eps) / len(live)


def conflict_arbitration(
    families: Mapping[str, float | None], d: int, agree_eps: float, d_max: float, p_max: float
) -> dict[str, Any]:
    """§5.2 ``D = 1 − A`` vs D_MAX, ``P = stdev(d·F)`` vs P_MAX → DESK_CONFLICT; never drops a family."""
    a = agreement(families, d, agree_eps)
    live = [d * v for v in families.values() if v is not None]
    dis = None if a is None else 1.0 - a
    pol = statistics.pstdev(live) if len(live) >= 2 else None
    block = None
    if dis is None or pol is None:
        block = "DESK_CONFLICT_UNKNOWN"
    elif dis > d_max:
        block = "DESK_CONFLICT"
    elif pol > p_max:
        block = "DESK_CONFLICT_POLARISED"
    return {"agreement": a, "disagreement": dis, "polarisation": pol, "block": block}


def regime_gate(g: Mapping[str, Any], cfg_exe: Any, f_trend_value: float | None) -> list[str]:
    """§5.1 hard vetoes, evaluated BEFORE the ECS; unknown inputs block (three-valued logic).

    ``g`` keys: sideways, gamma_pinned, ivp, vrp, ivp_max, vrp_max, shape, state_source, auction_state,
    risk_halt, blackout, freshness. Returns every failing gate's name (empty = pass).
    """
    out: list[str] = []
    if g.get("sideways") is not False:
        out.append("SIDEWAYS" if g.get("sideways") else "SIDEWAYS_UNKNOWN")
    if g.get("gamma_pinned"):
        out.append("REGIME_GAMMA_PINNED")
    ivp, vrp = g.get("ivp"), g.get("vrp")
    if ivp is None or ivp > g["ivp_max"]:
        out.append("IVP_GATE" if ivp is not None else "IVP_UNAVAILABLE")
    if vrp is None or vrp > g["vrp_max"]:
        out.append("VRP_GATE" if vrp is not None else "VRP_UNAVAILABLE")
    # shape == D AND |F_trend| < TREND_MIN_IN_BALANCE; early session reads D as BALANCE
    if g.get("state_source") == "PRIOR_PROFILE":
        is_d: bool | None = None if g.get("auction_state") is None else g.get("auction_state") == "BALANCE"
    else:
        is_d = None if g.get("shape") is None else g.get("shape") == "D"
    weak: bool | None = None if f_trend_value is None else abs(f_trend_value) < float(cfg_exe.TREND_MIN_IN_BALANCE)
    if weak is False or is_d is False:
        pass  # a FALSE conjunct makes the conjunction FALSE whatever the other is
    elif is_d is None or weak is None:
        out.append("BALANCE_WEAK_TREND_UNKNOWN")
    else:
        out.append("BALANCE_WEAK_TREND")
    if g.get("risk_halt") is not False:
        out.append("RISK_HALT" if g.get("risk_halt") else "RISK_STATE_UNKNOWN")
    if g.get("blackout") is not False:
        out.append("BLACKOUT" if g.get("blackout") else "BLACKOUT_UNKNOWN")
    fr = g.get("freshness")
    if fr is None or fr < float(cfg_exe.F_MIN):
        out.append("STALE_INPUTS")
    return out


def p_win(ecs_final: float, ecs_min: float, cfg: Any, fitted: tuple[float, float, float] | None = None,
          regime_quality: float | None = None) -> tuple[float | None, str | None]:  # fmt: skip
    """§6.1 / Strategies §7.A.1 (F13, supersedes §6.1's optimistic prior): until ECS_CALIBRATED,
    ``P_WIN_PRIOR_FLOOR + (ECS − ECS_MIN) × P_WIN_PRIOR_SLOPE`` capped at P_WIN_CAP, flagged
    P_WIN_UNFITTED. Fitted: ``σ(a + b·ECS + c·regime_quality)``."""
    if bool(cfg.strat.ECS_CALIBRATED) and fitted is not None:
        if regime_quality is None:
            return None, "REGIME_QUALITY_UNKNOWN"
        a, b, c = fitted
        return 1.0 / (1.0 + math.exp(-(a + b * ecs_final + c * regime_quality))), None
    p = float(cfg.strat.P_WIN_PRIOR_FLOOR) + (ecs_final - ecs_min) * float(cfg.strat.P_WIN_PRIOR_SLOPE)
    return min(p, float(cfg.exe.P_WIN_CAP)), "P_WIN_UNFITTED"


def ev_r(p: float, entry: float, target: float, stop: float, round_trip_cost_per_lot: float,  # noqa: PLR0917 — spec-ordered pure inputs
         max_loss_per_lot: float) -> dict[str, float] | None:  # fmt: skip
    """§6.2 ``EV_R = P·RR − (1 − P) − cost_R``; RR from the proposal's premium levels."""
    risk = abs(entry - stop)
    if risk <= 0 or max_loss_per_lot <= 0:
        return None
    rr = abs(target - entry) / risk
    cost_r = round_trip_cost_per_lot / max_loss_per_lot
    return {"rr": rr, "cost_r": cost_r, "ev_r": p * rr - (1.0 - p) - cost_r}
