"""The Context Gate and arming (Execution Desk §3.A; FUNCTION_CATALOG §5.2).

Runs BEFORE conviction. Three preconditions — auction state for the strategy's declared relation,
a level whose ROLE matches the direction, and a CONFIRMED (multi-bar) concept. When any fails the
desk publishes NO_TRADE naming the test; the ECS is computed only as ``ecs_shadow`` for the
falsification log (§3.A.4 G4) and must never reach sizing, the EV gate or an order path.

Pure functions; ``None`` is unknown and refuses.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

IMBALANCE = {"IMBALANCE_UP": 1, "IMBALANCE_DOWN": -1}
EXHAUSTION_KINDS = (
    "exhaustion",
    "absorption",
    "trapped_trader",
    "liquidity_sweep",
    "divergence",
    "bar_delta_divergence",
)


def resolve_relation(relation: str, d: int, auction_state: str | None) -> str:
    """§3.A.1b PER_TRADE resolves to WITH when the trade agrees with the imbalance, else AGAINST."""
    if relation != "PER_TRADE":
        return relation
    imb = IMBALANCE.get(auction_state or "")
    return "WITH" if imb == d else "AGAINST"


def auction_test(  # noqa: PLR0917 — the §3.A.1b table, column order
    auction_state: str | None,
    d: int,
    relation: str,
    at_lvn_decision: bool | None,
    against_evidence_confirmed: bool | None,
    live_vwap_z: float | None,
    responsive_min_z: float,
) -> str | None:
    """§3.A.1 / §3.A.1b. Returns the failing reason, or None when the auction permits the trade."""
    if relation == "NOT_AN_ENTRY":
        return "NOT_AN_ENTRY"
    if auction_state is None or auction_state == "UNDEFINED":
        return "AUCTION_UNDEFINED"
    if auction_state == "BALANCE":
        return "AUCTION_BALANCE"
    rel = resolve_relation(relation, d, auction_state)
    if auction_state == "TRANSITION":
        if at_lvn_decision is not True:
            return "TRANSITION_NOT_AT_LVN"
    elif auction_state in IMBALANCE:
        imb = IMBALANCE[auction_state]
        if rel == "WITH" and imb != d:
            return "WITH_AGAINST_IMBALANCE"
        if rel == "AGAINST" and imb != -d:
            return "AGAINST_WITH_IMBALANCE"
    else:
        return "AUCTION_UNKNOWN_STATE"
    if rel == "AGAINST":
        if against_evidence_confirmed is not True:
            return "AGAINST_NO_CONFIRMED_EXHAUSTION"
        if live_vwap_z is None or abs(live_vwap_z) < responsive_min_z:
            return "AGAINST_NOT_STRETCHED"
    return None


@dataclass(frozen=True)
class Level:
    level_id: str
    price: float
    role: str  # SUPPORT | RESISTANCE | PIVOT (a value-area edge, naked POC, unfinished auction, zone)


def level_test(
    signal_price: float | None, d: int, signal_kind: str, levels: Sequence[Level], tol_pts: float
) -> tuple[Level | None, str | None]:
    """§3.A.2 — at a merged level within CONTEXT_LEVEL_TOL_PTS AND of the role the direction needs.

    ``signal_kind``: DEFENCE (absorption / reversal at a level: CE at support, PE at resistance) or
    BREAK (accepted break: CE through resistance, PE through support). PIVOT levels take whichever
    role the price relation gives them (below price → support, above → resistance). A suspect
    combination (buyers absorbing into resistance) and open space both refuse."""
    if signal_price is None:
        return None, "SIGNAL_PRICE_UNKNOWN"
    near = sorted(
        (lv for lv in levels if abs(lv.price - signal_price) <= tol_pts), key=lambda lv: abs(lv.price - signal_price)
    )
    if not near:
        return None, "OPEN_SPACE"
    if signal_kind == "DEFENCE":
        need = "SUPPORT" if d == 1 else "RESISTANCE"
    elif signal_kind == "BREAK":
        need = "RESISTANCE" if d == 1 else "SUPPORT"
    else:
        return None, "SIGNAL_KIND_UNKNOWN"
    for lv in near:
        role = lv.role
        if role == "PIVOT":
            role = "SUPPORT" if lv.price <= signal_price else "RESISTANCE"
            if signal_kind == "BREAK":  # a broken pivot sits behind the move
                role = "RESISTANCE" if lv.price <= signal_price else "SUPPORT"
        if role == need:
            return lv, None
    return None, "LEVEL_ROLE_MISMATCH"


# --- §3.A.3 development states ---------------------------------------------------------------

MIN_BARS_CONTEXT = {
    "absorption": 2,
    "exhaustion": 3,
    "stacked_imbalance": 2,
    "liquidity_sweep": 2,
    "unfinished_auction": 1,
    "bar_delta_divergence": 2,
}


def development_test(state: str | None) -> str | None:
    """Only CONFIRMED concepts may feed an entry."""
    if state == "CONFIRMED":
        return None
    return f"NOT_CONFIRMED_{state or 'UNKNOWN'}"


def context_gate(auction_fail: str | None, level_fail: str | None, dev_fail: str | None) -> dict[str, Any]:
    """§3.A.4 — all three must pass; every failing test is named. No override exists."""
    fails = [f for f in (auction_fail, level_fail, dev_fail) if f]
    return {"ok": not fails, "failing": fails, "decision": "PASS" if not fails else "NO_TRADE"}


# --- §3.A.1a arming ---------------------------------------------------------------------------


def flat_start_time(hard_flat: dt.time, flat_start_min: int) -> dt.time:
    t = dt.datetime.combine(dt.date(2000, 1, 1), hard_flat) - dt.timedelta(minutes=flat_start_min)
    return t.time()


def arming_state(c: Mapping[str, Any], cfg_exe: Any, now: dt.time, session_open: dt.time) -> dict[str, Any]:
    """Seven conditions plus the OPEN_BLACKOUT_MIN floor; the blocking ones are NAMED.

    ``c``: trading_armed, session_type, er_bars, auction_state, pctile_source, dashboard_present."""
    blocking: list[str] = []
    if c.get("trading_armed") is not True:
        blocking.append("TRADING_NOT_ARMED")
    if c.get("session_type") not in list(cfg_exe.TRADE_SESSION_TYPES):
        blocking.append("SESSION_TYPE")
    if (c.get("er_bars") or 0) < int(cfg_exe.ER_WINDOW):
        blocking.append(f"ER_BARS_{c.get('er_bars') or 0}_OF_{int(cfg_exe.ER_WINDOW)}")
    if c.get("auction_state") in (None, "UNDEFINED"):
        blocking.append("AUCTION_UNDEFINED")
    if c.get("pctile_source") in (None, "NONE"):
        blocking.append("PCTILE_SOURCE_NONE")
    if c.get("dashboard_present") is not True:
        blocking.append("DASHBOARD_ABSENT")
    hf = dt.time.fromisoformat(str(cfg_exe.HARD_FLAT_TIME))
    fst = flat_start_time(hf, int(cfg_exe.FLAT_START_MIN))
    last = dt.datetime.combine(dt.date(2000, 1, 1), fst) - dt.timedelta(minutes=int(cfg_exe.MIN_TIME_STOP_MIN))
    if now >= last.time():
        blocking.append("TOO_LATE_FOR_TIME_STOP")
    floor = dt.datetime.combine(dt.date(2000, 1, 1), session_open) + dt.timedelta(
        minutes=int(cfg_exe.OPEN_BLACKOUT_MIN)
    )
    if now < floor.time():
        blocking.append("OPEN_BLACKOUT")
    return {"arm_state": "ARMED" if not blocking else "BLOCKED", "blocking": blocking}


# --- §3.A.5 measuring the gate -----------------------------------------------------------------


@dataclass
class GateStats:
    """Per-session counts; an over-tight gate looks like a quiet market unless measured."""

    signals_fired: int = 0
    signals_confirmed: int = 0
    entries_taken: int = 0
    rejections: Counter[str] = field(default_factory=Counter)

    def record(self, confirmed: bool, gate: Mapping[str, Any], entered: bool) -> None:
        self.signals_fired += 1
        self.signals_confirmed += int(confirmed)
        for f in gate.get("failing", []):
            self.rejections[f] += 1
        self.entries_taken += int(entered)

    def health(self, zero_entry_sessions: int) -> list[str]:
        out = []
        rejected = self.signals_fired - self.entries_taken
        if self.signals_fired:
            share = rejected / self.signals_fired
            if share > 0.95:
                out.append("GATE_REJECTS_OVER_95PCT")
            elif share < 0.50:
                out.append("GATE_REJECTS_UNDER_50PCT")
        if zero_entry_sessions >= 5:
            out.append("ZERO_ENTRIES_5_SESSIONS_TELL_OWNER")
        return out
