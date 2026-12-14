"""Re-check a session's PAPER entries against the mandatory entry gate (owner 2026-12-14 16:21) — read-only.

For every FILL_BUY in the agents journal: the decision (``galadriel.decision_log``), the MRTIE day state of its entry
cycle (trace CYCLE + the nearest ``galadriel.strategy_selection`` market state for ``confirmed``), the specialists'
bias and reports, and the opportunity's first signal time (counterfactual ledger). Prints what
``agents.decision.overall_direction`` / ``independent_support`` say now, and the trade's result.

The trigger age shown is the age of the OPPORTUNITY's first signal (the ledger keeps one row per strategy / side /
level); the live gate reads the strategy's latest trigger, so this column is an upper bound, not the gate's input.

Usage: python -m tools.entry_gate_review [YYYY-MM-DD]   (default: today, IST)
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from typing import Any

from agents.decision import independent_support, overall_direction
from engine.plumbing.paths import state_dir

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
FAMILY = {"flow_ofi_thin_book": "order_flow", "vp_ib_extension": "profile", "vp_lvn_traversal": "profile",
          "trend_day_momentum": "price", "orb_15m_confirmed": "price"}  # fmt: skip


def _rows(path: Any, day: str) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if str(r.get("ts") or r.get("timestamp") or "").startswith(day):
            out.append(r)
    return out


def main(argv: list[str]) -> int:
    day = argv[1] if len(argv) > 1 else dt.datetime.now(IST).date().isoformat()
    sd = state_dir() / "agents"
    jr = _rows(sd / "agents_journal.jsonl", day)
    tr = _rows(sd / "trace" / f"{day}.jsonl", day)
    try:
        ledger = [r for r in json.loads((sd / "counterfactual_ledger.json").read_text()).get("rows") or []
                  if r.get("day") == day]  # fmt: skip
    except (OSError, ValueError):
        ledger = []
    cycles = {str(e.get("trace_id")): e for e in tr if e.get("kind") == "CYCLE"}
    dec_of = {str((e.get("detail") or e).get("decision_id")): e for e in tr if e.get("kind") == "DECISION"}
    import psycopg  # noqa: PLC0415

    conn = psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True, connect_timeout=10)
    buys = [r for r in jr if r.get("event") == "FILL_BUY"]
    sells = [r for r in jr if r.get("event") == "FILL_SELL"]
    print(f"{day}: {len(buys)} PAPER entries re-checked against the entry gate")
    tot_block = tot_pass = 0.0
    for i, b in enumerate(buys, 1):
        did = str(b.get("decision_id") or "")
        row = conn.execute("SELECT ts, scores FROM galadriel.decision_log WHERE decision_id = %s", (did,)).fetchone()
        ts, sc = (row[0], row[1] or {}) if row else (None, {})
        d = dec_of.get(did) or {}
        cyc = cycles.get(str(d.get("trace_id"))) or {}
        mr = (cyc.get("detail") or cyc).get("mrtie") or {}
        sel = conn.execute(
            "SELECT regime_report->'market_state'->'day' FROM galadriel.strategy_selection WHERE session_date = %s "
            "AND ts <= %s ORDER BY ts DESC LIMIT 1", (day, ts or b["ts"])).fetchone()  # fmt: skip
        day_ms = dict((sel or [None])[0] or {})
        day_ms.update({k: v for k, v in mr.items() if v is not None})  # the cycle's own values win
        now = ts if isinstance(ts, dt.datetime) else dt.datetime.fromisoformat(str(b["ts"]))
        md = overall_direction({"ts": now.isoformat(), "day": day_ms}, str(sc.get("market_bias") or "NEUTRAL"), now)
        reps = {}
        for a, r in (b.get("reports_at_entry") or {}).items():
            reps[a] = {"direction": r.get("direction"), "confidence": r.get("confidence"), "status": "SUCCESS"}
        if not reps:  # fall back on the decision's own grouping
            st = (sc.get("stages") or {}).get("2_4_alignment") or {}
            for a in st.get("supporting") or []:
                reps[a] = {"direction": "SHORT" if b.get("side") == "PE" else "LONG", "confidence": 50}
        sid = str(b.get("strategy"))
        ind, same = independent_support(str(b.get("side")), {"strategy": sid, "family": FAMILY.get(sid)}, reps)
        led = [r for r in ledger if r.get("strategy") == sid and str(r.get("ts")) <= str(b["ts"])]
        sig = (led[-1] if led else {}).get("signal_ts")
        age = None if not sig else round((dt.datetime.fromisoformat(str(b["ts"]))
                                          - dt.datetime.fromisoformat(str(sig))).total_seconds())  # fmt: skip
        codes = [md["code"]] if md["code"] else []
        if not ind:
            codes.append("NO_INDEPENDENT_DESK_CONFIRMATION")
        s = next((x for x in sells if str(x.get("opened")) == str(b.get("opened"))), {})
        pnl = float(s.get("pnl") or 0)
        if codes:
            tot_block += pnl
        else:
            tot_pass += pnl
        print(f"#{i} {str(b['ts'])[11:19]} {sid} {b.get('side')} {b.get('strike')}  MRTIE {day_ms.get('direction')}/"
              f"{day_ms.get('strength')} confirmed={day_ms.get('confirmed')}  bias {sc.get('market_bias')}  "
              f"independent {ind} same-data {same}  opportunity age {age}s  → "
              f"{'REFUSED ' + ', '.join(codes) if codes else 'PASSES'}  | exit {s.get('reason')} "
              f"{pnl:+.2f}")  # fmt: skip
    print(f"refused by the gate: net {tot_block:+.2f}; passing: net {tot_pass:+.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
