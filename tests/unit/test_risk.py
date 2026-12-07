"""Risk Management Desk §12 acceptance tests (numbers in comments are the spec's own)."""

from __future__ import annotations

import datetime as dt
import itertools
from types import SimpleNamespace
from typing import Any

import pytest

from engine.risk import clearance as c
from engine.risk import halts as h
from engine.risk import ledger as lg
from engine.risk import limits as lm
from engine.risk import reconcile as rc
from engine.risk import sizing as sz
from shared.config import startup

OWNER = startup()  # config in force: owner AFFORD sizing, 15% daily, ₹50,000 paper capital
# The spec's own defaults (RISK §11) — the §12 acceptance tests are written against these.
_SPEC = {
    "SIZING_POLICY": "SPEC",
    "DAILY_LOSS_PCT": 0.04,
    "WEEKLY_LOSS_PCT": 0.08,
    "MONTHLY_LOSS_PCT": 0.12,
    "CASH_BUFFER_PCT": 0.2,
    "HARD_RISK_CAP_PCT": 0.03,
    "RISK_OVERRIDE_ACK": False,
    "MIN_RR": 1.5,
}  # fmt: skip  (RISK §11's 1.5; the owner runs 2.0 from 2026-12-07)
CFG = SimpleNamespace(risk=OWNER.risk.model_copy(update=_SPEC), exe=OWNER.exe)
T = dt.time


def cfg(**risk: Any) -> Any:
    return SimpleNamespace(risk=CFG.risk.model_copy(update=risk), exe=CFG.exe)


def req(**kw: Any) -> dict[str, Any]:
    base = {"proposal_id": "p1", "premium_per_lot": 9750.0, "max_loss_per_lot": 9750.0, "risk_per_lot": 3250.0,
            "round_trip_cost_per_lot": 100.0, "rr": 2.0, "strategy": "s1", "symbol": "NIFTY25D0925800CE",
            "type": "CE", "delta": 0.5, "ecs": 0.7, "premium": 150.0}  # fmt: skip
    base.update(kw)
    return base


def ctx(**kw: Any) -> c.Context:
    base: dict[str, Any] = {"mode": "PAPER", "now": T(11, 0), "session_open": T(9, 15), "session_end": T(15, 30),
                            "lot_size": 65, "underlying": 25750.0, "iv_atm": 0.12, "session_minutes": 375.0,
                            "ecs_min_eff": 0.62}  # fmt: skip
    base.update(kw)
    return c.Context(**base)


def desk(capital: float, mode: str = "PAPER") -> c.DeskState:
    return c.DeskState({mode: lg.Ledger.seed(mode, capital)})


# --- §1 base risk ---------------------------------------------------------------------------------


def test_01_derived_base_risk() -> None:
    assert sz.base_risk_pct(0.20, 12) == pytest.approx(0.0184, abs=1e-4)


def test_01a_prior_haircut_and_clustering() -> None:
    r = CFG.risk
    assert sz.loss_autocorr_adjust([1, 0] * 10, r).base_risk_pct == pytest.approx(0.0157, abs=1e-4)
    # §1.3A.2 table: k_eff = 12 × 1.2/0.8 = 18 → 1.23%
    assert sz.base_risk_pct(0.20, 12 * 1.2 / 0.8) == pytest.approx(0.0123, abs=1e-4)
    clustered = [0] * 50 + [1] * 50  # r₁ ≫ 0.1
    a = sz.loss_autocorr_adjust(clustered, r)
    assert "LOSSES_CLUSTERED" in a.flags
    assert a.base_risk_pct < sz.base_risk_pct(0.20, 12)
    alternating = [0, 1] * 50  # r₁ ≈ −1: would RAISE risk — not without the ACK
    b = sz.loss_autocorr_adjust(alternating, r)
    assert "ANTI_CLUSTERING_NOT_APPLIED" in b.flags
    assert b.base_risk_pct == pytest.approx(sz.base_risk_pct(0.2, 12))
    assert sz.autocorr_checkpoint(149) == 100
    assert sz.autocorr_checkpoint(150) == 150


def test_02_kelly_ceiling_binds_when_smaller() -> None:
    r = cfg().risk
    big = sz.base_risk([1, 0] * 60, 0.55, 4.0, 120, r)  # quarter-Kelly 10.9% > derived: derived used
    assert big.source == "DERIVED"
    assert big.kelly_ceiling == pytest.approx(0.25 * (0.55 * 4 - 0.45) / 4)
    thin = sz.base_risk([1, 0] * 60, 0.30, 2.5, 120, r)  # f* = 0.02, quarter = 0.5% < derived
    assert thin.source == "KELLY"
    assert thin.pct == pytest.approx(0.005)


def test_03_negative_edge_is_zero_not_smaller() -> None:
    b = sz.base_risk([0, 1] * 60, 0.25, 2.0, 120, CFG.risk)
    assert b.pct == 0.0
    assert "NEGATIVE_EXPECTANCY" in b.flags


# --- §6 goal ------------------------------------------------------------------------------------


def test_04_goal_multiplier_never_above_one_exhaustive() -> None:
    no_taper = cfg(TAPER_ENABLED=False).risk
    assert lm.goal_mult(0.10, 2, no_taper) == 1.0
    for prog, days, taper, ach in itertools.product([x / 20 for x in range(-20, 61)], range(25), [True, False],
                                                     [0.0, 0.3, 5.0]):  # fmt: skip
        assert 0.0 <= lm.goal_mult(prog, days, cfg(TAPER_ENABLED=taper, GOAL_ACHIEVED_MULT=ach).risk) <= 1.0


def test_05_goal_achieved_stops() -> None:
    st = desk(2_000_000)
    st.goal_mult["PAPER"] = lm.goal_mult(1.0, 10, CFG.risk)
    assert c.clearance_respond(req(), st, ctx(), CFG)["reason"] == "GOAL_ACHIEVED_STOP"


def test_06_infeasible_goal_publishes_both_remedies() -> None:
    f = lm.goal_feasibility(60_000, 300_000, 0.3, 0.0184, 12)
    assert f.classification == "INFEASIBLE"
    assert f.ratio == pytest.approx(3.0, rel=0.02)
    assert f.capital_required_for_goal == pytest.approx(909_000, rel=0.01)
    assert f.feasible_goal_at_current_capital == pytest.approx(19_800, rel=0.01)


def test_07_month_end_taper_caps_never_raises() -> None:
    assert lm.goal_mult(0.40, 3, CFG.risk) == 0.5
    assert lm.goal_mult(0.40, 4, CFG.risk) == 1.0


def test_08_behind_on_goal_is_selectivity_not_size() -> None:
    g = lm.goal_progress(5_000, 60_000, 10, 60, CFG.risk)  # pace 0.5 at a sixth of the month
    assert g.selectivity_bump
    assert g.pace == pytest.approx(0.5)
    assert lm.goal_mult(g.progress_pct, 15, CFG.risk) == 1.0


# --- §5 performance -----------------------------------------------------------------------------


def test_09_performance_asymmetry() -> None:
    r = CFG.risk
    up, why = lm.performance_mult(1.0, lm.WeekResult(3.0, 5, False), False, 40, 0.01, 0.2, False, r)
    assert up == pytest.approx(1.10)
    assert why == "PROFITABLE_WEEK_STEP_UP"
    assert lm.performance_mult(1.0, lm.WeekResult(-2.0, 5, False), False, 40, 0.01, 0.2, False, r)[0] == pytest.approx(
        0.7
    )
    assert lm.performance_mult(0.7, lm.WeekResult(-2.0, 5, False), True, 40, 0.01, 0.2, False, r)[0] == 0.4
    assert lm.performance_mult(1.5, lm.WeekResult(3.0, 5, False), False, 40, 0.01, 0.2, False, r)[0] == 1.5


def test_10_scale_up_gated_below_min_sample() -> None:
    m, why = lm.performance_mult(1.0, lm.WeekResult(3.0, 5, False), False, 20, 0.01, 0.2, False, CFG.risk)
    assert m == 1.0
    assert why.startswith("SCALE_UP_GATED")
    assert "SAMPLE" in why


# --- §4 sizing ----------------------------------------------------------------------------------


def _size(r: dict[str, Any], capital: float, room: float = 1e12, **kw: Any) -> sz.SizeResult:
    base = sz.BaseRisk(0.0184, 0.0184, None, "DERIVED", sz.loss_autocorr_adjust([], CFG.risk), ())
    led = lg.Ledger.seed("PAPER", capital)
    return sz.size_lots(r, base, kw.get("mult", sz.Multipliers()), sz.Room(room, 1e12, 1e12), led.sizing_base(CFG.risk),
                        led.deployable_cash(CFG.risk), 0, 0.0, 0, 0.62, 65, CFG)  # fmt: skip


def test_11_sizing_uses_max_loss() -> None:
    s = _size(req(max_loss_per_lot=11_250.0, risk_per_lot=3_940.0, premium_per_lot=11_250.0), 2_000_000)
    assert s.lots == 3  # floor(36,800 / 11,250); on 3,940 it would be 9


def test_12_capital_insufficient_message() -> None:
    s = _size(req(), 300_000)
    assert s.lots == 0
    assert s.reason == "CAPITAL_INSUFFICIENT"
    assert s.message.startswith("CAPITAL_INSUFFICIENT: one lot costs ₹9,750 (premium ₹150 × 65), exceeding the "
                                "per-trade budget of ₹5,520 (1.84% of ₹3,00,000)")  # fmt: skip
    assert "strike" not in s.message.lower()


def test_13_and_34_daily_room_caps_size() -> None:
    s = _size(req(max_loss_per_lot=1_000.0, premium_per_lot=1_000.0), 2_000_000, room=2_000.0)
    assert s.risk_budget == 2_000.0
    assert s.max_loss_if_filled <= 2_000.0
    assert s.binding == "daily_room"
    z = _size(req(), 2_000_000, room=2_000.0)
    assert z.lots == 0
    assert z.reason == "DAILY_LIMIT_REACHED"


def test_granularity_table_rows() -> None:
    assert [_size(req(), k).lots for k in (300_000, 530_000, 1_000_000, 2_000_000, 5_000_000)] == [0, 1, 1, 3, 9]


def test_conviction_inert_until_calibrated_and_span_guard() -> None:
    assert sz.conviction_mult(0.9, 0.62, 10, CFG.risk).flags == ("CONVICTION_SIZING_INERT",)
    cal = cfg(ECS_CALIBRATED=True).risk
    assert sz.conviction_mult(0.9, 0.62, 2, cal).size_mult == 1.0
    assert sz.conviction_mult(0.9, 0.82, 10, cal).flags == ("CONVICTION_SPAN_DEGENERATE",)  # span −0.02
    assert sz.conviction_mult(0.71, 0.62, 10, cal).size_mult == pytest.approx(0.5)
    assert sz.conviction_mult(0.95, 0.62, 10, cal).size_mult == 1.0


def test_rr_net_and_disagreement() -> None:
    r = CFG.risk
    assert (
        sz.rr_validate(req(rr=1.6, risk_per_lot=1000.0, round_trip_cost_per_lot=120.0), r).reason == "RR_BELOW_MINIMUM"
    )
    own = sz.rr_validate(req(rr=3.0, entry_underlying=25800, target_underlying=25860, stop_underlying=25770), r)
    assert "RR_DISAGREE" in own.flags
    assert own.rr_checked == pytest.approx(2.0)


# --- §7 limits ----------------------------------------------------------------------------------


def test_14_drawdown_tiers_with_hysteresis() -> None:
    r = CFG.risk
    m = lm.drawdown_mult(0.12, 1.0, r)
    assert m == 0.5
    assert lm.drawdown_mult(0.095, m, r) == 0.5
    assert lm.drawdown_mult(0.079, m, r) == 0.75
    assert lm.drawdown_mult(0.20, 0.25, r) == 0.0


def test_33_two_full_losses_end_the_day() -> None:
    st = desk(500_000)
    led = st.ledgers["PAPER"]
    for i in range(2):
        led.close(lg.ClosedTrade(f"t{i}", "PAPER", -9_200.0, 3_000.0, 9_750.0))
    resp = c.clearance_respond(req(), st, ctx(), CFG)
    assert resp["approved_lots"] == 0
    assert resp["reason"] == "DAILY_LIMIT_REACHED"
    assert resp["limits_remaining"]["daily"] == pytest.approx(1_600.0)


def test_loss_limit_override_needs_ack() -> None:
    assert lm.loss_limits(100, 100, 100, cfg(DAILY_LOSS_PCT=0.06).risk).daily == pytest.approx(4.0)
    assert lm.loss_limits(100, 100, 100, cfg(DAILY_LOSS_PCT=0.06, RISK_OVERRIDE_ACK=True).risk).daily == pytest.approx(
        6.0
    )
    assert lm.loss_limits(100, 100, 100, cfg(DAILY_LOSS_PCT=0.03).risk).daily == pytest.approx(3.0)


def test_35_36_37_giveback() -> None:
    r = CFG.risk
    g = lm.Giveback()
    assert not g.update(0.032, r)
    assert g.update(0.016, r)
    g2 = lm.Giveback()
    assert not g2.update(0.015, r)
    assert not g2.update(0.0, r)
    lim = lm.loss_limits(100_000, 100_000, 100_000, r)  # profits do not buy risk: measured from SOD
    assert lim.daily == pytest.approx(4_000.0)


def test_38_39_drift() -> None:
    r = CFG.risk
    assert lm.drift_escalation(7, 0.3, r) == "SCALPING_DRIFT"
    assert lm.drift_escalation(5, -0.1, r) == "SCALPING_CHURN"


def test_consecutive_losses() -> None:
    assert lm.consecutive_loss_state([1, 0, 0, 0], CFG.risk) == "CONSECUTIVE_LOSS_WARN"
    assert lm.consecutive_loss_state([0] * 5, CFG.risk) == "CONSECUTIVE_LOSS"


# --- §9 reconciliation ----------------------------------------------------------------------------


def _recon(internal: dict[str, int], broker: dict[str, int], orders: list[dict[str, Any]]) -> rc.ReconResult:
    return rc.reconcile_3way("LIVE", internal, broker, orders, {"A": 100.0}, (1000.0, 1000.0), (0.0, 0.0), 65,
                             CFG.risk)  # fmt: skip


def test_15_one_lot_mismatch_refuses_then_kills() -> None:
    r = _recon({"A": 130}, {"A": 65}, [{"symbol": "A", "qty": 65, "trigger": 100.0}])
    assert not r.clean
    assert "POSITION_MISMATCH:A" in r.failures
    loop = rc.ReconLoop()
    assert loop.step(r) == ["REFUSE_ALL", "REQUERY"]
    assert loop.step(r) == ["REFUSE_ALL", "KILL_SWITCH"]


def test_16_unauthorised_position_is_folded_in() -> None:
    r = _recon({}, {"B": 65}, [{"symbol": "B", "qty": 65, "trigger": 50.0}])
    assert r.unauthorised == ("B",)
    assert r.clean
    assert rc.ReconLoop().step(r) == ["FOLD_UNAUTHORISED"]


def test_stop_divergence_and_orphans_and_paper() -> None:
    assert _recon({"A": 65}, {"A": 65}, [{"symbol": "A", "qty": 65, "trigger": 99.0}]).stop_divergence == ("A",)
    assert "ORPHAN_PROTECTIVE:A" in _recon({}, {}, [{"symbol": "A", "qty": 65, "trigger": 100.0}]).failures
    assert rc.reconcile_3way("PAPER", {"A": 1}, None, None, {}, (0, None), (0, None), 65, CFG.risk).clean


# --- §8 clearance ---------------------------------------------------------------------------------


def test_17_kill_switch_refuses_everything_and_does_not_self_clear() -> None:
    st = desk(2_000_000)
    assert c.clearance_respond(req(), st, ctx(kill_switch=True), CFG)["reason"] == "KILL_SWITCH_ACTIVE"
    b = st.books["PAPER"]
    b.impose("KILL_SWITCH", 1, "t", "owner", CFG.risk)
    assert b.on_session_open(2, "t") == []
    assert not b.capital_read_ok(2, "t")
    assert c.clearance_respond(req(), st, ctx(), CFG)["reason"] == "KILL_SWITCH_ACTIVE"
    assert b.owner_clear("KILL_SWITCH", 2, "t", "owner lifted")


def test_18_determinism() -> None:
    st = desk(2_000_000)
    first = c.canonical(c.clearance_respond(req(), st, ctx(), CFG))
    assert all(c.canonical(c.clearance_respond(req(), st, ctx(), CFG)) == first for _ in range(1000))


def test_19_no_addition_to_losers() -> None:
    st = desk(2_000_000)
    pos = [{"symbol": "NIFTY25D0925800CE", "type": "CE", "lots": 1, "delta": 0.5, "unrealised": -500.0,
            "max_loss": 9750.0}]  # fmt: skip
    r = c.clearance_respond(req(), st, ctx(open_positions=pos), CFG)
    assert r["approved_lots"] == 0
    assert "NO_ADDITION_TO_LOSER" in r["flags"]


def test_20_timeout_is_refusal() -> None:
    assert c.timed_out({"approved_lots": 1}, 1501, CFG) is None
    assert c.timed_out(None, 10, CFG) is None
    assert c.timed_out({"approved_lots": 1}, 100, CFG) == {"approved_lots": 1}


def test_21_no_configuration_blocking() -> None:
    r = c.clearance_respond(req(), desk(2_000_000), ctx(), CFG)
    assert r["reason"] == "APPROVED"
    assert r["approved_lots"] == 1  # bootstrap 0.5% of ₹20 L = ₹10,000
    assert r["limits_remaining"]["daily"] == pytest.approx(80_000.0)
    assert "SAMPLE_INSUFFICIENT" in r["flags"]


def test_full_breakdown_on_refusal_and_blackout() -> None:
    r = c.clearance_respond(req(), desk(2_000_000), ctx(now=T(9, 20)), CFG)
    assert r["reason"] == "BLACKOUT_WINDOW"
    assert set(r) >= {"multipliers", "limits_remaining", "rr_checked", "flags"}
    assert c.clearance_respond(req(), desk(2_000_000), ctx(now=T(15, 10)), CFG)["reason"] == "BLACKOUT_WINDOW"


def test_unevaluable_exposure_blocks() -> None:
    assert "EXPOSURE_UNEVALUABLE" in c.clearance_respond(req(), desk(2_000_000), ctx(iv_atm=None), CFG)["flags"]


def test_ledgers_never_mix() -> None:
    st = c.DeskState({"PAPER": lg.Ledger.seed("PAPER", 2_000_000), "LIVE": lg.Ledger.seed("LIVE", 2_000_000)})
    st.books["PAPER"].impose("DAILY_LOSS", 1, "t", "", CFG.risk)
    assert c.clearance_respond(req(), st, ctx(mode="LIVE"), CFG)["reason"] == "APPROVED"
    st.books["PAPER"].impose("MAX_DRAWDOWN", 1, "t", "", CFG.risk)  # a hard halt on either halts both
    assert c.clearance_respond(req(), st, ctx(mode="LIVE"), CFG)["reason"] == "DRAWDOWN_HALT"
    with pytest.raises(ValueError, match="never mix"):
        st.ledgers["LIVE"].close(lg.ClosedTrade("x", "PAPER", 1.0, 1.0, 1.0))


# --- §2.3 capital --------------------------------------------------------------------------------


def test_22_capital_override_direction() -> None:
    assert lg.capital_read(300_000, None, None, cfg(CAPITAL_OVERRIDE=400_000).risk).capital == 300_000
    assert lg.capital_read(300_000, None, None, cfg(CAPITAL_OVERRIDE=200_000).risk).capital == 200_000


def test_23_capital_unreadable() -> None:
    r = CFG.risk
    assert lg.capital_read(None, 300_000, 5, r).source == "LAST_GOOD"
    assert lg.capital_read(None, 300_000, 30, r).source == "UNKNOWN"
    b = h.HaltBook()
    b.impose("CAPITAL_UNKNOWN", 1, "t", "", r)
    assert b.any_hard()
    assert b.capital_read_ok(1, "t")
    assert not b.active


# --- §7.7 resume -----------------------------------------------------------------------------------

NOW = dt.datetime(2026, 12, 10, 10, 0)


def _assess(score: float = 0.7, sideways: bool = False, age_min: float = 5) -> dict[str, Any]:
    return {"request": "RESUME", "halt_id": "h", "assessed_at": (NOW - dt.timedelta(minutes=age_min)).isoformat(),
            "favourability_score": score, "inputs": {"options": {"sideways_detector": sideways}}}  # fmt: skip


def test_24_25_soft_resume_after_cooling_at_half_size() -> None:
    b = h.HaltBook()
    b.impose("WEEKLY_LOSS", 10, "t", "", CFG.risk)
    code, why = b.resume_request("WEEKLY_LOSS", _assess(), 12, NOW, True, 0.05, CFG.risk)
    assert code == "COOLING_PERIOD_ACTIVE"
    assert why.startswith("1 sessions remaining")
    assert b.resume_request("WEEKLY_LOSS", _assess(), 13, NOW, True, 0.05, CFG.risk)[0] == "RESUME_APPROVED"
    assert b.resume_mult() == 0.5
    for _ in range(5):
        b.on_trade_closed()
    assert b.resume_mult() == 1.0  # test 30: no residue


def test_26_27_28_score_alone_insufficient() -> None:
    b = h.HaltBook()
    b.impose("ADVERSE_REGIME", 1, "t", "", CFG.risk)
    assert b.resume_request("ADVERSE_REGIME", _assess(0.9, True), 3, NOW, True, 0, CFG.risk)[0] == "SIDEWAYS_DETECTED"
    assert (
        b.resume_request("ADVERSE_REGIME", _assess(0.9, age_min=31), 3, NOW, True, 0, CFG.risk)[0] == "ASSESSMENT_STALE"
    )
    assert b.resume_request("ADVERSE_REGIME", _assess(0.5), 3, NOW, True, 0, CFG.risk)[0] == "SCORE_BELOW_MINIMUM"
    assert b.resume_request("ADVERSE_REGIME", _assess(0.9), 3, NOW, False, 0, CFG.risk)[0] == "RECONCILIATION_UNCLEAN"
    assert b.resume_request("ADVERSE_REGIME", _assess(0.9), 3, NOW, True, 0.13, CFG.risk)[0] == "DRAWDOWN_TOO_DEEP"
    hb = h.HaltBook()
    hb.impose("MAX_DRAWDOWN", 1, "t", "", CFG.risk)
    hb.impose("ADVERSE_REGIME", 1, "t", "", CFG.risk)
    assert hb.resume_request("ADVERSE_REGIME", _assess(1.0), 9, NOW, True, 0, CFG.risk)[0] == "HARD_HALT_ACTIVE"


def test_29_rehalt_escalation() -> None:
    b = h.HaltBook()
    r = CFG.risk
    b.impose("CONSECUTIVE_LOSS", 1, "t", "", r)
    assert b.resume_request("CONSECUTIVE_LOSS", _assess(), 3, NOW, True, 0, r)[0] == "RESUME_APPROVED"
    second = b.impose("CONSECUTIVE_LOSS", 5, "t", "", r)
    assert second.cooling == 4
    assert not second.hard
    assert b.resume_request("CONSECUTIVE_LOSS", _assess(), 9, NOW, True, 0, r)[0] == "RESUME_APPROVED"
    assert b.resume_mult() == 0.25
    third = b.impose("CONSECUTIVE_LOSS", 11, "t", "", r)
    assert third.hard
    assert third.detail.startswith("ESCALATED_TO_HARD_HALT")


def test_31_halts_never_liquidate() -> None:
    b = h.HaltBook()
    b.impose("DAILY_LOSS", 1, "t", "", CFG.risk)
    assert {e["event"] for e in b.log} == {"IMPOSE"}  # the book has no liquidation path at all
    assert b.on_session_open(2, "t") == ["DAILY_LOSS"]


def test_32_no_trade_cap() -> None:
    st = desk(2_000_000)
    led = st.ledgers["PAPER"]
    for i in range(15):
        assert c.clearance_respond(req(proposal_id=f"p{i}"), st, ctx(), CFG)["approved_lots"] == 1
        led.close(lg.ClosedTrade(f"t{i}", "PAPER", 100.0, 3_250.0, 9_750.0))


def test_expectancy_and_ci() -> None:
    e = lg.expectancy([2.0, -1.0, -1.0, 3.0, -1.0], [1.0] * 5, 30)
    assert e.win_rate == pytest.approx(0.4)
    assert e.payoff == pytest.approx(2.5)
    assert e.expectancy_r == pytest.approx(0.4 * 2.5 - 0.6)
    assert not e.sample_ok
    assert e.win_rate_ci is not None
    assert e.win_rate_ci[0] < 0.4 < e.win_rate_ci[1]


def test_simulation_harness_never_breaches_max_dd_or_goal_ceiling() -> None:
    """§14 deliverable: replay adverse trade sequences through the full chain — drawdown never passes
    MAX_TOLERABLE_DD and the goal multiplier never exceeds 1.0. Every loss is the FULL premium."""
    import random

    r = CFG.risk
    for seed in range(40):
        rnd = random.Random(seed)
        p_win = rnd.choice([0.2, 0.3, 0.38])
        led = lg.Ledger.seed("PAPER", 5_000_000)
        dd_prev: float | None = None
        base = sz.BaseRisk(sz.base_risk_pct(0.2, 12), 0.0184, None, "DERIVED", sz.loss_autocorr_adjust([], r), ())
        for i in range(600):
            dd_prev = lm.drawdown_mult(led.drawdown, dd_prev, r)
            room_dd = max(0.0, 0.2 * led.peak_equity - (led.peak_equity - led.equity_current))
            g = lm.goal_mult(rnd.uniform(-1, 2), rnd.randint(0, 22), r)
            assert g <= 1.0
            s = sz.size_lots(req(), base, sz.Multipliers(1.5, g, dd_prev), sz.Room(1e12, 1e12, 1e12, room_dd),
                             led.sizing_base(r), led.deployable_cash(r), 0, 0.0, 0, 0.62, 65, CFG)  # fmt: skip
            if s.lots == 0:
                continue
            pnl = s.lots * 9_750.0 * (2.5 if rnd.random() < p_win else -1.0)
            led.close(lg.ClosedTrade(f"t{i}", "PAPER", pnl, s.lots * 3_250.0, s.lots * 9_750.0))
            assert led.drawdown <= 0.2 + 1e-9, (seed, i, led.drawdown)


# --- owner AFFORD policy (2026-12-02 23:14) ---------------------------------------------------------


def _afford(capital: float, room: float = 1e12, **kw: Any) -> sz.SizeResult:
    led = lg.Ledger.seed("PAPER", capital)
    base = sz.BaseRisk(0.005, 0.0184, None, "BOOTSTRAP", sz.loss_autocorr_adjust([], OWNER.risk), ())
    return sz.size_lots(req(**kw), base,
                        sz.Multipliers(), sz.Room(room, 1e12, 1e12), led.sizing_base(OWNER.risk),
                        led.deployable_cash(OWNER.risk), 0, 0.0, 0, 0.62, 65, OWNER)  # fmt: skip


def test_owner_config_in_force() -> None:
    r = OWNER.risk
    assert r.SIZING_POLICY == "AFFORD"
    assert r.PAPER_CAPITAL == 50_000
    assert lm.loss_limits(50_000, 50_000, 50_000, r).daily == pytest.approx(7_500.0)
    assert lg.ledger_capital("PAPER", 0.18, None, None, r).capital == 50_000
    assert lg.ledger_capital("LIVE", 0.18, None, None, r).capital == pytest.approx(0.18)


def test_afford_buys_what_the_balance_pays_for() -> None:
    # 10% of available capital kept for the stop-loss, 90% buys lots (owner 2026-12-02 23:43)
    assert _afford(20_000, risk_per_lot=900.0, round_trip_cost_per_lot=60.0).lots == 1  # ₹18,000 / ₹9,810
    assert _afford(22_000, risk_per_lot=900.0, round_trip_cost_per_lot=60.0).lots == 2  # ₹19,800 / ₹9,810
    assert _afford(50_000, risk_per_lot=900.0, round_trip_cost_per_lot=60.0).lots == 4  # ₹45,000 / ₹9,810


def test_afford_caps_stop_loss_at_ten_percent() -> None:
    s = _afford(50_000, risk_per_lot=3_250.0, round_trip_cost_per_lot=100.0)  # ₹5,000 cap / ₹3,350 → 1 lot
    assert s.lots == 1
    z = _afford(20_000, risk_per_lot=3_250.0, round_trip_cost_per_lot=100.0)  # ₹2,000 cap < ₹3,350
    assert z.lots == 0
    assert z.reason == "CAPITAL_INSUFFICIENT"
    assert "10%" in z.message


def test_afford_respects_daily_room_and_cash() -> None:
    assert _afford(50_000, room=500.0, risk_per_lot=900.0).reason == "DAILY_LIMIT_REACHED"
    c0 = _afford(9_000, risk_per_lot=100.0)
    assert c0.reason == "CAPITAL_INSUFFICIENT"
    assert "available" in c0.message


def test_afford_end_to_end_clearance() -> None:
    cap = lg.ledger_capital("PAPER", 0.18, None, None, OWNER.risk).capital
    assert cap is not None
    st = c.DeskState({"PAPER": lg.Ledger.seed("PAPER", cap)})
    r = req(risk_per_lot=900.0, round_trip_cost_per_lot=60.0, rr=2.2)  # net of costs ≥ the owner's 1:2
    resp = c.clearance_respond(r, st, ctx(), OWNER)
    # the Execution §6.2C.3 net-delta cap binds: 1σ over 40 min (~64 pts at IV 12%) on 5 ATM lots would lose
    # ~₹10,300, more than the ₹7,500 daily limit — so 3 lots
    assert resp["reason"] == "APPROVED"
    assert resp["approved_lots"] == 3
    assert "NET_DELTA_CAP" in resp["flags"]
    calm = c.clearance_respond(r, st, ctx(iv_atm=0.07), OWNER)
    assert calm["approved_lots"] == 4  # ₹45,000 spendable after the 10% stop-loss reserve
    assert "SIZING_POLICY_AFFORD" in resp["flags"]
