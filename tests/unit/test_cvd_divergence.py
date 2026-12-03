"""OB §5.2 CVD divergence, pivot-based (CVD_DIV_PIVOT_BARS, CVD_DIV_MAX_SPAN_BARS)."""

from __future__ import annotations

from engine.ob.flow import cvd_divergence


def _bars(highs: list[int], cvds: list[int]) -> list[tuple[float, float, int]]:
    return [(float(h), h - 5.0, c) for h, c in zip(highs, cvds, strict=True)]


def test_needs_enough_bars() -> None:
    assert cvd_divergence([(10.0, 9.0, 0)] * 5, 3, 30) is None


def test_bearish_higher_swing_high_lower_cvd() -> None:
    # swing high 105 (cvd 900) at i=3, swing high 107 (cvd 600) at i=9, each confirmed by 3 bars either side
    highs = [100, 101, 102, 105, 102, 101, 100, 103, 104, 107, 104, 103, 102]
    cvds = [0, 300, 600, 900, 700, 500, 400, 450, 550, 600, 500, 400, 300]
    assert cvd_divergence(_bars(highs, cvds), 3, 30) == "BEARISH"


def test_confirmed_higher_high_is_none() -> None:
    highs = [100, 101, 102, 105, 102, 101, 100, 103, 104, 107, 104, 103, 102]
    cvds = [0, 300, 600, 900, 700, 500, 400, 700, 900, 1200, 1000, 900, 800]
    assert cvd_divergence(_bars(highs, cvds), 3, 30) == "NONE"


def test_pivots_too_far_apart_are_ignored() -> None:
    highs = [100, 101, 102, 105, 102, 101, 100, 103, 104, 107, 104, 103, 102]
    cvds = [0, 300, 600, 900, 700, 500, 400, 450, 550, 600, 500, 400, 300]
    assert cvd_divergence(_bars(highs, cvds), 3, 5) == "NONE"  # 6 bars apart > max span 5


def test_bullish_lower_swing_low_higher_cvd() -> None:
    lows = [100, 99, 98, 95, 98, 99, 100, 97, 96, 93, 96, 97, 98]
    cvds = [0, -300, -600, -900, -700, -500, -400, -450, -550, -600, -500, -400, -300]
    bars = [(lo + 5.0, float(lo), c) for lo, c in zip(lows, cvds, strict=True)]
    assert cvd_divergence(bars, 3, 30) == "BULLISH"
