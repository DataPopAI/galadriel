"""Strategy lineage against a migrated database — Strategies §15 tests 9, 10, 11."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace

import psycopg
import pytest

from engine.plumbing import strat_store as ss
from engine.strat.registry import load_registry
from tests.db.test_migrations import _wipe
from tools import migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]


@pytest.fixture
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        yield conn


def test_sync_registers_30_trials_once_and_a_tweak_is_a_new_version(db: psycopg.Connection) -> None:
    reg = load_registry(15, 15)
    assert len(ss.sync_registry(db, reg)) == 30
    assert ss.n_trials(db) == 30
    assert ss.sync_registry(db, reg) == []  # unchanged: nothing written, the count never moves
    e = reg.get("flow_ofi_thin_book")
    tweaked = replace(reg, entries={**reg.entries, e.id: replace(e, content_hash="deadbeefdeadbeef")})
    assert ss.sync_registry(db, tweaked) == [("flow_ofi_thin_book", 2)]  # test 11: version n+1
    assert ss.n_trials(db) == 31
    with pytest.raises(psycopg.errors.CheckViolation, match="NO_SILENT_REVISION"):
        db.execute("UPDATE galadriel.strategy_registry SET source_sha256 = 'x' WHERE id = 'flow_ofi_thin_book'")


def test_abandoned_hypotheses_still_count(db: psycopg.Connection) -> None:
    """Test 10: monotonic; no path decrements or resets."""
    assert ss.record_abandoned(db, "dropped idea") == 1
    assert ss.record_abandoned(db, "another") == 2
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("DELETE FROM galadriel.n_trials_ledger")


def test_test_partition_opens_once_and_the_refusal_is_logged(db: psycopg.Connection) -> None:
    """Test 9."""
    ss.open_partition(db, "vp_lvn_traversal", 1, "TRAIN", "fit")
    ss.open_partition(db, "vp_lvn_traversal", 1, "TEST", "final")
    with pytest.raises(ss.PartitionSpent):
        ss.open_partition(db, "vp_lvn_traversal", 1, "TEST", "again")
    ss.open_partition(db, "vp_lvn_traversal", 2, "TEST", "new version, new partition")
    row = db.execute("SELECT count(*) FROM galadriel.partition_refusals").fetchone()
    assert row is not None
    assert row[0] == 1
