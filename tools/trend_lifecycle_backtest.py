"""Checks the day-trend / lifecycle engine (agents/trend_lifecycle.py) on archived 1-minute Nifty futures (owner
2026-12-12 17:08). Nothing is fitted; train and test are reported separately.

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python -m tools.trend_lifecycle_backtest 2019-01-01 2022-12-31 2023-01-01 2026-12-08'

1. Day direction at 10:30 / 12:00 / 13:30 vs the rest of the day (sign of the 15:15 close − price then), when not
   NEUTRAL: calls, hit rate, z vs 50 %, mean points captured.
2. Stability: direction changes per day, and how often a 1-minute counter-move (immediate pressure against the day
   direction; history has delta by bulk volume classification and the 1-minute return, no OFI) did NOT change the
   day direction — the "never confuse an immediate move with the day's trend" property, measured.
3. Health: the forward 30-minute move IN the day-trend direction after each health label (mean points, n, t) — does
   EXHAUSTED / REVERSING / FADING carry less follow-through than ACCELERATING / CONTINUING?
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
from collections import defaultdict, deque
from typing import Any

from agents.daytype import bars5, bvc_buy_share, context_from_days
from agents.direction import multi_day
from agents.trend_lifecycle import TrendLifecycle
from tools.router_backtest import sessions

CHECKS = (dt.time(10, 30), dt.time(12, 0), dt.time(13, 30))
FLAT = dt.time(15, 15)


def _stat(xs: list[float]) -> dict[str, Any]:
    if not xs:
        return {"n": 0}
    n = len(xs)
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / max(n - 1, 1)) or 1e-9
    return {"n": n, "mean_pts": round(m, 2), "t": round(m / (sd / math.sqrt(n)), 2),
            "share_positive": round(sum(1 for x in xs if x > 0) / n, 3)}  # fmt: skip


def run(dsn: str, d0: str, d1: str) -> dict[str, Any]:
    hist: deque[list[dict[str, Any]]] = deque(maxlen=25)
    calls: dict[str, list[tuple[float, float]]] = {t.strftime("%H:%M"): [] for t in CHECKS}
    health_fwd: dict[str, list[float]] = defaultdict(list)
    flips: list[int] = []
    counter_total = counter_flip = 0
    nd = 0
    for d, bars in sessions(dsn, d0, d1):
        if d0 <= d <= d1 and len(hist) >= 21:
            nd += 1
            ctx = context_from_days(list(hist))
            md = multi_day(ctx)
            vals = [v for v in md.values() if v is not None]
            prior = sum(vals) / len(vals) if vals else None
            sg = ctx.get("sigma_1m")
            b1 = [{**b, "bvc_buy": (bvc_buy_share(b["o"], b["c"], sg) or 0.5) * b["v"]} for b in bars]
            full5 = bars5(b1)
            flat = next((b["c"] for b in bars if b["t"].time() >= FLAT), bars[-1]["c"])
            tl = TrendLifecycle()
            prev_dir = None
            nflip = 0
            j = 0
            for k in range(3, len(full5)):
                end = full5[k]["t"] + dt.timedelta(minutes=5)
                if end.time() > FLAT:
                    break
                while j < len(b1) and b1[j]["t"] < end:
                    j += 1
                sub1 = [{**b, "d": 0.0, "delta": None} for b in b1[:j]]
                rep = tl.update(ctx, sub1, end, prior, None, full5[: k + 1])
                day = rep["day"]
                dirn = day.get("direction")
                if prev_dir is not None and dirn != prev_dir:
                    nflip += 1
                im = rep["immediate"]
                if im.get("relation_to_day") in ("PULLBACK", "COUNTER_TREND_THREAT"):
                    counter_total += 1
                    counter_flip += int(prev_dir is not None and dirn != prev_dir)
                prev_dir = dirn
                px = float(full5[k]["c"])
                u = {"BULLISH": 1.0, "BEARISH": -1.0}.get(str(dirn), 0.0)
                if end.time() in CHECKS and u:
                    calls[end.strftime("%H:%M")].append((u, flat - px))
                if u and k + 6 < len(full5) and full5[k + 6]["t"].time() <= FLAT:
                    health_fwd[str(day.get("health"))].append(u * (float(full5[k + 6]["c"]) - px))
            flips.append(nflip)
        hist.append(bars)
    out_calls: dict[str, dict[str, Any]] = {}
    for ck, rows in calls.items():
        if not rows:
            out_calls[ck] = {"calls": 0}
            continue
        n = len(rows)
        hits = sum(1 for u, m in rows if u * m > 0)
        cap = [u * m for u, m in rows]
        out_calls[ck] = {"calls": n, "share_of_days": round(n / max(nd, 1), 2), "hit_rate": round(hits / n, 3),
                        "z_vs_50": round((hits / n - 0.5) / math.sqrt(0.25 / n), 2), **_stat(cap)}  # fmt: skip
    return {"period": [d0, d1], "sessions": nd, "day_direction_vs_rest_of_day": out_calls,
            "direction_changes_per_day": round(sum(flips) / max(len(flips), 1), 2),
            "days_with_no_change": round(sum(1 for f in flips if f == 0) / max(len(flips), 1), 3),
            "counter_moves": counter_total, "counter_moves_that_flipped_day": counter_flip,
            "forward_30min_in_trend_direction_by_health": {
                h: _stat(v) for h, v in sorted(health_fwd.items())}}  # fmt: skip


def main() -> int:
    dsn = os.environ["ENGINE_DSN"]
    a = sys.argv[1:]
    print(json.dumps({"train": run(dsn, a[0], a[1]), "test": run(dsn, a[2], a[3])}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
