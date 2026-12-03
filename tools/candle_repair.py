"""Replace archived LIVE_FEED 1-minute OHLCV with the exchange's own candles (owner report 2026-12-03).

Sessions archived before candle_poller existed have bars built from derived prints, which miss trades
between conflated data-socket pushes (2026-12-02: 131/385 opens, 71 highs, 72 lows differed from Fyers,
up to 24 pts). Updates open/high/low/close/volume in place; source, delta and everything else stay.
One history request per session. Refused 09:00–15:45 IST (the DATA budget belongs to the session).

    cd /home/galadriel/galadriel && set -a && . /etc/galadriel/env && set +a && \\
      .venv/bin/python tools/candle_repair.py 2026-12-02
"""

from __future__ import annotations

import datetime as dt
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg

from engine.plumbing.candle_poller import NS, day_candles, exchange_candles
from engine.plumbing.clock import IST, ist_now
from engine.plumbing.fyers_auth import TokenStore
from engine.plumbing.paths import sdk_log_dir, token_path


def main() -> int:
    now = ist_now()
    if dt.time(9, 0) <= now.time() < dt.time(15, 45) and now.weekday() < 5:
        print("candle_repair refused 09:00-15:45 IST")
        return 2
    days = [dt.date.fromisoformat(a) for a in sys.argv[1:]]
    rec = TokenStore(token_path(), os.environ["DASHBOARD_LOGIN_SECRET"]).load()
    if rec is None:
        print("no Fyers token: sign in first")
        return 1
    with psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True) as conn:
        for d in days:
            sym = conn.execute(
                "SELECT symbol FROM galadriel.candles_1m WHERE instrument = 'FUT' AND session_date = %s LIMIT 1", (d,)
            ).fetchone()
            if sym is None:
                print(f"{d}: no archived FUT bars")
                continue
            resp = day_candles(rec.app_id, rec.access_token, sym[0], d, str(sdk_log_dir()) + "/")
            xc = exchange_candles([{"resp": resp}])
            n = 0
            for t, (o, h, lo, c, v) in xc.items():
                cur = conn.execute(
                    "UPDATE galadriel.candles_1m SET open = %s, high = %s, low = %s, close = %s, volume = %s "
                    "WHERE symbol = %s AND ts = %s AND (open, high, low, close, volume) IS DISTINCT FROM "
                    "(%s::numeric, %s::numeric, %s::numeric, %s::numeric, %s::bigint)",
                    (o, h, lo, c, int(v), sym[0], dt.datetime.fromtimestamp(t / NS, tz=IST), o, h, lo, c, int(v)),
                )
                n += cur.rowcount
            # minutes the archive never had (the feeds started after the open): inserted from the exchange,
            # session columns copied from that day's archived rows
            tmpl = conn.execute(
                "SELECT session_type, lot_size, source, calc_version FROM galadriel.candles_1m "
                "WHERE symbol = %s AND session_date = %s LIMIT 1", (sym[0], d)).fetchone()  # fmt: skip
            ins = 0
            for t, (o, h, lo, c, v) in xc.items():
                ts = dt.datetime.fromtimestamp(t / NS, tz=IST)
                if ts.date() != d or tmpl is None:
                    continue
                cur = conn.execute(
                    "INSERT INTO galadriel.candles_1m (symbol, ts, instrument, session_date, session_type, open, high, "
                    "low, close, volume, oi, lot_size, source, calc_version) "
                    "VALUES (%s,%s,'FUT',%s,%s,%s,%s,%s,%s,%s,NULL,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (sym[0], ts, d, tmpl[0], o, h, lo, c, int(v), tmpl[1], tmpl[2], tmpl[3]),
                )
                ins += cur.rowcount
            print(f"{d} {sym[0]}: {len(xc)} exchange candles, {n} archived bars corrected, {ins} missing bars added")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
