"""Phase 11: Trading Journal and Risk & Settings data, owner actions (UI_SPEC §3, §6; migration 0018)."""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from engine.exe import journal as j
from engine.plumbing.wal import Wal, WalWriter
from gateway import pages as pg
from shared.config import startup
from tests.db.test_migrations import _wipe
from tools import migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


@pytest.fixture
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        yield conn


def _trade(tmp: Path, tid: str, mode: str, net: float) -> None:
    assert DSN
    wal = Wal(tmp, tid)
    jr = j.Journal(wal, "cfg")
    t0 = dt.datetime(2026, 12, 3, 10, 5, tzinfo=IST)
    jr.decision({"decision_id": f"D{tid}", "ts": t0, "session_date": t0.date(), "action": "ENTER", "scores": {},
                 "switch_position": mode, "effective_mode": mode})  # fmt: skip
    jr.entry({"trade_id": tid, "mode": mode, "fill_model": "PAPER_V1" if mode == "PAPER" else None,
              "trade_group_id": f"G{tid}", "session_date": t0.date(), "session_type": "NORMAL", "strategy_id": "s1",
              "strategy_version": 1, "decision_id": f"D{tid}", "symbol": "S", "option_type": "CE", "strike": 25800,
              "expiry": dt.date(2026, 12, 9), "lots": 1, "lot_size": 65, "quantity": 65, "entry_ts": t0,
              "entry_price": 150.0, "risk_per_lot": 1000.0},
             {"entry_reason": "absorption", "scores_entry": {"ecs": 0.7}, "regime_entry": {}}, "Bought …")  # fmt: skip
    jr.exit(tid, mode, t0 + dt.timedelta(minutes=30), 1, 160.0, "PHS", {"net_pnl": net, "r_multiple": net / 1000.0},
            "Sold …")  # fmt: skip
    WalWriter(DSN).flush(wal.path)


def test_journal_cards_are_per_mode_never_summed(db: psycopg.Connection, tmp_path: Path) -> None:
    _trade(tmp_path, "P1", "PAPER", 500.0)
    _trade(tmp_path, "P2", "PAPER", -300.0)
    _trade(tmp_path, "L1", "LIVE", 200.0)
    out = pg.journal(db, {})
    assert {t["trade_id"] for t in out["trades"]} == {"P1", "P2", "L1"}
    assert out["summary"]["PAPER"]["trades"] == 2
    assert out["summary"]["PAPER"]["net_pnl"] == pytest.approx(200.0)
    assert out["summary"]["PAPER"]["max_drawdown"] == pytest.approx(300.0)
    assert out["summary"]["LIVE"]["net_pnl"] == pytest.approx(200.0)
    p1 = next(t for t in out["trades"] if t["trade_id"] == "P1")
    assert [e["event"] for e in p1["events"]] == ["ENTRY", "EXIT"]
    assert p1["switch_position"] == "PAPER"
    assert [t["trade_id"] for t in pg.journal(db, {"mode": "LIVE"})["trades"]] == ["L1"]
    assert [t["trade_id"] for t in pg.journal(db, {"outcome": "LOSS"})["trades"]] == ["P2"]
    # owner 2026-12-14 10:55: month and overall totals per mode, winners / losers, the stop at entry and if it moved
    tot = out["totals"]["PAPER"]
    assert tot["period"]["net_pnl"] == pytest.approx(200.0)
    assert (tot["period"]["wins"], tot["period"]["losses"]) == (1, 1)
    assert tot["overall"]["closed"] == 2
    assert tot["overall"]["since"] is not None
    assert out["totals"]["LIVE"]["overall"]["wins"] == 1
    assert "market_direction" in p1
    assert {"stop_initial", "stop_trailed", "stop_moves"} <= set(p1)


def test_owner_actions_validate_and_queue(db: psycopg.Connection) -> None:
    with pytest.raises(pg.OwnerActionError, match="confirm"):
        pg.owner_action(db, {"action": "CLEAR_KILL_SWITCH"})
    with pytest.raises(pg.OwnerActionError, match="PAPER only"):
        pg.owner_action(db, {"action": "ACK", "key": "LIVE_TRADING_ENABLED", "value": True, "confirm": True})
    with pytest.raises(pg.OwnerActionError, match="reason"):
        pg.owner_action(db, {"action": "CLEAR_HALT", "kind": "MAX_DRAWDOWN", "reason": "", "confirm": True})
    gid = pg.owner_action(db, {"action": "SET_GOAL", "month": "2026-12", "target_rupees": 60000, "label": "PS5",
                               "confirm": True})  # fmt: skip
    assert gid > 0
    assert pg.owner_action(db, {"action": "ACK", "key": "RISK_OVERRIDE_ACK", "value": True, "confirm": True}) > gid
    g = pg.goal_line(db, dt.date(2026, 12, 3))
    assert g is not None
    assert g["target"] == 60000
    with pytest.raises(psycopg.errors.CheckViolation, match="COMMAND_IMMUTABLE"):
        db.execute("UPDATE galadriel.engine_commands SET payload = '{}' WHERE id = %s", (gid,))


def test_risk_view_reports_the_owner_policy(db: psycopg.Connection) -> None:
    v = pg.risk_view(db, startup(), {"running": False})
    assert v["capital"]["paper"] == 50_000
    assert v["sizing"]["policy"] == "AFFORD"
    assert v["sizing"]["cash_reserve_pct"] == pytest.approx(0.10)
    assert v["limits"]["daily"] == pytest.approx(7_500.0)
    assert v["config"]["hash"]
    assert any(i["key"] == "PAPER_CAPITAL" for i in v["config"]["groups"]["risk"])
    assert pg.telegram_test(db, dt.datetime(2026, 12, 3, 12, 0, tzinfo=IST)) is not None
    assert pg.risk_view(db, startup(), None)["telegram"]["backlog"] == 1


def test_it_desk_reads_recorder_health(db: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from engine.plumbing.recorder import Recorder

    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    now = dt.datetime(2026, 12, 3, 11, 35, tzinfo=IST)
    rec = Recorder(tmp_path / "recordings", "2026-12-03")
    rec.json("health", int(now.timestamp() * 1e9) - 20 * 10**9, 0, {"tbt": {"connected": True}, "chain": {"sent": 9}})
    rec.close()
    out = pg.it_desk(db, now)
    assert out["recorder_health"]["tbt"]["connected"] is True
    assert out["recorder_health"]["age_sec"] == pytest.approx(20.0)
    assert out["live_view"] is None
