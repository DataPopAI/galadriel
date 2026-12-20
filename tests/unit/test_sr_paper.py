"""Paper trading of the S/R battle signals (owner 2026-12-19 23:13): Risk Desk, PaperBroker, Supervisor, journal."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from tests.unit.test_agents import NOW, SYM, runtime, view


def _signal(state: str = "BUY_CONFIRMED", result: str | None = None) -> dict[str, Any]:
    return {"id": "C_BREAKOUT_RETEST_BUY:P25520:600", "family": "C_BREAKOUT_RETEST_BUY", "direction": "BUY",
            "level_id": "P25520", "t": (NOW - dt.timedelta(minutes=2)).isoformat(), "entry": 25530.0,
            "invalidation": 25515.0, "target": 25560.0, "score": 72.0, "state": state, "result": result,
            "option": {"type": "CE", "symbol": SYM, "strike": 25500, "expiry": "2026-12-08", "bid": 100.0,
                       "ask": 101.0, "buy_at": 101.0, "delta": 0.5, "est_at_stop": 93.5,
                       "est_at_target": 116.0}}  # fmt: skip


def _rt(tmp_path: Path) -> Any:
    rt = runtime(tmp_path)
    rt.s = replace(rt.s, paper_trading=False, sr_battle_paper=True)
    rt.orch.s = rt.s
    return rt


def test_a_new_signal_is_paper_traded_through_the_risk_desk_and_closed_when_it_ends(tmp_path: Path) -> None:
    rt = _rt(tmp_path)
    v = view()
    v["battle"] = {"signals": []}
    rt.view = v
    rt.tick(NOW)  # start-up: nothing there yet
    v["battle"] = {"signals": [_signal()]}
    rt.tick(NOW + dt.timedelta(seconds=1))
    pos = rt.book.position
    assert pos is not None
    assert pos["strategy"] == "SRB_C_BREAKOUT_RETEST_BUY"
    assert pos["side"] == "CE"
    assert pos["strike"] == 25500
    assert rt.mode == "PAPER"
    # the same signal is never entered twice
    rt.tick(NOW + dt.timedelta(seconds=2))
    assert rt.book.entries_today() == 1
    # the signal ends (exit warning): the position is sold at the bid
    t2 = NOW + dt.timedelta(seconds=30)
    v2 = view(t2)
    v2["battle"] = {"signals": [_signal("SIGNAL_CLOSED", "EXIT_WARNING")]}
    rt.view = v2
    rt.tick(t2)
    assert rt.book.position is None
    lines = [json.loads(x) for x in (tmp_path / "journal.jsonl").read_text().splitlines() if x.strip()]
    assert any("SIGNAL_EXIT_WARNING" in json.dumps(x) for x in lines)


def test_signals_present_at_start_up_and_unarmed_entries_are_not_traded(tmp_path: Path) -> None:
    rt = _rt(tmp_path)
    v = view()
    v["battle"] = {"signals": [_signal()]}
    rt.view = v
    rt.tick(NOW)  # already there when the process starts: history
    assert rt.book.position is None
    (tmp_path / "b").mkdir()
    rt2 = _rt(tmp_path / "b")
    rt2.armed = False  # no START: the Risk Desk refuses (TRADING_STOPPED)
    v2 = view()
    v2["battle"] = {"signals": []}
    rt2.view = v2
    rt2.tick(NOW)
    v2["battle"] = {"signals": [_signal()]}
    rt2.tick(NOW + dt.timedelta(seconds=1))
    assert rt2.book.position is None
    assert rt2.orch.sr_paper.last["reason"] == "TRADING_STOPPED"


def test_the_ai_strategies_stay_off_while_only_sr_paper_trading_is_on(tmp_path: Path) -> None:
    rt = _rt(tmp_path)
    rt.set_armed(True, NOW)
    assert rt.armed  # START arms for the S/R paper trading
    rt.think(NOW)
    rt.tick(NOW)
    assert rt.book.position is None  # no AI-strategy entry (paper_trading off)


def test_signals_arriving_together_priority_and_conflict(tmp_path: Path) -> None:
    """Owner 2026-12-21 (phase 2): opposite signals together are both skipped; same-side ones go by setup score."""
    rt = _rt(tmp_path)
    v = view()
    v["battle"] = {"signals": []}
    rt.view = v
    rt.tick(NOW)
    sell = {**_signal(), "id": "D:X:1", "direction": "SELL", "family": "D_BREAKDOWN_RETEST_SELL"}
    v["battle"] = {"signals": [_signal(), sell]}
    rt.tick(NOW + dt.timedelta(seconds=1))
    assert rt.book.position is None
    assert rt.orch.sr_paper.last["reason"] == "CONFLICTING_SIGNALS"
    (tmp_path / "c").mkdir()
    rt2 = _rt(tmp_path / "c")
    v2 = view()
    v2["battle"] = {"signals": []}
    rt2.view = v2
    rt2.tick(NOW)
    low = {**_signal(), "id": "C:Y:2", "score": 60.0}
    v2["battle"] = {"signals": [low, _signal()]}  # the 72-score signal goes first
    rt2.tick(NOW + dt.timedelta(seconds=1))
    pos = rt2.book.position
    assert pos is not None
    assert pos["decision_id"] == "SRB:C_BREAKOUT_RETEST_BUY:P25520:600"
