"""Fyers API budget and rate-limit guard (FUNCTION_CATALOG §5.9; Options §2.4; BUILD_PLAN 4.2).

``ApiBudget`` keeps per-second, per-minute and per-day windows per API category at
``API_BUDGET_FRAC`` (0.80) of the plan's limits. A request that would breach a window is never
sent: ``try_acquire`` refuses it, and the caller waits (``wait_hint``) or drops it.

Priority — protective and exit orders › entries › chain poll › quotes › history — is enforced
where it matters, at contention: while any higher-priority request is waiting for a slot in a
category, lower-priority requests in that category are refused. No reserve fractions are
invented; ordering alone decides who goes first.

The **per-day** limit is an account-wide calendar-day counter that every process shares (the recorder's
chain poll, the history backfills, gap repair), so it is kept in ``DailyLedger`` — a locked file per IST
date under the state dir — never in one process's memory. ``API_BUDGET_DAY_FRAC`` (owner rule
2026-12-02: 1.00, the full 5,000) scales the day; ``API_BUDGET_FRAC`` (0.80) still scales the per-second and
per-minute windows, because a fourth per-minute breach blocks the account for the whole day. History
requests also leave the trading session's projected chain-poll calls in reserve (``history_reserve``).

``RateLimitGuard`` counts HTTP 429 per-minute breaches. A fourth breach in a day blocks the
account for the day, so the guard never allows a second: at the first it halves every
non-protective window and raises RATE_LIMIT_HIT; at a second (which should be impossible) it
stops everything except protective orders for the rest of the day.
"""

from __future__ import annotations

import datetime as dt
import enum
import fcntl
import math
import os
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "ApiBudget",
    "Category",
    "DailyLedger",
    "Limits",
    "Priority",
    "RateLimitGuard",
    "chain_refresh_sec",
    "chain_reserve_slots",
    "data_budget",
    "session_chain_reserve",
]

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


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


class DailyLedger:
    """Requests sent today (IST calendar day), per category, shared by every process through a locked file."""

    def __init__(self, root: Path, clock: Callable[[], dt.datetime] | None = None) -> None:
        self.root = root
        self.clock = clock or (lambda: dt.datetime.now(IST))

    def _path(self, cat: Category) -> Path:
        return self.root / f"{self.clock().date().isoformat()}.{cat.value}"

    def count(self, cat: Category) -> int:
        p = self._path(cat)
        try:
            return int(p.read_text().strip() or 0)
        except (FileNotFoundError, ValueError):
            return 0

    def take(self, cat: Category, cap: int) -> bool:
        """Atomically count one request if the day still has room under ``cap``."""
        self.root.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._path(cat), os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(fd, "r+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            raw = f.read().strip()
            n = int(raw) if raw else 0
            if n >= cap:
                return False
            f.seek(0)
            f.truncate()
            f.write(str(n + 1))
            f.flush()
            os.fsync(f.fileno())
        return True


def session_chain_reserve(  # noqa: PLR0917
    now: dt.datetime, open_t: dt.time, close_t: dt.time, refresh_sec: float, calls_per_cycle: float, margin: int
) -> int:
    """Chain-poll calls the rest of today's session will need (weekdays; a holiday reserves anyway — the
    conservative side). History requests may only use what is left above this reserve."""
    if now.weekday() >= 5:
        return 0
    start = dt.datetime.combine(now.date(), open_t, now.tzinfo)
    end = dt.datetime.combine(now.date(), close_t, now.tzinfo)
    secs = max(0.0, (end - max(now, start)).total_seconds())
    return 0 if secs == 0 else math.ceil(secs / refresh_sec * calls_per_cycle) + margin


class ApiBudget:
    def __init__(
        self,
        limits: Mapping[Category, Limits],
        frac: float,
        day_frac: float | None = None,
        ledger: DailyLedger | None = None,
        history_reserve: Callable[[], int] | None = None,
        *,
        chain_slots: Mapping[str, int] | None = None,
    ) -> None:
        self._base = {c: lim.scaled(frac) for c, lim in limits.items()}
        # Per-second / per-minute slots only CHAIN and above may take (2026-12-07: a 66-leg OI back-fill
        # filled every per-minute slot, the chain poll was skipped for minutes, Options read DATA UPDATE FAILED
        # and each watchdog refresh re-ran the back-fill). Quotes and history see the window minus these.
        self._chain_slots = dict(chain_slots or {})
        self._ledger = ledger
        self._reserve = history_reserve
        self._day_cap = {
            c: max(1, math.floor(lim.per_day * (frac if day_frac is None else day_frac))) for c, lim in limits.items()
        }
        self._windows: dict[Category, dict[str, _Window]] = {}
        self._scale_nonprotective = 1.0
        self._protective_only = False
        self._waiting: dict[Category, dict[Priority, int]] = {c: {} for c in limits}
        self.sent: dict[Category, int] = dict.fromkeys(limits, 0)
        self.refused: dict[Category, int] = dict.fromkeys(limits, 0)
        self.refused_by_prio: dict[Priority, int] = dict.fromkeys(Priority, 0)  # attempts, incl. retries
        for c in limits:
            self._windows[c] = {name: _Window(span, getattr(self._base[c], name)) for name, span in _WINDOWS}

    # -- admission ---------------------------------------------------------------------------

    def _cap(self, cat: Category, name: str, prio: Priority) -> int:
        cap: int = getattr(self._base[cat], name)
        if prio is Priority.PROTECTIVE:
            return cap
        cap = max(1, math.floor(cap * self._scale_nonprotective))
        if prio > Priority.CHAIN:
            cap = max(1, cap - self._chain_slots.get(name, 0))
        return cap

    def try_acquire(self, cat: Category, prio: Priority, now: float) -> bool:
        """Take a slot now, or refuse. A refused request must not be sent."""
        if self._protective_only and prio is not Priority.PROTECTIVE:
            self._refuse(cat, prio)
            return False
        if any(n > 0 for p, n in self._waiting[cat].items() if p < prio):
            self._refuse(cat, prio)
            return False
        wins = self._windows[cat]
        for name, w in wins.items():
            if name == "per_day" and self._ledger is not None:
                continue  # the shared calendar-day ledger is authoritative
            w.prune(now)
            if len(w.stamps) >= self._cap(cat, name, prio):
                self._refuse(cat, prio)
                return False
        if self._ledger is not None:
            cap = self._day_cap[cat]
            if prio is Priority.HISTORY and self._reserve is not None:
                cap = max(0, cap - self._reserve())
            if not self._ledger.take(cat, cap):
                self._refuse(cat, prio)
                return False
        for w in wins.values():
            w.stamps.append(now)
        self.sent[cat] += 1
        return True

    def _refuse(self, cat: Category, prio: Priority) -> None:
        self.refused[cat] += 1
        self.refused_by_prio[prio] += 1

    def health(self, cat: Category, now: float) -> dict[str, int | None]:
        """IT desk: this minute's use against the cap and today's against the day cap (shared ledger)."""
        w = self._windows[cat]["per_min"]
        return {
            "min_used": w.cap - w.room(now),
            "min_cap": w.cap,
            "day_used": None if self._ledger is None else self._ledger.count(cat),
            "day_cap": self._day_cap[cat],
            "refused_history": self.refused_by_prio[Priority.HISTORY] + self.refused_by_prio[Priority.QUOTES],
            "refused_chain": self.refused_by_prio[Priority.CHAIN],
        }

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


def chain_refresh_sec(plan: str, table: Mapping[str, float]) -> int:
    """CHAIN_REFRESH_SEC is derived from the plan, never chosen (Options §2.4)."""
    return int(table[plan])


def data_budget(cfg: object, root: Path) -> ApiBudget:
    """The DATA-category budget every process uses: 80% per second and minute, the owner's day fraction
    of the plan's daily limit on the shared IST-day ledger, and the session chain reserve for history."""
    sysc = cfg.system  # type: ignore[attr-defined]
    opt = cfg.opt  # type: ignore[attr-defined]
    plan = str(sysc.FYERS_PLAN)
    refresh = chain_refresh_sec(plan, opt.CHAIN_REFRESH_SEC)
    every = int(opt.CHAIN_SECONDARY_EVERY)
    per_cycle = 1.0 + (1.0 / every if every > 0 else 0.0)
    a, b = (dt.time.fromisoformat(x) for x in opt.CHAIN_POLL_WINDOW)
    de = getattr(opt, "DATA_END_TIME", None)
    b = max(b, de if isinstance(de, dt.time) else b)  # polled until 15:45
    margin = int(sysc.API_HISTORY_RESERVE_MARGIN)

    def reserve() -> int:
        return session_chain_reserve(dt.datetime.now(IST), a, b, refresh, per_cycle, margin)

    return ApiBudget(
        {Category.DATA: Limits.from_table(sysc.FYERS_DATA_LIMITS[plan])},
        float(sysc.API_BUDGET_FRAC),
        float(sysc.API_BUDGET_DAY_FRAC),
        DailyLedger(root),
        reserve,
        chain_slots=chain_reserve_slots(refresh),
    )


def chain_reserve_slots(refresh_sec: float) -> dict[str, int]:
    """Window slots kept for the chain poll: one call per cycle per minute plus 2 spare, and 1 a second.
    STANDARD (6 s, 40/min and 4/s after API_BUDGET_FRAC): quotes and history get 28/min and 3/s; PRIME (3 s,
    400/min and 8/s): 378/min and 7/s."""
    return {"per_sec": 1, "per_min": math.ceil(60.0 / refresh_sec) + 2}
