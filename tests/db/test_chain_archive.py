"""Option-chain archive, daily IV history and S/R battle archive (engine/plumbing/chain_archive.py) against a migrated
database: every recorded poll stored once, a re-run adds nothing, the 15:29 chain gives one IV row."""

from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from engine.plumbing import chain_archive as ca
from engine.plumbing.recorder import Recorder
from tests.db.test_migrations import _wipe
from tools import migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAY = "2026-12-17"


@pytest.fixture(scope="module")
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        yield conn


def _at(h: int, m: int, s: int = 0) -> int:
    return int(dt.datetime(2026, 12, 17, h, m, s, tzinfo=IST).timestamp() * 1e9)


def _resp(shift: float) -> dict[str, Any]:
    legs = []
    for k in range(25800, 26050, 50):
        c = max(1.0, 25930 + shift - k) + 60.0
        p = max(1.0, k - 25930 - shift) + 60.0
        for kind, ltp in (("CE", c), ("PE", p)):
            legs.append({"symbol": f"NSE:NIFTY26D22{k}{kind}", "option_type": kind, "strike_price": k, "ltp": ltp,
                         "bid": ltp - 0.5, "ask": ltp + 0.5, "oi": 100000, "oich": 500, "prev_oi": 99500,
                         "volume": 5000, "greeks": {"iv": 12.0, "delta": 0.5, "gamma": 0.001, "theta": -9.0,
                                                    "vega": 12.0}})  # fmt: skip
    return {"s": "ok", "data": {"expiryData": [{"date": "22-12-2026", "expiry": "1797000000"}],
                                "optionsChain": [{"symbol": "NSE:NIFTY50-INDEX", "option_type": "", "strike_price": -1,
                                                  "ltp": 25930.0 + shift, "fp": 25950.0 + shift}, *legs],
                                "callOi": 300000, "putOi": 300000}}  # fmt: skip


def _recording(tmp: Path) -> Path:
    rec = Recorder(tmp, DAY)
    rec.meta("data", _at(8, 50), {"future": {"lot_size": 65}})
    for i, (h, m, s) in enumerate([(9, 15, 3), (9, 15, 6), (9, 15, 9), (15, 28, 57), (15, 29, 30)]):
        rec.json("chain", _at(h, m, s), 0, {"expiry_epoch": None, "role": "primary", "resp": _resp(i)})
    rec.json("chain", _at(9, 15, 12), 0, {"expiry_epoch": "1797000000", "role": "secondary", "resp": _resp(0)})
    rec.flush()
    rec.close()
    return tmp / DAY


def test_every_poll_stored_once_and_iv_history_written(db: psycopg.Connection, tmp_path: Path) -> None:
    day_dir = _recording(tmp_path)
    out = ca.reconcile(db, day_dir, 65)
    assert out["polls"] == 6  # five trade-expiry polls and one secondary: none thinned
    assert db.execute("SELECT count(*), count(DISTINCT snapshot_ts) FROM galadriel.option_chain_snapshots").fetchone() \
        == (60, 6)  # fmt: skip
    row = db.execute("SELECT ltp, iv, delta, oi, oi_change, fp, spot, basis, lot_size FROM "
                     "galadriel.option_chain_snapshots WHERE strike = 25900 AND option_type = 'CE' "
                     "ORDER BY snapshot_ts LIMIT 1").fetchone()  # fmt: skip
    assert row is not None
    assert float(row[0]) == 90.0 and float(row[1]) == 0.12 and int(row[3]) == 100000  # noqa: PT018
    assert float(row[7]) == 20.0 and row[8] == 65  # noqa: PT018
    again = ca.reconcile(db, day_dir, 65)  # a second run adds nothing
    assert again["polls"] == 0
    assert db.execute("SELECT count(*) FROM galadriel.option_chain_snapshots").fetchone() == (60,)
    db.execute("INSERT INTO galadriel.risk_free_rate_daily (trade_date, rate, method, window_n, calc_version) "
               "VALUES ('2026-12-11', 0.055, 'TEST', 1, 1) ON CONFLICT DO NOTHING")  # fmt: skip
    msg = ca.write_iv(db, day_dir, dt.time(15, 29), 15)
    assert "rate carried from 2026-12-11" in msg
    atm = db.execute("SELECT atm_strike, source, snapshot_ts, atm_iv, dte_days FROM galadriel.iv_history_atm "
                     "WHERE trade_date = '2026-12-17'").fetchone()  # fmt: skip
    assert atm is not None
    assert atm[1] == "PARITY_FWD_CHAIN"
    assert atm[2] == dt.datetime(2026, 12, 17, 15, 29, 30, tzinfo=IST)  # the latest poll at or before 15:29:59
    assert float(atm[3]) > 0 and atm[4] == 5  # noqa: PT018
    n = db.execute("SELECT count(*) FROM galadriel.iv_history_strikes WHERE trade_date = '2026-12-17'").fetchone()
    assert n is not None and n[0] == 10  # ATM −4 … ATM +0 in this 5-strike chain, CE and PE  # noqa: PT018
    ca.write_iv(db, day_dir, dt.time(15, 29), 15)  # re-run: one row per day, updated in place
    assert db.execute("SELECT count(*) FROM galadriel.iv_history_atm WHERE trade_date = '2026-12-17'").fetchone() \
        == (1,)  # fmt: skip


def test_battle_file_is_upserted(db: psycopg.Connection, tmp_path: Path) -> None:
    body: dict[str, Any] = {"day": DAY}
    body["records"] = {
        "S-1@600": {
            "level_id": "S-1",
            "t": "2026-12-17T10:00:00+05:30",
            "level": 25900,
            "verdict": {"side": "BUYERS"},
            "buyer": 60,
            "seller": 10,
            "D": 50,
            "coverage": 0.8,
            "decided_live": True,
            "groups": {},
            "decision": {},
        }
    }
    body["signals"] = {"A:S-1:600": {"family": "A_SUPPORT_REJECTION_BUY", "direction": "BUY", "level_id": "S-1",
                                      "t": "2026-12-17T10:00:00+05:30", "entry": 25910, "invalidation": 25890,
                                      "target": 25960, "rr": 2.5, "score": 70, "state": "BUY_CONFIRMED",
                                      "history": []}}  # fmt: skip
    p = tmp_path / "sr_battle.json"
    p.write_text(json.dumps(body))
    assert ca.sync_battle(db, p) == (1, 1)
    body["signals"]["A:S-1:600"].update(state="SETUP_EXPIRED", result="TARGET_REACHED", r_multiple=2.5)
    p.write_text(json.dumps(body))
    ca.sync_battle(db, p)
    assert db.execute("SELECT state, result, r_multiple FROM galadriel.sr_battle_signals").fetchone() == (
        "SETUP_EXPIRED",
        "TARGET_REACHED",
        2.5,
    )


def test_past_signals_for_the_chart(db: psycopg.Connection, tmp_path: Path) -> None:
    """Owner 2026-12-18 11:40: earlier sessions' signals stay on the chart with entry, stop, exit and exit warning."""
    from engine.plumbing.live_view import _battle_past

    hist = [
        {"t": "2026-12-17T10:05:00+05:30", "state": "BUY_CONFIRMED", "price": 25910, "why": "x"},
        {"t": "2026-12-17T10:20:00+05:30", "state": "EXIT_WARNING", "price": 25930, "why": "momentum flipped"},
        {"t": "2026-12-17T10:20:00+05:30", "state": "SIGNAL_CLOSED", "price": 25930, "why": "EXIT_WARNING"},
    ]
    body = {"day": DAY, "records": {}, "signals": {"I:S-2:605": {
        "family": "I_FAST_BREAKOUT_BUY", "direction": "BUY", "level_id": "S-2", "t": "2026-12-17T10:05:00+05:30",
        "entry": 25910, "invalidation": 25890, "target": 25960, "rr": 2.5, "score": 70, "state": "SIGNAL_CLOSED",
        "result": "EXIT_WARNING", "r_multiple": 1.0, "history": hist}}}  # fmt: skip
    p = tmp_path / "sr_battle2.json"
    p.write_text(json.dumps(body))
    ca.sync_battle(db, p)
    past = {s["id"]: s for s in _battle_past(db, dt.date(2026, 12, 18))}
    s = past["I:S-2:605"]
    assert (s["entry"], s["invalidation"], s["result"]) == (25910.0, 25890.0, "EXIT_WARNING")
    assert s["exit"]["price"] == 25930
    assert s["warning"]["t"][11:16] == "10:20"
    assert s["past"] is True
    assert "I:S-2:605" not in {x["id"] for x in _battle_past(db, dt.date(2026, 12, 17))}  # only earlier sessions
