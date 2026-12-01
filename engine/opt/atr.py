"""Wilder ATR — the fund's single ATR implementation (Options §5.7, FUNCTION_CATALOG ``atr(period, tf)``).

``ATR_PERIOD`` for the Options gates is still a SPEC_GAP; consumers that state their own period (the
swing threshold, Execution §15.2: ATR(14) on 5-minute bars) pass it explicitly. Null until
``period`` true ranges exist — never a partial average presented as the ATR.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["WilderAtr", "true_range"]


def true_range(high: float, low: float, prev_close: float | None) -> float:
    if prev_close is None:
        return high - low
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


@dataclass
class WilderAtr:
    """Seeded with the mean of the first ``period`` true ranges, then ``ATR = (ATR·(n−1) + TR)/n``."""

    period: int
    value: float | None = None
    _seed: list[float] | None = None
    _prev_close: float | None = None

    def __post_init__(self) -> None:
        if self.period < 1:
            raise ValueError("ATR period must be >= 1")
        self._seed = []

    def update(self, high: float, low: float, close: float) -> float | None:
        tr = true_range(high, low, self._prev_close)
        self._prev_close = close
        if self.value is None:
            assert self._seed is not None
            self._seed.append(tr)
            if len(self._seed) == self.period:
                self.value = sum(self._seed) / self.period
            return self.value
        self.value = (self.value * (self.period - 1) + tr) / self.period
        return self.value
