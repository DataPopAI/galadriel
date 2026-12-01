"""Phase 3 unit tests for engine.core (FUNCTION_CATALOG §1).

Exit gate (BUILD_PLAN Phase 3): every §1 function is tested, and no function returns 0 or NaN
where the spec says null.
"""

from __future__ import annotations

import itertools
import math
import re
import statistics
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from engine import core
from engine.core import (
    WeightsError,
    annualised_rv,
    assert_weights,
    at_least_k_of,
    barrier_touch_prob,
    benjamini_hochberg,
    black76_greeks,
    black76_price,
    bootstrap_ci,
    clamp,
    coef_variation,
    deflated_sharpe,
    ewma,
    expected_max_sharpe,
    implied_vol,
    kleene_and,
    kleene_ge,
    kleene_gt,
    kleene_le,
    kleene_lt,
    kleene_not,
    kleene_or,
    lag1_autocorr,
    log_returns,
    lower_conf_bound,
    median_over,
    norm_by_max,
    norm_cdf,
    norm_ppf,
    ols_slope,
    percentile_rank,
    robust_z,
    safe_div,
    shrink,
    spearman_rho,
    spread_frac,
    tanh_norm,
    theta_per_min,
    tick_align,
    weighted_geo_mean,
    weighted_skewness,
    z_noise,
)

ROOT = Path(__file__).resolve().parents[2]
T, F, U = True, False, None
BAD = [None, math.nan, math.inf, -math.inf]


# --- the catalogue is complete ----------------------------------------------------------------------


def _catalog_names() -> set[str]:
    text = (ROOT / "spec" / "FUNCTION_CATALOG.md").read_text(encoding="utf-8")
    section = text.split("## 1. `core`", 1)[1].split("\n## 2.", 1)[0]
    names: set[str] = set()
    for row in section.splitlines():
        if row.startswith("| `"):
            names |= set(re.findall(r"`([a-z_0-9]+)(?:\(|`)", row.split("|")[1]))
    return names


def test_every_catalog_function_exists() -> None:
    names = _catalog_names()
    assert len(names) >= 35, names
    missing = sorted(n for n in names if not callable(getattr(core, n, None)))
    assert not missing, f"FUNCTION_CATALOG §1 functions missing from engine.core: {missing}"


def test_every_catalog_function_is_tested() -> None:
    tests = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "tests").rglob("test_core*.py"))
    untested = sorted(n for n in _catalog_names() if f"{n}(" not in tests)
    assert not untested, f"no test calls: {untested}"


# --- null discipline: absent or non-finite input -> None, never 0 or NaN ---------------------------


def _assert_null_or_finite(v: Any) -> None:
    if v is None:
        return
    if isinstance(v, tuple):
        for x in v:
            _assert_null_or_finite(x)
        return
    if isinstance(v, list):
        for x in v:
            _assert_null_or_finite(x)
        return
    if isinstance(v, (int, float)):
        assert math.isfinite(v), v


SCALAR_CASES: list[Callable[[Any], Any]] = [
    lambda b: safe_div(b, 2.0),
    lambda b: safe_div(2.0, b),
    lambda b: clamp(b, 0.0, 1.0),
    lambda b: tanh_norm(b, 1.0),
    lambda b: tanh_norm(1.0, b),
    lambda b: norm_by_max(b, [1.0, 2.0]),
    lambda b: norm_by_max(1.0, [b, 2.0]),
    lambda b: percentile_rank(b, [1.0, 2.0, 3.0], 1),
    lambda b: percentile_rank(1.0, [b, 2.0, 3.0], 1),
    lambda b: robust_z(b, [1.0, 2.0, 4.0]),
    lambda b: ewma(1.0, 2.0, b, 1.0),
    lambda b: ols_slope([1.0, b, 3.0]),
    lambda b: weighted_geo_mean([b, 0.5], [0.5, 0.5], 1e-6),
    lambda b: coef_variation([1.0, b, 3.0]),
    lambda b: weighted_skewness([1.0, b, 3.0], [1.0, 1.0, 1.0]),
    norm_cdf,
    norm_ppf,
    lambda b: barrier_touch_prob(b, 1.0, 1.0),
    lambda b: barrier_touch_prob(8.0, b, 1.0),
    z_noise,
    lambda b: log_returns([100.0, b]),
    lambda b: annualised_rv([0.01, b, 0.02], 252.0),
    lambda b: black76_price("CE", b, 25000.0, 0.02, 0.12),
    lambda b: black76_greeks("PE", 25000.0, 25000.0, 0.02, b),
    lambda b: implied_vol("CE", b, 25000.0, 25000.0, 0.02),
    lambda b: theta_per_min("CE", 25000.0, 25000.0, 0.02, 0.12, b),
    lambda b: tick_align(b, 0.05, "down"),
    lambda b: spread_frac(b, 101.0),
    lambda b: median_over([(1.0, b), (2.0, 3.0)], 10.0, 1, 2.0),
    lambda b: spearman_rho([1.0, 2.0, b], [1.0, 2.0, 3.0]),
    lambda b: bootstrap_ci([1.0, 2.0, b], statistics.fmean, 200, 1),
    lambda b: expected_max_sharpe(10, b),
    lambda b: deflated_sharpe(b, 10, 50, 0.0, 3.0),
    lambda b: shrink(1.0, 10, b, 50),
    lambda b: lower_conf_bound([1.0, b, 3.0], 1.0),
    lambda b: lag1_autocorr([1.0, b, 3.0, 4.0]),
]


@pytest.mark.parametrize(("case", "bad"), list(itertools.product(range(len(SCALAR_CASES)), range(len(BAD)))))
def test_bad_input_never_yields_nan_or_inf(case: int, bad: int) -> None:
    _assert_null_or_finite(SCALAR_CASES[case](BAD[bad]))


@pytest.mark.parametrize(
    "call",
    [
        lambda: safe_div(1, 0),
        lambda: safe_div(None, 1),
        lambda: tanh_norm(1, 0),
        lambda: norm_by_max(1, [0, 0]),
        lambda: percentile_rank(1, [1, 2], 3),
        lambda: robust_z(5, [2, 2, 2]),
        lambda: ols_slope([1, 2]),
        lambda: ols_slope([1, 2, 3], [5, 5, 5]),
        lambda: coef_variation([1, -1, 0]),
        lambda: coef_variation([1, 2]),
        lambda: spread_frac(101, 100),
        lambda: spread_frac(0, 1),
        lambda: median_over([(1, 5.0)], 10, 2, 2),
        lambda: spearman_rho([1, 2, 3], [4, 4, 4]),
        lambda: lag1_autocorr([2, 2, 2]),
        lambda: expected_max_sharpe(1),
        lambda: lower_conf_bound([1.0], 1.0),
        lambda: implied_vol("CE", 0.0, 25000, 25000, 0.02),
        lambda: black76_greeks("CE", 25000, 25000, 0.0, 0.12),
        lambda: bootstrap_ci([2, 2, 2, 2], statistics.fmean, 200, 7),
    ],
)
def test_spec_null_cases_return_none_not_zero(call: Any) -> None:
    assert call() is None


# --- Kleene logic (SYSTEM_ARCHITECTURE §3.B.3a) --------------------------------------------------------

VALUES = [T, F, U]


@pytest.mark.parametrize(("a", "b"), list(itertools.product(VALUES, VALUES)))
def test_kleene_and_or_truth_tables(a: bool | None, b: bool | None) -> None:
    exp_and = F if F in (a, b) else (U if U in (a, b) else T)
    exp_or = T if T in (a, b) else (U if U in (a, b) else F)
    assert kleene_and(a, b) is exp_and
    assert kleene_or(a, b) is exp_or


def test_kleene_not() -> None:
    assert kleene_not(T) is F
    assert kleene_not(F) is T
    assert kleene_not(U) is U


def test_the_spec_example_is_decided_despite_a_null_shape() -> None:
    """`shape == D AND |F_trend| < 0.3` with shape null and |F_trend| = 0.8 is FALSE, not UNKNOWN."""
    shape_is_d = None
    assert kleene_and(shape_is_d, kleene_lt(0.8, 0.3)) is F
    assert kleene_and(shape_is_d, kleene_lt(0.1, 0.3)) is U


def test_python_and_would_have_been_wrong() -> None:
    shape_is_d = None
    assert (shape_is_d and False) is None  # truthiness, not logic — why GAL001 exists
    assert kleene_and(None, False) is F


@pytest.mark.parametrize(
    ("xs", "k", "expected"),
    [
        ([T, T, U], 2, T),
        ([T, F, F], 2, F),
        ([T, U, F], 2, U),
        ([U, U, U], 0, T),
        ([F, F, U], 2, F),
        ([T, T, T], 3, T),
    ],
)
def test_at_least_k_of(xs: list[bool | None], k: int, expected: bool | None) -> None:
    assert at_least_k_of(xs, k) is expected


def test_comparisons_with_null_are_unknown() -> None:
    for fn in (kleene_lt, kleene_le, kleene_gt, kleene_ge):
        assert fn(None, 1.0) is U
        assert fn(1.0, None) is U
        assert fn(math.nan, 1.0) is U
    assert kleene_ge(2, 1) is T
    assert kleene_le(2, 1) is F


def test_kleene_refuses_truthy_non_booleans() -> None:
    with pytest.raises(TypeError):
        kleene_and(1, True)  # type: ignore[arg-type]


# --- behaviour of individual functions ------------------------------------------------------------------


def test_safe_div_and_clamp() -> None:
    assert safe_div(6, 3) == 2.0
    assert clamp(5, 0, 1) == 1.0
    with pytest.raises(ValueError, match="lo"):
        clamp(0.5, 1, 0)


def test_percentile_rank_matches_ivp_convention() -> None:
    """IVP = count of days with IV below today / total × 100 (Options §5.4)."""
    assert percentile_rank(13.0, [10, 11, 12, 13, 14], 5) == 60.0
    assert percentile_rank(9.0, [10, 11], 2) == 0.0


def test_robust_z() -> None:
    sample = [1.0, 2.0, 3.0, 4.0, 100.0]  # median 3, MAD 1
    assert robust_z(5.0, sample) == pytest.approx(2.0 / 1.4826)


def test_ewma_half_life() -> None:
    assert ewma(0.0, 10.0, 20.0, 20.0) == pytest.approx(5.0)  # one half-life: halfway
    assert ewma(None, 10.0, 20.0, 1.0) == 10.0  # first observation starts the series
    assert ewma(7.0, None, 20.0, 1.0) == 7.0  # a missing reading leaves the state


def test_ols_slope() -> None:
    assert ols_slope([1.0, 3.0, 5.0, 7.0]) == pytest.approx(2.0)
    assert ols_slope([2.0, 4.0, 6.0], [1.0, 2.0, 3.0]) == pytest.approx(2.0)


def test_weighted_geo_mean_floors_and_asserts_weights() -> None:
    assert weighted_geo_mean([0.8, 0.5], [0.5, 0.5], 0.05) == pytest.approx(math.sqrt(0.4))
    assert weighted_geo_mean([0.0, 1.0], [0.5, 0.5], 0.05) == pytest.approx(math.sqrt(0.05))
    with pytest.raises(WeightsError):
        weighted_geo_mean([0.5, 0.5], [0.5, 0.4], 0.05)


def test_assert_weights() -> None:
    assert_weights([0.30, 0.25, 0.20, 0.15, 0.10], "FAMILY_WEIGHTS")
    with pytest.raises(WeightsError, match="sum to"):
        assert_weights([0.5, 0.4], "X")
    with pytest.raises(WeightsError, match="non-negative"):
        assert_weights([1.5, -0.5], "X")


def test_skewness_sign_matches_profile_shapes() -> None:
    """P: heavy volume high, thin tail low -> negative skew; b is the mirror (Indicators §5.5.1)."""
    prices = [100.0, 105.0, 110.0, 115.0, 120.0]
    p_shape = weighted_skewness(prices, [1, 1, 2, 8, 9])
    b_shape = weighted_skewness(prices, [9, 8, 2, 1, 1])
    assert p_shape is not None
    assert p_shape < 0
    assert b_shape is not None
    assert b_shape > 0
    assert weighted_skewness(prices, [1, 1, 1, 1, 1]) == pytest.approx(0.0, abs=1e-12)


def test_coef_variation() -> None:
    assert coef_variation([2.0, 4.0, 6.0]) == pytest.approx(statistics.stdev([2, 4, 6]) / 4.0)


def test_returns_and_rv() -> None:
    r = log_returns([100.0, 110.0, 99.0])
    assert r == pytest.approx([math.log(1.1), math.log(0.9)])
    assert log_returns([100.0, 0.0]) is None
    assert annualised_rv([0.01, -0.01, 0.02], 252 * 375) == pytest.approx(
        statistics.stdev([0.01, -0.01, 0.02]) * math.sqrt(252 * 375)
    )


def test_spread_frac() -> None:
    assert spread_frac(99.0, 101.0) == pytest.approx(0.02)


def test_median_over_window() -> None:
    series = [(0.0, 100.0), (5.0, 1.0), (8.0, 3.0), (10.0, 2.0)]
    assert median_over(series, 6.0, 3, 10.0) == 2.0  # 5, 8, 10 inside (4, 10]
    assert median_over(series, 6.0, 4, 10.0) is None


def test_spearman_with_ties_and_monotone() -> None:
    assert spearman_rho([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert spearman_rho([1, 2, 3, 4], [40, 30, 20, 10]) == pytest.approx(-1.0)
    assert spearman_rho([1, 2, 2, 3], [1, 2, 2, 3]) == pytest.approx(1.0)


def test_lag1_autocorr() -> None:
    alt = [1.0, -1.0] * 10
    got = lag1_autocorr(alt)
    assert got is not None
    assert got < -0.9


def test_bootstrap_is_seeded_and_brackets_the_mean() -> None:
    xs = [-1.0, -1.0, -0.5, 2.5, -1.0, 3.0, -1.0, 0.5, -1.0, 4.0] * 4
    a = bootstrap_ci(xs, statistics.fmean, 2000, seed=42)
    b = bootstrap_ci(xs, statistics.fmean, 2000, seed=42)
    c = bootstrap_ci(xs, statistics.fmean, 2000, seed=43)
    assert a == b  # same input, same interval
    assert a is not None
    assert c is not None
    assert a[0] < statistics.fmean(xs) < a[1]
    assert a != c


def test_deflated_sharpe_subtracts_the_noise_maximum() -> None:
    sr, n_trials, n_obs = 2.5, 29, 252
    v = (1 + sr * sr / 2) / (n_obs - 1)  # normal returns: skew 0, kurtosis 3
    e = expected_max_sharpe(n_trials, v)
    got = deflated_sharpe(sr, n_trials, n_obs, 0.0, 3.0)
    assert e is not None
    assert got is not None
    assert got == pytest.approx(sr - e)


def test_shrink_edge_cases() -> None:
    assert shrink(None, 0, 0.2, 50) == 0.2
    assert shrink(1.0, 10_000, 0.0, 50) == pytest.approx(10_000 / 10_050)


def test_benjamini_hochberg_empty() -> None:
    assert benjamini_hochberg([], 0.1) == set()


def test_barrier_and_z_noise_edges() -> None:
    assert barrier_touch_prob(0.0, 10.0, 1.0) == 1.0
    assert z_noise(1.0) == pytest.approx(0.0, abs=1e-12)
    assert norm_ppf(0.0) is None
    assert norm_cdf(0.0) == 0.5


def test_implied_vol_outside_no_arbitrage_bounds_is_null() -> None:
    f, k, t = 25500.0, 25000.0, 5 / 365
    assert implied_vol("CE", 400.0, f, k, t) is None  # below intrinsic 500
    assert implied_vol("CE", 26000.0, f, k, t) is None  # above the forward


def test_price_at_expiry_is_intrinsic() -> None:
    assert black76_price("CE", 25600, 25500, 0.0, 0.12) == pytest.approx(100.0)
    assert black76_price("PE", 25600, 25500, 0.0, 0.12) == 0.0


def test_tick_align_bad_tick() -> None:
    assert tick_align(100.0, 0.0, "down") is None
