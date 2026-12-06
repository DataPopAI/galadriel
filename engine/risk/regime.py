"""Size by market regime (owner 2026-12-06 12:03): a ranging day trades at half size instead of being blocked.

A D-shaped (balanced, rotational) profile is a ranging day: price rotates between the value-area edges and a
long option needs travel beyond its premium, so the registry's negative rule ``balanced_profile_long_premium``
blocked long premium on such days. Blocking removed every Dec 3 winner (the shape is read intraday and flips
D → B → b → P), so the rule is now a size multiplier — the same form as ``opt_vrp_timing`` (×0.5): the
system still trades the day, risking half. The multipliers stack (D day with high VRP → ×0.25).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

__all__ = ["D_DAY_SIZE_MULT", "apply_size_mult", "profile_shape", "regime_size_mult"]

D_DAY_SIZE_MULT = 0.5


def profile_shape(view: Mapping[str, Any]) -> str | None:
    """Today's profile shape from a view: the live view's ``ind_live.auction`` (tracker and agents alike)."""
    auc = ((view.get("ind_live") or {}).get("auction")) or {}
    s = auc.get("profile_shape")
    return None if s is None else str(s)


def regime_size_mult(view: Mapping[str, Any]) -> float:
    """×0.5 on a D-shaped (ranging) day, else ×1."""
    return D_DAY_SIZE_MULT if profile_shape(view) == "D" else 1.0


def apply_size_mult(lots: int, mult: float) -> int:
    """Scale lots down; a trade the full-size rule allows keeps at least one lot."""
    if lots < 1:
        return 0
    return max(1, math.floor(lots * mult + 1e-9))
