"""Phase 3 golden tests: values copied from the specs (BUILD_PLAN 3.2)."""

from __future__ import annotations

import math

import pytest

from engine.core import (
    barrier_touch_prob,
    benjamini_hochberg,
    bh_threshold,
    black76_greeks,
    black76_price,
    expected_max_sharpe,
    implied_vol,
    lower_conf_bound,
    shrink,
    theta_per_min,
    tick_align,
    z_noise,
)

pytestmark = pytest.mark.golden


# --- Strategies §1.2: expected maximum Sharpe from noise (V[SR] = 1) -------------------------------


@pytest.mark.parametrize(
    ("n", "expected", "places"),
    [
        (5, 1.19, 2),
        (20, 1.90, 2),
        (50, 2.28, 2),
        (100, 2.53, 2),
        (28, 2.045, 3),  # BUILD_PLAN 3.2
        (29, 2.059, 3),  # Strategies §5.0.1: 29 trials since opt_writer_squeeze
        (30, 2.073, 3),  # Strategies §5.0.1: what a 30th strategy would cost
    ],
)
def test_expected_max_sharpe(n: int, expected: float, places: int) -> None:
    got = expected_max_sharpe(n)
    assert got is not None
    assert round(got, places) == expected


# --- Strategies §1.3, §5.0.1: Benjamini–Hochberg ------------------------------------------------------


@pytest.mark.parametrize(
    ("m", "expected"),
    [(28, 0.00357), (29, 0.00345), (30, 0.00333)],
)
def test_bh_top_rank_threshold(m: int, expected: float) -> None:
    assert round(bh_threshold(1, m, 0.10), 5) == expected


def test_bh_worked_example_m20() -> None:
    """At m = 20, q = 0.10: best needs p <= 0.005, second 0.010, fifth 0.025; p = 0.04 alone fails."""
    assert bh_threshold(1, 20, 0.10) == pytest.approx(0.005)
    assert bh_threshold(2, 20, 0.10) == pytest.approx(0.010)
    assert bh_threshold(5, 20, 0.10) == pytest.approx(0.025)
    ps = [0.04] + [0.9] * 19
    assert benjamini_hochberg(ps, 0.10) == set()


def test_bh_step_up_rejects_every_rank_up_to_the_largest_k() -> None:
    # sorted: 0.001 (<=0.005), 0.012 (>0.010 fails alone), 0.014 (<=0.015) -> k = 3 rejects all three
    ps = [0.014, 0.001, 0.012] + [0.5] * 17
    assert benjamini_hochberg(ps, 0.10) == {0, 1, 2}


# --- Execution §8.5B.1: barrier touch at Nifty 25,000, IV 12% -------------------------------------


def _sigma_pts(minutes: float, spot: float = 25000.0, iv: float = 0.12, session_minutes: float = 375.0) -> float:
    """σ_iv(m) = S × iv / √252 × √(m / SESSION_MINUTES)  (Execution §8.5B.2)."""
    return spot * iv / math.sqrt(252.0) * math.sqrt(minutes / session_minutes)


def test_one_sigma_over_15_minutes_is_37_8_points() -> None:
    assert round(_sigma_pts(15), 1) == 37.8


@pytest.mark.parametrize(
    ("d", "p15", "p30", "p60"),
    [
        (8, 83, 88, 92),
        (15, 69, 78, 84),
        (25, 51, 64, 74),
        (38, 31, 48, 62),
        (49, 19, 36, 52),
        (60, 11, 26, 43),
    ],
)
def test_barrier_touch_table(d: float, p15: int, p30: int, p60: int) -> None:
    for minutes, expected in ((15, p15), (30, p30), (60, p60)):
        got = barrier_touch_prob(d, _sigma_pts(minutes), 1.0)
        assert got is not None
        assert round(100 * got) == expected, (d, minutes, got)


def test_z_noise_at_default_tolerance() -> None:
    """P_NOISE_TOLERANCE 0.20 -> Z_NOISE 1.282 (Execution §8.5B.2)."""
    z = z_noise(0.20)
    assert z is not None
    assert round(z, 3) == 1.282


# --- Strategies §8.2 and §10.3 -----------------------------------------------------------------------


def test_shrinkage_weight_at_n20_k50() -> None:
    """n = 20 gives w = 20/70 = 0.29: 29% the cell, 71% the pooled mean."""
    got = shrink(1.0, 20, 0.0, 50)
    assert got == pytest.approx(20 / 70)
    assert round(20 / 70, 2) == 0.29


def _series(n: int, mean: float, sd: float) -> list[float]:
    """A sample with exactly this mean and sample standard deviation."""
    half = n // 2
    if n % 2 == 0:
        a = sd * math.sqrt((n - 1) / n)
        return [mean + a] * half + [mean - a] * half
    a = sd * math.sqrt((n - 1) / (2 * half))
    return [mean + a] * half + [mean - a] * half + [mean]


@pytest.mark.parametrize(("n", "mean", "expected"), [(15, 0.50, -0.016), (100, 0.30, 0.100)])
def test_lcb_table(n: int, mean: float, expected: float) -> None:
    got = lower_conf_bound(_series(n, mean, 2.0), 1.0)
    assert got is not None
    assert round(got, 3) == expected


# --- Black-76: textbook value, parity, and greeks against finite differences -----------------------


def test_black76_hull_example_put() -> None:
    """Hull, Options, Futures and Other Derivatives — Black's model: F = K = 20, r = 9%, T = 4/12,
    σ = 25% gives a European futures put of 1.12."""
    p = black76_price("PE", 20, 20, 4 / 12, 0.25, 0.09)
    assert p is not None
    assert round(p, 2) == 1.12


@pytest.mark.parametrize(("k", "t", "sigma", "r"), [(25000, 7 / 365, 0.12, 0.065), (25500, 2 / 365, 0.18, 0.0)])
def test_put_call_parity(k: float, t: float, sigma: float, r: float) -> None:
    f = 25300.0
    c = black76_price("CE", f, k, t, sigma, r)
    p = black76_price("PE", f, k, t, sigma, r)
    assert c is not None
    assert p is not None
    assert c - p == pytest.approx(math.exp(-r * t) * (f - k), abs=1e-8)


@pytest.mark.parametrize("kind", ["CE", "PE"])
def test_greeks_match_finite_differences(kind: str) -> None:
    f, k, t, s, r = 25300.0, 25400.0, 5 / 365, 0.14, 0.065
    g = black76_greeks(kind, f, k, t, s, r)  # type: ignore[arg-type]
    assert g is not None

    def px(ff: float = f, tt: float = t, ss: float = s) -> float:
        v = black76_price(kind, ff, k, tt, ss, r)  # type: ignore[arg-type]
        assert v is not None
        return v

    h = 0.5
    assert g.delta == pytest.approx((px(ff=f + h) - px(ff=f - h)) / (2 * h), rel=1e-6)
    assert g.gamma == pytest.approx((px(ff=f + h) - 2 * px() + px(ff=f - h)) / h**2, rel=1e-4)
    assert g.vega == pytest.approx((px(ss=s + 1e-5) - px(ss=s - 1e-5)) / 2e-5, rel=1e-6)
    dt = 1e-6
    assert g.theta == pytest.approx(-(px(tt=t + dt) - px(tt=t - dt)) / (2 * dt), rel=1e-5)


def test_atm_delta_band_sanity() -> None:
    """An ATM call's forward delta sits near 0.5 — inside DELTA_TARGET_LOW..HIGH (0.45–0.65)."""
    g = black76_greeks("CE", 25500, 25500, 7 / 365, 0.13, 0.0)
    assert g is not None
    assert 0.45 <= g.delta <= 0.65


@pytest.mark.parametrize("kind", ["CE", "PE"])
@pytest.mark.parametrize("k", [24800, 25500, 26200])
def test_implied_vol_round_trip(kind: str, k: float) -> None:
    f, t, s, r = 25500.0, 6 / 365, 0.135, 0.065
    price = black76_price(kind, f, k, t, s, r)  # type: ignore[arg-type]
    assert price is not None
    iv = implied_vol(kind, price, f, k, t, r)  # type: ignore[arg-type]
    assert iv is not None
    assert iv == pytest.approx(s, abs=1e-7)


def test_theta_per_min_matches_one_minute_of_decay() -> None:
    """BS(T) − BS(T − 1 min), with one minute = 1 / (252 × 375) of a year (09:15–15:30 calendar)."""
    minute = 1 / (252 * 375)
    f, k, t, s = 25500.0, 25500.0, 3 / 252, 0.13
    th = theta_per_min("CE", f, k, t, s, minute)
    a = black76_price("CE", f, k, t, s)
    b = black76_price("CE", f, k, t - minute, s)
    assert th is not None
    assert a is not None
    assert b is not None
    assert th == pytest.approx(a - b)
    assert th > 0  # premium is lost as time passes


# --- Execution §8.5A: tick alignment never rounds a protective level toward price -----------------


@pytest.mark.parametrize(
    ("p", "mode", "expected"),
    [
        (121.43, "down", 121.40),  # long stop: floor (further from price)
        (201.31, "up", 201.35),  # long target: ceil
        (148.03, "nearest", 148.05),  # entry limit: nearest
        (148.02, "nearest", 148.00),
        (121.40, "down", 121.40),  # already on the grid: unchanged
    ],
)
def test_tick_align(p: float, mode: str, expected: float) -> None:
    got = tick_align(p, 0.05, mode)  # type: ignore[arg-type]
    assert got == expected
    assert got is not None
    assert round(got / 0.05, 9) == round(got / 0.05)
