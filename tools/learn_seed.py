"""Seed the continuous-calibration file (agents/learning.py) from history — read-only on market data.

    python -m tools.learn_seed

Expected-range correction: for every archived session with 1-minute Nifty futures (galadriel.candles_1m FUT) and an
India VIX daily candle (galadriel.candles_daily VIX, its open = VIX at the open), realised (high − low) ÷ (futures
open × VIX at the open / 19 %). The
median ratio and its count seed `<state>/agents/learned_values.json`; every live / paper session then adds its own
ratio. Prints the distribution.
"""

from __future__ import annotations

import json
import os
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents.learning import Learner
from engine.plumbing.paths import state_dir
from engine.strat.day_context import VIX_DIVISOR


def main() -> int:
    import psycopg  # noqa: PLC0415

    q = """
    WITH f AS (
      SELECT session_date, (array_agg(open ORDER BY ts))[1] AS o, max(high) AS h, min(low) AS l, count(*) AS n
      FROM galadriel.candles_1m WHERE instrument = 'FUT' GROUP BY session_date),
    v AS (
      SELECT trade_date AS session_date, open AS vix FROM galadriel.candles_daily WHERE instrument = 'VIX')
    SELECT f.session_date, f.o, f.h, f.l, v.vix FROM f JOIN v USING (session_date)
    WHERE f.n >= 300 AND v.vix > 0 ORDER BY f.session_date"""
    with psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True, connect_timeout=10) as conn:
        rows = conn.execute(q).fetchall()
    ratios = [float(h - lo) / (float(o) * float(vix) / VIX_DIVISOR / 100.0) for _, o, h, lo, vix in rows]
    if not ratios:
        print(json.dumps({"error": "no sessions with both FUT and VIX candles"}))
        return 1
    lr = Learner(state_dir() / "agents" / "learned_values.json")
    lr.seed_range(ratios, rows[0][0].isoformat(), rows[-1][0].isoformat())
    lr.save()
    q4 = statistics.quantiles(ratios, n=4)
    print(json.dumps({"sessions": len(ratios), "from": rows[0][0].isoformat(), "to": rows[-1][0].isoformat(),
                      "median_ratio": round(statistics.median(ratios), 3), "p25": round(q4[0], 3),
                      "p75": round(q4[2], 3), "share_above_1": round(sum(r > 1 for r in ratios) / len(ratios), 3),
                      "learned_multiplier": lr.range_multiplier()}, indent=1))  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
