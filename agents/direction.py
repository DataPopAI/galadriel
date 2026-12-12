"""Market direction from the previous sessions and today's live data, from 09:15 (owner 2026-12-12 16:13: "Decide
direction of market by analyzing data from previous multiple day's and today's live data from all agents desks").

Every component is a number in [−1, +1] (+ = up), computed by a stated formula from data available at that moment
(no look-ahead). Components are grouped; a group's value is the mean of its PRESENT components (a missing one is left
out and reported, never counted as 0). The groups are combined with equal weights — the forecast-combination
literature finds equal weights hard to beat out of sample — except that the live group's weight grows from 0 at
09:15 to 2 by 09:45, so the previous sessions dominate the open and the day's own evidence dominates after it.

Groups and components (ATR_d = mean daily high–low range of the previous 14 sessions):
* MULTI-DAY (fixed before the open)
  - trend20  = clip((prev close − SMA20 of daily closes) / (2·ATR_d))
  - ret5     = clip((prev close − close 5 sessions earlier) / (2·ATR_d))
  - prev_clv = 2·(prev close − prev low) / (prev high − prev low) − 1      (where yesterday closed in its range)
  - value_migration = clip((prev POC − POC of the session before) / (0.5·ATR_d))
* OPENING (from the first print)
  - gap      = clip((today's open − prev close) / (0.5·ATR_d))
  - open_vs_value = +1 above the previous value area, −1 below it, inside: (open − prev POC) / (½ value-area width)
    clipped to ±0.5
* LIVE (each closed 5-minute bar; the desks' own data)
  - vwap     = clip((close − session VWAP) / (0.25·ATR_d))
  - ema5     = sign(EMA9₅ − EMA21₅) · min(1, |EMA9₅ − EMA21₅| / (0.1·ATR_d))
  - opening_range = +1 above the OR high, −1 below the OR low, inside: (close − OR mid) / (½ OR width)
  - delta    = clip(session delta / session volume / 0.10)  — the exchange's aggressor delta (Orderbook data);
    history uses bulk volume classification instead
  - options  = the chain buildup lean (Options data: each near-ATM leg's LTP × OI change, |ΔOI|-weighted)
  - futures_oi = LONG_BUILDUP +1, SHORT_COVERING +0.5, LONG_UNWINDING −0.5, SHORT_BUILDUP −1 (15-min futures buildup)
  - book     = clip(order-book imbalance I5 / 0.5)  (pending orders: weakest evidence, half weight)
  - desks    = the three specialist agents' weighted, confidence- and quality-scaled score

D = Σ_g w_g · mean(group g) / Σ_g w_g;  UP when D ≥ +0.25, DOWN when D ≤ −0.25, else NEUTRAL. The magnitude is
not a probability. Its hit rate is measured on history in tools/direction_backtest.py.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

from agents.daytype import ema

__all__ = ["THRESHOLD", "direction", "live_extras"]

THRESHOLD = 0.25
LIVE_RAMP_MIN = 30.0
OPEN = dt.time(9, 15)


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


def _mean(xs: Mapping[str, float | None]) -> float | None:
    v = [x for x in xs.values() if x is not None]
    return sum(v) / len(v) if v else None


def multi_day(ctx: Mapping[str, Any]) -> dict[str, float | None]:
    atr = _f(ctx.get("atr_d"))
    closes = [float(x) for x in ctx.get("daily_closes") or []]
    pc = _f(ctx.get("prev_close"))
    out: dict[str, float | None] = {"trend20": None, "ret5": None, "prev_clv": None, "value_migration": None}
    if not atr or pc is None:
        return out
    if len(closes) >= 20:
        out["trend20"] = round(_clip((pc - sum(closes[-20:]) / 20) / (2 * atr)), 3)
    if len(closes) >= 6:
        out["ret5"] = round(_clip((pc - closes[-6]) / (2 * atr)), 3)
    hi, lo = _f(ctx.get("prev_high")), _f(ctx.get("prev_low"))
    if hi is not None and lo is not None and hi > lo:
        out["prev_clv"] = round(2 * (pc - lo) / (hi - lo) - 1, 3)
    p1, p2 = _f(ctx.get("prev_poc")), _f(ctx.get("prev2_poc"))
    if p1 is not None and p2 is not None:
        out["value_migration"] = round(_clip((p1 - p2) / (0.5 * atr)), 3)
    return out


def opening(ctx: Mapping[str, Any], day_open: float | None) -> dict[str, float | None]:
    atr, pc = _f(ctx.get("atr_d")), _f(ctx.get("prev_close"))
    out: dict[str, float | None] = {"gap": None, "open_vs_value": None}
    if day_open is None or not atr or pc is None:
        return out
    out["gap"] = round(_clip((day_open - pc) / (0.5 * atr)), 3)
    vah, val, poc = _f(ctx.get("prev_vah")), _f(ctx.get("prev_val")), _f(ctx.get("prev_poc"))
    if vah is not None and val is not None and poc is not None and vah > val:
        if day_open > vah:
            out["open_vs_value"] = 1.0
        elif day_open < val:
            out["open_vs_value"] = -1.0
        else:
            out["open_vs_value"] = round(max(-0.5, min(0.5, (day_open - poc) / ((vah - val) / 2))), 3)
    return out


def live(
    ctx: Mapping[str, Any],
    b5: Sequence[Mapping[str, Any]],
    vwap: float | None,
    extras: Mapping[str, Any] | None = None,
) -> dict[str, float | None]:
    atr = _f(ctx.get("atr_d"))
    keys = ("vwap", "ema5", "opening_range", "delta", "options", "futures_oi", "book", "desks")
    out: dict[str, float | None] = dict.fromkeys(keys)
    ex = extras or {}
    if b5 and atr:
        c = float(b5[-1]["c"])
        if vwap is not None:
            out["vwap"] = round(_clip((c - vwap) / (0.25 * atr)), 3)
        closes = [*(float(x) for x in ctx.get("prior_closes") or []), *(float(b["c"]) for b in b5)]
        e9, e21 = ema(closes[-80:], 9), ema(closes[-80:], 21)
        if e9 is not None and e21 is not None and len(closes) >= 21:
            out["ema5"] = round(math.copysign(min(1.0, abs(e9 - e21) / (0.1 * atr)), e9 - e21), 3)
        k = int(ex.get("or_bars") or 1)
        if len(b5) > k:
            hi, lo = max(float(b["h"]) for b in b5[:k]), min(float(b["l"]) for b in b5[:k])
            w = hi - lo
            out["opening_range"] = 1.0 if c > hi else -1.0 if c < lo else (
                round((c - (hi + lo) / 2) / (w / 2), 3) if w > 0 else 0.0)  # fmt: skip
        vol = sum(float(b.get("v") or 0) for b in b5)
        d = sum(float(b.get("d") or 0) for b in b5)
        if vol > 0 and any(b.get("d") for b in b5):
            out["delta"] = round(_clip(d / vol / 0.10), 3)
        elif vol > 0 and all(b.get("bvc_buy") is not None for b in b5):
            share = sum(float(b["bvc_buy"]) for b in b5) / vol
            out["delta"] = round(_clip((2 * share - 1) / 0.10), 3)
    for key in ("options", "futures_oi", "book", "desks"):
        v = _f(ex.get(key))
        out[key] = None if v is None else round(_clip(v), 3)
    return out


def direction(  # noqa: PLR0917
    ctx: Mapping[str, Any],
    b5: Sequence[Mapping[str, Any]],
    vwap: float | None,
    now: dt.datetime | None,
    extras: Mapping[str, Any] | None = None,
    day_open: float | None = None,
) -> dict[str, Any]:
    """The market direction at ``now`` (module docstring)."""
    md = multi_day(ctx)
    op = opening(ctx, day_open if day_open is not None else (float(b5[0]["o"]) if b5 else None))
    lv = live(ctx, b5, vwap, extras)
    bk = lv.get("book")
    if bk is not None:
        lv["book"] = round(0.5 * bk, 3)  # pending orders: half weight
    mins = 0.0 if now is None else max(0.0, (now - dt.datetime.combine(now.date(), OPEN, now.tzinfo)).total_seconds()
                                       / 60)  # fmt: skip
    groups = {"multi_day": (1.0, _mean(md)), "opening": (1.0, _mean(op)),
              "live": (2.0 * min(1.0, mins / LIVE_RAMP_MIN), _mean(lv))}  # fmt: skip
    num = den = 0.0
    for w, v in groups.values():
        if v is not None and w > 0:
            num += w * v
            den += w
    comps = {**md, **op, **lv}
    present = [k for k, v in comps.items() if v is not None]
    d = num / den if den else None
    label = "UNKNOWN" if d is None else "UP" if d >= THRESHOLD else "DOWN" if d <= -THRESHOLD else "NEUTRAL"
    return {"score": None if d is None else round(d, 3), "direction": label, "components": comps,
            "groups": {g: {"weight": round(w, 2), "value": None if v is None else round(v, 3)}
                       for g, (w, v) in groups.items()},
            "coverage": round(len(present) / len(comps), 2), "missing": [k for k in comps if comps[k] is None],
            "threshold": THRESHOLD}  # fmt: skip


_FUT = {"LONG_BUILDUP": 1.0, "SHORT_COVERING": 0.5, "LONG_UNWINDING": -0.5, "SHORT_BUILDUP": -1.0}


def live_extras(view: Mapping[str, Any], reports: Mapping[str, Any] | None, desk_score: float | None) -> dict[str, Any]:
    """The desks' live inputs to ``direction`` from the live view and the agents' reports."""
    from engine.opt.buildup import chain_buildup  # noqa: PLC0415

    o = view.get("options") or {}
    cb = chain_buildup(o.get("rows") or [], _f((o.get("desk") or {}).get("atm_strike")))
    fb = (view.get("fut_buildup") or {}).get("15m") or {}
    imb = (view.get("orderbook") or {}).get("imbalance")
    i5 = _f(imb.get("I5")) if isinstance(imb, Mapping) else _f(imb)
    return {"options": cb.get("lean"), "futures_oi": _FUT.get(str(fb.get("class"))) if fb.get("significant") else
            (0.0 if fb else None), "book": None if i5 is None else i5 / 0.5,
            "desks": desk_score if reports else None}  # fmt: skip
