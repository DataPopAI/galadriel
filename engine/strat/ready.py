"""Eligibility, LCB ranking and the ready list (BUILD_PLAN 9.2; Strategies §10, §16.B).

**Eligibility is a logical AND** with no partial credit (§10.2): the tier must allow trading, the
strategy must not be blocked, and every registered regime filter must be known to be clear. An unknown
input makes the strategy ineligible with the input named — the filters are BLOCKs, so null blocks.

**Ranking is by the lower confidence bound** ``mean − LCB_Z·sd/√n`` over the out-of-sample R record,
never by the mean (§10.3). ``LCB ≤ 0`` (or no record) is ``UNPROVEN`` and never rank 1 while a proven
strategy is eligible. In-sample figures never enter (§13.1): the caller passes OOS records only.

**Cadence** (§10.4): ``ReadyPublisher.maybe_publish`` recomputes on a regime change, a session
boundary, or at most every ``READY_REFRESH_SEC``. Consumers treat a list older than ``READY_STALE_SEC``
as absent and fall back to the baseline (§11.4).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.core.stats import lower_conf_bound
from engine.strat.registry import Entry, Registry
from engine.strat.triggers import NOT_BUILT

__all__ = [
    "ReadyPublisher",
    "designate_baseline",
    "eligibility",
    "lcb_rank",
    "ready_list",
    "regime_filter",
]

TRADEABLE_TIERS = ("HYPOTHESIS", "PAPER", "LIVE_PROBATION", "LIVE")  # IDEA: weight 0; ANALYSIS_ONLY/RETIRED: never
PAPER_OR_ABOVE = ("PAPER", "LIVE_PROBATION", "LIVE")
CANDIDATE_OR_ABOVE = ("HYPOTHESIS", *PAPER_OR_ABOVE)  # the registry's HYPOTHESIS is the desk's CANDIDATE stage


def _v(x: Mapping[str, Any], name: str) -> Any:
    v = x.get(name, NOT_BUILT)
    return None if v is NOT_BUILT else v


def _clock(s: str) -> dt.time:
    h, m = str(s).split(":")[:2]
    return dt.time(int(h), int(m))


class _Filters:
    """Collects blocks; ``need`` turns a null input into a named UNKNOWN block (fail closed)."""

    def __init__(self, x: Mapping[str, Any]) -> None:
        self.x, self.blocks = x, []  # type: ignore[var-annotated]

    def need(self, name: str) -> Any:
        v = _v(self.x, name)
        if v is None:
            self.blocks.append(f"UNKNOWN {name}")
        return v

    def block(self, cond: bool, why: str) -> None:
        if cond:
            self.blocks.append(why)


def _footprint_ok(f: _Filters) -> None:
    q = f.need("footprint_quality_low")
    if q is not None:
        f.block(bool(q), "FOOTPRINT_QUALITY_LOW")


def _expiry(f: _Filters) -> None:
    d = f.need("expiry_day")
    if d is not None:
        f.block(bool(d), "expiry day")


def _profile_footprint(f: _Filters) -> None:
    src = f.need("profile_source")
    if src is not None:
        f.block(src != "FOOTPRINT", f"profile_source {src} is not FOOTPRINT")


def _oi_fresh(f: _Filters, cfg: Any) -> None:
    lim, age = cfg.strat.OI_STALE_MIN, f.need("oi_age_min")
    if lim is None:
        f.blocks.append("OI_STALE_MIN is a SPEC_GAP")
    elif age is not None:
        f.block(float(age) > float(lim), "OI stale")


def _f_ofi(f: _Filters, e: Entry, cfg: Any) -> None:
    u = f.need("unclassified_pct")
    if u is not None:
        f.block(float(u) > float(cfg.ob.MAX_UNCLASSIFIED_PCT), "unclassified_pct > MAX_UNCLASSIFIED_PCT")
    m = f.need("minutes_since_open")
    if m is not None:
        f.block(float(m) < float(cfg.exe.OPEN_BLACKOUT_MIN), "opening blackout")
    # the D-shaped-profile block was replaced by half lots on ranging days for every strategy (owner
    # 2026-12-06 12:03, engine/risk/regime.py); it also kept this strategy dark until the profile matured


def _f_jump(f: _Filters, e: Entry, cfg: Any) -> None:
    ev = f.need("macro_event_within_15min")  # needs the event calendar (an owner input still outstanding)
    if ev is not None:
        f.block(bool(ev), "scheduled macro release within 15 minutes")
    _expiry(f)


def _f_va(f: _Filters, e: Entry, cfg: Any) -> None:
    _profile_footprint(f)
    for flag in ("profile_quality_low", "poc_weak"):
        v = f.need(flag)
        if v is not None:
            f.block(bool(v), flag.upper())


def _f_lvn(f: _Filters, e: Entry, cfg: Any) -> None:
    _profile_footprint(f)


def _f_ib(f: _Filters, e: Entry, cfg: Any) -> None:
    done = f.need("ib_complete")
    if done is not None:
        f.block(not done, "before the IB completes (10:15)")
    # The "IB wider than IB_MAX_WIDTH_ATR" block was removed (owner 2026-12-07 15:12). It compared a
    # 60-minute range with 1.5 × the 1-MINUTE ATR (about 15 pts), so it blocked almost every session, and on
    # 2026-12-07 it kept the strategy dark through the 14:40-14:57 breakout (+90 pts).
    _expiry(f)


def _f_brk(f: _Filters, e: Entry, cfg: Any) -> None:
    m = f.need("minutes_since_open")
    if m is not None:
        f.block(float(m) < float(e.param("BRK_MIN_SESSION_MIN")), "first BRK_MIN_SESSION_MIN minutes (opening range)")
    _expiry(f)


def _f_surge(f: _Filters, e: Entry, cfg: Any) -> None:
    m = f.need("minutes_since_open")
    if m is not None:
        f.block(float(m) < float(e.param("SURGE_MIN_SESSION_MIN")), "first SURGE_MIN_SESSION_MIN minutes")
    _expiry(f)


def _f_ua(f: _Filters, e: Entry, cfg: Any) -> None:
    _footprint_ok(f)


def _f_div(f: _Filters, e: Entry, cfg: Any) -> None:
    adx = f.need("adx")
    if adx is not None:
        f.block(float(adx) > 30.0, "strong trend (divergence_in_strong_trend, ADX > 30)")
    _footprint_ok(f)


def _f_conf(f: _Filters, e: Entry, cfg: Any) -> None:
    left = f.need("session_minutes_remaining")
    if left is not None:
        f.block(float(left) <= float(cfg.risk.CLOSE_BLACKOUT_MIN), "close blackout (end_of_session_absorption)")
    _footprint_ok(f)


def _f_seas(f: _Filters, e: Entry, cfg: Any) -> None:
    _expiry(f)
    now = f.need("now_ist")
    if now is not None:
        hard = dt.datetime.combine(now.date(), _clock(cfg.exe.HARD_FLAT_TIME), now.tzinfo)
        flat = hard - dt.timedelta(minutes=float(cfg.exe.FLAT_START_MIN))
        room = (flat - now).total_seconds() / 60
        f.block(room < float(cfg.exe.MIN_TIME_STOP_MIN), "close blackout would prevent a clean exit")


def _f_wall(f: _Filters, e: Entry, cfg: Any) -> None:
    _expiry(f)
    _oi_fresh(f, cfg)


def _f_squeeze(f: _Filters, e: Entry, cfg: Any) -> None:
    _oi_fresh(f, cfg)
    unfit = f.need("smile_unfit")
    if unfit is not None:
        f.block(bool(unfit), "SMILE_UNFIT")
    d, now = f.need("expiry_day"), f.need("now_ist")
    if d and now is not None:
        f.block(now.time() >= _clock(cfg.exe.EXPIRY_CUTOFF_TIME), "expiry day after EXPIRY_CUTOFF_TIME")


def _f_trend(f: _Filters, e: Entry, cfg: Any) -> None:
    flags = f.need("trend_engine_flags")
    if flags is not None:
        # STRUCTURE_INDETERMINATE no longer makes the strategy ineligible (owner 2026-12-07 15:30): the trigger
        # itself needs an UP/DOWNTREND, so the block only hid the strategy from the ready list on mixed swings
        f.block("TREND_ENGINE_OFFLINE" in flags, "TREND_ENGINE_OFFLINE")


def _f_mr(f: _Filters, e: Entry, cfg: Any) -> None:
    g = f.need("gamma_regime")  # validated sign only; UNVALIDATED never blocks or permits on its own
    if g is not None:
        f.block(g == "STRONG_NEGATIVE", "gamma strongly negative (moves amplify)")


def _f_none(f: _Filters, e: Entry, cfg: Any) -> None:
    del f, e, cfg


REGIME_FILTERS: dict[str, Callable[[_Filters, Entry, Any], None]] = {
    "flow_ofi_thin_book": _f_ofi,
    "flow_queue_imbalance": _f_none,
    "flow_jump_followthrough": _f_jump,
    "vp_value_area_acceptance": _f_va,
    "vp_lvn_traversal": _f_lvn,
    "vp_ib_extension": _f_ib,
    "day_extreme_breakout": _f_brk,
    "flow_surge_momentum": _f_surge,
    "fp_unfinished_auction_return": _f_ua,
    "fp_delta_divergence_reversal": _f_div,
    "conf_absorption_at_naked_poc": _f_conf,
    "seas_intraday_momentum": _f_seas,
    "opt_oi_wall_break": _f_wall,
    "opt_writer_squeeze": _f_squeeze,
    "tf_trend_pullback": _f_trend,
    "mr_vwap_extension_reversion": _f_mr,
    # book setups: no registered regime filter beyond the book exclusions (exclusion_guard)
    "absorption_breakout": _f_none,
    "imbalance_at_extreme": _f_none,
    "divergence_reversal": _f_none,
    "trapped_reversal": _f_none,
    "sweep_reversal": _f_none,
    "retest_entry": _f_none,
}


def regime_filter(e: Entry, x: Mapping[str, Any], cfg: Any) -> list[str]:
    """The entry's ``regime_filter`` as code: the reasons it must not trade now (empty = clear)."""
    f = _Filters(x)
    REGIME_FILTERS[e.id](f, e, cfg)
    return list(f.blocks)


def eligibility(e: Entry, x: Mapping[str, Any], cfg: Any) -> list[str]:
    """AND of tier, block, and every regime filter. Empty = eligible."""
    if not e.entry_capable:
        return ["NOT_AN_ENTRY"]
    if e.tier not in TRADEABLE_TIERS:
        return [f"tier {e.tier}"]
    if e.blocked:
        return ["blocked by an open question"]
    return regime_filter(e, x, cfg)


@dataclass(frozen=True)
class Ranked:
    entry: Entry
    lcb: float | None
    mean: float | None
    n: int
    unproven: bool


def lcb_rank(entries: Sequence[Entry], oos_r: Mapping[str, Sequence[float]], z: float) -> list[Ranked]:
    """Rank by LCB, descending; UNPROVEN (LCB ≤ 0 or no record) after every proven strategy."""
    out = []
    for e in entries:
        xs = list(oos_r.get(e.id, ()))
        lcb = lower_conf_bound(xs, z)
        mean = sum(xs) / len(xs) if xs else None
        out.append(Ranked(e, lcb, mean, len(xs), lcb is None or lcb <= 0))
    return sorted(out, key=lambda r: (r.unproven, -(r.lcb if r.lcb is not None else -1e18), r.entry.id))


def designate_baseline(ranked: Sequence[Ranked]) -> tuple[str | None, str]:
    """§16.B: exactly one baseline — highest LCB at PAPER or above; else highest at CANDIDATE or above,
    marked UNPROVEN_BASELINE. With no LCB anywhere (no out-of-sample record) there is nothing to rank
    and no baseline: NO_BASELINE_EVIDENCE, never an arbitrary pick."""
    paper = [r for r in ranked if r.entry.tier in PAPER_OR_ABOVE and r.lcb is not None and r.lcb > 0]
    if paper:
        best = max(paper, key=lambda r: (r.lcb, r.entry.id))
        return best.entry.id, "BASELINE"
    cand = [r for r in ranked if r.entry.tier in CANDIDATE_OR_ABOVE and r.lcb is not None]
    if cand:
        best = max(cand, key=lambda r: (r.lcb, r.entry.id))
        return best.entry.id, "UNPROVEN_BASELINE"
    return None, "NO_BASELINE_EVIDENCE"


def ready_list(
    reg: Registry, x: Mapping[str, Any], cfg: Any, oos_r: Mapping[str, Sequence[float]], ts: str
) -> dict[str, Any]:
    """The §10.5 object. ``eligible`` ranked by LCB; ``ineligible_summary`` names the first block."""
    elig: list[tuple[Entry, list[str]]] = []
    inel: list[tuple[Entry, list[str]]] = []
    for e in reg.entry_capable():
        why = eligibility(e, x, cfg)
        (inel if why else elig).append((e, why))
    ranked = lcb_rank([e for e, _ in elig], oos_r, float(cfg.strat.LCB_Z))
    base_id, base_label = designate_baseline(lcb_rank(reg.entry_capable(), oos_r, float(cfg.strat.LCB_Z)))
    eligible = []
    rank = 0
    for r in ranked:
        rank += 0 if r.unproven else 1
        xs = list(oos_r.get(r.entry.id, ()))
        eligible.append(
            {
                "id": r.entry.id,
                "version": r.entry.content_hash,
                "state": r.entry.tier,
                "rank": None if r.unproven else rank,  # UNPROVEN is never ranked, so never rank 1 (§10.3)
                "lcb_r": r.lcb,
                "expectancy_r": r.mean,
                "n": len(xs),
                "direction": "BOTH",
                "relation": r.entry.auction_relation,
                "strike_rule": {"delta_band": list(r.entry.delta_band or ())},
                "exits": {"time_stop_min": r.entry.time_stop_min, "min_target_pts": r.entry.min_target_pts},
                "unproven": r.unproven,
                "paper_only": r.entry.tier not in ("LIVE_PROBATION", "LIVE"),
                "baseline": base_label if r.entry.id == base_id else None,
            }
        )
    notes = []
    if eligible and eligible[0]["unproven"]:
        notes.append("No proven strategy is eligible: every eligible entry is UNPROVEN (no out-of-sample record).")
    return {
        "desk": "STRATEGIES",
        "ts": ts,
        "registry_hash": reg.registry_hash,
        "n_trials": reg.n_trials,
        "regime_snapshot": {k: _v(x, k) for k in ("auction_state", "trend_regime", "profile_shape", "expiry_day")},
        "eligible": eligible,
        "ineligible_summary": [{"id": e.id, "blocked_by": why[0], "all": why} for e, why in inel],
        "baseline": {"id": base_id, "label": base_label},
        "notes": notes,
    }


@dataclass
class ReadyPublisher:
    """§10.4 cadence: regime change, session boundary, or at most once per ``READY_REFRESH_SEC``."""

    refresh_sec: float
    last_ts: float | None = None
    last_regime: tuple[Any, ...] | None = None
    last_session: str | None = None
    current: dict[str, Any] | None = field(default=None)

    def due(self, now_ts: float, regime: tuple[Any, ...], session: str) -> bool:
        if self.current is None or session != self.last_session or regime != self.last_regime:
            return True
        return self.last_ts is None or now_ts - self.last_ts >= self.refresh_sec

    def maybe_publish(
        self, now_ts: float, regime: tuple[Any, ...], session: str, build: Callable[[], dict[str, Any]]
    ) -> tuple[dict[str, Any] | None, bool]:
        if not self.due(now_ts, regime, session):
            return self.current, False
        self.current = build()
        self.last_ts, self.last_regime, self.last_session = now_ts, regime, session
        return self.current, True


def is_stale(published_ts: float | None, now_ts: float, stale_sec: float) -> bool:
    """§11.4: the Execution Desk ignores a list older than READY_STALE_SEC (or none at all)."""
    return published_ts is None or now_ts - published_ts > stale_sec
