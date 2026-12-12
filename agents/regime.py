"""Deterministic market-regime classifier with probabilities (owner brief 2026-12-12 16:13, §2).

Six regimes: STRONG_BULL, STRONG_BEAR, RANGE, VOL_EXPANSION, COMPRESSION, TRANSITION. Several can be likely at once
(a bull trend with expanding volatility is normal); the report gives every probability and does not force one label
when they are spread out.

Inputs (each defined on closed bars; a missing input is left out and lowers the reported data quality):
* D ∈ [−1, 1] — the mean of the direction engine's score (agents/direction.py: previous sessions, the open, VWAP,
  5-minute EMAs, the opening range, executed delta / CVD, option-chain buildup, futures OI buildup, book imbalance, the
  desks) and the day-trend score from 5-/15-minute structure (agents/trend_lifecycle.py) — never 1-minute pressure.
* T ∈ [0, 1] — trend strength, mean of: Kaufman ER over 30 one-minute bars mapped (ER − 0.2)/0.3 → [0, 1]; |OLS
  t-stat| / 6; the session's 5-minute ER mapped the same way; |swing structure| (agents/trend.py parts); the day
  trend's strength value (agents/trend_lifecycle.py).
* V ∈ [−1, 1] — volatility state, mean of log₂ ratios clipped to ±1: today's range so far vs the Brownian expectation
  ATR_d·√(elapsed / 375 min); the last 15 one-minute true ranges vs the session's mean; realised σ of the last 30
  one-minute returns vs yesterday's; the last 15 minutes' volume vs the same clock slots' mean; ATM IV vs its value
  at the first reading today (÷ 5 %).
* B ∈ [0, 1] — balance, mean of: price inside yesterday's value area (1 / 0); 1 − ER₅; both opening-range sides
  traded (1 / 0); 1 − min(1, |price − VWAP| / (0.25·ATR_d)).
* U ∈ [0, 1] — disagreement: 1 − |mean of the signs of the direction components present|.

Scores (logits), then probabilities p = softmax:
  STRONG_BULL = 4·T·max(D, 0)·(1 − ½B)        STRONG_BEAR = 4·T·max(−D, 0)·(1 − ½B)
  RANGE       = 3·B·(1 − T)·(1 − ½Bk)          VOL_EXPANSION = 3·max(V, 0) + 1.5·Bk·(1 − B)
  COMPRESSION = 3·max(−V, 0)·(1 − T)·(1 − Bk)  TRANSITION  = 1 + 1.5·U
* Bk ∈ [0, 1] — breakout / breakdown behaviour: the share of the last three 5-minute closes accepted beyond the
  opening range (or yesterday's high / low when price is past it), either side.
Label: the most likely regime; MIXED (shown as TRANSITION with the top two) when its probability < 0.40.
Hysteresis (no flapping on a single bar): evaluated once per closed 5-minute bar; the label changes at once only when
the new regime leads the current one by ≥ 0.25, otherwise only after it has led by ≥ 0.10 on 2 consecutive bars.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

from agents.compat import REGIMES

__all__ = ["RegimeClassifier", "regime_inputs", "regime_probs"]

MIXED_BELOW = 0.40
SWITCH_NOW, SWITCH_LEAD, SWITCH_BARS = 0.25, 0.10, 2


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _l2(a: float | None, b: float | None) -> float | None:
    return None if not a or not b or a <= 0 or b <= 0 else _clip(math.log2(a / b))


def _mean(xs: Sequence[float | None]) -> float | None:
    v = [x for x in xs if x is not None]
    return sum(v) / len(v) if v else None


def regime_inputs(  # noqa: PLR0917
    ctx: Mapping[str, Any],
    b1: Sequence[Mapping[str, Any]],
    b5: Sequence[Mapping[str, Any]],
    vwap: float | None,
    dir_report: Mapping[str, Any],
    trend: Mapping[str, Any] | None,
    now: dt.datetime,
    iv_now: float | None = None,
    iv_open: float | None = None,
    or_bars: int = 3,
    day: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """D, T, V, B, U and every part behind them (module docstring)."""
    atr = _f(ctx.get("atr_d"))
    d = _f(dir_report.get("score"))
    dd = _f((day or {}).get("score"))
    if dd is not None:  # the day trend (5-/15-minute structure) is the backbone: D = mean(direction, day trend)
        d = dd if d is None else (d + dd) / 2
    parts: dict[str, Any] = {}
    # T
    tp = (trend or {}).get("parts") or {}
    er30, tst, st = _f(tp.get("er")), _f(tp.get("t")), _f(tp.get("structure_part"))
    c5 = [float(b["c"]) for b in b5]
    er5 = None
    if len(c5) >= 3:
        path = sum(abs(c5[i] - c5[i - 1]) for i in range(1, len(c5))) + abs(c5[0] - float(b5[0]["o"]))
        er5 = abs(c5[-1] - float(b5[0]["o"])) / path if path > 0 else 0.0
    tparts = {"er30": None if er30 is None else _clip((er30 - 0.2) / 0.3, 0, 1),
              "tstat": None if tst is None else min(1.0, abs(tst) / 6),
              "er5": None if er5 is None else _clip((er5 - 0.2) / 0.3, 0, 1),
              "structure": None if st is None else abs(st),
              "day_strength": _f((day or {}).get("strength_value"))}  # fmt: skip
    t = _mean(list(tparts.values()))
    # V
    vparts: dict[str, float | None] = dict.fromkeys(("range_vs_expected", "atr_recent", "realised_vol", "volume", "iv"))
    if b1 and atr:
        mins = max(1.0, (now - dt.datetime.combine(now.date(), dt.time(9, 15), now.tzinfo)).total_seconds() / 60)
        rng = max(float(b["h"]) for b in b1) - min(float(b["l"]) for b in b1)
        vparts["range_vs_expected"] = _l2(rng, atr * math.sqrt(min(mins, 375) / 375))
        trs = [float(b["h"]) - float(b["l"]) for b in b1]
        if len(trs) >= 30:
            vparts["atr_recent"] = _l2(sum(trs[-15:]) / 15, sum(trs) / len(trs))
        cl = [float(b["c"]) for b in b1]
        if len(cl) >= 31 and ctx.get("sigma_1m"):
            r = [cl[i] - cl[i - 1] for i in range(len(cl) - 30, len(cl))]
            m = sum(r) / len(r)
            vparts["realised_vol"] = _l2(math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)), _f(ctx["sigma_1m"]))
        slots = ctx.get("slot_vol") or {}
        if len(b5) >= 3 and slots:
            base = sum(float(slots.get(b["t"].strftime("%H:%M"), 0) or 0) for b in b5[-3:])
            vparts["volume"] = _l2(sum(float(b.get("v") or 0) for b in b5[-3:]), base or None)
    if iv_now and iv_open:
        vparts["iv"] = _clip((iv_now - iv_open) / iv_open / 0.05)
    v = _mean(list(vparts.values()))
    # B
    bparts: dict[str, float | None] = dict.fromkeys(("inside_prior_value", "rotation", "both_sides", "near_vwap"))
    if b5:
        c = c5[-1]
        vah, val = _f(ctx.get("prev_vah")), _f(ctx.get("prev_val"))
        if vah is not None and val is not None:
            bparts["inside_prior_value"] = 1.0 if val <= c <= vah else 0.0
        if er5 is not None:
            bparts["rotation"] = 1 - min(1.0, er5)
        if len(b5) > or_bars:
            hi = max(float(b["h"]) for b in b5[:or_bars])
            lo = min(float(b["l"]) for b in b5[:or_bars])
            after = b5[or_bars:]
            bparts["both_sides"] = 1.0 if any(float(b["h"]) > hi for b in after) and any(
                float(b["l"]) < lo for b in after) else 0.0  # fmt: skip
        if vwap is not None and atr:
            bparts["near_vwap"] = 1 - min(1.0, abs(c - vwap) / (0.25 * atr))
    bal = _mean(list(bparts.values()))
    # breakout / breakdown behaviour Bk ∈ [0, 1]: closes accepted beyond yesterday's range or the opening range —
    # the share of the last 3 closed 5-minute closes beyond the nearer of them (either side)
    bk = None
    if len(b5) > or_bars + 1:
        ohi = max(float(b["h"]) for b in b5[:or_bars])
        olo = min(float(b["l"]) for b in b5[:or_bars])
        phi, plo = _f(ctx.get("prev_high")), _f(ctx.get("prev_low"))
        up_lvl = ohi if phi is None else min(ohi, phi) if c5[-1] > phi else ohi
        dn_lvl = olo if plo is None else max(olo, plo) if c5[-1] < plo else olo
        last3 = c5[-3:]
        bk = max(sum(1 for x in last3 if x > up_lvl), sum(1 for x in last3 if x < dn_lvl)) / len(last3)
    parts["breakout"] = bk
    comps = [x for x in (dir_report.get("components") or {}).values() if x is not None]
    u = None if not comps else 1 - abs(sum(math.copysign(1, x) if x else 0 for x in comps) / len(comps))
    present = [x for x in (d, t, v, bal, u) if x is not None]
    parts.update(trend=tparts, volatility=vparts, balance=bparts)
    sub = [*tparts.values(), *vparts.values(), *bparts.values()]
    cov = (sum(1 for x in sub if x is not None) / len(sub)) * (len(present) / 5)
    return {"D": d, "T": t, "V": v, "B": bal, "U": u, "Bk": bk, "parts": parts, "coverage": round(cov, 2)}


def regime_probs(x: Mapping[str, Any]) -> dict[str, float]:
    d, t, v, b, u = (x.get(k) for k in ("D", "T", "V", "B", "U"))
    bk = float(x.get("Bk") or 0.0)
    d, t, v, b, u = (d or 0.0), (t or 0.0), (v or 0.0), (b or 0.0), (u if u is not None else 0.5)
    lg = {"STRONG_BULL": 4 * t * max(d, 0) * (1 - 0.5 * b), "STRONG_BEAR": 4 * t * max(-d, 0) * (1 - 0.5 * b),
          "RANGE": 3 * b * (1 - t) * (1 - 0.5 * bk), "VOL_EXPANSION": 3 * max(v, 0) + 1.5 * bk * (1 - b),
          "COMPRESSION": 3 * max(-v, 0) * (1 - t) * (1 - bk),
          "TRANSITION": 1 + 1.5 * u}  # fmt: skip
    mx = max(lg.values())
    ex = {k: math.exp(val - mx) for k, val in lg.items()}
    s = sum(ex.values())
    return {k: round(ex[k] / s, 3) for k in REGIMES}


class RegimeClassifier:
    """Stateful: the hysteresis keeps the label from flapping (module docstring)."""

    def __init__(self) -> None:
        self.current: str | None = None
        self.pending: tuple[str, int] | None = None
        self.last_bar: Any = None
        self.report: dict[str, Any] = {}
        self.iv_open: float | None = None
        self.day: dt.date | None = None

    def update(  # noqa: PLR0917
        self,
        ctx: Mapping[str, Any],
        b1: Sequence[Mapping[str, Any]],
        b5: Sequence[Mapping[str, Any]],
        vwap: float | None,
        dir_report: Mapping[str, Any],
        trend: Mapping[str, Any] | None,
        now: dt.datetime,
        iv_now: float | None = None,
        day: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.day != now.date():
            self.day, self.current, self.pending, self.last_bar, self.iv_open = now.date(), None, None, None, None
        if iv_now and self.iv_open is None:
            self.iv_open = iv_now
        bar = b5[-1]["t"] if b5 else None
        if bar is not None and bar == self.last_bar and self.report:
            return self.report
        self.last_bar = bar
        x = regime_inputs(ctx, b1, b5, vwap, dir_report, trend, now, iv_now, self.iv_open, day=day)
        p = regime_probs(x)
        top = max(p, key=lambda k: p[k])
        if self.current is None:
            self.current = top
        elif top != self.current:
            lead = p[top] - p[self.current]
            if lead >= SWITCH_NOW:
                self.current, self.pending = top, None
            elif lead >= SWITCH_LEAD:
                n = self.pending[1] + 1 if self.pending and self.pending[0] == top else 1
                self.pending = (top, n)
                if n >= SWITCH_BARS:
                    self.current, self.pending = top, None
            else:
                self.pending = None
        else:
            self.pending = None
        ranked = sorted(p, key=lambda k: -p[k])
        mixed = p[ranked[0]] < MIXED_BELOW
        cov = float(x["coverage"])
        vv = x.get("V")
        self.report = {
            "ts": now.isoformat(timespec="seconds"), "regime": "TRANSITION" if mixed else self.current,
            "held_regime": self.current, "raw_top": top, "mixed": mixed, "top_two": ranked[:2],
            "probabilities": p, "confidence": p[self.current] if not mixed else p[ranked[0]],
            "direction": dir_report.get("direction"), "direction_score": dir_report.get("score"),
            "volatility_state": "UNKNOWN" if vv is None else "EXPANDING" if vv >= 0.3 else
            "COMPRESSED" if vv <= -0.3 else "NORMAL",
            "trend_strength": None if x.get("T") is None else round(float(x["T"]), 3),
            "inputs": {k: None if x.get(k) is None else round(float(x[k]), 3) for k in ("D", "T", "V", "B", "U", "Bk")},
            "parts": x["parts"], "coverage": cov,
            "data_quality": "HIGH" if cov >= 0.75 else "MEDIUM" if cov >= 0.5 else "LOW",
            "pending": None if self.pending is None else {"regime": self.pending[0], "bars": self.pending[1]},
        }  # fmt: skip
        return self.report
