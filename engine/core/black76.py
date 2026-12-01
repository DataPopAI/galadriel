"""Black-76 pricing, greeks and implied volatility (FUNCTION_CATALOG §1; Options §6.6, §2.3A).

Forward-based: ``F`` is the underlying reference chosen per expiry (Options §2.3A — futures,
spot or an interpolated forward), never a fixed choice made here. Nifty options are European.

    d1 = (ln(F/K) + σ²T/2) / (σ√T),   d2 = d1 − σ√T,   D = e^(−rT)
    call = D·[F·Φ(d1) − K·Φ(d2)]          put = D·[K·Φ(−d2) − F·Φ(−d1)]
    Δ_call = D·Φ(d1)   Δ_put = D·(Φ(d1) − 1)   Γ = D·φ(d1) / (F·σ·√T)   ν = D·F·φ(d1)·√T
    θ (per year, as time passes) = r·price − D·F·φ(d1)·σ / (2√T)

``T`` is in years; the caller states the day-count convention it used (Options §6.6). Inputs
outside the model's domain give ``None``, never 0 or NaN.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from statistics import NormalDist
from typing import Literal

from engine.core.basic import finite

__all__ = ["Greeks", "OptionKind", "black76_greeks", "black76_price", "implied_vol", "theta_per_min"]

OptionKind = Literal["CE", "PE"]
_N = NormalDist()
IV_LOW, IV_HIGH = 1e-4, 5.0  # implied-vol search bracket: 0.01% .. 500%
Num = float | int | None


@dataclass(frozen=True, slots=True)
class Greeks:
    price: float
    delta: float
    gamma: float
    vega: float  # per 1.00 of volatility (divide by 100 for one vol point)
    theta: float  # per year, as calendar time passes (negative = decay)


def _inputs(f: Num, k: Num, t: Num, sigma: Num, r: Num) -> tuple[float, float, float, float, float] | None:
    vals = (finite(f), finite(k), finite(t), finite(sigma), finite(r))
    if any(v is None for v in vals):
        return None
    ff, kk, tt, ss, rr = (v for v in vals if v is not None)
    if ff <= 0.0 or kk <= 0.0 or tt < 0.0 or ss < 0.0:
        return None
    return ff, kk, tt, ss, rr


def _intrinsic(kind: OptionKind, f: float, k: float) -> float:
    return max(f - k, 0.0) if kind == "CE" else max(k - f, 0.0)


def black76_price(kind: OptionKind, f: Num, k: Num, t: Num, sigma: Num, r: Num = 0.0) -> float | None:
    v = _inputs(f, k, t, sigma, r)
    if v is None:
        return None
    ff, kk, tt, ss, rr = v
    disc = math.exp(-rr * tt)
    if tt == 0.0 or ss == 0.0:
        return disc * _intrinsic(kind, ff, kk)
    sd = ss * math.sqrt(tt)
    d1 = (math.log(ff / kk) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    if kind == "CE":
        return disc * (ff * _N.cdf(d1) - kk * _N.cdf(d2))
    return disc * (kk * _N.cdf(-d2) - ff * _N.cdf(-d1))


def black76_greeks(kind: OptionKind, f: Num, k: Num, t: Num, sigma: Num, r: Num = 0.0) -> Greeks | None:
    """Price, Δ, Γ, ν and θ. Null at expiry or zero volatility, where the greeks are undefined."""
    v = _inputs(f, k, t, sigma, r)
    if v is None:
        return None
    ff, kk, tt, ss, rr = v
    if tt == 0.0 or ss == 0.0:
        return None
    price = black76_price(kind, ff, kk, tt, ss, rr)
    if price is None:
        return None
    disc = math.exp(-rr * tt)
    sqrt_t = math.sqrt(tt)
    d1 = (math.log(ff / kk) + 0.5 * ss * ss * tt) / (ss * sqrt_t)
    pdf = _N.pdf(d1)
    delta = disc * _N.cdf(d1) if kind == "CE" else disc * (_N.cdf(d1) - 1.0)
    gamma = disc * pdf / (ff * ss * sqrt_t)
    vega = disc * ff * pdf * sqrt_t
    theta = rr * price - disc * ff * pdf * ss / (2.0 * sqrt_t)
    return Greeks(price=price, delta=delta, gamma=gamma, vega=vega, theta=theta)


def theta_per_min(
    kind: OptionKind, f: Num, k: Num, t: Num, sigma: Num, minute_years: Num, r: Num = 0.0
) -> float | None:
    """Premium lost over the next minute: ``BS(T) − BS(T − 1 min)``, evaluated directly (Execution §8.5).

    ``minute_years`` is one trading minute in years, from the exchange calendar (session length
    differs between expiry and non-expiry days) — never hardcoded here.
    """
    tt, m = finite(t), finite(minute_years)
    if tt is None or m is None or m <= 0.0 or tt <= 0.0:
        return None
    now = black76_price(kind, f, k, tt, sigma, r)
    later = black76_price(kind, f, k, max(tt - m, 0.0), sigma, r)
    if now is None or later is None:
        return None
    return now - later


def _brent(f: Callable[[float], float], lo: float, hi: float, tol: float = 1e-12, max_iter: int = 200) -> float | None:
    """Brent's method on ``f`` over a bracket where it changes sign."""
    fa, fb = f(lo), f(hi)
    if fa * fb > 0.0:
        return None
    a, b = lo, hi
    if abs(fa) < abs(fb):
        a, b, fa, fb = b, a, fb, fa
    c, fc, d = a, fa, b - a
    mflag = True
    for _ in range(max_iter):
        if fb == 0.0 or abs(b - a) < tol:
            return b
        if fc not in (fa, fb):
            s = (
                a * fb * fc / ((fa - fb) * (fa - fc))
                + b * fa * fc / ((fb - fa) * (fb - fc))
                + c * fa * fb / ((fc - fa) * (fc - fb))
            )
        else:
            s = b - fb * (b - a) / (fb - fa)
        cond = (
            not ((3 * a + b) / 4 < s < b or b < s < (3 * a + b) / 4)
            or (mflag and abs(s - b) >= abs(b - c) / 2)
            or (not mflag and abs(s - b) >= abs(c - d) / 2)
            or (mflag and abs(b - c) < tol)
            or (not mflag and abs(c - d) < tol)
        )
        if cond:
            s = (a + b) / 2
            mflag = True
        else:
            mflag = False
        fs = f(s)
        d, c, fc = c, b, fb
        if fa * fs < 0.0:
            b, fb = s, fs
        else:
            a, fa = s, fs
        if abs(fa) < abs(fb):
            a, b, fa, fb = b, a, fb, fa
    return b


def implied_vol(kind: OptionKind, price: Num, f: Num, k: Num, t: Num, r: Num = 0.0) -> float | None:
    """Volatility that reproduces ``price`` under Black-76, by Brent root-finding (Options §6.6).

    Null when the price lies outside the no-arbitrage bounds, at expiry, or when no root exists in
    the 0.01%–500% bracket — never a guessed or clipped volatility.
    """
    p = finite(price)
    v = _inputs(f, k, t, 0.0, r)
    if p is None or v is None:
        return None
    ff, kk, tt, _, rr = v
    if tt == 0.0:
        return None
    disc = math.exp(-rr * tt)
    lower = disc * _intrinsic(kind, ff, kk)
    upper = disc * (ff if kind == "CE" else kk)
    if not lower < p < upper:
        return None

    def gap(s: float) -> float:
        val = black76_price(kind, ff, kk, tt, s, rr)
        assert val is not None
        return val - p

    return _brent(gap, IV_LOW, IV_HIGH)
