"""Controlled 5-minute sessions for the S/R battle engine tests (synthetic, not market data)."""

from __future__ import annotations

import datetime as dt
from typing import Any

from engine.ind.touch_analysis import IST

T0 = dt.datetime(2026, 12, 17, 9, 15, tzinfo=IST)
SUP = {"id": "S-25900", "price": 25900.0, "low": 25897.5, "high": 25902.5, "role": "SUPPORT", "state": "TESTED",
       "flips": 0, "label": "S1", "score": 5.0}  # fmt: skip
RES = {"id": "R-26000", "price": 26000.0, "low": 25997.5, "high": 26002.5, "role": "RESISTANCE", "state": "TESTED",
       "flips": 0, "label": "R1", "score": 3.0}  # fmt: skip


def candle(  # noqa: PLR0917
    k: int, o: float, h: float, lo: float, c: float, delta: float, v: float = 5000.0,
    band_flow: tuple[float, float] | None = None, forming: bool = False,
) -> list[dict[str, Any]]:  # fmt: skip
    """One 5-minute candle (index k from 09:15) as five 1-minute bars: o → first extreme → second extreme → c.
    band_flow: (sold at bid, bought at ask) printed in the 5-point row at the candle's low (from above) / high."""
    up_first = c < o  # a red candle makes its high first
    path = [o, h if up_first else lo, lo if up_first else h, c, c]
    out = []
    for m in range(5):
        a, b = (path[m], path[m + 1]) if m < 4 else (c, c)
        out.append({"t": (T0 + dt.timedelta(minutes=5 * k + m)).isoformat(), "o": a, "h": max(a, b), "l": min(a, b),
                    "c": b, "v": v / 5, "delta": delta / 5, "cells": [], "forming": forming and m == 4})  # fmt: skip
    if band_flow is not None:
        row = (lo // 5) * 5 if c >= o or lo < o - 5 else (h // 5) * 5
        out[2]["cells"] = [[row, band_flow[0], band_flow[1], 0.0], [row + 5, band_flow[0] / 3, band_flow[1] / 3, 0.0],
                           [row + 10, 400.0, 400.0, 0.0], [row + 15, 400.0, 400.0, 0.0]]  # fmt: skip
    return out


def background(n: int = 12, base: float = 25950.0) -> list[dict[str, Any]]:
    """n quiet candles around ``base``: 10-point ranges, deltas alternating ±2000 (the delta scale)."""
    bars = []
    for k in range(n):
        o = base + (3 if k % 2 else -3)
        c = base - (3 if k % 2 else -3)
        bars += candle(k, o, max(o, c) + 3, min(o, c) - 3, c, 2000.0 if k % 2 == 0 else -2000.0)
    return bars
