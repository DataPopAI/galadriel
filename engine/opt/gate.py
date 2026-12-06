"""The ten-gate trade gate, Risk Desk clearance and the proposal object (Options §7, §9.4, §10).

Gates run **in order** and stop at the first failure, reporting which gate failed and on what values
(§7). Each is declared ``@gate(on_null=REFUSE)`` and evaluated in three-valued logic: UNKNOWN refuses.
The default is ``NO_TRADE`` (§0 rule 2). Proposals carry no mode — paper or live is decided by the
Execution Desk's ``send_order()`` alone (§0 rule 3). On a Risk Desk decline the reason passes through
unchanged and no cheaper strike is substituted; on a timeout the outcome is ``RISK_DESK_UNAVAILABLE``,
never a self-sized trade (§9.4, test 9).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.core import kleene_and, kleene_ge, kleene_le, kleene_lt, kleene_not
from shared.gates import OnNull, gate

__all__ = [
    "GateResult",
    "clearance",
    "g1_data_quality",
    "g2_session_window",
    "g2b_hard_flat",
    "g3_not_sideways",
    "g4_trend",
    "g5_volatility",
    "g6_direction",
    "g7_level_room",
    "g7b_not_pinned",
    "g8_strike",
    "g9_modeled_profit",
    "no_trade_report",
    "proposal",
    "run_gates",
]

Tri = bool | None


@gate(on_null=OnNull.REFUSE)
def g1_data_quality(chain_age_sec: float | None, stale_sec: float, chain_ok: Tri, ob_present: Tri, ob_hard: Tri) -> Tri:
    return kleene_and(kleene_lt(chain_age_sec, stale_sec), chain_ok, ob_present, kleene_not(ob_hard))


@gate(on_null=OnNull.REFUSE)
def g2_session_window(
    min_since_open: float | None, open_blackout: float, min_to_close: float | None, close_blackout: float
) -> Tri:
    return kleene_and(kleene_ge(min_since_open, open_blackout), kleene_ge(min_to_close, close_blackout))


@gate(on_null=OnNull.REFUSE)
def g2b_hard_flat(now: dt.time | None, hard_flat: dt.time) -> Tri:
    """Owner rule: no entry at or after HARD_FLAT_TIME (15:15 IST)."""
    return None if now is None else now < hard_flat


@gate(on_null=OnNull.REFUSE)
def g3_not_sideways(sideways_block: Tri) -> Tri:
    return kleene_not(sideways_block)


@gate(on_null=OnNull.REFUSE)
def g4_trend(two_of_three: Tri) -> Tri:
    return two_of_three


@gate(on_null=OnNull.REFUSE)
def g5_volatility(ivp: float | None, ivp_max: float, crush: Tri, vrp_pts: float | None, vrp_max: float) -> Tri:
    """IVP ≤ max, no IV crush risk, VRP ≤ max. S5 (the one exception) is disabled, so this binds every trade."""
    return kleene_and(kleene_le(ivp, ivp_max), kleene_not(crush), kleene_le(vrp_pts, vrp_max))


@gate(on_null=OnNull.REFUSE)
def g6_direction(chain: str | None, trend: str | None, orderbook: str | None, d: str) -> Tri:
    """All three must agree on ``d`` — two of three is not enough here (test 15)."""
    return kleene_and(kleene_eq_s(chain, d), kleene_eq_s(trend, d), kleene_eq_s(orderbook, d))


def kleene_eq_s(a: str | None, b: str) -> Tri:
    return None if a is None else a == b


@gate(on_null=OnNull.REFUSE)
def g7_level_room(room_ok: Tri) -> Tri:
    return room_ok


@gate(on_null=OnNull.REFUSE)
def g7b_not_pinned(pin_blocks: Tri) -> Tri:
    return kleene_not(pin_blocks)


@gate(on_null=OnNull.REFUSE)
def g8_strike(available: Tri) -> Tri:
    return available


@gate(on_null=OnNull.REFUSE)
def g9_modeled_profit(gain_per_lot: float | None, cost_per_lot: float | None, mult: float) -> Tri:
    return kleene_ge(gain_per_lot, None if cost_per_lot is None else mult * cost_per_lot)


def level_room(
    zones: Sequence[Mapping[str, Any]],
    price: float,
    d: str,
    min_room: float,
    oi_rising: Callable[[Mapping[str, Any]], Tri],
) -> tuple[Tri, dict[str, Any]]:
    """Gate 7: the nearest opposing MAJOR zone in the intended direction is ≥ MIN_ROOM_PTS away and not
    HOLDING with rising OI. A wall whose writers are SQUEEZED does not count as a wall (§4.11.7)."""
    role = "RESISTANCE" if d == "UP" else "SUPPORT"
    opp = [
        z for z in zones
        if z["role"] == role and z["class"] == "MAJOR" and z.get("writer_state") != "WRITERS_SQUEEZED"
        and (z["zone_low"] > price if d == "UP" else z["zone_high"] < price)
    ]  # fmt: skip
    if not opp:
        return True, {"nearest_opposing": None}
    z = min(opp, key=lambda z: abs((z["zone_low"] if d == "UP" else z["zone_high"]) - price))
    dist = (z["zone_low"] - price) if d == "UP" else (price - z["zone_high"])
    holding_rising = kleene_and(z["state"] == "HOLDING", oi_rising(z))
    ok = kleene_and(dist >= min_room, kleene_not(holding_rising))
    return ok, {"nearest_opposing": [z["zone_low"], z["zone_high"]], "room_pts": dist, "state": z["state"]}


@dataclass(frozen=True, slots=True)
class GateResult:
    passed: bool
    gate_failed: str | None
    values: dict[str, Any]
    evaluated: tuple[str, ...]


def run_gates(steps: Sequence[tuple[str, Callable[[], tuple[Tri, dict[str, Any]]]]]) -> GateResult:
    """Evaluate in order; the first gate that is not TRUE (FALSE or UNKNOWN) stops the run."""
    seen: list[str] = []
    for name, thunk in steps:
        seen.append(name)
        res, vals = thunk()
        if res is not True:
            return GateResult(False, name, {**vals, "result": "UNKNOWN" if res is None else "FALSE"}, tuple(seen))
    return GateResult(True, None, {}, tuple(seen))


def clearance(response: Mapping[str, Any] | None) -> tuple[int | None, str | None, str | None]:
    """(approved_lots, gate_failed, reason). ``None`` response = no answer within RISK_DESK_TIMEOUT_MS."""
    if response is None:
        return None, "RISK_DESK_UNAVAILABLE", None
    lots = response.get("approved_lots")
    if not isinstance(lots, int) or lots <= 0:
        return 0, "RISK_DESK_DECLINED", response.get("reason")  # passed through unchanged
    return lots, None, None


WHAT_WOULD_CHANGE = {
    "1_DATA_QUALITY": "A fresh chain (< CHAIN_STALE_SEC) and a clean Orderbook snapshot.",
    "2_SESSION_WINDOW": "The window opens 20 minutes after the open and closes 20 minutes before the close.",
    "2b_HARD_FLAT": "Nothing: no entry at or after HARD_FLAT_TIME (15:15 IST).",
    "3_NOT_SIDEWAYS": "A break out of the band with volume, ADX rising past ADX_CHOP, or RV expanding.",
    "4_TREND": "Two of: ADX ≥ ADX_MIN, range expansion, Orderbook CVD and FI agreeing.",
    "5_VOLATILITY": "IV percentile back under the cap, no crush risk, VRP under +6 points.",
    "6_DIRECTION": "Chain positioning, the trend and Orderbook flow all pointing the same way.",
    "7_LEVEL_ROOM": "Price clearing the opposing wall, or the wall's writers starting to cover.",
    "7b_NOT_PINNED": "Price leaving the zone between the gamma walls.",
    "8_STRIKE": "A strike inside the delta band whose score clears MIN_STRIKE_SCORE.",
    "9_MODELED_PROFIT": "A target far enough (or a hold short enough) that modeled gain is 3× costs.",
}


def no_trade_report(r: GateResult, blocked_today: int) -> dict[str, Any]:
    """§10.5: the failing gate, its values, and one line on what would change it."""
    return {
        "action": "NO_TRADE",
        "gate_failed": r.gate_failed,
        "values": r.values,
        "would_change": WHAT_WOULD_CHANGE.get(r.gate_failed or "", ""),
        "blocked_today": blocked_today,
    }


@dataclass
class Proposal:
    action: str
    strategy: str
    instrument: dict[str, Any]
    pricing: dict[str, Any]
    greeks: dict[str, Any]
    economics: dict[str, Any]
    plan: dict[str, Any]
    model: dict[str, Any]
    regime: dict[str, Any]
    levels: dict[str, Any]
    confirmations: dict[str, Any]
    why: list[str]
    risks: list[str]
    confidence: float | None
    data_quality_flags: list[str] = field(default_factory=list)
    gate_failed: str | None = None
    proposal_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    ts: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def proposal(**kw: Any) -> Proposal:
    """A §10.2 proposal. It carries **no mode**: the Execution Desk decides paper or live per order."""
    if "mode" in kw:
        raise ValueError("a proposal carries no mode (Options §0 rule 3)")
    return Proposal(**kw)


def why_block(  # noqa: PLR0917
    kind: str, strike: float, delta: float, mid: float, breakeven: float, required_move: float, em_hold: float,
    theta_day: float, ivp: float | None, adx: float | None, nwb: float | None, broke: str | None,
) -> list[str]:  # fmt: skip
    """§10.3, templated from the numbers — four to six short lines a human reads in five seconds."""
    out = []
    if adx is not None:
        out.append(f"Trend strength: ADX {adx:.0f}.")
    if nwb is not None:
        side = (
            "put writing below, so support is building" if nwb > 0 else "call writing above, so resistance is building"
        )
        out.append(f"Option writers lean {'bullish' if nwb > 0 else 'bearish'} (NWB {nwb:+.2f}): {side}.")
    if broke:
        out.append(broke)
    out.append(
        f"Picked {strike:g} {kind}: delta {abs(delta):.2f}, about {abs(delta) * 100:.0f}% of every point Nifty moves."
    )
    out.append(
        f"Premium ₹{mid:.1f}. Breakeven {breakeven:,.0f}, {required_move:.0f} pts away against an expected move of "
        f"{em_hold:.0f} pts for the hold."
    )
    out.append(f"Decay costs about ₹{abs(theta_day):.1f} per day, {abs(theta_day) / mid:.1%} of the premium.")
    if ivp is not None:
        out.append(f"IV is at the {ivp:.0f}th percentile, so volatility is not overpriced.")
    return out[:6]


def risks_block(decay_flat_per_lot: float, stop_underlying: float, max_loss_per_lot: float, hold_min: int) -> list[str]:
    """§10.4 — always populated, never empty."""
    return [
        f"If Nifty stalls, the position loses about ₹{decay_flat_per_lot:,.0f} per lot to decay over {hold_min} min.",
        f"A move through {stop_underlying:,.0f} invalidates the setup; the stop is there.",
        f"Maximum loss per lot if wrong and held: the full ₹{max_loss_per_lot:,.0f} premium. Lots: the Risk Desk.",
    ]
