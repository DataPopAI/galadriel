"""Phase 2 database tests (BUILD_PLAN 2.1-2.7).

Run against a disposable Postgres with pgvector: set GALADRIEL_TEST_DSN to a role that may create
schemas and roles (CI uses a pgvector service container). The fixture wipes schema `galadriel`
and the two Galadriel roles, then applies every migration from empty — which is itself the exit
gate's first half. Skipped when GALADRIEL_TEST_DSN is not set.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tools import migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]

ROLES = ("galadriel_engine", "galadriel_gateway")


def _wipe(conn: psycopg.Connection) -> None:
    conn.execute("DROP SCHEMA IF EXISTS galadriel CASCADE")
    for role in ROLES:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        if exists:
            conn.execute(f"DROP OWNED BY {role}")
            conn.execute(f"DROP ROLE {role}")


@pytest.fixture(scope="module")
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        log: list[str] = []
        pending = migrate.run(DSN, apply_pending=True, out=log)
        assert [m.version for m in pending] == list(range(1, len(migrate.discover()) + 1)), log
        yield conn


@pytest.fixture
def tx(db: psycopg.Connection) -> Iterator[psycopg.Connection]:
    """Each test runs in a transaction that is rolled back."""
    db.execute("BEGIN")
    try:
        yield db
    finally:
        db.execute("ROLLBACK")


def _insert_trade(c: psycopg.Connection, trade_id: str = "T-20261201-001", mode: str = "PAPER", **over: Any) -> None:
    row: dict[str, Any] = {
        "trade_id": trade_id,
        "mode": mode,
        "fill_model": "PAPER_V1" if mode == "PAPER" else None,
        "trade_group_id": f"G-{trade_id}",
        "session_date": dt.date(2026, 12, 1),
        "session_type": "NORMAL",
        "strategy_id": "opt_oi_wall_break",
        "strategy_version": 1,
        "decision_id": f"D-{trade_id}",
        "symbol": "NSE:NIFTY26DEC25500CE",
        "option_type": "CE",
        "strike": 25500,
        "expiry": dt.date(2026, 12, 29),
        "lots": 2,
        "lot_size": 65,
        "quantity": 130,
        "entry_ts": dt.datetime(2026, 12, 1, 10, 42, tzinfo=dt.UTC),
        "entry_price": 148.05,
        "config_hash": "0" * 64,
    }
    row.update(over)
    cols = ", ".join(row)
    vals = ", ".join(["%s"] * len(row))
    c.execute(f"INSERT INTO galadriel.trade_log ({cols}) VALUES ({vals})", list(row.values()))


def _raises(c: psycopg.Connection, sql: str, needle: str, params: tuple[Any, ...] = ()) -> None:
    c.execute("SAVEPOINT s")
    with pytest.raises(psycopg.Error) as exc:
        c.execute(sql, params)
    c.execute("ROLLBACK TO SAVEPOINT s")
    assert needle in str(exc.value), str(exc.value)


# --- migrations -----------------------------------------------------------------------------


def test_second_run_is_a_no_op(db: psycopg.Connection) -> None:
    assert DSN
    log: list[str] = []
    assert migrate.run(DSN, apply_pending=True, out=log) == []
    assert log == [f"up to date ({len(migrate.discover())} migrations)"]


def test_edited_migration_is_refused(db: psycopg.Connection, tmp_path: Path) -> None:
    assert DSN
    for f in migrate.MIGRATIONS.glob("*.sql"):
        shutil.copy(f, tmp_path / f.name)
    first = sorted(tmp_path.glob("0001_*.sql"))[0]
    first.write_text(first.read_text(encoding="utf-8") + "\n-- edited\n", encoding="utf-8")
    with pytest.raises(migrate.MigrationError, match="edited after it was applied"):
        migrate.run(DSN, apply_pending=False, folder=tmp_path)


def test_missing_applied_migration_is_refused(db: psycopg.Connection, tmp_path: Path) -> None:
    assert DSN
    for f in sorted(migrate.MIGRATIONS.glob("*.sql"))[:-1]:
        shutil.copy(f, tmp_path / f.name)
    with pytest.raises(migrate.MigrationError, match="missing from migrations"):
        migrate.run(DSN, apply_pending=False, folder=tmp_path)


def test_numbering_must_be_contiguous(tmp_path: Path) -> None:
    (tmp_path / "0001_a.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "0003_c.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(migrate.MigrationError, match="contiguous"):
        migrate.discover(tmp_path)


# --- the exit gate: mode is immutable -----------------------------------------------------------


def test_exit_gate_mode_trigger_rejects_an_update_of_mode(tx: psycopg.Connection) -> None:
    _insert_trade(tx)
    _raises(
        tx,
        "UPDATE galadriel.trade_log SET mode = 'LIVE', fill_model = NULL WHERE trade_id = 'T-20261201-001'",
        "MODE_IMMUTABLE",
    )
    tx.execute(
        "INSERT INTO galadriel.trade_reasons (trade_id, mode, entry_reason, scores_entry, regime_entry) "
        "VALUES ('T-20261201-001', 'PAPER', 'break confirmed', '{}', '{}')"
    )
    _raises(tx, "UPDATE galadriel.trade_reasons SET mode = 'LIVE' WHERE trade_id = 'T-20261201-001'", "MODE_IMMUTABLE")


def test_modes_land_in_separate_partitions(tx: psycopg.Connection) -> None:
    _insert_trade(tx, "T-P", "PAPER")
    _insert_trade(tx, "T-L", "LIVE")
    paper = tx.execute("SELECT trade_id FROM galadriel.trade_log_paper").fetchall()
    live = tx.execute("SELECT trade_id FROM galadriel.trade_log_live").fetchall()
    assert paper == [("T-P",)]
    assert live == [("T-L",)]


def test_paper_needs_a_fill_model_and_live_has_none(tx: psycopg.Connection) -> None:
    tx.execute("SAVEPOINT a")
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_trade(tx, "T-X", "PAPER", fill_model=None)
    tx.execute("ROLLBACK TO SAVEPOINT a")
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_trade(tx, "T-Y", "LIVE", fill_model="PAPER_V1")


def test_quantity_is_lots_times_lot_size(tx: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_trade(tx, quantity=100)


# --- append-only records ------------------------------------------------------------------------


def test_closed_trade_is_frozen_and_trades_are_never_deleted(tx: psycopg.Connection) -> None:
    _insert_trade(tx)
    tx.execute(
        "UPDATE galadriel.trade_log SET exit_ts = entry_ts + interval '25 minutes', exit_price = 228.00 "
        "WHERE trade_id = 'T-20261201-001'"
    )
    _raises(tx, "UPDATE galadriel.trade_log SET net_pnl = 1 WHERE trade_id = 'T-20261201-001'", "TRADE_CLOSED")
    _raises(tx, "DELETE FROM galadriel.trade_log WHERE trade_id = 'T-20261201-001'", "APPEND_ONLY")


def test_entry_fields_cannot_change_on_an_open_trade(tx: psycopg.Connection) -> None:
    _insert_trade(tx)
    _raises(
        tx,
        "UPDATE galadriel.trade_log SET entry_price = 140 WHERE trade_id = 'T-20261201-001'",
        "TRADE_ENTRY_IMMUTABLE",
    )


@pytest.mark.parametrize(
    "table",
    [
        "decision_log",
        "trade_events",
        "mode_switch_log",
        "terminal_log",
        "llm_call_log",
        "telegram_command_log",
        "node_transitions",
        "n_trials_ledger",
        "partition_access_log",
        "api_budget_log",
        "preparation_report",
        "history_request_log",
    ],
)
def test_logs_are_append_only(tx: psycopg.Connection, table: str) -> None:
    """Row edits are refused by a row trigger (proved on real rows elsewhere); TRUNCATE by a statement trigger."""
    trig = tx.execute(
        "SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'galadriel' AND c.relname = %s AND t.tgname = 'append_only_rows'",
        (table,),
    ).fetchone()
    assert trig == (1,), f"{table}: no append-only row trigger"
    _raises(tx, f"TRUNCATE galadriel.{table}", "APPEND_ONLY")


@pytest.mark.parametrize(
    "table",
    [
        "trade_log",
        "trade_log_paper",
        "trade_log_live",
        "trade_reasons_paper",
        "trade_reasons_live",
        "trade_events_paper",
        "trade_events_live",
        "mistake_log",
    ],
)
def test_trading_tables_and_partitions_cannot_be_truncated(tx: psycopg.Connection, table: str) -> None:
    _raises(tx, f"TRUNCATE galadriel.{table} CASCADE", "APPEND_ONLY")


def test_partition_rows_cannot_be_deleted_directly(tx: psycopg.Connection) -> None:
    _insert_trade(tx)
    _raises(tx, "DELETE FROM galadriel.trade_log_paper", "APPEND_ONLY")


def test_decision_log_rows_cannot_be_edited(tx: psycopg.Connection) -> None:
    tx.execute(
        "INSERT INTO galadriel.decision_log (decision_id, ts, session_date, action, failing_gate, scores, "
        "switch_position, effective_mode, config_hash) VALUES ('D-1', now(), '2026-12-01', 'REFUSE', 'EV_MIN_R', "
        "'{\"ecs\": 0.66}', 'LIVE', 'PAPER', %s)",
        ("0" * 64,),
    )
    _raises(tx, "UPDATE galadriel.decision_log SET action = 'ENTER' WHERE decision_id = 'D-1'", "APPEND_ONLY")


def test_n_trials_is_monotonic(tx: psycopg.Connection) -> None:
    tx.execute("INSERT INTO galadriel.n_trials_ledger (n, hypothesis, origin) VALUES (1, 'h1', 'REGISTRY')")
    tx.execute("INSERT INTO galadriel.n_trials_ledger (n, hypothesis, origin) VALUES (2, 'h2', 'REGISTRY')")
    _raises(
        tx,
        "INSERT INTO galadriel.n_trials_ledger (n, hypothesis, origin) VALUES (4, 'h4', 'DISCOVERY')",
        "N_TRIALS_MONOTONIC",
    )


def test_outbox_only_delivery_fields_change(tx: psycopg.Connection) -> None:
    tx.execute("INSERT INTO galadriel.telegram_outbox (category, priority, text) VALUES ('TRADE', 1, 'entry')")
    tx.execute("UPDATE galadriel.telegram_outbox SET attempts = 1, sent_ts = now(), telegram_message_id = 7")
    _raises(tx, "UPDATE galadriel.telegram_outbox SET text = 'edited'", "OUTBOX_IMMUTABLE")


# --- access (BUILD_PLAN 2.7) --------------------------------------------------------------------


def test_every_table_has_rls_and_both_role_policies(db: psycopg.Connection) -> None:
    rows = db.execute(
        """
        SELECT c.relname, c.relrowsecurity,
               array(SELECT polname FROM pg_policy p WHERE p.polrelid = c.oid ORDER BY polname)
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'galadriel' AND c.relkind IN ('r', 'p')
        """
    ).fetchall()
    assert len(rows) > 40
    for name, rls, policies in rows:
        assert rls, f"{name}: row-level security is off"
        assert {"engine_all", "gateway_read"} <= set(policies), f"{name}: policies {policies}"


def test_gateway_reads_but_cannot_write_trading_tables(tx: psycopg.Connection) -> None:
    tx.execute("SET LOCAL ROLE galadriel_gateway")
    tx.execute("SELECT count(*) FROM galadriel.trade_log").fetchone()
    tx.execute("SAVEPOINT g")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _insert_trade(tx)
    tx.execute("ROLLBACK TO SAVEPOINT g")
    tx.execute(
        "INSERT INTO galadriel.telegram_command_log (from_id, chat_id, command, accepted) "
        "VALUES (1, 1, '/status', true)"
    )


def test_engine_writes_trading_tables(tx: psycopg.Connection) -> None:
    tx.execute("SET LOCAL ROLE galadriel_engine")
    _insert_trade(tx)
    assert tx.execute("SELECT count(*) FROM galadriel.trade_log").fetchone() == (1,)


def test_public_has_no_access(tx: psycopg.Connection) -> None:
    tx.execute("CREATE ROLE galadriel_probe NOLOGIN")
    tx.execute("SET LOCAL ROLE galadriel_probe")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        tx.execute("SELECT 1 FROM galadriel.trade_log")


# --- memory -------------------------------------------------------------------------------------


def test_memory_support_counts_add_up_and_source_type_is_required(tx: psycopg.Connection) -> None:
    _raises(
        tx,
        "INSERT INTO galadriel.memory_docs (doc_id, collection, title, body, source_type, status, support_n, "
        "support_n_live, support_n_paper) "
        "VALUES ('lesson-x', 'lessons', 't', 'b', 'FUND_EXPERIENCE', 'ACTIVE', 3, 1, 1)",
        "check",
    )
    _raises(
        tx,
        "INSERT INTO galadriel.memory_docs (doc_id, collection, title, body, status) "
        "VALUES ('lesson-y', 'lessons', 't', 'b', 'ACTIVE')",
        "source_type",
    )


def _memory_doc(c: psycopg.Connection) -> None:
    c.execute(
        "INSERT INTO galadriel.memory_docs (doc_id, collection, title, body, source_type, status) "
        "VALUES ('session-2026-12-01', 'sessions', 't', 'b', 'FUND_EXPERIENCE', 'ACTIVE')"
    )


def _vec(x: float) -> str:
    return "[" + ",".join([str(x)] * 1536) + "]"


def test_memory_chunk_stores_a_1536_vector_of_the_configured_model(tx: psycopg.Connection) -> None:
    _memory_doc(tx)
    tx.execute(
        "INSERT INTO galadriel.memory_chunks (doc_id, chunk_idx, content, embedding_model, embedding) "
        "VALUES ('session-2026-12-01', 0, 'c', 'text-embedding-3-small', %s)",
        (_vec(0.01),),
    )
    row = tx.execute(
        "SELECT extensions.vector_dims(embedding), embedding_model FROM galadriel.memory_chunks"
    ).fetchone()
    assert row == (1536, "text-embedding-3-small")


def test_memory_refuses_another_model_or_dimension(tx: psycopg.Connection) -> None:
    _memory_doc(tx)
    _raises(
        tx,
        "INSERT INTO galadriel.memory_chunks (doc_id, chunk_idx, content, embedding_model, embedding) "
        "VALUES ('session-2026-12-01', 0, 'c', 'other-model', %s)",
        "memory_chunks_one_model",
        (_vec(0.01),),
    )
    _raises(
        tx,
        "INSERT INTO galadriel.memory_chunks (doc_id, chunk_idx, content, embedding_model, embedding) "
        "VALUES ('session-2026-12-01', 1, 'c', 'text-embedding-3-small', '[0.1,0.2,0.3]')",
        "expected 1536 dimensions",
    )


def test_memory_has_the_hnsw_cosine_index(db: psycopg.Connection) -> None:
    idx = db.execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'galadriel' AND indexname = 'memory_chunks_embedding_hnsw'"
    ).fetchone()
    assert idx is not None
    assert "hnsw" in idx[0]
    assert "vector_cosine_ops" in idx[0]


# --- WAL writer (BUILD_PLAN 4.7) --------------------------------------------------------------------


def test_wal_writer_lands_each_record_exactly_once(db: psycopg.Connection, tmp_path: Path) -> None:
    from engine.plumbing.wal import Wal, WalWriter

    assert DSN
    wal = Wal(tmp_path, "2026-12-02-engine")
    wal.append(
        "terminal_log",
        {
            "ts": "2026-12-02T09:15:00+05:30",
            "session_date": "2026-12-02",
            "mode": "PAPER",
            "category": "SESSION",
            "severity": "INFO",
            "message": "recorder started",
        },
        1,
    )
    wal.append(
        "decision_log",
        {
            "decision_id": "D-WAL-1",
            "ts": "2026-12-02T09:40:00+05:30",
            "session_date": "2026-12-02",
            "action": "REFUSE",
            "failing_gate": "EV_MIN_R",
            "scores": {"ecs": 0.66},
            "switch_position": "PAPER",
            "effective_mode": "PAPER",
            "config_hash": "0" * 64,
        },
        2,
    )
    wal.close()
    writer = WalWriter(DSN)
    try:
        assert writer.flush(wal.path) == 2
        assert writer.flush(wal.path) == 0  # replay after a restart writes nothing twice
        n = db.execute("SELECT count(*) FROM galadriel.decision_log WHERE decision_id = 'D-WAL-1'").fetchone()
        assert n == (1,)
        scores = db.execute("SELECT scores FROM galadriel.decision_log WHERE decision_id = 'D-WAL-1'").fetchone()
        assert scores == ({"ecs": 0.66},)
    finally:
        _wipe(db)
        migrate.run(DSN, apply_pending=True)


def test_orchestrator_journal_lands_in_the_database(db: psycopg.Connection, tmp_path: Path) -> None:
    """Owner brief 2026-12-12 §11/§15: a whole PAPER cycle (snapshot → reports → decision → proposal → trade →
    events → position state → outcome → agent performance) reaches Supabase through the WAL, no row refused."""
    import datetime as _dt

    from agents.store import Store
    from tests.unit.test_agents import NOW, runtime, view

    assert DSN
    rt = runtime(tmp_path)
    store = Store(tmp_path / "wal", "0" * 64, DSN)
    rt.store = rt.orch.store = rt.orch.supervisor.store = store
    rt.think(NOW)
    rt.tick(NOW)
    v = view(NOW + _dt.timedelta(seconds=40), bid=88.0, ask=89.0)
    v["orderbook"]["last_price"] = 25514.0
    rt.view = v
    rt.tick(NOW + _dt.timedelta(seconds=40))
    n = store.flush()
    assert store.writer is not None
    assert store.writer.failed == {}, store.writer.failed
    assert n > 10
    q = lambda sql: db.execute(sql).fetchone()[0]  # noqa: E731
    assert q("SELECT count(*) FROM galadriel.agent_analysis") >= 4
    assert q("SELECT risk_verdict FROM galadriel.trade_proposals") == "APPROVE"
    assert q("SELECT exit_trigger FROM galadriel.trade_log") == "STOP"
    assert q("SELECT count(*) FROM galadriel.trade_events") >= 3
    assert q("SELECT state FROM galadriel.active_positions") == "CLOSED"
    assert q("SELECT count(*) FROM galadriel.agent_performance") == 4
    assert q("SELECT count(*) FROM galadriel.trading_rules WHERE active") >= 6
    # the trade-management engine (migration 0022): its events with the exit audit, and the position's state
    assert q("SELECT count(*) FROM galadriel.trade_management_events WHERE event = 'FULL_EXIT_TRIGGERED'") == 1
    assert q("SELECT detail->>'exit_authorized_by' FROM galadriel.trade_management_events "
             "WHERE event = 'FULL_EXIT_TRIGGERED'") == "DYNAMIC_TRADE_MANAGEMENT_ENGINE"  # fmt: skip
    assert q("SELECT component_scores IS NOT NULL FROM galadriel.active_positions")
    assert q("SELECT value->>'structure' FROM galadriel.dtme_config WHERE key = 'weights'") == "0.25"
    # the strategy selection engine (migration 0023): shadow history, its execution link, the seeded matrix
    from agents.compat import COLUMNS, DEFAULTS

    assert q("SELECT count(*) FROM galadriel.strategy_selection") >= 1
    assert q("SELECT mode FROM galadriel.strategy_selection LIMIT 1") == "ACTIVE"  # migration 0025
    assert q("SELECT count(*) FROM galadriel.strategy_selection_execution") >= 1
    assert q("SELECT count(*) FROM galadriel.strategy_selection_outcomes") >= 1
    assert q("SELECT count(*) FROM galadriel.strategy_regime_compat") == len(DEFAULTS) * len(COLUMNS)
    assert q("SELECT value #>> '{}' FROM galadriel.selection_config WHERE key = 'mode'") == "ACTIVE"
    # the counterfactual ledger (migration 0025): every candidate of the cycle, recorded at the decision time
    assert q("SELECT count(*) FROM galadriel.counterfactual_ledger WHERE kind = 'DECISION'") >= 1
    assert q("SELECT detail->>'pipeline_verdict' FROM galadriel.counterfactual_ledger LIMIT 1") is not None
    # the decision trace (migration 0024): the chain snapshot → decision → approval → order lands in Supabase
    assert q("SELECT count(*) FROM galadriel.decision_trace WHERE kind = 'ORDER'") >= 1
    assert q("SELECT count(DISTINCT decision_id) FROM galadriel.decision_trace WHERE kind IN ('DECISION', 'RISK', "
             "'ORDER') AND decision_id IS NOT NULL") >= 1  # fmt: skip
    assert store.flush() == 0  # exactly once


def test_straddle_journal_lands_in_the_database(db: psycopg.Connection, tmp_path: Path) -> None:
    """Two legs, one structure (migration 0021): two trade_log rows sharing a group, decision STRADDLE."""
    import datetime as _dt

    from agents.store import Store
    from tests.unit.test_straddle import NOW, _straddle_rt, sview

    assert DSN
    rt = _straddle_rt(tmp_path)
    store = Store(tmp_path / "wal", "0" * 64, DSN)
    rt.store = rt.orch.store = rt.orch.supervisor.store = store
    t0 = NOW + _dt.timedelta(minutes=30)  # another moment than the other journal test (snapshot ids are data ids)
    v0 = sview(t0)
    v0["live"]["data_ts"] = t0.isoformat()
    rt.view = v0
    rt.think(t0)
    rt.tick(t0)
    t = t0 + _dt.timedelta(minutes=2)
    v = sview(t, ce=(70.0, 71.0), pe=(80.0, 81.0))  # the pair falls through its stop
    v["live"]["data_ts"] = t.isoformat()
    rt.view = v
    rt.tick(t)
    store.flush()
    assert store.writer is not None
    assert store.writer.failed == {}, store.writer.failed
    q = lambda sql: db.execute(sql).fetchall()  # noqa: E731
    assert q("SELECT decision FROM galadriel.trade_proposals WHERE decision = 'STRADDLE'")
    rows = q(
        "SELECT option_type, trade_group_id, exit_trigger FROM galadriel.trade_log WHERE strategy_id = 'long_straddle'"
    )
    assert sorted(r[0] for r in rows) == ["CE", "PE"]
    assert len({r[1] for r in rows}) == 1
    assert {r[2] for r in rows} == {"STOP"}
    assert q("SELECT structure, state FROM galadriel.active_positions WHERE structure = 'STRADDLE'")[-1] == (
        "STRADDLE",
        "CLOSED",
    )


def test_journal_backfill_puts_the_agents_old_paper_trades_in_the_journal(
    db: psycopg.Connection, tmp_path: Path
) -> None:
    """Owner 2026-12-12 09:51: the agents' PAPER trades before the journal wiring reach trade_log / trade_events
    (the Journal page's source), with partial exits, once only."""
    import json as _json

    from gateway.pages import journal
    from tools.journal_backfill import backfill

    assert DSN
    rows = [
        {"ts": "2026-12-08T10:05:00+05:30", "event": "FILL_BUY", "mode": "PAPER", "symbol": "NSE:NIFTY26D0825800CE",
         "side": "CE", "strike": 25800, "lots": 4, "units": 260, "entry": 120.0, "stop": 100.0, "target": 160.0,
         "opened": "2026-12-08T10:05:00+05:30", "strategy": "sweep_reversal", "thesis": "bids defend 25780"},
        {"ts": "2026-12-08T10:20:00+05:30", "event": "FILL_SELL_PART", "lots": 2, "entry": 120.0, "exit": 150.0,
         "pnl": 3800.0, "costs": 100.0, "reason": "FIRST_TARGET", "closed": "2026-12-08T10:20:00+05:30"},
        {"ts": "2026-12-08T10:41:00+05:30", "event": "FILL_SELL", "lots": 2, "entry": 120.0, "exit": 141.0,
         "pnl": 2630.0, "costs": 100.0, "reason": "TRAIL", "closed": "2026-12-08T10:41:00+05:30"},
    ]  # fmt: skip
    p = tmp_path / "agents_journal.jsonl"
    p.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")
    res = backfill(DSN, p, tmp_path / "wal", "0" * 64)
    assert res["failed"] == {}, res
    assert len(res["written"]) == 1
    body = journal(db, {"mode": "PAPER", "from": "2026-12-08", "to": "2026-12-08"})
    t = next(x for x in body["trades"] if x["trade_id"] == res["written"][0]["trade_id"])
    assert t["lots"] == 4
    assert t["net_pnl"] == 6430.0
    assert t["exit_trigger"] == "TRAIL"
    assert t["expiry"] == "2026-12-08"
    assert [e["event"] for e in t["events"]] == ["ENTRY", "STOP_SET", "SCALE_OUT", "EXIT"]
    again = backfill(DSN, p, tmp_path / "wal2", "0" * 64)
    assert again["written"] == []  # idempotent
