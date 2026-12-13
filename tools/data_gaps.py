"""Read-only data-coverage report: which recent weekdays are missing from the stores the live view loads at start.

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python -m tools.data_gaps [--days 15]'

For each store it prints the newest date and the weekdays (NSE holidays not excluded) in the window that have no
rows. Nothing is written. ENGINE_DSN is used.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from zoneinfo import ZoneInfo

import psycopg

IST = ZoneInfo("Asia/Kolkata")
CHECKS: dict[str, str] = {
    # name -> SQL returning one date column (distinct dates present since %(since)s)
    "candles_1m FUT": "SELECT DISTINCT session_date FROM galadriel.candles_1m WHERE instrument = 'FUT' AND session_date >= %(since)s",
    "candles_1m SPOT": "SELECT DISTINCT session_date FROM galadriel.candles_1m WHERE instrument = 'SPOT' AND session_date >= %(since)s",
    "footprint_1m (buy/sell split)": "SELECT DISTINCT session_date FROM galadriel.footprint_1m WHERE session_date >= %(since)s",
    "session_indicators": "SELECT DISTINCT session_date FROM galadriel.session_indicators WHERE session_date >= %(since)s",
    "candles_daily VIX": "SELECT DISTINCT trade_date FROM galadriel.candles_daily WHERE instrument = 'VIX' AND trade_date >= %(since)s",
    "candles_daily FUT": "SELECT DISTINCT trade_date FROM galadriel.candles_daily WHERE instrument = 'FUT' AND trade_date >= %(since)s",
    "iv_history_atm": "SELECT DISTINCT trade_date FROM galadriel.iv_history_atm WHERE trade_date >= %(since)s",
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=15)
    a = ap.parse_args(argv)
    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        print("data_gaps: ENGINE_DSN missing", file=sys.stderr)
        return 2
    today = dt.datetime.now(IST).date()
    since = today - dt.timedelta(days=a.days)
    weekdays = [since + dt.timedelta(days=i) for i in range(a.days) if (since + dt.timedelta(days=i)).weekday() < 5]
    out: dict[str, object] = {"today": today.isoformat(), "window_from": since.isoformat()}
    with psycopg.connect(dsn, autocommit=True) as conn:
        for name, sql in CHECKS.items():
            try:
                have = {r[0] for r in conn.execute(sql, {"since": since})}
            except Exception as exc:  # a missing table is reported, not fatal
                out[name] = {"error": str(exc).splitlines()[0]}
                continue
            out[name] = {
                "newest": max(have).isoformat() if have else None,
                "missing_weekdays": [d.isoformat() for d in weekdays if d not in have and d < today],
            }
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
