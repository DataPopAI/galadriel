"""The stock charts' continuous VWAP (engine/plumbing/swing_view.add_vwap, owner 2026-12-28) on a migrated database."""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Iterator

import psycopg
import pytest

from engine.plumbing.clock import IST
from engine.plumbing.swing_view import chart
from tests.db.test_migrations import _wipe
from tools import migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]
DAYS = (dt.date(2026, 12, 23), dt.date(2026, 12, 24), dt.date(2026, 12, 28))


@pytest.fixture(scope="module")
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        rows = []
        for di, d in enumerate(DAYS):
            for k in range(375):
                t = dt.datetime.combine(d, dt.time(9, 15), IST) + dt.timedelta(minutes=k)
                p = 1000 + di * 20 + k * 0.05
                rows.append(("X", "EQ", "1m", t, "NSE:X-EQ", p, p + 1, p - 1, p + 0.5, 100 + k % 7))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO galadriel.swing_candles (underlying, kind, tf, ts, symbol, open, high, low, close, volume)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                rows,
            )
        yield conn


def test_intraday_vwap_is_the_session_vwap_reset_at_each_open(db: psycopg.Connection) -> None:
    """2026-12-30: matches Fyers — accumulated from 09:15, reset every day (not the rolling 375-minute VWAP)."""
    now = dt.datetime(2026, 12, 28, 18, 0, tzinfo=IST)
    body = chart(db, "X", "15m", None, now=now)
    bars = body["bars"]
    assert all(b["vwap"] is not None for b in bars)
    first = next(b for b in bars if b["t"].startswith("2026-12-28"))
    # the first bar of the day: only that bar's own minutes, nothing from 24 Dec
    m = db.execute("SELECT sum((high + low + close) / 3 * volume) / sum(volume) FROM galadriel.swing_candles "
                   "WHERE underlying = 'X' AND tf = '1m' AND ts >= %s AND ts < %s",
                   (dt.datetime(2026, 12, 28, 9, 15, tzinfo=IST), dt.datetime(2026, 12, 28, 9, 30, tzinfo=IST))
                   ).fetchone()  # fmt: skip
    assert first["vwap"] == round(float(m[0]), 2)
    day = db.execute("SELECT sum((high + low + close) / 3 * volume) / sum(volume) FROM galadriel.swing_candles "
                     "WHERE underlying = 'X' AND tf = '1m' AND ts::date = '2026-12-28'").fetchone()  # fmt: skip
    assert bars[-1]["vwap"] == round(float(day[0]), 2)


def test_daily_vwap_is_each_sessions_vwap(db: psycopg.Connection) -> None:
    now = dt.datetime(2026, 12, 28, 18, 0, tzinfo=IST)
    db.execute(
        "INSERT INTO galadriel.swing_candles (underlying, kind, tf, ts, symbol, open, high, low, close, volume) "
        "SELECT 'X', 'EQ', '1d', (d::timestamp AT TIME ZONE 'Asia/Kolkata'), 'NSE:X-EQ', 1000, 1030, 990, 1020, 1 "
        "FROM unnest(%s::date[]) AS d ON CONFLICT DO NOTHING",
        (list(DAYS),),
    )
    body = chart(db, "X", "1d", None, now=now)
    got = {b["t"][:10]: b["vwap"] for b in body["bars"]}
    assert set(got) == {d.isoformat() for d in DAYS}
    v = db.execute("SELECT sum((high + low + close) / 3 * volume) / sum(volume) FROM galadriel.swing_candles "
                   "WHERE underlying = 'X' AND tf = '1m' AND ts::date = '2026-12-24'").fetchone()  # fmt: skip
    assert got["2026-12-24"] == round(float(v[0]), 2)


def test_index_candles_take_the_future_volume(db: psycopg.Connection) -> None:
    """NIFTYFUT (owner 2027-01-01): the index's stored candles get its future's volume, so its VWAP draws."""
    from tools.swing_archive import index_volume

    t = dt.datetime.combine(DAYS[0], dt.time(9, 15), IST)
    rows = [("NIFTYFUT", "EQ", "1m", t + dt.timedelta(minutes=k), "NSE:NIFTY50-INDEX", 26000, 26010, 25990, 26005, 0)
            for k in range(3)] + [("NIFTYFUT", "FUT", "1m", t + dt.timedelta(minutes=k), "NSE:NIFTY27JANFUT", 26100,
                                   26110, 26090, 26105, 5000 + k) for k in range(2)]  # fmt: skip
    with db.cursor() as cur:
        cur.executemany(
            "INSERT INTO galadriel.swing_candles (underlying, kind, tf, ts, symbol, open, high, low, close, volume)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            rows,
        )
    assert index_volume(db, "NIFTYFUT") == 2
    assert index_volume(db, "NIFTYFUT") == 0  # idempotent
    body = chart(db, "NIFTYFUT", "5m", None, now=dt.datetime.combine(DAYS[0], dt.time(15, 40), IST))
    assert body["bars"][0]["vwap"] is not None
