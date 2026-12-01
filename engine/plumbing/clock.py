"""Time helpers. Exchange time is IST; the engine keeps nanosecond epoch stamps internally."""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable

__all__ = ["IST", "Clock", "SystemClock", "ist_date", "ist_now", "ns_to_ist", "parse_hhmm"]

IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")


class Clock:
    """Injectable clock: real in production, fixed or stepped in tests and replay."""

    def now_ns(self) -> int:
        raise NotImplementedError

    def monotonic(self) -> float:
        raise NotImplementedError


class SystemClock(Clock):
    def now_ns(self) -> int:
        return time.time_ns()

    def monotonic(self) -> float:
        return time.monotonic()


class ManualClock(Clock):
    """A clock tests and replay move by hand."""

    def __init__(self, start_ns: int = 0) -> None:
        self._ns = start_ns

    def now_ns(self) -> int:
        return self._ns

    def monotonic(self) -> float:
        return self._ns / 1e9

    def advance(self, seconds: float) -> None:
        self._ns += int(seconds * 1e9)

    def set_ns(self, ns: int) -> None:
        self._ns = ns


def ns_to_ist(ns: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ns / 1e9, tz=IST)


def ist_now(now_ns: Callable[[], int] = time.time_ns) -> dt.datetime:
    return ns_to_ist(now_ns())


def ist_date(ns: int) -> dt.date:
    return ns_to_ist(ns).date()


def parse_hhmm(value: str | dt.time) -> dt.time:
    if isinstance(value, dt.time):
        return value
    parts = [int(p) for p in value.split(":")] + [0, 0]
    return dt.time(parts[0], parts[1], parts[2])
