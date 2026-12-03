"""Noise reduction in the chain: truncation, liquidity, sanity, smoothing (Options §3).

Each stage reports what it removed and why (§3.5) — a strike that disappears silently is a strike the
log will blame on the feed. ``spread_frac`` is the median over ``SPREAD_SAMPLE_SEC`` (§7.A.2) from the
one ``spread_frac`` function in ``engine.core``; below ``SPREAD_MIN_SAMPLES`` quotes it is null and the
strike is ineligible. The arbitrage floor is taken against the **per-expiry** reference (§3.3).
"""

from __future__ import annotations

import math
import statistics
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from engine.core import spread_frac
from engine.opt.chain import Chain, Leg

__all__ = [
    "FilterResult",
    "IvEwma",
    "LiquidityParams",
    "OiWindow",
    "SpreadSampler",
    "StaleQuotes",
    "arbitrage_reason",
    "filter_chain",
    "greek_reason",
    "liquidity_reason",
    "nearest_liquid_expiry",
    "normalised_theta",
]


@dataclass(frozen=True, slots=True)
class LiquidityParams:
    spread_hard_max: float
    min_volume: float
    min_oi: float
    min_premium: float
    arb_tol_pts: float


@dataclass
class SpreadSampler:
    """Quotes per symbol over ``SPREAD_SAMPLE_SEC``; the median is what the fund would actually pay."""

    window_sec: float
    min_samples: int
    q: dict[str, deque[tuple[float, float]]] = field(default_factory=dict)

    def add(self, symbol: str, bid: float | None, ask: float | None, ts: float) -> None:
        s = spread_frac(bid, ask)
        if s is None:
            return
        d = self.q.setdefault(symbol, deque())
        d.append((ts, s))
        while d and ts - d[0][0] > self.window_sec:
            d.popleft()

    def median(self, symbol: str, now: float) -> float | None:
        d = self.q.get(symbol)
        if not d:
            return None
        xs = [s for t, s in d if now - t <= self.window_sec]
        return statistics.median(xs) if len(xs) >= self.min_samples else None


@dataclass
class StaleQuotes:
    """``ltp`` unchanged for ``STALE_QUOTE_TICKS`` refreshes while the reference moved > ``STALE_QUOTE_FP_MOVE``."""

    ticks: int
    ref_move: float
    hist: dict[str, deque[tuple[float | None, float | None]]] = field(default_factory=dict)

    def update(self, symbol: str, ltp: float | None, ref: float | None) -> bool:
        d = self.hist.setdefault(symbol, deque(maxlen=self.ticks))
        d.append((ltp, ref))
        if len(d) < self.ticks or ltp is None:
            return False
        ltps = {x[0] for x in d}
        refs = [x[1] for x in d if x[1] is not None]
        return len(ltps) == 1 and len(refs) == self.ticks and max(refs) - min(refs) > self.ref_move


@dataclass
class IvEwma:
    """Per-strike IV EWMA, half-life ``IV_EWMA_SEC`` (§3.4): raw per-refresh IV jitters with the quote."""

    halflife_sec: float
    v: dict[str, tuple[float, float]] = field(default_factory=dict)  # symbol -> (value, ts)

    def update(self, symbol: str, iv: float | None, ts: float) -> float | None:
        if iv is None:
            prev = self.v.get(symbol)
            return None if prev is None else prev[0]
        prev = self.v.get(symbol)
        if prev is None:
            self.v[symbol] = (iv, ts)
            return iv
        a = 1 - math.exp(-math.log(2) * max(ts - prev[1], 0.0) / self.halflife_sec)
        val = prev[0] + a * (iv - prev[0])
        self.v[symbol] = (val, ts)
        return val


@dataclass
class OiWindow:
    """OI per symbol over time; change over ``OI_WINDOW_MIN`` needs an observation at or before now − W."""

    window_sec: float
    q: dict[str, deque[tuple[float, float]]] = field(default_factory=dict)

    def add(self, symbol: str, oi: float | None, ts: float) -> None:
        if oi is None:
            return
        d = self.q.setdefault(symbol, deque())
        if d and d[-1][1] == oi:
            return  # OI only changes periodically: store changes, not every poll
        d.append((ts, oi))
        while len(d) > 2 and ts - d[1][0] >= self.window_sec:
            d.popleft()

    def seed(self, symbol: str, points: list[tuple[float, float]]) -> None:
        """Merge earlier observations (e.g. 1-minute history OI from before a late start) into the
        window, oldest first; changes only, the newest kept as-is."""
        merged = sorted({*self.q.get(symbol, deque()), *((float(t), float(o)) for t, o in points)})
        d: deque[tuple[float, float]] = deque()
        for t, oi in merged:
            if not d or d[-1][1] != oi:
                d.append((t, oi))
        while len(d) > 2 and d[-1][0] - d[1][0] >= self.window_sec:
            d.popleft()
        self.q[symbol] = d

    def change(self, symbol: str, now: float) -> tuple[float | None, float | None]:
        """(ΔOI over the window, OI at the window start). Null until the window is covered."""
        d = self.q.get(symbol)
        if not d or now - d[0][0] < self.window_sec:
            return None, None
        base = d[0][1]
        for t, oi in d:
            if now - t >= self.window_sec:
                base = oi
        return d[-1][1] - base, base


def normalised_theta(leg: Leg) -> float | None:
    """A long option's theta is negative; a feed that reports a positive magnitude is normalised (§3.3)."""
    return None if leg.theta is None else -abs(leg.theta)


def greek_reason(leg: Leg) -> str | None:
    if leg.delta is None or leg.gamma is None or leg.vega is None:
        return "GREEKS_MISSING"
    if leg.kind == "CE" and not 0.0 <= leg.delta <= 1.0:
        return "DELTA_RANGE"
    if leg.kind == "PE" and not -1.0 <= leg.delta <= 0.0:
        return "DELTA_RANGE"
    if leg.gamma < 0 or leg.vega < 0:
        return "GREEK_SIGN"
    return None


def arbitrage_reason(leg: Leg, ref: float | None, tol: float) -> str | None:
    """Below intrinsic against the PER-EXPIRY reference, less a one-tick allowance (§3.3)."""
    if ref is None or leg.ltp is None:
        return None
    intrinsic = max(0.0, ref - leg.strike) if leg.kind == "CE" else max(0.0, leg.strike - ref)
    return "BELOW_INTRINSIC" if leg.ltp < intrinsic - tol else None


def liquidity_reason(leg: Leg, spread_med: float | None, p: LiquidityParams) -> str | None:
    if not leg.bid or leg.bid <= 0:
        return "ZERO_BID"
    if not leg.ask or leg.ask <= 0:
        return "ZERO_ASK"
    if spread_med is None:
        return "SPREAD_UNSAMPLED"
    if spread_med > p.spread_hard_max:
        return f"SPREAD_{spread_med * 100:.1f}PCT"
    if leg.volume is None or leg.volume < p.min_volume:
        return "LOW_VOLUME"
    if leg.oi is None or leg.oi < p.min_oi:
        return "LOW_OI"
    if leg.ltp is None or leg.ltp < p.min_premium:
        return "LOW_PREMIUM"
    return None


@dataclass
class FilterResult:
    kept: list[Leg]
    removed: list[dict[str, object]]
    after_liquidity: int
    after_sanity: int
    requested: int


def filter_chain(  # noqa: PLR0917
    chain: Chain,
    ref: float | None,
    p: LiquidityParams,
    spreads: SpreadSampler,
    stale: StaleQuotes,
    now: float,
    iv_outliers: Iterable[str] = (),
) -> FilterResult:
    """Stage 2 (liquidity) then Stage 3 (stale, IV outlier, greeks, arbitrage). Removals carry reasons."""
    removed: list[dict[str, object]] = []
    stage2: list[Leg] = []
    for x in chain.legs:
        r = liquidity_reason(x, spreads.median(x.symbol, now), p)
        if r:
            removed.append({"strike": x.strike, "type": x.kind, "reason": r})
        else:
            stage2.append(x)
    out_iv = set(iv_outliers)
    kept: list[Leg] = []
    for x in stage2:
        is_stale = stale.update(x.symbol, x.ltp, ref)
        r = (
            "STALE_STRIKE" if is_stale
            else "IV_OUTLIER" if x.symbol in out_iv
            else greek_reason(x) or arbitrage_reason(x, ref, p.arb_tol_pts)
        )  # fmt: skip
        if r:
            removed.append({"strike": x.strike, "type": x.kind, "reason": r})
        else:
            kept.append(x)
    return FilterResult(kept, removed, len(stage2), len(kept), len({x.strike for x in chain.legs}))


def nearest_liquid_expiry(
    chains: Sequence[Chain], refs: Mapping[object, float | None], min_volume: float, min_oi: float
) -> Chain | None:
    """§3.1: the nearest expiry whose ATM ±2 strikes have median volume and median OI above the Stage 2
    thresholds — the same thresholds, so there is one definition of "liquid"."""
    for c in sorted((c for c in chains if c.expiry is not None), key=lambda c: c.expiry):  # type: ignore[arg-type,return-value]
        ref = refs.get(c.expiry)
        if ref is None:
            continue
        ks = sorted(c.strikes(), key=lambda k: abs(k - ref))[:5]
        legs = [x for x in c.legs if x.strike in ks]
        vols = [x.volume for x in legs if x.volume is not None]
        ois = [x.oi for x in legs if x.oi is not None]
        if vols and ois and statistics.median(vols) >= min_volume and statistics.median(ois) >= min_oi:
            return c
    return None
