"""ATR-scaled ZigZag swings (Execution §15.2, FUNCTION_CATALOG ``swing_detect()``).

``swing_threshold = SWING_ATR_MULT · ATR(SWING_ATR_WIN)`` on 5-minute bars. A provisional swing high
is the running maximum since the last confirmed swing low; it is CONFIRMED once price retraces at
least the threshold below it. Mirror for lows. Real-time consumers that use the provisional swing
must carry ``SWING_PROVISIONAL``; only confirmed swings are exposed as such here.

Prices are evaluated on completed 1-minute bars (high, low), so a swing carries the bar that made
it — the Orderbook Desk's bar-delta divergence needs that bar's delta (§6.5.3b).
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = ["Swing", "ZigZag"]


@dataclass(frozen=True, slots=True)
class Swing:
    kind: str  # "HIGH" | "LOW"
    price: float
    bar_ts: int
    confirmed_ts: int


@dataclass
class ZigZag:
    mult: float
    swings: list[Swing] = field(default_factory=list)
    _dir: str | None = None  # "UP": tracking a provisional high; "DOWN": a provisional low
    _ext: float | None = None
    _ext_ts: int = 0
    _hi: tuple[float, int] | None = None
    _lo: tuple[float, int] | None = None

    def update(self, bar_ts: int, high: float, low: float, atr: float | None) -> Swing | None:
        """Feed one completed 1-minute bar. Returns a swing when this bar confirms one."""
        if self._hi is None or high > self._hi[0]:
            self._hi = (high, bar_ts)
        if self._lo is None or low < self._lo[0]:
            self._lo = (low, bar_ts)
        if atr is None:
            return None  # no threshold yet: track extremes only
        thr = self.mult * atr
        if self._dir is None:
            assert self._hi is not None
            assert self._lo is not None
            if self._hi[0] - low >= thr and self._hi[1] <= bar_ts:
                self._dir, self._ext, self._ext_ts = "UP", self._hi[0], self._hi[1]
            elif high - self._lo[0] >= thr:
                self._dir, self._ext, self._ext_ts = "DOWN", self._lo[0], self._lo[1]
            else:
                return None
        assert self._ext is not None
        if self._dir == "UP":
            if high > self._ext:
                self._ext, self._ext_ts = high, bar_ts
            elif self._ext - low >= thr:
                s = Swing("HIGH", self._ext, self._ext_ts, bar_ts)
                self.swings.append(s)
                self._dir, self._ext, self._ext_ts = "DOWN", low, bar_ts
                return s
        elif low < self._ext:
            self._ext, self._ext_ts = low, bar_ts
        elif high - self._ext >= thr:
            s = Swing("LOW", self._ext, self._ext_ts, bar_ts)
            self.swings.append(s)
            self._dir, self._ext, self._ext_ts = "UP", high, bar_ts
            return s
        return None

    def last(self, kind: str) -> Swing | None:
        for s in reversed(self.swings):
            if s.kind == kind:
                return s
        return None
