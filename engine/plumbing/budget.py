"""Fyers API budget and rate-limit guard (FUNCTION_CATALOG §5.9; Options §2.4; BUILD_PLAN 4.2).

``ApiBudget`` keeps per-second, per-minute and per-day windows per API category at
``API_BUDGET_FRAC`` (0.80) of the plan's limits. A request that would breach a window is never
sent: ``try_acquire`` refuses it, and the caller waits (``wait_hint``) or drops it.

Priority — protective and exit orders › entries › chain poll › quotes › history — is enforced
where it matters, at contention: while any higher-priority request is waiting for a slot in a
category, lower-priority requests in that category are refused. No reserve fractions are
invented; ordering alone decides who goes first.

``RateLimitGuard`` counts HTTP 429 per-minute breaches. A fourth breach in a day blocks the
account for the day, so the guard never allows a second: at the first it halves every
non-protective window and raises RATE_LIMIT_HIT; at a second (which should be impossible) it
stops everything except protective orders for the rest of the day.
"""

from __future__ import annotations

import enum
import math
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field

__all__ = ["ApiBudget", "Category", "Limits", "Priority", "RateLimitGuard", "chain_refresh_sec"]


class Category(enum.Enum):
    DATA = "DATA"
    TRANSACTION = "TRANSACTION"  # orders + user info share one Fyers category


class Priority(enum.IntEnum):
    """Lower value = served first."""

    PROTECTIVE = 0  # stops, exits, hard-flat, STOP
    ENTRY = 1
    CHAIN = 2
    QUOTES = 3
    HISTORY = 4


@dataclass(frozen=True)
class Limits:
    per_sec: int
    per_min: int
    per_day: int

    @classmethod
    def from_table(cls, row: Mapping[str, int]) -> Limits:
        return cls(int(row["per_sec"]), int(row["per_min"]), int(row["per_day"]))

    def scaled(self, frac: float) -> Limits:
        if not 0.0 < frac <= 1.0:
            raise ValueError("budget fraction must be in (0, 1]")
        return Limits(
            max(1, math.floor(self.per_sec * frac)),
            max(1, math.floor(self.per_min * frac)),
            max(1, math.floor(self.per_day * frac)),
        )


_WINDOWS = (("per_sec", 1.0), ("per_min", 60.0), ("per_day", 86_400.0))


@dataclass
class _Window:
    span: float
    cap: int
    stamps: deque[float] = field(default_factory=deque)

    def prune(self, now: float) -> None:
        while self.stamps and self.stamps[0] <= now - self.span:
            self.stamps.popleft()

    def room(self, now: float) -> int:
        self.prune(now)
        return self.cap - len(self.stamps)

    def wait(self, now: float) -> float:
        self.prune(now)
        if len(self.stamps) < self.cap:
            return 0.0
        return self.stamps[len(self.stamps) - self.cap] + self.span - now


class ApiBudget:
    def __init__(self, limits: Mapping[Category, Limits], frac: float) -> None:
        self._base = {c: lim.scaled(frac) for c, lim in limits.items()}
        self._windows: dict[Category, dict[str, _Window]] = {}
        self._scale_nonprotective = 1.0
        self._protective_only = False
        self._waiting: dict[Category, dict[Priority, int]] = {c: {} for c in limits}
        self.sent: dict[Category, int] = dict.fromkeys(limits, 0)
        self.refused: dict[Category, int] = dict.fromkeys(limits, 0)
        for c in limits:
            self._windows[c] = {name: _Window(span, getattr(self._base[c], name)) for name, span in _WINDOWS}

    # -- admission ---------------------------------------------------------------------------

    def _cap(self, cat: Category, name: str, prio: Priority) -> int:
        cap: int = getattr(self._base[cat], name)
        if prio is Priority.PROTECTIVE:
            return cap
        return max(1, math.floor(cap * self._scale_nonprotective))

    def try_acquire(self, cat: Category, prio: Priority, now: float) -> bool:
        """Take a slot now, or refuse. A refused request must not be sent."""
        if self._protective_only and prio is not Priority.PROTECTIVE:
            self.refused[cat] += 1
            return False
        if any(n > 0 for p, n in self._waiting[cat].items() if p < prio):
            self.refused[cat] += 1
            return False
        wins = self._windows[cat]
        for name, w in wins.items():
            w.prune(now)
            if len(w.stamps) >= self._cap(cat, name, prio):
                self.refused[cat] += 1
                return False
        for w in wins.values():
            w.stamps.append(now)
        self.sent[cat] += 1
        return True

    def wait_hint(self, cat: Category, prio: Priority, now: float) -> float:
        """Seconds until a slot could open for this priority (0 if one is free now)."""
        out = 0.0
        for name, w in self._windows[cat].items():
            w.prune(now)
            cap = self._cap(cat, name, prio)
            if len(w.stamps) >= cap:
                out = max(out, w.stamps[len(w.stamps) - cap] + w.span - now)
        return out

    def mark_waiting(self, cat: Category, prio: Priority, delta: int) -> None:
        """A caller that intends to wait registers itself, so lower priorities yield to it."""
        cur = self._waiting[cat].get(prio, 0) + delta
        self._waiting[cat][prio] = max(cur, 0)

    def used(self, cat: Category, now: float) -> dict[str, tuple[int, int]]:
        """``{window: (used, cap)}`` for the health panel and api_budget_log."""
        return {name: (w.cap - w.room(now), w.cap) for name, w in self._windows[cat].items()}

    # -- guard hooks ---------------------------------------------------------------------------

    def halve_nonprotective(self) -> None:
        self._scale_nonprotective = min(self._scale_nonprotective, 0.5)

    def protective_only(self) -> None:
        self._protective_only = True


# Fyers response codes (FyersDev/fyers-skills references/rate-limits.md, verified against the v3 docs):
RATE_LIMIT_CODES = frozenset({429, -429, -360})  # -360: Standard-plan rate limit; -429: generic
AUTH_ERROR_CODES = frozenset({-8, -15, -16, -17})  # token expired / invalid: re-login, never retry
NO_RETRY_CODES = frozenset({-50, -99, -300})  # bad params, rejected order, invalid symbol: fix, never retry


class RateLimitGuard:
    """Counts -429 per-minute breaches and degrades the budget before Fyers blocks the account."""

    def __init__(self, budget: ApiBudget) -> None:
        self.budget = budget
        self.breaches = 0
        self.events: list[str] = []

    def on_http_429(self) -> str:
        self.breaches += 1
        if self.breaches == 1:
            self.budget.halve_nonprotective()
            self.events.append("RATE_LIMIT_HIT")
            return "RATE_LIMIT_HIT"
        self.budget.protective_only()
        self.events.append("RATE_LIMIT_HALT")
        return "RATE_LIMIT_HALT"


def chain_refresh_sec(plan: str, table: Mapping[str, int]) -> int:
    """CHAIN_REFRESH_SEC is derived from the plan, never chosen (Options §2.4)."""
    return int(table[plan])
