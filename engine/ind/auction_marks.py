"""Excess, poor highs / lows and failed auctions (owner 2026-12-19 20:03) — Market Profile auction marks for the S/R
battle engine.

* **Excess** at the session high (low): a tail of single prints — the part of the range at the extreme that only ONE
  1-minute bar traded through — at least ``EXCESS_ATR`` × ATR5 long. The other side stepped in hard: the auction ended
  there, a strong high (low).
* **Poor** high (low): two or more 1-minute bars ending within ``POOR_PTS`` of the extreme and no excess tail
  (< ``POOR_TAIL_ATR`` × ATR5) — an unfinished auction, often revisited.
* **Failed auction**: a 5-minute close beyond a reference extreme (previous day high / low, opening-range high / low
  of 09:15–09:45) and a close back inside within 2 candles — buyers (sellers) could not find acceptance there.
  The battle engine runs its reversal test on these references as pseudo-levels (families G / H).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["EXCESS_ATR", "POOR_PTS", "POOR_TAIL_ATR", "auction_refs", "extremes"]

EXCESS_ATR = 0.25
POOR_PTS = 2.0
POOR_TAIL_ATR = 0.1
OR_END_MIN = 30  # the opening range: the first 30 minutes (09:15–09:45)


def _tail(mins: Sequence[Mapping[str, Any]], top: bool) -> float:
    """Length of the single-print tail at the extreme: from the extreme to the nearest price two bars traded."""
    if len(mins) < 2:
        return 0.0
    if top:
        hs = sorted((float(m["h"]) for m in mins), reverse=True)
        return max(0.0, hs[0] - hs[1]) if len(hs) > 1 else 0.0
    ls = sorted(float(m["l"]) for m in mins)
    return max(0.0, ls[1] - ls[0]) if len(ls) > 1 else 0.0


def extremes(mins: Sequence[Mapping[str, Any]], atr5: float | None) -> dict[str, Any]:
    """Excess / poor at the session's high and low so far (closed 1-minute bars)."""
    closed = [m for m in mins if not m.get("forming") and m.get("h") is not None]
    if len(closed) < 5 or not atr5:
        return {}
    hi = max(float(m["h"]) for m in closed)
    lo = min(float(m["l"]) for m in closed)
    # the second-highest high among OTHER bars approximates where two bars traded (single prints above it)
    t_hi, t_lo = _tail(closed, True), _tail(closed, False)
    n_hi = sum(1 for m in closed if hi - float(m["h"]) <= POOR_PTS)
    n_lo = sum(1 for m in closed if float(m["l"]) - lo <= POOR_PTS)
    out = {"high": round(hi, 1), "low": round(lo, 1), "tail_high": round(t_hi, 1), "tail_low": round(t_lo, 1),
           "excess_high": t_hi >= EXCESS_ATR * atr5, "excess_low": t_lo >= EXCESS_ATR * atr5,
           "poor_high": n_hi >= 2 and t_hi < POOR_TAIL_ATR * atr5,
           "poor_low": n_lo >= 2 and t_lo < POOR_TAIL_ATR * atr5}  # fmt: skip
    return out


def auction_refs(
    mins: Sequence[Mapping[str, Any]], pdh: float | None, pdl: float | None, atr5: float | None
) -> list[dict[str, Any]]:
    """Reference extremes as narrow pseudo-levels for the failed-auction test: previous day high / low and the opening
    range's high / low once the range is complete."""
    half = max(3.0, 0.1 * (atr5 or 0.0))
    refs: list[dict[str, Any]] = []
    for lid, px in (("AUC_PDH", pdh), ("AUC_PDL", pdl)):
        if px is not None:
            refs.append({"id": lid, "price": px, "low": px - half, "high": px + half, "state": "ACTIVE",
                         "label": "previous day high" if lid.endswith("H") else "previous day low"})  # fmt: skip
    closed = [m for m in mins if not m.get("forming") and m.get("h") is not None]
    if len(closed) > OR_END_MIN:
        orb = closed[:OR_END_MIN]
        orh, orl = max(float(m["h"]) for m in orb), min(float(m["l"]) for m in orb)
        refs += [{"id": "AUC_ORH", "price": orh, "low": orh - half, "high": orh + half, "state": "ACTIVE",
                  "label": "opening-range high"},
                 {"id": "AUC_ORL", "price": orl, "low": orl - half, "high": orl + half, "state": "ACTIVE",
                  "label": "opening-range low"}]  # fmt: skip
    return refs
