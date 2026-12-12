"""The option chain keeps pace with the futures streams while the live view catches up (2026-12-12 finding)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from engine.plumbing import live_view as lvmod
from engine.plumbing.recorder import Kind


class FakeTail:
    def __init__(self, recs: list[Any]) -> None:
        self.recs = recs

    def poll(self, max_frames: int | None = None) -> list[Any]:
        n = len(self.recs) if max_frames is None else max_frames
        out, self.recs = self.recs[:n], self.recs[n:]
        return out


def rec(ns: int, kind: Any = Kind.JSON) -> Any:
    return SimpleNamespace(local_ns=ns, kind=kind)


def test_chain_is_not_starved_when_the_queue_is_long() -> None:
    lv = object.__new__(lvmod.LiveView)
    sec = 1_000_000_000
    fed: list[tuple[str, int]] = []
    lv.close_ns = 10**30
    lv.pending = [(i, "tbt", i, rec(i)) for i in range(lvmod.PENDING_MAX + 10)]  # a backed-up queue
    lv.seen_ns = {"tbt": 0, "data": 0}
    lv.seq = 0
    lv.max_frames = 400
    lv.tails = {
        "tbt": FakeTail([rec(k * sec) for k in range(1, 400)]),
        "data": FakeTail([rec(k * sec) for k in range(1, 400)]),
        "tbt_opt": FakeTail([]),
        "option_candles": FakeTail([]),
        "candles": FakeTail([]),
        "chain": FakeTail([rec(k * 4 * sec) for k in range(1, 100)]),  # one snapshot every 4 s
    }
    lv._feed = lambda s, r, ns: fed.append((s, ns))  # type: ignore[method-assign]
    lv.poll()
    chain_queued = sum(1 for p in lv.pending if p[1] == "chain") + sum(1 for s, _ in fed if s == "chain")
    assert chain_queued == 99  # every chain snapshot read in the same poll, not one per poll
