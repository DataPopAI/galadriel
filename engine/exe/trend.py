"""Trend continuation — not exiting a good trade at the first pullback (Execution §15).

TCS = Π cᵢ^wᵢ over structure (c1), slow flow (c2), effort asymmetry (c3), pullback depth LR (c4) and
trend maturity hazard (c5), each floored at 0.05. Degraded inputs raise the exit bar, never lower it
(§15.10). The theta-versus-wait test (§15.6) decides between holding, exit-and-re-arm, and exit flat.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.exe.swing import Swing

C_FLOOR = 0.05
NEUTRAL = 0.5


def trend_state(swings: Sequence[Swing]) -> str:
    """§15.2: UPTREND when the last two confirmed highs AND lows rise; DOWNTREND mirror; else UNDEFINED."""
    hs = [s.price for s in swings if s.kind == "HIGH"][-2:]
    ls = [s.price for s in swings if s.kind == "LOW"][-2:]
    if len(hs) < 2 or len(ls) < 2:
        return "UNDEFINED"
    if hs[1] > hs[0] and ls[1] > ls[0]:
        return "UPTREND"
    if hs[1] < hs[0] and ls[1] < ls[0]:
        return "DOWNTREND"
    return "UNDEFINED"


def structure_break(direction: str, close_1m: float, swings: Sequence[Swing]) -> bool:
    """A 1-minute CLOSE beyond the most recent confirmed swing against the position — never a wick."""
    kind = "LOW" if direction == "CE" else "HIGH"
    last = next((s for s in reversed(swings) if s.kind == kind), None)
    if last is None:
        return False
    return close_1m < last.price if direction == "CE" else close_1m > last.price


def flow_phase(trend_dir: int, slope_fast: float | None, slope_slow: float | None) -> str:
    """§15.3: fast against, slow with = PULLBACK; slow against = REVERSAL_CANDIDATE."""
    if slope_slow is None:
        return "UNKNOWN"
    if math.copysign(1, slope_slow) != trend_dir or slope_slow == 0:
        return "REVERSAL_CANDIDATE"
    if slope_fast is not None and slope_fast != 0 and math.copysign(1, slope_fast) != trend_dir:
        return "PULLBACK"
    return "ALIGNED"


@dataclass(frozen=True)
class Tcs:
    value: float | None
    components: Mapping[str, float]
    weights: Mapping[str, float]
    flags: tuple[str, ...]
    exit_threshold: float
    band: str  # HOLD | EXIT | BETWEEN | OFFLINE


def tcs(  # noqa: PLR0917
    direction: str,
    swings: Sequence[Swing],
    confirmed_swings_session: int,
    close_1m: float,
    slope_fast: float | None,
    slope_slow: float | None,
    pullback: Mapping[str, float] | None,
    depth_lr: float | None,
    hazard_favourable: float | None,
    footprint_quality_low: bool,
    atr_available: bool,
    cfg_exe: Any,
) -> Tcs:
    """§15.8 with §15.10 degraded modes. ``pullback`` = {impulse_vol, impulse_delta, pullback_vol,
    pullback_delta} or None when no provisional extreme exists since entry (G6 → c3 = 0.5, never 1.0).
    ``depth_lr`` is LR(d) from TREND_LR_TABLE; ``hazard_favourable`` in [0, 1] from the hazard table."""
    w = {k: float(v) for k, v in dict(cfg_exe.TCS_WEIGHTS).items()}
    flags: list[str] = []
    t_exit = float(cfg_exe.TCS_EXIT)
    if not atr_available:
        return Tcs(None, {}, w, ("TREND_ENGINE_OFFLINE",), t_exit, "OFFLINE")
    trend_dir = 1 if direction == "CE" else -1
    c: dict[str, float] = {}
    if confirmed_swings_session < 2:
        c["w1"] = NEUTRAL
        flags.append("STRUCTURE_INDETERMINATE")
    else:
        c["w1"] = C_FLOOR if structure_break(direction, close_1m, swings) else 1.0
    phase = flow_phase(trend_dir, slope_fast, slope_slow)
    c["w2"] = {"ALIGNED": 1.0, "PULLBACK": 0.8, "REVERSAL_CANDIDATE": C_FLOOR, "UNKNOWN": NEUTRAL}[phase]
    if footprint_quality_low:
        c["w3"] = NEUTRAL
        flags.append("TCS_DEGRADED")
        t_exit += 0.05
    elif pullback is None or pullback.get("pullback_vol", 0.0) <= 0:
        c["w3"] = NEUTRAL
        flags.append("TCS_NO_PULLBACK")
    else:
        vol_ok = pullback["pullback_vol"] <= float(cfg_exe.PULLBACK_VOL_RATIO) * pullback["impulse_vol"]
        d_ok = pullback["pullback_delta"] <= float(cfg_exe.PULLBACK_DELTA_RATIO) * pullback["impulse_delta"]
        c["w3"] = 1.0 if vol_ok and d_ok else (0.5 if vol_ok or d_ok else C_FLOOR)
        if not vol_ok:
            flags.append("PULLBACK_DISTRIBUTION")  # a reversal vote of its own (§15.4)
    if depth_lr is None or hazard_favourable is None:
        w["w4"] = w["w5"] = 0.0
        flags.append("TREND_TABLES_MISSING")
    else:
        c["w4"] = max(C_FLOOR, min(1.0, depth_lr / (1.0 + depth_lr)))  # LR 1 → 0.5
        c["w5"] = max(C_FLOOR, min(1.0, hazard_favourable))
    live = {k: v for k, v in w.items() if v > 0 and k in c}
    tot = sum(live.values())
    wn = {k: v / tot for k, v in live.items()}
    val = math.exp(sum(wn[k] * math.log(max(C_FLOOR, min(1.0, c[k]))) for k in wn))
    band = "HOLD" if val >= float(cfg_exe.TCS_HOLD) else "EXIT" if val < t_exit else "BETWEEN"
    return Tcs(val, c, wn, tuple(flags), t_exit, band)


def dampen_r(r: float, t: Tcs) -> float:
    """§15.8: TCS ≥ TCS_HOLD multiplies reversal votes by (1 − TCS); below TCS_EXIT, no dampening."""
    if t.value is not None and t.band == "HOLD":
        return r * (1.0 - t.value)
    return r


@dataclass
class ReentryGuard:
    """§15.6 guards: MAX_REENTRIES_PER_TREND, an arm that expires after REENTRY_ARM_MIN."""

    reentries: dict[str, int] = field(default_factory=dict)  # trend_id → count
    armed: dict[str, float] = field(default_factory=dict)  # trend_id → armed_at (epoch s)

    def can_arm(self, trend_id: str, cfg_exe: Any) -> bool:
        return self.reentries.get(trend_id, 0) < int(cfg_exe.MAX_REENTRIES_PER_TREND)

    def arm(self, trend_id: str, now_s: float) -> None:
        self.armed[trend_id] = now_s

    def live(self, trend_id: str, now_s: float, cfg_exe: Any) -> bool:
        t = self.armed.get(trend_id)
        return t is not None and now_s - t < 60 * float(cfg_exe.REENTRY_ARM_MIN)

    def used(self, trend_id: str) -> None:
        self.reentries[trend_id] = self.reentries.get(trend_id, 0) + 1
        self.armed.pop(trend_id, None)


def theta_vs_wait(  # noqa: PLR0917
    theta_per_min: float,
    e_wait_min: float | None,
    giveback: float,
    round_trip_cost: float,
    expected_slippage: float,
    remaining_gain: float,
    p_no_reentry: float,
    structure_intact: bool,
    guard_ok: bool,
    cfg_exe: Any,
) -> tuple[str, dict[str, float | None]]:
    """§15.6, per lot in premium points throughout. HOLD / EXIT_REARM / EXIT_FLAT.

    reenter_cost = round trip + slippage + REENTRY_MISS_PENALTY × remaining modeled gain × P(no re-entry)."""
    if not structure_intact:
        return "EXIT_FLAT", {}
    if e_wait_min is None:
        return "HOLD", {"hold_cost": None}  # no measured wait distribution: the test cannot argue for exit
    hold = theta_per_min * e_wait_min + abs(giveback)
    pen = float(cfg_exe.REENTRY_MISS_PENALTY or 0.0)
    reenter = round_trip_cost + expected_slippage + pen * remaining_gain * p_no_reentry
    d: dict[str, float | None] = {"hold_cost": hold, "reenter_cost": reenter}
    if hold <= reenter or not guard_ok:
        return "HOLD", d
    return "EXIT_REARM", d
