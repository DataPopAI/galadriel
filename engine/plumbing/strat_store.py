"""Strategy lineage storage (BUILD_PLAN 9.4; Strategies §4.3, §6.1, §7.1).

* ``sync_registry`` — every registry entry and book setup becomes a ``strategy_registry`` row keyed by
  ``(id, version)``. A changed content hash under the same id is a **new version** with its own trial in
  ``n_trials_ledger`` (monotonic, append-only); an unchanged entry writes nothing. Run at START.
* ``open_partition`` — logs every TRAIN / VALIDATE / TEST access; a second TEST access for one version is
  refused by the database (migration 0015) and recorded in ``partition_refusals`` (test 9).
* ``record_abandoned`` — an abandoned hypothesis still costs a trial (test 10).
"""

from __future__ import annotations

import json
from typing import Any

import psycopg

from engine.strat.registry import Registry

__all__ = ["PartitionSpent", "n_trials", "open_partition", "record_abandoned", "sync_registry"]


class PartitionSpent(RuntimeError):  # noqa: N818 - the name is the condition the spec names
    """The TEST partition for this strategy version was already opened (§7.1)."""


def n_trials(conn: psycopg.Connection[Any]) -> int:
    row = conn.execute("SELECT COALESCE(max(n), 0) FROM galadriel.n_trials_ledger").fetchone()
    return int(row[0]) if row else 0


def _next_trial(conn: psycopg.Connection[Any], sid: str | None, version: int | None, hyp: str, origin: str) -> int:
    n = n_trials(conn) + 1
    conn.execute(
        "INSERT INTO galadriel.n_trials_ledger (n, strategy_id, version, hypothesis, origin) VALUES (%s,%s,%s,%s,%s)",
        (n, sid, version, hyp, origin),
    )
    return n


def sync_registry(conn: psycopg.Connection[Any], reg: Registry) -> list[tuple[str, int]]:
    """Insert new (id, version) rows for new or changed entries. Returns what was registered."""
    added: list[tuple[str, int]] = []
    with conn.transaction():
        for e in reg.entries.values():
            rows = conn.execute(
                "SELECT version, source_sha256 FROM galadriel.strategy_registry WHERE id = %s ORDER BY version DESC",
                (e.id,),
            ).fetchall()
            if rows and rows[0][1] == e.content_hash:
                continue
            version = (int(rows[0][0]) + 1) if rows else 1
            kind = "BOOK_SETUP" if e.source == "BOOK" else "STRATEGY"
            conn.execute(
                "INSERT INTO galadriel.strategy_registry (id, version, kind, state, auction_relation, definition, "
                "source_sha256) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (e.id, version, kind, e.tier, e.auction_relation, json.dumps(dict(e.raw), default=str), e.content_hash),
            )
            _next_trial(conn, e.id, version, f"{e.id} v{version}", "BOOK_SETUP" if e.source == "BOOK" else "REGISTRY")
            added.append((e.id, version))
    return added


def record_abandoned(conn: psycopg.Connection[Any], hypothesis: str) -> int:
    """An abandoned hypothesis still increments N_TRIALS (§13.6, test 10)."""
    return _next_trial(conn, None, None, hypothesis, "DISCARDED")


def open_partition(conn: psycopg.Connection[Any], sid: str, version: int, partition: str, purpose: str) -> None:
    """Log the access. TEST twice for one version raises ``PartitionSpent`` and the refusal is logged."""
    try:
        with conn.transaction():
            conn.execute(
                "INSERT INTO galadriel.partition_access_log (strategy_id, version, partition, purpose) "
                "VALUES (%s,%s,%s,%s)",
                (sid, version, partition, purpose),
            )
    except psycopg.errors.CheckViolation as exc:
        if "TEST_PARTITION_SPENT" not in str(exc):
            raise
        conn.execute(
            "INSERT INTO galadriel.partition_refusals (strategy_id, version, partition, purpose, reason) "
            "VALUES (%s,%s,%s,%s,%s)",
            (sid, version, partition, purpose, "TEST_PARTITION_SPENT"),
        )
        raise PartitionSpent(f"{sid} v{version}: TEST already opened") from exc
