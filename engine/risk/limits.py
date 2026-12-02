"""Loss limits, room, giveback, drawdown and performance multipliers, consecutive losses, scalping
drift, the monthly goal, blackout and exposure caps (Risk §5, §6, §7.1–§7.4, §7.8).

Pure functions over explicit state. A missing input never defaults to permissive: it makes the limit
unevaluable, and an unevaluable limit blocks new risk (§7.8 "No synthetic data").
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# §7.1 defaults. An override ABOVE these needs RISK_OVERRIDE_ACK (raising a loss limit is the one setting
# change that can quietly undo everything else). Spec values, not tunables — config holds the in-force ones.
LOSS_PCT_DEFAULTS = {"daily": 0.04, "weekly": 0.08, "monthly": 0.12}

# §7.3 tiers: (upper bound of drawdown, multiplier); ≥ MAX_TOLERABLE_DD → 0 and hard halt
DD_TIERS = ((0.05, 1.0), (0.10, 0.75), (0.15, 0.50), (0.20, 0.25))

# §6.4 goal ladder: (progress lower bound, multiplier). NO ROW ABOVE 1.0 — structurally fixed (§11)
GOAL_LADDER = ((0.80, 0.50), (0.60, 0.75))
GOAL_CEILING = 1.0
WEEK_FLAT_R = 0.3  # §5.2 "Week flat (within ±0.3R)"


@dataclass(frozen=True)
class LossLimits:
    daily: float
    weekly: float
    monthly: float
    pcts: Mapping[str, float]
    flags: tuple[str, ...]


def loss_pcts(cfg_risk: Any) -> tuple[dict[str, float], list[str]]:
    """The in-force percentages: config value, but never above the spec default without the ACK."""
    out: dict[str, float] = {}
    flags: list[str] = []
    ack = bool(cfg_risk.RISK_OVERRIDE_ACK)
    for k, key in (("daily", "DAILY_LOSS_PCT"), ("weekly", "WEEKLY_LOSS_PCT"), ("monthly", "MONTHLY_LOSS_PCT")):
        v = getattr(cfg_risk, key)
        v = LOSS_PCT_DEFAULTS[k] if v is None else float(v)
        if v > LOSS_PCT_DEFAULTS[k] and not ack:
            flags.append(f"{key}_OVERRIDE_REJECTED")
            v = LOSS_PCT_DEFAULTS[k]
        elif v > LOSS_PCT_DEFAULTS[k]:
            flags.append(f"{key}_RAISED_WITH_ACK")
        out[k] = v
    return out, flags


def loss_limits(equity_sod: float, equity_sow: float, equity_som: float, cfg_risk: Any) -> LossLimits:
    """§7.1: derived from capital at the start of each period — never blank, never a reason to refuse."""
    p, flags = loss_pcts(cfg_risk)
    return LossLimits(equity_sod * p["daily"], equity_sow * p["weekly"], equity_som * p["monthly"], p,
                      tuple(flags))  # fmt: skip


@dataclass(frozen=True)
class LimitState:
    room_daily: float
    room_weekly: float
    room_monthly: float
    breaches: tuple[str, ...]  # DAILY_LOSS | WEEKLY_LOSS | MONTHLY_LOSS | MAX_DRAWDOWN
    drawdown_pct: float


def limit_state(equity_current: float, starts: Mapping[str, float], peak: float, lim: LossLimits,
                cfg_risk: Any) -> LimitState:  # fmt: skip
    """§7.1 / §7.2: loss so far INCLUDES open mark-to-market; room = limit − loss, floored at 0."""
    loss = {k: max(0.0, starts[k] - equity_current) for k in ("daily", "weekly", "monthly")}
    room = {"daily": lim.daily - loss["daily"], "weekly": lim.weekly - loss["weekly"],
            "monthly": lim.monthly - loss["monthly"]}  # fmt: skip
    br: list[str] = []
    if room["daily"] <= 0:
        br.append("DAILY_LOSS")
    if room["weekly"] <= 0:
        br.append("WEEKLY_LOSS")
    if room["monthly"] <= 0:
        br.append("MONTHLY_LOSS")
    dd = max(0.0, (peak - equity_current) / peak) if peak > 0 else 0.0
    if dd >= float(cfg_risk.MAX_TOLERABLE_DD):
        br.append("MAX_DRAWDOWN")
    return LimitState(max(0.0, room["daily"]), max(0.0, room["weekly"]), max(0.0, room["monthly"]), tuple(br), dd)


# --- §7.2.2 giveback -------------------------------------------------------------------------------


@dataclass
class Giveback:
    """Intraday giveback. ``peak`` is the session's best profit as a fraction of equity_start_of_day."""

    peak: float = 0.0
    armed: bool = False

    def update(self, profit_pct: float, cfg_risk: Any) -> bool:
        """Feed the current session P&L fraction; True means GIVEBACK_HALT (soft, clears next session)."""
        if not bool(cfg_risk.GIVEBACK_ENABLED):
            return False
        self.peak = max(self.peak, profit_pct)
        if self.peak >= float(cfg_risk.GIVEBACK_TRIGGER_PCT):
            self.armed = True
        return self.armed and profit_pct <= self.peak * (1.0 - float(cfg_risk.GIVEBACK_PCT)) + 1e-12


# --- §7.3 drawdown ---------------------------------------------------------------------------------


def _dd_tier(dd: float, max_dd: float) -> float:
    if dd >= max_dd:
        return 0.0
    for hi, m in DD_TIERS:
        if dd < hi:
            return m
    return 0.0


def drawdown_mult(dd: float, prev: float | None, cfg_risk: Any) -> float:
    """§7.3 with DD_RECOVERY_HYSTERESIS: falls immediately, rises only once the drawdown has narrowed past
    the tier boundary by the hysteresis (12% → 0.5; 9.5% stays 0.5; below 8% → 0.75)."""
    max_dd = float(cfg_risk.MAX_TOLERABLE_DD)
    raw = _dd_tier(dd, max_dd)
    if prev is None or raw <= prev:
        return raw
    return max(prev, _dd_tier(dd + float(cfg_risk.DD_RECOVERY_HYSTERESIS), max_dd))


# --- §7.4 consecutive losses, §7.2.3 drift ----------------------------------------------------------


def consecutive_losses(outcomes: Sequence[int]) -> int:
    """Trailing run of losses (0s) in trade order."""
    n = 0
    for o in reversed(outcomes):
        if o:
            break
        n += 1
    return n


def consecutive_loss_state(outcomes: Sequence[int], cfg_risk: Any) -> str | None:
    n = consecutive_losses(outcomes)
    if n >= int(cfg_risk.CONSECUTIVE_LOSS_HALT):
        return "CONSECUTIVE_LOSS"
    if n >= int(cfg_risk.CONSECUTIVE_LOSS_WARN):
        return "CONSECUTIVE_LOSS_WARN"
    return None


def drift_escalation(drift_sessions: int, expectancy_r_window: float | None, cfg_risk: Any) -> str | None:
    """§7.2.3: drift alone is recorded; drift for DRIFT_PERSIST_SESSIONS with NEGATIVE expectancy over the
    same window is a CONSECUTIVE_LOSS-class soft halt."""
    if drift_sessions <= 0:
        return None
    if drift_sessions >= int(cfg_risk.DRIFT_PERSIST_SESSIONS) and expectancy_r_window is not None and \
            expectancy_r_window < 0:  # fmt: skip
        return "SCALPING_CHURN"
    return "SCALPING_DRIFT"


# --- §5 performance multiplier ----------------------------------------------------------------------


@dataclass(frozen=True)
class WeekResult:
    pnl_r: float
    closed: int
    breached_weekly_limit: bool


def performance_mult(  # noqa: PLR0917
    prev: float,
    week: WeekResult,
    prev_week_losing: bool,
    closed_total: int,
    dd: float,
    expectancy_r: float | None,
    hard_flag: bool,
    cfg_risk: Any,
) -> tuple[float, str]:
    """§5.2–§5.4. Up slowly (+10%), down fast (−30%); may rise only with MIN_SAMPLE closed, drawdown under
    DD_SCALE_UP_MAX, positive expectancy and no hard flag. Applied from the next session (§5.1)."""
    lo, hi = float(cfg_risk.PERF_MIN), float(cfg_risk.PERF_MAX)
    if week.breached_weekly_limit:
        return lo, "WEEKLY_LIMIT_BREACH_RESET"
    losing = week.pnl_r < -WEEK_FLAT_R
    if losing and prev_week_losing:
        return lo, "TWO_LOSING_WEEKS_RESET"
    if losing:
        return max(lo, prev * (1.0 - float(cfg_risk.STEP_DOWN))), "LOSING_WEEK_STEP_DOWN"
    if week.pnl_r <= WEEK_FLAT_R:
        return prev, "FLAT_WEEK"
    if week.closed < int(cfg_risk.MIN_WEEK_TRADES):
        return prev, "TOO_FEW_TRADES"
    gates = []
    if closed_total < int(cfg_risk.MIN_SAMPLE):
        gates.append("SAMPLE")
    if dd >= float(cfg_risk.DD_SCALE_UP_MAX):
        gates.append("DRAWDOWN")
    if expectancy_r is None or expectancy_r <= 0:
        gates.append("EXPECTANCY")
    if hard_flag:
        gates.append("HARD_FLAG")
    if gates:
        return prev, "SCALE_UP_GATED:" + ",".join(gates)
    return min(hi, prev * (1.0 + float(cfg_risk.STEP_UP))), "PROFITABLE_WEEK_STEP_UP"


# --- §6 goal --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Feasibility:
    classification: str  # ACHIEVABLE | STRETCH | INFEASIBLE | UNKNOWN
    required_return_pct: float
    expected_monthly_pct: float | None
    ratio: float | None
    capital_required_for_goal: float | None
    feasible_goal_at_current_capital: float | None
    message: str


def goal_feasibility(target: float, equity_som: float, expectancy_r: float | None, base_pct: float,
                     trades_per_month: float | None) -> Feasibility:  # fmt: skip
    """§6.2, run once at assignment. Publishes both remedies; changes NO multiplier."""
    req = target / equity_som
    if expectancy_r is None or trades_per_month is None or expectancy_r <= 0 or trades_per_month <= 0:
        return Feasibility("UNKNOWN", req, None, None, None, None,
                           f"₹{target:,.0f} needs {req:.1%}; no measured process yet to compare it with. "
                           "Trading normally — the goal will not change sizing.")  # fmt: skip
    exp = expectancy_r * base_pct * trades_per_month
    ratio = req / exp
    cls = "ACHIEVABLE" if ratio <= 1.0 else "STRETCH" if ratio <= 2.0 else "INFEASIBLE"
    cap_req = target / exp
    feas = equity_som * exp
    msg = (f"₹{target:,.0f} this month needs a {req:.1%} return. The measured process produces about {exp:.1%}. "
           f"At current capital a realistic target is about ₹{feas:,.0f}; ₹{target:,.0f} would need roughly "
           f"₹{cap_req:,.0f} of capital. Trading normally — the goal will not change sizing.")  # fmt: skip
    return Feasibility(cls, req, exp, ratio, cap_req, feas, msg)


@dataclass(frozen=True)
class GoalProgress:
    progress_pct: float
    time_elapsed_pct: float
    pace: float | None
    selectivity_bump: bool


def goal_progress(realised_month_pnl: float, target: float, days_elapsed: int, days_in_month: int,
                  cfg_risk: Any) -> GoalProgress:  # fmt: skip
    """§6.3 (REALISED only) and §6.5: pace < PACE_BEHIND → SELECTIVITY_BUMP, never size."""
    prog = realised_month_pnl / target if target > 0 else 0.0
    tep = days_elapsed / days_in_month if days_in_month > 0 else 0.0
    pace = prog / tep if tep > 0 else None
    return GoalProgress(prog, tep, pace, pace is not None and pace < float(cfg_risk.PACE_BEHIND))


def goal_mult(progress_pct: float, trading_days_left: int, cfg_risk: Any) -> float:
    """§6.4 + §6.6. One-directional, never above 1.0 — whatever the inputs (acceptance test 4 sweeps it)."""
    if progress_pct >= 1.0:
        m = float(cfg_risk.GOAL_ACHIEVED_MULT)
    else:
        m = GOAL_CEILING
        for lo, v in GOAL_LADDER:
            if progress_pct >= lo:
                m = v
                break
    if bool(cfg_risk.TAPER_ENABLED) and trading_days_left <= int(cfg_risk.TAPER_DAYS):
        m = min(m, float(cfg_risk.TAPER_MULT))
    return min(GOAL_CEILING, max(0.0, m)) if math.isfinite(m) else 0.0


# --- §7.8 blackout and exposure ---------------------------------------------------------------------


def blackout_check(now: dt.time, session_open: dt.time, session_end: dt.time, cfg: Any) -> str | None:
    """§7.8: first OPEN_BLACKOUT_MIN and last CLOSE_BLACKOUT_MIN minutes; HARD_FLAT_TIME above both."""
    d = dt.date(2000, 1, 1)
    o = (dt.datetime.combine(d, session_open) + dt.timedelta(minutes=float(cfg.risk.OPEN_BLACKOUT_MIN))).time()
    c = (dt.datetime.combine(d, session_end) - dt.timedelta(minutes=float(cfg.risk.CLOSE_BLACKOUT_MIN))).time()
    hard = cfg.exe.HARD_FLAT_TIME
    hard_t = hard if isinstance(hard, dt.time) else dt.time.fromisoformat(str(hard))
    if now >= hard_t:
        return "HARD_FLAT_TIME"
    if now < o:
        return "OPEN_BLACKOUT"
    if now >= c:
        return "CLOSE_BLACKOUT"
    return None


def delta_caps(max_daily_loss: float, underlying: float | None, iv_atm: float | None,
               session_minutes: float | None, hold_min: float = 40.0) -> float | None:  # fmt: skip
    """MAX_NET_DELTA_UNITS = MAX_DAILY_LOSS / σ_pts(hold), σ_pts = S × IV × √(hold / (SESSION_MINUTES × 252))
    (config note, Execution §6.2C.3). Gross cap equals net under OPPOSITE_SIDE_POLICY = BLOCK. None when any
    input is missing — the caller blocks new entries."""
    if underlying is None or iv_atm is None or not session_minutes or iv_atm <= 0:
        return None
    sigma = underlying * iv_atm * math.sqrt(hold_min / (session_minutes * 252.0))
    return max_daily_loss / sigma if sigma > 0 else None


def exposure(positions: Sequence[Mapping[str, Any]], lot_size: int) -> tuple[float, float] | None:
    """(net, gross) delta units; None if any position lacks a delta (unevaluable → blocks)."""
    net = gross = 0.0
    for p in positions:
        d = p.get("delta")
        if d is None:
            return None
        side = 1.0 if p["type"] == "CE" else -1.0
        u = float(p["lots"]) * lot_size * abs(float(d))
        net += side * u
        gross += u
    return net, gross
