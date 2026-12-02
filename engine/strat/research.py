"""Offline statistics for the Strategies Desk (BUILD_PLAN 9.4; Strategies §7–§9, FUNCTION_CATALOG §7).

T3 functions: run post-session, weekly or on demand, never in the decision loop. All pure; the
partition and trials storage lives in ``engine.plumbing.strat_store``.

* sample sizes (registry ``sample_size``; tests 1–2), time partitioning and walk-forward (§7.1–7.2);
* ``promotion_gate`` (§7.4, DISCOVERY_PENALTY), max drawdown in R;
* process grade, quadrant and the deterministic mistake categories (§9);
* ``ecs_calibration_test`` (§7.A.3) and the pessimistic ``p_win_prior`` (§7.A.1);
* ``modelled_vs_realised_gain`` (§7.A.2), regime cells with shrinkage (§8.1–8.2);
* ``exclusion_symmetric`` (§13.7, test 15), ``registry_drift`` (did the trade match its registration).

The BCa bootstrap, BH-FDR, expected maximum Sharpe, deflated Sharpe, shrinkage and LCB are core maths
(``engine.core.stats``) and are reused, not redefined.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from statistics import NormalDist
from typing import Any, TypeVar

from engine.core.stats import bootstrap_ci, shrink, spearman_rho

__all__ = [
    "CalibrationResult",
    "GateResult",
    "ecs_calibration_test",
    "exclusion_symmetric",
    "max_drawdown_r",
    "modelled_vs_realised_gain",
    "p_win_prior",
    "process_grade",
    "promotion_gate",
    "quadrant",
    "regime_cells",
    "registry_drift",
    "sample_size_mean_r",
    "sample_size_two_proportion",
    "t_sf",
    "time_partition",
    "walk_forward",
]

_N = NormalDist()
T = TypeVar("T")
R = TypeVar("R")

PROCESS_WEIGHTS = {"c_gate": 0.25, "c_strike": 0.15, "c_size": 0.20, "c_entry": 0.15, "c_exit": 0.15, "c_log": 0.10}
TIER_GATES: dict[str, dict[str, Any]] = {  # §7.4
    "CANDIDATE": {"min_n": 30, "ci_lower_gt": -0.10, "bh": True, "dsr_gt": 0.0, "max_dd": 10.0, "prereg": False},
    "PAPER": {"min_n": 50, "ci_lower_gt": 0.0, "bh": True, "dsr_min": True, "max_dd": 8.0, "prereg": True},
    "LIVE_PROBATION": {"min_n": 40, "ci_lower_gt": 0.0, "bh": False, "max_dd": 8.0, "prereg": True},
    "LIVE": {"min_n": 30, "ci_lower_gt": 0.0, "bh": False, "max_dd": 8.0, "prereg": True},
}


# --- sample sizes --------------------------------------------------------------------------------


def _z_sum(alpha: float, power: float) -> float:
    return _N.inv_cdf(1 - alpha / 2) + _N.inv_cdf(power)


def sample_size_two_proportion(p1: float, p2: float, alpha: float = 0.05, power: float = 0.80) -> int:
    """``n = (z_α/2 + z_β)² · [p1(1−p1) + p2(1−p2)] / (p1−p2)²`` per arm (registry sample_size)."""
    return math.ceil(_z_sum(alpha, power) ** 2 * (p1 * (1 - p1) + p2 * (1 - p2)) / (p1 - p2) ** 2)


def sample_size_mean_r(sigma: float, delta: float, alpha: float = 0.05, power: float = 0.80) -> int:
    """``n = (z_α/2 + z_β)² · σ² / δ²``."""
    return math.ceil(_z_sum(alpha, power) ** 2 * sigma**2 / delta**2)


# --- partitioning and walk-forward ---------------------------------------------------------------


def time_partition[T](sessions: Sequence[T], split: Mapping[str, float]) -> dict[str, list[T]]:
    """§7.1: by time, never randomly — TRAIN, VALIDATE, TEST in order, fixed once."""
    s = list(sessions)
    n = len(s)
    a = math.floor(n * float(split["train"]))
    b = a + math.floor(n * float(split["validate"]))
    return {"TRAIN": s[:a], "VALIDATE": s[a:b], "TEST": s[b:]}


def walk_forward[T, R](
    sessions: Sequence[T],
    train: int,
    step: int,
    fit: Callable[[Sequence[T]], Any],
    trade: Callable[[Any, Sequence[T]], list[R]],
) -> list[R]:
    """§7.2: fit on ``[t−W, t)``, trade ``[t, t+S)``, advance by S; concatenate the out-of-sample segments.

    ``trade`` sees only the step's sessions and the model fitted before them — no look-ahead by construction.
    """
    s = list(sessions)
    out: list[R] = []
    t = train
    while t < len(s):
        model = fit(s[t - train : t])
        out.extend(trade(model, s[t : t + step]))
        t += step
    return out


# --- promotion -----------------------------------------------------------------------------------


def max_drawdown_r(rs: Sequence[float]) -> float:
    peak = cum = dd = 0.0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return dd


@dataclass(frozen=True)
class GateResult:
    passed: bool
    failures: tuple[str, ...]
    figures: Mapping[str, Any] = field(default_factory=dict)


def promotion_gate(  # noqa: PLR0917
    tier: str,
    oos_r: Sequence[float],
    p_value: float | None,
    bh_threshold: float | None,
    deflated_sr: float | None,
    preregistered: bool,
    mechanism_documented: bool,
    cfg: Any,
    seed: int = 0,
) -> GateResult:
    """§7.4. Costs are inside ``oos_r`` by contract (§7.5). Non-pre-registered DISCOVERY pays the penalty:
    ×DISCOVERY_PENALTY on the minimum count and a 0.75 deflated-Sharpe floor."""
    g = TIER_GATES[tier]
    st = cfg.strat
    min_n = float(g["min_n"]) * (1.0 if preregistered else float(st.DISCOVERY_PENALTY))
    dsr_floor = 0.75 if not preregistered else (float(st.DSR_MIN) if g.get("dsr_min") else g.get("dsr_gt"))
    fails: list[str] = []
    n = len(oos_r)
    if n < min_n:
        fails.append(f"n {n} < {min_n:g}")
    ci = bootstrap_ci(list(oos_r), statistics.fmean, int(st.BOOTSTRAP_B), seed) if n >= 3 else None
    if ci is None:
        fails.append("expectancy CI unavailable")
    elif ci[0] <= g["ci_lower_gt"]:
        fails.append(f"CI lower {ci[0]:.3f} <= {g['ci_lower_gt']}")
    if g["bh"] and (p_value is None or bh_threshold is None or p_value > bh_threshold):
        fails.append(f"BH: p {p_value} > {bh_threshold}")
    if dsr_floor is not None and (deflated_sr is None or deflated_sr <= float(dsr_floor)):
        fails.append(f"deflated Sharpe {deflated_sr} <= {dsr_floor}")
    dd = max_drawdown_r(oos_r)
    if dd >= g["max_dd"]:
        fails.append(f"max drawdown {dd:.2f}R >= {g['max_dd']}R")
    if not mechanism_documented:
        fails.append("mechanism not documented")
    if g["prereg"] and not preregistered:
        fails.append("pre-registration required")
    return GateResult(not fails, tuple(fails), {"n": n, "ci": ci, "max_dd_r": dd, "min_n": min_n})


# --- process grading (§9) ------------------------------------------------------------------------


def process_grade(c: Mapping[str, float]) -> float:
    """``P = Π c_j ^ v_j`` — a product, so one serious violation collapses the grade (§9.3)."""
    p = 1.0
    for k, w in PROCESS_WEIGHTS.items():
        v = float(c[k])
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"{k} outside [0, 1]")
        p *= v**w if v > 0 else 0.0
    return p


def quadrant(p: float, r: float, fail: float) -> str:
    """§9.2: EARNED / VARIANCE (good process) and LUCKY / DESERVED (P < PROCESS_FAIL)."""
    good = p >= fail
    win = r > 0
    return ("EARNED" if win else "VARIANCE") if good else ("LUCKY" if win else "DESERVED")


# --- ECS calibration (§7.A.3) --------------------------------------------------------------------


def _betacf(a: float, b: float, x: float) -> float:
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1.0 + aa / c if abs(1.0 + aa / c) > 1e-300 else 1e-300
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1.0 + aa / c if abs(1.0 + aa / c) > 1e-300 else 1e-300
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-12:
            break
    return h


def _betai(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbt) * _betacf(b, a, 1.0 - x) / b


def t_sf(t: float, df: float) -> float:
    """One-sided upper tail of Student's t: P(T > t)."""
    x = df / (df + t * t)
    tail = 0.5 * _betai(df / 2.0, 0.5, x)
    return tail if t > 0 else 1.0 - tail


@dataclass(frozen=True)
class CalibrationResult:
    n: int
    buckets: tuple[Mapping[str, Any], ...]
    slope: float | None
    slope_p: float | None
    rho: float | None
    outcome: str  # PREDICTS | EXTREMES_ONLY | UNDERPOWERED | DOES_NOT_PREDICT | TOO_FEW
    calibrated: bool


def ecs_calibration_test(
    ecs: Sequence[float], won: Sequence[bool], r: Sequence[float], cfg: Any, seed: int = 0
) -> CalibrationResult:
    """§7.A.3.1: deciles (quintiles below 200), per-bucket win rate and mean R with BCa intervals,
    ``win ~ a + b·ECS`` with ``b > 0`` at one-sided p < 0.05, Spearman ρ ≥ CALIB_MIN_RHO across buckets."""
    st = cfg.strat
    n = len(ecs)
    if n < int(st.CALIB_MIN_TRADES):
        return CalibrationResult(n, (), None, None, None, "TOO_FEW", False)
    k = 10 if n >= 200 else 5
    order = sorted(range(n), key=lambda i: ecs[i])
    buckets: list[dict[str, Any]] = []
    for j in range(k):
        idx = order[j * n // k : (j + 1) * n // k]
        w = [1.0 if won[i] else 0.0 for i in idx]
        rr = [r[i] for i in idx]
        buckets.append(
            {
                "ecs_mean": statistics.fmean(ecs[i] for i in idx),
                "n": len(idx),
                "win_rate": statistics.fmean(w),
                "win_ci": bootstrap_ci(w, statistics.fmean, int(st.BOOTSTRAP_B), seed),
                "mean_r": statistics.fmean(rr),
                "r_ci": bootstrap_ci(rr, statistics.fmean, int(st.BOOTSTRAP_B), seed),
            }
        )
    y = [1.0 if v else 0.0 for v in won]
    mx, my = statistics.fmean(ecs), statistics.fmean(y)
    sxx = math.fsum((x - mx) ** 2 for x in ecs)
    if sxx <= 0:
        return CalibrationResult(n, tuple(buckets), None, None, None, "DOES_NOT_PREDICT", False)
    b = math.fsum((x - mx) * (v - my) for x, v in zip(ecs, y, strict=True)) / sxx
    a = my - b * mx
    sse = math.fsum((v - a - b * x) ** 2 for x, v in zip(ecs, y, strict=True))
    se = math.sqrt(sse / (n - 2) / sxx) if n > 2 else float("inf")
    p = t_sf(b / se, n - 2) if se > 0 else (0.0 if b > 0 else 1.0)
    rho = spearman_rho([float(bk["ecs_mean"]) for bk in buckets], [float(bk["win_rate"]) for bk in buckets])
    sig = b > 0 and p < 0.05
    good_rho = rho is not None and rho >= float(st.CALIB_MIN_RHO)
    if sig and good_rho:
        out = "PREDICTS"
    elif sig:
        out = "EXTREMES_ONLY"
    elif n < 200:
        out = "UNDERPOWERED"
    else:
        out = "DOES_NOT_PREDICT"
    return CalibrationResult(n, tuple(buckets), b, p, rho, out, out == "PREDICTS")


def p_win_prior(ecs: float, ecs_min: float, cfg: Any) -> tuple[float, str]:
    """§7.A.1, until ECS_CALIBRATED: ``P_WIN_PRIOR_FLOOR + (ECS − ECS_MIN) × P_WIN_PRIOR_SLOPE``, flagged."""
    st = cfg.strat
    return float(st.P_WIN_PRIOR_FLOOR) + (ecs - ecs_min) * float(st.P_WIN_PRIOR_SLOPE), "P_WIN_UNFITTED"


def modelled_vs_realised_gain(modelled: Sequence[float], realised: Sequence[float], mult: float) -> dict[str, Any]:
    """§7.A.2: over 100 trades, median(realised) < 0.7 × MIN_GAIN_COST_MULT → the model is optimistic: RAISE."""
    n = len(realised)
    if n < 100:
        return {"n": n, "verdict": "TOO_FEW"}
    med_r, med_m = statistics.median(realised), statistics.median(modelled)
    raise_it = med_r < mult * 0.7
    return {
        "n": n,
        "median_realised": med_r,
        "median_modelled": med_m,
        "verdict": "RAISE_THRESHOLD" if raise_it else "OK",
    }


# --- regime conditioning (§8) --------------------------------------------------------------------


def regime_cells(by_cell: Mapping[str, Sequence[float]], k: float, min_cell_n: int) -> list[dict[str, Any]]:
    """§8.1–8.2: per cell ``n``, ``w = n/(n+K)``, raw mean, shrunk estimate; below MIN_CELL_N a
    directional observation, never a finding."""
    pooled_vals = [v for vs in by_cell.values() for v in vs]
    pooled = statistics.fmean(pooled_vals) if pooled_vals else None
    out = []
    for cell, vs in sorted(by_cell.items()):
        n = len(vs)
        m = statistics.fmean(vs) if vs else None
        out.append(
            {
                "cell": cell,
                "n": n,
                "w": n / (n + k),
                "mean": m,
                "est_shrunk": shrink(m, n, pooled, k),
                "finding": n >= min_cell_n,
                "label": "FINDING" if n >= min_cell_n else "DIRECTIONAL_ONLY",
            }
        )
    return out


# --- integrity checks ----------------------------------------------------------------------------


def exclusion_symmetric(removed: Sequence[Mapping[str, Any]]) -> tuple[bool, str]:
    """§13.7 / test 15: an exclusion that removes losses but not wins is rejected unless every removed
    trade carries an IT-Desk-confirmed technical cause."""
    losses = [t for t in removed if float(t["r"]) < 0]
    wins = [t for t in removed if float(t["r"]) > 0]
    if all(t.get("it_confirmed") for t in removed):
        return True, "IT-confirmed"
    if losses and not wins:
        return False, f"asymmetric: removes {len(losses)} losses and 0 wins without IT confirmation"
    return True, "symmetric"


def registry_drift(trade: Mapping[str, Any], entry: Any) -> list[str]:
    """Memory §10.B.3: did the trade match its registration — the content hash, the delta band, the floors."""
    out = []
    if trade.get("content_hash") != entry.content_hash:
        out.append("REGISTRATION_CHANGED")
    d = trade.get("entry_delta")
    if (
        d is not None
        and entry.delta_band is not None
        and not entry.delta_band[0] <= abs(float(d)) <= entry.delta_band[1]
    ):
        out.append("DELTA_OUTSIDE_BAND")
    ts = trade.get("time_stop_min")
    if ts is not None and entry.time_stop_min is not None and float(ts) < float(entry.time_stop_min):
        out.append("TIME_STOP_SHORTENED")
    return out
