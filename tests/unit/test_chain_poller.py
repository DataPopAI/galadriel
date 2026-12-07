"""The shared daily ledger, the session chain reserve, and the chain poller (Options §2.4)."""

from __future__ import annotations

import datetime as dt
import multiprocessing as mp
from pathlib import Path
from typing import Any

from engine.plumbing.budget import (
    IST,
    ApiBudget,
    Category,
    DailyLedger,
    Limits,
    Priority,
    session_chain_reserve,
)
from engine.plumbing.chain_poller import ChainPoller, pick_expiries

LIM = Limits(5, 50, 100)


def _take(root: str, n: int, q: Any) -> None:
    led = DailyLedger(Path(root))
    q.put(sum(1 for _ in range(n) if led.take(Category.DATA, 150)))


def test_the_ledger_is_one_count_across_processes(tmp_path: Path) -> None:
    q: Any = mp.Queue()
    ps = [mp.Process(target=_take, args=(str(tmp_path), 100, q)) for _ in range(3)]
    for p in ps:
        p.start()
    for p in ps:
        p.join()
    assert sum(q.get() for _ in ps) == 150  # 300 attempts, the day's cap of 150, never more
    assert DailyLedger(tmp_path).count(Category.DATA) == 150


def test_day_cap_uses_the_day_fraction_and_history_leaves_the_session_reserve(tmp_path: Path) -> None:
    led = DailyLedger(tmp_path)
    b = ApiBudget({Category.DATA: LIM}, 0.8, 1.0, led, lambda: 90)
    got = sum(1 for i in range(200) if b.try_acquire(Category.DATA, Priority.HISTORY, i * 2.0))
    assert got == 10  # 100 a day, 90 kept for the session's chain polls
    got_chain = sum(1 for i in range(200) if b.try_acquire(Category.DATA, Priority.CHAIN, 1000 + i * 2.0))
    assert got_chain == 90  # chain may use the whole day (100% day fraction)
    assert led.count(Category.DATA) == 100


def test_session_reserve() -> None:
    a, b = dt.time(9, 15), dt.time(15, 30)
    before = dt.datetime(2026, 12, 3, 1, 0, tzinfo=IST)
    assert session_chain_reserve(before, a, b, 6, 1.25, 50) == 4688 + 50  # ceil(3,750 × 1.25) + margin
    sat = dt.datetime(2026, 12, 5, 1, 0, tzinfo=IST)
    assert session_chain_reserve(sat, a, b, 6, 1.25, 50) == 0
    after = dt.datetime(2026, 12, 3, 15, 31, tzinfo=IST)
    assert session_chain_reserve(after, a, b, 6, 1.25, 50) == 0


def test_pick_expiries_trades_the_min_dte_expiry_and_keeps_the_other_for_reference() -> None:
    today = dt.date(2026, 12, 8)
    exps = [(dt.date(2026, 12, 8), "E0"), (dt.date(2026, 12, 15), "E1"), (dt.date(2026, 12, 29), "E2")]
    assert pick_expiries(exps, today, 1) == ("E1", "E0")  # expiry day: trade next week, poll today's for reference
    assert pick_expiries(exps, dt.date(2026, 12, 9), 1) == ("E1", "E2")


def test_poller_cycles_primary_and_secondary_under_budget(tmp_path: Path) -> None:
    calls: list[str | None] = []
    rec: list[Any] = []
    first = {"s": "ok", "data": {"expiryData": [{"date": "08-12-2026", "expiry": "E0"},
                                                {"date": "15-12-2026", "expiry": "E1"}]}}  # fmt: skip

    def fetch(e: str | None) -> dict[str, Any]:
        calls.append(e)
        return first if e is None else {"s": "ok", "data": {}}

    b = ApiBudget({Category.DATA: Limits(5, 50, 5000)}, 0.8, 1.0, DailyLedger(tmp_path), None)
    p = ChainPoller(fetch, lambda ns, o: rec.append(o), b, 6, 4, 1, lambda: "x")
    for i in range(9):
        p.step(dt.date(2026, 12, 8), i * 6.0)
    assert calls == [None, "E1", "E1", "E1", "E0", "E1", "E1", "E1", "E0"]
    assert len(rec) == 9
    assert p.stats["sent"] == 9
    p2 = ChainPoller(lambda e: {"code": -16, "s": "error"}, lambda ns, o: None, b, 6, 4, 1, lambda: "x")
    p2.step(dt.date(2026, 12, 8), 100.0)
    assert p2.stopped is not None  # an expired token stops the poller, never retried


def test_history_cannot_take_the_chain_slots() -> None:
    """2026-12-07: a 66-leg OI back-fill took every per-minute slot and the chain poll was skipped for minutes."""
    from engine.plumbing.budget import Priority, chain_reserve_slots

    b = ApiBudget({Category.DATA: Limits(5, 50, 5000)}, 0.8, chain_slots=chain_reserve_slots(6))
    t, hist = 0.0, 0
    for _ in range(200):  # history as fast as it is allowed, over one minute
        if b.try_acquire(Category.DATA, Priority.HISTORY, t):
            hist += 1
        t += 0.25
        if t >= 59:
            break
    assert hist == 40 - 12  # 40/min after API_BUDGET_FRAC, 12 kept for the chain
    for k in range(10):  # the chain still gets a call every 6 s in that minute
        assert b.try_acquire(Category.DATA, Priority.CHAIN, 59.0 + k * 0.3)
