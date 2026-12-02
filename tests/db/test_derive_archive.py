"""tools/derive_archive.py against a migrated database: tables and results written, START loads ER."""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Iterator

import psycopg
import pytest

from engine.plumbing import ind_archive as ia
from shared.config import startup
from tests.db.test_ind_archive import seed_candles
from tests.db.test_migrations import _wipe
from tools import derive_archive, migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]


@pytest.fixture
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        yield conn


def test_tables_and_tests_are_written_and_er_reaches_start(db: psycopg.Connection) -> None:
    days = [
        dt.date(2026, 11, 2) + dt.timedelta(days=i)
        for i in range(28)
        if (dt.date(2026, 11, 2) + dt.timedelta(days=i)).weekday() < 5
    ]
    seed_candles(db, days)
    out = derive_archive.run(db, True, True)
    assert out["sessions"] == len(days)
    names = {r[0] for r in db.execute("SELECT name FROM galadriel.calibration_tables").fetchall()}
    assert names == {"er_tod", "atr_1min_close", "u9_moves", "trend_lr", "trend_hazard"}
    tests = {r[0]: r[1] for r in db.execute("SELECT test_id, verdict FROM galadriel.retrospective_results").fetchall()}
    assert set(tests) == {"seas_intraday_momentum", "exit_trend_continuation"}
    assert tests["seas_intraday_momentum"] == "TOO_FEW_SIGNALS"  # 20 sessions cannot reach 30 signals
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("DELETE FROM galadriel.calibration_tables")
    prior = ia.load_prior(db, startup(), days[-1] + dt.timedelta(days=3), 375)
    assert prior.er_tod  # START has ER-by-minute samples, so er_pctile (and auction_state) can resolve
