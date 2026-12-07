"""The trigger layer around the triggers (BUILD_PLAN 9.3; Execution §3.A.1c, Strategies §11.3).

``candidates()`` runs each eligible strategy's trigger and resolves ``PER_TRADE`` relations;
``conflicting_triggers()`` turns opposite directions into an explicit no-trade and same-direction
agreement into one candidate; ``exclusion_guard()`` runs every negative-registry rule as a BLOCK;
``size_modifiers()`` returns the Risk Desk multipliers (``opt_vrp_timing``, ``opt_iv_percentile_entry``,
``opt_gamma_regime`` — never directions); ``strategy_exit_plan()`` turns the registration's exit and
options translation into the ``exit_plan`` the exit stack reads; ``time_stop()`` closes a thesis that
has not paid; ``npoc_target()`` is ``vp_naked_poc_magnet``, a target selector and never an entry.

Every BLOCK fails closed on null: an unknown input blocks with the input named, never passes.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.strat.registry import Entry, Registry
from engine.strat.triggers import NOT_BUILT, TriggerResult, run_trigger

__all__ = [
    "Candidate",
    "ConflictResult",
    "SizeModifiers",
    "book_exclusions",
    "candidates",
    "conflicting_triggers",
    "exclusion_guard",
    "npoc_target",
    "resolve_relation",
    "size_modifiers",
    "strategy_exit_plan",
    "time_stop",
]

JUMP_DRIVEN = frozenset({"flow_jump_followthrough"})  # expanding IV is the thesis, not a cost (IVP exception)


@dataclass(frozen=True)
class Candidate:
    """Execution §3.A.1c: ``{strategy_id, direction, level_id, signal_price, trigger_ts}`` plus its relation."""

    strategy_id: str
    direction: str
    relation: str  # WITH | AGAINST (PER_TRADE resolved)
    declared_relation: str
    signal_price: float
    trigger_ts: str
    level_id: str | None = None
    level_price: float | None = None
    target_price: float | None = None
    rank: int | None = None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConflictResult:
    candidates: tuple[Candidate, ...]  # same direction, lead first (one trade is taken); empty on conflict
    conflict: bool
    agreeing: tuple[str, ...] = ()  # same-direction strategies folded into the one candidate (context only)
    log: tuple[str, ...] = ()


@dataclass(frozen=True)
class SizeModifiers:
    mult: float | None  # product of the multipliers; None = blocked
    blocked: bool
    parts: Mapping[str, float] = field(default_factory=dict)
    reasons: tuple[str, ...] = ()


def _v(x: Mapping[str, Any], name: str) -> Any:
    v = x.get(name, NOT_BUILT)
    return None if v is NOT_BUILT else v


def resolve_relation(declared: str, direction: str, auction_state: str | None) -> str | None:
    """PER_TRADE (Execution §3.A.1b): WITH when the trade agrees with the imbalance, else AGAINST."""
    if declared != "PER_TRADE":
        return declared
    if auction_state == "IMBALANCE_UP":
        return "WITH" if direction == "CE" else "AGAINST"
    if auction_state == "IMBALANCE_DOWN":
        return "WITH" if direction == "PE" else "AGAINST"
    if auction_state == "TRANSITION":
        return "WITH"  # TRANSITION permits either relation only at the LVN; the Context Gate checks the LVN
    return None  # BALANCE / UNDEFINED / null: the Context Gate refuses anyway


def candidates(
    eligible: Sequence[Entry], inputs: Mapping[str, Any], trigger_ts: str, ranks: Mapping[str, int] | None = None
) -> tuple[list[Candidate], list[TriggerResult]]:
    """Run each eligible strategy's trigger. Returns (candidates, every trigger result for the log)."""
    out: list[Candidate] = []
    results: list[TriggerResult] = []
    auction = _v(inputs, "auction_state")
    for e in eligible:
        r = run_trigger(e, inputs)
        results.append(r)
        if not r.fired or r.direction is None or r.signal_price is None:
            continue
        rel = resolve_relation(e.auction_relation, r.direction, auction)
        if rel is None:
            continue
        out.append(
            Candidate(
                e.id,
                r.direction,
                rel,
                e.auction_relation,
                r.signal_price,
                trigger_ts,
                r.level_id,
                r.level_price,
                r.target_price,
                None if ranks is None else ranks.get(e.id),
                r.reasons,
            )
        )
    return out, results


# owner 2026-12-07 15:30: an opposite-direction tie is settled by the whole-market read when it leans by at least
# this much (= engine.strat.arbitration.LEAN_MIN); otherwise it stays an explicit no-trade
CONFLICT_LEAN_MIN = 0.2


def conflicting_triggers(cands: Sequence[Candidate], read_score: float | None = None) -> ConflictResult:
    """Strategies §11.3: opposite directions → explicit no trade (STRATEGY_CONFLICT); same direction → one trade.

    Owner 2026-12-07 15:30: on a trend day a fade fires against the move at the same evaluation as a
    continuation, and the no-trade dropped BOTH. When the whole-market read (``arbitration.market_read``) leans
    by CONFLICT_LEAN_MIN or more, the side it favours is kept (STRATEGY_CONFLICT_RESOLVED); an undecided read
    keeps the explicit no-trade."""
    if not cands:
        return ConflictResult((), False)
    dirs = {c.direction for c in cands}
    if len(dirs) > 1:
        ids = ", ".join(f"{c.strategy_id}:{c.direction}" for c in cands)
        if read_score is None or abs(float(read_score)) < CONFLICT_LEAN_MIN:
            return ConflictResult((), True, log=(f"STRATEGY_CONFLICT {ids}",))
        keep = "CE" if float(read_score) > 0 else "PE"
        cands = [c for c in cands if c.direction == keep]
        log = (f"STRATEGY_CONFLICT_RESOLVED {ids} -> {keep} (market read {float(read_score):+.2f})",)
        ordered = sorted(cands, key=lambda c: (c.rank is None, c.rank if c.rank is not None else 0, c.strategy_id))
        return ConflictResult(tuple(ordered), False, tuple(c.strategy_id for c in ordered[1:]), log=log)
    ordered = sorted(cands, key=lambda c: (c.rank is None, c.rank if c.rank is not None else 0, c.strategy_id))
    # every agreeing strategy keeps its own candidate (lead first): each gets its own plan — its own level, stop
    # and target — and the code / Execution agent still takes ONE trade. Before 2026-12-07 only the lead
    # survived, picked alphabetically until LCB ranks exist: flow_surge_momentum fired on the 14:47 and 14:48
    # surge bars but was folded into absorption_breakout's plan, which a level ahead blocked.
    return ConflictResult(tuple(ordered), False, tuple(c.strategy_id for c in ordered[1:]))


def _clock(s: str) -> dt.time:
    h, m = s.split(":")[:2]
    return dt.time(int(h), int(m))


def exclusion_guard(c: Candidate, x: Mapping[str, Any], reg: Registry, cfg: Any) -> list[str]:
    """Every negative-registry rule as a BLOCK (Execution §3.A.1c). Empty list = not blocked.

    Null inputs block with the input named. ``unfiltered_breakout`` and ``unavailable_structures`` hold
    structurally: a candidate exists only from a registered trigger, and every registered breakout
    carries its own acceptance or flow filter; no registered trigger can express a short leg.
    """
    blocks: list[str] = []
    if c.strategy_id not in reg.entries or not reg.entries[c.strategy_id].entry_capable:
        return [f"UNREGISTERED {c.strategy_id}"]
    now = _v(x, "now_ist")
    expiry_day = _v(x, "expiry_day")
    # expiry_day_long_premium: after EXPIRY_CUTOFF_TIME, or anywhere within EXPIRY_PIN_TOL_PTS of max pain
    if expiry_day is None or now is None:
        blocks.append("expiry_day_long_premium: expiry_day/now unknown")
    elif expiry_day:
        if now.time() >= _clock(str(cfg.exe.EXPIRY_CUTOFF_TIME)):
            blocks.append("expiry_day_long_premium: after EXPIRY_CUTOFF_TIME")
        tol, mp = cfg.strat.EXPIRY_PIN_TOL_PTS, _v(x, "max_pain")
        if tol is None or mp is None:
            blocks.append("expiry_day_long_premium: EXPIRY_PIN_TOL_PTS or max_pain unknown")
        elif abs(c.signal_price - float(mp)) <= float(tol):
            blocks.append("expiry_day_long_premium: pinned near max pain")
    # balanced_profile_long_premium: D day unless a break that also clears the previous session's VA
    shape = _v(x, "profile_shape")
    if shape is None:
        blocks.append("balanced_profile_long_premium: profile_shape unknown")
    elif shape == "D":
        pvah, pval = _v(x, "prior_vah"), _v(x, "prior_val")
        clears = (
            c.strategy_id in ("vp_value_area_acceptance", "day_extreme_breakout")
            and pvah is not None
            and pval is not None
            and (c.signal_price > float(pvah) if c.direction == "CE" else c.signal_price < float(pval))
        )
        if not clears:
            blocks.append("balanced_profile_long_premium: D-shaped day")
    # high_iv_percentile_entry: block at/above IVP_BLOCK unless jump-driven (rule lives in opt_iv_percentile_entry)
    ivp = _v(x, "effective_ivp")
    ivp_block = float(reg.get("opt_iv_percentile_entry").param("IVP_BLOCK"))
    if c.strategy_id not in JUMP_DRIVEN:
        if ivp is None:
            blocks.append("high_iv_percentile_entry: IVP unknown")
        elif float(ivp) >= ivp_block:
            blocks.append(f"high_iv_percentile_entry: IVP {float(ivp):.0f} >= {ivp_block:.0f}")
    # scalping_drift: suspended strategies (realized hold/target below the floors), from the trade log
    susp = _v(x, "suspended_strategies")
    if susp is None:
        blocks.append("scalping_drift: suspension list unknown")
    elif c.strategy_id in susp:
        blocks.append("scalping_drift: strategy suspended")
    # book exclusions
    book = {b["id"]: b for b in reg.book_exclusions}
    mins_left = _v(x, "session_minutes_remaining")
    if c.strategy_id in ("conf_absorption_at_naked_poc", "absorption_breakout"):
        if mins_left is None:
            blocks.append("end_of_session_absorption: minutes remaining unknown")
        elif float(mins_left) <= 15:
            blocks.append("end_of_session_absorption: absorption invalid in the last 15 minutes")
    if c.strategy_id == "divergence_reversal":
        adx, strong = _v(x, "adx"), float(book["divergence_in_strong_trend"]["params"]["TREND_STRONG"])
        if adx is None:
            blocks.append("divergence_in_strong_trend: ADX unknown")
        elif float(adx) > strong:
            blocks.append(f"divergence_in_strong_trend: ADX {float(adx):.0f} > {strong:.0f}")
    trend, confluence = _v(x, "trend_regime"), _v(x, "confluence_count")
    if trend is None:
        blocks.append("no_trend_no_trade: trend regime unknown")
    elif trend == "CHOP" and (confluence is None or int(confluence) < 2):
        blocks.append("no_trend_no_trade: CHOP without confluence")
    fails, limit = (
        _v(x, "setup_failures_today"),
        int(book["consecutive_setup_failures"]["params"]["CONSECUTIVE_FAILURE_LIMIT"]),
    )
    if fails is None:
        blocks.append("consecutive_setup_failures: count unknown")
    elif int(fails) >= limit:
        blocks.append(f"consecutive_setup_failures: {int(fails)} >= {limit}, stand down")
    return blocks


def book_exclusions(c: Candidate, x: Mapping[str, Any], reg: Registry, cfg: Any) -> list[str]:
    """The negative-registry and book exclusions whose inputs are published today, as BLOCKs on a candidate.

    ``exclusion_guard`` is the full set, but four of its inputs (IVP, the suspension list, the trend regime,
    setup failures) are not built yet and fail it closed, so it was never wired into the live evaluation —
    and with it these four rules silently never ran (audit 2026-12-06): long premium on expiry day after
    EXPIRY_CUTOFF_TIME or pinned at max pain, the D-shaped balanced day, divergence in a strong trend, and
    absorption in the last 15 minutes. A null input blocks with its name (fail closed). The fourth rule, the
    D-shaped balanced day, halves the size instead (engine/risk/regime.py, owner 2026-12-06 12:03)."""
    blocks: list[str] = []
    now, expiry_day = _v(x, "now_ist"), _v(x, "expiry_day")
    if expiry_day is None or now is None:
        blocks.append("expiry_day_long_premium: expiry_day/now unknown")
    elif expiry_day:
        if now.time() >= _clock(str(cfg.exe.EXPIRY_CUTOFF_TIME)):
            blocks.append("expiry_day_long_premium: after EXPIRY_CUTOFF_TIME")
        tol, mp = cfg.strat.EXPIRY_PIN_TOL_PTS, _v(x, "max_pain")
        basis = _v(x, "basis")
        if tol is None or mp is None:
            blocks.append("expiry_day_long_premium: EXPIRY_PIN_TOL_PTS or max_pain unknown")
        elif abs(c.signal_price - float(basis or 0.0) - float(mp)) <= float(tol):  # max pain is a spot strike
            blocks.append("expiry_day_long_premium: pinned near max pain")
    # high_iv_percentile_entry (owner approval 2026-12-07 18:07): IVP at/above IVP_BLOCK blocks new long premium
    # unless the strategy is jump-driven; an unknown IVP blocks (fail closed, the reason is shown)
    if c.strategy_id not in JUMP_DRIVEN:
        ivp = _v(x, "effective_ivp")
        ivp_block = float(reg.get("opt_iv_percentile_entry").param("IVP_BLOCK"))
        if ivp is None:
            blocks.append("high_iv_percentile_entry: IVP unknown")
        elif float(ivp) >= ivp_block:
            blocks.append(f"high_iv_percentile_entry: IVP {float(ivp):.0f} >= {ivp_block:.0f}")
    # balanced_profile_long_premium is a size multiplier now, not a block (owner 2026-12-06 12:03):
    # engine/risk/regime.py halves the lots on a D-shaped (ranging) day.
    book = {b["id"]: b for b in reg.book_exclusions}
    if c.strategy_id == "divergence_reversal":
        adx, strong = _v(x, "adx"), float(book["divergence_in_strong_trend"]["params"]["TREND_STRONG"])
        if adx is None:
            blocks.append("divergence_in_strong_trend: ADX unknown")
        elif float(adx) > strong:
            blocks.append(f"divergence_in_strong_trend: ADX {float(adx):.0f} > {strong:.0f}")
    if c.strategy_id in ("conf_absorption_at_naked_poc", "absorption_breakout"):
        left = _v(x, "session_minutes_remaining")
        if left is None or float(left) <= 15:
            blocks.append("end_of_session_absorption: absorption invalid in the last 15 minutes")
    return blocks


def size_modifiers(c: Candidate, x: Mapping[str, Any], reg: Registry) -> SizeModifiers:
    """``opt_vrp_timing`` (×0.5 at/above VRP_BLOCK_PCTILE), ``opt_gamma_regime`` (inert, ×1, flagged).

    The IVP block is ``exclusion_guard``'s. Null VRP percentile blocks (FUNCTION_CATALOG: BLOCK).
    """
    reasons: list[str] = []
    parts: dict[str, float] = {}
    vrp = reg.get("opt_vrp_timing")
    vrp_p = _v(x, "vrp_pctile")
    if vrp_p is None:
        return SizeModifiers(None, True, {}, ("opt_vrp_timing: VRP percentile unknown",))
    if float(vrp_p) >= float(vrp.param("VRP_BLOCK_PCTILE")):
        parts["opt_vrp_timing"] = 0.5
        reasons.append(f"VRP pctile {float(vrp_p):.0f} >= {vrp.param('VRP_BLOCK_PCTILE')}: x0.5")
    else:
        parts["opt_vrp_timing"] = 1.0
    gamma = reg.get("opt_gamma_regime")
    parts["opt_gamma_regime"] = 1.0
    if gamma.blocked or gamma.tier == "IDEA":
        reasons.append("opt_gamma_regime inert: GAMMA_UNVALIDATED")
    m = 1.0
    for v in parts.values():
        m *= v
    return SizeModifiers(m, False, parts, tuple(reasons))


def npoc_target(
    direction: str, price: float, naked: Sequence[Mapping[str, Any]], atr: float | None, entry: Entry
) -> float | None:
    """``vp_naked_poc_magnet``: the nearest naked POC ahead within NPOC_MAX_DIST_ATR·ATR.

    Only POCs aged at least NPOC_MIN_AGE_SESSIONS qualify; one without a known age never does.
    """
    if atr is None or atr <= 0:
        return None
    reach = float(entry.param("NPOC_MAX_DIST_ATR")) * atr
    min_age = int(entry.param("NPOC_MIN_AGE_SESSIONS"))
    sgn = 1 if direction == "CE" else -1
    ok = [
        float(n["price"])
        for n in naked
        if n.get("price") is not None
        and n.get("age_sessions") is not None
        and int(n["age_sessions"]) >= min_age
        and 0 < (float(n["price"]) - price) * sgn <= reach
    ]
    return min(ok, key=lambda p: abs(p - price)) if ok else None


def strategy_exit_plan(c: Candidate, e: Entry, cfg: Any, npoc: float | None = None) -> dict[str, Any] | None:
    """The registration's exits as data (Execution §3.A.1c, Options §9.3). REFUSE (None) on a missing field.

    ``time_stop_min`` and ``min_target_pts`` are floored by the anti-scalping constants; the target
    precedence is the trigger's own target (a thesis level), then a naked-POC magnet.
    """
    if e.delta_band is None or e.time_stop_min is None or e.min_target_pts is None:
        return None
    plan: dict[str, Any] = {
        "strategy_id": e.id,
        "content_hash": e.content_hash,
        "direction": c.direction,
        "delta_band": list(e.delta_band),
        "delta_floor": 0.35,
        "time_stop_min": max(float(e.time_stop_min), float(cfg.exe.MIN_TIME_STOP_MIN)),
        "min_target_pts": max(float(e.min_target_pts), float(cfg.exe.MIN_TARGET_PTS)),
        "target_price": c.target_price if c.target_price is not None else npoc,
        "target_source": "THESIS" if c.target_price is not None else ("NAKED_POC" if npoc is not None else None),
        "level_id": c.level_id,
        "level_price": c.level_price,
        "clock_exit": None,
        "thesis_exit": e.raw.get("exit_rule"),
    }
    if e.id == "seas_intraday_momentum":
        # Registry clock_conflict_fix: hold to FLAT_START (HARD_FLAT − FLAT_START_MIN, 15:23) at the latest
        hard = dt.datetime.combine(dt.date.today(), _clock(str(cfg.exe.HARD_FLAT_TIME)))
        plan["clock_exit"] = (hard - dt.timedelta(minutes=float(cfg.exe.FLAT_START_MIN))).strftime("%H:%M")
    if e.id in {"fp_unfinished_auction_return", "mr_vwap_extension_reversion"}:
        plan["thesis_complete_on_target"] = True
    return plan


def time_stop(entered: dt.datetime, now: dt.datetime, plan: Mapping[str, Any], paid: bool | None) -> bool | None:
    """Exit once ``time_stop_min`` has elapsed unpaid (Execution §6.2B.6a); null when ``paid`` is unknown."""
    if paid is None:
        return None
    return (now - entered).total_seconds() / 60.0 >= float(plan["time_stop_min"]) and not paid
