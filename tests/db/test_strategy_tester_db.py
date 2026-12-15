"""Migration 0029 and the Strategy tester page data: ledger rows through the WAL, edge-lab runs, options calls."""

from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from agents.options_score import OptionsCallScorer
from agents.strategy_ledgers import StrategyLedgers
from engine.plumbing.wal import Wal, WalWriter
from gateway.strategy_tester import strategy_tester
from shared.config import startup
from tests.db.test_migrations import _wipe
from tools import migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
T0 = dt.datetime(2026, 12, 16, 10, 0, tzinfo=IST)


@pytest.fixture
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        yield conn


class Q:
    def __init__(self, bid: float, ask: float) -> None:
        self.bid, self.ask, self.symbol = bid, ask, "NSE:NIFTY26000CE"


def test_ledger_and_options_rows_reach_the_page(db: psycopg.Connection, tmp_path: Path) -> None:
    assert DSN
    wal = Wal(tmp_path, "agents-test")
    sink = lambda table, row, now: wal.append(table, row, int(now.timestamp() * 1e9))  # noqa: E731
    lg = StrategyLedgers(startup(), None, 65, sink=sink)
    plan = {"strategy": "day_extreme_breakout", "side": "CE", "strike": 26000.0, "symbol": "NSE:NIFTY26000CE",
            "signal_ts": T0.isoformat(), "nifty_fut": 26050.0, "delta": 0.5,
            "management": {"stop_fut": 26020.0, "t1_pts": 30.0, "backstop_premium": 60.0}}  # fmt: skip
    lg.consider(T0, [plan], lambda s, k: Q(99.0, 100.0), {"direction": "LONG", "confidence": 60}, 0.3, {})
    lg.update(T0 + dt.timedelta(minutes=3), 26010.0, lambda s, k: 92.0, 5.0)
    sc = OptionsCallScorer(sink=sink)
    ms = {"fusion": {"families": {"OPTIONS": {"value": -0.4}}}}
    for m in (0, 15, 30):
        sc.observe(T0 + dt.timedelta(minutes=m), 26000.0 - m, ms, None)
    WalWriter(DSN).flush(wal.path)
    db.execute(
        "INSERT INTO galadriel.edge_lab_runs (run_key, run_id, ts, strategy, status, n_trades, summary) "
        "VALUES ('r1:orb_15m_confirmed', 'r1', now(), 'orb_15m_confirmed', 'OK', 3, %s::jsonb)",
        (json.dumps({"n": 3, "pf": 1.4, "net": 900, "avg": 300, "periods": {}}),),
    )
    out = strategy_tester(db, T0.date())
    by = {r["id"]: r for r in out["strategies"]}
    deb = by["day_extreme_breakout"]
    assert deb["live"]["n"] == 1
    assert deb["live"]["losses"] == 1
    assert deb["live"]["options_agreed"]["n"] == 1
    assert by["orb_15m_confirmed"]["lab"]["pf"] == 1.4
    assert out["options_view"]["h15"]["hit_rate"] == 1.0  # a bearish call, futures fell
    assert out["days_left"] == (dt.date(2027, 4, 15) - T0.date()).days
    assert len(out["strategies"]) >= 39
