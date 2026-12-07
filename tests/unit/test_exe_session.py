"""Execution §6.2A–§6.4 goldens: the flat schedule, entry clock, anti-scalping, entry condition, STOP."""

from __future__ import annotations

import datetime as dt

import pytest

from engine.exe import session as s
from shared.config import startup

CFG = startup()
T = dt.time
END_NORMAL = T(15, 30)  # until 7 Dec; 15:45 after (read from the calendar, never a constant)


def test_flat_schedule_normal_and_expiring() -> None:
    n = s.flat_schedule(CFG.exe, expiring_contract=False)
    assert (n["orderly"], n["market"], n["flat"]) == (T(15, 10), T(15, 13), T(15, 15))  # MIS square-off 15:20
    e = s.flat_schedule(CFG.exe, expiring_contract=True)
    assert (e["orderly"], e["market"], e["flat"]) == (T(14, 50), T(14, 58), T(15, 0))
    assert s.flat_phase(T(15, 9, 59), n) == "OPEN"
    assert s.flat_phase(T(15, 10), n) == "ORDERLY_EXIT"
    assert s.flat_phase(T(15, 13), n) == "MARKET_EXIT"
    assert s.flat_phase(T(15, 15), n) == "MUST_BE_FLAT"


def test_hard_flat_breach_is_per_contract() -> None:
    pos = [{"group_id": "g1", "expiring": True}, {"group_id": "g2", "expiring": False}]
    assert s.hard_flat_breach(T(15, 0), pos, CFG.exe) == ["HARD_FLAT_BREACH:g1"]
    assert s.hard_flat_breach(T(15, 15), pos, CFG.exe) == ["HARD_FLAT_BREACH:g1", "HARD_FLAT_BREACH:g2"]


def test_entry_clock_last_entry_is_1505() -> None:
    """Owner 2026-12-07: MIS square-off 15:20 → hard flat 15:15, orderly 15:10; last entry 15:05 (owner 15:12,
    was 14:54), never after the orderly flatten."""
    assert s.entry_clock(T(14, 56), CFG, False, T(15, 45)) == []  # the 14:56 breakout candle
    assert s.entry_clock(T(15, 4), CFG, False, T(15, 45)) == []
    assert "CANNOT_REACH_TIME_STOP" in s.entry_clock(T(15, 5), CFG, False, T(15, 45))
    assert s.last_entry_time(CFG.exe) == T(15, 5)
    late = CFG.exe.model_copy(update={"LAST_ENTRY_TIME": T(15, 14)})
    assert s.last_entry_time(late) == T(15, 10)  # capped at the orderly flatten start
    assert "CLOSE_BLACKOUT" in s.entry_clock(T(15, 10), CFG, False, END_NORMAL)
    assert "EXPIRY_CUTOFF" in s.entry_clock(T(14, 0), CFG, True, END_NORMAL)
    # expiring contract: flat 15:00, orderly 14:50 → last entry 14:35, but the 14:00 cutoff is stricter
    assert s.entry_clock(T(13, 59), CFG, True, END_NORMAL) == []
    assert "HARD_FLAT_TIME" in s.entry_clock(T(15, 15), CFG, False, T(15, 45))


def test_anti_scalping_worked_example() -> None:
    # §6.3: ₹150 round trip × 5 = ₹750 needed; a ₹10 premium move × 65 = ₹650 fails, ₹12 × 65 passes
    assert "GAIN_COST_BELOW_MULT" in s.anti_scalping_gate(650, 150, 18, 20, 2.0, CFG)
    assert s.anti_scalping_gate(780, 150, 18, 20, 2.0, CFG) == []
    assert s.anti_scalping_gate(780, 150, 12, 10, 0.9, CFG) == [  # R:R 0.9 < opt.MIN_RR 1.0
        "TARGET_BELOW_MIN_PTS",
        "TIME_STOP_BELOW_MIN",
        "RR_BELOW_MIN",
    ]
    assert s.anti_scalping_gate(None, 150, 18, 20, 2.0, CFG) == ["GAIN_COST_UNKNOWN"]


def ok_candidate(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "context_ok": True,
        "clock": [],
        "hard_gates": [],
        "conflict": {"block": None},
        "ecs_final": 0.75,
        "ecs_min_eff": 0.70,
        "veto": (),
        "ev_r": 0.30,
        "anti_scalping": [],
        "approved_lots": 2,
    }
    return {**base, **kw}


def test_entry_condition_all_seven() -> None:
    assert s.entry_condition(ok_candidate(), CFG)["decision"] == "ENTER"
    r = s.entry_condition(ok_candidate(ecs_final=0.69, ev_r=None, approved_lots=0), CFG)
    assert r["decision"] == "FLAT"
    assert [f for f, _ in r["failing"]] == ["ECS_BELOW_MIN", "EV_BELOW_MIN", "RISK_NO_LOTS"]
    assert s.entry_condition(ok_candidate(veto=("flow",)), CFG)["failing"] == [("FAMILY_VETO", ("flow",))]
    assert (
        s.entry_condition(ok_candidate(context_ok=False, context_failing=["OPEN_SPACE"]), CFG)["failing"][0][0]
        == "CONTEXT_GATE"
    )
    assert s.entry_condition(ok_candidate(hard_gates=None), CFG)["failing"][0][0] == "HARD_GATE"  # unknown blocks


def test_stop_latches_only_on_manual_or_halt() -> None:
    assert s.stop_plan("MANUAL")["latch_kill_switch"] is True
    assert s.stop_plan("HARD_HALT")["latch_kill_switch"] is True
    assert s.stop_plan("AUTO")["latch_kill_switch"] is False
    assert s.stop_plan("AUTO")["steps"] == ("DISARM", "FLATTEN_ALL", "CANCEL_ALL_ORDERS", "VERIFY_FLAT_AT_BROKER")
    with pytest.raises(ValueError, match="STOP_REASON"):
        s.stop_plan("TELEGRAM")
    assert s.stop_verified(None, 0.0, 29.0, CFG.exe) == "STOP_IN_PROGRESS"
    assert s.stop_verified(None, 0.0, 31.0, CFG.exe) == "STOP_VERIFY_FAILED"
    assert s.stop_verified(12.0, 0.0, 31.0, CFG.exe) == "STOP_COMPLETE"


def test_session_classification_and_start() -> None:
    assert s.classify_session({"closed": True}, False) == "CLOSED"
    assert s.classify_session({"special": "Muhurat"}, False) == "MUHURAT"
    assert s.classify_session({}, True) == "EXPIRY"
    assert s.classify_session({}, False) == "NORMAL"
    assert s.start_refusals("MUHURAT", False, [], CFG.exe) == {"refused": False, "refusals": [], "ingest_only": True}
    r = s.start_refusals("NORMAL", True, ["CLOCK"], CFG.exe)
    assert r["refusals"] == ["KILL_SWITCH_LATCHED", "PREFLIGHT:CLOCK"]


def test_weight_sums_refuse_to_start() -> None:
    assert s.weight_sum_failures({"ecs": dict(CFG.exe.FAMILY_WEIGHTS)}) == []
    bad = s.weight_sum_failures({"ecs": {"a": 0.5, "b": 0.45}})
    assert len(bad) == 1
    assert bad[0].startswith("WEIGHTS_ecs_SUM_0.95")


def test_dashboard_presence_gates_entries_and_flattens_after_30_min() -> None:
    p = s.dashboard_presence(1000.0, 950.0, None, True, CFG.exe)
    assert p == {"dashboard_present": True, "flag": None, "flatten_patient": False}
    a = s.dashboard_presence(1000.0, 900.0, 900.0, True, CFG.exe)
    assert a["flag"] == "DASHBOARD_ABSENT"
    assert a["flatten_patient"] is False
    assert s.dashboard_presence(900.0 + 1800, 900.0, 900.0, True, CFG.exe)["flatten_patient"] is True
