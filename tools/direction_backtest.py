"""Does the direction engine (agents/direction.py) call the rest of the day's direction? Measured on archived 1-minute
Nifty futures (owner 2026-12-12 16:13: "Is the trading system able to identify market trend/direction correctly?").

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python -m tools.direction_backtest 2019-01-01 2022-12-31 2023-01-01 2026-12-08'

At each checkpoint (09:15 = multi-day + the open only; 09:30, 10:00, 11:00, 12:00) the score is computed from data up
to that moment with the same functions the live system uses — history has no order book, chain or agents, so the
live group holds VWAP, the 5-minute EMAs, the 15-minute opening range and bulk-volume-classified delta only. Outcome
= sign of (15:15 close − price at the checkpoint); at 09:15 the price is the open. Reported for calls with |D| ≥ the
threshold: count, hit rate, a binomial z against 50 %, mean points captured (sign(D) × move), and the share of days
called. Also per group (multi-day / opening / live alone). Train and test separately; nothing is fitted.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
from collections import deque
from typing import Any

from agents.daytype import bars5, bvc_buy_share, context_from_days
from agents.direction import THRESHOLD, direction
from tools.router_backtest import sessions

CHECKS = (dt.time(9, 15), dt.time(9, 30), dt.time(10, 0), dt.time(11, 0), dt.time(12, 0))
FLAT = dt.time(15, 15)


def _acc(rows: list[tuple[float, float]]) -> dict[str, Any]:
    """rows: (signed call ±1, move) for the days with a call."""
    if not rows:
        return {"calls": 0}
    hits = sum(1 for s, m in rows if s * m > 0)
    n = len(rows)
    p = hits / n
    cap = [s * m for s, m in rows]
    mean = sum(cap) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in cap) / max(n - 1, 1)) or 1e-9
    return {"calls": n, "hit_rate": round(p, 3), "z_vs_50": round((p - 0.5) / math.sqrt(0.25 / n), 2),
            "mean_pts_captured": round(mean, 2), "t_pts": round(mean / (sd / math.sqrt(n)), 2)}  # fmt: skip


def run(dsn: str, d0: str, d1: str) -> dict[str, Any]:
    hist: deque[list[dict[str, Any]]] = deque(maxlen=25)
    res: dict[str, dict[str, list[tuple[float, float]]]] = {
        t.strftime("%H:%M"): {"all": [], "multi_day": [], "opening": [], "live": []} for t in CHECKS
    }
    ndays = 0
    up_days = 0
    for d, bars in sessions(dsn, d0, d1):
        if d0 <= d <= d1 and len(hist) >= 21:
            ndays += 1
            ctx = context_from_days(list(hist))
            sg = ctx.get("sigma_1m")
            b1 = [{**b, "bvc_buy": (bvc_buy_share(b["o"], b["c"], sg) or 0.5) * b["v"]} for b in bars]
            flat = next((b["c"] for b in bars if b["t"].time() >= FLAT), bars[-1]["c"])
            up_days += flat > bars[0]["o"]
            for t in CHECKS:
                cut = dt.datetime.combine(bars[0]["t"].date(), t)
                if t == dt.time(9, 15):
                    sub, px = [], bars[0]["o"]
                else:
                    sub = [b for b in b1 if b["t"] < cut]
                    if not sub:
                        continue
                    px = sub[-1]["c"]
                b5 = bars5(sub, cut) if sub else []
                pv = sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in sub)
                vv = sum(b["v"] for b in sub)
                r = direction(ctx, b5, pv / vv if vv else None, cut, {"or_bars": 3}, day_open=bars[0]["o"])
                move = flat - px
                key = t.strftime("%H:%M")
                if r["score"] is not None and abs(r["score"]) >= THRESHOLD:
                    res[key]["all"].append((math.copysign(1, r["score"]), move))
                for g in ("multi_day", "opening", "live"):
                    v = r["groups"][g]["value"]
                    if v is not None and abs(v) >= THRESHOLD:
                        res[key][g].append((math.copysign(1, v), move))
        hist.append(bars)
    return {"period": [d0, d1], "sessions": ndays, "share_up_days_open_to_1515": round(up_days / max(ndays, 1), 3),
            "checkpoints": {k: {g: {**_acc(v), "share_of_days": round(len(v) / max(ndays, 1), 2)}
                                for g, v in gs.items()} for k, gs in res.items()}}  # fmt: skip


def main() -> int:
    dsn = os.environ["ENGINE_DSN"]
    a = sys.argv[1:]
    out = {"train": run(dsn, a[0], a[1]), "test": run(dsn, a[2], a[3])}
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
