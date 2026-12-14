"""Run ONE orchestrator entry cycle on a saved live view (a dry run, real models).

``python -m tools.agents_once <view.json>`` — e.g. the output of ``python -m engine.plumbing.live_view
--check <date> <view.json>``. Prints the three specialist reports (one snapshot), the Memory agent's context,
the Strategies agent's setup, the central decision and the risk verdict, plus tokens and cost. Nothing is traded
and no state is written outside a temp folder.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
from pathlib import Path

from agents.decision import decide, specialist_score
from agents.llm import CostMeter, LlmGate, client_from_env
from agents.plans import trade_plans
from agents.protocol import make_snapshot
from agents.risk import PaperBook
from agents.runner import AgentRuntime
from agents.settings import Settings
from engine.plumbing.clock import IST
from shared.config import startup


def main() -> int:
    view = json.loads(Path(sys.argv[1]).read_text())
    bars = [b for b in view.get("bars") or [] if b.get("t")]
    now = dt.datetime.fromisoformat(str(bars[-1]["t"])).astimezone(IST) if bars else dt.datetime.now(IST)
    s = Settings.from_env()
    tmp = Path(tempfile.mkdtemp(prefix="agents_once_"))
    gate = LlmGate(
        client_from_env(s.base_url, s.timeout_sec), CostMeter(tmp / "spend.json", 2.0, 2.0), tmp / "calls.jsonl"
    )
    cfg = startup()
    rt = AgentRuntime(cfg, s, gate, PaperBook(tmp / "book.json", tmp / "j.jsonl", float(cfg.risk.PAPER_CAPITAL)))
    view.setdefault("live", {})["data_ts"] = now.isoformat()  # the saved view is "fresh" for the dry run
    rt.view, rt.armed = view, True
    o = rt.orch
    # one full analysis cycle on one snapshot, forced (a saved view's signals are usually older than 10 min, so
    # the plans may all be blocked: the models still answer and the decision engine still decides)

    snap = make_snapshot(view, now)
    plans = trade_plans(view, rt.reg, cfg, now)
    rt.memory.preload(now.date())
    mem = rt.memory.context_for(plans, {})
    o.memory_agent.run(now, ("dry",), mem, plans)
    o._specialists(now, view, snap, mem, set(), force=True)
    o.bias.update(specialist_score(o.reports))
    rules = [r["text"] for r in mem["rules"]]
    payload = {"reports": o.reports, "memory": {"curated": o.memory_agent.out, "rules": rules},
               "trade_plans": plans, "sr_zones": view.get("sr_zones"), "market_bias": o.bias.state}  # fmt: skip
    o.setup = o.strategies.run(now, snap, payload, plans)
    o._market_state(view, now, plans)  # MRTIE on this cycle's reports: the entry gate reads it
    o.decision = decide(snap, o.reports, o.setup, plans, o.bias, now, market=o.market_state)
    ov = o.view()
    print(f"plans: {len(plans)} ({sum(1 for p in plans if not p.get('blocked'))} unblocked)")
    for k in ("reports", "memory", "strategies", "decision", "market_bias"):
        print(f"\n== {k}\n" + json.dumps(ov.get(k), indent=1, default=str))
    print("\n== spend", json.dumps(gate.meter.view()))
    for line in (tmp / "calls.jsonl").read_text().splitlines():
        c = json.loads(line)
        print(c.get("role"), c.get("model"), "in", c.get("in"), "cached", c.get("cached"), "out", c.get("out"),
              c.get("ms"), "ms", "$", c.get("usd"), c.get("error") or "")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
