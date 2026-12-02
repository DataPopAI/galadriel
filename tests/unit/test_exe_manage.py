"""Phase 10.5 — management and exits (Execution §8, §9, §15; acceptance tests §16 15–24)."""

from __future__ import annotations

import math

import pytest

from engine.exe import manage as m
from engine.exe import trend as t
from engine.exe.swing import Swing
from shared.config import startup

CFG = startup()
E = CFG.exe


# --- §16 15–24 -------------------------------------------------------------------------------------


def test_15_phs_product() -> None:
    assert m.phs(0.72, 0.9, 0.0) == pytest.approx(0.648)
    held = m.phs(0.72, 0.9, 0.0)
    assert held is not None
    assert held >= float(E.PHS_EXIT)
    out = m.phs(0.72, 0.9, 0.55)
    assert out == pytest.approx(0.2916)
    assert out is not None
    assert out < float(E.PHS_EXIT)


def test_16_reversal_needs_two_confirmed_signals() -> None:
    thr, _ = m.threshold(E.R_EXIT_TABLE, "AT_LEVEL_IMBALANCE")
    assert thr == 0.6
    for k in m.R_WEIGHTS:
        assert m.reversal_r({k: 1})[0] < thr  # one alone never exits
    assert m.reversal_r({"r1": 1, "r2": 1})[0] >= thr
    assert m.reversal_r({"r6": 1, "r9": 1})[0] < thr  # two weak ones do not
    assert m.reversal_r({"r5": 1, "r6": 1, "r7": 1, "r9": 1})[0] >= thr  # four weak ones do


def test_17_dryup_persistence() -> None:
    p = m.Persist()
    assert p.update(True, 0.0) == 0.0
    assert p.update(True, 30.0) < float(E.DRYUP_PERSIST_SEC)
    assert p.update(True, 45.0) >= float(E.DRYUP_PERSIST_SEC)
    assert p.update(False, 46.0) == 0.0


def test_18_19_theta_exit_and_m_discount() -> None:
    # δ 0.55, v 0, θ ₹9/day over a 375-minute session → −0.024/min
    d, capped = m.theta_test(0.55, 0.002, 0.0, 1.0, 1.0, 9.0 / 375.0, E)
    assert d == pytest.approx(-0.024, abs=1e-3)
    assert not capped
    full, _ = m.theta_test(0.55, 0.0, 1.0, 1.0, None, 0.0, E)
    half, _ = m.theta_test(0.55, 0.0, 1.0, 0.5, None, 0.0, E)
    assert half == pytest.approx(full / 2)
    big, capped = m.theta_test(0.55, 0.01, 50.0, 1.0, 1.0, 0.02, E)
    assert capped
    assert big == pytest.approx(0.55 * 2.0 + 0.5 * 0.01 * 4.0 - 0.02)


def test_20_ratchet_and_23_priority() -> None:
    fired = {"STRUCTURAL_STOP": True, "PREMIUM_STOP": False, "DRYUP": True, "PHS": False}
    d = m.exit_priority(fired, armed=True)
    assert d.trigger == "STRUCTURAL_STOP"
    assert d.urgent
    healthy_but_stopped = {"STRUCTURAL_STOP": False, "PREMIUM_STOP": True}
    assert m.exit_priority(healthy_but_stopped, armed=True).trigger == "PREMIUM_STOP"


def test_tier2_waits_for_arming_but_sweep_does_not() -> None:
    f = {"STRUCTURAL_STOP": False, "PREMIUM_STOP": False, "REVERSAL": True, "SWEEP_AGAINST": False}
    assert m.exit_priority(f, armed=False).trigger is None
    assert m.exit_priority(f, armed=True).trigger == "REVERSAL"
    f["SWEEP_AGAINST"] = True
    assert m.exit_priority(f, armed=False).trigger == "SWEEP_AGAINST"
    assert not m.exit_armed(1, True, E)
    assert not m.exit_armed(2, False, E)
    assert m.exit_armed(2, True, E)


def test_21_trail_only_tightens() -> None:
    assert m.structural_trail("CE", 25900.0, [25800.0], 25850.0) == 25850.0
    assert m.structural_trail("CE", 25900.0, [25870.0, 25910.0], 25850.0) == 25870.0
    assert m.structural_trail("PE", 25700.0, [25780.0], 25750.0) == 25750.0


def test_22_single_lot_path() -> None:
    assert m.scale_out(2.0, 1, 0.5, False, E) == ("EXIT_FULL", 1)
    assert m.scale_out(2.0, 1, 0.8, False, E) == ("RUNNER", 0)
    assert m.scale_out(2.0, 4, 0.8, False, E) == ("SCALE_OUT", 2)
    assert m.scale_out(2.0, 3, 0.8, False, E) == ("SCALE_OUT", 1)
    assert m.scale_out(1.9, 4, 0.8, False, E) == ("NONE", 0)


def test_24_blind_exit() -> None:
    d = m.exit_priority({"STRUCTURAL_STOP": None, "PREMIUM_STOP": None}, armed=False)
    assert d.trigger == "EXIT_ON_BLIND"
    assert d.urgent


# --- scores, nulls, latches, context ---------------------------------------------------------------


def test_nulls_fail_closed() -> None:
    assert m.dryup(dict.fromkeys(m.DRYUP_WEIGHTS)) == 0.0
    assert m.dryup({"u5": 1.0, "u7": None}) == pytest.approx(1.0)
    assert m.momentum_m(1, None, 1.0, 1.0, 1.0) is None
    assert m.momentum_m(1, 2.0, 1.0, 0.25, 1.0) == pytest.approx(0.5)


def test_latch_and_baseline() -> None:
    la = m.Latch()
    la.at_entry({"u9": True, "a1": False})
    assert not la.effective("u9", True)
    assert not la.effective("u9", False)  # quiet: re-armed
    assert la.effective("u9", True)
    assert la.effective("a1", True)
    b = m.Baseline(0.0, 60.0)
    for i in range(61):
        b.feed(float(i), 2.0)
    assert b.value(30.0) is None
    assert b.value(60.0) == 2.0


def test_context_cell() -> None:
    assert m.context_cell(True, "RESISTANCE", "CE", "IMBALANCE") == "AT_LEVEL_IMBALANCE"
    assert m.context_cell(True, "SUPPORT", "CE", "BALANCE") == "OPEN_SPACE_BALANCE"  # long at support
    assert m.context_cell(False, None, "PE", None) == "OPEN_SPACE_IMBALANCE"
    assert m.threshold(E.R_EXIT_TABLE, "OPEN_SPACE_IMBALANCE") == (0.86, 3)


# --- stops ---------------------------------------------------------------------------------------


def test_noise_floor_matches_spec_table() -> None:
    z = m.z_noise(0.20)
    assert z == pytest.approx(1.282, abs=1e-3)
    one_sigma_15 = m.d_noise(25000, 0.12, 15, 375, 1.0)
    assert one_sigma_15 == pytest.approx(37.8, abs=0.1)  # §8.5B.1
    assert m.d_noise(25000, 0.12, 15, 375, z) == pytest.approx(48.5, abs=0.2)


def test_place_stop_reduces_lots_never_the_stop() -> None:
    floors = {"d_structural": 20.0, "d_noise": 48.0, "d_liquidity": None, "d_atr": 30.0}
    p = m.place_stop("CE", 25800.0, floors, 3, 1600.0, 0.5, 65)
    assert p.binding == "d_noise"
    assert p.stop_underlying == pytest.approx(25752.0)
    assert p.lots == 3  # 4800/3/(65·0.5) = 49.2 ≥ 48
    q = m.place_stop("CE", 25800.0, floors, 3, 1000.0, 0.5, 65)  # 3000 total → 2 lots: 46.2 < 48 → 1 lot 92
    assert q.lots == 1
    z = m.place_stop("CE", 25800.0, floors, 1, 500.0, 0.5, 65)
    assert z.lots == 0
    assert z.reason == "STOP_WIDER_THAN_BUDGET"


def test_stop_premium_full_repricing_and_tick_floor() -> None:
    px = m.stop_premium("CE", 25750.0, 25800.0, 0.12, 5 / 365, 0.05)
    assert px is not None
    assert abs(px / 0.05 - round(px / 0.05)) < 1e-9
    assert m.safe_round(100.07, 0.05, "stop") == pytest.approx(100.05)
    assert m.safe_round(100.07, 0.05, "target") == pytest.approx(100.10)


def test_reprice_has_its_own_unlimited_budget() -> None:
    assert not m.needs_reprice(100.0, 100.05, None, 0.0, 0.05, E)
    assert m.needs_reprice(100.0, 100.20, None, 0.0, 0.05, E)
    assert not m.needs_reprice(100.0, 100.20, 0.0, 3.0, 0.05, E)
    mb = m.ModBudget()
    for i in range(6):
        assert mb.allow(i * 60.0, E) is None
        mb.spend(i * 60.0)
    assert mb.allow(1000.0, E) == "MOD_BUDGET_EXHAUSTED"


def test_halving_owner_example_and_gate() -> None:
    # entry ₹10, stop ₹6 → ₹8 (Q_HALVE_MAX null → ungated q, flagged)
    h = m.halve_stop(10.0, 6.0, 1.2, 0.6, True, None, 4.0, 0.001, 0.5, 1.0, 0.05, E)
    assert h.allowed
    assert h.new_stop == 8.0
    assert "HALVE_UNGATED_Q" in h.reasons
    assert not m.halve_stop(10.0, 6.0, 0.8, 0.6, True, None, 4.0, 0.001, 0.5, 1.0, 0.05, E).allowed
    assert "HALVE_FLOOR_REACHED" in m.halve_stop(10.0, 9.0, 1.2, 0.6, True, None, 4.0, 0.001, 0.5, 5.0, 0.05, E).reasons


def test_iv_regime_only_derisks_and_be_rises_with_theta() -> None:
    assert m.iv_regime(0.16, 0.12, E) == "IV_EXPANSION_DERISK"
    assert m.iv_regime(0.09, 0.12, E) == "IV_TIGHTEN_ALLOWED"
    assert m.be_price(150.0, 65.0, 65) == pytest.approx(151.0)
    assert m.be_price(150.0, 65.0, 65, 0.0373, 120) == pytest.approx(151.0 + 4.476)


# --- runner, rr, iv collapse, spread, drift --------------------------------------------------------


def test_runner_trail_ratchets_and_exits_on_close() -> None:
    r = m.Runner("CE")
    for c in (25800.0, 25850.0, 25900.0):
        assert not r.on_close_1m(c)
    assert r.on_bar_5m(1, 2.5, 20.0, None, 25750.0, 25900.0, 30.0, E) == "RUNNER_MOVED"
    assert r.trail == pytest.approx(25900.0 - 3.0 * 20.0)
    assert r.on_bar_5m(1, 2.5, 20.0, None, 25750.0, 25900.0, 30.0, E) is None  # one move per 5-min bar
    r.on_close_1m(25880.0)
    r.on_bar_5m(2, 2.5, 30.0, None, 25750.0, 25880.0, 30.0, E)
    assert r.trail == pytest.approx(25840.0)  # a wider ATR never loosens it
    assert r.broker_level(20.0, E) == pytest.approx(25830.0)
    assert r.on_close_1m(25835.0)
    assert m.runner_k(6.5, E) == 2.0


def test_rr_live_iv_collapse_spread_drift() -> None:
    assert m.rr_live(3000.0, 100.0, 1500.0) == pytest.approx(2900 / 1600)
    assert m.iv_collapse(0.15, 0.12, 10.0, 20.0, E)
    assert not m.iv_collapse(0.15, 0.14, 10.0, 20.0, E)
    assert m.exit_patience(False, 0.10, E) == (30.0, "WIDE_SPREAD_EXIT")
    assert m.exit_patience(True, 0.10, E) == (0.0, None)
    d = m.scalping_drift([9.0] * 30, [0.1] * 30, E)
    assert d["drift"]
    assert not m.scalping_drift([20.0] * 30, [0.1] * 30, E)["drift"]


# --- §15 trend continuation ----------------------------------------------------------------------


def _sw(*pts: tuple[str, float]) -> list[Swing]:
    return [Swing(k, p, i, i) for i, (k, p) in enumerate(pts)]


def test_trend_state_and_structure_break_on_close() -> None:
    up = _sw(("LOW", 100), ("HIGH", 110), ("LOW", 105), ("HIGH", 120))
    assert t.trend_state(up) == "UPTREND"
    assert t.structure_break("CE", 104.0, up)
    assert not t.structure_break("CE", 106.0, up)


def test_tcs_degraded_modes_and_g6() -> None:
    up = _sw(("LOW", 100), ("HIGH", 110), ("LOW", 105), ("HIGH", 120))
    a = t.tcs("CE", up, 4, 115.0, 1.0, 1.0, None, None, None, False, True, E)
    assert "TCS_NO_PULLBACK" in a.flags
    assert a.components["w3"] == 0.5  # never 1.0 (G6)
    assert set(a.weights) == {"w1", "w2", "w3"}
    assert sum(a.weights.values()) == pytest.approx(1.0)
    expect = math.exp(0.44 * math.log(1.0) + 0.3125 * math.log(1.0) + 0.25 * math.log(0.5))
    assert a.value == pytest.approx(expect, rel=0.02)
    assert t.tcs("CE", up, 4, 115.0, 1.0, 1.0, None, None, None, False, False, E).band == "OFFLINE"
    broke = t.tcs("CE", up, 4, 104.0, 1.0, 1.0, None, None, None, False, True, E)
    assert broke.band == "EXIT"
    deg = t.tcs("CE", up, 4, 115.0, 1.0, 1.0, None, None, None, True, True, E)
    assert deg.exit_threshold == pytest.approx(float(E.TCS_EXIT) + 0.05)


def test_flow_phase_and_dampening() -> None:
    assert t.flow_phase(1, -1.0, 1.0) == "PULLBACK"
    assert t.flow_phase(1, -1.0, -1.0) == "REVERSAL_CANDIDATE"
    hold = t.Tcs(0.7, {}, {}, (), 0.35, "HOLD")
    assert t.dampen_r(0.65, hold) == pytest.approx(0.65 * 0.3)
    assert t.dampen_r(0.65, t.Tcs(0.3, {}, {}, (), 0.35, "EXIT")) == 0.65


def test_theta_vs_wait_and_reentry_guard() -> None:
    g = t.ReentryGuard()
    assert g.can_arm("T1", E)
    g.arm("T1", 0.0)
    assert g.live("T1", 60.0, E)
    assert not g.live("T1", 21 * 60.0, E)
    g.used("T1")
    assert not g.can_arm("T1", E)
    assert t.theta_vs_wait(0.05, 10, 1.0, 1.0, 0.2, 30.0, 0.5, True, True, E)[0] == "HOLD"
    assert t.theta_vs_wait(0.5, 40, 5.0, 1.0, 0.2, 2.0, 0.5, True, True, E)[0] == "EXIT_REARM"
    assert t.theta_vs_wait(0.5, 40, 5.0, 1.0, 0.2, 2.0, 0.5, True, False, E)[0] == "HOLD"
    assert t.theta_vs_wait(0.5, 40, 5.0, 1.0, 0.2, 2.0, 0.5, False, True, E)[0] == "EXIT_FLAT"
