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

from agents.llm import CostMeter, LlmGate, client_from_env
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
    rt.orch.last_cycle = None
    rt.think(now.replace(hour=11) if now.time() < dt.time(9, 25) else now)
    ov = rt.orch.view()
    for k in ("reports", "memory", "strategies", "decision", "market_bias", "decision_status"):
        print(f"\n== {k}\n" + json.dumps(ov.get(k), indent=1, default=str))
    rt.tick(now)
    print("\n== risk\n" + json.dumps(rt.orch.risk, indent=1, default=str))
    print("\n== execution\n" + json.dumps(rt.orch.execution, indent=1, default=str))
    print("\n== spend", json.dumps(gate.meter.view()))
    for line in (tmp / "calls.jsonl").read_text().splitlines():
        c = json.loads(line)
        print(c.get("role"), c.get("model"), "in", c.get("in"), "cached", c.get("cached"), "out", c.get("out"),
              c.get("ms"), "ms", "$", c.get("usd"), c.get("error") or "")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
