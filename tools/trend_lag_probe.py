"""Step 0 of claude/TREND_DETECTION_REVIEW.md (owner 2026-12-15 10:56: "Run the step-0 measurement today after
15:45"): how late does the current day-trend backbone (agents/trend_lifecycle.py) call the trend, against simple
faster detectors, on archived 1-minute futures. Read-only; prints JSON; writes nothing.

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        nice -n 19 .venv/bin/python tools/trend_lag_probe.py 2025-01-01 2026-12-14'

Per detector, its FIRST call each session: minute after 09:15, share of the day's directional range (open → the
session extreme in the call's direction) already done at the call, points to 15:15, points still available, and
the hit rate (futures higher / lower at 15:15 than at the call)."""

import datetime as dt
import json
import math
import os
import sys
from collections import deque
from typing import Any

from agents.daytype import bars5, bvc_buy_share, context_from_days, ema
from agents.direction import multi_day
from agents.trend_lifecycle import TrendLifecycle
from tools.router_backtest import sessions

FLAT = dt.time(15, 15)
d0, d1 = sys.argv[1], sys.argv[2]


def stat(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"n": 0}
    n = len(rows)
    out: dict[str, Any] = {"n": n}
    for k in ("done_frac", "to_close", "mfe_left", "minute"):
        xs = sorted(r[k] for r in rows if r.get(k) is not None)
        if xs:
            out[k + "_median"] = round(xs[len(xs) // 2], 3)
            out[k + "_mean"] = round(sum(xs) / len(xs), 3)
    hits = [r["hit"] for r in rows]
    out["hit_rate"] = round(sum(hits) / n, 3)
    out["z"] = round((sum(hits) / n - 0.5) / math.sqrt(0.25 / n), 2)
    return out


def measure(
    b1: list[dict[str, Any]], t: dt.datetime, u: int, flat_px: float, open_px: float
) -> dict[str, Any]:
    """Call at time t in direction u: how much of the day's directional range was already done, what was left."""
    px = next(b["c"] for b in reversed(b1) if b["t"] < t)
    sess = [b for b in b1 if b["t"].time() < FLAT]
    ext = max(b["h"] for b in sess) if u > 0 else min(b["l"] for b in sess)
    after = [b for b in sess if b["t"] >= t]
    best = (max(b["h"] for b in after) if u > 0 else min(b["l"] for b in after)) if after else px
    rng = (ext - open_px) * u
    done = None if rng <= 5 else max(-1.0, min(1.5, (px - open_px) * u / rng))
    return {
        "minute": (t - b1[0]["t"]).total_seconds() / 60,
        "done_frac": done,
        "to_close": round((flat_px - px) * u, 1),
        "mfe_left": round((best - px) * u, 1),
        "hit": (flat_px - px) * u > 0,
    }


res: dict[str, list[dict[str, Any]]] = {
    k: [] for k in ("backbone_first", "backbone_moderate", "orb15", "fast_composite", "open_drive", "vwap_ema_5m")
}
hist: deque[list[dict[str, Any]]] = deque(maxlen=25)
nd = 0
trend_days = 0
for d, bars in sessions(os.environ["ENGINE_DSN"], d0, d1):
    if d0 <= d <= d1 and len(hist) >= 21 and bars[0]["t"].time() == dt.time(9, 15):
        nd += 1
        ctx = context_from_days(list(hist))
        atr = ctx.get("atr_d") or 0
        md = multi_day(ctx)
        vals = [v for v in md.values() if v is not None]
        prior = sum(vals) / len(vals) if vals else None
        sg = ctx.get("sigma_1m")
        b1 = [{**b, "bvc_buy": (bvc_buy_share(b["o"], b["c"], sg) or 0.5) * b["v"]} for b in bars]
        full5 = bars5(b1)
        flat_px = next((b["c"] for b in bars if b["t"].time() >= FLAT), bars[-1]["c"])
        open_px = bars[0]["o"]
        if atr and abs(flat_px - open_px) >= 0.5 * atr:
            trend_days += 1
        tl = TrendLifecycle()
        got = set()
        j = 0
        pv = vv = 0.0
        closes5 = []
        prev = hist[-1]
        p_hi, p_lo, p_c = max(b["h"] for b in prev), min(b["l"] for b in prev), prev[-1]["c"]
        or_h = or_l = None
        for k in range(len(full5)):
            b = full5[k]
            end = b["t"] + dt.timedelta(minutes=5)
            if end.time() > FLAT:
                break
            pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
            vv += b["v"]
            vw = pv / vv if vv else b["c"]
            closes5.append(b["c"])
            while j < len(b1) and b1[j]["t"] < end:
                j += 1
            if k == 2:
                or_h, or_l = max(x["h"] for x in full5[:3]), min(x["l"] for x in full5[:3])
            if k >= 3:
                rep = tl.update(ctx, [{**x, "d": 0.0, "delta": None} for x in b1[:j]], end, prior, None, full5[: k + 1])
                day = rep["day"]
                u = {"BULLISH": 1, "BEARISH": -1}.get(str(day.get("direction")), 0)
                if u and "backbone_first" not in got:
                    got.add("backbone_first")
                    res["backbone_first"].append(measure(b1, end, u, flat_px, open_px))
                if (
                    u
                    and "backbone_moderate" not in got
                    and day.get("strength") in ("MODERATE", "STRONG", "VERY_STRONG")
                ):
                    got.add("backbone_moderate")
                    res["backbone_moderate"].append(measure(b1, end, u, flat_px, open_px))
            # ORB 15: first 5-min close outside the 09:15-09:30 range, 09:30-11:30
            if or_h is not None and k >= 3 and "orb15" not in got and end.time() <= dt.time(11, 30):
                u = 1 if b["c"] > or_h else -1 if b["c"] < or_l else 0
                if u:
                    got.add("orb15")
                    res["orb15"].append(measure(b1, end, u, flat_px, open_px))
            # open drive (Dalton): gap beyond the previous day's range and the first 15 minutes hold it
            if k == 2 and atr and "open_drive" not in got:
                up = open_px > p_hi and or_l > p_hi - 0.1 * atr and b["c"] > open_px
                dn = open_px < p_lo and or_h < p_lo + 0.1 * atr and b["c"] < open_px
                if up or dn:
                    got.add("open_drive")
                    res["open_drive"].append(measure(b1, end, 1 if up else -1, flat_px, open_px))
            # fast composite: price vs VWAP, 5m EMA9 vs EMA21 (warm from yesterday), displacement ≥ 0.25 ATR_d, agree
            if k >= 3 and atr and "fast_composite" not in got:
                warm = [x["c"] for x in bars5(prev)][-30:] + closes5
                e9, e21 = ema(warm, 9), ema(warm, 21)
                disp = (b["c"] - open_px) / atr
                sig = [
                    1 if b["c"] > vw else -1,
                    1 if (e9 or 0) > (e21 or 0) else -1,
                    1 if disp >= 0.25 else -1 if disp <= -0.25 else 0,
                ]
                if sig[2] and sig[0] == sig[1] == sig[2]:
                    got.add("fast_composite")
                    res["fast_composite"].append(measure(b1, end, sig[2], flat_px, open_px))
            if k >= 3 and atr and "vwap_ema_5m" not in got:
                warm = [x["c"] for x in bars5(prev)][-30:] + closes5
                e9, e21 = ema(warm, 9), ema(warm, 21)
                s1 = 1 if b["c"] > vw + 0.05 * atr else -1 if b["c"] < vw - 0.05 * atr else 0
                s2 = 1 if (e9 or 0) > (e21 or 0) else -1
                if s1 and s1 == s2:
                    got.add("vwap_ema_5m")
                    res["vwap_ema_5m"].append(measure(b1, end, s1, flat_px, open_px))
    hist.append(bars)
print(
    json.dumps(
        {
            "period": [d0, d1],
            "sessions": nd,
            "trend_days_ge_half_atr": trend_days,
            "first_call": {k: stat(v) for k, v in res.items()},
        },
        indent=1,
    )
)
