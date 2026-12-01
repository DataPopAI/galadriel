"""Development states, trap zones and magnets (Orderbook §6.7.8, §6.8, §8).

A detector firing is an **observation**, not a finding: each concept is tracked per price band and
only ``CONFIRMED`` reaches the Execution Desk (§6.8). Trap zones are their own display layer and are
**not** merged into the level set (§6.7.8). Magnets are advisory and enter decisions only as ``b5``.
Levels are published as **prices**, never distances (§12.1).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.core import norm_by_max
from engine.ob.footprint import Bar

__all__ = [
    "Development",
    "MagnetCandidate",
    "MagnetSelector",
    "TrapBook",
    "TrapZone",
    "magnet_score",
    "magnet_weights",
]

# -- §6.8 development state ---------------------------------------------------------------------------


@dataclass
class _Tracked:
    concept: str
    band: int
    bars_seen: int
    first_bar: int
    last_bar: int
    state: str  # FIRED | DEVELOPING | CONFIRMED


@dataclass
class Development:
    """``(concept, price_band)`` → FIRED / DEVELOPING / CONFIRMED / STALE, per completed 1-minute bar."""

    band_ticks: int
    stale_bars: int
    min_bars: Mapping[str, int]
    tracked: dict[tuple[str, int], _Tracked] = field(default_factory=dict)

    def band(self, price_ticks: int) -> int:
        return (price_ticks // self.band_ticks) * self.band_ticks

    def on_bar(self, bar_index: int, fired: Sequence[tuple[str, int]]) -> list[tuple[str, int, str]]:
        """``fired``: ``(concept, price_ticks)`` seen on this bar. Returns state changes ``(concept, band, state)``."""
        changes = []
        seen: set[tuple[str, int]] = set()
        for concept, price in fired:
            if concept not in self.min_bars:
                raise KeyError(f"no min_bars_context for concept {concept!r} (Orderbook §6.8.2)")
            key = (concept, self.band(price))
            if key in seen:
                continue  # one observation per concept and band per bar
            seen.add(key)
            t = self.tracked.get(key)
            if t is None:
                t = _Tracked(concept, key[1], 0, bar_index, bar_index, "FIRED")
                self.tracked[key] = t
            t.bars_seen += 1
            t.last_bar = bar_index
            new = (
                "CONFIRMED" if t.bars_seen >= self.min_bars[concept] else ("DEVELOPING" if t.bars_seen > 1 else "FIRED")
            )
            if new != t.state or t.bars_seen == 1:
                t.state = new
                changes.append((concept, key[1], new))
        for key, t in list(self.tracked.items()):
            if bar_index - t.last_bar > self.stale_bars:
                del self.tracked[key]
                changes.append((t.concept, t.band, "STALE"))
        return changes

    def fired(self) -> list[_Tracked]:
        return [t for t in self.tracked.values() if t.state != "CONFIRMED"]

    def confirmed(self) -> list[_Tracked]:
        return [t for t in self.tracked.values() if t.state == "CONFIRMED"]


# -- §6.7.8 trap zones ---------------------------------------------------------------------------------


@dataclass
class TrapZone:
    side: str  # TRAPPED_BUYERS | TRAPPED_SELLERS
    low: int  # ticks
    high: int
    source: str  # trapped_trader | liquidity_sweep | failed_auction
    bar_ts: int
    state: str = "FIRED"  # FIRED → ACTIVE (confirmed) → TESTED → RELEASED → removed; EXPIRED at session end
    confirmed_at: int | None = None
    released_at: int | None = None
    inside: bool = False


def trapped_trader(  # noqa: PLR0917
    bar: Bar,
    imbalances: Mapping[int, str],
    bucket_ticks: int,
    atr: float | None,
    dist_atr: float,
    floor_pts: float,
    tick: float,
) -> list[TrapZone]:
    """``trapped_trader`` (orderflow_knowledge): a buy (sell) imbalance near the bar high (low), bar closing against it.

    ``tol = max(TRAP_DIST_FROM_EXTREME_ATR · atr, TRAP_DIST_FLOOR_PTS)``; null ATR → no trap is detectable.
    """
    if atr is None:
        return []
    tol = round(max(dist_atr * atr, floor_pts) / tick)
    out = []
    buys = [p for p, d in imbalances.items() if d == "BUY" and p + bucket_ticks - 1 >= bar.high - tol]
    sells = [p for p, d in imbalances.items() if d == "SELL" and p <= bar.low + tol]
    if buys and bar.close < bar.open:
        out.append(TrapZone("TRAPPED_BUYERS", min(buys), bar.high, "trapped_trader", bar.bar_ts))
    if sells and bar.close > bar.open:
        out.append(TrapZone("TRAPPED_SELLERS", bar.low, max(sells) + bucket_ticks - 1, "trapped_trader", bar.bar_ts))
    return out


@dataclass
class TrapBook:
    fade_ns: int
    max_visible: int
    zones: list[TrapZone] = field(default_factory=list)

    def on_bar(self, bar: Bar, new: Sequence[TrapZone]) -> list[TrapZone]:
        """Advance every zone on a completed bar, then add the bar's FIRED traps. Returns state changes."""
        changed = []
        for z in self.zones:
            if z.state == "FIRED":
                # CONFIRMED only when the next completed bar does not reclaim the zone (min_bars_context 2)
                reclaimed = bar.close >= z.low if z.side == "TRAPPED_BUYERS" else bar.close <= z.high
                if reclaimed:
                    z.state = "DISCARDED"
                else:
                    z.state, z.confirmed_at = "ACTIVE", bar.bar_ts
                changed.append(z)
                continue
            if z.state in ("ACTIVE", "TESTED"):
                release = (z.side == "TRAPPED_BUYERS" and bar.close > z.high and bar.delta > 0) or (
                    z.side == "TRAPPED_SELLERS" and bar.close < z.low and bar.delta < 0
                )
                if release:
                    z.state, z.released_at = "RELEASED", bar.bar_ts
                    changed.append(z)
                    continue
                touched = bar.low <= z.high and bar.high >= z.low
                if touched:
                    z.inside = True
                elif z.inside:
                    z.inside = False
                    left_trap_side = bar.high < z.low if z.side == "TRAPPED_BUYERS" else bar.low > z.high
                    if left_trap_side and z.state == "ACTIVE":
                        z.state = "TESTED"
                        changed.append(z)
        self.zones = [
            z
            for z in self.zones
            if z.state != "DISCARDED"
            and not (z.state == "RELEASED" and z.released_at is not None and bar.bar_ts - z.released_at > self.fade_ns)
        ]
        self.zones.extend(new)
        return changed

    def visible(self, price_ticks: int | None) -> list[TrapZone]:
        """Only confirmed traps are drawn or published; nearest to price first, at most ``MAX_TRAP_ZONES``."""
        zs = [z for z in self.zones if z.state in ("ACTIVE", "TESTED", "RELEASED")]
        if price_ticks is not None:
            zs.sort(
                key=lambda z: (
                    0 if z.low <= price_ticks <= z.high else min(abs(price_ticks - z.low), abs(price_ticks - z.high))
                )
            )
        return zs[: self.max_visible]

    def expire_session(self) -> None:
        for z in self.zones:
            z.state = "EXPIRED"
        self.zones = []


# -- §8 magnets ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MagnetCandidate:
    price_ticks: int
    resting_qty: float
    vol_at_price: float | None  # from the Indicators profile; None when unavailable
    is_poc_or_hvn: bool | None
    persistence: float | None
    source: str  # BID_LIQ | ASK_LIQ | HVN | POC


def magnet_weights(
    weights: Mapping[str, float], profile_available: bool, degraded: Mapping[str, float]
) -> Mapping[str, float]:
    """§8.2: with the profile unavailable, w2 = w3 = 0 and the survivors renormalised (0.64 / 0.36)."""
    return weights if profile_available else degraded


def magnet_score(c: MagnetCandidate, cands: Sequence[MagnetCandidate], w: Mapping[str, float]) -> float | None:
    """``w1·norm(resting) + w2·norm(volAtPrice) + w3·isPOC_or_HVN + w4·persistence``; null if a used term is null."""
    terms: list[float] = []
    n1 = norm_by_max(c.resting_qty, [x.resting_qty for x in cands])
    if w["w1"]:
        if n1 is None:
            return None
        terms.append(w["w1"] * n1)
    if w["w2"]:
        vols = [x.vol_at_price for x in cands if x.vol_at_price is not None]
        n2 = norm_by_max(c.vol_at_price, vols) if c.vol_at_price is not None else None
        if n2 is None:
            return None
        terms.append(w["w2"] * n2)
    if w["w3"]:
        if c.is_poc_or_hvn is None:
            return None
        terms.append(w["w3"] * (1.0 if c.is_poc_or_hvn else 0.0))
    if w["w4"]:
        if c.persistence is None:
            return None
        terms.append(w["w4"] * c.persistence)
    return sum(terms)


@dataclass
class MagnetSelector:
    """One side's magnet, with minimum distance, floor, and hysteresis + hold (§8.3)."""

    side: str  # BUY (below price) | SELL (above price)
    hysteresis: float
    hold_ns: int | None  # MAGNET_HOLD_SEC; None = SPEC_GAP → no magnet can be held or switched
    current: tuple[int, float] | None = None  # (price_ticks, score)
    _challenger: tuple[int, int] | None = None  # (price_ticks, since_ns)

    def select(
        self,
        scored: Sequence[tuple[MagnetCandidate, float | None]],
        price_ticks: int,
        min_dist_ticks: int,
        min_score: float,
        now_ns: int,
    ) -> tuple[int, float] | None:
        if self.hold_ns is None:
            self.current = None
            return None
        ok = [
            (c.price_ticks, s)
            for c, s in scored
            if s is not None
            and s >= min_score
            and (
                c.price_ticks <= price_ticks - min_dist_ticks
                if self.side == "BUY"
                else c.price_ticks >= price_ticks + min_dist_ticks
            )
        ]
        if not ok:
            self.current, self._challenger = None, None
            return None
        best = max(ok, key=lambda x: (x[1], -abs(x[0] - price_ticks)))
        if self.current is None or all(p != self.current[0] for p, _ in ok):
            self.current, self._challenger = best, None
            return self.current
        cur_score = next(s for p, s in ok if p == self.current[0])
        self.current = (self.current[0], cur_score)
        if best[0] != self.current[0] and best[1] >= cur_score + self.hysteresis:
            if self._challenger is None or self._challenger[0] != best[0]:
                self._challenger = (best[0], now_ns)
            elif now_ns - self._challenger[1] >= self.hold_ns:
                self.current, self._challenger = best, None
        else:
            self._challenger = None
        return self.current
