"""``feed_supervisor()`` (BUILD_PLAN 4.3; FUNCTION_CATALOG §5.9; Orderbook §12.2).

Watches each feed once a second. While the market is open, a feed silent for longer than its
staleness limit opens a GAP (recorded explicitly) and, for the TBT socket, triggers a reconnect with
exponential backoff; the gap closes on the next message. Outside market hours silence is normal and
is never a gap. ``BOOK_RESYNC_PENDING`` holds until the TBT feed has delivered a snapshot.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass

__all__ = ["Backoff", "GapTracker", "MarketHours"]


@dataclass(frozen=True)
class MarketHours:
    """Session hours read from the symbol master's trading-session field, e.g. '0915-1540|1815-1915:'."""

    open: dt.time
    close: dt.time

    @classmethod
    def from_master(cls, session_field: str) -> MarketHours:
        first = session_field.split("|", 1)[0].strip(":")
        a, b = first.split("-")
        return cls(dt.time(int(a[:2]), int(a[2:])), dt.time(int(b[:2]), int(b[2:])))

    def is_open(self, t: dt.time) -> bool:
        return self.open <= t < self.close


class GapTracker:
    """Opens a gap when a feed is silent past ``stale_sec`` during market hours; closes it on data."""

    def __init__(self, stream: str, stale_sec: float, on_gap: Callable[[str, bool, str], None]) -> None:
        self.stream = stream
        self.stale_sec = stale_sec
        self._on_gap = on_gap
        self.in_gap = False
        self.gaps = 0

    def check(self, market_open: bool, silent_for: float | None, connected: bool) -> bool:
        """Returns True when a gap is open after this check."""
        stale = silent_for is None or silent_for > self.stale_sec
        if market_open and (stale or not connected):
            if not self.in_gap:
                self.in_gap = True
                self.gaps += 1
                since = "since start" if silent_for is None else f"{silent_for:.1f}s"
                why = "disconnected" if not connected else f"silent {since}"
                self._on_gap(self.stream, True, why)
        elif self.in_gap and connected and not stale:
            self.in_gap = False
            self._on_gap(self.stream, False, "data resumed")
        return self.in_gap


class Backoff:
    """Reconnect delays 1, 2, 4 … capped; reset after a healthy period. Unlimited attempts in session."""

    def __init__(self, first: float = 1.0, cap: float = 30.0) -> None:
        self.first = first
        self.cap = cap
        self._next = first
        self._due: float | None = None

    def schedule(self, now: float) -> None:
        if self._due is None:
            self._due = now + self._next
            self._next = min(self._next * 2.0, self.cap)

    def due(self, now: float) -> bool:
        if self._due is not None and now >= self._due:
            self._due = None
            return True
        return False

    def reset(self) -> None:
        self._next = self.first
        self._due = None
