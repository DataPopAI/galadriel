"""Apply numbered SQL migrations (BUILD_PLAN 2.1).

    uv run python tools/migrate.py status      # applied and pending
    uv run python tools/migrate.py apply       # apply every pending migration, in order

The database URL comes from --dsn, else $GALADRIEL_MIGRATE_DSN, else $SUPABASE_DSN. Migrations are
`migrations/NNNN_name.sql`, numbered contiguously from 0001. Each is applied in its own transaction
and recorded in `galadriel.schema_migrations` with its SHA-256. A file is never edited after it is
applied: if an applied file's checksum changes, or an applied migration disappears, nothing runs.
A session advisory lock stops two runs racing.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "migrations"
FILE_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")
LOCK_KEY = 0x6A1AD2  # pg_advisory_lock key for migration runs

LEDGER_DDL = """
CREATE SCHEMA IF NOT EXISTS galadriel;
CREATE TABLE IF NOT EXISTS galadriel.schema_migrations (
  version     int         PRIMARY KEY,
  name        text        NOT NULL,
  sha256      text        NOT NULL,
  applied_at  timestamptz NOT NULL DEFAULT now(),
  applied_by  text        NOT NULL DEFAULT current_user
);
"""


class MigrationError(RuntimeError):
    """The migration set or the database is not in a state migrations may run against."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path
    sql: str
    sha256: str


def discover(folder: Path = MIGRATIONS) -> list[Migration]:
    found: list[Migration] = []
    for p in sorted(folder.glob("*.sql")):
        m = FILE_RE.match(p.name)
        if not m:
            raise MigrationError(f"{p.name}: migration files are named NNNN_lower_snake.sql")
        sql = p.read_text(encoding="utf-8")
        found.append(Migration(int(m.group(1)), m.group(2), p, sql, hashlib.sha256(sql.encode()).hexdigest()))
    for i, mig in enumerate(found, start=1):
        if mig.version != i:
            raise MigrationError(f"{mig.path.name}: expected version {i:04d}; numbering must be contiguous from 0001")
    return found


def applied(conn: psycopg.Connection) -> dict[int, tuple[str, str]]:
    rows = conn.execute("SELECT version, name, sha256 FROM galadriel.schema_migrations ORDER BY version").fetchall()
    return {int(v): (str(n), str(s)) for v, n, s in rows}


def plan(found: list[Migration], done: dict[int, tuple[str, str]]) -> list[Migration]:
    """Pending migrations, after proving every applied one is unchanged."""
    by_version = {m.version: m for m in found}
    for version, (name, sha) in sorted(done.items()):
        mig = by_version.get(version)
        if mig is None:
            raise MigrationError(f"{version:04d}_{name}: applied to the database but missing from migrations/")
        if mig.sha256 != sha:
            raise MigrationError(
                f"{mig.path.name}: edited after it was applied (checksum differs); add a new migration"
            )
    return [m for m in found if m.version not in done]


def run(dsn: str, *, apply_pending: bool, folder: Path = MIGRATIONS, out: list[str] | None = None) -> list[Migration]:
    """Check the migration set against the database; apply pending ones if asked. Returns the pending list."""
    log = out if out is not None else []
    found = discover(folder)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
        try:
            conn.execute(LEDGER_DDL)
            pending = plan(found, applied(conn))
            for mig in pending:
                if not apply_pending:
                    log.append(f"pending  {mig.path.name}")
                    continue
                with conn.transaction():
                    conn.execute(mig.sql)  # trusted file from migrations/
                    conn.execute(
                        "INSERT INTO galadriel.schema_migrations (version, name, sha256) VALUES (%s, %s, %s)",
                        (mig.version, mig.name, mig.sha256),
                    )
                log.append(f"applied  {mig.path.name}")
            if not pending:
                log.append(f"up to date ({len(found)} migrations)")
            return pending
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["status", "apply"])
    ap.add_argument("--dsn", help="Postgres URL (default: $GALADRIEL_MIGRATE_DSN or $SUPABASE_DSN)")
    args = ap.parse_args(argv)
    dsn = args.dsn or os.environ.get("GALADRIEL_MIGRATE_DSN") or os.environ.get("SUPABASE_DSN")
    if not dsn:
        print("migrate: no database URL (--dsn, GALADRIEL_MIGRATE_DSN or SUPABASE_DSN)", file=sys.stderr)
        return 2
    lines: list[str] = []
    try:
        run(dsn, apply_pending=args.command == "apply", out=lines)
    except MigrationError as exc:
        print(f"migrate: refused: {exc}", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print("\n".join(lines))
        print(f"migrate: failed: {type(exc).__name__}: {exc}".rstrip(), file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
