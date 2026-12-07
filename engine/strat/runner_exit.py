"""Runner exit for trap reversals: scale out at the first target, trail the rest (owner 2026-12-06 11:03).

Why (the research, OPEN_VALUES "Trap-reversal exits"):

* A sweep's size is not known when it is entered. Stop orders cluster beyond levels and, once triggered,
  feed rapid self-reinforcing moves ("price cascades") that last longer than take-profit-driven reversals
  (Osler, NY Fed Staff Report 150, 2002/2005) — so some reversals run far, most do not. A fixed target
  cuts every big one at the same size as the small ones.
* Quant practice does not predict the size. It frames each trade with volatility-scaled barriers (profit,
  stop, time — López de Prado 2018, the triple-barrier method), takes part of the position at the first
  barrier, and lets the rest run on a volatility trail that only tightens once the move has proved
  persistent: LeBeau's chandelier exit hangs the stop a multiple of ATR from the best price and tightens it
  "when open profits reach twice your initial risk / four or more ATRs — the bigger the profit, the tighter
  the exit". Kaminski & Lo (2014): a trailing stop adds value exactly when moves are persistent (positive
  serial correlation) and costs return in a random walk — hence the second rule below: both arms are logged.
* The registry already holds this exit (``exit_runner_trail``: "tiered volatility trail on the runner",
  Execution §8.6A); it was never built in the PAPER simulation.

The rule (futures points; ATR = Wilder ATR(14) of 1-minute bars, the same one the location rule uses):

1. Before the first target nothing changes: premium stop, invalidation, the unpaid time stop, hard flat.
2. At the first target (the plan's target premium — max(15 pts, risk.MIN_RR 2 × stop distance), room-checked against
   the next opposing key level) sell ``floor(lots / 2)`` lots. The rest is the runner (all of it with 1 lot).
3. The runner's stop moves to the entry futures price (breakeven: it cannot turn into a loss on the
   underlying), then trails the best futures price since entry by k × ATR, ratcheting only in the trade's
   favour:  k = 3.0 below 2R and 4 ATR of open profit;  2.0 from 2R or 4 ATR;  1.5 from 4R.
   (R = the trade's initial risk in futures points, entry to invalidation.)
4. No time stop once the first target has paid; hard flat 15:15 still closes everything.

A small sweep ends at step 2/3 near breakeven on the runner and the scaled half is the profit; a big one is
held by the trail until the move stops. Every trade also records the fixed-target arm (all lots at the first
target) so the PAPER month shows which exit earns more — the trail stays only if it adds ≥ 0.3R per runner
(the registry's own falsification test).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["RUNNER_STRATEGIES", "describe", "runner_start", "runner_step", "scale_lots", "trail_mult"]

RUNNER_STRATEGIES = frozenset({"sweep_reversal", "trapped_reversal"})
TIGHTEN_R = (2.0, 4.0)  # open profit in R where the trail tightens (LeBeau: from twice the initial risk)
TIGHTEN_ATR = 4.0  # … or four ATRs of open profit
TRAIL_K = (3.0, 2.0, 1.5)  # ATR multiples: before 2R / 4 ATR, from 2R or 4 ATR, from 4R


def scale_lots(lots: int) -> int:
    """Lots sold at the first target: half, rounded down (0 with a single lot: it all runs)."""
    return max(0, int(lots) // 2)


def trail_mult(profit_r: float, profit_atr: float) -> float:
    if profit_r >= TIGHTEN_R[1]:
        return TRAIL_K[2]
    if profit_r >= TIGHTEN_R[0] or profit_atr >= TIGHTEN_ATR:
        return TRAIL_K[1]
    return TRAIL_K[0]


def runner_start(side: str, entry_fut: float, risk_pts: float, fut: float) -> dict[str, Any]:
    """The runner after the first target: stop at the entry futures price (breakeven), best = now."""
    up = 1.0 if side == "CE" else -1.0
    best = max(entry_fut, fut) if up > 0 else min(entry_fut, fut)
    return {"side": side, "entry_fut": entry_fut, "risk_pts": max(float(risk_pts), 1e-9), "stop_fut": entry_fut,
            "best_fut": best, "k": TRAIL_K[0]}  # fmt: skip


def runner_step(r: dict[str, Any], fut: float, atr: float | None) -> bool:
    """Advance the trail on a futures price; True when the runner must close (price at or through its stop).
    A null ATR keeps the last stop (never loosens it)."""
    up = 1.0 if r["side"] == "CE" else -1.0
    best = float(r["best_fut"])
    best = max(best, fut) if up > 0 else min(best, fut)
    r["best_fut"] = best
    if atr is not None and atr > 0:
        gain = (best - float(r["entry_fut"])) * up
        k = trail_mult(gain / float(r["risk_pts"]), gain / atr)
        r["k"] = k
        trail = best - up * k * atr
        stop = float(r["stop_fut"])
        r["stop_fut"] = max(stop, trail) if up > 0 else min(stop, trail)
    return (fut - float(r["stop_fut"])) * up <= 0


def describe(r: Mapping[str, Any]) -> str:
    return f"runner stop {float(r['stop_fut']):.1f} (best {float(r['best_fut']):.1f}, {float(r['k']):g}×ATR)"
