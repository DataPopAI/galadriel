"""Archive one recorded session through the Orderbook Desk (BUILD_PLAN 2.4, 6; Orderbook §6.10).

    tools/ob_archive.py /var/lib/galadriel/recordings/2026-12-02

Replays the recording with the prior eligible session's percentile samples loaded exactly as START
loads them, then writes footprint_1m, extreme_tick_cells, unfinished_auctions, cluster_zones and the
session's own samples (for the next session's §6.10 prior) in one transaction. Idempotent: rows are
never overwritten, so a second run writes nothing. Uses ENGINE_DSN.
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

from engine.plumbing.ob_archive import load_prior_samples, session_type_for, write_session
from shared.config import startup
from tools.ob_replay import _meta, run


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
    with psycopg.connect(dsn, autocommit=True) as conn:
        prior_day, prior = load_prior_samples(conn, day, stype, list(cfg.exe.STATS_SESSION_TYPES or ()))
        report, desk = run(a.session, a.hours, prior)
        counts = write_session(conn, desk, stype)
    print(
        json.dumps(
            {
                "session": day.isoformat(),
                "session_type": stype,
                "prior_session": str(prior_day),
                "written": counts,
                "bars": report["bars"],
                "data_state": report["data_state"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
