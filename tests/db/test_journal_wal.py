"""Phase 10.6: a full PAPER trade through Journal → WAL → WalWriter → Postgres, exactly once."""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from engine.exe import journal as j
from engine.plumbing.wal import Wal, WalWriter
from tests.db.test_migrations import _wipe
from tools import migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


@pytest.fixture
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        yield conn


def test_paper_trade_round_trip(db: psycopg.Connection, tmp_path: Path) -> None:
    assert DSN
    wal = Wal(tmp_path, "2026-12-03")
    jr = j.Journal(wal, "cfg")
    t0 = dt.datetime(2026, 12, 3, 10, 5, tzinfo=IST)
    t1 = t0 + dt.timedelta(minutes=42)
    trade = {
        "trade_id": "T1", "mode": "PAPER", "fill_model": "PAPER_V1", "trade_group_id": "TG1",
        "session_date": dt.date(2026, 12, 3), "session_type": "NORMAL", "strategy_id": "s1", "strategy_version": 1,
        "decision_id": "D1", "symbol": "NSE:NIFTY25D0925500CE", "option_type": "CE", "strike": 25500,
        "expiry": dt.date(2026, 12, 9), "lots": 2, "lot_size": 65, "quantity": 130, "entry_ts": t0,
        "entry_price": 148.05, "stop_underlying": 25372.0, "stop_premium": 121.40, "risk_per_lot": 1729.0,
    }  # fmt: skip
    jr.decision({"decision_id": "D1", "ts": t0, "session_date": dt.date(2026, 12, 3), "action": "ENTER",
                 "scores": {"ecs": 0.76}, "switch_position": "PAPER", "effective_mode": "PAPER"})  # fmt: skip
    jr.entry(trade, {"entry_reason": "absorption", "scores_entry": {"ecs": 0.76}, "regime_entry": {}}, "Bought …")
    jr.stop("T1", "PAPER", t0, 25372.0, "Stop set …", first=True)
    jr.scale_out("T1", "PAPER", t0 + dt.timedelta(minutes=20), 1, 201.35, "Sold 1 of 2 …")
    res = j.trade_result([(2, 148.05)], [(1, 201.35), (1, 228.0)], 65, 130.0, 1729.0)
    jr.exit("T1", "PAPER", t1, 1, 228.0, "RUNNER_TRAIL", res, "Sold 1 lot …")
    w = WalWriter(DSN)
    assert w.flush(wal.path) == 8
    assert w.flush(wal.path) == 0  # exactly once
    row = db.execute("SELECT exit_trigger, exit_price, net_pnl, fill_model FROM galadriel.trade_log").fetchone()
    assert row is not None
    assert row[0] == "RUNNER_TRAIL"
    assert float(row[1]) == 228.0
    assert float(row[2]) == pytest.approx(res["net_pnl"])
    assert row[3] == "PAPER_V1"
    ev = db.execute("SELECT seq, event FROM galadriel.trade_events ORDER BY seq").fetchall()
    assert ev == [(1, "ENTRY"), (2, "STOP_SET"), (3, "SCALE_OUT"), (4, "EXIT")]
    with pytest.raises(psycopg.errors.CheckViolation, match="TRADE_CLOSED"):
        db.execute("UPDATE galadriel.trade_log SET exit_price = 1 WHERE trade_id = 'T1'")
