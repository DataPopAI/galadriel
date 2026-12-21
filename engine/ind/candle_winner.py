"""Who won each 5-minute candle (owner 2026-12-21 12:38): the colour of a candle shows only where it closed against
where it opened; the order flow inside it shows who actually won. A green candle whose buyers were absorbed by passive
sellers (heavy buying, close in the lower part, or buying soaked up at the high) was won by the sellers; a red candle
whose selling was absorbed by passive buyers was won by the buyers. The chart draws each candle's border in the
winner's colour. Display only: no strategy reads it.

Decided once the candle has closed, from its own data only (never the next candle):

* **result** — where it closed in its range: close location ``cl = (close − low) ÷ (high − low)``; UP ≥ 0.6, DOWN
  ≤ 0.4, else FLAT;
* **effort** — aggressive delta (bought at the ask − sold at the bid): its share of the volume and its robust z against
  the 24 candles before (σ = 1.4826 · median |delta|, the S/R engine's scale); BUY / SELL beyond a 5 % share, strong
  at 15 % or |z| ≥ 1;
* **absorption at the extreme** (footprint) — ≥ 35 % of the candle's aggressive buying printed in the top 20 % of the
  range, the close below that zone and under 70 % of the range, the last minute's delta negative: buyers absorbed at
  the high (sellers win);
  the mirror for selling at the low.

| effort \\ result | UP | FLAT | DOWN |
|---|---|---|---|
| BUY | buyers (agree) | sellers if strong (absorbed), else even | sellers (buyers absorbed) |
| none | buyers (passive) | even | sellers (passive) |
| SELL | buyers (sellers absorbed) | buyers if strong, else even | sellers |

A candle with no recorded order flow (history, exchange-only minutes) is judged on its result alone and says so."""

from __future__ import annotations

import datetime as dt
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

UP_CL, DOWN_CL = 0.6, 0.4
SHARE_MIN, SHARE_STRONG, Z_STRONG = 0.05, 0.15, 1.0
EXTREME_FRAC, EXTREME_SHARE = 0.20, 0.35
Z_LOOKBACK = 24


def _bucket(t: dt.datetime, open_t: dt.time, tf: int) -> dt.datetime:
    base = t.replace(hour=open_t.hour, minute=open_t.minute, second=0, microsecond=0)
    k = int((t - base).total_seconds() // 60) // tf
    return base + dt.timedelta(minutes=k * tf)


def aggregate(bars: Sequence[Mapping[str, Any]], tf: int = 5, open_t: dt.time = dt.time(9, 15)) -> list[dict[str, Any]]:
    """Closed ``tf``-minute candles from the live view's 1-minute rows (``t``, o/h/l/c, v, delta, cells, forming)."""
    out: list[dict[str, Any]] = []
    for b in bars:
        if b.get("o") is None or b.get("c") is None:
            continue
        t = dt.datetime.fromisoformat(str(b["t"]))
        k = _bucket(t, open_t, tf)
        if out and out[-1]["t"] == k:
            c = out[-1]
            c["h"], c["l"], c["c"] = max(c["h"], float(b["h"])), min(c["l"], float(b["l"])), float(b["c"])
            c["v"] += float(b.get("v") or 0.0)
            c["minutes"] += 1
            c["forming"] = c["forming"] or bool(b.get("forming"))
        else:
            c = {"t": k, "o": float(b["o"]), "h": float(b["h"]), "l": float(b["l"]), "c": float(b["c"]),
                 "v": float(b.get("v") or 0.0), "delta": None, "cells": [], "last_delta": None, "minutes": 1,
                 "forming": bool(b.get("forming"))}  # fmt: skip
            out.append(c)
        if b.get("delta") is not None:
            c["delta"] = (c["delta"] or 0.0) + float(b["delta"])
            c["last_delta"] = float(b["delta"])
        c["cells"].extend(b.get("cells") or [])
    if out and (out[-1]["forming"] or out[-1]["minutes"] < tf):
        out.pop()  # only a completed candle is judged
    return out


def _sigma(prior: Sequence[float]) -> float | None:
    xs = [abs(x) for x in prior if x is not None]
    if len(xs) < 6:
        return None
    s = 1.4826 * statistics.median(xs)
    return s if s > 0 else None


def judge(c: Mapping[str, Any], prior_deltas: Sequence[float]) -> dict[str, Any]:
    h, lo, o, cl_px = float(c["h"]), float(c["l"]), float(c["o"]), float(c["c"])
    rng = h - lo
    cl = 0.5 if rng <= 0 else (cl_px - lo) / rng
    result = "UP" if cl >= UP_CL else "DOWN" if cl <= DOWN_CL else "FLAT"
    color = "GREEN" if cl_px > o else "RED" if cl_px < o else "DOJI"
    rec: dict[str, Any] = {"t": c["t"].isoformat(), "color": color, "cl": round(cl, 2), "result": result}
    d = c.get("delta")
    v = float(c.get("v") or 0.0)
    if d is None or v <= 0:
        winner = {"UP": "BUYERS", "DOWN": "SELLERS"}.get(result, "EVEN")
        rec |= {"winner": winner, "flow": False,
                "why": f"price only (no order flow recorded): closed at {cl:.0%} of its range"}  # fmt: skip
        return rec
    share = float(d) / v
    sig = _sigma(prior_deltas)
    z = float(d) / sig if sig else None
    effort = "BUY" if share >= SHARE_MIN else "SELL" if share <= -SHARE_MIN else "NONE"
    strong = abs(share) >= SHARE_STRONG or (z is not None and abs(z) >= Z_STRONG)
    rec |= {"flow": True, "delta": round(float(d)), "share": round(share, 3),
            "z": None if z is None else round(z, 2), "effort": effort, "strong": strong}  # fmt: skip
    dtxt = f"delta {float(d):+,.0f} ({share:+.0%} of volume{'' if z is None else f', z {z:+.1f}'})"
    # absorption at the extreme, from the footprint: [price low, sold at bid, bought at ask, unclassified]
    cells = [x for x in (c.get("cells") or []) if len(x) >= 3]
    buy_tot = sum(float(x[2]) for x in cells)
    sell_tot = sum(float(x[1]) for x in cells)
    top, bot = h - EXTREME_FRAC * rng, lo + EXTREME_FRAC * rng
    buy_top = sum(float(x[2]) for x in cells if float(x[0]) >= top)
    sell_bot = sum(float(x[1]) for x in cells if float(x[0]) <= bot)
    last = c.get("last_delta")
    if rng > 0 and buy_tot > 0 and buy_top / buy_tot >= EXTREME_SHARE and cl_px < top and last is not None \
            and last < 0 and cl < 0.7:  # fmt: skip
        rec |= {"winner": "SELLERS", "absorbed": "BUYERS",
                "why": f"buyers absorbed at the high: {buy_top / buy_tot:.0%} of the buying printed in the top "
                       f"{EXTREME_FRAC:.0%} of the range, closed below it, last minute's delta {last:+,.0f}; "
                       f"{dtxt}"}  # fmt: skip
        return rec
    if rng > 0 and sell_tot > 0 and sell_bot / sell_tot >= EXTREME_SHARE and cl_px > bot and last is not None \
            and last > 0 and cl > 0.3:  # fmt: skip
        rec |= {"winner": "BUYERS", "absorbed": "SELLERS",
                "why": f"sellers absorbed at the low: {sell_bot / sell_tot:.0%} of the selling printed in the bottom "
                       f"{EXTREME_FRAC:.0%} of the range, closed above it, last minute's delta {last:+,.0f}; "
                       f"{dtxt}"}  # fmt: skip
        return rec
    where = f"closed at {cl:.0%} of its range"
    if effort == "BUY" and result == "UP":
        w, why = "BUYERS", f"aggressive buying moved price up: {dtxt}, {where}"
    elif effort == "SELL" and result == "DOWN":
        w, why = "SELLERS", f"aggressive selling moved price down: {dtxt}, {where}"
    elif effort == "BUY" and result == "DOWN":
        w, why = "SELLERS", f"buyers absorbed by passive sellers: {dtxt} yet {where}"
    elif effort == "SELL" and result == "UP":
        w, why = "BUYERS", f"sellers absorbed by passive buyers: {dtxt} yet {where}"
    elif effort == "NONE":
        w = {"UP": "BUYERS", "DOWN": "SELLERS"}.get(result, "EVEN")
        why = f"no clear aggression ({dtxt}); {where}"
    elif strong:  # strong effort, no result: the aggressor was absorbed
        w = "SELLERS" if effort == "BUY" else "BUYERS"
        side = "buying" if effort == "BUY" else "selling"
        why = f"heavy {side} went nowhere (absorbed): {dtxt}, {where}"
    else:
        w, why = "EVEN", f"mild {'buying' if effort == 'BUY' else 'selling'} without progress: {dtxt}, {where}"
    rec |= {"winner": w, "why": why, "absorbed": "BUYERS" if "buyers absorbed" in why or (
        w == "SELLERS" and effort == "BUY") else "SELLERS" if w == "BUYERS" and effort == "SELL" else None}  # fmt: skip
    return rec


def winners(bars: Sequence[Mapping[str, Any]], tf: int = 5, open_t: dt.time = dt.time(9, 15)) -> list[dict[str, Any]]:
    """The winner of every completed ``tf``-minute candle of the session, oldest first."""
    candles = aggregate(bars, tf, open_t)
    out = []
    deltas: list[float] = []
    for c in candles:
        out.append(judge(c, deltas[-Z_LOOKBACK:]))
        if c.get("delta") is not None:
            deltas.append(float(c["delta"]))
    return out
