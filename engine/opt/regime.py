"""Trend qualification, the sideways block and gamma pinning (Options §5.7, §5.8).

Three-valued throughout (SYSTEM_ARCHITECTURE §3.B.3a): a null input is UNKNOWN, never TRUE or FALSE, so
the known conditions can still decide. Gate 4 is *two of three*; the sideways detector is *all four*
and a BLOCK — so it blocks unless the known conditions already settle it as not sideways. Gamma pinning
never blocks until the gamma convention is validated (§5.8); until then it is reported as advisory.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from engine.core import at_least_k_of, kleene_and, kleene_ge, kleene_gt, kleene_lt

__all__ = ["Sideways", "SidewaysCounter", "gamma_pinned", "sideways", "trend_qualify"]

Tri = bool | None


def trend_qualify(  # noqa: PLR0917
    adx: float | None,
    adx_min: float,
    range_now: float | None,
    atr_avg: float | None,
    expansion_mult: float,
    direction: str,
    cvd_slope: float | None,
    fi: float | None,
) -> tuple[Tri, dict[str, Tri]]:
    """§5.7 two of three: ADX ≥ ADX_MIN; range or ATR > ATR_EXPANSION_MULT × trailing ATR; Orderbook CVD slope
    and FI both agreeing with ``direction`` (UP | DOWN)."""
    a = kleene_ge(adx, adx_min)
    b = kleene_gt(range_now, None if atr_avg is None else expansion_mult * atr_avg)
    sgn = 1 if direction == "UP" else -1
    c = kleene_and(
        None if cvd_slope is None else (cvd_slope * sgn > 0),
        None if fi is None else (fi * sgn > 0),
    )
    return at_least_k_of([a, b, c], 2), {"adx": a, "range_expansion": b, "orderbook": c}


@dataclass(frozen=True, slots=True)
class Sideways:
    block: bool  # True unless the four conditions are known to be not all true
    state: Tri
    parts: dict[str, Tri]
    flag: str | None  # REGIME_SIDEWAYS


def sideways(  # noqa: PLR0917
    adx: float | None,
    adx_chop: float,
    closes_window: Sequence[float] | None,
    window_covered: bool,
    chop_range_pts: float,
    rv_short: float | None,
    rv_long: float | None,
    rv_ratio: float,
    vrp_pts: float | None,
    vrp_chop_max: float,
) -> Sideways:
    """§5.8 all four → block: ADX < ADX_CHOP; inside a CHOP_RANGE_PTS band for CHOP_DURATION_MIN; RV_short <
    RV_long × CHOP_RV_RATIO; VRP > VRP_CHOP_MAX. BLOCK semantics: UNKNOWN blocks (test 6)."""
    in_band = (
        None if not window_covered or not closes_window else (max(closes_window) - min(closes_window) <= chop_range_pts)
    )
    parts: dict[str, Tri] = {
        "adx": kleene_lt(adx, adx_chop),
        "band": in_band,
        "rv": kleene_lt(rv_short, None if rv_long is None else rv_long * rv_ratio),
        "vrp": kleene_gt(vrp_pts, vrp_chop_max),
    }
    st = kleene_and(*parts.values())
    block = st is not False
    return Sideways(block, st, parts, "REGIME_SIDEWAYS" if st is True else ("SIDEWAYS_UNKNOWN" if block else None))


@dataclass
class SidewaysCounter:
    """§5.8: count the entries the block prevented this session — trades avoided are the desk's output too."""

    blocked: int = 0

    def record(self, s: Sideways, would_enter: bool) -> None:
        if s.block and would_enter:
            self.blocked += 1


def gamma_pinned(  # noqa: PLR0917
    price: float | None,
    call_wall: float | None,
    put_wall: float | None,
    net_gex: float | None,
    positive_threshold: float | None,
    pin_room_pts: float,
    validated: bool,
) -> tuple[Tri, bool, str | None]:
    """(pinned, blocks, flag). Blocks only once the convention is validated; until then advisory (test 21)."""
    if price is None or call_wall is None or put_wall is None:
        return None, False, None
    between = put_wall < price < call_wall
    pos = kleene_gt(net_gex, positive_threshold)
    near = min(call_wall - price, price - put_wall) < pin_room_pts
    pinned = kleene_and(between, pos, near)
    if pinned is True:
        return True, validated, "REGIME_GAMMA_PINNED" if validated else "REGIME_GAMMA_PINNED_ADVISORY"
    return pinned, validated and pinned is None, None
