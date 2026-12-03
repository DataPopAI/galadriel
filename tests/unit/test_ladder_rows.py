"""Ladder row metrics (OB §9.1, §9.4 absorption), major S/R (engine/ind/sr.py) and monthly chain picks."""

from __future__ import annotations

import datetime as dt

from engine.ind.sr import Bar, aggregate, major_sr
from engine.ob.rows import AbsorptionTracker, LevelDiff, RollingSums, RowFlow
from engine.plumbing.chain_poller import pick_monthlies

S = 1_000_000_000


def test_rolling_sums_add_and_expire() -> None:
    r = RollingSums(10 * S)
    rf = RowFlow(rolling=[r])
    rf.on_book(1 * S, [(100, 1000, 10)], [(101, 500, 5)])
    rf.on_book(2 * S, [(100, 400, 5)], [(101, 800, 5)])  # 600 cancelled, 5 pulled; 300 added on the ask
    got = r.get(3 * S)
    assert got[("BID", 100)] == {"added": 0, "executed": 0, "cancelled": 600, "pulled": 5}
    assert got[("ASK", 101)]["added"] == 300
    assert r.get(13 * S) == {}  # expired
    assert rf.window(3 * S, 10) == got


def test_absorption_confirms_only_when_held_and_refilled() -> None:
    a = AbsorptionTracker(mult=5.0, hold_ns=3 * S, refill_frac=0.8, show_ns=60 * S)
    key = ("BID", 1000)
    assert a.update(0, {key: 100}, {key: 10.0}, {key: 500}, 1002, 5) == []  # candidate
    assert a.update(2 * S, {}, {key: 10.0}, {key: 450}, 1001, 5) == []
    assert a.update(3 * S, {}, {key: 10.0}, {key: 420}, 1003, 5) == [key]  # held 3 s, 84 % refilled
    assert a.absorbed(key)
    b = AbsorptionTracker(5.0, 3 * S, 0.8, 60 * S)
    b.update(0, {key: 100}, {key: 10.0}, {key: 500}, 1002, 5)
    b.update(1 * S, {}, {}, {key: 500}, 999, 5)  # traded through the bid row's floor
    assert b.update(3 * S, {}, {}, {key: 500}, 1002, 5) == []
    assert not b.absorbed(key)
    assert a.update(70 * S, {}, {}, {}, 1002, 5) == []
    assert not a.absorbed(key)
    _ = LevelDiff


def _bars() -> list[Bar]:
    t0 = dt.datetime(2026, 12, 1, 9, 15)
    path = [100, 104, 110, 104, 100, 96, 90, 96, 100, 104, 110, 104, 100, 96, 90, 96, 100]  # 5-min swings
    out = []
    for i, p in enumerate(path):
        for m in range(5):
            out.append(Bar(t0 + dt.timedelta(minutes=5 * i + m), p, p + 1, p - 1, p, 10.0))
    return out


def test_aggregate_and_major_sr() -> None:
    bars = _bars()
    agg = aggregate(bars, 5)
    assert len(agg) == 17
    assert agg[0].v == 50.0
    zones = major_sr(bars, 100.0, 5, 2, 3.0, 2, 4)
    roles = {(z["role"], round(z["price"])) for z in zones}
    assert ("RESISTANCE", 111) in roles
    assert ("SUPPORT", 89) in roles
    assert all(z["touches"] >= 2 for z in zones)
    assert major_sr(bars, None, 5, 2, 3.0, 2, 4) == []


def test_pick_monthlies() -> None:
    d = dt.date
    ex = [(d(2026, 12, 8), "a"), (d(2026, 12, 15), "b"), (d(2026, 12, 29), "c"), (d(2027, 1, 5), "d"),
          (d(2027, 1, 26), "e"), (d(2027, 2, 23), "f")]  # fmt: skip
    assert pick_monthlies(ex, d(2026, 12, 3)) == ["c", "e"]
    assert pick_monthlies(ex, d(2026, 12, 30)) == ["e", "f"]


def test_rolling_sums_survive_zero_and_netting_events() -> None:
    """2026-12-03 VPS replay: KeyError when a key netted to zero was deleted while a later event for it
    was still queued."""
    r = RollingSums(10 * S)
    r.add(LevelDiff(1 * S, "ASK", 7, 5, 0, 0, 0))
    r.add(LevelDiff(2 * S, "ASK", 7, 0, 0, 0, 0))  # all-zero diff
    r.add(LevelDiff(3 * S, "ASK", 7, 0, 0, 5, 1))
    assert r.get(12 * S) == {("ASK", 7): {"added": 0, "executed": 0, "cancelled": 5, "pulled": 1}}
    assert r.get(20 * S) == {}
    r.q.append(LevelDiff(21 * S, "BID", 2, 1, 0, 0, 0))  # a queued event whose key is gone
    assert r.get(40 * S) == {}
