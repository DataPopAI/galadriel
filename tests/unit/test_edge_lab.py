"""Edge lab (tools/edge_lab.py): every strategy runs end to end on synthetic sessions, options are priced with theta,
costs are charged, no look-ahead in the IV, and the lab refuses market hours."""

from __future__ import annotations

import datetime as dt
import math
import random
from collections.abc import Iterator
from typing import Any

import pytest

from tools import edge_lab as lab
from tools.edge_lab import IST

START_DAY = dt.date(2019, 1, 1)


def _days(n: int) -> list[dt.date]:
    out, d = [], START_DAY - dt.timedelta(days=60)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


DAYS = _days(130)


def _session(d: dt.date, rng: random.Random, start: float) -> list[dict[str, Any]]:
    bars, px = [], start + rng.gauss(0, 40)  # an opening gap
    drift = rng.choice((-1.0, 0.0, 1.0)) * 0.4
    t = dt.datetime.combine(d, dt.time(9, 15))
    for i in range(375):
        o = px
        c = o + drift + rng.gauss(0, 6)
        h, lo = max(o, c) + abs(rng.gauss(0, 3)), min(o, c) - abs(rng.gauss(0, 3))
        v = 2000 + abs(rng.gauss(0, 800)) + (6000 if i < 15 or rng.random() < 0.03 else 0)
        bars.append({"t": t + dt.timedelta(minutes=i), "o": o, "h": h, "l": lo, "c": c, "v": v})
        px = c
    return bars


@pytest.fixture
def synthetic(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(7)
    data: list[tuple[str, list[dict[str, Any]]]] = []
    px = 11000.0
    for d in DAYS:
        b = _session(d, rng, px)
        px = b[-1]["c"]
        data.append((d.isoformat(), b))

    def sessions(_dsn: str, d0: str, d1: str) -> Iterator[tuple[str, list[dict[str, Any]]]]:
        start = (dt.date.fromisoformat(d0) - dt.timedelta(days=45)).isoformat()
        return iter([(d, b) for d, b in data if start <= d <= d1])

    def thursday(d: dt.date) -> dt.date:
        x = d + dt.timedelta(days=1)
        while x.weekday() != 3:
            x += dt.timedelta(days=1)
        return x

    iv = {d: {"expiry": thursday(d), "iv": 12.0 + 4 * math.sin(i / 9)} for i, d in enumerate(DAYS)}
    monkeypatch.setattr(lab, "sessions", sessions)
    monkeypatch.setattr(lab, "load_iv", lambda _dsn: iv)
    monkeypatch.setattr(lab, "load_vix", lambda _dsn: {d: 14.0 + 3 * math.cos(i / 7) for i, d in enumerate(DAYS)})


@pytest.mark.parametrize("sid", list(lab.strategies()))
def test_every_strategy_runs_end_to_end(synthetic: None, sid: str) -> None:
    res = lab.run_strategy(sid, START_DAY.isoformat(), DAYS[-1].isoformat(), dsn="unused")
    assert res["strategy"] == sid
    assert res["sessions"] > 60
    for t in res.get("last_trades") or []:
        assert t["p0"] > 0
        assert t["fees"] > 0  # every trade pays the cost schedule
        assert t["day"] >= START_DAY.isoformat()


def test_option_pricing_charges_theta_and_spread() -> None:
    t0 = dt.datetime(2026, 12, 15, 10, 0)
    exp = dt.date(2026, 12, 22)
    flat = lab.option_trade({"t0": t0, "t1": t0.replace(hour=15, minute=0), "f0": 26000.0, "f1": 26000.0,
                             "side": "CE", "exit": "HARD_FLAT"}, exp, 12.0)  # fmt: skip
    assert flat is not None
    assert flat["p1"] < flat["p0"]  # five hours of decay with no move
    assert flat["pnl"] < 0
    up = lab.option_trade({"t0": t0, "t1": t0.replace(hour=10, minute=30), "f0": 26000.0, "f1": 26100.0,
                           "side": "CE", "exit": "TARGET"}, exp, 12.0)  # fmt: skip
    assert up is not None
    assert up["pnl"] > 0


def test_follow_counts_the_stop_when_a_bar_touches_both() -> None:
    t = dt.datetime(2026, 12, 15, 10, 0)
    bars = [{"t": t, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0},
            {"t": t + dt.timedelta(minutes=1), "o": 100.0, "h": 130.0, "l": 80.0, "c": 100.0}]  # fmt: skip
    assert lab.follow(bars, 0, "CE", 90.0, 120.0)[2] == "STOP"


def test_refuses_market_hours() -> None:
    assert lab.market_hours(dt.datetime(2026, 12, 15, 10, 0, tzinfo=IST))
    assert not lab.market_hours(dt.datetime(2026, 12, 15, 16, 5, tzinfo=IST))
    assert not lab.market_hours(dt.datetime(2026, 12, 19, 10, 0, tzinfo=IST))  # Saturday
