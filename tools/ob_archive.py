"""Post-session archive: one replay, both desks (BUILD_PLAN 2.4, 6, 7; Orderbook §6.10; Indicators §8.5, §11).

    tools/ob_archive.py /var/lib/galadriel/recordings/2026-12-02

Replays the recording with the prior context loaded exactly as START loads it, then writes:

* Orderbook: footprint_1m, extreme_tick_cells, unfinished_auctions, cluster_zones and the session's own
  percentile samples (the next session's §6.10 prior), in one transaction.
* Indicators (the daily job, §8.5): today's completed 1-minute bars into candles_1m (LIVE_FEED, so the
  archive stays current with zero history requests); gap repair from stored candles for any session
  between the watermark and today; today's session_indicators row from the live accumulators (TICK
  tier); naked POCs; the §11.4 closing-hour row; the watermark; the maturity register.

Idempotent: no row is ever overwritten, so a second run writes nothing new. A calc_version mismatch
halts the Indicators part (§8.10). The one-time backfill is a separate entry point (tools/ind_backfill.py)
and is required first. Uses ENGINE_DSN.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psycopg

from engine.plumbing import ind_archive as ia
from engine.plumbing.candle_poller import day_candles, exchange_candles
from engine.plumbing.clock import IST
from engine.plumbing.ob_archive import load_prior_samples, session_type_for, write_session
from engine.plumbing.recorder import Kind, read_stream
from shared.config import startup
from tools.ob_replay import _hours, _meta, run


def indicators_daily(  # noqa: PLR0917
    conn: psycopg.Connection, cfg: Any, day: dt.date, stype: str, report: dict[str, Any], ob: Any, ind: Any,
    lot: int | None, t_open: dt.time, t_close: dt.time, bps: int, session: Path | None = None,
) -> dict[str, Any]:  # fmt: skip
    out: dict[str, Any] = {}
    wm, done, _ = ia.read_watermark(conn)
    if not done:
        return {"skipped": "one-time backfill not completed: run tools/ind_backfill.py --authorise"}
    if (n := ia.calc_version_mismatch(conn, cfg)) > 0:
        return {"halted": f"calc_version mismatch on {n} rows: authorised recompute required (§8.10)"}
    live = {b.bar_ts: (b.open * ob.tick, b.high * ob.tick, b.low * ob.tick, b.close * ob.tick, b.volume)
            for b in ob.fp.bars}  # fmt: skip
    # OHLCV from the exchange's own candles where recorded (candle_poller); derived prints miss trades
    # between conflated pushes. Minutes the exchange did not return keep the print-built bar.
    xc: dict[int, Any] = {}
    cpath = None if session is None else session / "candles.galrec"
    if cpath is not None and cpath.exists():
        xc = exchange_candles(r.json() for r in read_stream(cpath) if r.kind is Kind.JSON)
    if not xc:  # nothing recorded (the recorder predates candle_poller, or it failed): one request now
        try:
            from engine.plumbing.fyers_auth import TokenStore  # noqa: PLC0415
            from engine.plumbing.paths import sdk_log_dir, token_path  # noqa: PLC0415

            rec = TokenStore(token_path(), os.environ["DASHBOARD_LOGIN_SECRET"]).load()
            if rec is not None:
                resp = day_candles(rec.app_id, rec.access_token, ob.ticker, day, str(sdk_log_dir()) + "/")
                xc = exchange_candles([{"resp": resp}])
        except Exception as exc:  # the archive still completes from the print-built bars
            out["candle_fetch_error"] = repr(exc)
    open_ns = int(dt.datetime.combine(day, t_open, IST).timestamp()) * 1_000_000_000
    close_ns = int(dt.datetime.combine(day, t_close, IST).timestamp()) * 1_000_000_000
    merged = {**live, **{t: (o, h, lo, c, int(v)) for t, (o, h, lo, c, v) in xc.items() if open_ns <= t < close_ns}}
    out["candle_source"] = {
        "exchange": sum(1 for t in merged if t in xc),
        "prints": sum(1 for t in merged if t not in xc),
    }
    bars = [(t, *merged[t]) for t in sorted(merged)]
    out["live_bars"] = ia.write_live_bars(conn, ob.ticker, bars, stype, lot)
    repaired = []
    for d in ia.pending_sessions(conn, wm, day - dt.timedelta(days=1)):
        prior = ia.load_prior(conn, cfg, d, bps)
        sym, slot, st, cb = ia.candle_bars(conn, d)
        row = ia.row_from_candles(cfg, d, st, sym, cb, prior.trailing_full_vols, prior.close, slot, t_open)
        if row is not None and ia.write_row(conn, cfg, row):
            ia.update_naked(conn, cfg, row)
            ia.write_close_analysis(conn, ia.close_analysis(conn, cfg, row, None, t_close, None))
            ia.set_watermark(conn, cfg, d)
            repaired.append(d.isoformat())
    out["gap_repaired"] = repaired
    # weekdays after the watermark with no stored candles: a holiday, or a gap needing one history request
    # (tools/ind_backfill.py --gap-fetch). Reported, never silently skipped (§8.6).
    have = {r[0] for r in conn.execute(
        "SELECT DISTINCT session_date FROM galadriel.candles_1m WHERE instrument = 'FUT' AND session_date > %s",
        (wm or day,),
    ).fetchall()}  # fmt: skip
    probe = (wm or day) + dt.timedelta(days=1)
    unknown = []
    while probe < day:
        if probe.weekday() < 5 and probe not in have:
            unknown.append(probe.isoformat())
        probe += dt.timedelta(days=1)
    out["weekdays_without_candles"] = unknown
    row = ia.row_from_desk(cfg, ind, stype, lot)
    wrote = ia.write_row(conn, cfg, row)
    out["session_row"] = "written" if wrote else "exists"
    if wrote:
        out["naked"] = ia.update_naked(conn, cfg, row)
        fm = [(b.bar_ts, b.delta, b.volume) for b in ob.fp.bars]
        ia.write_close_analysis(conn, ia.close_analysis(conn, cfg, row, fm, t_close, row.profile.unclassified_pct()))
        ia.set_watermark(conn, cfg, day)
    out["maturity"] = {m["feature"]: m["status"] for m in ia.maturity_register(conn, day + dt.timedelta(days=1))}
    out["atp_drift_max"] = report["indicators"]["atp_drift_max"]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("session", type=Path)
    ap.add_argument("--session-hours", dest="hours")
    a = ap.parse_args()
    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        print("ob_archive: ENGINE_DSN missing", file=sys.stderr)
        return 2
    cfg = startup()
    day = dt.date.fromisoformat(a.session.name)
    meta = _meta(a.session)
    opt_exp = meta.get("options", {}).get("expiry")
    stype = session_type_for(day, [dt.date.fromisoformat(str(opt_exp))] if opt_exp else [])
    t_open, t_close = _hours(meta, a.hours)
    bps = max(1, (t_close.hour * 60 + t_close.minute) - (t_open.hour * 60 + t_open.minute))
    lot = int(meta["future"]["lot_size"])
    with psycopg.connect(dsn, autocommit=True) as conn:
        prior_day, prior = load_prior_samples(conn, day, stype, list(cfg.exe.STATS_SESSION_TYPES or ()))
        ind_prior = ia.load_prior(conn, cfg, day, bps)
        report, desk, ind = run(a.session, a.hours, prior, ind_prior)
        counts = write_session(conn, desk, stype)
        ind_out = indicators_daily(conn, cfg, day, stype, report, desk, ind, lot, t_open, t_close, bps, a.session)
    print(
        json.dumps(
            {
                "session": day.isoformat(),
                "session_type": stype,
                "prior_session": str(prior_day),
                "written": counts,
                "indicators": ind_out,
                "bars": report["bars"],
                "data_state": report["data_state"],
            },
            indent=2,
            default=str,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
