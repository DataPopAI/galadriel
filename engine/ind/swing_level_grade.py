"""Grading swing support / resistance against what price did next (owner 2026-12-23 12:40: how accurate are the
levels of the 34 stocks without TBT, compared with the 15 that have it?).

A level is followed over the next ``horizon`` daily candles:

* **UNTESTED** — price never came within ``TOUCH_ATR`` daily ATRs of the zone.
* **HELD** — touched, then moved at least ``REACT_ATR`` ATRs away on the level's side (a support: up from its
  upper edge; a resistance: down from its lower edge) before two daily closes beyond it.
* **BROKE** — touched, then two consecutive daily closes beyond the zone (by more than ``TOUCH_ATR`` ATRs) before
  that reaction.
* **TESTED** — touched, neither within the horizon.

A stricter, symmetric test (``mode="first_passage"``): after the first touch, whichever comes first — a move of
``PASSAGE_ATR`` ATRs away on the level's side (HELD) or the same distance through it (BROKE); a day that does both
is AMBIGUOUS (daily candles cannot order them). The lenient test above favours HELD (half an ATR intraday against
two closes), so a line drawn anywhere "holds" often; the first-passage test is the one that separates levels from
arbitrary lines.

Hold rate = HELD / (HELD + BROKE). A placebo line ``PLACEBO_ATR`` ATRs nearer the price than each real level (same
side, no level there) is graded the same way, so the edge over chance is visible: a support or resistance that
holds no more often than an arbitrary line at a similar distance carries no information.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

TOUCH_ATR = 0.1
REACT_ATR = 0.5
BREAK_CLOSES = 2
PLACEBO_ATR = 0.75
PASSAGE_ATR = 1.0


def first_passage(
    role: str, low: float, high: float, forward: Sequence[Mapping[str, Any]], atr: float,
) -> str:  # fmt: skip
    """After the first touch: a ``PASSAGE_ATR`` move away (HELD) or through (BROKE), whichever comes first."""
    tol, k = TOUCH_ATR * atr, PASSAGE_ATR * atr
    touched = False
    for d in forward:
        h, lo = float(d["h"]), float(d["l"])
        if not touched:
            touched = lo <= high + tol if role == "SUPPORT" else h >= low - tol
            if not touched:
                continue
        away = h >= high + k if role == "SUPPORT" else lo <= low - k
        through = lo <= low - k if role == "SUPPORT" else h >= high + k
        if away and through:
            return "AMBIGUOUS"
        if away:
            return "HELD"
        if through:
            return "BROKE"
    return "TESTED" if touched else "UNTESTED"


def grade(
    role: str, low: float, high: float, forward: Sequence[Mapping[str, Any]], atr: float,
) -> str:  # fmt: skip
    """The outcome of one zone over the forward daily candles (oldest first)."""
    tol, react = TOUCH_ATR * atr, REACT_ATR * atr
    touched, beyond = False, 0
    for d in forward:
        h, lo, c = float(d["h"]), float(d["l"]), float(d["c"])
        if role == "SUPPORT":
            if not touched and lo <= high + tol:
                touched = True
            if not touched:
                continue
            if h >= high + react and beyond < BREAK_CLOSES:
                return "HELD"
            beyond = beyond + 1 if c < low - tol else 0
        else:
            if not touched and h >= low - tol:
                touched = True
            if not touched:
                continue
            if lo <= low - react and beyond < BREAK_CLOSES:
                return "HELD"
            beyond = beyond + 1 if c > high + tol else 0
        if beyond >= BREAK_CLOSES:
            return "BROKE"
    return "TESTED" if touched else "UNTESTED"


def grade_levels(
    levels: Sequence[Mapping[str, Any]], forward: Sequence[Mapping[str, Any]], atr: float, last: float,
    mode: str = "lenient",
) -> list[dict[str, Any]]:  # fmt: skip
    """Each level's outcome and its placebo's (``PLACEBO_ATR`` ATRs nearer the price, same width and side)."""
    fn = first_passage if mode == "first_passage" else grade
    out = []
    for z in levels:
        role, lo, hi = str(z["role"]), float(z["low"]), float(z["high"])
        shift = PLACEBO_ATR * atr * (1 if role == "SUPPORT" else -1)
        plo, phi = lo + shift, hi + shift
        placebo_ok = (phi < last) if role == "SUPPORT" else (plo > last)
        out.append({
            "role": role, "price": float(z["price"]), "strength": z.get("strength"), "score": z.get("score"),
            "outcome": fn(role, lo, hi, forward, atr),
            "placebo": fn(role, plo, phi, forward, atr) if placebo_ok else None,
        })  # fmt: skip
    return out


def summarise(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts, touch rate, hold rate and the placebo's hold rate."""

    def rate(key: str) -> tuple[int, int, float | None]:
        held = sum(r[key] == "HELD" for r in rows if r.get(key))
        broke = sum(r[key] == "BROKE" for r in rows if r.get(key))
        return held, broke, None if held + broke == 0 else round(100 * held / (held + broke), 1)

    n = len(rows)
    touched = sum(r["outcome"] != "UNTESTED" for r in rows)
    h, b, hr = rate("outcome")
    ph, pb, phr = rate("placebo")
    return {"levels": n, "touched_pct": None if not n else round(100 * touched / n, 1), "held": h, "broke": b,
            "hold_rate": hr, "placebo_held": ph, "placebo_broke": pb, "placebo_hold_rate": phr,
            "edge_pts": None if hr is None or phr is None else round(hr - phr, 1)}  # fmt: skip
