"""Grade the swing level ledger against what price did next (owner 2026-12-23 12:40).

    tools/swing_level_grade.py [--horizon 5]

Each ledger row (a stock's levels after a session's close) is graded over the following ``--horizon`` daily candles
(engine/ind/swing_level_grade.py) once they exist. Summaries: Tier A (TBT order book) against Tier B (data socket
only), by strength, and with or without an options source in the level. Read-only.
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

from engine.ind.swing_level_grade import grade_levels, summarise

OPTION_SOURCES = ("OI wall", "gamma flip", "IV 3-week")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", type=int, default=5)
    a = ap.parse_args()
    groups: dict[str, list[dict[str, Any]]] = {}
    with psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True) as conn:
        rows = conn.execute(
            "SELECT underlying, session_date, tier, last, atr, levels FROM galadriel.swing_level_ledger "
            "ORDER BY session_date"
        ).fetchall()
        for name, day, tier, last, atr, levels in rows:
            fwd = conn.execute(
                "SELECT high, low, close FROM galadriel.swing_candles WHERE underlying = %s AND kind = 'EQ' AND "
                "tf = '1d' AND ts > %s ORDER BY ts LIMIT %s",
                (name, dt.datetime.combine(day, dt.time(23, 0)), a.horizon),
            ).fetchall()
            if not fwd or not atr or last is None:
                continue
            graded = grade_levels(levels, [{"h": h, "l": lo, "c": c} for h, lo, c in fwd], float(atr), float(last),
                                  "first_passage")  # fmt: skip
            for z, r in zip(levels, graded, strict=True):
                opt = any(str(s).startswith(OPTION_SOURCES) or "OI wall" in str(s) for s in z.get("sources") or [])
                for key in (f"tier_{tier}", f"tier_{tier}_{'options' if opt else 'no_options'}",
                            f"strength_{r.get('strength')}"):  # fmt: skip
                    groups.setdefault(key, []).append(r)
    print(json.dumps({"horizon": a.horizon, "ledger_rows": len(rows),
                      "groups": {k: summarise(v) for k, v in sorted(groups.items())}}, default=str))  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
