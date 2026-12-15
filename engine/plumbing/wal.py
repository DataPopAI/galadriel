"""Write-ahead log and its database writer (BUILD_PLAN 4.7; SYSTEM_ARCHITECTURE §3.C.2 item 6).

P2 records — trade_log, trade_events, decision_log, state snapshots — are written to a local
append-only file **synchronously** (an fsync'd line, microseconds to milliseconds) before the broker
call or state change they describe. A separate writer process flushes them to Postgres. A slow or
unreachable database delays the journal, never an order; on restart the writer replays whatever
was not yet flushed, and ``galadriel.wal_applied`` makes every record land exactly once.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = ["WAL_TABLES", "Wal", "WalRecord", "WalWriter", "read_wal"]

# Tables the writer may insert into. Anything else in a WAL line is refused, never executed.
WAL_TABLES = frozenset(
    {
        "trade_log",
        "trade_reasons",
        "trade_events",
        "decision_log",
        "session_log",
        "mistake_log",
        "mode_switch_log",
        "node_transitions",
        "terminal_log",
        "api_budget_log",
        "preparation_report",
        "telegram_outbox",
        "trade_log_close",  # not a table: the one UPDATE the writer performs (closes an open trade_log row)
        # the coordinated trading system (migration 0020)
        "market_snapshots",
        "agent_analysis",
        "trade_proposals",
        "trading_memory",
        "agent_performance",
        "active_positions",  # upserted on trade_id (the supervisor's current state of a position)
        "trade_management_events",  # migration 0022: the trade-management engine's event history + exit audit
        # migration 0023: the strategy selection engine's history, its link to execution, rolling performance
        "strategy_selection",
        "strategy_selection_execution",
        "strategy_performance",
        "decision_trace",
        "counterfactual_ledger",  # migration 0025: every candidate's decision-time record and simulated outcome
        "mrtie_lifecycle_events",  # migration 0027: the MRTIE trend lifecycle's event history
        "strategy_ledger_trades",  # migration 0029: the per-strategy paper ledgers (OPEN / CLOSE)
        "options_call_scores",  # migration 0029: the Options desk's direction call, scored at +15 / +30 min
    }
)
UPSERT_KEYS = {"active_positions": ("trade_id",)}
# append-only event tables keyed by a deterministic key: a duplicate (re-derived after a restart) is ignored
IGNORE_DUPLICATE_KEYS = {
    "mrtie_lifecycle_events": ("event_key",),
    "strategy_ledger_trades": ("event_key",),
    "options_call_scores": ("event_key",),
}
# trade_log_close may set only these columns, and only on a row that is still open (exit_ts IS NULL);
# the trade_log_guard trigger then freezes it (Memory §4.6).
CLOSE_COLUMNS = frozenset(
    {"exit_ts", "exit_price", "exit_trigger", "fees", "slippage", "gross_pnl", "net_pnl", "r_multiple"}
)
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True)
class WalRecord:
    wal_id: str  # "<file stem>:<seq>" — unique for ever
    seq: int
    ts_ns: int
    table: str
    row: Mapping[str, Any]


class Wal:
    """Append-only, fsync'd, one JSON line per record, one file per IST day."""

    def __init__(self, directory: Path, stem: str) -> None:
        self.directory = directory
        self.stem = stem
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"{stem}.wal.jsonl"
        self._lock = threading.Lock()
        self._seq = sum(1 for _ in read_wal(self.path)) if self.path.exists() else 0
        self._fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)

    def append(self, table: str, row: Mapping[str, Any], ts_ns: int) -> WalRecord:
        if table not in WAL_TABLES:
            raise ValueError(f"WAL: {table!r} is not a WAL table")
        with self._lock:
            self._seq += 1
            rec = WalRecord(f"{self.stem}:{self._seq}", self._seq, ts_ns, table, dict(row))
            line = json.dumps(
                {"seq": rec.seq, "ts_ns": ts_ns, "table": table, "row": rec.row},
                separators=(",", ":"),
                default=str,
            )
            os.write(self._fd, (line + "\n").encode())
            os.fsync(self._fd)
        return rec

    def close(self) -> None:
        os.close(self._fd)


def read_wal(path: Path) -> Iterator[WalRecord]:
    """Every complete record in a WAL file. A torn final line (crash mid-write) is ignored."""
    stem = path.name.removesuffix(".wal.jsonl")
    with path.open("rb") as fh:
        for raw in fh:
            if not raw.endswith(b"\n"):
                return
            d = json.loads(raw)
            yield WalRecord(f"{stem}:{d['seq']}", int(d["seq"]), int(d["ts_ns"]), str(d["table"]), d["row"])


class WalWriter:
    """Flushes WAL records into Postgres, exactly once each (``galadriel.wal_applied``)."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.failed: dict[str, str] = {}  # wal_id -> error (skip_errors mode): logged once, never retried in-process

    def flush(self, path: Path, skip_errors: bool = False) -> int:
        """Apply every record of ``path`` not yet applied. Returns how many were written now. With
        ``skip_errors`` a record the database refuses is remembered in ``failed`` and skipped, so one bad row
        never holds back the rest (the agents' journal); without it the first error raises."""
        import psycopg  # noqa: PLC0415 - the writer process needs it; the engine path does not
        from psycopg import sql  # noqa: PLC0415

        written = 0
        with psycopg.connect(self.dsn) as conn:
            for rec in read_wal(path):
                if rec.wal_id in self.failed:
                    continue
                if skip_errors:
                    try:
                        written += self._one(conn, rec, sql)
                    except Exception as exc:
                        self.failed[rec.wal_id] = repr(exc)[:300]
                    continue
                written += self._one(conn, rec, sql)
        return written

    def _one(self, conn: Any, rec: WalRecord, sql: Any) -> int:
        if rec.table not in WAL_TABLES:
            raise ValueError(f"WAL {rec.wal_id}: table {rec.table!r} refused")
        cols = list(rec.row)
        if not cols or not all(_IDENT.match(c) for c in cols):
            raise ValueError(f"WAL {rec.wal_id}: bad column names")
        with conn.transaction():
            claimed = conn.execute(
                "INSERT INTO galadriel.wal_applied (wal_id, table_name) VALUES (%s, %s) "
                "ON CONFLICT (wal_id) DO NOTHING RETURNING wal_id",
                (rec.wal_id, rec.table),
            ).fetchone()
            if claimed is None:
                return 0
            if rec.table == "trade_log_close":
                sets = [c for c in cols if c in CLOSE_COLUMNS]
                if set(cols) - CLOSE_COLUMNS - {"trade_id", "mode"} or not sets:
                    raise ValueError(f"WAL {rec.wal_id}: trade_log_close may set only {sorted(CLOSE_COLUMNS)}")
                upd = sql.SQL(
                    "UPDATE galadriel.trade_log SET {} WHERE trade_id = %s AND mode = %s AND exit_ts IS NULL"
                ).format(sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(c)) for c in sets))
                cur = conn.execute(upd, [*[_adapt(rec.row[c]) for c in sets], rec.row["trade_id"], rec.row["mode"]])
                if cur.rowcount != 1:
                    raise ValueError(f"WAL {rec.wal_id}: no open trade {rec.row['trade_id']} to close")
                return 1
            if rec.table in UPSERT_KEYS:
                keys = UPSERT_KEYS[rec.table]
                upd = [c for c in cols if c not in keys]
                stmt = sql.SQL("INSERT INTO galadriel.{} ({}) VALUES ({}) ON CONFLICT ({}) DO UPDATE SET {}").format(
                    sql.Identifier(rec.table),
                    sql.SQL(", ").join(sql.Identifier(c) for c in cols),
                    sql.SQL(", ").join(sql.Placeholder() for _ in cols),
                    sql.SQL(", ").join(sql.Identifier(k) for k in keys),
                    sql.SQL(", ").join(
                        sql.SQL("{} = EXCLUDED.{}").format(sql.Identifier(c), sql.Identifier(c)) for c in upd
                    ),
                )
                conn.execute(stmt, [_adapt(rec.row[c]) for c in cols])
                return 1
            if rec.table in IGNORE_DUPLICATE_KEYS:
                stmt = sql.SQL("INSERT INTO galadriel.{} ({}) VALUES ({}) ON CONFLICT ({}) DO NOTHING").format(
                    sql.Identifier(rec.table),
                    sql.SQL(", ").join(sql.Identifier(c) for c in cols),
                    sql.SQL(", ").join(sql.Placeholder() for _ in cols),
                    sql.SQL(", ").join(sql.Identifier(k) for k in IGNORE_DUPLICATE_KEYS[rec.table]),
                )
                conn.execute(stmt, [_adapt(rec.row[c]) for c in cols])
                return 1
            stmt = sql.SQL("INSERT INTO galadriel.{} ({}) VALUES ({})").format(
                sql.Identifier(rec.table),
                sql.SQL(", ").join(sql.Identifier(c) for c in cols),
                sql.SQL(", ").join(sql.Placeholder() for _ in cols),
            )
            conn.execute(stmt, [_adapt(rec.row[c]) for c in cols])
        return 1


def _adapt(v: Any) -> Any:
    if isinstance(v, (dict, list)):
        from psycopg.types.json import Jsonb  # noqa: PLC0415

        return Jsonb(v)
    return v
