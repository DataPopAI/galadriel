"""Daily risk-free rate refresh (owner 2026-12-18 01:32: the rate stopped at 11 Dec).

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python tools/rfr_daily.py'

Why it stopped: ``risk_free_rate_daily`` is the FUTURES_BASIS_MEDIAN rate (trailing 20-session median of the daily
carry ln(F/S)/T) computed from ``candles_daily`` by the one-time backfill (tools/backfill.py ``daily`` + ``rfr``).
Both jobs are marked COMPLETED and never re-run, and nothing scheduled them daily, so the daily closes and the rate
ended at the last manual gap repair (11 Dec).

This runs both every trading day from ops/postsession.sh, through the existing code only: ``Runner.fill_recent``
(daily SPOT / VIX / near-month future closes after the newest stored day, up to yesterday; ON CONFLICT DO NOTHING)
and ``Runner.job_rfr`` (the same series; days already stored are left unchanged). Refused 09:00–15:45 IST and without
a valid Fyers token (the Runner's own checks). Today's IV row then uses the rate of the latest session before it.
"""

from __future__ import annotations

import datetime as dt
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.plumbing.backfill_jobs import BackfillRefusedError, Runner


def main() -> int:
    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        print("rfr_daily: ENGINE_DSN missing", file=sys.stderr)
        return 2
    try:
        r = Runner(dsn)
        row = r.conn.execute("SELECT max(trade_date) FROM galadriel.candles_daily WHERE instrument = 'FUT'").fetchone()
        since = (row[0] + dt.timedelta(days=1)) if row and row[0] else r.yesterday - dt.timedelta(days=10)
        filled = r.fill_recent(since)
        note = r.job_rfr()
    except BackfillRefusedError as exc:
        print(f"rfr_daily: {exc}", file=sys.stderr)
        return 1
    print(f"rfr_daily: closes since {since}: {filled}; rate: {note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
