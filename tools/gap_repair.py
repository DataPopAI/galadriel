"""Pre-session gap repair for missed sessions (owner 2026-12-14 04:24: 9-11 Dec were not recorded).

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python -m tools.gap_repair'

Uses only the existing paths, in order, and changes or deletes nothing already stored:

1. ``tools.ind_backfill.gap_fetch`` - near-month futures 1-minute candles for the days after the newest stored
   session (budget-capped, purpose IND_GAP_REPAIR);
2. ``Runner.fill_recent`` - daily SPOT / VIX / near-month future and 1-minute SPOT candles from the day after the
   newest stored daily candle (ON CONFLICT DO NOTHING);
3. ``ind_archive.repair_pending`` - the session rows (VWAP, POC / VAH / VAL, high / low / close, naked POCs) of
   every session that now has candles but no row, rebuilt from candles (CANDLE tier: no buy / sell split).

Refused 08:45-15:45 IST on weekdays and without a valid Fyers token (the Runner's own checks). Not repairable for a
day that was not recorded: order-book depth, footprint buy / sell volume, intraday option-chain snapshots.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg

from engine.plumbing import ind_archive as ia
from engine.plumbing.backfill_jobs import BackfillRefusedError, Runner
from shared.config import startup
from tools.ind_backfill import gap_fetch

T_OPEN, T_CLOSE = dt.time(9, 15), dt.time(15, 30)  # NSE normal session; 375 one-minute bars
BPS = 375


def main() -> int:
    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        print("gap_repair: ENGINE_DSN missing", file=sys.stderr)
        return 2
    out: dict[str, object] = {}
    try:
        out["futures_1m"] = gap_fetch(dsn)
        r = Runner(dsn)
        row = r.conn.execute("SELECT max(trade_date) FROM galadriel.candles_daily WHERE instrument = 'VIX'").fetchone()
        since = (row[0] + dt.timedelta(days=1)) if row and row[0] else r.yesterday - dt.timedelta(days=10)
        out["daily_and_spot"] = {"since": since.isoformat(), **r.fill_recent(since)}
    except BackfillRefusedError as exc:
        print(f"gap_repair: {exc}", file=sys.stderr)
        return 1
    cfg = startup()
    with psycopg.connect(dsn, autocommit=True) as conn:
        wm, _done, _ = ia.read_watermark(conn)
        today = dt.datetime.now(ia.IST).date()
        out["sessions_rebuilt"] = ia.repair_pending(conn, cfg, wm, today - dt.timedelta(days=1), BPS, T_OPEN, T_CLOSE)
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
