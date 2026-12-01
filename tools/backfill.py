"""Run Phase 5 backfill jobs on the VPS (BUILD_PLAN 5.2, 5.4). Never during 09:00-15:45 IST.

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        GALADRIEL_STATE_DIR=/var/lib/galadriel .venv/bin/python tools/backfill.py all'

Jobs run in dependency order: daily -> spot_1m -> futures_1m -> rfr -> iv_atm -> iv_strikes -> assumptions.
A job that already COMPLETED is skipped unless --force (the one-time backfill must not re-trigger
silently — Indicators §8.4). Every request is logged to history_request_log.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.plumbing.backfill_jobs import JOBS, BackfillRefusedError, Runner


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("jobs", nargs="+", choices=[*JOBS, "all"])
    ap.add_argument("--force", action="store_true", help="re-run a job that already completed (logged)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stdout)
    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        print("backfill: ENGINE_DSN missing", file=sys.stderr)
        return 2
    try:
        runner = Runner(dsn, force=args.force)
    except BackfillRefusedError as exc:
        print(f"backfill: {exc}", file=sys.stderr)
        return 1
    todo = list(JOBS) if "all" in args.jobs else [j for j in JOBS if j in args.jobs]
    for job in todo:
        runner.run(job, getattr(runner, f"job_{job}"))
    print(f"backfill: done; {runner.client.requests} requests, {runner.rows} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
