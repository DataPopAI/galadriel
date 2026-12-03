"""Major support and resistance from price history (owner request 2026-12-03; display only).

Swing pivots of ``SR_TF_MIN``-minute bars (aggregated from the 1-minute base, Orderbook §10) over the
last ``SR_LOOKBACK_SESSIONS`` sessions plus today, merged into zones ``SR_MERGE_PTS`` wide. A zone needs
``SR_MIN_TOUCHES`` pivots. Score = 0.6 · touches / max touches + 0.4 · traded volume across the zone /
max. Role is relative to the last price: below = SUPPORT, above = RESISTANCE. Every constant is
provisional. The zones are a chart layer: they never generate, size or veto a trade.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

__all__ = ["Bar", "aggregate", "major_sr", "pivots"]


@dataclass(frozen=True, slots=True)
class Bar:
    t: dt.datetime
    o: float
    h: float
    low: float
    c: float
    v: float


def aggregate(bars: Sequence[Bar], tf_min: int) -> list[Bar]:
    """1-minute bars → ``tf_min`` bars by aggregation only, aligned to the clock (09:15 is on every grid)."""
    if tf_min <= 1:
        return list(bars)
    out: list[Bar] = []
    key = None
    for b in sorted(bars, key=lambda x: x.t):
        m = b.t.hour * 60 + b.t.minute
        k = (b.t.date(), m - m % tf_min)
        if k != key:
            key = k
            out.append(
                Bar(b.t.replace(minute=k[1] % 60, hour=k[1] // 60, second=0, microsecond=0), b.o, b.h, b.low, b.c, b.v)
            )
        else:
            p = out[-1]
            out[-1] = Bar(p.t, p.o, max(p.h, b.h), min(p.low, b.low), b.c, p.v + b.v)
    return out


def pivots(bars: Sequence[Bar], n: int) -> list[tuple[float, str, dt.datetime]]:
    """Fractal swing points: a high (low) that is the extreme of the ``n`` bars on each side."""
    out = []
    for i in range(n, len(bars) - n):
        win = bars[i - n : i + n + 1]
        if bars[i].h >= max(b.h for b in win):
            out.append((bars[i].h, "H", bars[i].t))
        if bars[i].low <= min(b.low for b in win):
            out.append((bars[i].low, "L", bars[i].t))
    return out


def major_sr(  # noqa: PLR0917
    bars: Sequence[Bar],
    last: float | None,
    tf_min: int,
    pivot_n: int,
    merge_pts: float,
    min_touches: int,
    max_per_side: int,
) -> list[dict[str, Any]]:
    if last is None or not bars:
        return []
    agg = aggregate(bars, tf_min)
    pts = sorted(pivots(agg, pivot_n))
    clusters: list[list[tuple[float, str, dt.datetime]]] = []
    for p in pts:
        if clusters and p[0] - sum(x[0] for x in clusters[-1]) / len(clusters[-1]) <= merge_pts:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    zones: list[dict[str, Any]] = []
    for c in clusters:
        if len(c) < min_touches:
            continue
        px = [x[0] for x in c]
        lo, hi = min(px), max(px)
        mid = sum(px) / len(px)
        vol = sum(b.v for b in agg if b.low <= hi and b.h >= lo)
        zones.append({"price": round(mid, 2), "low": lo, "high": hi, "touches": len(c), "volume": vol,
                      "highs": sum(1 for x in c if x[1] == "H"), "lows": sum(1 for x in c if x[1] == "L"),
                      "last_touch": max(x[2] for x in c).isoformat()})  # fmt: skip
    if not zones:
        return []
    mt = max(z["touches"] for z in zones)
    mv = max(z["volume"] for z in zones) or 1.0
    for z in zones:
        z["score"] = round(0.6 * z["touches"] / mt + 0.4 * z["volume"] / mv, 4)
        z["role"] = "SUPPORT" if z["price"] < last else "RESISTANCE"
    out = []
    for role in ("SUPPORT", "RESISTANCE"):
        side = sorted((z for z in zones if z["role"] == role), key=lambda z: -z["score"])[:max_per_side]
        out.extend(side)
    return sorted(out, key=lambda z: -z["price"])
