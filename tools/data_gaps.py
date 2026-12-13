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


def _q(col: str, table: str, where: str = "") -> str:
    return f"SELECT DISTINCT {col} FROM galadriel.{table} WHERE {where}{col} >= %(since)s"  # noqa: S608 (constants only)


CHECKS: dict[str, str] = {  # name -> SQL returning the distinct dates present since %(since)s
    "candles_1m FUT": _q("session_date", "candles_1m", "instrument = 'FUT' AND "),
    "candles_1m SPOT": _q("session_date", "candles_1m", "instrument = 'SPOT' AND "),
    "footprint_1m (buy/sell split)": _q("session_date", "footprint_1m"),
    "session_indicators": _q("session_date", "session_indicators"),
    "candles_daily VIX": _q("trade_date", "candles_daily", "instrument = 'VIX' AND "),
    "candles_daily FUT": _q("trade_date", "candles_daily", "instrument = 'FUT' AND "),
    "iv_history_atm": _q("trade_date", "iv_history_atm"),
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
