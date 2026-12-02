"""Position management and exits (Execution §8, §9).

Pure functions and small state machines. Scores: PHS (§8.1), momentum M (§8.2), reversal R with nine signals
(§8.3, §8.4A.2), DryUp with ten components (§8.4, §8.4A.1), Acceptance (§8.4A.3). Arming, baselines and
entry latches (§8.4B). The theta test (§8.5). Stops: placement from four floors capped by risk (§8.5B.2),
Black-76 translation every cycle (§8.5B.4), decision-modification budget (§8.5A.2), halving (§8.5A.6a–c),
tick rounding the safe way (§8.5A.8a). Scale-out at 2R and the runner trail (§8.6, §8.6A), the structural
trail (§8.8), live R:R (§9.2F), IV collapse (§9.2C), wide-spread patience (§9.2D), the exit priority with
context-conditioned thresholds (§9.2, §9.2G) and the scalping drift monitor (§8.7).

Nulls in exit evidence FAIL CLOSED: a missing measurement contributes no exit evidence (§6.9 rule 3). An exit
that cannot be evaluated while a position is at risk still closes (§9.3, EXIT_ON_BLIND).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.core.black76 import black76_price
from engine.core.stats import norm_ppf
from engine.exe.orders import round_tick

# weights are spec text, not tunables (§8.3/§8.4A.2, §8.4A.1, §8.4A.3)
R_WEIGHTS = {"r1": 0.35, "r2": 0.30, "r3": 0.30, "r4": 0.25, "r5": 0.20, "r6": 0.15, "r7": 0.25, "r8": 0.20,
             "r9": 0.15}  # fmt: skip
DRYUP_WEIGHTS = {"u1": 0.12, "u2": 0.12, "u3": 0.12, "u4": 0.06, "u5": 0.18, "u6": 0.15, "u7": 0.08, "u8": 0.07,
                 "u9": 0.06, "u10": 0.04}  # fmt: skip
ACCEPT_WEIGHTS = {"a1": 0.35, "a2": 0.25, "a3": 0.25, "a4": 0.15}


def clamp01(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def ratio_shortfall(now: float | None, ref: float | None) -> float | None:
    """``1 − clamp(now/ref, 0, 1)`` — the shape of every DryUp component; None when undefined."""
    if now is None or ref is None or ref == 0:
        return None
    return 1.0 - clamp01(abs(now) / abs(ref))


# --- §8.1–§8.4A scores ----------------------------------------------------------------------------


def momentum_m(d: int, cvd_slope: float | None, cvd_slope_ref: float | None, trade_rate: float | None,
               trade_rate_median: float | None) -> float | None:  # fmt: skip
    """§8.2: geometric mean of directional flow and flow volume, both against session references."""
    if None in (cvd_slope, cvd_slope_ref, trade_rate, trade_rate_median) or not cvd_slope_ref or not trade_rate_median:
        return None
    assert cvd_slope is not None
    assert trade_rate is not None
    m_flow = clamp01(d * cvd_slope / cvd_slope_ref)
    m_rate = clamp01(trade_rate / trade_rate_median)
    return math.sqrt(m_flow * m_rate)


def phs(ecs_now: float | None, m: float | None, r: float) -> float | None:
    """§8.1 ``PHS = ECS_now · M · (1 − R)``."""
    if ecs_now is None or m is None:
        return None
    return ecs_now * m * (1.0 - r)


def reversal_r(signals: Mapping[str, int | None]) -> tuple[float, int]:
    """§8.3 + §8.4A.2 → (R, number of firing signals). Null signals contribute nothing."""
    fired = [k for k, v in signals.items() if v and k in R_WEIGHTS]
    return clamp01(sum(R_WEIGHTS[k] for k in fired)), len(fired)


def weighted_renorm(values: Mapping[str, float | None], weights: Mapping[str, float]) -> float:
    """Weighted sum over the components that exist, survivors renormalised (§8.4A.1 'On nulls')."""
    live = {k: v for k, v in values.items() if v is not None and k in weights}
    tot = sum(weights[k] for k in live)
    if tot <= 0:
        return 0.0
    return sum(weights[k] * clamp01(float(v)) for k, v in live.items() if v is not None) / tot


def dryup(u: Mapping[str, float | None]) -> float:
    return weighted_renorm(u, DRYUP_WEIGHTS)


def acceptance(a: Mapping[str, float | None]) -> float:
    return weighted_renorm(a, ACCEPT_WEIGHTS)


# --- §8.4B arming, baselines, latches, persistence --------------------------------------------------


@dataclass
class Baseline:
    """§8.4B.2: the mean over BASELINE_WINDOW_SEC after entry; None until the window has filled."""

    entry_s: float
    window_s: float
    samples: list[float] = field(default_factory=list)

    def feed(self, t_s: float, v: float | None) -> None:
        if v is not None and t_s - self.entry_s <= self.window_s:
            self.samples.append(v)

    def value(self, now_s: float) -> float | None:
        if now_s - self.entry_s < self.window_s or not self.samples:
            return None
        return statistics.fmean(self.samples)


@dataclass
class Latch:
    """§8.4B.3: a component firing AT entry counts only after it has gone quiet and fired again."""

    latched: dict[str, bool] = field(default_factory=dict)

    def at_entry(self, firing: Mapping[str, bool]) -> None:
        self.latched = {k: v for k, v in firing.items() if v}

    def effective(self, k: str, firing: bool) -> bool:
        if self.latched.get(k):
            if not firing:
                self.latched[k] = False  # quiet: re-armed
            return False
        return firing


@dataclass
class Persist:
    """Sustained-condition tracker in seconds (or publishes, with unit 1 per call)."""

    since: float | None = None
    count: int = 0

    def update(self, on: bool, t: float) -> float:
        if not on:
            self.since, self.count = None, 0
            return 0.0
        if self.since is None:
            self.since = t
        self.count += 1
        return t - self.since


def exit_armed(completed_bars_since_entry: int, baselines_ready: bool, cfg_exe: Any) -> bool:
    """§8.4B.4: Tier 2 evaluated only after EXIT_ARM_BARS completed bars and established baselines."""
    return completed_bars_since_entry >= int(cfg_exe.EXIT_ARM_BARS) and baselines_ready


# --- §9.2G context-conditioned thresholds --------------------------------------------------------


def context_cell(at_level: bool, level_role: str | None, direction: str, auction_state: str | None) -> str:
    """§9.2G.2–3. A long at SUPPORT (short at resistance) uses the open-space threshold — a reversal signal
    there is usually the pullback §15 holds through. Unknown auction state reads as IMBALANCE (stricter)."""
    against_role = "SUPPORT" if direction == "CE" else "RESISTANCE"
    at = at_level and level_role != against_role
    imb = "BALANCE" if auction_state == "BALANCE" else "IMBALANCE"
    return f"{'AT_LEVEL' if at else 'OPEN_SPACE'}_{imb}"


def threshold(table: Mapping[str, Any], cell: str) -> tuple[float, int]:
    row = dict(table[cell])
    v = row.get("r_exit", row.get("threshold"))
    return float(v if v is not None else 1.0), int(row["signals"])


# --- §8.5 theta test ----------------------------------------------------------------------------


def theta_test(delta: float, gamma: float, v_raw: float, m: float | None, atr_per_min: float | None,  # noqa: PLR0917
               theta_per_min: float, cfg_exe: Any) -> tuple[float, bool]:  # fmt: skip
    """``dP/dt = δ·v + ½·γ·v² − θ_per_min`` with v discounted by M and capped at V_CAP_ATR_MULT × ATR/min
    (F4). Returns (dP/dt, capped). ``theta_per_min`` is positive premium lost per minute — on expiry day the
    caller passes the finite difference BS(T) − BS(T − 1 min) (G9)."""
    v = v_raw * (m if m is not None else 0.0)
    capped = False
    if atr_per_min is not None:
        cap = float(cfg_exe.V_CAP_ATR_MULT) * atr_per_min
        if abs(v) > cap:
            v, capped = math.copysign(cap, v), True
    return abs(delta) * v + 0.5 * gamma * v * v - abs(theta_per_min), capped


# --- §8.5B stops ------------------------------------------------------------------------------------


def z_noise(p_tolerance: float = 0.20) -> float:
    z = norm_ppf(p_tolerance / 2.0)
    return -z if z is not None else 1.282


def d_noise(spot: float, iv_atm: float, hold_min: float, session_minutes: float, z: float,  # noqa: PLR0917
            sigma_realized_expiry: float | None = None) -> float:  # fmt: skip
    """§8.5B.2 ``Z × S × iv / √252 × √(m / SESSION_MINUTES)``; on expiry day the max with realised (§8.5B.6)."""
    s_iv = spot * iv_atm / math.sqrt(252.0) * math.sqrt(max(hold_min, 0.0) / session_minutes)
    out = z * s_iv
    if sigma_realized_expiry is not None:
        out = max(out, z * sigma_realized_expiry)
    return out


@dataclass(frozen=True)
class StopPlan:
    lots: int
    d_required: float | None
    stop_underlying: float | None
    floors: Mapping[str, float | None]
    binding: str | None
    reason: str | None  # STOP_WIDER_THAN_BUDGET when no lot fits


def place_stop(direction: str, entry_underlying: float, floors: Mapping[str, float | None], lots: int,  # noqa: PLR0917
               risk_budget_per_lot: float, delta: float, lot_size: int) -> StopPlan:  # fmt: skip
    """§8.5B.2 ``d_required = max(d_structural, d_noise, d_liquidity, d_atr)``; the risk cap reduces LOTS,
    never the stop. ``risk_budget_per_lot`` here is the per-trade budget split over the approved lots, so
    fewer lots means more budget per lot. A floor is never shrunk to fit."""
    live = {k: v for k, v in floors.items() if v is not None}
    if not live:
        return StopPlan(0, None, None, floors, None, "STOP_FLOORS_UNAVAILABLE")
    binding = max(live, key=lambda k: float(live[k] or 0.0))
    d_req = float(live[binding] or 0.0)
    total = risk_budget_per_lot * lots
    n = lots
    while n >= 1:
        d_cap = (total / n) / (lot_size * abs(delta)) if delta else 0.0
        if d_req <= d_cap:
            stop = entry_underlying - d_req if direction == "CE" else entry_underlying + d_req
            return StopPlan(n, d_req, stop, floors, binding, None)
        n -= 1
    return StopPlan(0, d_req, None, floors, binding, "STOP_WIDER_THAN_BUDGET")


def stop_premium(  # noqa: PLR0917
    kind: str, stop_underlying: float, strike: float, iv: float, t_years: float, tick: float
) -> float | None:
    """§8.5B.4: full Black-76 at the stop level (never the linear δ approximation), floored to tick (§8.5A.8a)."""
    p = black76_price("CE" if kind == "CE" else "PE", stop_underlying, strike, t_years, iv)
    return None if p is None else round_tick(max(p, tick), tick, up=False)


def safe_round(px: float, tick: float, role: str) -> float:
    """§8.5A.8a: long stop → floor, long target → ceil, entry → nearest. Never toward the price."""
    up = {"stop": False, "target": True}.get(role)
    return round_tick(px, tick, up=up)


@dataclass
class ModBudget:
    """§8.5A.2 DECISION modifications only (translation reprices and runner moves have their own limits)."""

    used: int = 0
    last_s: float | None = None

    def allow(self, now_s: float, cfg_exe: Any) -> str | None:
        if self.used >= int(cfg_exe.MAX_MODS_PER_POSITION):
            return "MOD_BUDGET_EXHAUSTED"
        if self.last_s is not None and now_s - self.last_s < float(cfg_exe.MIN_MOD_INTERVAL_SEC):
            return "MOD_TOO_SOON"
        return None

    def spend(self, now_s: float) -> None:
        self.used += 1
        self.last_s = now_s


def needs_reprice(stop_px: float, live_order_px: float, last_reprice_s: float | None, now_s: float, tick: float,  # noqa: PLR0917
                  cfg_exe: Any) -> bool:  # fmt: skip
    """§8.5B.4 translation reprice: unlimited budget, rate-limited by REPRICE_MIN_INTERVAL_SEC (G3)."""
    if abs(stop_px - live_order_px) <= int(cfg_exe.REPRICE_THRESHOLD_TICKS) * tick + 1e-9:
        return False
    return last_reprice_s is None or now_s - last_reprice_s >= float(cfg_exe.REPRICE_MIN_INTERVAL_SEC)


def iv_regime(iv_now: float, iv_entry: float, cfg_exe: Any) -> str | None:
    """§8.5B.5 trigger 4 — only ever de-risks: WIDEN → shrink lots or exit (IV_EXPANSION_DERISK)."""
    if iv_now > iv_entry * float(cfg_exe.IV_WIDEN_TRIGGER):
        return "IV_EXPANSION_DERISK"
    if iv_now < iv_entry * float(cfg_exe.IV_TIGHTEN_TRIGGER):
        return "IV_TIGHTEN_ALLOWED"
    return None


def be_price(entry_premium: float, round_trip_cost_per_lot: float, lot_size: int, theta_per_min: float = 0.0,
             minutes_held: float = 0.0) -> float:  # fmt: skip
    """§8.5A.3–4: true breakeven rises with theta. Logged for the shadow arm; never placed (§8.5A.7 rule 4)."""
    return entry_premium + round_trip_cost_per_lot / lot_size + abs(theta_per_min) * minutes_held


@dataclass(frozen=True)
class Halve:
    allowed: bool
    new_stop: float | None
    reasons: tuple[str, ...]


def halve_stop(entry_premium: float, stop_premium_now: float, g_r: float, tcs: float | None,  # noqa: PLR0917
               confirmed_swing_beyond_entry: bool, q_curve: float | None, risk_premium: float,
               theta_per_min: float, delta: float, d_noise_pts: float, tick: float, cfg_exe: Any) -> Halve:  # fmt: skip
    """§8.5A.6a–c. ``new = entry − d/2``; five-condition gate; Q_HALVE_MAX null → condition 4 skipped with
    HALVE_UNGATED_Q (never a guessed q); never closer than the current noise floor; never crosses entry."""
    why: list[str] = []
    d = entry_premium - stop_premium_now
    if g_r < float(cfg_exe.HALVE_MIN_GAIN_R):
        why.append("GAIN_BELOW_1R")
    if tcs is None or tcs < float(cfg_exe.TCS_HOLD):
        why.append("TCS_BELOW_HOLD")
    if not confirmed_swing_beyond_entry:
        why.append("NO_CONFIRMED_SWING")
    qmax = cfg_exe.Q_HALVE_MAX
    flags = []
    if qmax is None:
        flags.append("HALVE_UNGATED_Q")
    elif q_curve is None or q_curve > float(qmax):
        why.append("Q_ABOVE_MAX")
    d_new = d / 2.0
    runway = (g_r * risk_premium + d_new) / abs(theta_per_min) if theta_per_min else math.inf
    if runway < float(cfg_exe.HALVE_MIN_RUNWAY_MIN):
        why.append("THETA_RUNWAY_SHORT")
    if delta and d_new / abs(delta) < d_noise_pts:
        why.append("HALVE_FLOOR_REACHED")
    if why or d <= 0:
        return Halve(False, None, tuple(why + flags))
    new = round_tick(entry_premium - d_new, tick, up=False)
    assert new < entry_premium, "a halved stop must never cross entry"
    return Halve(True, new, tuple(flags))


# --- §8.6 scale-out, §8.6A runner, §8.8 structural trail ------------------------------------------


def scale_out(g_r: float, lots: int, m: float | None, already: bool, cfg_exe: Any) -> tuple[str, int]:
    """§8.6: at SCALE_OUT_R, multi-lot closes SCALE_OUT_PCT (≥1 lot) and resyncs protection in the same
    action; a single lot closes in full only if M < M_SCALE, else runs under the runner trail."""
    if already or g_r < float(cfg_exe.SCALE_OUT_R):
        return "NONE", 0
    if lots >= 2:
        return "SCALE_OUT", max(1, math.floor(lots * float(cfg_exe.SCALE_OUT_PCT)))
    if m is None or m < float(cfg_exe.M_SCALE):
        return "EXIT_FULL", lots
    return "RUNNER", 0


def runner_k(g_r: float, cfg_exe: Any) -> float:
    if g_r >= 6.0:
        return float(cfg_exe.RUNNER_K_3)
    if g_r >= 4.0:
        return float(cfg_exe.RUNNER_K_2)
    return float(cfg_exe.RUNNER_K_1)


@dataclass
class Runner:
    """§8.6A on the UNDERLYING: peak of 1-minute closes − k(g) × ATR_5m; ratchets; one move per 5-min bar;
    a 1-minute close beyond the trail exits in full; the broker order sits a wick buffer beyond."""

    direction: str
    trail: float | None = None
    peak: float | None = None
    last_move_bar: int | None = None

    def on_close_1m(self, close: float) -> bool:
        """Returns True when this completed close is beyond the trail → exit the runner, urgent."""
        if self.peak is None or (close > self.peak if self.direction == "CE" else close < self.peak):
            self.peak = close
        if self.trail is None:
            return False
        return close < self.trail if self.direction == "CE" else close > self.trail

    def on_bar_5m(self, bar_idx: int, g_r: float, atr_5m: float | None, structural: float | None,  # noqa: PLR0917
                  current_stop: float, price: float, d_noise_pts: float, cfg_exe: Any) -> str | None:  # fmt: skip
        if self.last_move_bar == bar_idx or self.peak is None:
            return None
        sgn = 1.0 if self.direction == "CE" else -1.0
        cands = [current_stop]
        flag = None
        if atr_5m is None:
            flag = "RUNNER_ATR_UNAVAILABLE"
        else:
            cands.append(self.peak - sgn * runner_k(g_r, cfg_exe) * atr_5m)
        if structural is not None:
            cands.append(structural)
        if self.trail is not None:
            cands.append(self.trail)
        new = max(cands) if sgn > 0 else min(cands)
        if sgn * (price - new) < d_noise_pts:  # never inside the noise band: stay where it is
            return flag or "RUNNER_NOISE_FLOOR"
        if self.trail is None or sgn * (new - self.trail) > 0:
            self.trail = new
            self.last_move_bar = bar_idx
            return flag or "RUNNER_MOVED"
        return flag

    def broker_level(self, atr_5m: float, cfg_exe: Any) -> float | None:
        if self.trail is None:
            return None
        b = float(cfg_exe.RUNNER_WICK_BUFFER_ATR) * atr_5m
        return self.trail - b if self.direction == "CE" else self.trail + b


def structural_trail(direction: str, price: float, candidates: Sequence[float | None], current: float) -> float:
    """§8.8: nearest absorbed level / magnet / VWAP on the protective side; only ever tightens."""
    sgn = 1.0 if direction == "CE" else -1.0
    side = [c for c in candidates if c is not None and sgn * (price - c) > 0]
    if not side:
        return current
    best = max(side) if sgn > 0 else min(side)
    return max(current, best) if sgn > 0 else min(current, best)


# --- §9.2F, §9.2C, §9.2D ---------------------------------------------------------------------------


def rr_live(gain_at_target: float, round_trip_cost: float, loss_at_stop: float) -> float | None:
    """§9.2F from CURRENT delta, all per lot; denominator is the loss at the stop (see Risk §4.4 reading)."""
    den = loss_at_stop + round_trip_cost
    return None if den <= 0 else (gain_at_target - round_trip_cost) / den


def iv_collapse(iv_entry: float, iv_now: float, vega: float, delta_gain: float, cfg_exe: Any) -> bool:
    """§9.2C: iv down ≥ IV_COLLAPSE_PCT AND the vega loss exceeds the delta gain."""
    if iv_entry <= 0:
        return False
    drop = (iv_entry - iv_now) / iv_entry
    vega_loss = -vega * (iv_now - iv_entry) * 100.0  # vega per 1 vol point; iv in fraction
    return drop >= float(cfg_exe.IV_COLLAPSE_PCT) and vega_loss > delta_gain


def exit_patience(urgent: bool, spread_frac: float | None, cfg_exe: Any) -> tuple[float, str | None]:
    """§9.2 / §9.2D: urgent crosses now; patient works the mid 5 s, or 30 s when the spread is pathological."""
    if urgent:
        return 0.0, None
    if spread_frac is not None and spread_frac > float(cfg_exe.MAX_EXIT_SPREAD_FRAC):
        return float(cfg_exe.EXIT_PATIENCE_EXTENDED_SEC), "WIDE_SPREAD_EXIT"
    return float(cfg_exe.EXIT_PATIENCE_SEC), None


# --- §9.2 the priority order --------------------------------------------------------------------

PRIORITY = (
    "RISK_FORCED_FLAT", "STRUCTURAL_STOP", "PREMIUM_STOP", "SWEEP_AGAINST", "REVERSAL", "RR_DEGRADED", "THETA",
    "IV_COLLAPSE", "DRYUP", "ACCEPTANCE", "PHS", "TIME_STOP", "SCALE_OUT", "SESSION_CLOSE",
)  # fmt: skip
URGENT = frozenset({"RISK_FORCED_FLAT", "STRUCTURAL_STOP", "PREMIUM_STOP", "SWEEP_AGAINST", "SESSION_CLOSE"})
TIER2 = frozenset({"REVERSAL", "RR_DEGRADED", "THETA", "IV_COLLAPSE", "DRYUP", "ACCEPTANCE", "PHS"})


@dataclass(frozen=True)
class ExitDecision:
    trigger: str | None
    urgent: bool
    partial_lots: int  # >0 only for SCALE_OUT
    log: tuple[str, ...]


def exit_priority(fired: Mapping[str, bool | None], armed: bool, scale_lots: int = 0) -> ExitDecision:
    """Top down, first that fires (§9.2). Tier 2 only once armed (§8.4B), except SWEEP_AGAINST (§8.4B.6).
    If a Tier-1 input is unknown (None) the desk cannot evaluate its own protection → EXIT_ON_BLIND (§9.3)."""
    if any(fired.get(k) is None for k in ("STRUCTURAL_STOP", "PREMIUM_STOP")):
        return ExitDecision("EXIT_ON_BLIND", True, 0, ("EXIT_ON_BLIND",))
    for k in PRIORITY:
        if k in TIER2 and not armed:
            continue
        if fired.get(k):
            if k == "SCALE_OUT":
                return ExitDecision(k, False, scale_lots, ())
            return ExitDecision(k, k in URGENT, 0, ())
    return ExitDecision(None, False, 0, ())


def premium_stop_hit(entry_premium: float, mark: float, cfg_opt: Any) -> bool:
    """§9.2 #3: PREMIUM_STOP_PCT of premium lost."""
    return mark <= entry_premium * (1.0 - float(cfg_opt.PREMIUM_STOP_PCT))


# --- §8.7 drift --------------------------------------------------------------------------------------


def scalping_drift(holds_min: Sequence[float], realised_r: Sequence[float], cfg_exe: Any) -> dict[str, Any]:
    """Rolling median hold over DRIFT_WINDOW closed trades. A diagnostic, never a halt."""
    w = int(cfg_exe.DRIFT_WINDOW)
    h = list(holds_min)[-w:]
    if len(h) < w:
        return {"drift": False, "n": len(h)}
    med = statistics.median(h)
    floor = float(cfg_exe.MIN_TIME_STOP_MIN)
    return {
        "drift": med < float(cfg_exe.MIN_MEDIAN_HOLD_MIN),
        "median_hold_min": med,
        "share_inside_time_stop": sum(1 for x in h if x < floor) / len(h),
        "median_r": statistics.median(list(realised_r)[-w:]) if realised_r else None,
        "n": len(h),
    }
