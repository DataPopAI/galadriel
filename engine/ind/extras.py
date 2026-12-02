"""The registry's ``must_be_built`` fields owned by this desk: ``ib_range``, ``r1_return``, ``jump_stat``.

``jump_stat`` is the Lee & Mykland (2008) statistic on 1-minute log returns. The local volatility is
bipower variation over the previous ``K − 1`` returns (robust to the jump itself), and the critical
value is the Gumbel limit of the maximum over ``n`` observations. ``K = ⌈√(252 · n)⌉`` with ``n`` the
bars per session, the authors' recommendation. Returns that span a session boundary (the overnight gap)
are the caller's to exclude: they are not 1-minute returns. ``JUMP_ALPHA`` belongs to the registry entry
``flow_jump_followthrough``; this module publishes the statistic and the test, never a default alpha.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence

__all__ = ["ib_range", "jump_critical", "jump_flag", "jump_stat", "lm_window", "r1_return"]


def ib_range(bars: Sequence[tuple[int, float, float]], window_min: int) -> tuple[float, float] | None:
    """(ib_high, ib_low) over the first ``IB_WINDOW_MIN`` 1-minute bars; null until the last one closed.

    ``bars``: (minutes since open, high, low) of completed bars.
    """
    ib = [b for b in bars if b[0] < window_min]
    if not any(b[0] == window_min - 1 for b in ib):
        return None
    return max(b[1] for b in ib), min(b[2] for b in ib)


def r1_return(
    prev_close: float | None, price_at_0945: float | None, trailing_r1: Sequence[float], min_n: int
) -> tuple[float | None, float | None]:
    """(r1, r1_sigma): previous close → 09:45 simple return, and its trailing-session sample stdev."""
    r1 = None if not prev_close or price_at_0945 is None else price_at_0945 / prev_close - 1
    sig = statistics.stdev(trailing_r1) if len(trailing_r1) >= max(min_n, 2) else None
    return r1, sig


def lm_window(bars_per_session: int) -> int:
    return math.ceil(math.sqrt(252 * bars_per_session))


def jump_stat(returns: Sequence[float], k: int) -> float | None:
    """L for the latest return: r_t / σ̂_t, σ̂² = Σ|r_j||r_{j−1}| / (K − 2) over the K − 1 returns before it."""
    if len(returns) < k:
        return None
    prev = returns[-k:-1]
    bv = sum(abs(a) * abs(b) for a, b in zip(prev[1:], prev, strict=False)) / (k - 2)
    if bv <= 0:
        return None
    return returns[-1] / math.sqrt(bv)


def jump_critical(n: int) -> tuple[float, float]:
    """(C_n, S_n) of the Lee–Mykland maximum, n = observations in the test period."""
    c = math.sqrt(2 / math.pi)
    ln = math.log(n)
    cn = math.sqrt(2 * ln) / c - (math.log(math.pi) + math.log(ln)) / (2 * c * math.sqrt(2 * ln))
    sn = 1 / (c * math.sqrt(2 * ln))
    return cn, sn


def jump_flag(stat: float | None, n: int, alpha: float) -> bool | None:
    """Jump when (|L| − C_n)/S_n exceeds β* = −ln(−ln(1 − α)); null when L is null."""
    if stat is None:
        return None
    cn, sn = jump_critical(n)
    return (abs(stat) - cn) / sn > -math.log(-math.log(1 - alpha))
