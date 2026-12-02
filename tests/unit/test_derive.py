"""BUILD_PLAN 5.3 / 5.5 — archive derivations on constructed bar paths with known answers."""

from __future__ import annotations

import math
from itertools import pairwise

import pytest

from engine.plumbing import derive as dv


def _path(points: list[float], start: int = 0) -> list[dv.Bar1]:
    """Bars walking linearly between the given pivot prices, one point per minute, ±0.5 wick."""
    bars: list[dv.Bar1] = []
    i = start
    for a, b in pairwise(points):
        n = max(1, int(abs(b - a)))
        for k in range(n):
            c = a + (b - a) * (k + 1) / n
            o = a + (b - a) * k / n
            bars.append((i, o, max(o, c) + 0.5, min(o, c) - 0.5, c, 100.0))
            i += 1
    return bars


def test_swings_follow_the_zigzag() -> None:
    bars = _path([100, 160, 130, 190, 160, 220])
    legs = dv.swings(bars, 0.75, 3, 5)
    kinds = [x.kind for x in legs]
    assert all(a != b for a, b in pairwise(kinds))  # swings alternate
    assert any(x.kind == "HIGH" and x.price == pytest.approx(160.5) for x in legs)
    assert dv.move_population([legs]) == [pytest.approx(abs(b.price - a.price)) for a, b in pairwise(legs)]


def test_pullback_depth_and_outcome() -> None:
    # up-trend: L 100 → H 160 → L 130 → H 190 → L 160 → H 220 → L 205 → H 250: every pullback continues
    legs = dv.swings(_path([100, 160, 130, 190, 160, 220, 205, 250, 200]), 0.75, 3, 5)
    pbs = dv._pullbacks(legs)
    assert pbs
    assert all(c for _, c in pbs[:-1])
    d0 = pbs[0][0]
    assert 0 < d0 < 1


def test_lr_is_uninformative_when_outcomes_ignore_depth() -> None:
    sessions = [dv.swings(_path([100, 160, 130, 190, 160, 220, 205, 250, 200]), 0.75, 3, 5)] * 40
    res = dv.pullback_lr(sessions, (0.0, 0.5, 1.0))
    assert res["verdict"] == "UNINFORMATIVE"
    assert res["w_depth"] == 0.0


def test_chi2_tail() -> None:
    assert dv._chi2_sf(3.841, 1) == pytest.approx(0.05, abs=1e-3)
    assert dv._chi2_sf(9.488, 4) == pytest.approx(0.05, abs=1e-3)


def test_hazard_flat_and_increasing() -> None:
    flat = [(a, True) for a in range(5, 105)] * 3  # uniform ages: hazard rises toward the tail
    res = dv.trend_hazard(flat)
    assert res["verdict"] == "INCREASING"
    assert res["w_maturity"] is None
    few = dv.trend_hazard([(10, True)] * 5)
    assert few["verdict"] == "TOO_FEW"
    assert few["w_maturity"] == 0.0


def test_trend_episodes_censor_the_open_trend() -> None:
    legs = dv.swings(_path([100, 160, 130, 190, 160, 220, 205, 250]), 0.75, 3, 5)
    eps = dv.trend_episodes(legs, 400)
    assert eps
    assert eps[-1][1] is False  # still trending at the session end: censored, not ended


def test_er_tod_is_causal_and_keyed_by_minute() -> None:
    bars = _path([100, 200])
    tab = dv.er_tod_table([bars, bars], 30, 14, 0.25, 0.5)
    assert all(len(v) == 2 for v in tab.values())
    assert min(tab) >= 30  # no ER before ER_WINDOW closes exist
    assert all(math.isclose(x, 1.0) for v in tab.values() for x in v)  # a straight line is fully efficient


def test_seas_momentum_rule() -> None:
    # 60 sessions: r1 positive ⇒ the 15:00→15:23 move is +10 pts; r1 negative ⇒ −10 pts
    sessions = []
    prev = 20000.0
    for d in range(80):
        up = d % 2 == 0
        p945 = prev * (1.004 if up else 0.996)
        bars: list[dv.Bar1] = [(29, p945, p945, p945, p945, 1000.0 + d)]
        p1500 = p945
        bars.append((344, p1500, p1500, p1500, p1500, 10.0))
        bars.append((367, p1500 + (10 if up else -10), 0, 0, p1500 + (10 if up else -10), 10.0))
        sessions.append((d, bars))
        prev = bars[-1][4]
    res = dv.seas_momentum_test(sessions, 29, 344, 367, 0.75, 60.0, 60, 0.55, 2.3)
    assert res["signals"] >= 10
    assert res["mean_pts"] == pytest.approx(10.0)
    assert res["hit_rate"] == 1.0
