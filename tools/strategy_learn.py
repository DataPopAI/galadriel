"""Nightly learning pass for the S/R battle engine (owner 2026-12-21 03:19; agents/strategy_learner.py). Run by
ops/postsession.sh after the session. Grades the last 30 days' candidates on the futures' 1-minute candles, rolls back
or applies at most one safe-bounded change to <state>/learning/overrides.json (read by the engine at its next start),
writes proposals for the owner, and asks the AI desk model for a short review (summary and flags only).

    python tools/strategy_learn.py [--day YYYY-MM-DD] [--no-ai] [--dry-run]

--dry-run grades and evaluates into a scratch folder and changes nothing."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents import strategy_learner as sl
from engine.ind import sr_battle
from engine.plumbing.paths import state_dir

IST = ZoneInfo("Asia/Kolkata")


def _bars(conn: Any) -> Callable[[dt.date], list[tuple[dt.datetime, float, float, float]]]:
    def get(day: dt.date) -> list[tuple[dt.datetime, float, float, float]]:
        rows = conn.execute(
            "SELECT ts, high, low, close FROM galadriel.candles_1m WHERE instrument = 'FUT' AND session_date = %s "
            "ORDER BY ts",
            (day,),
        ).fetchall()
        return [(r[0].astimezone(IST), float(r[1]), float(r[2]), float(r[3])) for r in rows]

    return get


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", type=dt.date.fromisoformat, default=dt.datetime.now(IST).date())
    ap.add_argument("--no-ai", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    import psycopg  # noqa: PLC0415

    ldir = state_dir() / "learning"
    if a.dry_run:
        scratch = Path(tempfile.mkdtemp(prefix="learn_"))
        for f in ("overrides.json", "changes.jsonl"):
            if (ldir / f).exists():
                (scratch / f).write_bytes((ldir / f).read_bytes())
        ldir = scratch
    sr_battle.apply_overrides(ldir / "overrides.json")
    base = sr_battle.current_params()
    cands = sl.load_candidates(state_dir() / "engine", a.day)
    with psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True, connect_timeout=10) as conn:
        graded = sl.grade(cands, _bars(conn))
    now = dt.datetime.now(IST)
    report = sl.learn(graded, base, ldir, now)
    if not a.no_ai:
        try:
            from agents.llm import CostMeter, LlmGate, client_from_env  # noqa: PLC0415
            from agents.runner import agents_dir  # noqa: PLC0415
            from agents.settings import Settings  # noqa: PLC0415

            s = Settings.from_env()
            d = agents_dir()
            gate = LlmGate(client_from_env(s.base_url, s.timeout_sec),
                           CostMeter(d / "ai_spend.json", s.daily_budget_usd, s.monthly_budget_usd),
                           d / "llm_calls.jsonl")  # fmt: skip
            rev = sl.review(report, gate, s.desk_model, now)
            if rev is not None:
                sl.write_json(ldir / f"review_{a.day.isoformat()}.json", {"ts": now.isoformat(timespec="seconds"),
                                                                          **rev})  # fmt: skip
                report["review"] = rev
        except Exception as exc:  # the review is optional; the deterministic pass already ran
            print(f"strategy_learn: AI review skipped ({str(exc)[:120]})", file=sys.stderr)
    print(json.dumps({k: report.get(k) for k in ("graded", "rollback", "change", "held", "proposals")}, default=str))
    if a.dry_run:
        print(f"dry run: {ldir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
