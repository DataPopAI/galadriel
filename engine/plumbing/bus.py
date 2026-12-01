"""Event bus with bounded, drop-oldest subscriber queues (BUILD_PLAN 4.5; SYSTEM_ARCHITECTURE §3.A.3).

Every event carries its producer timestamp. Each subscriber has a bounded queue that drops the
oldest event on overflow, and a subscriber discards events older than ``EVENT_MAX_AGE_MS`` when it
reads them: acting on a seconds-old event as if current is worse than missing it. Every drop is
counted and published, so a desk that cannot keep up says so.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any

__all__ = ["Event", "EventBus", "Subscription"]


@dataclass(frozen=True)
class Event:
    topic: str
    produced_ns: int
    payload: Any


class Subscription:
    def __init__(self, name: str, topics: frozenset[str], maxlen: int, max_age_ms: int) -> None:
        if maxlen < 1:
            raise ValueError("maxlen must be >= 1")
        self.name = name
        self.topics = topics
        self.max_age_ns = max_age_ms * 1_000_000
        self._q: deque[Event] = deque(maxlen=maxlen)
        self.dropped_overflow = 0
        self.dropped_stale = 0

    def offer(self, ev: Event) -> None:
        if len(self._q) == self._q.maxlen:
            self.dropped_overflow += 1  # deque drops the oldest on append
        self._q.append(ev)

    def drain(self, now_ns: int) -> list[Event]:
        """Every queued event still fresh enough to act on, oldest first; stale ones are counted."""
        out: list[Event] = []
        while self._q:
            ev = self._q.popleft()
            if now_ns - ev.produced_ns > self.max_age_ns:
                self.dropped_stale += 1
                continue
            out.append(ev)
        return out

    @property
    def dropped(self) -> int:
        return self.dropped_overflow + self.dropped_stale

    def __len__(self) -> int:
        return len(self._q)


class EventBus:
    def __init__(self, max_age_ms: int) -> None:
        self.max_age_ms = max_age_ms
        self._subs: list[Subscription] = []

    def subscribe(self, name: str, topics: set[str], maxlen: int) -> Subscription:
        sub = Subscription(name, frozenset(topics), maxlen, self.max_age_ms)
        self._subs.append(sub)
        return sub

    def publish(self, topic: str, produced_ns: int, payload: Any) -> None:
        """Non-blocking: never waits on a subscriber."""
        ev = Event(topic, produced_ns, payload)
        for sub in self._subs:
            if topic in sub.topics:
                sub.offer(ev)

    def drops(self) -> dict[str, int]:
        return {s.name: s.dropped for s in self._subs}
