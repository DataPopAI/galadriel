"""Wilder ADX on 1-minute bars — the fund's only trend-strength measure (Options §5.7).

Defined after ~2·period bars (one period for the DI smoothing, one for the DX smoothing): from today's bars
alone that is ~09:43; the live view warms the strategy-input instance on the previous sessions' bars so it
exists from 09:15 (2026-12-07). Null before then — never a partial value — and consumers evaluate
gate 4 and the sideways detector in three-valued logic while it is null (SYSTEM_ARCHITECTURE §3.B.3a).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from engine.opt.atr import true_range

__all__ = ["WilderAdx"]


@dataclass
class WilderAdx:
    period: int
    adx: float | None = None
    plus_di: float | None = None
    minus_di: float | None = None
    _prev: tuple[float, float, float] | None = None  # high, low, close
    _sm: list[float] | None = None  # smoothed TR, +DM, -DM
    _seed: list[tuple[float, float, float]] = field(default_factory=list)
    _dx: list[float] = field(default_factory=list)

    def update(self, high: float, low: float, close: float) -> float | None:
        if self._prev is None:
            self._prev = (high, low, close)
            return None
        ph, pl, pc = self._prev
        self._prev = (high, low, close)
        up, dn = high - ph, pl - low
        pdm = up if up > dn and up > 0 else 0.0
        mdm = dn if dn > up and dn > 0 else 0.0
        tr = true_range(high, low, pc)
        n = self.period
        if self._sm is None:
            self._seed.append((tr, pdm, mdm))
            if len(self._seed) < n - 1:
                return None
            if len(self._seed) == n - 1:  # Wilder's seed: the sum of the first n − 1 values (as TA-Lib)
                self._sm = [sum(x[i] for x in self._seed) for i in range(3)]
                return None
        else:
            self._sm = [self._sm[0] - self._sm[0] / n + tr, self._sm[1] - self._sm[1] / n + pdm,
                        self._sm[2] - self._sm[2] / n + mdm]  # fmt: skip
        assert self._sm is not None
        atr, sp, sm = self._sm
        if atr <= 0:
            return self.adx
        self.plus_di, self.minus_di = 100 * sp / atr, 100 * sm / atr
        s = self.plus_di + self.minus_di
        dx = 0.0 if s == 0 else 100 * abs(self.plus_di - self.minus_di) / s
        if self.adx is None:
            self._dx.append(dx)
            if len(self._dx) == n:
                self.adx = sum(self._dx) / n
            return self.adx
        self.adx = (self.adx * (n - 1) + dx) / n
        return self.adx
