"""Traps on the stock's 15-minute chart from the stored and live footprints (swing_view.add_traps, owner 2026-12-30)."""

from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from engine.plumbing.clock import IST
from engine.plumbing.swing_view import add_traps, aggregate
from tests.db.test_migrations import _wipe
from tools import migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]
DAY = dt.date(2026, 12, 29)


def _minutes() -> list[tuple[dt.datetime, float, float, float, float, float]]:
    """Six 15-minute bars of 1-minute candles; bar 2 (09:45) runs 100 → 102 and closes back at 100.4."""
    out = []
    for k in range(90):
        t = dt.datetime.combine(DAY, dt.time(9, 15), IST) + dt.timedelta(minutes=k)
        bar, i = divmod(k, 15)
        rise = 2.0 * i / 7 if i < 8 else 2.0 - (i - 7) * 0.23
        p = 100 + (rise if bar == 2 else (i % 5) * 0.4)
        out.append((t, p, p + 0.1, p - 0.1, p, 1000.0))
    return out


def _cells(t: dt.datetime, p: float) -> list[list[float]]:
    bar = int((t - dt.datetime.combine(DAY, dt.time(9, 15), IST)).total_seconds() // 900)
    if bar == 2 and p >= 101.5:
        return [[round(p, 2), 10, 400, 0]]  # offers lifted at the top
    return [[round(p, 2), 100, 100, 0]]


@pytest.fixture(scope="module")
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        yield conn


def test_stored_footprint_marks_a_buyer_trap(db: psycopg.Connection) -> None:
    mins = _minutes()
    with db.cursor() as cur:
        cur.executemany(
            "INSERT INTO galadriel.swing_flow_1m (underlying, ts, session_date, symbol, volume, buy_vol, sell_vol, "
            "uncl_vol, delta, cvd, cells) VALUES ('X', %s, %s, 'NSE:X26JANFUT', 0, 0, 0, 0, 0, 0, %s)",
            [(t, DAY, json.dumps(_cells(t, p))) for t, p, *_ in mins],
        )
    bars = aggregate(mins, "15m")
    n = add_traps(db, Path("/nonexistent"), "X", bars, dt.datetime(2026, 12, 29, 18, 0, tzinfo=IST))
    assert n == 1
    assert bars[2]["trap"]["kind"] == "BUYER"
    assert bars[2]["trap"]["confirmed"] is True


def test_live_footprint_file_is_used_for_today(db: psycopg.Connection, tmp_path: Path) -> None:
    db.execute("DELETE FROM galadriel.swing_flow_1m WHERE underlying = 'X'")
    mins = _minutes()
    (tmp_path / "swing").mkdir()
    with (tmp_path / "swing" / f"flow_cells_{DAY.isoformat()}.jsonl").open("w") as fh:
        for t, p, *_ in mins:
            fh.write(json.dumps({"n": "X", "m": int(t.timestamp()), "c": _cells(t, p)}) + "\n")
            fh.write(json.dumps({"n": "OTHER", "m": int(t.timestamp()), "c": [[1.0, 9e9, 0, 0]]}) + "\n")
    bars = aggregate(mins, "15m")
    n = add_traps(db, tmp_path, "X", bars, dt.datetime(2026, 12, 29, 10, 46, tzinfo=IST))  # bar 6 still forming
    assert n == 1
    assert bars[2]["trap"]["kind"] == "BUYER"


def test_trap_at_a_level_boxes_the_letter_for_the_day(db: psycopg.Connection, tmp_path: Path) -> None:
    from engine.plumbing import swing_view as sv

    mins = _minutes()
    db.execute("DELETE FROM galadriel.swing_flow_1m WHERE underlying = 'X'")
    with db.cursor() as cur:
        cur.executemany(
            "INSERT INTO galadriel.swing_flow_1m (underlying, ts, session_date, symbol, volume, buy_vol, sell_vol, "
            "uncl_vol, delta, cvd, cells) VALUES ('X', %s, %s, 'NSE:X26JANFUT', 0, 0, 0, 0, 0, 0, %s)",
            [(t, DAY, json.dumps(_cells(t, p))) for t, p, *_ in mins],
        )
    candles = [[int(t.timestamp()), o, h, lo, c, v] for t, o, h, lo, c, v in mins]
    sv._levels_cache["X"] = (sv.time.time() + 3600, {"atr": 1.0, "levels": [
        {"price": 102.0, "low": 101.9, "high": 102.2, "role": "RESISTANCE", "label": "R1"},
        {"price": 98.0, "low": 97.9, "high": 98.1, "role": "SUPPORT", "label": "S1"}]})  # fmt: skip
    (tmp_path / "swing").mkdir()
    sv._trap_marks.update(day=None, stocks={}, done=None)
    sv._cache.pop("NSE:X-EQ", None)
    calls: list[str] = []

    def fetch(sym: str, _d: dt.date) -> dict[str, object]:
        calls.append(sym)
        return {"candles": candles}

    now = dt.datetime(2026, 12, 29, 10, 47, tzinfo=IST)
    real_sleep = sv.time.sleep
    sv.time.sleep = lambda _s: None  # type: ignore[assignment]
    try:
        sv.trap_marks_scan(db, tmp_path, ["X"], fetch, now)
        sv.trap_marks_scan(db, tmp_path, ["X"], fetch, now)  # the same bar: not scanned twice
    finally:
        sv.time.sleep = real_sleep  # type: ignore[assignment]
    assert calls == ["NSE:X-EQ"]  # one history request: the chart's own today minutes
    saved = json.loads((tmp_path / "swing" / "trap_marks.json").read_text())
    m = saved["stocks"]["X"]
    assert len(m) == 1
    assert m[0]["kind"] == "BUYER"
    assert m[0]["letter"] == "R"
    assert m[0]["level"] == 102.0
    assert saved["v"] == sv.TRAP_MARKS_VERSION
    sv._levels_cache.pop("X", None)
