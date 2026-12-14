"""Market-structure concepts on CLOSED 5-minute futures bars (owner 2026-12-14 17:19: "Use BOS, CHoCH/MSS, FVG and order
blocks wherever required by any agent along with other existing concepts" — this replaces the 2026-12-12 20:45 rule
"do not build or use SMC concepts").

Definitions (deterministic, no look-ahead — a swing exists only once ``k`` closed bars on each side have printed, and a
break is counted only on a bar AFTER that confirmation):

* swing high / low: the Structure Engine's pivot (``engine.strat.dtme`` structure5 ``pivot_bars`` = 2);
* BOS (break of structure): a 5-minute CLOSE beyond the latest confirmed swing in the direction of the current
  structural trend (or the first break of the session);
* CHoCH (change of character): the first close beyond the latest confirmed swing AGAINST the current structural trend;
* MSS (market structure shift): a CHoCH made with displacement — the break bar closes ≥ ``displacement_atr5`` × ATR5
  beyond the swing, or the break leaves a fair value gap in its direction at least the buffer (0.3 × ATR5) wide;
* FVG (fair value gap): three bars where bar 1's high is below bar 3's low (bullish) / bar 1's low above bar 3's high
  (bearish); open until a later bar trades through its far edge (filled), mitigated when a later bar enters it;
* order blocks: ``engine.ind.anchors.order_blocks`` (the last opposite candle before an impulsive candle on volume;
  valid until a close through its far side) — the same blocks the S/R zones already use.

These are EVIDENCE for MRTIE's trend lifecycle and context for the agents; none of them is an order on its own.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from engine.ind.anchors import order_blocks
from engine.strat.dtme import DEFAULTS

__all__ = ["fvgs", "smc_state", "structure_events"]

PIVOT = int(DEFAULTS["structure5"]["pivot_bars"])
DISP_K = float(DEFAULTS["structure5"]["displacement_atr5"])
BUF_K = float(DEFAULTS["structure5"]["buffer_atr5_k"])  # an FVG counts as displacement from this size (× ATR5)


def _pivots(b: Sequence[Mapping[str, Any]], k: int) -> dict[int, list[tuple[str, int, float]]]:
    """Swings keyed by the index of the bar that CONFIRMS them (j + k): {i: [(HIGH|LOW, j, price)]}."""
    out: dict[int, list[tuple[str, int, float]]] = {}
    for j in range(k, len(b) - k):
        win = b[j - k : j + k + 1]
        if b[j]["h"] >= max(x["h"] for x in win) and b[j]["h"] > max(x["h"] for x in win[:k]):
            out.setdefault(j + k, []).append(("HIGH", j, float(b[j]["h"])))
        if b[j]["l"] <= min(x["l"] for x in win) and b[j]["l"] < min(x["l"] for x in win[:k]):
            out.setdefault(j + k, []).append(("LOW", j, float(b[j]["l"])))
    return out


def fvgs(b: Sequence[Mapping[str, Any]], atr5: float | None = None) -> list[dict[str, Any]]:
    """Every fair value gap with its state at the last bar: OPEN / MITIGATED (entered) / FILLED (traded through)."""
    out = []
    for i in range(2, len(b)):
        a, c = b[i - 2], b[i]
        for kind, lo, hi in (("BULLISH", float(a["h"]), float(c["l"])), ("BEARISH", float(c["h"]), float(a["l"]))):
            if hi <= lo:
                continue
            later = b[i + 1 :]
            if kind == "BULLISH":
                filled = any(float(x["l"]) <= lo for x in later)
                entered = any(float(x["l"]) < hi for x in later)
            else:
                filled = any(float(x["h"]) >= hi for x in later)
                entered = any(float(x["h"]) > lo for x in later)
            out.append({"kind": kind, "low": round(lo, 2), "high": round(hi, 2), "t": str(b[i - 1]["t"]),
                        "bar_index": i, "size_atr5": round((hi - lo) / atr5, 2) if atr5 else None,
                        "state": "FILLED" if filled else "MITIGATED" if entered else "OPEN"})  # fmt: skip
    return out


def structure_events(b: Sequence[Mapping[str, Any]], atr5: float | None = None,
                     k: int = PIVOT) -> tuple[list[dict[str, Any]], int]:  # fmt: skip
    """BOS / CHoCH / MSS events in order and the structural trend after the last bar (+1 / −1 / 0)."""
    piv = _pivots(b, k)
    # a gap counts as displacement only when it is at least the Structure Engine's volatility buffer wide
    gaps = {g["bar_index"]: g["kind"] for g in fvgs(b, atr5) if atr5 and (g["high"] - g["low"]) >= BUF_K * atr5}
    trend = 0
    hi: tuple[int, float] | None = None
    lo: tuple[int, float] | None = None
    hi_done = lo_done = False
    ev: list[dict[str, Any]] = []
    for i, x in enumerate(b):
        for kind, j, p in piv.get(i, []):
            if kind == "HIGH":
                hi, hi_done = (j, p), False
            else:
                lo, lo_done = (j, p), False
        c = float(x["c"])
        for sgn, sw, done in ((1, hi, hi_done), (-1, lo, lo_done)):
            if sw is None or done or (c - sw[1]) * sgn <= 0:
                continue
            name = "BOS" if trend in (0, sgn) else "CHOCH"
            disp = (atr5 is not None and (c - sw[1]) * sgn >= DISP_K * atr5) or \
                gaps.get(i) == ("BULLISH" if sgn > 0 else "BEARISH")  # fmt: skip
            e = {"kind": name, "direction": "BULLISH" if sgn > 0 else "BEARISH", "t": str(x["t"]), "bar_index": i,
                 "level": round(sw[1], 2), "swing_t": str(b[sw[0]]["t"]), "close": c, "displacement": bool(disp),
                 "mss": name == "CHOCH" and bool(disp)}  # fmt: skip
            ev.append(e)
            trend = sgn
            if sgn > 0:
                hi_done = True
            else:
                lo_done = True
    return ev, trend


def smc_state(b5: Sequence[Mapping[str, Any]], atr5: float | None) -> dict[str, Any]:
    """The current BOS / CHoCH / MSS, open FVGs and valid order blocks near price, and where price sits relative to
    them (``price_in``: a with-trend FVG / order block = a pullback into a zone the structure left behind)."""
    b: list[dict[str, Any]] = [{"t": str(x["t"]), "o": float(x["o"]), "h": float(x["h"]), "l": float(x["l"]),
                                "c": float(x["c"]), "v": float(x.get("v") or 0)} for x in b5]  # fmt: skip
    if len(b) < 3:
        return {"trend": None, "events": [], "fvg": [], "order_blocks": []}
    ev, trend = structure_events(b, atr5)
    px = b[-1]["c"]
    g = [x for x in fvgs(b, atr5) if x["state"] != "FILLED"]
    g.sort(key=lambda x: min(abs(px - x["low"]), abs(px - x["high"])))
    try:
        obs = order_blocks(b)
    except Exception:  # an order-block fault leaves the field empty, never stops MRTIE
        obs = []
    obs.sort(key=lambda x: min(abs(px - float(str(x["low"]))), abs(px - float(str(x["high"])))))
    last = {n: next((e for e in reversed(ev) if e["kind"] == n), None) for n in ("BOS", "CHOCH")}
    mss = next((e for e in reversed(ev) if e["mss"]), None)
    inside = []
    for z in g[:4]:
        if z["low"] <= px <= z["high"]:
            inside.append(f"{z['kind'].lower()} FVG {z['low']:.1f}–{z['high']:.1f}")
    for z in obs[:4]:
        zl, zh = float(str(z["low"])), float(str(z["high"]))
        if zl <= px <= zh:
            inside.append(f"{'demand' if z['kind'] == 'DEMAND' else 'supply'} order block {zl:.1f}–{zh:.1f}")
    return {
        "trend": {1: "BULLISH", -1: "BEARISH"}.get(trend), "last_bos": last["BOS"], "last_choch": last["CHOCH"],
        "last_mss": mss, "events": ev[-12:], "fvg": g[:6], "order_blocks": obs[:4], "price_in": inside,
        "atr5": None if atr5 is None or not math.isfinite(atr5) else round(atr5, 2),
    }  # fmt: skip
