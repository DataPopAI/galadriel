"""VWAP: centred accumulation, bands, tiers, anchors and derived features (Indicators §4).

The variance is accumulated with **volume-weighted Welford on prices centred at the session's first
trade** (§4.2): the naive ``S2/S0 − VWAP²`` form loses every significant digit when prices near 25,000
are squared and the standard deviation is under 20 points (acceptance test 2 shows it). Groups combine
exactly with Chan's parallel formula, which is how anchored VWAPs are rebuilt from 1-minute groups.

Every value is null while ``S0 = 0`` — never seeded with the last price (§4.3, test 3). Every value
carries its tier: TICK from classified prints, CANDLE from OHLCV typical prices, MIXED when both
contributed (§4.4). A CANDLE contribution never claims tick precision.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from engine.core import ols_slope, safe_div

__all__ = [
    "CANDLE_PRICE",
    "Anchor",
    "MinuteVwap",
    "Reconcile",
    "RollingVwap",
    "VwapAcc",
    "WindowVwap",
    "band_state",
    "candle_price",
    "continuous_vwap_series",
    "position",
    "reconcile_atp",
    "vwap_crosses",
    "vwap_slope",
]

CANDLE_PRICE = ("TYPICAL", "CLOSE", "HL2", "OHLC4")


def candle_price(method: str, o: float, h: float, low: float, c: float) -> float:
    """The bar's stand-in trade price, named by ``CANDLE_VWAP_PRICE`` (§4.4). An approximation."""
    if method == "TYPICAL":
        return (h + low + c) / 3
    if method == "CLOSE":
        return c
    if method == "HL2":
        return (h + low) / 2
    if method == "OHLC4":
        return (o + h + low + c) / 4
    raise ValueError(f"CANDLE_VWAP_PRICE {method!r} not in {CANDLE_PRICE}")


@dataclass
class VwapAcc:
    """One anchor's accumulator: weighted Welford on ``price − p0``."""

    p0: float | None = None
    w: float = 0.0  # S0
    mean: float = 0.0  # centred mean
    m2: float = 0.0  # Σ w (d − mean)²
    tick_vol: float = 0.0
    candle_vol: float = 0.0
    candle_bars: int = 0
    last_ts: int = 0  # ns of the last contributing input (§0 rule 7)

    def add(self, price: float, vol: float, ts: int, candle: bool = False) -> None:
        if vol <= 0:
            return
        if self.p0 is None:
            self.p0 = price
        d = price - self.p0
        self.w += vol
        delta = d - self.mean
        self.mean += delta * vol / self.w
        self.m2 += vol * delta * (d - self.mean)
        if candle:
            self.candle_vol += vol
            self.candle_bars += 1
        else:
            self.tick_vol += vol
        self.last_ts = max(self.last_ts, ts)

    def merge(self, o: VwapAcc) -> None:
        """Chan et al. parallel combination; ``o`` may be centred on a different ``p0``."""
        if o.w == 0 or o.p0 is None:
            return
        if self.p0 is None:
            self.p0 = o.p0
        o_mean = o.mean + (o.p0 - self.p0)
        w = self.w + o.w
        delta = o_mean - self.mean
        self.m2 += o.m2 + delta * delta * self.w * o.w / w
        self.mean += delta * o.w / w
        self.w = w
        self.tick_vol += o.tick_vol
        self.candle_vol += o.candle_vol
        self.candle_bars += o.candle_bars
        self.last_ts = max(self.last_ts, o.last_ts)

    def value(self) -> float | None:
        return None if self.w == 0 or self.p0 is None else self.p0 + self.mean

    def std(self) -> float | None:
        if self.w == 0:
            return None
        return math.sqrt(max(self.m2 / self.w, 0.0))

    def bands(self, ks: Sequence[float]) -> dict[str, tuple[float, float]] | None:
        v, s = self.value(), self.std()
        if v is None or s is None:
            return None
        return {f"{k:g}": (v - k * s, v + k * s) for k in ks}

    def z(self, price: float | None) -> float | None:
        v, s = self.value(), self.std()
        if v is None or s is None or price is None:
            return None
        return safe_div(price - v, s)

    def tier(self) -> str | None:
        if self.w == 0:
            return None
        if self.candle_vol == 0:
            return "TICK"
        return "CANDLE" if self.tick_vol == 0 else "MIXED"

    def tick_volume_pct(self) -> float | None:
        return safe_div(self.tick_vol, self.w)

    def copy(self) -> VwapAcc:
        return VwapAcc(
            self.p0,
            self.w,
            self.mean,
            self.m2,
            self.tick_vol,
            self.candle_vol,
            self.candle_bars,
            self.last_ts,
        )


@dataclass
class MinuteVwap:
    """Per-minute groups, so an anchor can be (re)built from any minute exactly, without replaying prints."""

    groups: dict[int, VwapAcc] = field(default_factory=dict)  # minute ts (ns) -> group

    def add(self, minute_ts: int, price: float, vol: float, ts: int, candle: bool = False) -> None:
        self.groups.setdefault(minute_ts, VwapAcc()).add(price, vol, ts, candle)

    def since(self, minute_ts: int) -> VwapAcc:
        acc = VwapAcc()
        for m in sorted(k for k in self.groups if k >= minute_ts):
            acc.merge(self.groups[m])
        return acc


@dataclass
class RollingVwap:
    """Trailing ``ROLLING_VWAP_MIN`` window from per-minute groups (minute granularity, documented)."""

    minutes: int
    groups: deque[tuple[int, VwapAcc]] = field(default_factory=deque)

    def add_minute(self, minute_ts: int, g: VwapAcc) -> None:
        self.groups.append((minute_ts, g))

    def value(self, now_minute_ts: int, current: VwapAcc | None = None) -> VwapAcc:
        cut = now_minute_ts - (self.minutes - 1) * 60_000_000_000
        while self.groups and self.groups[0][0] < cut:
            self.groups.popleft()
        acc = VwapAcc()
        for _, g in self.groups:
            acc.merge(g)
        if current is not None:
            acc.merge(current)
        return acc


@dataclass
class WindowVwap:
    """The fund's VWAP, continuous from one session to the next (owner 2026-12-21 03:52, "make VWAP continuous
    everywhere"): a rolling VWAP over the last ``size`` traded minutes — one session's worth (375) — so it never
    resets at the open. Yesterday's minutes (CANDLE tier, from the stored 1-minute candles) roll off one by one as
    today's arrive: at 09:15 it continues from yesterday's closing VWAP, and by the close it equals today's own
    session VWAP. Counted in traded minutes, not clock time, so the overnight gap does not empty the window (the
    TradingView Rolling VWAP's "minimum values" rule, by construction)."""

    size: int
    groups: deque[tuple[int, VwapAcc]] = field(default_factory=deque)
    _closed: VwapAcc | None = None  # all but the newest minute, rebuilt when a minute rolls

    def push(self, minute_ts: int, g: VwapAcc) -> None:
        """A new minute's group (the same object keeps filling while that minute is open)."""
        if self.groups and minute_ts <= self.groups[-1][0]:
            return
        self.groups.append((minute_ts, g))
        while len(self.groups) > self.size:
            self.groups.popleft()
        self._closed = None

    def acc(self) -> VwapAcc:
        if not self.groups:
            return VwapAcc()
        if self._closed is None:
            agg = VwapAcc()
            for _, g in list(self.groups)[:-1]:
                agg.merge(g)
            self._closed = agg
        out = self._closed.copy()
        out.merge(self.groups[-1][1])
        return out


def continuous_vwap_series(bars: Sequence[Mapping[str, object]], size: int) -> list[float | None]:
    """``WindowVwap`` over 1-minute candles (``h``, ``l``, ``c``, ``v``; typical price), one value per bar, oldest
    first: the chart's and the replays' continuous VWAP. A bar without volume keeps the previous value."""
    win: deque[tuple[float, float]] = deque()
    pv = vol = 0.0
    out: list[float | None] = []
    for b in bars:
        h, lo, c, v = (b.get(k) for k in ("h", "l", "c", "v"))
        if isinstance(h, int | float) and isinstance(lo, int | float) and isinstance(c, int | float) \
                and isinstance(v, int | float) and v > 0:  # fmt: skip
            x = (float(h) + float(lo) + float(c)) / 3 * float(v)
            win.append((x, float(v)))
            pv += x
            vol += float(v)
            while len(win) > size:
                ox, ov = win.popleft()
                pv -= ox
                vol -= ov
        out.append(round(pv / vol, 2) if vol > 0 else None)
    return out


@dataclass(frozen=True, slots=True)
class Anchor:
    label: str  # SESSION_HIGH | SESSION_LOW | SWING_HIGH | SWING_LOW | GAP_OPEN | EVENT:<name>
    anchor_ts: int  # minute ts (ns)
    anchor_price: float


def position(price: float | None, vwap: float | None, at_pts: float) -> str | None:
    """ABOVE / BELOW / AT (within ``VWAP_AT_PTS``) — §4.7."""
    if price is None or vwap is None:
        return None
    if abs(price - vwap) <= at_pts:
        return "AT"
    return "ABOVE" if price > vwap else "BELOW"


def vwap_slope(minute_values: Sequence[float], sigma: float | None) -> tuple[float | None, float | None]:
    """OLS slope of the last ``VWAP_SLOPE_MIN`` per-minute VWAPs, points per minute, and the same
    normalised by the session σ (points per minute per σ) — "signed and normalised", §4.7."""
    s = ols_slope(list(minute_values))
    return s, (None if s is None or not sigma else s / sigma)


def band_state(z: float | None, ks: Sequence[float]) -> str | None:
    """Which band the price sits between: ``INSIDE_1``, ``1_2``, ``2_3``, ``BEYOND_3``, signed by side."""
    if z is None:
        return None
    a = abs(z)
    edges = sorted(ks)
    side = "+" if z >= 0 else "-"
    if a < edges[0]:
        return f"INSIDE_{edges[0]:g}"
    for lo, hi in pairwise(edges):
        if a < hi:
            return f"{side}{lo:g}_{hi:g}"
    return f"{side}BEYOND_{edges[-1]:g}"


def vwap_crosses(closes_minus_vwap: Sequence[float]) -> int:
    """Count of sign changes of (bar close − VWAP at that close); exact zeros keep the previous sign."""
    n, last = 0, 0
    for x in closes_minus_vwap:
        s = (x > 0) - (x < 0)
        if s == 0:
            continue
        if last and s != last:
            n += 1
        last = s
    return n


@dataclass(frozen=True, slots=True)
class Reconcile:
    drift: float | None
    flag: str | None  # None | VWAP_DRIFT | VWAP_UNRELIABLE
    volume_diff_pct: float | None


def reconcile_atp(  # noqa: PLR0917
    vwap: float | None, atp: float | None, s0: float, feed_volume: float | None, warn: float, fail: float
) -> Reconcile:
    """§4.6: drift against the feed's ``atp``. Both values are always published; never switch to ``atp``."""
    if vwap is None or atp is None:
        return Reconcile(None, None, None)
    drift = abs(vwap - atp)
    flag = "VWAP_UNRELIABLE" if drift > fail else "VWAP_DRIFT" if drift > warn else None
    vd = None if not feed_volume else abs(s0 - feed_volume) / feed_volume
    return Reconcile(drift, flag, vd)
