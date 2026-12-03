"""OB §5.2 CVD divergence on completed 1-minute bars (CVD_DIV_LOOKBACK_BARS)."""

from __future__ import annotations

from engine.ob.flow import cvd_divergence


def test_needs_a_full_lookback() -> None:
    assert cvd_divergence([(10.0, 9.0, 0)] * 3, 3) is None


def test_bearish_higher_high_lower_cvd() -> None:
    bars = [(100.0, 95.0, 500), (102.0, 96.0, 900), (101.0, 97.0, 700), (103.0, 98.0, 600)]
    assert cvd_divergence(bars, 3) == "BEARISH"  # new high 103 > 102, CVD 600 < 900 at the prior high


def test_bullish_lower_low_higher_cvd() -> None:
    bars = [(100.0, 95.0, -900), (99.0, 94.0, -1200), (99.5, 96.0, -800), (98.0, 93.0, -700)]
    assert cvd_divergence(bars, 3) == "BULLISH"  # new low 93 < 94, CVD −700 > −1200 at the prior low


def test_confirmed_move_is_none() -> None:
    bars = [(100.0, 95.0, 500), (102.0, 96.0, 900), (101.0, 97.0, 700), (103.0, 98.0, 1100)]
    assert cvd_divergence(bars, 3) == "NONE"
