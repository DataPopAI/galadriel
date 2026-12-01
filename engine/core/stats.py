"""Descriptive and inferential statistics (FUNCTION_CATALOG §1).

Absent or non-finite data give ``None``; a sample too small for the statistic gives ``None``.
Randomised procedures take an explicit seed: same input, same answer.
"""

from __future__ import annotations

import itertools
import math
import random
import statistics
from collections.abc import Callable, Sequence
from statistics import NormalDist

from engine.core.basic import assert_weights, finite

__all__ = [
    "EULER_GAMMA",
    "annualised_rv",
    "barrier_touch_prob",
    "benjamini_hochberg",
    "bh_threshold",
    "bootstrap_ci",
    "coef_variation",
    "deflated_sharpe",
    "ewma",
    "expected_max_sharpe",
    "lag1_autocorr",
    "log_returns",
    "lower_conf_bound",
    "median_over",
    "norm_cdf",
    "norm_pdf",
    "norm_ppf",
    "ols_slope",
    "percentile_rank",
    "robust_z",
    "shrink",
    "spearman_rho",
    "weighted_geo_mean",
    "weighted_skewness",
    "z_noise",
]

EULER_GAMMA = 0.5772156649015329  # Euler–Mascheroni (Strategies §1.2)
MAD_SCALE = 1.4826  # makes MAD consistent with the normal standard deviation (Orderbook §9.2)
_N = NormalDist()

Num = float | int | None


def _clean(xs: Sequence[Num]) -> list[float] | None:
    """All values as floats, or None if any is absent or non-finite."""
    out = [finite(x) for x in xs]
    if any(v is None for v in out):
        return None
    return [v for v in out if v is not None]


# --- normal distribution ----------------------------------------------------------------------


def norm_cdf(x: Num) -> float | None:
    fx = finite(x)
    return None if fx is None else _N.cdf(fx)


def norm_pdf(x: Num) -> float | None:
    fx = finite(x)
    return None if fx is None else _N.pdf(fx)


def norm_ppf(p: Num) -> float | None:
    fp = finite(p)
    if fp is None or not 0.0 < fp < 1.0:
        return None
    return _N.inv_cdf(fp)


def barrier_touch_prob(d: Num, sigma: Num, t: Num) -> float | None:
    """P(a driftless walk touches a barrier ``d`` away within ``t``) = ``2Φ(−d / σ√t)`` (Execution §8.5B).

    ``sigma`` is per unit of ``t``. A barrier at or behind the current value has probability 1.
    """
    fd, fs, ft = finite(d), finite(sigma), finite(t)
    if fd is None or fs is None or ft is None or fs <= 0.0 or ft <= 0.0:
        return None
    if fd <= 0.0:
        return 1.0
    return 2.0 * _N.cdf(-fd / (fs * math.sqrt(ft)))


def z_noise(p: Num) -> float | None:
    """``−Φ⁻¹(P / 2)``: the stop distance, in sigmas, a noise touch probability ``P`` implies (Execution §8.5B)."""
    fp = finite(p)
    if fp is None or not 0.0 < fp <= 1.0:
        return None
    return -_N.inv_cdf(fp / 2.0)


# --- location, scale, shape ---------------------------------------------------------------------


def percentile_rank(x: Num, sample: Sequence[Num], min_n: int) -> float | None:
    """Rank of ``x`` in ``sample`` on 0–100: the share of the sample strictly below ``x``.

    Same convention as IVP (Options §5.4). Null below ``min_n`` observations — never a guessed
    threshold (Orderbook §6.10).
    """
    fx, vals = finite(x), _clean(sample)
    if fx is None or vals is None or len(vals) < max(min_n, 1):
        return None
    return 100.0 * sum(1 for v in vals if v < fx) / len(vals)


def robust_z(x: Num, sample: Sequence[Num]) -> float | None:
    """``(x − median) / (1.4826 × MAD)``; null when MAD = 0 (Orderbook §9.2)."""
    fx, vals = finite(x), _clean(sample)
    if fx is None or not vals:
        return None
    med = float(statistics.median(vals))
    mad = float(statistics.median(abs(v - med) for v in vals))
    if mad == 0.0:
        return None
    return (fx - med) / (MAD_SCALE * mad)


def coef_variation(xs: Sequence[Num]) -> float | None:
    """Sample ``stdev / mean``; null when mean = 0 or n < 3 (Orderbook §9.3, §9.4)."""
    vals = _clean(xs)
    if vals is None or len(vals) < 3:
        return None
    mean = statistics.fmean(vals)
    if mean == 0.0:
        return None
    return statistics.stdev(vals) / mean


def weighted_skewness(vals: Sequence[Num], ws: Sequence[Num]) -> float | None:
    """Weighted third standardised moment, e.g. volume-weighted skew of bucket prices (Indicators §5.5.1)."""
    xs, w = _clean(vals), _clean(ws)
    if xs is None or w is None or len(xs) != len(w) or not xs or any(v < 0 for v in w):
        return None
    total = math.fsum(w)
    if total <= 0.0:
        return None
    mu = math.fsum(wi * xi for wi, xi in zip(w, xs, strict=True)) / total
    m2 = math.fsum(wi * (xi - mu) ** 2 for wi, xi in zip(w, xs, strict=True)) / total
    if m2 <= 0.0:
        return None
    m3 = math.fsum(wi * (xi - mu) ** 3 for wi, xi in zip(w, xs, strict=True)) / total
    return m3 / float(m2**1.5)


def ewma(prev: Num, x: Num, halflife: Num, dt: Num) -> float | None:
    """Time-weighted EWMA: weight on the new value ``1 − 0.5^(dt / halflife)`` (Options §3.4).

    With no previous value the series starts at ``x``. A missing new value leaves the state as it was.
    """
    fx, fh, fdt, fprev = finite(x), finite(halflife), finite(dt), finite(prev)
    if fh is None or fh <= 0.0:
        return None
    if fx is None:
        return fprev
    if fprev is None:
        return fx
    if fdt is None or fdt < 0.0:
        return None
    alpha = 1.0 - float(0.5 ** (fdt / fh))
    return fprev + alpha * (fx - fprev)


def ols_slope(ys: Sequence[Num], xs: Sequence[Num] | None = None) -> float | None:
    """Least-squares slope of ``ys`` on ``xs`` (default 0, 1, 2, …); null below 3 points (Orderbook §5.2)."""
    y = _clean(ys)
    x = _clean(xs) if xs is not None else [float(i) for i in range(len(ys))]
    if y is None or x is None or len(y) != len(x) or len(y) < 3:
        return None
    mx, my = statistics.fmean(x), statistics.fmean(y)
    sxx = math.fsum((xi - mx) ** 2 for xi in x)
    if sxx == 0.0:
        return None
    return math.fsum((xi - mx) * (yi - my) for xi, yi in zip(x, y, strict=True)) / sxx


def weighted_geo_mean(sups: Sequence[Num], ws: Sequence[float], eps: float) -> float | None:
    """``exp Σ wᵢ ln max(supᵢ, ε)`` (Execution §4.2). The weights must sum to 1 (asserted)."""
    assert_weights(ws, "weighted_geo_mean")
    s = _clean(sups)
    if s is None or len(s) != len(ws) or eps <= 0.0:
        return None
    return math.exp(math.fsum(w * math.log(max(v, eps)) for w, v in zip(ws, s, strict=True)))


# --- returns and volatility ------------------------------------------------------------------------


def log_returns(prices: Sequence[Num]) -> list[float] | None:
    """``ln(pᵢ / pᵢ₋₁)``; null if any price is absent or not positive."""
    p = _clean(prices)
    if p is None or any(v <= 0.0 for v in p):
        return None
    return [math.log(b / a) for a, b in itertools.pairwise(p)]


def annualised_rv(returns: Sequence[Num], bars_per_year: Num) -> float | None:
    """``stdev(log returns) × √bars_per_year`` (Options §5.2). ``bars_per_year`` comes from the calendar."""
    r, b = _clean(returns), finite(bars_per_year)
    if r is None or b is None or b <= 0.0 or len(r) < 2:
        return None
    return statistics.stdev(r) * math.sqrt(b)


def median_over(series: Sequence[tuple[float, Num]], sec: float, min_n: int, now: float) -> float | None:
    """Median of values with timestamp in ``(now − sec, now]``; null below ``min_n`` (Options §7.A.2).

    ``series`` holds ``(epoch_seconds, value)``; absent values are not counted.
    """
    vals = [fv for ts, v in series if now - sec < ts <= now and (fv := finite(v)) is not None]
    if len(vals) < max(min_n, 1):
        return None
    return float(statistics.median(vals))


# --- association --------------------------------------------------------------------------------------


def _ranks(xs: Sequence[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def _pearson(x: Sequence[float], y: Sequence[float]) -> float | None:
    mx, my = statistics.fmean(x), statistics.fmean(y)
    sxy = math.fsum((a - mx) * (b - my) for a, b in zip(x, y, strict=True))
    sxx = math.fsum((a - mx) ** 2 for a in x)
    syy = math.fsum((b - my) ** 2 for b in y)
    if sxx == 0.0 or syy == 0.0:
        return None
    return sxy / math.sqrt(sxx * syy)


def spearman_rho(xs: Sequence[Num], ys: Sequence[Num]) -> float | None:
    """Rank correlation, ties at average rank; null below 3 pairs or with no variation (Strategies §7.A.3)."""
    x, y = _clean(xs), _clean(ys)
    if x is None or y is None or len(x) != len(y) or len(x) < 3:
        return None
    return _pearson(_ranks(x), _ranks(y))


def lag1_autocorr(xs: Sequence[Num]) -> float | None:
    """Lag-1 autocorrelation of an outcome series (Risk §1.3A); null below 3 values."""
    x = _clean(xs)
    if x is None or len(x) < 3:
        return None
    mean = statistics.fmean(x)
    den = math.fsum((v - mean) ** 2 for v in x)
    if den == 0.0:
        return None
    return math.fsum((a - mean) * (b - mean) for a, b in itertools.pairwise(x)) / den


# --- validation statistics (Strategies Desk) -----------------------------------------------------------


def bootstrap_ci(
    xs: Sequence[Num],
    stat: Callable[[Sequence[float]], float],
    b: int,
    seed: int,
    alpha: float = 0.05,
) -> tuple[float, float] | None:
    """BCa bootstrap interval, seeded: same input, same interval (Strategies §7.3).

    ``b`` is BOOTSTRAP_B from config. Null below 3 observations or when the bootstrap
    distribution is degenerate (every resample gives the same statistic).
    """
    x = _clean(xs)
    if x is None or len(x) < 3 or b < 100 or not 0.0 < alpha < 1.0:
        return None
    n = len(x)
    rng = random.Random(seed)  # noqa: S311 - statistical resampling, not cryptography
    theta_hat = stat(x)
    boot = sorted(stat([x[rng.randrange(n)] for _ in range(n)]) for _ in range(b))
    if boot[0] == boot[-1]:
        return None
    below = sum(1 for t in boot if t < theta_hat) + 0.5 * sum(1 for t in boot if t == theta_hat)
    prop = min(max(below / b, 1.0 / (b + 1)), b / (b + 1))
    z0 = _N.inv_cdf(prop)
    jack = [stat(x[:i] + x[i + 1 :]) for i in range(n)]
    jm = statistics.fmean(jack)
    num = math.fsum((jm - j) ** 3 for j in jack)
    den = 6.0 * math.fsum((jm - j) ** 2 for j in jack) ** 1.5
    acc = num / den if den > 0.0 else 0.0

    def adjusted(q: float) -> float:
        zq = _N.inv_cdf(q)
        a = _N.cdf(z0 + (z0 + zq) / (1.0 - acc * (z0 + zq)))
        idx = min(max(math.floor(a * (b - 1) + 0.5), 0), b - 1)
        return boot[idx]

    return adjusted(alpha / 2.0), adjusted(1.0 - alpha / 2.0)


def bh_threshold(rank: int, m: int, q: float) -> float:
    """The Benjamini–Hochberg bar for the ``rank``-th smallest of ``m`` p-values: ``(rank / m)·q``."""
    if not 1 <= rank <= m:
        raise ValueError("1 <= rank <= m")
    return rank / m * q


def benjamini_hochberg(ps: Sequence[float], q: float) -> set[int]:
    """Indices of hypotheses rejected at FDR ``q`` (Strategies §1.3): the largest ``k`` with
    ``p₍ₖ₎ ≤ (k/m)·q``, and every rank up to it."""
    m = len(ps)
    if m == 0:
        return set()
    order = sorted(range(m), key=lambda i: ps[i])
    k_max = 0
    for k, i in enumerate(order, start=1):
        if ps[i] <= bh_threshold(k, m, q):
            k_max = k
    return set(order[:k_max])


def expected_max_sharpe(n_trials: int, var_sr: Num = 1.0) -> float | None:
    """Expected best Sharpe from noise alone over ``n_trials`` (Strategies §1.2):
    ``√V[SR] × [(1−γ)·Φ⁻¹(1 − 1/N) + γ·Φ⁻¹(1 − 1/(N·e))]``. Null below 2 trials."""
    v = finite(var_sr)
    if n_trials < 2 or v is None or v <= 0.0:
        return None
    a = _N.inv_cdf(1.0 - 1.0 / n_trials)
    c = _N.inv_cdf(1.0 - 1.0 / (n_trials * math.e))
    return math.sqrt(v) * ((1.0 - EULER_GAMMA) * a + EULER_GAMMA * c)


def deflated_sharpe(sr: Num, n_trials: int, n_obs: int, skew: Num, kurt: Num) -> float | None:
    """``SR_deflated = SR_observed − E[max SR | N_TRIALS, V[SR]]`` (Strategies §7.6).

    ``V[SR]`` is the sampling variance of the Sharpe estimate (Lo 2002; Bailey & López de Prado):
    ``(1 − skew·SR + (kurt − 1)/4 · SR²) / (n − 1)``, with ``kurt`` the raw (non-excess) kurtosis.
    """
    s, g3, g4 = finite(sr), finite(skew), finite(kurt)
    if s is None or g3 is None or g4 is None or n_obs < 2:
        return None
    v = (1.0 - g3 * s + (g4 - 1.0) / 4.0 * s * s) / (n_obs - 1)
    e_max = expected_max_sharpe(n_trials, v)
    return None if e_max is None else s - e_max


def shrink(cell_mean: Num, n: int, pooled: Num, k: Num) -> float | None:
    """Empirical-Bayes shrinkage toward the pooled mean, ``w = n / (n + K)`` (Strategies §8.2)."""
    cm, pm, fk = finite(cell_mean), finite(pooled), finite(k)
    if pm is None or fk is None or fk <= 0.0 or n < 0:
        return None
    if n == 0 or cm is None:
        return pm
    w = n / (n + fk)
    return w * cm + (1.0 - w) * pm


def lower_conf_bound(xs: Sequence[Num], z: Num) -> float | None:
    """``mean − z · sd/√n`` (Strategies §10.3); null below 2 observations."""
    x, fz = _clean(xs), finite(z)
    if x is None or fz is None or len(x) < 2:
        return None
    return statistics.fmean(x) - fz * statistics.stdev(x) / math.sqrt(len(x))
