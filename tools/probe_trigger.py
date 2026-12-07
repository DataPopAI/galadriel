"""Read-only probe: replay a recorded day through the live view and log one strategy's trigger inputs and result
in a time window — why a setup did or did not fire.

    GALADRIEL_STATE_DIR=/tmp/probe uv run python tools/probe_trigger.py 2026-12-07 flow_surge_momentum 14:44 14:52 \
        /tmp/probe/view.json > /tmp/probe/out.txt

Run it with a scratch GALADRIEL_STATE_DIR (it replays the day like ``live_view --check``). Prints one line per
evaluation in the window: eligibility, the trigger status / missing inputs, and the inputs the rule reads.
"""

from __future__ import annotations

import datetime as dt
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from engine.plumbing import live_view
from engine.plumbing.clock import IST
from engine.strat.triggers import run_trigger

KEYS = ("bar_closed", "bar_open", "bar_high", "bar_low", "bar_close", "bar_delta", "bar_volume", "bar_volume_pctile",
        "atr", "cvd_slope", "price", "prior_session_high", "prior_session_low", "minutes_since_open")  # fmt: skip


def main(day: str, sid: str, a: str, b: str, out: Path) -> int:
    orig = live_view.candidates  # type: ignore[attr-defined]
    last: dict[str, Any] = {}

    def probe(eligible: Sequence[Any], x: Any, ts: str) -> Any:
        hm = ts[11:16]
        if a <= hm <= b:
            e = next((e for e in eligible if e.id == sid), None)
            key = tuple(x.get(k) for k in KEYS)
            if key != last.get("key"):
                last["key"] = key
                if e is None:
                    print(ts, "NOT ELIGIBLE", flush=True)
                else:
                    r = run_trigger(e, x)
                    print(ts, r.status, r.direction or "", "missing", r.missing, "|",
                          " ".join(f"{k}={x.get(k)}" for k in KEYS), flush=True)  # fmt: skip
        return orig(eligible, x, ts)

    live_view.candidates = probe  # type: ignore[attr-defined]
    return live_view.run(stop_at=dt.datetime.now(IST), out=out, day=dt.date.fromisoformat(day),
                         check_only=True)  # fmt: skip


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], Path(sys.argv[5])))
