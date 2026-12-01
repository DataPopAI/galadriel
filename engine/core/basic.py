"""Scalar helpers (FUNCTION_CATALOG §1).

Rule for every function here: absent or non-finite input gives ``None`` (null), never 0 and
never NaN. A consumer decides what null means for it (VAL); nothing is defaulted here.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Literal

__all__ = [
    "WeightsError",
    "assert_weights",
    "clamp",
    "finite",
    "norm_by_max",
    "safe_div",
    "spread_frac",
    "tanh_norm",
    "tick_align",
]

Num = float | int | None


def finite(x: Num) -> float | None:
    """``x`` as a float when it is a finite number; otherwise None."""
    if x is None or isinstance(x, bool):
        return None
    f = float(x)
    return f if math.isfinite(f) else None


def safe_div(a: Num, b: Num) -> float | None:
    """``a / b``; null when ``b == 0`` or either side is absent. Never 0, never NaN (Orderbook §6.9 R1)."""
    fa, fb = finite(a), finite(b)
    if fa is None or fb is None or fb == 0.0:
        return None
    return finite(fa / fb)


def clamp(x: Num, lo: float, hi: float) -> float | None:
    if lo > hi:
        raise ValueError(f"clamp: lo {lo} > hi {hi}")
    fx = finite(x)
    if fx is None:
        return None
    return min(max(fx, lo), hi)


def tanh_norm(x: Num, scale: Num) -> float | None:
    """``tanh(x / scale)`` for unbounded inputs; null if the scale is absent or not positive (Execution §3)."""
    fx, fs = finite(x), finite(scale)
    if fx is None or fs is None or fs <= 0.0:
        return None
    return math.tanh(fx / fs)


def norm_by_max(x: Num, xs: Sequence[Num]) -> float | None:
    """``x / max(xs)``; null when the maximum is not positive (all zero) or any value is absent."""
    fx = finite(x)
    vals = [finite(v) for v in xs]
    if fx is None or not vals or any(v is None for v in vals):
        return None
    m = max(v for v in vals if v is not None)
    return None if m <= 0.0 else fx / m


class WeightsError(ValueError):
    """A weight vector does not sum to 1. Raised at startup: a HALT, never a warning."""


def assert_weights(ws: Sequence[float], name: str, tol: float = 1e-9) -> None:
    """``|Σw − 1| < 1e-9`` and every weight non-negative, or startup fails (Indicators §11.A.1)."""
    if not ws:
        raise WeightsError(f"{name}: empty weight vector")
    if any(finite(w) is None or w < 0 for w in ws):
        raise WeightsError(f"{name}: weights must be finite and non-negative")
    total = math.fsum(ws)
    if abs(total - 1.0) >= tol:
        raise WeightsError(f"{name}: weights sum to {total!r}, not 1 within {tol}")


def spread_frac(bid: Num, ask: Num) -> float | None:
    """``(ask − bid) / mid``. The only spread function in the fund (Options §3.2).

    Null when either side is absent or not positive, or the quote is crossed.
    """
    fb, fa = finite(bid), finite(ask)
    if fb is None or fa is None or fb <= 0.0 or fa <= 0.0 or fa < fb:
        return None
    return (fa - fb) / ((fa + fb) / 2.0)


Rounding = Literal["down", "up", "nearest"]
_MODES = {"down": ROUND_FLOOR, "up": ROUND_CEILING, "nearest": ROUND_HALF_UP}


def tick_align(p: Num, tick: Num, mode: Rounding) -> float | None:
    """Align a price to the tick grid, in exact decimal arithmetic (Execution §8.5A).

    The caller picks the protective direction; it is never chosen here:
      long stop   -> "down"     (further from price — safer)
      long target -> "up"
      entry limit -> "nearest"
    ``tick`` comes from the symbol master and is never hardcoded.
    """
    fp, ft = finite(p), finite(tick)
    if fp is None or ft is None or ft <= 0.0:
        return None
    dp, dt = Decimal(repr(fp)), Decimal(repr(ft))
    steps = (dp / dt).quantize(Decimal(1), rounding=_MODES[mode])
    return float(steps * dt)
