"""The dashboard's end-of-day view reads only what the archive holds."""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Iterator

import psycopg
import pytest

from gateway.eod import eod, latest_session
from shared.config import startup
from tests.db.test_ind_archive import seed_candles, weekdays
from tests.db.test_migrations import _wipe
from tools import ind_backfill, migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]


@pytest.fixture
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        yield conn


def test_empty_archive_says_so(db: psycopg.Connection) -> None:
    assert eod(db) == {"session": None, "reason": "no archived session yet"}


def test_latest_session_bars_and_indicators(db: psycopg.Connection) -> None:
    days = weekdays(dt.date(2026, 11, 23), 3)
    seed_candles(db, days, seed=4)
    ind_backfill.backfill(db, dt.date(2026, 12, 1))
    assert latest_session(db) == days[-1]
    out = eod(db)
    assert out["session"]["date"] == days[-1].isoformat()
    assert len(out["bars"]) == 385
    b = out["bars"][0]
    assert set(b) == {"t", "o", "h", "l", "c", "v", "delta", "uncl", "src", "cells"}
    assert b["delta"] is None  # candle-only history has no footprint: null, never 0
    assert out["indicators"] is not None
    assert out["indicators"]["vwap"] is not None
    assert [p["session_date"] for p in out["previous"]] == [d.isoformat() for d in reversed(days[:-1])]
    assert out["options"] == {"snapshot_ts": None, "rows": []}
    assert out["journal"] == []
    full = eod(db, None, startup())
    assert len(full["vwap_curve"]["values"]) == 385
    assert full["vwap_curve"]["tier"] == "CANDLE"
    assert full["vwap_curve"]["values"][-1] is not None
    assert full["levels"]  # POC/VAH/VAL/VWAP/high/low + previous-day levels, merged into zones
    z = full["levels"][0]
    assert z["role"] in ("SUPPORT", "RESISTANCE")
    assert z["sources"]
    assert "bubbles" not in full  # the chart's volume bubbles were removed (owner 2026-12-19)
    assert full["ladder"] == []
    older = eod(db, days[0])
    assert older["session"]["date"] == days[0].isoformat()
