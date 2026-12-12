"""What a recorded session really contains, before any replay result is trusted (audit 2026-12-12, Phase 8).

    python -m tools.recording_coverage 2026-12-08 [2026-12-07 ...]

Per stream (``<state>/recordings/<day>/*.galrec``): records, first / last local time (IST), the longest gap inside
09:15–15:30, GAP_START markers (feed outages the recorder logged), and the exchange→local receive latency p50 / p95 /
p99 where the message carries an exchange time. Read-only; streams are decoded frame by frame (no whole-file load).
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

from engine.plumbing.clock import IST
from engine.plumbing.paths import state_dir
from engine.plumbing.recorder import Kind, read_stream

OPEN, CLOSE = dt.time(9, 15), dt.time(15, 30)
SAMPLE_EVERY = 50  # latency sampled on every 50th record (enough for percentiles, light on memory)


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return round(s[min(len(s) - 1, max(0, int(q / 100 * len(s) + 0.999) - 1))], 1)


def stream_stats(path: Path, day: dt.date) -> dict[str, object]:
    n = gaps = 0
    first = last = None
    prev_in = None
    max_gap, max_gap_at = 0.0, None
    lat: list[float] = []
    t0 = dt.datetime.combine(day, OPEN, IST).timestamp() * 1e9
    t1 = dt.datetime.combine(day, CLOSE, IST).timestamp() * 1e9
    for r in read_stream(path):
        n += 1
        if r.kind == Kind.GAP_START:
            gaps += 1
        first = r.local_ns if first is None else first
        last = r.local_ns
        if t0 <= r.local_ns <= t1:
            if prev_in is not None and (g := (r.local_ns - prev_in) / 1e9) > max_gap:
                max_gap, max_gap_at = g, r.local_ns
            prev_in = r.local_ns
        if r.exch_ns and n % SAMPLE_EVERY == 0:
            lat.append((r.local_ns - r.exch_ns) / 1e6)

    def ist(ns: int | None) -> str | None:
        return None if ns is None else dt.datetime.fromtimestamp(ns / 1e9, IST).strftime("%H:%M:%S")

    return {"records": n, "first": ist(first), "last": ist(last), "gap_markers": gaps,
            "max_gap_in_session_sec": round(max_gap, 1), "max_gap_at": ist(max_gap_at),
            "exch_to_local_ms": {"n": len(lat), "p50": _pct(lat, 50), "p95": _pct(lat, 95),
                                 "p99": _pct(lat, 99)}}  # fmt: skip


def main() -> int:
    out = {}
    for d in sys.argv[1:]:
        day = dt.date.fromisoformat(d)
        folder = state_dir() / "recordings" / d
        out[d] = {p.name.removesuffix(".galrec"): stream_stats(p, day) for p in sorted(folder.glob("*.galrec"))}
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
