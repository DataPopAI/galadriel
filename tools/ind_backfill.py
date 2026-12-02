"""Indicators one-time backfill and gap fetch (Indicators §8.4, §8.6). Separate from the daily job.

    tools/ind_backfill.py --authorise   # ONCE, ever: session rows for the trailing sessions, from stored candles
    tools/ind_backfill.py --gap-fetch   # fetch near-month 1-minute futures for weekdays without candles

The backfill computes ``NAKED_POC_LOOKBACK`` sessions (+ the 20 the maturity median needs, so every one of
the 60 has a shape) from ``candles_1m`` — already stored by the Phase 5 backfill, so it makes **zero**
history requests. It is guarded: with ``backfill_completed`` set it refuses, and the refused attempt is
logged in ``backfill_runs``; it never runs without ``--authorise``. At the end it emits the §5.1.1
bucket-size report exactly once.

``--gap-fetch`` is the only path that asks Fyers for history after the backfill: one request per
contract window, capped by ``MAX_HISTORY_REQUESTS_PER_DAY`` (``HISTORY_BUDGET_EXCEEDED`` beyond it), and
never during 09:00–15:45. The daily job then computes the repaired sessions from the stored candles.
Uses ENGINE_DSN.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psycopg

from engine.plumbing import ind_archive as ia
from shared.config import startup

JOB = "ind_backfill"
OPEN = dt.time(9, 15)
CLOSE = dt.time(15, 40)


def backfill(conn: psycopg.Connection, today: dt.date) -> dict[str, object]:
    cfg = startup()
    _, done, _ = ia.read_watermark(conn)
    if done:
        conn.execute(
            "INSERT INTO galadriel.backfill_runs (job, params, status, finished_at, note) "
            "VALUES (%s, %s, 'FAILED', now(), 'refused: backfill_completed is set')",
            (JOB, json.dumps({"today": today.isoformat()})),
        )
        return {"refused": "backfill already completed (§8.4 guard); the attempt is logged"}
    n = int(cfg.ind.NAKED_POC_LOOKBACK) + 20
    dates = sorted(
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT session_date FROM galadriel.candles_1m WHERE instrument = 'FUT' AND session_date < %s "
            "ORDER BY session_date DESC LIMIT %s",
            (today, n),
        ).fetchall()
    )
    if not dates:
        return {"refused": "no stored futures candles: run the Phase 5 backfill first (an empty result never "
                           "completes the backfill)"}  # fmt: skip
    run_id = conn.execute(
        "INSERT INTO galadriel.backfill_runs (job, params, status) VALUES (%s, %s, 'RUNNING') RETURNING run_id",
        (JOB, json.dumps({"sessions": len(dates), "from": dates[0].isoformat(), "to": dates[-1].isoformat()})),
    ).fetchone()[0]  # type: ignore[index]
    written = 0
    for d in dates:
        prior = ia.load_prior(conn, cfg, d, 385)
        sym, lot, st, bars = ia.candle_bars(conn, d)
        prev = prior.close if prior.session_date is not None else None
        row = ia.row_from_candles(cfg, d, st, sym, bars, prior.trailing_full_vols, prev, lot, OPEN)
        if row is None:
            continue
        if ia.write_row(conn, cfg, row):
            written += 1
            ia.update_naked(conn, cfg, row)
            ia.write_close_analysis(conn, ia.close_analysis(conn, cfg, row, None, CLOSE, None))
        ia.set_watermark(conn, cfg, d)
    ia.set_watermark(conn, cfg, dates[-1], backfill_completed=True)
    report = ia.bucket_validation(conn, cfg)
    conn.execute(
        "INSERT INTO galadriel.assumptions (id, statement, status, finding, evidence) VALUES (%s,%s,%s,%s,%s) "
        "ON CONFLICT (id) DO NOTHING",
        (
            "IND_PROFILE_TICK",
            "PROFILE_TICK = 5 gives 30+ buckets per session and POC_WEAK in at most a third of sessions (§5.1.1)",
            "VERIFIED" if report["verdict"] == "KEEP_5" else "OPEN",
            f"{report['verdict']}: median {report['median_bucket_count']} buckets, POC_WEAK rate "
            f"{report['poc_weak_rate']} over {report['sessions']} sessions",
            json.dumps(report),
        ),
    )
    conn.execute(
        "UPDATE galadriel.backfill_runs SET status = 'COMPLETED', finished_at = now(), rows_written = %s "
        "WHERE run_id = %s",
        (written, run_id),
    )
    ia.maturity_register(conn, today)
    return {"sessions": len(dates), "written": written, "bucket_size_report": report}


def gap_fetch(dsn: str) -> dict[str, object]:
    from engine.plumbing.backfill_jobs import Runner  # noqa: PLC0415  (needs a Fyers token; only this path)

    cfg = startup()
    r = Runner(dsn)  # refuses 09:00–15:45 IST and without a valid token
    used = r.conn.execute(
        "SELECT count(*) FROM galadriel.history_request_log WHERE purpose = 'IND_GAP_REPAIR' "
        "AND ts >= date_trunc('day', now() AT TIME ZONE 'Asia/Kolkata') AT TIME ZONE 'Asia/Kolkata'"
    ).fetchone()
    cap = int(cfg.ind.MAX_HISTORY_REQUESTS_PER_DAY)
    last = r.conn.execute("SELECT max(session_date) FROM galadriel.candles_1m WHERE instrument = 'FUT'").fetchone()
    since = last[0] if last and last[0] else r.yesterday - dt.timedelta(days=7)
    fetched: list[dict[str, object]] = []
    for sym, a, b, _e, expired in r.fut_windows():
        if b <= since:
            continue
        if used is not None and int(used[0]) + len(fetched) >= cap:
            return {"error": "HISTORY_BUDGET_EXCEEDED", "fetched": fetched, "cap": cap}
        cs = r.client.candles(sym, "1", max(a, since + dt.timedelta(days=1)), b, "IND_GAP_REPAIR", expired=expired)
        r._insert_1m(sym, "FUT", cs, None, "EXPIRED_FNO_API" if expired else "HISTORY_API")
        fetched.append({"contract": sym, "bars": len(cs)})
    return {"fetched": fetched}


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--authorise", action="store_true", help="run the one-time backfill (guarded)")
    g.add_argument("--gap-fetch", action="store_true", help="fetch candles for weekdays without them")
    a = ap.parse_args()
    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        print("ind_backfill: ENGINE_DSN missing", file=sys.stderr)
        return 2
    if a.gap_fetch:
        out = gap_fetch(dsn)
    else:
        with psycopg.connect(dsn, autocommit=True) as conn:
            out = backfill(conn, dt.datetime.now(ia.IST).date())
    print(json.dumps(out, indent=2, default=str))
    return 1 if "refused" in out or "error" in out else 0


if __name__ == "__main__":
    raise SystemExit(main())
