"""Execution §3.A: auction relation table, level roles, development, arming, gate measurement."""

from __future__ import annotations

import datetime as dt

import pytest

from engine.exe import context as cx
from shared.config import startup


@pytest.mark.parametrize(
    ("state", "d", "rel", "lvn", "ev", "z", "expect"),
    [
        ("IMBALANCE_UP", 1, "WITH", None, None, None, None),
        ("IMBALANCE_UP", -1, "WITH", None, None, None, "WITH_AGAINST_IMBALANCE"),
        ("IMBALANCE_UP", -1, "AGAINST", None, True, -2.3, None),
        ("IMBALANCE_UP", -1, "AGAINST", None, True, -1.5, "AGAINST_NOT_STRETCHED"),
        ("IMBALANCE_UP", -1, "AGAINST", None, False, -2.5, "AGAINST_NO_CONFIRMED_EXHAUSTION"),
        ("IMBALANCE_DOWN", -1, "AGAINST", None, True, -2.5, "AGAINST_WITH_IMBALANCE"),
        ("BALANCE", 1, "WITH", None, None, None, "AUCTION_BALANCE"),
        ("BALANCE", 1, "AGAINST", None, True, 3.0, "AUCTION_BALANCE"),
        ("UNDEFINED", 1, "WITH", None, None, None, "AUCTION_UNDEFINED"),
        (None, 1, "WITH", None, None, None, "AUCTION_UNDEFINED"),
        ("TRANSITION", 1, "WITH", True, None, None, None),
        ("TRANSITION", 1, "WITH", False, None, None, "TRANSITION_NOT_AT_LVN"),
        ("IMBALANCE_UP", 1, "PER_TRADE", None, None, None, None),  # resolves to WITH
        ("IMBALANCE_UP", -1, "PER_TRADE", None, False, -2.5, "AGAINST_NO_CONFIRMED_EXHAUSTION"),
        ("IMBALANCE_UP", 1, "NOT_AN_ENTRY", None, None, None, "NOT_AN_ENTRY"),
    ],
)
def test_auction_relation_table(state, d, rel, lvn, ev, z, expect) -> None:  # type: ignore[no-untyped-def]  # noqa: PLR0917
    assert cx.auction_test(state, d, rel, lvn, ev, z, 2.0) == expect


def test_level_roles() -> None:
    lv = [cx.Level("pdVAL", 25700.0, "SUPPORT"), cx.Level("pdVAH", 25800.0, "RESISTANCE")]
    assert cx.level_test(25705, 1, "DEFENCE", lv, 10)[0] == lv[0]  # buyers absorbing at support → CE
    assert cx.level_test(25705, -1, "DEFENCE", lv, 10)[1] == "LEVEL_ROLE_MISMATCH"  # sellers at support: suspect
    assert cx.level_test(25805, 1, "BREAK", lv, 10)[0] == lv[1]  # accepted break up through resistance → CE
    assert cx.level_test(25750, 1, "DEFENCE", lv, 10)[1] == "OPEN_SPACE"
    assert cx.level_test(None, 1, "DEFENCE", lv, 10)[1] == "SIGNAL_PRICE_UNKNOWN"
    piv = [cx.Level("nPOC", 25760.0, "PIVOT")]
    assert cx.level_test(25765, 1, "DEFENCE", piv, 10)[0] == piv[0]  # pivot below price acts as support


def test_development_and_gate() -> None:
    assert cx.development_test("CONFIRMED") is None
    assert cx.development_test("FIRED") == "NOT_CONFIRMED_FIRED"
    g = cx.context_gate(None, "OPEN_SPACE", "NOT_CONFIRMED_DEVELOPING")
    assert g == {"ok": False, "failing": ["OPEN_SPACE", "NOT_CONFIRMED_DEVELOPING"], "decision": "NO_TRADE"}
    assert cx.context_gate(None, None, None)["ok"] is True


def test_arming_names_every_blocking_condition() -> None:
    cfg = startup().exe
    ok = {"trading_armed": True, "session_type": "NORMAL", "er_bars": 30, "auction_state": "IMBALANCE_UP",
          "pctile_source": "SESSION", "dashboard_present": True}  # fmt: skip
    assert cx.arming_state(ok, cfg, dt.time(9, 46), dt.time(9, 15))["arm_state"] == "ARMED"
    r = cx.arming_state({**ok, "er_bars": 25}, cfg, dt.time(9, 46), dt.time(9, 15))
    assert r["blocking"] == ["ER_BARS_25_OF_30"]
    assert "OPEN_BLACKOUT" in cx.arming_state(ok, cfg, dt.time(9, 20), dt.time(9, 15))["blocking"]
    # 15:09 flat start − 15 min time stop = 14:54: no arming at or after it (hard flat 15:15, 2026-12-07)
    assert "TOO_LATE_FOR_TIME_STOP" in cx.arming_state(ok, cfg, dt.time(14, 54), dt.time(9, 15))["blocking"]
    assert cx.arming_state(ok, cfg, dt.time(14, 53), dt.time(9, 15))["arm_state"] == "ARMED"


def test_gate_stats_health() -> None:
    s = cx.GateStats()
    for _ in range(99):
        s.record(False, {"failing": ["OPEN_SPACE"]}, entered=False)
    s.record(True, {"failing": []}, entered=True)
    assert s.health(0) == ["GATE_REJECTS_OVER_95PCT"]
    assert s.rejections["OPEN_SPACE"] == 99
    assert "ZERO_ENTRIES_5_SESSIONS_TELL_OWNER" in cx.GateStats().health(5)
