"""Execution §3–§6 goldens: the §4.3 worked table, the §4.4B order, §4.4A, §4.5, §5, §6."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from engine.exe import ecs as e_
from shared.config import startup

W = {"flow": 0.30, "book": 0.25, "chain": 0.20, "trend": 0.15, "location": 0.10}


def fam_for(sups: dict[str, float]) -> dict[str, float]:
    """Family scores whose d=+1 supports equal ``sups``."""
    return {k: 2 * v - 1 for k, v in sups.items()}


def run(sups: dict[str, float], cq: float = 1.0, rm: float = 1.0) -> e_.EcsResult:
    return e_.ecs(fam_for(sups), 1, W, cq, rm, 0.92, 2, 0.20)


@pytest.mark.parametrize(
    ("sups", "expect"),
    [
        ({"flow": 0.5, "book": 0.5, "chain": 0.5, "trend": 0.5, "location": 0.5}, 0.500),
        ({"flow": 0.75, "book": 0.75, "chain": 0.75, "trend": 0.75, "location": 0.75}, 0.750),
        ({"flow": 0.8, "book": 0.8, "chain": 0.8, "trend": 0.8, "location": 0.5}, 0.763),
        ({"flow": 0.8, "book": 0.8, "chain": 0.8, "trend": 0.8, "location": 0.3}, 0.725),
        ({"flow": 0.8, "book": 0.8, "chain": 0.8, "trend": 0.8, "location": 0.05}, 0.606),
        ({"flow": 0.3, "book": 0.8, "chain": 0.8, "trend": 0.8, "location": 0.8}, 0.596),
        ({"flow": 0.05, "book": 0.8, "chain": 0.8, "trend": 0.8, "location": 0.8}, 0.348),
    ],
)
def test_worked_table_4_3(sups: dict[str, float], expect: float) -> None:
    r = run(sups)
    assert r.ecs is not None
    assert round(r.ecs, 3) == expect


def test_veto_uses_raw_supports_even_when_damping_floors_them() -> None:
    # CQ_JOINT 0.6: the damped flow support can never go below 0.20 — the veto must still fire (§4.4B)
    r = run({"flow": 0.0, "book": 0.8, "chain": 0.8, "trend": 0.8, "location": 0.8}, cq=0.6)
    assert r.damped_support["flow"] == pytest.approx(0.2)
    assert "flow" in r.veto


def test_damping_precedes_the_product_and_only_hits_flow_and_book() -> None:
    r = run({"flow": 0.9, "book": 0.9, "chain": 0.9, "trend": 0.9, "location": 0.9}, cq=0.5)
    assert r.damped_support["flow"] == pytest.approx(0.7)
    assert r.damped_support["chain"] == pytest.approx(0.9)
    assert r.ecs is not None
    assert r.ecs == pytest.approx(0.7**0.55 * 0.9**0.45)


def test_missing_families_renormalise_then_penalise_then_rm() -> None:
    f = fam_for({"flow": 0.8, "book": 0.8, "trend": 0.8, "location": 0.8})
    f["chain"] = None  # type: ignore[assignment]
    r = e_.ecs(f, 1, W, 1.0, 0.95, 0.92, 2, 0.20)
    assert r.missing == ("chain",)
    assert r.ecs == pytest.approx(0.8)
    assert r.ecs_final == pytest.approx(0.8 * 0.92 * 0.95)
    f["trend"] = None  # type: ignore[assignment]
    assert e_.ecs(f, 1, W, 1.0, 1.0, 0.92, 2, 0.20).refused == "TOO_MANY_MISSING"
    g = fam_for({"book": 0.8, "chain": 0.8, "trend": 0.8, "location": 0.8})
    g["flow"] = None  # type: ignore[assignment]
    assert e_.ecs(g, 1, W, 1.0, 1.0, 0.92, 2, 0.20).refused == "MISSING_CORE"


def test_unknown_cq_joint_refuses() -> None:
    assert run({"flow": 0.8, "book": 0.8, "chain": 0.8, "trend": 0.8, "location": 0.8}, cq=None).refused == (  # type: ignore[arg-type]
        "CQ_UNKNOWN"
    )


def test_regime_multiplier_is_direction_neutral_and_immature_shape_is_not_a_fault() -> None:
    rs = {"TREND": 1.0, "P": 1.0, "B": 0.995, "b": 0.978, "D": 0.972}
    rg = {"NEGATIVE": 1.0, "UNVALIDATED": 0.983, "POSITIVE": 0.961}
    assert e_.regime_multiplier("D", None, "POSITIVE", rs, rg, 0.92) == pytest.approx(0.972 * 0.961)
    assert e_.regime_multiplier(None, "PRIOR_PROFILE", None, rs, rg, 0.92) == pytest.approx(0.983)
    assert e_.regime_multiplier(None, "PROFILE_QUALITY_LOW", None, rs, rg, 0.92) == pytest.approx(0.92 * 0.983)


def test_direction_select_and_complement() -> None:
    f = fam_for({"flow": 0.8, "book": 0.8, "chain": 0.8, "trend": 0.8, "location": 0.8})
    up = e_.ecs(f, 1, W, 1.0, 1.0, 0.92, 2, 0.20)
    dn = e_.ecs(f, -1, W, 1.0, 1.0, 0.92, 2, 0.20)
    assert dn.ecs == pytest.approx(0.2)
    assert e_.direction_select(up, dn, 0.70) == (1, None)


def test_ecs_min_eff_caps_and_flags() -> None:
    r = e_.ecs_min_eff(0.70, 0.06, True, 0.05, 0.10, 0.82)
    assert r["uncapped"] == pytest.approx(0.91)
    assert r["value"] == pytest.approx(0.82)
    assert r["flag"] == "SELECTIVITY_SATURATED"
    assert e_.ecs_min_eff(0.70, 0.0, False, 0.05, 0.0, 0.82)["value"] == pytest.approx(0.70)


def test_shared_input_fraction_is_about_034() -> None:
    assert e_.shared_input_fraction(W) == pytest.approx(0.3375)


def test_conflict_arbitration() -> None:
    fams = {"flow": 0.6, "book": 0.5, "chain": -0.4, "trend": -0.3, "location": 0.1}
    r = e_.conflict_arbitration(fams, 1, 0.05, 0.34, 0.55)
    assert r["disagreement"] == pytest.approx(0.4)
    assert r["block"] == "DESK_CONFLICT"
    calm = {"flow": 0.4, "book": 0.4, "chain": 0.3, "trend": 0.3, "location": 0.2}
    assert e_.conflict_arbitration(calm, 1, 0.05, 0.34, 0.55)["block"] is None


def test_regime_gate_three_valued_and_early_balance_substitution() -> None:
    cfg = SimpleNamespace(TREND_MIN_IN_BALANCE=0.3, F_MIN=0.5)
    base = {"sideways": False, "gamma_pinned": False, "ivp": 40, "vrp": 2, "ivp_max": 75, "vrp_max": 6,
            "risk_halt": False, "blackout": False, "freshness": 0.9}  # fmt: skip
    # early session: shape null, auction BALANCE, weak trend → blocked as balance
    assert "BALANCE_WEAK_TREND" in e_.regime_gate(
        {**base, "state_source": "PRIOR_PROFILE", "auction_state": "BALANCE"}, cfg, 0.1
    )
    # a FALSE conjunct (strong trend) passes whatever the shape
    assert e_.regime_gate({**base, "shape": None}, cfg, 0.6) == []
    assert "BALANCE_WEAK_TREND_UNKNOWN" in e_.regime_gate({**base, "shape": None}, cfg, 0.1)
    assert "IVP_UNAVAILABLE" in e_.regime_gate({**base, "ivp": None, "shape": "TREND"}, cfg, 0.6)
    assert "STALE_INPUTS" in e_.regime_gate({**base, "freshness": 0.4, "shape": "TREND"}, cfg, 0.6)


def test_p_win_prior_is_pessimistic_and_ev_includes_costs() -> None:
    cfg = startup()
    p, flag = e_.p_win(0.82, 0.70, cfg)
    assert flag == "P_WIN_UNFITTED"
    assert p == pytest.approx(0.30 + 0.12 * 0.20)
    ev = e_.ev_r(0.324, entry=100, target=160, stop=80, round_trip_cost_per_lot=150, max_loss_per_lot=1300)
    assert ev is not None
    assert ev["rr"] == pytest.approx(3.0)
    assert ev["ev_r"] == pytest.approx(0.324 * 3 - 0.676 - 150 / 1300)


def test_family_independence_assertion() -> None:
    e_.assert_family_independence()
    with pytest.raises(e_.EcsIndependenceViolatedError):
        e_.assert_family_independence({**e_.FAMILY_INPUTS, "location": frozenset({"va_position", "F_trend"})})


def test_family_formulas() -> None:
    fl = e_.f_flow({"cvd_slope": 0.0, "flow_fi": 0.5, "ofi_window": 0.0, "divergence": "BULLISH"}, 1.0, 1.0)
    assert fl == pytest.approx(0.30 * 0.5 + 0.10)
    assert e_.f_flow({"cvd_slope": 1.0, "flow_fi": 0.5, "ofi_window": 0.0, "divergence": "NONE"}, None, 1.0) is None
    bk = e_.f_book(
        {"i5": 0.4, "i10": 0.2, "stacked": "BUY", "absorption": "NONE", "dist_buy_magnet": 10, "dist_sell_magnet": 30}
    )
    assert bk == pytest.approx(0.25 * 0.4 + 0.15 * 0.2 + 0.25 + 0.15 * 0.5)
    tr = e_.f_trend({"price": 101, "vwap": 100, "vwap_z": 1.0, "vwap_slope": 0.0, "vwap_crosses": 3}, 1.0, 3.0, 2.0)
    assert tr == pytest.approx(0.45 * 0.5)
    assert e_.f_location({"va_position": "ABOVE_VA", "nearest_npoc_side": "ABOVE"}) == pytest.approx(0.9)
    assert e_.f_location({"va_position": "ABOVE_VA", "nearest_npoc_side": None}) is None
    assert e_.f_chain({"nwb": 0.5, "dist_opposing_major": 50}, 25.0) == pytest.approx(0.5714 * 0.5 + 0.4286)
