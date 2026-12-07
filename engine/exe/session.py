"""Session economics and control — the clock, the anti-scalping gate, the full entry condition, STOP,
session classification and dashboard presence (Execution §6.2A–§6.4; FUNCTION_CATALOG §5.4).

Pure decisions: every function returns what to do and why; the engine loop performs it. Times are IST
``datetime.time`` values; the session end comes from the exchange calendar, never a constant.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from typing import Any

_D = dt.date(2000, 1, 1)


def _t(v: Any) -> dt.time:
    return v if isinstance(v, dt.time) else dt.time.fromisoformat(str(v))


def _minus(t: dt.time, minutes: float) -> dt.time:
    return (dt.datetime.combine(_D, t) - dt.timedelta(minutes=minutes)).time()


def flat_schedule(cfg_exe: Any, expiring_contract: bool) -> dict[str, dt.time]:
    """§6.2A.1 / §6.2B.3 — orderly start, market escalation and must-be-flat, per CONTRACT.

    Normal (owner 2026-12-07, MIS square-off 15:20): 15:10 orderly · 15:13 market · 15:15 flat.
    Expiring contracts: 14:50 orderly · 14:58 market
    · 15:00 flat (EXPIRY_FLAT_TIME), which also keeps them out of the 15:00–15:30 settlement VWAP."""
    if expiring_contract:
        flat = _t(cfg_exe.EXPIRY_FLAT_TIME)
        start = _t(cfg_exe.EXPIRY_FLAT_START)
    else:
        flat = _t(cfg_exe.HARD_FLAT_TIME)
        start = _minus(flat, float(cfg_exe.FLAT_START_MIN))
    return {"orderly": start, "market": _minus(flat, float(cfg_exe.FLAT_MARKET_MIN)), "flat": flat}


def last_entry_time(cfg_exe: Any) -> dt.time:
    """The last moment a NEW entry may open.

    Owner 2026-12-07 15:12: exe.LAST_ENTRY_TIME (15:05), never later than the orderly flatten start
    (HARD_FLAT_TIME − FLAT_START_MIN = 15:10). This overrides F20 (orderly start − MIN_TIME_STOP_MIN = 14:54
    before): the 14:56 breakout candle was refused by the clock. A late entry's time stop is cut to the orderly
    flatten and the 15:15 hard flat closes anything left. Without LAST_ENTRY_TIME the F20 rule applies."""
    start = _minus(_t(cfg_exe.HARD_FLAT_TIME), float(cfg_exe.FLAT_START_MIN))
    owner = getattr(cfg_exe, "LAST_ENTRY_TIME", None)
    if owner is None:
        return _minus(start, float(cfg_exe.MIN_TIME_STOP_MIN))
    return min(_t(owner), start)


def flat_phase(now: dt.time, sched: Mapping[str, dt.time]) -> str:
    """OPEN → ORDERLY_EXIT → MARKET_EXIT → MUST_BE_FLAT (a position here is HARD_FLAT_BREACH)."""
    if now >= sched["flat"]:
        return "MUST_BE_FLAT"
    if now >= sched["market"]:
        return "MARKET_EXIT"
    if now >= sched["orderly"]:
        return "ORDERLY_EXIT"
    return "OPEN"


def hard_flat_breach(now: dt.time, open_positions: Sequence[Mapping[str, Any]], cfg_exe: Any) -> list[str]:
    """Any position still open at its contract's flat time → HARD_FLAT_BREACH to Risk (human-cleared halt)."""
    out = []
    for p in open_positions:
        if flat_phase(now, flat_schedule(cfg_exe, bool(p.get("expiring")))) == "MUST_BE_FLAT":
            out.append(f"HARD_FLAT_BREACH:{p.get('group_id') or p.get('symbol')}")
    return out


def entry_clock(now: dt.time, cfg: Any, expiring_contract: bool, session_end: dt.time) -> list[str]:
    """Clock refusals for a NEW entry, evaluated before anything else (§6.2A, §6.2B.3, §6.2B.6a, Risk §7.8)."""
    exe = cfg.exe
    out = []
    sched = flat_schedule(exe, expiring_contract)
    if now >= _t(exe.HARD_FLAT_TIME):
        out.append("HARD_FLAT_TIME")
    # F20, overridden by the owner's LAST_ENTRY_TIME (2026-12-07 15:12; see last_entry_time)
    last = last_entry_time(exe) if not expiring_contract else _minus(sched["orderly"], float(exe.MIN_TIME_STOP_MIN))
    if now >= last:
        out.append("CANNOT_REACH_TIME_STOP")
    if expiring_contract and now >= _t(exe.EXPIRY_CUTOFF_TIME):
        out.append("EXPIRY_CUTOFF")
    # Risk §7.8 close blackout, measured from the actual session end — the stricter window wins
    if now >= _minus(session_end, float(cfg.risk.CLOSE_BLACKOUT_MIN)):
        out.append("CLOSE_BLACKOUT")
    return out


def anti_scalping_gate(  # noqa: PLR0917 — the §6.3 table, row order
    modeled_gain_per_lot: float | None,
    round_trip_cost_per_lot: float | None,
    target_pts: float | None,
    time_stop_min: float | None,
    rr: float | None,
    cfg: Any,
) -> list[str]:
    """§6.3 — four gates, all binding; unknown inputs refuse. No cap on trade COUNT exists anywhere."""
    exe = cfg.exe
    out = []
    if modeled_gain_per_lot is None or round_trip_cost_per_lot is None or round_trip_cost_per_lot <= 0:
        out.append("GAIN_COST_UNKNOWN")
    elif modeled_gain_per_lot < float(exe.MIN_GAIN_COST_MULT) * round_trip_cost_per_lot:
        out.append("GAIN_COST_BELOW_MULT")
    if target_pts is None or target_pts < float(exe.MIN_TARGET_PTS):
        out.append("TARGET_BELOW_MIN_PTS")
    if time_stop_min is None or time_stop_min < float(exe.MIN_TIME_STOP_MIN):
        out.append("TIME_STOP_BELOW_MIN")
    if rr is None or rr < float(cfg.risk.MIN_RR):
        out.append("RR_BELOW_MIN")
    return out


def entry_condition(c: Mapping[str, Any], cfg: Any) -> dict[str, Any]:
    """§6.4 — all seven terms; the first and every failing term is logged with its value.

    ``c``: context_ok, hard_gates (list), conflict (dict from ecs.conflict_arbitration), ecs_final,
    ecs_min_eff, veto (tuple of families), ev_r, anti_scalping (list), approved_lots, clock (list)."""
    fails: list[tuple[str, Any]] = []
    if c.get("context_ok") is not True:
        fails.append(("CONTEXT_GATE", c.get("context_failing")))
    if c.get("clock"):
        fails.append(("CLOCK", c["clock"]))
    if c.get("hard_gates") is None or c["hard_gates"]:
        fails.append(("HARD_GATE", c.get("hard_gates")))
    conf = c.get("conflict") or {}
    if conf.get("block") is not None or not conf:
        fails.append(("CONFLICT", conf.get("block", "UNKNOWN")))
    e, emin = c.get("ecs_final"), c.get("ecs_min_eff")
    if e is None or emin is None or e < emin:
        fails.append(("ECS_BELOW_MIN", e))
    if c.get("veto") is None or c["veto"]:
        fails.append(("FAMILY_VETO", c.get("veto")))
    ev = c.get("ev_r")
    if ev is None or ev < float(cfg.exe.EV_MIN_R):
        fails.append(("EV_BELOW_MIN", ev))
    if c.get("anti_scalping") is None or c["anti_scalping"]:
        fails.append(("ANTI_SCALPING", c.get("anti_scalping")))
    lots = c.get("approved_lots")
    if lots is None or lots < 1:
        fails.append(("RISK_NO_LOTS", lots))
    return {"enter": not fails, "failing": fails, "decision": "ENTER" if not fails else "FLAT"}


# --- §6.2B START / STOP ------------------------------------------------------------------------

STOP_STEPS = ("DISARM", "FLATTEN_ALL", "CANCEL_ALL_ORDERS", "VERIFY_FLAT_AT_BROKER")


def stop_plan(reason: str) -> dict[str, Any]:
    """§6.2B.2 — every STOP disarms, flattens, cancels and verifies; only MANUAL and HARD_HALT latch
    KILL_SWITCH (G2: the daily AUTO stop must not, or tomorrow's START would be refused)."""
    if reason not in ("MANUAL", "AUTO", "HARD_HALT"):
        raise ValueError(f"unknown STOP_REASON {reason}")
    return {"steps": STOP_STEPS, "latch_kill_switch": reason in ("MANUAL", "HARD_HALT"), "reason": reason}


def stop_verified(flat_confirmed_at: float | None, stop_at: float, now: float, cfg_exe: Any) -> str:
    """Never report STOP complete until flat is confirmed at the broker; past STOP_VERIFY_SEC raise
    STOP_VERIFY_FAILED (highest severity) and keep flattening."""
    if flat_confirmed_at is not None:
        return "STOP_COMPLETE"
    if now - stop_at > float(cfg_exe.STOP_VERIFY_SEC):
        return "STOP_VERIFY_FAILED"
    return "STOP_IN_PROGRESS"


def classify_session(calendar: Mapping[str, Any], expiry_today: bool) -> str:
    """§6.2B.4 — from the calendar's session flag, never the weekday (Muhurat can be a Sunday)."""
    if calendar.get("closed"):
        return "CLOSED"
    flag = str(calendar.get("special") or "").upper()
    if flag in ("MUHURAT", "SPECIAL"):
        return flag
    return "EXPIRY" if expiry_today else "NORMAL"


def start_refusals(
    session_type: str, kill_switch: bool, preflight_failures: Sequence[str], cfg_exe: Any
) -> dict[str, Any]:
    """START is refused when the kill switch is latched or a pre-flight gate fails; MUHURAT/SPECIAL run
    INGEST_ONLY; CLOSED refuses. Every refusal is named (§6.2B.1–§6.2B.5)."""
    refusals = []
    if session_type == "CLOSED":
        refusals.append("SESSION_CLOSED")
    if kill_switch:
        refusals.append("KILL_SWITCH_LATCHED")
    refusals += [f"PREFLIGHT:{f}" for f in preflight_failures]
    ingest_only = session_type in ("MUHURAT", "SPECIAL") or session_type not in list(cfg_exe.TRADE_SESSION_TYPES)
    return {"refused": bool(refusals), "refusals": refusals, "ingest_only": ingest_only and not refusals}


def weight_sum_failures(vectors: Mapping[str, Mapping[str, float]]) -> list[str]:
    """§6.2B.5 F11 — each weight vector sums to 1 within 1e-9; refuse to start, never renormalise."""
    return [f"WEIGHTS_{k}_SUM_{sum(v.values()):.12g}" for k, v in vectors.items() if abs(sum(v.values()) - 1.0) >= 1e-9]


# --- §6.2B.6 dashboard presence ----------------------------------------------------------------


def dashboard_presence(now: float, last_heartbeat: float | None, absent_since: float | None, has_position: bool,
                       cfg_exe: Any) -> dict[str, Any]:  # fmt: skip
    """Presence gates NEW ENTRIES only; after DASH_ABSENT_FLAT_MIN absent with a position, flatten it
    patiently (DASHBOARD_ABSENT_FLAT). Management and the clocks continue regardless."""
    present = last_heartbeat is not None and (now - last_heartbeat) < float(cfg_exe.DASH_TIMEOUT_SEC)
    flatten = (
        not present
        and has_position
        and absent_since is not None
        and (now - absent_since) >= 60.0 * float(cfg_exe.DASH_ABSENT_FLAT_MIN)
    )
    return {
        "dashboard_present": present,
        "flag": None if present else "DASHBOARD_ABSENT",
        "flatten_patient": flatten,
    }
