"""Ask the five desk agents and the Execution agent ONCE on a saved live view (a dry run, real model).

``python -m tools.agents_once <view.json>`` — e.g. the output of ``python -m engine.plumbing.live_view
--check <date> <view.json>``. Prints each brief (without its facts), the decision and what the risk code
would say, plus tokens and cost. Nothing is traded and no state is written outside a temp folder.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
from pathlib import Path

from agents.facts import DESKS, desk_facts
from agents.llm import CostMeter, LlmGate, client_from_env
from agents.risk import PaperBook, quote_for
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
        client_from_env(s.base_url, s.timeout_sec), CostMeter(tmp / "spend.json", 1.0, 1.0), tmp / "calls.jsonl"
    )
    cfg = startup()
    rt = AgentRuntime(cfg, s, gate, PaperBook(tmp / "book.json", tmp / "j.jsonl", float(cfg.risk.PAPER_CAPITAL)))
    rt.view, rt.armed = view, True
    mem = rt.memory_facts()
    briefs = {}
    for d in DESKS:
        f = desk_facts(d, view, now, mem)
        b = rt.desks[d].run(now, f, rt.price(), "dry_run")
        briefs[d] = b
        print(f"\n== {d} ({len(json.dumps(f))} chars of facts)")
        print(json.dumps({k: v for k, v in b.items() if k != "facts"}, indent=1, default=str))
    ctx = rt.exec_context(now)
    print(f"\n== trade_plans ({len(ctx['trade_plans'])})\n" + json.dumps(ctx["trade_plans"], indent=1, default=str))
    dec = rt.exe.run(now, "dry_run", ctx, briefs, ())
    print("\n== execution\n" + json.dumps(dec, indent=1, default=str))
    if dec["action"] == "ENTER":
        q = quote_for(view, str(dec["side"]), float(dec["strike"]), now)
        plans = rt.exec_context(now)["trade_plans"]
        plan = next((p for p in plans if p["strategy"] == dec.get("strategy")), None)
        v = rt.guard.check_entry(dec, q, rt.book, now.replace(hour=11), rt.t_open, rt.t_close, True, plan)
        print(f"risk code (as if 11:00): {v.reason} lots={v.lots} {v.detail}")
    print("\n== spend", json.dumps(gate.meter.view()))
    for line in (tmp / "calls.jsonl").read_text().splitlines():
        c = json.loads(line)
        print(c.get("role"), c.get("model"), "in", c.get("in"), "cached", c.get("cached"), "out", c.get("out"),
              c.get("ms"), "ms", "$", c.get("usd"), c.get("error") or "")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
