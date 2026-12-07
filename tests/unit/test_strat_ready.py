"""BUILD_PLAN 9.2 / 9.3 — ready list, LCB ranking, conflicts, exclusions, size modifiers, exit plans.

Strategies Desk §15 tests 16–23d; Execution §3.A.1b–c.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from engine.strat.guards import (
    Candidate,
    conflicting_triggers,
    exclusion_guard,
    npoc_target,
    resolve_relation,
    size_modifiers,
    strategy_exit_plan,
    time_stop,
)
from engine.strat.ready import (
    ReadyPublisher,
    designate_baseline,
    eligibility,
    is_stale,
    lcb_rank,
    ready_list,
)
from engine.strat.registry import Registry, load_registry
from shared.config import startup

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


@pytest.fixture(scope="module")
def reg() -> Registry:
    return load_registry(15, 15)


@pytest.fixture(scope="module")
def cfg() -> Any:
    return startup()


def _series(mean: float, sd: float, n: int) -> list[float]:
    """n values with exactly this mean and sample sd (alternating ±)."""
    import math

    half = sd * math.sqrt((n - 1) / n)
    return [mean + (half if i % 2 else -half) for i in range(n)] if n % 2 == 0 else [mean] * n


def test_lcb_ranks_evidence_over_a_lucky_mean(reg: Registry) -> None:
    """Test 16: A (n 15, 0.50R) below B (n 100, 0.30R) at sd 2.0."""
    a, b = reg.get("vp_lvn_traversal"), reg.get("vp_ib_extension")
    import statistics

    xa = [0.5 + 2.0 * (1 if i % 2 else -1) for i in range(15)]
    xa = [v - statistics.fmean(xa) + 0.5 for v in xa]
    xa = [0.5 + (v - 0.5) * 2.0 / statistics.stdev(xa) for v in xa]
    xb = _series(0.30, 2.0, 100)
    out = lcb_rank([a, b], {a.id: xa, b.id: xb}, 1.0)
    assert out[0].entry.id == b.id
    assert out[0].lcb == pytest.approx(0.100, abs=1e-3)
    assert out[1].lcb == pytest.approx(-0.016, abs=1e-3)
    assert out[1].unproven


def test_unproven_is_never_rank_one(reg: Registry, cfg: Any) -> None:
    """Test 17: with no out-of-sample record every eligible entry is UNPROVEN and unranked."""
    x = _clear_inputs()
    rl = ready_list(reg, x, cfg, {}, "t")
    assert rl["eligible"], rl["ineligible_summary"]
    assert all(e["unproven"] and e["rank"] is None for e in rl["eligible"])
    assert rl["baseline"] == {"id": None, "label": "NO_BASELINE_EVIDENCE"}
    assert rl["n_trials"] == 31


def test_eligibility_is_an_and_naming_the_failing_precondition(reg: Registry, cfg: Any) -> None:
    """Test 18: four of five clear → ineligible, the failing one named. Null blocks."""
    e = reg.get("flow_ofi_thin_book")
    x = _clear_inputs()
    assert eligibility(e, x, cfg) == []
    # a D-shaped day trades half lots instead of blocking (owner 2026-12-06), so no longer a precondition
    assert eligibility(e, {**x, "profile_shape": "D"}, cfg) == []
    assert eligibility(e, {**x, "opening_blackout": True, "minutes_since_open": 1.0}, cfg) == ["opening blackout"]
    assert eligibility(e, {**x, "unclassified_pct": None}, cfg) == ["UNKNOWN unclassified_pct"]
    assert eligibility(reg.get("flow_queue_imbalance"), x, cfg) == ["tier IDEA"]
    assert eligibility(reg.get("opt_vrp_timing"), x, cfg) == ["NOT_AN_ENTRY"]


def test_refresh_cadence_and_staleness() -> None:
    """Tests 19–20."""
    p = ReadyPublisher(60.0)
    n = 0

    def build() -> dict[str, Any]:
        nonlocal n
        n += 1
        return {"n": n}

    assert p.maybe_publish(0.0, ("A",), "d1", build)[1]
    assert not p.maybe_publish(59.0, ("A",), "d1", build)[1]
    assert p.maybe_publish(30.0, ("B",), "d1", build)[1]  # regime change publishes at once
    assert p.maybe_publish(90.0, ("B",), "d1", build)[1]
    assert p.maybe_publish(91.0, ("B",), "d2", build)[1]  # session boundary
    assert is_stale(0.0, 301.0, 300.0)
    assert not is_stale(0.0, 300.0, 300.0)
    assert is_stale(None, 1.0, 300.0)


def _cand(sid: str, d: str, rank: int | None = None) -> Candidate:
    return Candidate(sid, d, "WITH", "WITH", 25000.0, "t", rank=rank)


def test_opposite_triggers_are_an_explicit_no_trade() -> None:
    """Test 21."""
    r = conflicting_triggers([_cand("a", "CE", 1), _cand("b", "PE", 2)])
    assert r.conflict
    assert r.candidates == ()
    assert r.log[0].startswith("STRATEGY_CONFLICT")


def test_opposite_triggers_follow_a_leaning_market_read() -> None:
    """Owner 2026-12-07 15:30: a fade firing against a trend at the same evaluation no longer kills both."""
    r = conflicting_triggers([_cand("a", "CE", 1), _cand("b", "PE", 2)], 0.45)
    assert not r.conflict
    assert [c.strategy_id for c in r.candidates] == ["a"]  # the PE side dropped
    assert r.log[0].startswith("STRATEGY_CONFLICT_RESOLVED")
    assert conflicting_triggers([_cand("a", "CE", 1), _cand("b", "PE", 2)], -0.3).candidates[0].strategy_id == "b"
    assert conflicting_triggers([_cand("a", "CE", 1), _cand("b", "PE", 2)], 0.1).conflict  # undecided


def test_agreeing_triggers_are_one_trade() -> None:
    """Test 22: one candidate, the higher-ranked; agreement is context, never size."""
    r = conflicting_triggers([_cand("b", "CE", 2), _cand("a", "CE", 1)])
    assert not r.conflict
    assert [c.strategy_id for c in r.candidates] == ["a", "b"]  # lead first; each keeps its own plan (2026-12-07)
    assert r.agreeing == ("b",)


def test_baseline_designation(reg: Registry) -> None:
    """Tests 23a–b: highest LCB at PAPER or above; else UNPROVEN_BASELINE from CANDIDATE or above."""
    es = [reg.get("vp_lvn_traversal"), reg.get("vp_ib_extension")]
    ranked = lcb_rank(es, {es[0].id: _series(0.3, 2.0, 100), es[1].id: _series(0.1, 2.0, 100)}, 1.0)
    assert designate_baseline(ranked) == ("vp_lvn_traversal", "UNPROVEN_BASELINE")  # both HYPOTHESIS tier


def test_per_trade_relation_resolves_against_the_auction() -> None:
    assert resolve_relation("PER_TRADE", "CE", "IMBALANCE_UP") == "WITH"
    assert resolve_relation("PER_TRADE", "CE", "IMBALANCE_DOWN") == "AGAINST"
    assert resolve_relation("PER_TRADE", "PE", "BALANCE") is None
    assert resolve_relation("AGAINST", "CE", None) == "AGAINST"


def test_exclusions_block_and_null_blocks(reg: Registry, cfg: Any) -> None:
    c = _cand("flow_ofi_thin_book", "CE")
    x = _clear_inputs()
    assert exclusion_guard(c, x, reg, cfg) == []
    late = {**x, "expiry_day": True, "now_ist": dt.datetime(2026, 12, 8, 14, 0, tzinfo=IST)}
    assert any("EXPIRY_CUTOFF_TIME" in b for b in exclusion_guard(c, late, reg, cfg))
    assert any("high_iv_percentile_entry" in b for b in exclusion_guard(c, {**x, "effective_ivp": 80.0}, reg, cfg))
    jump = _cand("flow_jump_followthrough", "CE")
    assert exclusion_guard(jump, {**x, "effective_ivp": 95.0}, reg, cfg) == []  # expanding IV is the thesis
    assert any("D-shaped" in b for b in exclusion_guard(c, {**x, "profile_shape": "D"}, reg, cfg))
    va = Candidate("vp_value_area_acceptance", "CE", "WITH", "WITH", 25210.0, "t")
    assert exclusion_guard(va, {**x, "profile_shape": "D", "prior_vah": 25200.0, "prior_val": 25000.0}, reg, cfg) == []
    div = _cand("divergence_reversal", "CE")
    assert any("divergence_in_strong_trend" in b for b in exclusion_guard(div, {**x, "adx": 31.0}, reg, cfg))
    assert any("unknown" in b for b in exclusion_guard(c, {**x, "trend_regime": None}, reg, cfg))
    assert any("stand down" in b for b in exclusion_guard(c, {**x, "setup_failures_today": 3}, reg, cfg))


def test_size_modifiers(reg: Registry) -> None:
    c = _cand("flow_ofi_thin_book", "CE")
    assert size_modifiers(c, {"vrp_pctile": 75.0}, reg).mult == 0.5
    assert size_modifiers(c, {"vrp_pctile": 74.0}, reg).mult == 1.0
    blocked = size_modifiers(c, {"vrp_pctile": None}, reg)
    assert blocked.blocked
    assert blocked.mult is None


def test_exit_plan_floors_and_targets(reg: Registry, cfg: Any) -> None:
    e = reg.get("seas_intraday_momentum")
    plan = strategy_exit_plan(_cand(e.id, "CE"), e, cfg)
    assert plan is not None
    assert plan["clock_exit"] == "15:10"
    assert plan["time_stop_min"] == 25.0
    assert plan["delta_band"] == [0.45, 0.65]
    assert plan["min_target_pts"] == 15.0
    m = reg.get("vp_naked_poc_magnet")
    naked = [{"price": 25030.0, "age_sessions": 2}, {"price": 25020.0, "age_sessions": 1}]
    assert npoc_target("CE", 25000.0, naked, 40.0, m) == 25030.0  # the 1-session POC is too young
    t0 = dt.datetime(2026, 12, 3, 10, 0, tzinfo=IST)
    assert time_stop(t0, t0 + dt.timedelta(minutes=25), plan, paid=False) is True
    assert time_stop(t0, t0 + dt.timedelta(minutes=24), plan, paid=False) is False
    assert time_stop(t0, t0 + dt.timedelta(minutes=40), plan, paid=None) is None


def _clear_inputs() -> dict[str, Any]:
    """Every regime filter clear for flow_ofi_thin_book; the rest stay NOT_BUILT unless set."""
    return {
        "now_ist": dt.datetime(2026, 12, 3, 11, 0, tzinfo=IST),
        "minutes_since_open": 105.0,
        "session_minutes_remaining": 270.0,
        "unclassified_pct": 0.02,
        "profile_shape": "P",
        "expiry_day": False,
        "max_pain": 25000.0,
        "effective_ivp": 40.0,
        "suspended_strategies": frozenset(),
        "trend_regime": "TREND",
        "setup_failures_today": 0,
        "adx": 22.0,
    }
