"""One-screen summary of a post-session gate directory (ob_replay / strat / derive JSON outputs).

    uv run python tools/gate_summary.py /tmp/g4

Prints the Phase 9 gate checks (determinism, trigger statuses, FIELD_NOT_BUILT ⊆ NOT_BUILT_FIELDS),
candidates grouped by strategy/direction/level with first and last time, and the Phase 5 (M3)
derive results — compact enough to read from a web terminal.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.strat.inputs import NOT_BUILT_FIELDS

ALLOWED = {"FIRED", "NONE", "FIELD_NOT_BUILT", "INPUT_NULL"}


def strat(d: dict[str, Any]) -> None:
    print(f"STRAT det={d.get('deterministic')} evals={d['evaluations']} cands={d['candidates']} "
          f"conflicts={d['conflicts']} trials={d['n_trials']}")  # fmt: skip
    bad_status: set[str] = set()
    unlisted: set[str] = set()
    for sid, v in d["per_strategy"].items():
        bad_status |= set(v["trigger"]) - ALLOWED
        if v["trigger"].get("FIELD_NOT_BUILT") and not v["trigger"].get("INPUT_NULL"):
            unlisted |= {f for f in v["missing"] if f not in NOT_BUILT_FIELDS}
        st = ",".join(f"{k}:{n}" for k, n in v["trigger"].items())
        print(f"  {sid[:28]:28} {st[:60]:60} fired={v['fired']} miss={list(v['missing'])[:3]}")
    print(
        f"  bad statuses: {sorted(bad_status) or 'none'}; "
        f"NOT_BUILT fields outside the register: {sorted(unlisted) or 'none'}"
    )
    groups: dict[tuple[Any, ...], list[str]] = {}
    for c in d["candidate_list"]:
        groups.setdefault((c["strategy"], c["dir"], c["level"], c["level_price"]), []).append(c["ts"][11:19])
    for k, ts in groups.items():
        print(f"  CAND {k[0]} {k[1]} {k[2]}@{k[3]} n={len(ts)} {ts[0]}..{ts[-1]}")


def derive(d: dict[str, Any]) -> None:
    print("DERIVE", json.dumps({k: d.get(k) for k in ("sessions", "from", "to")}, default=str))
    for k, v in d.items():
        if k not in ("sessions", "from", "to"):
            print(f"  {k}: {json.dumps(v, default=str)[:900]}")


def main() -> int:
    g = Path(sys.argv[1])
    if (g / "strat.json").exists():
        strat(json.loads((g / "strat.json").read_text()))
    if (g / "derive.json").exists():
        derive(json.loads((g / "derive.json").read_text()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
