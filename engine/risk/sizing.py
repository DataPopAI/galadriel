"""Base risk, Kelly ceiling, the §4.2 sizing chain, conviction sizing and R:R validation
(Risk §1.3, §1.3A, §1.4, §4; FUNCTION_CATALOG §6).

Pure functions. Every result carries the arithmetic that produced it, because "zero is always a valid
answer" only holds if the zero can be read (§0 rule 3, §4.3). Nothing here reads the clock, the broker
or a global: identical inputs give identical outputs (§8.4).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.core.stats import lag1_autocorr

AUTOCORR_FIRST_TEST = 100  # §1.3A.1: at 100 completed trades, then every 50
AUTOCORR_TEST_STEP = 50


def base_risk_pct(max_dd: float, k: float) -> float:
    """§1.3: ``f = 1 − (1 − MAX_TOLERABLE_DD)^(1/k)``. 0.20 / 12 → 0.01842."""
    if not 0.0 < max_dd < 1.0 or k <= 0:
        raise ValueError(f"base_risk_pct needs 0 < DD < 1 and k > 0, got DD={max_dd}, k={k}")
    return float(1.0 - (1.0 - max_dd) ** (1.0 / k))


@dataclass(frozen=True)
class AutocorrResult:
    """§1.3A — what the loss-independence test said, and the base risk it leaves."""

    tested_on: int  # outcomes used (0 until the first 100-trade checkpoint)
    r_1: float | None
    k_eff: float
    base_risk_pct: float
    flags: tuple[str, ...]


def autocorr_checkpoint(n: int) -> int:
    """Outcomes the test runs on: 0 below 100, then 100, 150, 200 … (the last checkpoint reached)."""
    if n < AUTOCORR_FIRST_TEST:
        return 0
    return AUTOCORR_FIRST_TEST + AUTOCORR_TEST_STEP * ((n - AUTOCORR_FIRST_TEST) // AUTOCORR_TEST_STEP)


def loss_autocorr_adjust(outcomes: Sequence[int], cfg_risk: Any) -> AutocorrResult:
    """§1.3A.1–§1.3A.4. ``outcomes`` are 1 (win) / 0 (loss) in TRADE ORDER, PAPER + LIVE pooled
    (Execution §6.2B.7.1).

    * Before 100 trades: derived base × AUTOCORR_PRIOR_HAIRCUT (1.84% → 1.57%).
    * r₁ > AUTOCORR_TOLERANCE: k_eff = k(1+r₁)/(1−r₁), base falls automatically, LOSSES_CLUSTERED.
    * r₁ < −AUTOCORR_TOLERANCE: base would rise — applied only with RISK_OVERRIDE_ACK (§1.3A.3).
    """
    dd = float(cfg_risk.MAX_TOLERABLE_DD)
    k = float(cfg_risk.SURVIVE_STREAK)
    tol = float(cfg_risk.AUTOCORR_TOLERANCE)
    n = autocorr_checkpoint(len(outcomes))
    if n == 0:
        f = base_risk_pct(dd, k) * float(cfg_risk.AUTOCORR_PRIOR_HAIRCUT)
        return AutocorrResult(0, None, k, f, ("AUTOCORR_UNTESTED",))
    r1 = lag1_autocorr([float(x) for x in outcomes[:n]])
    flags: list[str] = []
    k_eff = k
    if r1 is not None and r1 > tol:
        k_eff = k * (1.0 + r1) / (1.0 - r1)
        flags.append("LOSSES_CLUSTERED")
    elif r1 is not None and r1 < -tol:
        if bool(cfg_risk.RISK_OVERRIDE_ACK):
            k_eff = k * (1.0 + r1) / (1.0 - r1)
            flags.append("ANTI_CLUSTERING_APPLIED_WITH_ACK")
        else:
            flags.append("ANTI_CLUSTERING_NOT_APPLIED")
    return AutocorrResult(n, r1, k_eff, base_risk_pct(dd, k_eff), tuple(flags))


def kelly_fraction(p: float, b: float) -> float:
    """§1.4: ``f* = (p·b − q) / b``; negative means the correct bet is zero."""
    if b <= 0:
        raise ValueError("payoff ratio b must be positive")
    return (p * b - (1.0 - p)) / b


@dataclass(frozen=True)
class BaseRisk:
    """§4.2 step 1 with every input visible (§14: the derivation is published, never a mystery)."""

    pct: float
    f_derived: float
    kelly_ceiling: float | None
    source: str  # DERIVED | KELLY | BOOTSTRAP | ZERO_NEGATIVE_EDGE
    autocorr: AutocorrResult
    flags: tuple[str, ...]

    def derivation(self, cfg_risk: Any) -> str:
        a = self.autocorr
        return (
            f"base_risk_pct = 1 − (1 − {float(cfg_risk.MAX_TOLERABLE_DD):g})^(1/{a.k_eff:.2f}) "
            f"= {self.f_derived:.4%}"
            + (f" (× haircut {float(cfg_risk.AUTOCORR_PRIOR_HAIRCUT):g}, autocorr untested)" if a.tested_on == 0 else
               f" (r₁ {a.r_1:.3f} on {a.tested_on} trades)" if a.r_1 is not None else "")
            + (f"; Kelly ceiling {self.kelly_ceiling:.4%}" if self.kelly_ceiling is not None else "")
            + f" → {self.pct:.4%} [{self.source}]"
        )  # fmt: skip


def base_risk(
    outcomes: Sequence[int], win_rate: float | None, payoff: float | None, closed: int, cfg_risk: Any
) -> BaseRisk:
    """§1.3 + §1.3A + §1.4 + §3.2: ``min(f_derived, KELLY_FRACTION × f*)``, BOOTSTRAP below MIN_SAMPLE,
    zero (NEGATIVE_EXPECTANCY) when the measured edge is negative at or above MIN_SAMPLE."""
    ac = loss_autocorr_adjust(outcomes, cfg_risk)
    f_derived = ac.base_risk_pct
    flags = list(ac.flags)
    if closed < int(cfg_risk.MIN_SAMPLE) or win_rate is None or payoff is None or payoff <= 0:
        flags.append("SAMPLE_INSUFFICIENT")
        return BaseRisk(min(float(cfg_risk.BOOTSTRAP_RISK_PCT), f_derived), f_derived, None, "BOOTSTRAP", ac,
                        tuple(flags))  # fmt: skip
    fk = kelly_fraction(win_rate, payoff)
    if fk <= 0:
        flags.append("NEGATIVE_EXPECTANCY")
        return BaseRisk(0.0, f_derived, 0.0, "ZERO_NEGATIVE_EDGE", ac, tuple(flags))
    ceiling = float(cfg_risk.KELLY_FRACTION) * fk
    if ceiling < f_derived:
        return BaseRisk(ceiling, f_derived, ceiling, "KELLY", ac, tuple(flags))
    return BaseRisk(f_derived, f_derived, ceiling, "DERIVED", ac, tuple(flags))


# --- §4.2A conviction ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Conviction:
    size_mult: float
    flags: tuple[str, ...]


def conviction_mult(ecs: float | None, ecs_min_eff: float, base_lots: int, cfg_risk: Any) -> Conviction:
    """§4.2A: ``clamp((ECS − ECS_MIN_eff)/span, SIZE_MULT_MIN, 1)``, inert unless ECS_CALIBRATED and
    base_lots ≥ CONVICTION_MIN_LOTS, and 1.0 when the span is degenerate (it can invert: §4.2A.3)."""
    if not bool(cfg_risk.ECS_CALIBRATED):
        return Conviction(1.0, ("CONVICTION_SIZING_INERT",))
    if base_lots < int(cfg_risk.CONVICTION_MIN_LOTS):
        return Conviction(1.0, ("CONVICTION_GRANULARITY_INERT",))
    span = float(cfg_risk.ECS_SIZE_FULL) - ecs_min_eff
    if span < float(cfg_risk.CONVICTION_MIN_SPAN):
        return Conviction(1.0, ("CONVICTION_SPAN_DEGENERATE",))
    if ecs is None:
        return Conviction(1.0, ("CONVICTION_ECS_MISSING",))
    m = min(1.0, max(float(cfg_risk.SIZE_MULT_MIN), (ecs - ecs_min_eff) / span))
    return Conviction(m, ())


# --- §4.4 R:R --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RrCheck:
    ok: bool
    rr_checked: float
    rr_net: float
    reason: str | None
    flags: tuple[str, ...]
    detail: str


def rr_validate(req: Any, cfg_risk: Any) -> RrCheck:
    """§4.4. Own R:R from the underlying geometry when the request carries it (``entry_underlying``,
    ``target_underlying``, ``stop_underlying``) — delta cancels in the linear approximation — else the
    submitted figure. Disagreement beyond RR_TOLERANCE → RR_DISAGREE flag, own figure used. Gate on the
    net figure ``(gain − cost)/(risk + cost)``; ``risk`` is the loss at the stop (``risk_per_lot``) —
    reading §4.4's "max_loss" as the full premium would reject every target under 1.5× the premium,
    which is not what §4.4's own 1.6-to-below-1.5 example describes."""
    flags: list[str] = []
    submitted = float(req["rr"])
    rr = submitted
    eu, tu, su = req.get("entry_underlying"), req.get("target_underlying"), req.get("stop_underlying")
    if eu is not None and tu is not None and su is not None and float(eu) != float(su):
        own = abs(float(tu) - float(eu)) / abs(float(eu) - float(su))
        if abs(own - submitted) > float(cfg_risk.RR_TOLERANCE):
            flags.append("RR_DISAGREE")
        rr = own
    risk = float(req["risk_per_lot"])
    cost = float(req.get("round_trip_cost_per_lot") or 0.0)
    gain = rr * risk
    rr_net = (gain - cost) / (risk + cost) if risk + cost > 0 else 0.0
    floor = float(cfg_risk.MIN_RR)
    detail = f"rr {rr:.3f} (submitted {submitted:.3f}), net of ₹{cost:,.2f} costs {rr_net:.3f}, minimum {floor:g}"
    if rr_net < floor:
        return RrCheck(False, rr, rr_net, "RR_BELOW_MINIMUM", tuple(flags), detail)
    return RrCheck(True, rr, rr_net, None, tuple(flags), detail)


# --- §4.2 the chain ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Multipliers:
    performance: float = 1.0
    goal: float = 1.0
    drawdown: float = 1.0
    resume: float = 1.0  # §7.7 step 4 (probation)


@dataclass(frozen=True)
class Room:
    daily: float
    weekly: float
    monthly: float
    drawdown: float = math.inf  # (MAX_TOLERABLE_DD − dd) × peak: §14 "no drawdown beyond MAX_TOLERABLE_DD"


@dataclass(frozen=True)
class SizeResult:
    lots: int
    reason: str  # APPROVED | CAPITAL_INSUFFICIENT | {DAILY,WEEKLY,MONTHLY}_LIMIT_REACHED | POSITION_LIMIT
    effective_risk_pct: float
    risk_budget: float
    binding: str
    base_lots: int
    size_mult: float
    max_loss_if_filled: float
    sizing_granularity: float | None
    flags: tuple[str, ...]
    message: str = ""
    steps: dict[str, float] = field(default_factory=dict)


def _inr(x: float) -> str:
    """Indian digit grouping: 300000 → 3,00,000."""
    neg = x < 0
    s = f"{abs(x):.0f}"
    head, tail = s[:-3], s[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    out = ",".join([*groups, tail]) if groups else tail
    return ("−₹" if neg else "₹") + out


def size_lots(  # noqa: PLR0917
    req: Any,
    base: BaseRisk,
    mult: Multipliers,
    room: Room,
    sizing_base: float,
    deployable_cash: float,
    open_lots: int,
    open_max_loss: float,
    correlated_open: int,
    ecs_min_eff: float,
    lot_size: int,
    cfg: Any,
) -> SizeResult:
    """§4.2 steps 1–8, §4.2A, §4.3, §7.2, §7.8 (correlated positions), in that order.

    ``max_loss_per_lot`` is the ENTIRE premium per lot (§4.2 step 6; §4.3.3 keeps full premium until
    the owner chooses otherwise). ``deployable_cash`` already excludes CASH_BUFFER_PCT (§2.2).
    MAX_ORDER_LOTS / MAX_POSITION_LOTS default to the cash constraint of §4.3.1 (``lots × LOT ×
    premium`` must be payable); explicit values in config override it downwards only."""
    if str(cfg.risk.SIZING_POLICY) == "AFFORD":
        return size_afford(req, mult, room, sizing_base, deployable_cash, open_lots, lot_size, cfg)
    r = cfg.risk
    flags: list[str] = []
    mlpl = float(req["max_loss_per_lot"])
    prem_cost = float(req["premium_per_lot"])
    if mlpl <= 0 or prem_cost <= 0:
        raise ValueError("max_loss_per_lot and premium_per_lot must be positive")
    eff = base.pct * mult.performance * mult.goal * mult.drawdown * mult.resume
    capped = min(eff, float(r.HARD_RISK_CAP_PCT))
    if capped < eff:
        flags.append("HARD_RISK_CAP")
    budget0 = sizing_base * capped
    caps = {"risk_budget": budget0, "daily_room": room.daily, "weekly_room": room.weekly,
            "monthly_room": room.monthly, "drawdown_room": room.drawdown}  # fmt: skip
    max_corr = int(cfg.exe.MAX_CORRELATED_POSITIONS)
    if correlated_open >= max_corr:
        # §7.8 / Execution §6.2C.3: the next position is an ADDITION to the open ones — one bet, many tickets
        caps["correlated_budget"] = max(0.0, budget0 - open_max_loss)
        flags.append("correlated_risk_warning")
    binding = min(caps, key=lambda k: caps[k])
    budget = max(0.0, caps[binding])
    raw = math.floor(budget / mlpl + 1e-9)
    cash_lots = math.floor(deployable_cash / prem_cost + 1e-9) if deployable_cash > 0 else 0
    order_cap = r.MAX_ORDER_LOTS if r.MAX_ORDER_LOTS is not None else cash_lots
    pos_cap = (r.MAX_POSITION_LOTS if r.MAX_POSITION_LOTS is not None else cash_lots + open_lots) - open_lots
    lots_caps = {"risk": raw, "cash": cash_lots, "max_order_lots": int(order_cap), "max_position_lots": int(pos_cap)}
    lot_binding = min(lots_caps, key=lambda k: lots_caps[k])
    base_lots = max(0, lots_caps[lot_binding])
    conv = conviction_mult(req.get("ecs"), ecs_min_eff, base_lots, r)
    flags.extend(conv.flags)
    lots = math.floor(base_lots * conv.size_mult + 1e-9)
    smin = float(r.SIZE_MULT_MIN)
    if lots == 0 and base_lots >= 1 and conv.size_mult > smin and mult.drawdown > smin:
        lots = 1  # §4.2A.4: floor only when BOTH multipliers exceed SIZE_MULT_MIN
    gran = mlpl / sizing_base if sizing_base > 0 else None  # §4.3.2: the lot step as a fraction of capital
    if gran is not None and gran > 0.01:
        flags.append("SIZING_GRANULARITY_COARSE")
    if mult.resume < 1.0:
        flags.append("RESUME_PROBATION")
    steps = {"base_risk_pct": base.pct, "effective_risk_pct": capped, "budget_before_caps": budget0,
             "risk_budget": budget, "lots_from_budget": float(raw), "base_lots": float(base_lots),
             "size_mult": conv.size_mult}  # fmt: skip
    if lots >= 1:
        return SizeResult(lots, "APPROVED", capped, budget, binding if lot_binding == "risk" else lot_binding,
                          base_lots, conv.size_mult, lots * mlpl, gran, tuple(flags), "", steps)  # fmt: skip
    # zero — name what bound it, with the arithmetic (§4.3)
    if lot_binding in {"max_position_lots", "max_order_lots"} and lots_caps[lot_binding] < raw:
        reason, msg = "POSITION_LIMIT", f"{lot_binding} leaves {lots_caps[lot_binding]} lots ({open_lots} open)"
    elif binding in {"daily_room", "weekly_room", "monthly_room", "drawdown_room"} and budget < budget0:
        reason = {"daily_room": "DAILY_LIMIT_REACHED", "weekly_room": "WEEKLY_LIMIT_REACHED",
                  "monthly_room": "MONTHLY_LIMIT_REACHED", "drawdown_room": "DRAWDOWN_HALT"}[binding]  # fmt: skip
        msg = f"{reason}: {_inr(budget)} of {binding.replace('_', ' ')} left, one lot can lose {_inr(mlpl)}"
    else:
        reason = "CAPITAL_INSUFFICIENT"
        prem = float(req.get("premium") or prem_cost / lot_size)
        what = "cash after the buffer" if lot_binding == "cash" else f"the per-trade budget of {_inr(budget)}"
        msg = (f"CAPITAL_INSUFFICIENT: one lot costs {_inr(prem_cost)} (premium ₹{prem:g} × {lot_size}), "
               f"exceeding {what} ({capped:.2%} of {_inr(sizing_base)}).")  # fmt: skip
    return SizeResult(0, reason, capped, budget, binding, base_lots, conv.size_mult, 0.0, gran, tuple(flags), msg,
                      steps)  # fmt: skip


def size_afford(  # noqa: PLR0917
    req: Any,
    mult: Multipliers,
    room: Room,
    sizing_base: float,
    deployable_cash: float,
    open_lots: int,
    lot_size: int,
    cfg: Any,
) -> SizeResult:
    """Owner sizing policy (2026-12-02 23:14), replacing the §4.2 fraction chain:

        lots = min( floor(0.9 × available / (premium_per_lot + round_trip_cost)),     what 90% of it buys
                    floor(min(MAX_TRADE_RISK_PCT × capital, daily/weekly/monthly/
                              drawdown room) / (risk_per_lot + round_trip_cost)),   loss at the stop ≤ 10%
                    position caps )

    10% of available capital is kept for the stop-loss (CASH_BUFFER_PCT 0.10): ₹20,000 → ₹18,000 → 1 lot
    at ₹9,750. Risk is the loss at the STOP (``risk_per_lot``), not
    the full premium. Performance / goal / drawdown multipliers do not scale it; the probation multiplier of
    the resume protocol (§7.7 step 4) still does, and every halt and limit still refuses."""
    r = cfg.risk
    flags = ["SIZING_POLICY_AFFORD"]
    prem_cost = float(req["premium_per_lot"])
    stop_risk = float(req["risk_per_lot"])
    cost = float(req.get("round_trip_cost_per_lot") or 0.0)
    if prem_cost <= 0 or stop_risk <= 0:
        raise ValueError("premium_per_lot and risk_per_lot must be positive")
    per_lot_cash = prem_cost + cost
    per_lot_risk = stop_risk + cost
    trade_cap = float(r.MAX_TRADE_RISK_PCT) * sizing_base
    caps = {"trade_risk_cap": trade_cap, "daily_room": room.daily, "weekly_room": room.weekly,
            "monthly_room": room.monthly, "drawdown_room": room.drawdown}  # fmt: skip
    binding = min(caps, key=lambda k: caps[k])
    budget = max(0.0, caps[binding])
    lot_caps = {
        "cash": math.floor(max(0.0, deployable_cash) / per_lot_cash + 1e-9),
        "risk": math.floor(budget / per_lot_risk + 1e-9),
    }
    if r.MAX_ORDER_LOTS is not None:
        lot_caps["max_order_lots"] = int(r.MAX_ORDER_LOTS)
    if r.MAX_POSITION_LOTS is not None:
        lot_caps["max_position_lots"] = int(r.MAX_POSITION_LOTS) - open_lots
    lot_binding = min(lot_caps, key=lambda k: lot_caps[k])
    base_lots = max(0, lot_caps[lot_binding])
    lots = math.floor(base_lots * mult.resume + 1e-9) if mult.resume < 1.0 else base_lots
    if mult.resume < 1.0:
        flags.append("RESUME_PROBATION")
    gran = per_lot_risk / sizing_base if sizing_base > 0 else None
    steps = {"capital": sizing_base, "available": deployable_cash, "cash_per_lot": per_lot_cash,
             "risk_per_lot_at_stop": per_lot_risk, "trade_risk_cap": trade_cap, "risk_budget": budget,
             "lots_affordable": float(lot_caps["cash"]), "lots_within_risk": float(lot_caps["risk"])}  # fmt: skip
    eff = lots * per_lot_risk / sizing_base if sizing_base > 0 else 0.0
    if lots >= 1:
        return SizeResult(lots, "APPROVED", eff, budget, lot_binding if lot_binding != "risk" else binding, base_lots,
                          1.0, lots * prem_cost, gran, tuple(flags), "", steps)  # fmt: skip
    if lot_binding == "cash":
        reason = "CAPITAL_INSUFFICIENT"
        msg = (f"CAPITAL_INSUFFICIENT: one lot costs {_inr(per_lot_cash)} (₹{prem_cost:,.0f} premium + "
               f"₹{cost:,.0f} costs), available {_inr(deployable_cash)}.")  # fmt: skip
    elif lot_binding in {"max_order_lots", "max_position_lots"}:
        reason, msg = "POSITION_LIMIT", f"{lot_binding} leaves {lot_caps[lot_binding]} lots ({open_lots} open)"
    elif binding == "trade_risk_cap":
        reason = "CAPITAL_INSUFFICIENT"
        msg = (f"CAPITAL_INSUFFICIENT: the stop loses {_inr(per_lot_risk)} per lot, above the per-trade cap "
               f"{_inr(trade_cap)} ({float(r.MAX_TRADE_RISK_PCT):.0%} of {_inr(sizing_base)}).")  # fmt: skip
    else:
        reason = {"daily_room": "DAILY_LIMIT_REACHED", "weekly_room": "WEEKLY_LIMIT_REACHED",
                  "monthly_room": "MONTHLY_LIMIT_REACHED", "drawdown_room": "DRAWDOWN_HALT"}[binding]  # fmt: skip
        msg = f"{reason}: {_inr(budget)} of {binding.replace('_', ' ')} left, the stop loses {_inr(per_lot_risk)} a lot"
    return SizeResult(0, reason, 0.0, budget, binding, base_lots, 1.0, 0.0, gran, tuple(flags), msg, steps)
