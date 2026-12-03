"""Clock, loop-budget and dashboard-heartbeat monitors (BUILD_PLAN 4.8; FUNCTION_CATALOG §5.9).

Pure state machines fed by the engine loop; thresholds come from config.
"""

from __future__ import annotations

import enum
import statistics
from collections import deque
from dataclasses import dataclass

__all__ = ["ClockState", "ClockSync", "Heartbeat", "LoopBudget", "LoopState"]


class ClockState(enum.Enum):
    UNKNOWN = "UNKNOWN"  # no exchange timestamps yet (before 09:15)
    OK = "OK"
    WARN = "WARN"  # above CLOCK_DRIFT_WARN_MS
    BLOCK = "BLOCK"  # above CLOCK_DRIFT_BLOCK_MS: no new entries; 3 s freshness ages are meaningless
    HALT = "HALT"  # above CLOCK_DRIFT_HALT_MS (Execution §6.2B.5)


class ClockSync:
    """``clock_sync_check()``: local clock against exchange timestamps on feed messages.

    Feed delay and timestamp truncation only ever ADD to ``local − exchange``: on 2026-12-02/03 the Fyers TBT
    ``feed_time`` ran a median ~1 s behind receipt with the server on NTP to 0.3 ms (whole-second timestamps
    plus conflated ~500 ms frames). The median therefore measures feed latency, not the clock. Clock drift is
    the LOWER envelope — the smallest offset in the window — because a wrong local clock shifts every offset,
    including the fastest message, while a slow message cannot make the smallest one smaller. A clock that is
    behind shows as a negative envelope. ``feed_latency_ms`` (the median) is published beside it.
    """

    def __init__(self, warn_ms: int, block_ms: int, halt_ms: int, window: int = 50) -> None:
        if not warn_ms < block_ms <= halt_ms:
            raise ValueError("expect warn < block <= halt")
        self.warn_ms, self.block_ms, self.halt_ms = warn_ms, block_ms, halt_ms
        self._offsets: deque[float] = deque(maxlen=window)

    def observe(self, exchange_ns: int, local_ns: int) -> None:
        self._offsets.append((local_ns - exchange_ns) / 1e6)

    @property
    def drift_ms(self) -> float | None:
        """Lower envelope: the clock error plus the fastest message's latency."""
        return min(self._offsets) if self._offsets else None

    @property
    def feed_latency_ms(self) -> float | None:
        return statistics.median(self._offsets) if self._offsets else None

    def state(self) -> ClockState:
        d = self.drift_ms
        if d is None:
            return ClockState.UNKNOWN
        a = abs(d)
        if a > self.halt_ms:
            return ClockState.HALT
        if a > self.block_ms:
            return ClockState.BLOCK
        if a > self.warn_ms:
            return ClockState.WARN
        return ClockState.OK


class LoopState(enum.Enum):
    OK = "OK"
    UI_THROTTLED = "UI_THROTTLED"  # over budget for 10 s: the display gets less
    ENGINE_OVERLOADED = "ENGINE_OVERLOADED"  # still over budget after throttling: P1 health fault


class LoopBudget:
    """``loop_budget_monitor()`` (SYSTEM_ARCHITECTURE §3.C.4). The engine never slows itself for the UI."""

    def __init__(self, budget_ms: int, sustain_sec: float = 10.0) -> None:
        self.budget_ms = budget_ms
        self.sustain_sec = sustain_sec
        self._over_since: float | None = None
        self.last_ms: float | None = None

    def record(self, loop_ms: float, now: float) -> LoopState:
        self.last_ms = loop_ms
        if loop_ms <= self.budget_ms:
            self._over_since = None
            return LoopState.OK
        if self._over_since is None:
            self._over_since = now
        over = now - self._over_since
        if over >= 2 * self.sustain_sec:
            return LoopState.ENGINE_OVERLOADED
        if over >= self.sustain_sec:
            return LoopState.UI_THROTTLED
        return LoopState.OK


@dataclass
class Heartbeat:
    """``heartbeat_monitor()``: the dashboard's Web Worker heartbeat (Execution §6.2B.6).

    Absent for DASH_TIMEOUT_SEC → no new entries. Absent for DASH_ABSENT_FLAT_MIN → flatten.
    The heartbeat never comes from Telegram.
    """

    timeout_sec: float
    absent_flat_min: float
    last_beat: float | None = None
    absent_since: float | None = None

    def beat(self, now: float) -> None:
        self.last_beat = now
        self.absent_since = None

    def present(self, now: float) -> bool:
        ok = self.last_beat is not None and now - self.last_beat <= self.timeout_sec
        if not ok and self.absent_since is None:
            self.absent_since = now if self.last_beat is None else self.last_beat + self.timeout_sec
        return ok

    def flat_due(self, now: float) -> bool:
        if self.present(now):
            return False
        assert self.absent_since is not None
        return now - self.absent_since >= self.absent_flat_min * 60.0
