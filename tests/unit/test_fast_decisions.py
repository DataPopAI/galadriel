"""Fast decisions (owner 2026-12-14 17:30): no model call between a trigger and the order. The desks analyse in the
background on their timers; an entry is decided on their latest VALID reports; the Strategies agent advises in the
background and its answer is used by later decisions while it is current."""

from __future__ import annotations

import datetime as dt
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from tests.unit.test_agents import NOW, brief_reply, runtime, view


def _slow_strategies(gate: threading.Event) -> Any:
    def reply(m: str, system: str, u: str) -> dict[str, Any]:
        if "STRATEGIES AGENT" in system:
            gate.wait(5.0)  # Opus thinking: the decision must not wait for this
        return brief_reply(m, system, u)

    return reply


def test_the_decision_does_not_wait_for_the_strategies_agent(tmp_path: Path) -> None:
    release = threading.Event()
    rt = runtime(tmp_path, responder=_slow_strategies(release))
    rt.orch.s = replace(rt.orch.s, strategies_sync=False)
    t0 = time.perf_counter()
    rt.think(NOW)  # first cycle: the desks brief (no reports yet → waited for), the agent is asked in the background
    took = time.perf_counter() - t0
    assert took < 2.0  # the Strategies agent holds its answer 5 s: the decision did not wait for it
    assert rt.orch.strat_job is not None
    assert rt.orch.decision is not None
    # without a current answer the setup is "none" — the code paths (selection / trend / ORB) still decide
    assert rt.orch.setup is None
    release.set()
    rt.orch.strat_job[0].result()
    t = NOW + dt.timedelta(seconds=10)
    rt.view = view(t)
    rt.think(t)
    assert rt.orch.setup is not None  # harvested
    assert rt.orch.setup.get("strategy") == "sweep_reversal"
    assert rt.orch._current_setup(t)["setup_valid"]
    old = NOW + dt.timedelta(seconds=rt.orch.s.setup_ttl_sec + 30)
    assert not rt.orch._current_setup(old)["setup_valid"]  # past its validity: not used


def test_valid_reports_are_reused_and_only_stale_desks_rerun(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    rt.think(NOW)
    calls0 = len(rt.gate.client.calls)  # type: ignore[attr-defined]
    rt.orch.last_cycle = None  # allow another entry cycle at once
    rt.orch.seen_plans = set()
    t = NOW + dt.timedelta(seconds=5)
    rt.view = view(t)
    rt.think(t)
    new_calls = rt.gate.client.calls[calls0:]  # type: ignore[attr-defined]
    desk_calls = [c for c in new_calls if "STRATEGIES" not in c[1] and "MEMORY" not in c[1]]
    assert desk_calls == []  # the reports (5 s old, valid 90 s) were reused: no desk waited on
