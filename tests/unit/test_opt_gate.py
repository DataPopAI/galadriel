"""Options §5.8–§10 — tests 3, 6, 7, 9–13, 15, 23 and the cost model."""

from __future__ import annotations

import datetime as dt

import pytest

from engine.core import black76_greeks
from engine.opt.chain import Leg
from engine.opt.economics import CostSchedule, exit_plan, modeled_premium_change, per_lot, round_trip_cost
from engine.opt.gate import (
    clearance,
    g1_data_quality,
    g2b_hard_flat,
    g3_not_sideways,
    g5_volatility,
    g6_direction,
    g9_modeled_profit,
    level_room,
    no_trade_report,
    proposal,
    risks_block,
    run_gates,
)
from engine.opt.regime import SidewaysCounter, gamma_pinned, sideways, trend_qualify
from engine.opt.strike import StrikeParams, affordable, delta_band, expiry_select, greeks_verify, score_strikes
from shared.gates import gate_spec

W6 = {"w1": 0.255, "w2": 0.2125, "w3": 0.17, "w4": 0.17, "w5": 0.0425, "w6": 0.15}
P = StrikeParams(0.35, 0.45, 0.65, 0.75, 0.25, 0.75, 0.55, 0.025, 2.0, W6)
COST = CostSchedule(20.0, 0.0015, 0.000355299, 0.00009, 0.000001, 0.000000001, 0.18, 0.00003)
T = 5 / 365
F = 26000.0


def chain_legs(kind: str = "CE", iv: float = 0.12) -> list[Leg]:
    out = []
    for k in range(25500, 26550, 50):
        g = black76_greeks(kind, F, k, T, iv)  # type: ignore[arg-type]
        assert g is not None
        mid = g.price
        out.append(Leg(k, kind, f"S{k}{kind}", mid, mid * 0.997, mid * 1.003, 2e5, 0, 2e5, 5e4, g.delta, g.gamma,
                       g.theta / 365, g.vega / 100, iv))  # fmt: skip
    return out


def spreads(legs: list[Leg]) -> dict[str, float | None]:
    return {x.symbol: 0.006 for x in legs}


def test_3_a_far_otm_strike_is_never_selected() -> None:
    assert delta_band(0.22, P) == "EXCLUDED_FAR_OTM"
    legs = chain_legs()
    for momentum in (True, False):
        for dte in (0, 1, 5):
            scored, rejected = score_strikes(legs, "CE", F, 400.0, spreads(legs), {}, momentum, dte, P)
            assert all(abs(s.delta) >= 0.35 for s in scored)
            assert any(r["reason"] == "EXCLUDED_FAR_OTM" for r in rejected)


def test_10_breakeven_needing_too_much_of_the_expected_move_is_rejected() -> None:
    legs = chain_legs()
    _, rejected = score_strikes(legs, "CE", F, 60.0, spreads(legs), {}, False, 5, P)
    assert any(str(r["reason"]).startswith("REQUIRED_MOVE_RATIO_") for r in rejected)
    assert score_strikes(legs, "CE", F, None, spreads(legs), {}, False, 5, P)[0] == []  # no EM: fail closed


def test_score_prefers_tighter_spreads_and_rejects_iv_rich() -> None:
    legs = chain_legs()
    sp = spreads(legs)
    best, _ = score_strikes(legs, "CE", F, 400.0, sp, {}, False, 5, P)
    assert best
    top = best[0].leg.strike
    sp_wide = dict(sp)
    sp_wide[f"S{int(top)}CE"] = 0.024
    best2, _ = score_strikes(legs, "CE", F, 400.0, sp_wide, {}, False, 5, P)
    assert best2[0].leg.strike != top  # the same thesis, a cheaper vehicle
    rich, rej = score_strikes(legs, "CE", F, 400.0, sp, {top: 2.5}, False, 5, P)
    assert top not in [s.leg.strike for s in rich]
    assert {"strike": top, "reason": "IV_RICH"} in rej


def test_affordability_takes_the_highest_delta_that_fits_and_never_below_the_floor() -> None:
    legs = chain_legs()
    scored, _ = score_strikes(legs, "CE", F, 400.0, spreads(legs), {}, True, 5, P)
    pick, none = affordable(scored, 65, 10_000.0, P)
    assert none is None
    assert pick is not None
    assert pick.mid * 65 <= 10_000
    assert all(not (s.mid * 65 <= 10_000 and abs(s.delta) > abs(pick.delta)) for s in scored if abs(s.delta) <= 0.65)
    nothing, why = affordable(scored, 65, 100.0, P)
    assert nothing is None
    assert why is not None
    assert why["reason"] == "NO_AFFORDABLE_STRIKE"
    assert why["cheapest_cost_per_lot"] is not None


def test_12_greek_disagreement_prefers_the_computed_set() -> None:
    g = black76_greeks("CE", F, 26000, T, 0.12)
    assert g is not None
    leg = Leg(26000, "CE", "X", 100, 99, 101, 1e5, 0, 1e5, 1e4, g.delta + 0.08, g.gamma, -10, 10, 0.12)
    comp, flags, rep = greeks_verify(leg, F, T, 0.0, 0.05, "SPOT")
    assert flags == ["GREEKS_DISAGREE"]
    assert comp is not None
    assert comp[0] == pytest.approx(g.delta)
    assert rep["reference"] == "SPOT"
    ok = Leg(26000, "CE", "X", 100, 99, 101, 1e5, 0, 1e5, 1e4, g.delta + 0.01, g.gamma, -10, 10, 0.12)
    assert greeks_verify(ok, F, T, 0.0, 0.05, "SPOT")[1] == []


def test_13_expiry_guard() -> None:
    today = dt.date(2026, 12, 8)
    exps = [today, dt.date(2026, 12, 15)]
    e, flags = expiry_select(exps, today, 0, dt.time(14, 5), dt.time(14, 0), False)
    assert e == dt.date(2026, 12, 15)
    assert "EXPIRY_CUTOFF" in flags
    assert expiry_select(exps, today, 0, dt.time(13, 0), dt.time(14, 0), False)[0] == today
    assert expiry_select(exps, today, 1, dt.time(10, 0), dt.time(14, 0), False)[0] == dt.date(2026, 12, 15)
    assert g2b_hard_flat(dt.time(15, 29), dt.time(15, 29)) is False
    assert g2b_hard_flat(dt.time(15, 28, 59), dt.time(15, 29)) is True


def test_6_sideways_session_blocks_and_counts() -> None:
    flat = [26000 + (i % 5) for i in range(60)]  # a 4-point band for 60 minutes (25-point band in the spec example)
    s = sideways(11.0, 15.0, flat, True, 40.0, 0.06, 0.12, 0.7, 5.0, 4.0)
    assert (s.state, s.block, s.flag) == (True, True, "REGIME_SIDEWAYS")
    c = SidewaysCounter()
    c.record(s, would_enter=True)
    assert c.blocked == 1
    r = run_gates([("3_NOT_SIDEWAYS", lambda: (g3_not_sideways(s.block), {"adx": 11, "band_pts": 4}))])
    rep = no_trade_report(r, c.blocked)
    assert (rep["action"], rep["gate_failed"], rep["blocked_today"]) == ("NO_TRADE", "3_NOT_SIDEWAYS", 1)
    unknown = sideways(None, 15.0, flat, True, 40.0, 0.06, 0.12, 0.7, 5.0, 4.0)
    assert unknown.block is True  # BLOCK semantics: unknown blocks
    known_no = sideways(None, 15.0, [26000, 26100], True, 40.0, None, None, 0.7, None, 4.0)
    assert known_no.block is False  # a 100-point range settles it: not sideways, whatever ADX says


def test_7_8_ivp_and_crush_block_and_unknown_fails() -> None:
    assert g5_volatility(82.0, 75.0, False, 2.0, 6.0) is False
    assert g5_volatility(None, 75.0, False, 2.0, 6.0) is None  # unavailable → the gate refuses
    assert g5_volatility(40.0, 75.0, None, 2.0, 6.0) is None  # crush risk unknown (no event calendar at IVP > 70)
    assert g5_volatility(40.0, 75.0, False, 2.0, 6.0) is True


def test_15_direction_needs_all_three() -> None:
    assert g6_direction("UP", "UP", "DOWN", "UP") is False
    assert g6_direction("UP", "UP", None, "UP") is None
    assert g6_direction("UP", "UP", "UP", "UP") is True


def test_trend_two_of_three_and_pinning_is_advisory_until_validated() -> None:
    q, parts = trend_qualify(None, 20, 12.0, 8.0, 1.2, "UP", 0.5, 0.2)
    assert q is True  # ADX null, the other two decide
    assert parts["adx"] is None
    assert trend_qualify(None, 20, 5.0, 8.0, 1.2, "UP", 0.5, 0.2)[0] is None
    assert gamma_pinned(26000, 26050, 25950, 1e9, 1e8, 60, validated=False)[1] is False
    assert gamma_pinned(26000, 26050, 25950, 1e9, 1e8, 60, validated=True)[1] is True


def test_gates_are_declared_refuse_and_stop_at_the_first_failure() -> None:
    for fn in (g1_data_quality, g3_not_sideways, g5_volatility, g6_direction, g9_modeled_profit):
        spec = gate_spec(fn)
        assert spec is not None
        assert spec.on_null.value == "REFUSE"
    calls = []

    def step(name: str, res: bool | None) -> tuple[str, object]:
        def f() -> tuple[bool | None, dict[str, object]]:
            calls.append(name)
            return res, {}

        return name, f

    r = run_gates([step("1", True), step("2", None), step("3", True)])  # type: ignore[list-item]
    assert (r.passed, r.gate_failed, calls) == (False, "2", ["1", "2"])
    assert r.values["result"] == "UNKNOWN"


def test_level_room_ignores_squeezed_walls() -> None:
    z = {"zone_low": 26010, "zone_high": 26020, "role": "RESISTANCE", "class": "MAJOR", "state": "TESTED",
         "writer_state": "NORMAL"}  # fmt: skip
    assert level_room([z], 26000, "UP", 25, lambda _: False)[0] is False  # 10 pts of room
    assert level_room([{**z, "writer_state": "WRITERS_SQUEEZED"}], 26000, "UP", 25, lambda _: False)[0] is True
    assert level_room([{**z, "zone_low": 26040, "zone_high": 26050}], 26000, "UP", 25, lambda _: False)[0] is True
    holding = {**z, "zone_low": 26040, "zone_high": 26050, "state": "HOLDING"}
    assert level_room([holding], 26000, "UP", 25, lambda _: True)[0] is False  # do not buy into a wall


def test_9_risk_desk_decline_and_timeout() -> None:
    assert clearance({"approved_lots": 0, "reason": "DAILY_LOSS_ROOM"}) == (0, "RISK_DESK_DECLINED", "DAILY_LOSS_ROOM")
    assert clearance(None) == (None, "RISK_DESK_UNAVAILABLE", None)
    assert clearance({"approved_lots": 2}) == (2, None, None)


def test_11_23_cost_netting_and_decay_disclosure() -> None:
    # one lot of 65 bought at ₹100 and sold at ₹100, spread ₹0.60 → by hand
    c = round_trip_cost(100.0, 100.0, 65, 0.6, COST)
    turnover = 13_000.0
    fees = turnover * (0.000355299 + 0.00009 + 0.000001 + 0.000000001)
    by_hand = 40 + fees + 0.18 * (40 + fees) + 6500 * 0.0015 + 6500 * 0.00003 + 0.6 * 65
    assert c == pytest.approx(by_hand)
    e = per_lot(100.0, 65, 0.6, 0.55, 0.0008, -12.0, 15.0, 0.02, 0.35, COST)
    assert e.decay_cost_if_flat_per_lot == pytest.approx(12.0 * 0.02 * 65)
    assert e.max_loss_per_lot == 6500
    assert e.risk_per_lot == pytest.approx(6500 * 0.35)
    assert g9_modeled_profit(e.modeled_gain_at_target_per_lot, e.round_trip_cost_per_lot, 3.0) is True
    thin = per_lot(100.0, 65, 0.6, 0.55, 0.0008, -12.0, 2.0, 0.02, 0.35, COST)
    assert g9_modeled_profit(thin.modeled_gain_at_target_per_lot, thin.round_trip_cost_per_lot, 3.0) is False
    assert modeled_premium_change(-0.5, 0.001, -10, 20, 0.1) == pytest.approx(0.5 * 20 + 0.5 * 0.001 * 400 - 1.0)
    r = risks_block(e.decay_cost_if_flat_per_lot, 25950, e.max_loss_per_lot, 30)
    assert len(r) == 3
    assert "decay" in r[0]


def test_exit_plan_and_a_proposal_carries_no_mode() -> None:
    plan = exit_plan("UP", 26000, 25980, 120.0, 0.35, 1.5, 30, "15:25")
    assert plan.target1 == 26030
    assert plan.rr == 1.5
    assert plan.premium_stop == pytest.approx(78.0)
    with pytest.raises(ValueError, match="no mode"):
        proposal(mode="LIVE")
