"""How accurate are the swing levels? A walk-forward test over the stored history (owner 2026-12-23 12:40).

    tools/swing_level_backtest.py [--dates 30] [--horizon 5] [--names A,B]

For every watchlist stock (Tier A: TBT; Tier B: WATCHLIST_EXTRA) and each of the last ``--dates`` sessions with
enough history: the swing levels as of that close (engine/ind/swing_levels.py, unchanged), graded over the next
``--horizon`` sessions (engine/ind/swing_level_grade.py: HELD / BROKE / TESTED / UNTESTED, with a placebo line per
level). Read-only.

Only the families with stored history can be tested this way — price action, the volume profile and anchored VWAPs,
pivots — and they are the same for both tiers. The option chains and the order books are stored only from 21 Dec 2026,
so neither is in this test; their effect is measured forward from the daily level ledger.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psycopg

from engine.ind.swing_level_grade import grade_levels, summarise
from engine.ind.swing_levels import SWING_WALL_RANGE, swing_levels
from engine.opt.option_levels import OptionLevels
from engine.plumbing.clock import IST
from engine.plumbing.swing_view import stored
from shared.config import startup


def run(conn: Any, name: str, n_dates: int, horizon: int, mode: str = "lenient") -> list[dict[str, Any]]:
    now = dt.datetime.now(IST)
    daily = [{"date": t.astimezone(IST).date().isoformat(), "o": o, "h": h, "l": lo, "c": c, "v": v}
             for t, o, h, lo, c, v in stored(conn, name, "EQ", "1d", now - dt.timedelta(days=500))]  # fmt: skip
    raw = stored(conn, name, "EQ", "1m", now - dt.timedelta(days=120))
    mins = [(t.astimezone(IST), o, h, lo, c, v) for t, o, h, lo, c, v in raw]
    if len(daily) < 200 or not mins:
        return []
    first_min = mins[0][0].date()
    out = []
    last_i = len(daily) - 1 - horizon
    for i in range(max(0, last_i - n_dates + 1), last_i + 1):
        d = dt.date.fromisoformat(str(daily[i]["date"]))
        if (d - first_min).days < 35:  # the 20-session profile needs its minutes
            continue
        nxt = dt.date.fromisoformat(str(daily[i + 1]["date"]))
        end = dt.datetime.combine(d, dt.time(23, 59), IST)
        ctx = {"daily": daily[: i + 1], "today": nxt, "minutes": [m for m in mins if m[0] <= end], "chain": {},
               "option_map": OptionLevels(wall_range=SWING_WALL_RANGE), "ob_days": [], "day_delta": {}}  # fmt: skip
        res = swing_levels(ctx)
        if not res.get("levels"):
            continue
        rows = grade_levels(res["levels"], daily[i + 1 : i + 1 + horizon], float(res["atr"]), float(res["last"]),
                            mode)  # fmt: skip
        for r in rows:
            r["date"] = d.isoformat()
        out += rows
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", type=int, default=30)
    ap.add_argument("--horizon", type=int, default=5)
    ap.add_argument("--names", default="")
    ap.add_argument("--mode", choices=["lenient", "first_passage"], default="first_passage")
    a = ap.parse_args()
    sysc = startup().system
    tier_a = [str(x).upper() for x in sysc.WATCHLIST]
    tier_b = [n for n in (str(x).upper() for x in getattr(sysc, "WATCHLIST_EXTRA", []) or []) if n not in tier_a]
    names = [*tier_a, *tier_b]
    if a.names:
        only = {n.strip().upper() for n in a.names.split(",")}
        names = [n for n in names if n in only]
    t0 = time.monotonic()
    per: dict[str, Any] = {}
    by_tier: dict[str, list[dict[str, Any]]] = {"A": [], "B": []}
    by_strength: dict[str, list[dict[str, Any]]] = {}
    with psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True) as conn:
        for n in names:
            rows = run(conn, n, a.dates, a.horizon, a.mode)
            tier = "A" if n in tier_a else "B"
            per[n] = {"tier": tier, **summarise(rows)}
            by_tier[tier] += rows
            for r in rows:
                by_strength.setdefault(str(r.get("strength")), []).append(r)
    print(json.dumps({
        "dates": a.dates, "horizon": a.horizon, "mode": a.mode, "sec": round(time.monotonic() - t0, 1),
        "tier_A_TBT": summarise(by_tier["A"]), "tier_B_no_TBT": summarise(by_tier["B"]),
        "all": summarise(by_tier["A"] + by_tier["B"]),
        "by_strength": {k: summarise(v) for k, v in by_strength.items()},
        "per_stock": per,
    }, default=str))  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
