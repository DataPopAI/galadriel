"""Read-only post-deploy check of the coordinated trading system (owner brief 2026-12-12).

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python -m tools.orch_check'

Prints: migration 0020's tables and the engine role's privileges on them (as ENGINE_DSN), row counts, the
agents' WAL files and what the journal refused, the newest recordings / signals days.
"""

from __future__ import annotations

import os
import sys

from engine.plumbing.paths import state_dir

TABLES = ("market_snapshots", "agent_analysis", "trade_proposals", "active_positions", "trading_rules",
          "trading_memory", "agent_performance", "trade_log", "trade_events", "decision_log")  # fmt: skip


def main() -> int:
    import psycopg  # noqa: PLC0415

    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        print("ENGINE_DSN missing")
        return 2
    with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as conn:
        user = conn.execute("select current_user").fetchone()
        print("connected as", user[0] if user else None)
        for t in TABLES:
            row = conn.execute(
                "select has_table_privilege(current_user, %s, 'INSERT'), "
                "has_table_privilege(current_user, %s, 'SELECT')",
                (f"galadriel.{t}", f"galadriel.{t}"),
            ).fetchone()
            n = conn.execute(f"select count(*) from galadriel.{t}").fetchone()  # noqa: S608 - fixed names
            print(
                f"{t:20s} insert={row[0] if row else None} select={row[1] if row else None} rows={n[0] if n else None}"
            )
    sd = state_dir()
    wal = sd / "agents" / "wal"
    print("WAL files:", sorted(p.name for p in wal.glob("*.wal.jsonl"))[-3:] if wal.exists() else "none yet")
    rec = sd / "recordings"
    print("recordings:", sorted(p.name for p in rec.iterdir())[-5:] if rec.exists() else None)
    sig = sd / "signals"
    print("signals:", sorted(p.name for p in sig.glob("2026-*.json"))[-6:] if sig.exists() else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
