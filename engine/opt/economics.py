"""Per-lot economics, the cost model, the modeled-profitability check and the exit plan (Options §7.5, §9).

This desk never computes a lot count and never declines for want of capital (§0 rule 8): it reports
economics **per lot**, and the Risk Desk multiplies. The cost model nets every proposal (§9.5): flat
brokerage per order, STT on the sell premium, exchange and clearing charges, SEBI and IPFT fees, GST on
the brokerage and transaction fees, stamp duty on the buy, plus slippage of half the spread each side.
Brokerage is per *order*, so the per-lot figure is stated for a one-lot round trip — the most
expensive per lot, the conservative reading.

``ΔPremium = δ·ΔS + ½·γ·ΔS² − |θ|·Δt`` with ``ΔIV = 0`` — IV expansion in the fund's favour is hope, not
analysis (§7.5). The adverse case ``ΔS = 0`` for the hold is always reported (test 23).
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["CostSchedule", "Economics", "ExitPlan", "exit_plan", "modeled_premium_change", "per_lot", "round_trip_cost"]


@dataclass(frozen=True, slots=True)
class CostSchedule:
    brokerage_per_order: float
    stt_sell: float
    exch: float
    clearing: float
    sebi: float
    ipft: float
    gst: float
    stamp_buy: float


def round_trip_cost(entry_premium: float, exit_premium: float, units: int, spread: float, c: CostSchedule) -> float:
    """₹ for buying ``units`` at ``entry_premium`` and selling them at ``exit_premium`` in one order each,
    including half the bid-ask spread on each side."""
    buy, sell = entry_premium * units, exit_premium * units
    turnover = buy + sell
    brokerage = 2 * c.brokerage_per_order
    exch = turnover * c.exch
    clearing = turnover * c.clearing
    sebi = turnover * c.sebi
    ipft = turnover * c.ipft
    gst = c.gst * (brokerage + exch + clearing + sebi + ipft)
    stt = sell * c.stt_sell
    stamp = buy * c.stamp_buy
    slippage = spread * units  # half the spread on entry + half on exit
    return brokerage + exch + clearing + sebi + ipft + gst + stt + stamp + slippage


def modeled_premium_change(delta: float, gamma: float, theta_per_day: float, ds: float, dt_days: float) -> float:
    """§7.5 with ``ΔIV = 0``. ``delta`` signed for the leg; ``ds`` in the trade's favourable direction."""
    return abs(delta) * ds + 0.5 * gamma * ds * ds - abs(theta_per_day) * dt_days


@dataclass(frozen=True, slots=True)
class Economics:
    premium_mid: float
    premium_per_lot: float
    max_loss_per_lot: float  # the full premium: a long option's bounded downside, stated as a fact
    risk_per_lot: float  # loss when the premium backstop works
    round_trip_cost_per_lot: float
    modeled_gain_at_target_per_lot: float
    decay_cost_if_flat_per_lot: float  # the cost of nothing happening for the planned hold
    edge_multiple: float | None  # modeled gain ÷ round-trip cost
    lots_source: str = "RISK_DESK"


def per_lot(  # noqa: PLR0917
    mid: float,
    lot: int,
    spread_abs: float,
    delta: float,
    gamma: float,
    theta_per_day: float,
    target_pts: float,
    hold_days: float,
    premium_stop_pct: float,
    c: CostSchedule,
) -> Economics:
    gain = modeled_premium_change(delta, gamma, theta_per_day, target_pts, hold_days)
    decay = abs(theta_per_day) * hold_days
    cost = round_trip_cost(mid, max(mid + gain, 0.0), lot, spread_abs, c)
    gain_lot = gain * lot
    return Economics(
        mid, mid * lot, mid * lot, mid * lot * premium_stop_pct, cost, gain_lot, decay * lot,
        None if cost <= 0 else gain_lot / cost,
    )  # fmt: skip


@dataclass(frozen=True, slots=True)
class ExitPlan:
    entry_ref: float
    stop_underlying: float
    premium_stop: float
    target1: float
    rr: float | None
    time_stop_min: int
    hard_exit: str  # earlier of CLOSE_BLACKOUT and HARD_FLAT_TIME


def exit_plan(  # noqa: PLR0917
    direction: str, entry_ref: float, stop_underlying: float, mid: float, premium_stop_pct: float, target1_r: float,
    time_stop_min: int, hard_exit: str,
) -> ExitPlan:  # fmt: skip
    """Stop on the **underlying** (thesis invalidation); premium backstop; T1 at ``TARGET1_R`` × R (§9.3)."""
    r_pts = abs(entry_ref - stop_underlying)
    t1 = entry_ref + target1_r * r_pts if direction == "UP" else entry_ref - target1_r * r_pts
    rr = None if r_pts == 0 else abs(t1 - entry_ref) / r_pts
    return ExitPlan(entry_ref, stop_underlying, mid * (1 - premium_stop_pct), t1, rr, time_stop_min, hard_exit)
