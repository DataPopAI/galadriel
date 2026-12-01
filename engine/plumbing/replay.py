"""Replay harness (BUILD_PLAN 4.9). Feeds a recorded session through the same entry points as live.

Streams are merged in local-receive order (ties broken by stream name, then write order), so the
sequence is identical on every run. Speed ``None`` replays as fast as possible; ``1.0`` is real
time; ``10.0`` is ten times faster. The clock the handler sees is the recording's, advanced per
record, so time-dependent logic replays exactly.

Determinism test: two replays of one recording produce identical node transitions and decisions.
"""

from __future__ import annotations

import heapq
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from engine.plumbing.clock import ManualClock
from engine.plumbing.recorder import Record, read_stream

__all__ = ["merged", "replay"]


def merged(session_dir: Path, streams: Iterable[str] | None = None) -> Iterator[tuple[str, Record]]:
    """Every record of the session's streams, in one deterministic order."""
    names = (
        sorted(streams)
        if streams is not None
        else sorted(p.name.removesuffix(".galrec") for p in session_dir.glob("*.galrec"))
    )
    iters = {n: read_stream(session_dir / f"{n}.galrec") for n in names}
    heap: list[tuple[int, str, int, Record]] = []
    counters = dict.fromkeys(names, 0)
    for n, it in iters.items():
        first = next(it, None)
        if first is not None:
            heapq.heappush(heap, (first.local_ns, n, 0, first))
    while heap:
        _, name, _, rec = heapq.heappop(heap)
        yield name, rec
        nxt = next(iters[name], None)
        if nxt is not None:
            counters[name] += 1
            heapq.heappush(heap, (nxt.local_ns, name, counters[name], nxt))


def replay(
    session_dir: Path,
    handler: Callable[[str, Record, ManualClock], None],
    *,
    speed: float | None = None,
    streams: Iterable[str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Drive ``handler(stream, record, clock)`` over the recording. Returns the record count."""
    clock = ManualClock()
    n = 0
    prev_ns: int | None = None
    for name, rec in merged(session_dir, streams):
        if speed is not None and prev_ns is not None and rec.local_ns > prev_ns:
            sleep((rec.local_ns - prev_ns) / 1e9 / speed)
        prev_ns = rec.local_ns
        clock.set_ns(rec.local_ns)
        handler(name, rec, clock)
        n += 1
    return n
