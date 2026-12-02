"""BUILD_PLAN 9.4 — Strategies §15 statistical and process tests (1, 2, 6–8, 12, 15, 24–26) and §7.A.3."""

from __future__ import annotations

import random
from typing import Any

import pytest

from engine.strat import research as rs
from engine.strat.registry import load_registry
from shared.config import startup


@pytest.fixture(scope="module")
def cfg() -> Any:
    return startup()


def test_sample_sizes() -> None:
    assert abs(rs.sample_size_two_proportion(0.50, 0.38) - 265) <= 2  # test 1
    assert abs(rs.sample_size_mean_r(2.0, 0.2) - 785) <= 5  # test 2
    assert rs.sample_size_mean_r(2.0, 0.5) == 126  # registry table


def test_ci_spanning_zero_fails_paper(cfg: Any) -> None:
    """Test 6: a positive mean whose interval spans zero is not an edge."""
    rng = random.Random(3)
    xs = [rng.gauss(0.3, 2.0) for _ in range(60)]
    g = rs.promotion_gate("PAPER", xs, 0.001, 0.003, 0.9, True, True, cfg)
    assert not g.passed
    assert any("CI lower" in f for f in g.failures)


def test_discovery_penalty(cfg: Any) -> None:
    """Test 12: not pre-registered → 45 OOS trades for CANDIDATE, not 30."""
    g = rs.promotion_gate("CANDIDATE", [1.0, -0.5] * 20, 0.001, 0.003, 0.9, False, True, cfg)
    assert g.figures["min_n"] == 45
    assert "n 40 < 45" in g.failures


def test_shrinkage_and_small_cells() -> None:
    """Tests 7–8."""
    cells = rs.regime_cells({"TREND": [1.0] * 20, "CHOP": [0.0] * 80}, 50, 25)
    trend = next(c for c in cells if c["cell"] == "TREND")
    assert trend["w"] == pytest.approx(0.286, abs=1e-3)
    pooled = 20 / 100
    assert trend["est_shrunk"] == pytest.approx(20 / 70 * 1.0 + 50 / 70 * pooled)
    assert not trend["finding"]
    assert trend["label"] == "DIRECTIONAL_ONLY"


def test_asymmetric_exclusion_is_rejected() -> None:
    """Test 15."""
    ok, why = rs.exclusion_symmetric([{"r": -1.0}] * 6)
    assert not ok
    assert "6 losses and 0 wins" in why
    assert rs.exclusion_symmetric([{"r": -1.0, "it_confirmed": True}] * 6)[0]


def test_process_grade_is_a_product(cfg: Any) -> None:
    """Tests 25–26, and the §9.3 formula itself."""
    c = dict.fromkeys(rs.PROCESS_WEIGHTS, 1.0)
    assert rs.process_grade(c) == 1.0
    assert rs.process_grade({**c, "c_size": 0.2}) == pytest.approx(0.2**0.20)  # 0.7248
    assert rs.process_grade({**c, "c_gate": 0.0}) == 0.0
    assert rs.quadrant(0.5, 1.2, 0.70) == "LUCKY"
    assert rs.quadrant(1.0, -1.0, 0.70) == "VARIANCE"
    assert rs.quadrant(1.0, 1.0, 0.70) == "EARNED"
    assert rs.quadrant(0.5, -1.0, 0.70) == "DESERVED"


@pytest.mark.xfail(
    strict=True,
    reason="SPEC_CONFLICT: Strategies §15 test 24 vs §9.3 — c_size 0.2 at weight "
    "0.20 gives P = 0.2^0.2 = 0.725, above PROCESS_FAIL 0.70. Owner decision needed.",
)
def test_24_product_collapse_as_the_spec_states(cfg: Any) -> None:
    c = dict.fromkeys(rs.PROCESS_WEIGHTS, 1.0)
    assert rs.process_grade({**c, "c_size": 0.2}) < float(cfg.strat.PROCESS_FAIL)


def test_t_tail_matches_known_values() -> None:
    assert rs.t_sf(1.812, 10) == pytest.approx(0.05, abs=5e-4)
    assert rs.t_sf(2.228, 10) == pytest.approx(0.025, abs=5e-4)
    assert rs.t_sf(-1.0, 30) == pytest.approx(1 - rs.t_sf(1.0, 30))


def test_ecs_calibration(cfg: Any) -> None:
    rng = random.Random(7)
    ecs = [0.6 + 0.4 * rng.random() for _ in range(300)]
    won = [rng.random() < 0.1 + 0.6 * (e - 0.6) / 0.4 for e in ecs]
    r = [1.5 if w else -1.0 for w in won]
    res = rs.ecs_calibration_test(ecs, won, r, cfg)
    assert res.outcome == "PREDICTS"
    assert res.calibrated
    assert len(res.buckets) == 10
    flat = [rng.random() < 0.38 for _ in ecs]
    assert rs.ecs_calibration_test(ecs, flat, r, cfg).outcome in ("DOES_NOT_PREDICT", "EXTREMES_ONLY")
    assert rs.ecs_calibration_test(ecs[:99], won[:99], r[:99], cfg).outcome == "TOO_FEW"


def test_p_win_prior_is_pessimistic(cfg: Any) -> None:
    p, flag = rs.p_win_prior(1.0, 0.0, cfg)
    assert p == pytest.approx(0.50)  # full conviction is assumed only 0.50
    assert flag == "P_WIN_UNFITTED"


def test_walk_forward_has_no_look_ahead() -> None:
    sessions = list(range(100))
    seen: list[tuple[int, int]] = []

    def fit(train: Any) -> int:
        return int(max(train))

    def trade(model: int, step: Any) -> list[int]:
        seen.append((model, min(step)))
        return list(step)

    out = rs.walk_forward(sessions, 60, 10, fit, trade)
    assert out == list(range(60, 100))
    assert all(m < s for m, s in seen)  # the model never saw the sessions it trades
    parts = rs.time_partition(sessions, {"train": 0.5, "validate": 0.25, "test": 0.25})
    assert parts["TRAIN"][-1] < parts["VALIDATE"][0] < parts["TEST"][0]


def test_registry_drift() -> None:
    e = load_registry(15, 15).get("vp_lvn_traversal")
    assert rs.registry_drift({"content_hash": e.content_hash, "entry_delta": 0.55, "time_stop_min": 15}, e) == []
    out = rs.registry_drift({"content_hash": "x", "entry_delta": 0.30, "time_stop_min": 10}, e)
    assert out == ["REGISTRATION_CHANGED", "DELTA_OUTSIDE_BAND", "TIME_STOP_SHORTENED"]
