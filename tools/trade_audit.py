"""Reconstruct every paper trade of a session from its decision chain (read-only).

For each FILL_BUY in the agents journal: the ORDER → RISK → (REPRICED) → DECISION → CYCLE chain from the decision
trace, the decision's stages from ``galadriel.decision_log``, each specialist's report on the decision's snapshot
from ``galadriel.agent_analysis`` (direction, confidence, quality, age at decision time), the MRTIE state of that
cycle, the plan (level, stop, invalidation), and the exit: the management decision that closed it with the Structure
Engine / Confirmation Engine state at the exit, the stop moves and the classified exit kind.

Usage: python -m tools.trade_audit [YYYY-MM-DD] [--json PATH]   (default: today, IST)
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from typing import Any

from engine.plumbing.paths import state_dir

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
EXIT_KIND = {
    "STRUCTURE_REVERSED_5M": "STRUCTURE_ENGINE",
    "STRUCTURE_BROKEN_5M": "STRUCTURE_ENGINE",
    "STRUCTURE_BROKEN_5M_PARTIAL": "STRUCTURE_ENGINE",
    "STRUCTURAL_INVALIDATION": "STRUCTURE_ENGINE",
    "STOP": "HARD_STOP_LOSS",
    "BREAKEVEN_STOP": "HARD_STOP_LOSS (moved to breakeven)",
    "TRAIL": "HARD_STOP_LOSS (structural trail)",
    "PREMIUM_BACKSTOP": "HARD_STOP_LOSS (premium backstop)",
    "TARGET": "TARGET",
    "TARGET1": "TARGET",
    "TARGET2": "TARGET",
    "WEAKENING": "CONTINUATION_DETERIORATION",
    "MAX_LOSS_EMERGENCY": "MAX_LOSS / RISK LIMIT",
    "DAILY_LOSS_LIMIT": "MAX_LOSS / RISK LIMIT",
    "HARD_FLAT": "RISK_LIMIT (15:15 hard flat)",
    "TIME_STOP": "MAX_HOLDING_TIME (strategy time stop)",
    "STOP_FLATTEN": "MANUAL",
    "MANUAL": "MANUAL",
    "RECONCILED_FLAT": "TECHNICAL (broker reconciliation)",
}


def _rows(path: Any, day: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        # DTME_AUDIT rows carry "timestamp", not "ts" (they were silently skipped before 2026-12-14 16:21)
        if str(r.get("ts") or r.get("timestamp") or "").startswith(day):
            out.append(r)
    return out


def _t(x: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(x))
    except ValueError:
        return None


def _db(day: str, ids: list[str], snaps: list[str]) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        return {}, {}
    import psycopg  # noqa: PLC0415

    with psycopg.connect(dsn, autocommit=True, connect_timeout=10) as conn:
        dl = conn.execute(
            "SELECT decision_id, scores FROM galadriel.decision_log WHERE session_date = %s AND decision_id = ANY(%s)",
            (day, ids),
        ).fetchall()
        aa = conn.execute(
            "SELECT snapshot_id, agent, ts, direction, confidence, data_quality, status, report "
            "FROM galadriel.agent_analysis WHERE snapshot_id = ANY(%s)",
            (snaps,),
        ).fetchall()
    reps: dict[str, list[dict[str, Any]]] = {}
    for sid, agent, ts, d, c, q, st, rep in aa:
        r = rep or {}
        reps.setdefault(str(sid), []).append({
            "agent": agent, "ts": str(ts), "direction": d, "confidence": c, "quality": q, "status": st,
            "interpretation": str(r.get("interpretation") or r.get("thesis") or "")[:160],
            "setup_valid": r.get("setup_valid"), "strategy": r.get("strategy"),
            "veto_reason_code": r.get("veto_reason_code"),
        })  # fmt: skip
    return {str(k): v or {} for k, v in dl}, reps


def audit(day: str) -> list[dict[str, Any]]:
    sd = state_dir() / "agents"
    jr = _rows(sd / "agents_journal.jsonl", day)
    tr = _rows(sd / "trace" / f"{day}.jsonl", day)
    orders = [e for e in tr if e.get("kind") == "ORDER"]
    by_dec: dict[str, dict[str, Any]] = {}
    for e in tr:
        d = (e.get("detail") or e).get("decision_id") or e.get("decision_id")
        if d:
            by_dec.setdefault(str(d), {}).setdefault(str(e.get("kind")), []).append(e)
    cycles = {str(e.get("trace_id")): e for e in tr if e.get("kind") == "CYCLE"}
    trades: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for r in jr:
        ev = r.get("event")
        if ev == "FILL_BUY":
            cur = {"buy": r, "events": [], "sells": []}
            trades.append(cur)
        elif cur is not None and ev in ("FILL_SELL", "FILL_SELL_PART"):
            cur["sells"].append(r)
        elif cur is not None and ev in ("STOP_MOVED", "DTME_AUDIT"):
            cur["events"].append(r)
    for t in trades:
        b = t["buy"]
        tb = _t(b["ts"])
        # the ORDER whose fill opened it: same second (the order and the fill are logged in one call)
        o = min(orders, key=lambda e: abs(((_t(e["ts"]) or tb) - tb).total_seconds()) if tb else 0, default=None)
        did = str(((o or {}).get("detail") or o or {}).get("decision_id") or "")
        t["decision_id"] = did
        chain = by_dec.get(did, {})
        dec = (chain.get("DECISION") or [{}])[0]
        t["trace_id"] = dec.get("trace_id")
        t["cycle"] = cycles.get(str(dec.get("trace_id")), {})
        t["chain"] = {k: [{kk: (v.get("detail") or v).get(kk) for kk in ("verdict", "reason", "decision", "strategy",
                                                                          "consensus", "stage", "why", "from",
                                                                          "to", "status", "avg_price")}
                          | {"ts": v.get("ts")} for v in vs] for k, vs in chain.items()}  # fmt: skip
    ids = [t["decision_id"] for t in trades if t["decision_id"]]
    snaps = [str(t["trace_id"]) for t in trades if t.get("trace_id")]
    try:
        dl, reps = _db(day, ids, snaps)
    except Exception as e:  # the file part still prints
        dl, reps = {}, {}
        print(f"(database not read: {e})")
    for t in trades:
        t["decision_log"] = dl.get(t["decision_id"]) or {}
        t["reports"] = reps.get(str(t.get("trace_id")), [])
    return trades


def _fmt(t: dict[str, Any], n: int) -> list[str]:
    b, cyc = t["buy"], t["cycle"]
    det = cyc.get("detail") or cyc
    sc = t["decision_log"]
    st = sc.get("stages") or {}
    m = b.get("mgmt") or {}
    out = [f"#{n} {b['ts'][11:19]} {b.get('strategy')} BUY {b.get('strike')} {b.get('side')} x{b.get('lots')} "
           f"@{b.get('entry')}  decision {t['decision_id']}"]  # fmt: skip
    out.append(f"  level: {b.get('level_price')!s}  entry_fut {b.get('entry_fut')}  invalidation "
               f"{b.get('invalidation')}  stop_fut0 {m.get('stop_fut0', m.get('stop_fut'))}  stop_prem {b.get('stop')} "
               f"tgt_prem {b.get('target')}  risk_pts {m.get('risk_pts')}")  # fmt: skip
    mr = det.get("mrtie") or {}
    out.append(f"  MRTIE {mr.get('direction')}/{mr.get('strength')}/{mr.get('health')} score {mr.get('score')}  "
               f"market_bias(specialists) {sc.get('market_bias')}  selection {det.get('selection')}")  # fmt: skip
    out.append(f"  path: {'selection/trend (_decide_trend)' if '5_trend' in st else 'agent setup (stages 2-7)'}  "
               f"stage1b {st.get('1b_direction')}  gate {st.get('1c_gate')}  direction {sc.get('market_direction')}  "
               f"consensus {sc.get('consensus_score')}  "
               f"support {sc.get('supporting_agents')} against {sc.get('contradicting_agents')} "
               f"neutral {sc.get('neutral_agents')}")  # fmt: skip
    if "5_trend" in st:
        out.append(f"  5_trend: {json.dumps(st.get('5_trend'), default=str)[:300]}")
    out.append(f"  2_4: {json.dumps(st.get('2_4_alignment'), default=str)[:200]}  6: {st.get('6_critical')}")
    tb = _t(b["ts"])
    for r in sorted(t["reports"], key=lambda x: str(x["agent"])):
        age = None
        rt = _t(r["ts"])
        if rt and tb:
            age = round((tb - rt).total_seconds())
        extra = (f" setup_valid={r['setup_valid']} strat={r['strategy']} veto={r['veto_reason_code']}"
                 if r["agent"] == "strategies" else "")  # fmt: skip
        out.append(f"  {r['agent']:<10} {r['direction']} {r['confidence']} {r['quality']} {r['status']} "
                   f"(report {age}s before fill){extra} — {r['interpretation'][:110]}")  # fmt: skip
    if not t["reports"]:
        out.append("  (no specialist reports found for the decision's snapshot)")
    for k in ("RISK", "REPRICED", "ORDER"):
        for e in t["chain"].get(k, []):
            out.append(f"  {k}: " + " ".join(f"{kk}={v}" for kk, v in e.items() if v is not None)[:200])
    for e in t["events"]:
        if e.get("event") == "STOP_MOVED":
            out.append(f"  STOP_MOVED {e['ts'][11:19]} → {e.get('stop_fut', e.get('stop'))} {e.get('reason')}")
    for e in t["events"]:
        if e.get("event") == "DTME_AUDIT":
            se = e.get("structure_engine") or {}
            out.append(f"  EXIT RULE {e.get('timestamp', '')[11:19]} {e.get('triggered_exit_rule')} "
                       f"[{e.get('exit_class') or EXIT_KIND.get(str(e.get('triggered_exit_rule')), 'UNEXPLAINED')}] "
                       f"structure {se.get('structure_state')} / {se.get('stage')} C={se.get('confirmation')} "
                       f"overshoot {e.get('stop_overshoot_pts')} conditions "
                       f"{e.get('conditions')} fut {e.get('fut')} stop_fut {e.get('stop_fut')} entry_fut "
                       f"{e.get('entry_fut')} band {e.get('band')} mfe {e.get('mfe_pts')} "
                       f"mae {e.get('mae_pts')}")  # fmt: skip
    for s in t["sells"]:
        out.append(f"  {s['event']} {s['ts'][11:19]} @{s.get('exit')} reason {s.get('reason')} pnl {s.get('pnl')}")
    return out


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    day = args[0] if args else dt.datetime.now(IST).date().isoformat()
    trades = audit(day)
    print(f"{day}: {len(trades)} paper trades")
    for i, t in enumerate(trades, 1):
        print("\n".join(_fmt(t, i)))
    if "--json" in argv:
        p = argv[argv.index("--json") + 1]
        with open(p, "w") as f:
            json.dump(trades, f, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
