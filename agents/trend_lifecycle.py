"""Daily trend and real-time trend-lifecycle intelligence (owner 2026-12-12 17:08: "make the 5-minute and 15-minute
futures structure the backbone of the daily trend assessment, with 1-minute orderflow determining immediate pressure
… The system should never confuse an immediate bearish move with a bearish trend for the day").

Three independent classifications, for two horizons that are kept apart:

  DAY TREND (backbone: 5- and 15-minute futures structure; the previous sessions as a prior)
    A. direction  BULLISH / NEUTRAL / BEARISH
    B. strength   VERY_STRONG / STRONG / MODERATE / WEAK / NONE
    C. health     ACCELERATING / CONTINUING / SLOWING / FADING / EXHAUSTED / REVERSING / CONSOLIDATING
  IMMEDIATE PRESSURE (1-minute order flow) — BUYING / SELLING / BALANCED, with its relation to the day trend:
    WITH_TREND, PULLBACK (against the day trend, structure intact), COUNTER_TREND_THREAT (against it and the
    day trend's health is FADING / REVERSING), NO_DAY_TREND.

Formulas (closed bars only; a missing input is left out and the coverage reported):
* Day direction score D_day ∈ [−1, 1], weighted mean of
  - structure 0.30: confirmed swings on 15-minute (k = 1) and 5-minute (k = 2) bars: +1 for higher highs AND higher
    lows, +0.5 for one of them, mirrored, mean of the two timeframes;
  - displacement 0.20: clip((close − session open) / (0.5·ATR_d));
  - VWAP persistence 0.20: 2·(share of 5-minute closes above the running VWAP) − 1;
  - 15-minute EMA slope 0.15: clip((EMA8₁₅ now − EMA8₁₅ three bars ago) / (0.15·ATR_d)), EMAs warmed on the previous
    session's closes;
  - previous sessions 0.15: the direction engine's multi-day group (agents/direction.py).
* Direction with hysteresis (the core rule): it becomes BULLISH at D_day ≥ +0.30 (not before two complete 15-minute
  bars, 09:45 — until then the direction engine's early read stands alone); once BULLISH it stays BULLISH until BOTH
  D_day ≤ +0.05 AND the 5-minute structure breaks (a 5-minute close below the last confirmed 5-minute higher low, or a
  15-minute close below the last confirmed 15-minute low) — then NEUTRAL — or the whole score reverses (D_day ≤ −0.30,
  which needs displacement, VWAP persistence and the 15-minute slope to turn, not one fast minute) — then BEARISH. A
  sharp 1-minute sell-off that breaks no 5-/15-minute structure is IMMEDIATE pressure, never a change of the day's
  direction. Mirrored for BEARISH.
* Strength S = |D_day| · (0.5 + 0.5·ER₅) (ER₅ = Kaufman efficiency of the session's 5-minute closes): VERY_STRONG
  ≥ 0.70,
  STRONG ≥ 0.50, MODERATE ≥ 0.30, WEAK ≥ 0.15, else NONE (and NONE whenever the direction is NEUTRAL).
* Health (relative to the day trend's direction u = ±1; precedence top-down):
  - REVERSING   — the 5-minute structure broke against the trend AND price is back through VWAP AND immediate pressure
                  is against it;
  - EXHAUSTED   — extension ≥ 0.6·ATR_d from VWAP AND (a delta divergence: a new extreme with a lower delta share than
                  the leg before, OR a climax bar: volume ≥ 2× its clock slot with the close in the bar's back half)
                  AND momentum decelerating (a < 0.6);
  - FADING      — recent momentum ≤ 0 in the trend direction AND the pullback ≥ 50 % of the last leg, structure intact;
  - CONSOLIDATING — the last 6 five-minute bars' range ≤ 0.6× the session's mean bar range and the pullback < 38.2 %;
  - ACCELERATING — a ≥ 1.5 AND the last 3 bars' mean range ≥ 1.2× the session's AND delta with the trend;
  - SLOWING     — 0 < a < 0.6 (still moving, decelerating) or delta share turned against the trend;
  - CONTINUING  — otherwise.
  a = slope of the last 6 five-minute closes / slope of the 6 before (both in the trend direction; OLS slopes).
* Immediate pressure P ∈ [−1, 1], mean of: the last 5 one-minute bars' delta share / 0.15 (exchange delta; bulk volume
  classification when absent), their return / (1.5·ATR₁), and order-flow imbalance (Cont, Kukanov & Stoikov 2014:
  price change is linear in OFI / depth) as tanh(OFI / median |OFI| of the session) when the order book publishes it.
  BUYING ≥ +0.25, SELLING ≤ −0.25, else BALANCED.
All thresholds are research defaults (OPEN_VALUES), checked on history by tools/trend_lifecycle_backtest.py.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

from agents.daytype import bars5, ema
from engine.strat.dtme import confirmed_swings

__all__ = ["TrendLifecycle", "bars_n", "day_trend", "immediate_pressure"]

W = {"structure": 0.30, "displacement": 0.20, "vwap": 0.20, "ema15": 0.15, "prior": 0.15}
ENTER, EXIT = 0.30, 0.05
MIN_15M = 2  # complete 15-minute bars before the day may leave NEUTRAL (09:45)
STRENGTH = ((0.70, "VERY_STRONG"), (0.50, "STRONG"), (0.30, "MODERATE"), (0.15, "WEAK"))
PRESSURE_BAND = 0.25


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def bars_n(b5: Sequence[Mapping[str, Any]], n: int) -> list[dict[str, Any]]:
    """Complete n×5-minute bars from closed 5-minute bars, anchored at 09:15 (n = 3 → 15-minute bars); a bucket is
    emitted only when all n of its 5-minute bars are present (no partial bar)."""
    groups: dict[int, list[Mapping[str, Any]]] = {}
    for b in b5:
        t: dt.datetime = b["t"]
        groups.setdefault(((t.hour * 60 + t.minute - 555) // 5) // n, []).append(b)
    out = []
    for k in sorted(groups):
        g = groups[k]
        if len(g) < n:
            continue
        out.append({"t": g[0]["t"], "o": float(g[0]["o"]), "h": max(float(x["h"]) for x in g),
                    "l": min(float(x["l"]) for x in g), "c": float(g[-1]["c"]),
                    "v": sum(float(x.get("v") or 0) for x in g),
                    "d": sum(float(x.get("d") or 0) for x in g)})  # fmt: skip
    return out


def _slope(ys: Sequence[float]) -> float:
    n = len(ys)
    if n < 2:
        return 0.0
    xm, ym = (n - 1) / 2, sum(ys) / n
    sxx = sum((i - xm) ** 2 for i in range(n))
    return sum((i - xm) * (y - ym) for i, y in enumerate(ys)) / sxx


def _struct(bars: Sequence[Mapping[str, Any]], k: int) -> tuple[float | None, float | None, float | None]:
    """(structure score, last confirmed swing low, last confirmed swing high)."""
    sb = [{"t": str(b["t"]), "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]} for b in bars]
    hs, ls = confirmed_swings(sb, k)
    lo = ls[-1][1] if ls else None
    hi = hs[-1][1] if hs else None
    if len(hs) < 2 or len(ls) < 2:
        return None, lo, hi
    hh, hl = hs[-1][1] > hs[-2][1], ls[-1][1] > ls[-2][1]
    lh, ll = hs[-1][1] < hs[-2][1], ls[-1][1] < ls[-2][1]
    s = 1.0 if hh and hl else -1.0 if lh and ll else 0.5 if (hh or hl) and not (lh or ll) else \
        -0.5 if (lh or ll) and not (hh or hl) else 0.0  # fmt: skip
    return s, lo, hi


def _share(bars: Sequence[Mapping[str, Any]]) -> float | None:
    v = sum(float(b.get("v") or 0) for b in bars)
    if v <= 0:
        return None
    if any(b.get("d") for b in bars):
        return sum(float(b.get("d") or 0) for b in bars) / v
    if all(b.get("bvc_buy") is not None for b in bars):
        return 2 * sum(float(b["bvc_buy"]) for b in bars) / v - 1
    return None


def immediate_pressure(
    b1: Sequence[Mapping[str, Any]], ofi: float | None = None, ofi_scale: float | None = None
) -> dict[str, Any]:
    """1-minute order-flow pressure (module docstring)."""
    last = [b for b in b1 if not b.get("forming")][-5:]
    parts: dict[str, float | None] = {"delta": None, "return": None, "ofi": None}
    if len(last) >= 3:
        sh = _share([{**b, "d": b.get("delta", b.get("d"))} for b in last])
        parts["delta"] = None if sh is None else _clip(sh / 0.15)
        trs = [float(b["h"]) - float(b["l"]) for b in b1[-15:] if not b.get("forming")]
        atr1 = sum(trs) / len(trs) if trs else 0.0
        if atr1 > 0:
            parts["return"] = _clip((float(last[-1]["c"]) - float(last[0]["o"])) / (1.5 * atr1))
    if ofi is not None and ofi_scale:
        parts["ofi"] = math.tanh(ofi / ofi_scale)
    vals = [v for v in parts.values() if v is not None]
    p = sum(vals) / len(vals) if vals else None
    lab = (
        "UNKNOWN" if p is None else "BUYING" if p >= PRESSURE_BAND else "SELLING" if p <= -PRESSURE_BAND else "BALANCED"
    )
    return {"score": None if p is None else round(p, 3), "pressure": lab,
            "parts": {k: None if v is None else round(v, 3) for k, v in parts.items()}}  # fmt: skip


def day_trend(  # noqa: PLR0917
    ctx: Mapping[str, Any],
    b5: Sequence[Mapping[str, Any]],
    vwap_running: Sequence[float | None],
    prior_score: float | None,
    prev_direction: str | None,
    pressure: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Direction, strength and health of the day's trend from 5-/15-minute structure (module docstring).
    ``vwap_running``: the session VWAP at each 5-minute close (same length as ``b5``)."""
    atr = _f(ctx.get("atr_d"))
    out: dict[str, Any] = {"direction": prev_direction or "NEUTRAL"}
    if len(b5) < 4 or not atr:
        out.update(strength="NONE", health="CONSOLIDATING" if b5 else "UNKNOWN", score=None, coverage=0.0,
                   why="fewer than 4 closed 5-minute bars or no daily ATR")  # fmt: skip
        return out
    b15 = bars_n(b5, 3)
    c5 = [float(b["c"]) for b in b5]
    s15, lo15, hi15 = _struct(b15, 1) if len(b15) >= 3 else (None, None, None)
    s5, lo5, hi5 = _struct(b5, 2)
    st = [x for x in (s15, s5) if x is not None]
    comp: dict[str, float | None] = {
        "structure": sum(st) / len(st) if st else None,
        "displacement": _clip((c5[-1] - float(b5[0]["o"])) / (0.5 * atr)),
        "vwap": None, "ema15": None, "prior": None if prior_score is None else _clip(prior_score),
    }  # fmt: skip
    vw = [v for v in vwap_running if v is not None]
    if len(vw) == len(c5):
        comp["vwap"] = 2 * sum(1 for c, v in zip(c5, vw, strict=True) if c > v) / len(c5) - 1
    if len(b15) >= 4:
        prior = [float(x) for x in ctx.get("prior_closes") or []]
        cl = [*prior[len(prior) % 3 + 2 :: 3], *(float(b["c"]) for b in b15)]  # the previous session's 15-min closes
        e_now, e_then = ema(cl, 8), ema(cl[:-3], 8)
        if e_now is not None and e_then is not None:
            comp["ema15"] = _clip((e_now - e_then) / (0.15 * atr))
    num = sum(W[k] * v for k, v in comp.items() if v is not None)
    den = sum(W[k] for k, v in comp.items() if v is not None)
    d = num / den if den else 0.0
    path = sum(abs(c5[i] - c5[i - 1]) for i in range(1, len(c5))) + abs(c5[0] - float(b5[0]["o"]))
    er5 = abs(c5[-1] - float(b5[0]["o"])) / path if path > 0 else 0.0
    # direction with hysteresis: only a 5-/15-minute structure break (and a weak score) ends a day trend
    prev = prev_direction or "NEUTRAL"
    broke_dn = (lo5 is not None and c5[-1] < lo5) or (lo15 is not None and b15 and b15[-1]["c"] < lo15)
    broke_up = (hi5 is not None and c5[-1] > hi5) or (hi15 is not None and b15 and b15[-1]["c"] > hi15)
    if prev == "BULLISH":  # ends only on a structure break with a weak score, or a full reversal of the score
        direc = "BEARISH" if d <= -ENTER else "NEUTRAL" if d <= EXIT and broke_dn else "BULLISH"
    elif prev == "BEARISH":
        direc = "BULLISH" if d >= ENTER else "NEUTRAL" if d >= -EXIT and broke_up else "BEARISH"
    elif len(b15) < MIN_15M:  # the day's direction needs 5-/15-minute structure: none before 09:45
        direc = "NEUTRAL"
    else:
        direc = "BULLISH" if d >= ENTER else "BEARISH" if d <= -ENTER else "NEUTRAL"
    u = 1.0 if direc == "BULLISH" else -1.0 if direc == "BEARISH" else 0.0
    s = abs(d) * (0.5 + 0.5 * er5)
    strength = "NONE" if u == 0 else next((name for th, name in STRENGTH if s >= th), "NONE")
    # health
    rng = [float(b["h"]) - float(b["l"]) for b in b5]
    mean_rng = sum(rng) / len(rng)
    rec, pri = c5[-6:], c5[-12:-6]
    s_rec, s_pri = _slope(rec) * (u or 1), _slope(pri) * (u or 1) if len(pri) >= 3 else None
    a = None if s_pri is None or s_pri <= 0 else s_rec / s_pri
    ext = None if not vw else (c5[-1] - vw[-1]) * (u or 1) / atr
    leg_ext = max(c5) if u > 0 else min(c5)
    i_ext = c5.index(leg_ext)
    leg_start = (min(c5[: i_ext + 1]) if u > 0 else max(c5[: i_ext + 1])) if i_ext > 0 else float(b5[0]["o"])
    leg = abs(leg_ext - leg_start)
    pull = abs(leg_ext - c5[-1]) / leg if leg > 0 else 0.0
    sh_rec, sh_pri = _share(b5[-6:]), _share(b5[-12:-6]) if len(b5) >= 12 else None
    div = sh_rec is not None and sh_pri is not None and i_ext >= len(c5) - 3 and (sh_rec - sh_pri) * u < 0
    slots = ctx.get("slot_vol") or {}
    lb = b5[-1]
    base = _f(slots.get(lb["t"].strftime("%H:%M")))
    clv = (float(lb["c"]) - float(lb["l"])) / (float(lb["h"]) - float(lb["l"])) if lb["h"] > lb["l"] else 0.5
    climax = base is not None and base > 0 and float(lb.get("v") or 0) >= 2 * base and ((clv < 0.5) if u > 0 else
                                                                                      (clv > 0.5))  # fmt: skip
    p_against = pressure is not None and pressure.get("score") is not None and float(pressure["score"]) * u <= -0.25
    vw_back = bool(vw) and (c5[-1] - vw[-1]) * u < 0
    broke_against = broke_dn if u > 0 else broke_up if u < 0 else False
    if u == 0:
        health = "CONSOLIDATING" if mean_rng and sum(rng[-6:]) / len(rng[-6:]) <= 0.6 * mean_rng else "UNDEFINED"
    elif broke_against and vw_back and p_against:
        health = "REVERSING"
    elif ext is not None and ext >= 0.6 and (div or climax) and (a is not None and a < 0.6):
        health = "EXHAUSTED"
    elif s_rec <= 0 and pull >= 0.5:
        health = "FADING"
    elif sum(rng[-6:]) / len(rng[-6:]) <= 0.6 * mean_rng and pull < 0.382:
        health = "CONSOLIDATING"
    elif a is not None and a >= 1.5 and sum(rng[-3:]) / 3 >= 1.2 * mean_rng and (sh_rec or 0) * u > 0:
        health = "ACCELERATING"
    elif (a is not None and 0 < a < 0.6) or (sh_rec is not None and sh_rec * u < 0):
        health = "SLOWING"
    else:
        health = "CONTINUING"
    out.update({
        "direction": direc, "strength": strength, "health": health, "score": round(d, 3),
        "strength_value": round(s, 3), "er5": round(er5, 3),
        "components": {k: None if v is None else round(v, 3) for k, v in comp.items()},
        "coverage": round(den / sum(W.values()), 2),
        "health_inputs": {"accel_ratio": None if a is None else round(a, 2), "recent_slope": round(s_rec, 3),
                          "range_expansion": round(sum(rng[-3:]) / 3 / mean_rng, 2) if mean_rng else None,
                          "range_contraction": round(sum(rng[-6:]) / len(rng[-6:]) / mean_rng, 2) if mean_rng else None,
                          "structure_30m": _struct(bars_n(b5, 6), 1)[0] if len(b5) >= 18 else None,
                          "extension_atr": None if ext is None else round(ext, 3), "pullback_of_leg": round(pull, 3),
                          "delta_divergence": div, "climax_bar": climax, "structure_broken_against": broke_against,
                          "back_through_vwap": vw_back, "pressure_against": p_against},
        "levels": {"last_5m_swing_low": lo5, "last_5m_swing_high": hi5, "last_15m_swing_low": lo15,
                   "last_15m_swing_high": hi15},
        "bars": {"5m": len(b5), "15m": len(b15)},
    })  # fmt: skip
    return out


class TrendLifecycle:
    """Stateful per session: the day direction's hysteresis and the OFI scale (median |OFI| seen today)."""

    def __init__(self) -> None:
        self.day: dt.date | None = None
        self.direction: str | None = None
        self.ofi_abs: list[float] = []
        self.report: dict[str, Any] = {}
        self.last_bar: Any = None

    def update(  # noqa: PLR0917
        self,
        ctx: Mapping[str, Any],
        b1: Sequence[Mapping[str, Any]],
        now: dt.datetime,
        prior_score: float | None,
        ofi: float | None = None,
        b5: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if self.day != now.date():
            self.day, self.direction, self.ofi_abs, self.last_bar = now.date(), None, [], None
        if ofi is not None:
            self.ofi_abs = [*self.ofi_abs[-499:], abs(ofi)]
        scale = sorted(self.ofi_abs)[len(self.ofi_abs) // 2] if len(self.ofi_abs) >= 20 else None
        pr = immediate_pressure(b1, ofi, scale or None)
        closed = [b for b in b1 if not b.get("forming")]
        five = list(b5) if b5 is not None else bars5(closed, now)
        if five and five[-1]["t"] == self.last_bar and self.report:
            day = self.report.get("day") or {}
        else:
            self.last_bar = five[-1]["t"] if five else None
            vw: list[float | None] = []
            pv = vv = 0.0
            for b in five:
                pv += (float(b["h"]) + float(b["l"]) + float(b["c"])) / 3 * float(b.get("v") or 0)
                vv += float(b.get("v") or 0)
                vw.append(pv / vv if vv else None)
            day = day_trend(ctx, five, vw, prior_score, self.direction, pr)
            self.direction = day.get("direction")
        u = {"BULLISH": 1, "BEARISH": -1}.get(str(day.get("direction")), 0)
        ps = pr.get("score")
        if u == 0 or ps is None:
            rel = "NO_DAY_TREND" if u == 0 else "UNKNOWN"
        elif ps * u >= PRESSURE_BAND or abs(ps) < PRESSURE_BAND:
            rel = "WITH_TREND" if ps * u >= PRESSURE_BAND else "BALANCED"
        else:
            rel = "COUNTER_TREND_THREAT" if day.get("health") in ("FADING", "REVERSING") else "PULLBACK"
        self.report = {"ts": now.isoformat(timespec="seconds"), "day": day,
                       "immediate": {**pr, "relation_to_day": rel},
                       "summary": f"Day {day.get('direction')} {day.get('strength')} ({day.get('health')}); "
                                  f"immediate {pr.get('pressure')} — {rel.replace('_', ' ').lower()}"}  # fmt: skip
        return self.report
