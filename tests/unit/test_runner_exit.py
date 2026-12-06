"""engine/strat/runner_exit.py: the trail tiers and the ratchet."""

from __future__ import annotations

from engine.strat.runner_exit import runner_start, runner_step, scale_lots, trail_mult


def test_tiers_tighten_with_open_profit() -> None:
    assert trail_mult(1.0, 1.0) == 3.0
    assert trail_mult(2.0, 1.0) == 2.0  # twice the initial risk
    assert trail_mult(1.0, 4.0) == 2.0  # or four ATRs
    assert trail_mult(4.0, 9.0) == 1.5


def test_trail_ratchets_and_never_loosens() -> None:
    r = runner_start("PE", 25900.0, 20.0, 25870.0)  # short via PE, entered at 25,900, risk 20
    assert runner_step(r, 25860.0, 10.0) is False  # 40 pts = 2R: 2 × ATR above the best
    assert r["stop_fut"] == 25880.0
    assert runner_step(r, 25870.0, 30.0) is False  # a wider ATR never loosens the stop
    assert r["stop_fut"] == 25880.0
    assert runner_step(r, 25880.0, 10.0) is True


def test_scale_lots() -> None:
    assert [scale_lots(n) for n in (1, 2, 3, 4)] == [0, 1, 1, 2]
