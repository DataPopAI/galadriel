"""Phase-8 report from whole-system replay summaries (tools/agents_replay.py output).

    python -m tools.replay_report /var/lib/galadriel/replays 2026-12-07 2026-12-08

Per day and combined, for two populations kept apart: the AGENTS' trades (what the coordinated system did) and the
CODE SIMULATION's trades (the live view's tracker on the same plans, with the agents' verdict on each). Metrics: trades,
wins / losses, win rate, net P&L, gross profit / loss, profit factor, max drawdown (on cumulative net P&L), average
reward-to-risk where known, by strategy; decisions by outcome; the veto scorecard; MRTIE states; trace latency p50 /
p95 / p99 and integrity counters; model calls, errors and cost. Prints markdown. Read-only.
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path
from typing import Any


def stats(pnls: list[float]) -> dict[str, Any]:
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gp, gl = sum(wins), -sum(losses)
    cum = peak = dd = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return {"trades": len(pnls), "wins": len(wins), "losses": len(losses),
            "win_rate": round(100 * len(wins) / len(pnls), 1) if pnls else None, "net": round(sum(pnls), 2),
            "gross_profit": round(gp, 2), "gross_loss": round(gl, 2),
            "pf": round(gp / gl, 2) if gl > 0 else (None if not wins else float("inf")),
            "max_dd": round(dd, 2)}  # fmt: skip


def row(name: str, s: dict[str, Any]) -> str:
    return (f"| {name} | {s['trades']} | {s['wins']} / {s['losses']} | {s['win_rate']} | {s['net']:,.0f} | "
            f"{s['gross_profit']:,.0f} / {s['gross_loss']:,.0f} | {s['pf']} | {s['max_dd']:,.0f} |")  # fmt: skip


HDR = (
    "| Population | Trades | Won / lost | Win % | Net ₹ | Gross profit / loss ₹ | PF | Max DD ₹ |\n"
    "|---|---|---|---|---|---|---|---|"
)


def day_report(s: dict[str, Any]) -> tuple[str, list[float], list[dict[str, Any]]]:
    a = s.get("agents") or {}
    at = [t for t in a.get("list") or [] if t.get("status") not in (None, "OPEN")]
    ap = [float(t.get("pnl") or 0) for t in at]
    sim = (s.get("code_sim") or {}).get("trades") or []
    sp = [float(t.get("pnl_net") or 0) for t in sim]
    out = [f"### {s['day']} ({s.get('session_type')}, commit {s.get('commit')}, wall {s.get('wall_min')} min)", "",
           HDR, row("Agents (coordinated system)", stats(ap)),
           row("Code simulation (same plans)", stats(sp)), ""]  # fmt: skip
    out += ["**Agents' trades**", ""] + ([
        f"- {t.get('ts', '')[11:19]} {t.get('strategy')} {t.get('side')} {t.get('strike')} ×{t.get('lots')} "
        f"@ ₹{t.get('entry_premium')} → ₹{t.get('exit_premium')} {t.get('status')} net ₹{t.get('pnl')}"
        f" (previous exit rules ₹{t.get('legacy_pnl')}) exits {t.get('exits')}" for t in a.get("list") or []]
        or ["- none"]) + [""]  # fmt: skip
    by = collections.defaultdict(list)
    for t in sim:
        by[t.get("strategy")].append(float(t.get("pnl_net") or 0))
    out += ["**Code simulation by strategy (agents' verdict per trade)**", "",
            "| Strategy | Trades | Won | Net ₹ | Verdicts |", "|---|---|---|---|---|"]  # fmt: skip
    for k, v in sorted(by.items(), key=lambda kv: -sum(kv[1])):
        ver = collections.Counter(t.get("agents_verdict") for t in sim if t.get("strategy") == k)
        out.append(f"| {k} | {len(v)} | {sum(1 for x in v if x > 0)} | {sum(v):,.0f} | {dict(ver)} |")
    tq = s.get("trade_quality") or {}
    va, vg = tq.get("voc_actual") or {}, tq.get("voc_agent_refusals") or {}
    verd: dict[str, int] = {}
    for c in tq.get("candidates") or []:
        verd[str(c.get("pipeline_verdict"))] = verd.get(str(c.get("pipeline_verdict")), 0) + 1
    out += ["", f"**Veto scorecard**: {s.get('veto_scorecard')}", "",
            f"**Trade-quality evaluator**: model {tq.get('model_outcomes')} outcomes / {tq.get('model_sessions')} "
            f"sessions (walk-forward); candidates {len(tq.get('candidates') or [])} by verdict {verd}; "
            f"VOC of actual vetoes ₹{va.get('total')} (n {va.get('n')}); VOC of the Strategies agent's advisory "
            f"refusals ₹{vg.get('total')} (n {vg.get('n')}, by reason {vg.get('by_reason')})", "",
            f"**Decisions**: {a.get('decisions')}; no-trade reasons {a.get('no_trade_reasons')}; "
            f"live plan but no entry cycle {a.get('live_plan_but_no_cycle')}", "",
            f"**MRTIE states (steps)**: {(s.get('market_state_shadow') or {}).get('steps')}", "",
            f"**Selection engine (shadow) steps**: {(s.get('selection_shadow') or {}).get('steps')}", ""]  # fmt: skip
    tr = s.get("trace") or {}
    lat = tr.get("latency_ms") or {}
    out += ["**Latency (compute, ms; replays freeze market time while a model answers)**", "",
            "| Stage | n | p50 | p95 | p99 | max |", "|---|---|---|---|---|---|"]  # fmt: skip
    for k, v in lat.items():
        if k.startswith(("feed_age", "data_age")):
            continue
        out.append(f"| {k} | {v['n']} | {v['p50']} | {v['p95']} | {v['p99']} | {v['max']} |")
    out += ["", f"**Integrity**: {tr.get('integrity')}; counters {tr.get('counters')}", "",
            f"**Models**: {s.get('model_calls')} calls, {s.get('model_errors')} errors, "
            f"${s.get('cost_usd')}", ""]  # fmt: skip
    return "\n".join(out), ap, sim


def main() -> int:
    folder = Path(sys.argv[1])
    parts, all_a, all_s = [], [], []
    for d in sys.argv[2:]:
        s = json.loads((folder / f"{d}.json").read_text())
        txt, ap, sim = day_report(s)
        parts.append(txt)
        all_a += ap
        all_s += [float(t.get("pnl_net") or 0) for t in sim]
    parts += ["### Combined", "", HDR, row("Agents (coordinated system)", stats(all_a)),
              row("Code simulation (same plans)", stats(all_s)), ""]  # fmt: skip
    text = "\n".join(parts)
    print(text)
    (folder / "REPLAY_REPORT.md").write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
