"""Indicators archive against a migrated database — acceptance tests 18–25 and the START context."""

from __future__ import annotations

import datetime as dt
import json
import os
import random
from collections.abc import Iterator

import psycopg
import pytest

from engine.plumbing import ind_archive as ia
from shared.config import startup
from tests.db.test_migrations import _wipe
from tools import ind_backfill, migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
OPEN = dt.time(9, 15)
CLOSE = dt.time(15, 40)


@pytest.fixture
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        yield conn


def seed_candles(conn: psycopg.Connection, days: list[dt.date], seed: int = 1) -> None:
    rng = random.Random(seed)
    px = 26000.0
    rows = []
    for d in days:
        for m in range(385):
            t = dt.datetime.combine(d, OPEN, IST) + dt.timedelta(minutes=m)
            o = px
            px += rng.gauss(0, 3)
            h, lo = max(o, px) + rng.random() * 2, min(o, px) - rng.random() * 2
            rows.append(("NSE:NIFTY26DECFUT", t, "FUT", d, "NORMAL", o, h, lo, px, rng.randint(50, 300) * 65, None,
                         65, "HISTORY_API", 1))  # fmt: skip
    conn.cursor().executemany(
        "INSERT INTO galadriel.candles_1m (symbol, ts, instrument, session_date, session_type, open, high, low, "
        "close, volume, oi, lot_size, source, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        rows,
    )


def weekdays(start: dt.date, n: int, skip: tuple[dt.date, ...] = ()) -> list[dt.date]:
    out: list[dt.date] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5 and d not in skip:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def count(conn: psycopg.Connection, sql: str) -> int:
    r = conn.execute(sql).fetchone()
    return int(r[0]) if r else 0


def test_21_backfill_runs_once_and_refusals_are_logged(db: psycopg.Connection) -> None:
    today = dt.date(2026, 12, 2)
    assert "refused" in ind_backfill.backfill(db, today)  # empty candles never complete the backfill
    assert ia.read_watermark(db)[1] is False
    days = weekdays(dt.date(2026, 11, 2), 22)
    seed_candles(db, days)
    out = ind_backfill.backfill(db, today)
    assert out["written"] == 22
    report = out["bucket_size_report"]
    assert isinstance(report, dict)
    assert report["sessions"] == 22
    wm, done, _ = ia.read_watermark(db)
    assert (wm, done) == (days[-1], True)
    assert "refused" in ind_backfill.backfill(db, today)  # second attempt refused...
    assert count(db, "SELECT count(*) FROM galadriel.backfill_runs WHERE note LIKE 'refused%'") == 1  # ...and logged
    assert count(db, "SELECT count(*) FROM galadriel.assumptions WHERE id = 'IND_PROFILE_TICK'") == 1  # reported once
    assert count(db, "SELECT count(*) FROM galadriel.naked_pocs") >= 1
    assert count(db, "SELECT count(*) FROM galadriel.session_close_analysis") == 22


def test_19_20_25_rows_are_immutable_and_overrides_logged(db: psycopg.Connection) -> None:
    cfg = startup()
    d = dt.date(2026, 11, 3)
    seed_candles(db, [d])
    sym, lot, st, bars = ia.candle_bars(db, d)
    row = ia.row_from_candles(cfg, d, st, sym, bars, [], None, lot, OPEN)
    assert row is not None
    assert row.tier == "CANDLE"
    assert row.profile.source == "CANDLE_TYPICAL"
    assert ia.write_row(db, cfg, row) is True
    before = db.execute("SELECT input_hash, computed_at FROM galadriel.session_indicators").fetchall()
    assert ia.write_row(db, cfg, row) is False  # idempotent re-run: nothing written
    assert db.execute("SELECT input_hash, computed_at FROM galadriel.session_indicators").fetchall() == before
    with pytest.raises(ValueError, match="reason"):
        ia.write_row(db, cfg, row, force=True)
    assert ia.write_row(db, cfg, row, force=True, reason="test override") is True
    assert count(db, "SELECT count(*) FROM galadriel.ind_overwrite_log") == 1
    ia.set_watermark(db, cfg, d)
    ia.set_watermark(db, cfg, d - dt.timedelta(days=5))  # never moves backwards
    assert ia.read_watermark(db)[0] == d
    b = db.execute("SELECT sum(buy_vol + sell_vol), sum(uncl_vol) FROM galadriel.profile_buckets").fetchone()
    assert b is not None
    assert b[0] == 0  # a candle row stores no buy/sell split, ever
    assert b[1] == pytest.approx(sum(x[5] for x in bars), abs=len(bars))


def test_22_gap_repair_is_surgical_and_a_holiday_is_not_a_gap(db: psycopg.Connection) -> None:
    holiday = dt.date(2026, 11, 25)
    days = weekdays(dt.date(2026, 11, 23), 4, skip=(holiday,))  # 23, 24, 26, 27
    seed_candles(db, days)
    cfg = startup()
    for d in days[:2]:
        sym, lot, st, bars = ia.candle_bars(db, d)
        row = ia.row_from_candles(cfg, d, st, sym, bars, [], None, lot, OPEN)
        assert row is not None
        ia.write_row(db, cfg, row)
    ia.set_watermark(db, cfg, days[0])  # watermark three weekdays behind the 27th, one of them a holiday
    assert ia.pending_sessions(db, days[0], dt.date(2026, 11, 27)) == [dt.date(2026, 11, 26), dt.date(2026, 11, 27)]


def test_24_version_guard_reports_mismatched_rows(db: psycopg.Connection) -> None:
    cfg = startup()
    d = dt.date(2026, 11, 3)
    seed_candles(db, [d])
    sym, lot, st, bars = ia.candle_bars(db, d)
    row = ia.row_from_candles(cfg, d, st, sym, bars, [], None, lot, OPEN)
    assert row is not None
    ia.write_row(db, cfg, row)
    assert ia.calc_version_mismatch(db, cfg) == 0
    db.execute("UPDATE galadriel.session_indicators SET calc_version = calc_version + 1")
    assert ia.calc_version_mismatch(db, cfg) == 1


def test_prior_context_naked_pocs_and_digest(db: psycopg.Connection) -> None:
    days = weekdays(dt.date(2026, 11, 23), 5)  # Mon 23 .. Fri 27
    seed_candles(db, days, seed=4)
    assert "written" in ind_backfill.backfill(db, dt.date(2026, 11, 30))
    cfg = startup()
    ctx = ia.load_prior(db, cfg, dt.date(2026, 11, 30), 385)
    assert ctx.session_date == days[-1]
    assert None not in (ctx.poc, ctx.vah, ctx.val, ctx.vwap, ctx.high, ctx.low, ctx.close)
    assert ctx.weekly is None  # Monday 30th: no prior session in its ISO week
    wed = ia.load_prior(db, cfg, dt.date(2026, 11, 26), 385)
    assert wed.weekly is not None  # Mon + Tue of the same week merged
    assert len(ctx.returns_1m) > 0
    assert len(ctx.trailing_full_vols) == 5
    dig = ia.morning_digest_inputs(db, dt.date(2026, 11, 30))
    assert dig is not None
    assert dig["usage"] == "ANALYSIS_ONLY"
    assert dig["prior_session"] == days[-1].isoformat()
    assert dig["close_delta_pctile"] is None  # candle sessions carry no aggressor side
    json.dumps(dig)
    m = {x["feature"]: x["status"] for x in ia.maturity_register(db, dt.date(2026, 11, 30))}
    assert m["previous_session_levels"] == "READY"
    assert m["naked_pocs"] == "IMMATURE"


def test_18_daily_job_writes_today_with_zero_history_requests(db: psycopg.Connection) -> None:
    from engine.ind.desk import IndicatorsDesk
    from engine.ob.desk import OrderbookDesk
    from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate
    from tools.ob_archive import indicators_daily

    days = weekdays(dt.date(2026, 11, 23), 5)
    seed_candles(db, days, seed=2)
    assert "written" in ind_backfill.backfill(db, dt.date(2026, 12, 1))
    cfg = startup()
    today = dt.date(2026, 12, 1)
    ob = OrderbookDesk(cfg, "NSE:NIFTY26DECFUT", 0.1, 65, today, OPEN, CLOSE)
    ind = IndicatorsDesk(cfg, ob.ticker, 0.1, today, OPEN, CLOSE, prior=ia.load_prior(db, cfg, today, 385))
    ind.attach(ob)
    s = 1_000_000_000
    t0 = int(dt.datetime.combine(today, OPEN, IST).timestamp()) * s
    lv = (LevelUpdate("BID", 0, 2606600, 6500, 10), LevelUpdate("ASK", 0, 2606700, 6500, 10))
    ob.on_depth(DepthUpdate(ob.ticker, True, 1, t0, None, None, lv), t0)
    vol, rng = 1_000_000, random.Random(3)
    for i in range(0, 600):
        t = t0 + i * s
        vol += 65 * rng.randint(1, 4)
        px = 26067.0 + rng.randint(-150, 150) * 0.1
        ob.on_quote({"symbol": ob.ticker, "ltp": px, "vol_traded_today": vol, "last_traded_time": t // s}, t, t)
    ob.publish_snapshot(t0 + 700 * s)
    req = count(db, "SELECT count(*) FROM galadriel.history_request_log")
    report = {"indicators": {"atp_drift_max": None}}
    out = indicators_daily(db, cfg, today, "NORMAL", report, ob, ind, 65, OPEN, CLOSE, 385)
    assert out["session_row"] == "written"
    assert out["live_bars"] == len(ob.fp.bars)
    assert out["gap_repaired"] == []
    assert count(db, "SELECT count(*) FROM galadriel.history_request_log") == req  # zero Fyers requests
    r = db.execute(
        "SELECT tier, profile_source FROM galadriel.session_indicators WHERE session_date = %s", (today,)
    ).fetchone()
    assert r == ("TICK", "FOOTPRINT")
    assert ia.read_watermark(db)[0] == today
    snap = db.execute("SELECT count(*), max(computed_at) FROM galadriel.session_indicators").fetchone()
    again = indicators_daily(db, cfg, today, "NORMAL", report, ob, ind, 65, OPEN, CLOSE, 385)
    assert again["session_row"] == "exists"  # a second run writes nothing
    assert db.execute("SELECT count(*), max(computed_at) FROM galadriel.session_indicators").fetchone() == snap
