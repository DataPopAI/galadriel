"""Option-chain statistics from a recorded session: OI update cadence and the near-ATM OI distribution.

    tools/chain_stats.py /var/lib/galadriel/recordings/2026-12-03

Fills strat.OI_STALE_MIN (how long an option's OI normally goes without changing) and reviews
opt.MIN_STRIKE_OI (how many near-ATM strikes it rejects). Uses the trade-expiry chain only (the expiry
polled most). Read-only.
"""

from __future__ import annotations

import collections
import json
import math
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.opt.chain import parse_chain
from engine.plumbing.recorder import Kind, read_stream
from shared.config import startup


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]


def main() -> int:
    session = Path(sys.argv[1])
    cfg = startup()
    lot = 65.0
    chains = [
        parse_chain(o["resp"], r.local_ns, o.get("expiry_epoch"))
        for r in read_stream(session / "chain.galrec")
        if r.kind is Kind.JSON and isinstance(o := r.json(), dict) and "resp" in o
    ]
    chains = [c for c in chains if c.expiry is not None and c.legs]
    exp = collections.Counter(c.expiry for c in chains).most_common(1)[0][0]
    chains = [c for c in chains if c.expiry == exp]
    last_oi: dict[str, float] = {}
    last_change: dict[str, int] = {}
    intervals: list[float] = []  # seconds between OI changes, near-ATM legs
    same_polls = changed_polls = 0
    near_oi: list[float] = []
    reject = total = 0
    min_oi_units = float(cfg.opt.MIN_STRIKE_OI) * lot
    for c in chains:
        ref = c.spot or c.fp
        if ref is None:
            continue
        strikes = sorted(c.by_strike())
        near5 = set(sorted(strikes, key=lambda k: abs(k - ref))[:5])
        near10 = set(sorted(strikes, key=lambda k: abs(k - ref))[:21])
        for x in c.legs:
            if x.oi is None:
                continue
            if x.strike in near10:
                near_oi.append(x.oi / lot)
                total += 1
                reject += x.oi < min_oi_units
            if x.strike not in near5:
                continue
            prev = last_oi.get(x.symbol)
            if prev is not None:
                if x.oi != prev:
                    changed_polls += 1
                    if x.symbol in last_change:
                        intervals.append((c.ts_ns - last_change[x.symbol]) / 1e9)
                    last_change[x.symbol] = c.ts_ns
                else:
                    same_polls += 1
            last_oi[x.symbol] = x.oi
    gaps = [(chains[i].ts_ns - chains[i - 1].ts_ns) / 1e9 for i in range(1, len(chains))]
    p99 = _pct(intervals, 0.99)
    out = {
        "session": session.name,
        "trade_expiry": str(exp),
        "polls": len(chains),
        "poll_gap_sec": {"p50": _pct(gaps, 0.5), "p90": _pct(gaps, 0.9), "max": max(gaps, default=None)},
        "near_atm_oi_change": {
            "share_of_polls_changed": round(changed_polls / max(1, changed_polls + same_polls), 3),
            "interval_sec": {q: _pct(intervals, v) for q, v in (("p50", 0.5), ("p90", 0.9), ("p99", 0.99))},
            "max_sec": max(intervals, default=None),
            "n": len(intervals),
        },
        "OI_STALE_MIN_proposal": None if p99 is None else math.ceil(p99 / 60.0),
        "near_atm_oi_lots_±10_strikes": {
            q: _pct(near_oi, v) for q, v in (("p05", 0.05), ("p10", 0.1), ("p25", 0.25), ("p50", 0.5))
        },
        "MIN_STRIKE_OI": {
            "lots": float(cfg.opt.MIN_STRIKE_OI),
            "rejected_legs": reject,
            "of": total,
            "share": round(reject / max(1, total), 3),
        },
        "median_near_oi_lots": statistics.median(near_oi) if near_oi else None,
        "india_vix_min_med_max": [
            min(v := [c.vix for c in chains if c.vix is not None] or [math.nan]),
            statistics.median(v),
            max(v),
        ],
    }
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
