"""Gateway market-data health (owner 2026-12-04): a view that stopped updating is shown frozen and marked
DATA UPDATE FAILED, never swapped for yesterday's archive nor replayed as live; the IT desk gets the lag."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from engine.plumbing.clock import IST
from gateway.app import data_status, live_body

NOW = dt.datetime(2026, 12, 4, 11, 0, 0, tzinfo=IST)


def _view(ts: dt.datetime) -> dict[str, object]:
    return {"live": {"ts": ts.isoformat(timespec="seconds"), "data_ts": ts.isoformat(), "lag_sec": 1.0,
                     "status": "LIVE", "desks": {}}, "options": {"snapshot_ts": ts.isoformat(), "rows": []},
            "bars": []}  # fmt: skip


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    (tmp_path / "engine").mkdir()
    return tmp_path / "engine"


def test_no_live_view_in_market_hours_is_a_lag_error(state: Path) -> None:
    d = data_status(NOW)
    assert d["status"] == "STALLED"
    assert d["lagging"]
    assert d["failed"] == ["indicators", "memory", "options", "orderbook", "strategies"]
    after = data_status(NOW.replace(hour=16))
    assert after["status"] == "CLOSED"
    assert not after["lagging"]
    assert after["failed"] == []


def test_catching_up_view_is_served_frozen_and_marked(state: Path) -> None:
    (state / "live_view.json").write_text(json.dumps(_view(NOW - dt.timedelta(minutes=5))))
    desks = {d: {"ok": False, "age_sec": None, "reason": "catching up after a restart: data 300 s behind"}
             for d in ("orderbook", "indicators", "options", "strategies", "memory")}  # fmt: skip
    (state / "live_status.json").write_text(json.dumps({"ts": NOW.isoformat(timespec="seconds"), "status":
                                                        "CATCHING_UP", "phase": "OPEN", "desks": desks}))  # fmt: skip
    v, status = live_body(NOW)
    assert status == "CATCHING_UP"
    assert v is not None
    assert v["live"]["status"] == "CATCHING_UP"
    assert v["live"]["frozen_since"] == (NOW - dt.timedelta(minutes=5)).isoformat()
    assert v["options"]["stalled"] is True
    assert data_status(NOW)["lagging"]


def test_live_view_dead_in_session_is_stalled_not_yesterday(state: Path) -> None:
    (state / "live_view.json").write_text(json.dumps(_view(NOW - dt.timedelta(minutes=2))))
    v, status = live_body(NOW)
    assert status == "STALLED"
    assert v is not None
    assert v["options"]["stalled"]
    fresh = NOW - dt.timedelta(seconds=2)
    (state / "live_view.json").write_text(json.dumps(_view(fresh)))
    (state / "live_status.json").write_text(json.dumps({"ts": NOW.isoformat(timespec="seconds"), "status": "LIVE",
                                                        "phase": "OPEN", "desks": {}}))  # fmt: skip
    v, status = live_body(NOW)
    assert status == "LIVE"
    assert v is not None
    assert "stalled" not in v["options"]
