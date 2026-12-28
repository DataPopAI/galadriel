"""Which side's option premiums are holding up — the watchlist's green **CE** / red **PE** (owner 2026-12-28).

From the stock's live option chain: the nearest expiry with at least ``MIN_DTE`` days left (the expiry the favourable
card trades), the ``WIDTH`` strikes either side of the at-the-money strike. For each side, the change in its total
premium today against yesterday's close (Fyers' per-leg ``ltpch``):

    side % = (Σ ltp / Σ (ltp − ltpch) − 1) × 100      over the side's legs in that window

The side whose premiums fall more (decay) — or rise less — is the weak side; the other is the strong side:
``CE`` when the call premiums hold up better by at least ``BAND_PP`` percentage points, ``PE`` when the puts do,
none (balanced) inside the band, so the letter does not flicker on noise. A sum, not an average of per-strike
percentages, so cheap far strikes cannot dominate.

What moves a premium: the stock's move (delta), changes in implied volatility (vega) and time decay (theta, which
takes from both sides). So "CE strong" mostly means the market priced calls up / puts down today — call buyers
gaining, call writers losing, put writers gaining. Analysis only: nothing here trades.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

WIDTH = 5  # strikes each side of the at-the-money strike
BAND_PP = 5.0  # percentage points between the sides before one is called strong
MIN_DTE = 2  # as engine/opt/swing_picks.FAST_MIN_DTE


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def side_change(strikes: Sequence[Mapping[str, Any]], spot: float, side: str, width: int = WIDTH) -> dict[str, Any]:
    """The side's premium now and at yesterday's close over the ``width`` strikes either side of the money."""
    rows = sorted((k for k in strikes if _f(k.get("strike")) is not None), key=lambda k: float(k["strike"]))
    if not rows or spot <= 0:
        return {"now": 0.0, "prev": 0.0, "legs": 0, "pct": None}
    atm = min(range(len(rows)), key=lambda i: abs(float(rows[i]["strike"]) - spot))
    now = prev = 0.0
    legs = 0
    for k in rows[max(0, atm - width) : atm + width + 1]:
        ltp, ch = _f(k.get(f"{side}_ltp")), _f(k.get(f"{side}_ltpch"))
        if ltp is None or ch is None or ltp <= 0 or ltp - ch <= 0:
            continue
        now += ltp
        prev += ltp - ch
        legs += 1
    return {"now": round(now, 2), "prev": round(prev, 2), "legs": legs,
            "pct": round((now / prev - 1) * 100, 2) if prev > 0 else None}  # fmt: skip


def premium_bias(snaps: Sequence[Mapping[str, Any]], today: dt.date) -> dict[str, Any] | None:
    """The stronger side for the stock's chain set (one snapshot per expiry), or None without a usable chain."""

    def exp_of(s: Mapping[str, Any]) -> dt.date | None:
        e = s.get("expiry")
        if isinstance(e, dt.date):
            return e
        try:
            return dt.date.fromisoformat(str(e)[:10])
        except ValueError:
            return None

    usable = sorted((s for s in snaps if exp_of(s) is not None), key=lambda s: exp_of(s) or today)
    snap = next((s for s in usable if ((exp_of(s) or today) - today).days >= MIN_DTE), None)
    spot = _f(snap.get("spot")) if snap else None
    if snap is None or not spot:
        return None
    ce = side_change(snap.get("strikes") or [], spot, "ce")
    pe = side_change(snap.get("strikes") or [], spot, "pe")
    if ce["pct"] is None or pe["pct"] is None or min(ce["legs"], pe["legs"]) < 3:
        return None
    diff = round(ce["pct"] - pe["pct"], 2)
    strong = "CE" if diff >= BAND_PP else "PE" if diff <= -BAND_PP else None
    return {"strong": strong, "ce_pct": ce["pct"], "pe_pct": pe["pct"], "diff": diff,
            "expiry": str(exp_of(snap)), "legs": ce["legs"] + pe["legs"], "ts": snap.get("ts")}  # fmt: skip
