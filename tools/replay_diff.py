"""Side-by-side trades of two replay directories (read-only).

    python -m tools.replay_diff NEW_DIR OLD_DIR 2026-12-07 2026-12-08

Prints, per day, each run's trades (time, strategy, side, lots, entry, exit, P&L, exit reason, and the
day-context / gamma / opening-range fields when present) and the trade-management summary.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

KEYS = ("entry_ts", "ts", "strategy", "side", "lots", "entry", "exit", "pnl", "pnl_net", "exit_reason", "reason", "why")
CTX = ("day_context", "ctx", "size", "ctx_size", "gamma", "or_state", "opening_range")


def _short(v: Any) -> str:
    s = json.dumps(v, default=str) if isinstance(v, (dict, list)) else str(v)
    return s if len(s) <= 160 else s[:157] + "..."


def show(run: Path, day: str) -> None:
    p = run / f"{day}.json"
    if not p.exists():
        print(f"  {run.name}: no {p.name}")
        return
    d = json.loads(p.read_text())
    a = d.get("agents") or {}
    print(
        f"  {run.name}: commit {d.get('commit')} trades {a.get('trades')} wins {a.get('wins')} net {a.get('pnl_net')}"
    )
    items = a.get("list") or []
    if items and isinstance(items[0], dict):
        print("    keys:", ",".join(sorted(items[0])))
    for t in items:
        if not isinstance(t, dict):
            print("   ", _short(t))
            continue
        row = " | ".join(f"{k}={_short(t[k])}" for k in KEYS if k in t)
        print("   ", row)
        for k in CTX:
            if t.get(k) is not None:
                print(f"       {k}: {_short(t[k])}")
        for k, v in t.items():
            if isinstance(k, str) and k.startswith(("exit", "legs")) and k not in KEYS:
                print(f"       {k}: {_short(v)}")
    tm = d.get("trade_management") or {}
    for k in ("exit_rules", "partial_exits", "previous_rules_pnl_net", "difference_vs_previous_rules"):
        if k in tm:
            print(f"    tm.{k}: {_short(tm[k])}")


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    new, old, days = Path(argv[0]), Path(argv[1]), argv[2:]
    for day in days:
        print(f"== {day}")
        show(new, day)
        show(old, day)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
