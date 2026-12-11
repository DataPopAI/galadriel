"""Position management rules shared by the PAPER supervisor (agents/supervisor.py) and the SIM tracker
(engine/plumbing/opportunities.py): one rule set, so the replay grades the same trade the agents manage.

Owner 2026-12-07 19:26: research how quant firms / institutions place and move stops; deploy a mathematically
grounded rule for moving a stop to breakeven. Research and reasoning: docs/ORCHESTRATOR.md §3.

* The stop is on the INDEX (futures) price, where the thesis is wrong: the strategy's level ∓ a volatility
  buffer, and never inside the noise band (``NOISE_ATR`` × ATR from entry). Stop orders cluster just beyond
  levels (Osler, NY Fed SR 125 / 150), so the buffer scales with volatility. The option-bid stop is only a
  catastrophic backstop (``opt.PREMIUM_STOP_PCT``): on 2026-12-07 a premium stop at a 5 % floor, half of which
  the spread used up at the fill, stopped trades in 20 s – 2 min while the index never reached the level.
* Breakeven at +``BE_R`` × R (R = entry to the initial index stop): the stop moves to entry + costs. At +1R the
  breakeven stop is exactly 1R below price — the distance the entry stop was set at to sit outside the noise —
  so a noise stop-out is no more likely than at entry, and the worst case falls from −1R to ≈ 0 (costs paid).
  With zero drift, P(+a before −b) = b / (a + b) (gambler's ruin; Glynn & Iglehart 1995), and by the optional
  stopping theorem no stopping rule changes expected P&L on a martingale (Kaminski & Lo 2014: stops add value
  only with momentum). The rule caps loss; it does not create edge — the edge has to come from the entry.
* T1 (the plan target, ≥ MIN_RR × R): sell half (≥ 2 lots); the runner trails the best index price by
  k × ATR (3 → 2 from 2R / 4 ATR → 1.5 from 4R; LeBeau chandelier), never below breakeven; all out at T2.
  One lot: all out at T1, except the trap reversals, whose single lot runs on the trail (runner_exit.py).
* Stops only ever tighten. Nothing here reacts to an agent's opinion.

Every value is provisional (OPEN_VALUES): measure MAE / MFE of PAPER trades and refit after the PAPER month.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from engine.strat.runner_exit import RUNNER_STRATEGIES, trail_mult

__all__ = [
    "BE_R",
    "NOISE_ATR",
    "STOP_ATR_BUFFER",
    "T2_MULT",
    "Action",
    "breakeven_pts",
    "index_stop",
    "new_position_state",
    "step",
]

NOISE_ATR = 1.5  # the initial index stop is never closer than this × ATR(14, 1-min) to entry
STOP_ATR_BUFFER = 0.5  # beyond the level by max(STOP_BUFFER_PTS, this × ATR)
STOP_BUFFER_PTS = 5.0
BE_R = 1.0  # move the stop to breakeven (+ costs) once the index has gone this many R in favour
T2_MULT = 2.0  # T2 at least this × the T1 distance when the strategy states no farther target
MIN_MOVE_PTS = 0.5  # a protective stop change smaller than this is not an event


@dataclass(frozen=True)
class Action:
    kind: str  # HOLD | PROTECT | PARTIAL_EXIT | CLOSE
    reason: str = ""
    stop_fut: float | None = None


def index_stop(side: str, fut: float, level: float | None, atr: float | None, fallback_pts: float) -> float:
    """The initial index stop: beyond the strategy's level by a volatility buffer, never inside the noise band.
    ``fallback_pts``: distance used when the strategy names no level."""
    up = 1.0 if side == "CE" else -1.0
    a = float(atr) if atr and atr > 0 else 0.0
    if level is not None:
        stop = float(level) - up * max(STOP_BUFFER_PTS, STOP_ATR_BUFFER * a)
    else:
        stop = fut - up * fallback_pts
    if a > 0 and (fut - stop) * up < NOISE_ATR * a:
        stop = fut - up * NOISE_ATR * a
    return round(stop, 2)


def breakeven_pts(cost_per_unit: float, spread: float, delta: float) -> float:
    """Index points that pay the round-trip costs and the spread: entry + this = premium breakeven."""
    d = max(abs(delta), 0.05)
    return round((max(cost_per_unit, 0.0) + max(spread, 0.0)) / d, 2)


def new_position_state(  # noqa: PLR0917
    side: str, entry_fut: float, stop_fut: float, t1_pts: float, t2_pts: float | None, lots: int,
    strategy: str | None, be_pts: float, backstop_premium: float | None,
) -> dict[str, Any]:  # fmt: skip
    """The management state of one position (stored with it, JSON-safe)."""
    up = 1.0 if side == "CE" else -1.0
    risk = max(abs(entry_fut - stop_fut), 1e-6)
    t2 = max(float(t2_pts or 0.0), T2_MULT * t1_pts)
    return {
        "side": side, "entry_fut": round(entry_fut, 2), "stop_fut": round(stop_fut, 2),
        "stop_fut0": round(stop_fut, 2), "risk_pts": round(risk, 2), "be_pts": round(be_pts, 2),
        "t1_fut": round(entry_fut + up * t1_pts, 2), "t2_fut": round(entry_fut + up * t2, 2),
        "best_fut": round(entry_fut, 2), "be_done": False, "t1_done": False, "trail_k": None,
        "lots0": int(lots), "runner_one_lot": strategy in RUNNER_STRATEGIES,
        "backstop_premium": backstop_premium, "state": "OPEN",
    }  # fmt: skip


def _gain(m: Mapping[str, Any], fut: float) -> float:
    up = 1.0 if m["side"] == "CE" else -1.0
    return (fut - float(m["entry_fut"])) * up


def step(  # noqa: PLR0917
    m: dict[str, Any], fut: float | None, bid: float | None, atr: float | None, now: dt.datetime,
    hard_flat: dt.time, lots: int, opened: dt.datetime | None = None, time_stop_min: float | None = None,
    paid_premium: float | None = None, target_premium: float | None = None,
) -> Action:  # fmt: skip
    """One management step. Mutates ``m`` (best price, stop, flags); returns what the caller must do.

    Order (no confirmation delay on any stop, risk or hard-flat rule — the brief, §10): hard flat → index stop →
    premium backstop → T2 → T1 → breakeven → trail → time stop → HOLD."""
    if now.time() >= hard_flat:
        return Action("CLOSE", "HARD_FLAT")
    if fut is None:
        if bid is not None and m.get("backstop_premium") is not None and bid <= float(m["backstop_premium"]):
            return Action("CLOSE", "PREMIUM_BACKSTOP")
        return Action("HOLD", "NO_INDEX_PRICE")
    up = 1.0 if m["side"] == "CE" else -1.0
    stop = float(m["stop_fut"])
    if (fut - stop) * up <= 0:
        if m.get("t1_done"):
            return Action("CLOSE", "TRAIL")
        return Action("CLOSE", "BREAKEVEN_STOP" if m.get("be_done") else "STOP")
    if bid is not None and m.get("backstop_premium") is not None and bid <= float(m["backstop_premium"]):
        return Action("CLOSE", "PREMIUM_BACKSTOP")
    best = float(m["best_fut"])
    best = max(best, fut) if up > 0 else min(best, fut)
    m["best_fut"] = round(best, 2)
    if m.get("t1_done") and (fut - float(m["t2_fut"])) * up >= 0:
        return Action("CLOSE", "TARGET2")
    t1_hit = (fut - float(m["t1_fut"])) * up >= 0 or (
        target_premium is not None and bid is not None and bid >= float(target_premium)
    )
    if not m.get("t1_done") and t1_hit:
        m["t1_done"] = True
        _to_breakeven(m)
        if lots >= 2:
            m["state"] = "PARTIAL_EXIT"
            return Action("PARTIAL_EXIT", "TARGET1", float(m["stop_fut"]))
        if not m.get("runner_one_lot"):
            return Action("CLOSE", "TARGET")
        m["state"] = "PROTECTING"
        return Action("PROTECT", "TARGET1_RUNNER", float(m["stop_fut"]))
    gain = _gain(m, best)
    moved = False
    if not m.get("be_done") and gain >= BE_R * float(m["risk_pts"]):
        moved = _to_breakeven(m)
    if m.get("t1_done") and atr is not None and atr > 0:
        k = trail_mult(gain / float(m["risk_pts"]), gain / atr)
        m["trail_k"] = k
        trail = best - up * k * atr
        if (trail - float(m["stop_fut"])) * up >= MIN_MOVE_PTS:
            m["stop_fut"] = round(trail, 2)
            moved = True
    if moved:
        m["state"] = "PROTECTING"
        return Action("PROTECT", "TRAIL" if m.get("t1_done") else "BREAKEVEN", float(m["stop_fut"]))
    if (
        not m.get("t1_done") and time_stop_min is not None and opened is not None and paid_premium is not None
        and bid is not None and (now - opened).total_seconds() / 60 >= float(time_stop_min)
        and bid < float(paid_premium)
    ):  # fmt: skip
        return Action("CLOSE", "TIME_STOP")
    if m.get("state") == "OPEN":
        m["state"] = "HOLDING"
    return Action("HOLD")


def _to_breakeven(m: dict[str, Any]) -> bool:
    """Stop → entry + costs (index points); only ever tightens. True when it moved."""
    up = 1.0 if m["side"] == "CE" else -1.0
    be = float(m["entry_fut"]) + up * float(m.get("be_pts") or 0.0)
    m["be_done"] = True
    if (be - float(m["stop_fut"])) * up > 0:
        m["stop_fut"] = round(be, 2)
        return True
    return False
