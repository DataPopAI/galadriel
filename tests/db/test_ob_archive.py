"""Orderbook archive writer and the §6.10 prior-session loader, against a migrated database."""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Iterator

import psycopg
import pytest

from engine.ob.desk import OrderbookDesk
from engine.plumbing.ob_archive import load_prior_samples, session_type_for, write_session
from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate
from shared.config import startup
from tests.db.test_migrations import _wipe
from tools import migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
S = 1_000_000_000


@pytest.fixture(scope="module")
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        yield conn


def _session(day: dt.date) -> OrderbookDesk:
    d = OrderbookDesk(startup(), "NSE:NIFTY26DECFUT", 0.1, 65, day, dt.time(9, 15), dt.time(15, 40))
    t0 = int(dt.datetime.combine(day, dt.time(9, 30), IST).timestamp()) * S
    lv = (LevelUpdate("BID", 0, 2606600, 6500, 10), LevelUpdate("ASK", 0, 2606700, 6500, 10))
    d.on_depth(DepthUpdate(d.ticker, True, 1, t0, None, None, lv), t0)
    vol = 1_000_000
    d.on_quote({"symbol": d.ticker, "ltp": 26067.0, "vol_traded_today": vol, "last_traded_time": t0 // S}, t0, t0)
    for i in range(1, 200):
        t = t0 + i * S
        vol += 650
        ask = (LevelUpdate("ASK", 0, None, 6500 + i, None),)
        d.on_depth(DepthUpdate(d.ticker, False, 1 + i, t, None, None, ask), t)
        px = 26067.0 if i % 3 else 26066.0
        d.on_quote({"symbol": d.ticker, "ltp": px, "vol_traded_today": vol, "last_traded_time": t // S}, t, t)
    d.publish_snapshot(t0 + 300 * S)  # closes the last bar
    return d


def test_write_is_idempotent_and_feeds_the_next_sessions_prior(db: psycopg.Connection) -> None:
    day = dt.date(2026, 12, 2)
    desk = _session(day)
    counts = write_session(db, desk, "NORMAL")
    assert counts["footprint_1m"] > 0
    n_fp = db.execute("SELECT count(*) FROM galadriel.footprint_1m").fetchone()
    write_session(db, desk, "NORMAL")  # a second run writes nothing new
    assert db.execute("SELECT count(*) FROM galadriel.footprint_1m").fetchone() == n_fp
    row = db.execute(
        "SELECT sum(buy_vol + sell_vol + unclassified_vol) FROM galadriel.footprint_1m WHERE session_date = %s", (day,)
    ).fetchone()
    assert row is not None
    assert row[0] == desk.fp.session_vol  # every print is in the grid, classified or not
    prior_day, prior = load_prior_samples(db, dt.date(2026, 12, 3), "NORMAL", ["NORMAL", "EXPIRY"])
    assert prior_day == day
    assert len(prior["fp_cell_vol"]) == len(desk.fp.dist_cell_vol.today)  # type: ignore[union-attr]
    assert load_prior_samples(db, day, "NORMAL", ["NORMAL", "EXPIRY"]) == (None, {})  # nothing before day one
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("DELETE FROM galadriel.ob_session_samples")  # append-only


def test_session_type_from_the_expiry_calendar() -> None:
    assert session_type_for(dt.date(2026, 12, 8), [dt.date(2026, 12, 8)]) == "EXPIRY"
    assert session_type_for(dt.date(2026, 12, 2), [dt.date(2026, 12, 8)]) == "NORMAL"
