"""Which desks backed each trade the agents took (read-only).

For every ENTER in ``galadriel.decision_log`` on a session, prints the strategy, side, market bias, the consensus,
the supporting / contradicting / neutral agents with each specialist's direction and confidence at decision time
(from the stages recorded with the decision), and the trade's result from the agents journal.

Usage: python -m tools.trade_support [YYYY-MM-DD]   (default: today, IST)
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from typing import Any

import psycopg

from engine.plumbing.paths import state_dir

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _fills(day: str) -> list[dict[str, Any]]:
    p = state_dir() / "agents" / "agents_journal.jsonl"
    out: list[dict[str, Any]] = []
    if not p.exists():
        return out
    for line in p.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if str(r.get("ts", "")).startswith(day) and r.get("event") in ("FILL_BUY", "FILL_SELL", "FILL_SELL_PART"):
            out.append(r)
    return out


def main(argv: list[str]) -> int:
    day = argv[1] if len(argv) > 1 else dt.datetime.now(IST).date().isoformat()
    with psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True, connect_timeout=10) as conn:
        rows = conn.execute(
            "SELECT ts, strategy_id, scores FROM galadriel.decision_log "
            "WHERE session_date = %s AND action = 'ENTER' ORDER BY ts",
            (day,),
        ).fetchall()
    fills = _fills(day)
    buys = [f for f in fills if f["event"] == "FILL_BUY"]
    print(f"{day}: {len(rows)} ENTER decisions, {len(buys)} paper entries")
    for ts, sid, raw in rows:
        sc = raw or {}
        st = sc.get("stages") or {}
        al = st.get("2_4_alignment") or {}
        tr = st.get("5_trend") or {}
        print(
            f"\n{ts.astimezone(IST):%H:%M:%S} {sid} bias={sc.get('market_bias')} consensus={sc.get('consensus_score')}"
            f" specialists={al.get('specialists_score', al.get('score'))}"
        )
        print(f"  supporting={sc.get('supporting_agents')} contradicting={sc.get('contradicting_agents')}"
              f" neutral={sc.get('neutral_agents')}")  # fmt: skip
        if tr:
            print(
                f"  engine: regime={tr.get('regime')} score={tr.get('score')} "
                f"strategies_agent={tr.get('strategies_agent')}"
            )
    print("\nentries:")
    for f in fills:
        head = f"  {str(f.get('ts'))[11:19]} {f['event']} {f.get('strategy', '')} {f.get('side', '')}"
        print(f"{head} {f.get('strike', '')} desks={f.get('desks')} consensus={f.get('consensus')} "
              f"pnl={f.get('pnl')} reason={f.get('reason')}")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
