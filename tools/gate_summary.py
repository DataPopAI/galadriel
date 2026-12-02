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


def check_bars(d: dict[str, Any], dsn: str, day: str) -> None:
    """Each candidate group against the archived 1-minute futures bars: the bar at its first minute,
    and the session extreme up to then (SESSION_LOW must be the running low; a SWEPT_POOL must have
    been traded through and closed back)."""
    import datetime as dt  # noqa: PLC0415

    import psycopg  # noqa: PLC0415

    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT ts, high::float, low::float, close::float FROM galadriel.candles_1m "
            "WHERE instrument = 'FUT' AND session_date = %s ORDER BY ts",
            (day,),
        ).fetchall()
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    bars = [(r[0].astimezone(ist).strftime("%H:%M"), r[1], r[2], r[3]) for r in rows]
    print(f"BARS {len(bars)} archived 1-minute futures bars for {day}")
    seen: set[tuple[Any, ...]] = set()
    for c in d["candidate_list"]:
        key = (c["strategy"], c["dir"], c["level"], c["level_price"])
        if key in seen:
            continue
        seen.add(key)
        hm = c["ts"][11:16]
        prior = [b for b in bars if b[0] < hm]
        cur = next((b for b in bars if b[0] == hm), None)
        run_low = min((b[2] for b in prior), default=None)
        run_high = max((b[1] for b in prior), default=None)
        last = prior[-1] if prior else None
        verdict = "?"
        if c["level"] == "SESSION_LOW" and run_low is not None:
            verdict = "OK" if abs(run_low - float(c["level_price"])) < 0.3 else f"MISMATCH run_low={run_low}"
        elif c["level"] == "SWEPT_POOL" and last is not None:
            lp = float(c["level_price"])
            hit = any(b[1] >= lp for b in prior[-5:]) if c["dir"] == "PE" else any(b[2] <= lp for b in prior[-5:])
            back = last[3] < lp if c["dir"] == "PE" else last[3] > lp
            verdict = "OK" if hit and back else f"CHECK hit={hit} closed_back={back}"
        print(f"  {key[0]} {key[1]} {key[2]}@{key[3]} at {hm}: prev_bar={last} bar={cur} "
              f"run_low={run_low} run_high={run_high} -> {verdict}")  # fmt: skip


def derive(d: dict[str, Any]) -> None:
    print("DERIVE", json.dumps({k: d.get(k) for k in ("sessions", "from", "to")}, default=str))
    for k, v in d.items():
        if k not in ("sessions", "from", "to"):
            print(f"  {k}: {json.dumps(v, default=str)[:900]}")


def main() -> int:
    g = Path(sys.argv[1])
    if (g / "strat.json").exists():
        sd = json.loads((g / "strat.json").read_text())
        strat(sd)
        import os  # noqa: PLC0415

        dsn = os.environ.get("ENGINE_DSN")
        if dsn:
            check_bars(sd, dsn, sd["session"])
    if (g / "derive.json").exists():
        derive(json.loads((g / "derive.json").read_text()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
