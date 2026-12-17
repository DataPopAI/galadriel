"""The option-chain archive, the daily IV history and the S/R battle archive (owner 2026-12-18 01:01).

    tools/chain_archive.py follow                     # the session: run by galadriel-archive.service from 08:56
    tools/chain_archive.py day 2026-12-17             # reconcile one recorded day: chain rows, IV history, battle
    tools/chain_archive.py iv 2026-12-08 2026-12-17   # IV history for every recorded day in the range

See engine/plumbing/chain_archive.py for what is written and how. Uses ENGINE_DSN. Never writes during a replay:
it reads only the recordings of real sessions and the live view's own battle file.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psycopg

from engine.ind.sr_battle import battle_path
from engine.plumbing import chain_archive as ca
from engine.plumbing.live_view import _scan_meta, live_view_path
from engine.plumbing.paths import recordings_dir
from shared.config import startup

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
log = logging.getLogger("galadriel.chain_archive")


def _lot(day_dir: Path) -> int:
    meta = _scan_meta(day_dir / "data.galrec") or {}
    lot = (meta.get("future") or {}).get("lot_size")
    if lot is None:
        raise SystemExit(f"{day_dir}: no lot size in the recording's META")
    return int(lot)


def _max_db() -> int:
    return int(os.environ.get("GALADRIEL_ARCHIVE_MAX_DB_BYTES") or ca.DEFAULT_MAX_DB_BYTES)


def _day(conn: psycopg.Connection, day_dir: Path, cfg: object) -> None:
    opt = cfg.opt  # type: ignore[attr-defined]
    out = ca.reconcile(conn, day_dir, _lot(day_dir), _max_db())
    print(f"{day_dir.name}: chain polls added {out['polls']} ({out['rows']} rows); already stored {out['already']}"
          + (" — PAUSED by the size guard" if out.get("paused") else ""))  # fmt: skip
    print(ca.write_iv(conn, day_dir, opt.IV_SNAPSHOT_TIME, int(opt.IV_SNAPSHOT_MAX_LAG_MIN)))
    d = dt.date.fromisoformat(day_dir.name)
    t, s = ca.sync_battle(conn, battle_path(live_view_path(), d))
    print(f"{day_dir.name}: battle touches {t}, signals {s}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("follow")
    p_day = sub.add_parser("day")
    p_day.add_argument("date")
    p_iv = sub.add_parser("iv")
    p_iv.add_argument("start")
    p_iv.add_argument("end")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = startup()
    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        print("chain_archive: ENGINE_DSN not set", file=sys.stderr)
        return 2
    rec = recordings_dir()
    with psycopg.connect(dsn, autocommit=True) as conn:  # each batch commits in its own transaction
        if a.cmd == "follow":
            today = dt.datetime.now(IST).date()
            day_dir = rec / today.isoformat()
            for _ in range(60):  # the recorder starts at 08:50; wait up to 30 minutes for the chain stream
                if (day_dir / "chain.galrec").exists() and (day_dir / "data.galrec").exists():
                    break
                time.sleep(30)
            else:
                print(f"chain_archive: no recording for {today} (holiday or recorder down)")
                return 0
            time.sleep(20)  # the recorder writes META first; give it a moment
            out = ca.follow(conn, day_dir, _lot(day_dir), battle_path(live_view_path(), today),
                            max_db_bytes=_max_db())  # fmt: skip
            print(f"{today}: chain polls stored {out['polls']} ({out['rows']} rows)")
            return 0
        if a.cmd == "day":
            day_dir = rec / a.date
            if not (day_dir / "chain.galrec").exists():
                print(f"{a.date}: no chain recording")
                return 1
            _day(conn, day_dir, cfg)
            return 0
        d, end = dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end)
        while d <= end:
            day_dir = rec / d.isoformat()
            if (day_dir / "chain.galrec").exists():
                print(ca.write_iv(conn, day_dir, cfg.opt.IV_SNAPSHOT_TIME, int(cfg.opt.IV_SNAPSHOT_MAX_LAG_MIN)))
            d += dt.timedelta(days=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
