"""Trade bubbles and cluster zones (Orderbook §6.6). Display layers on the footprint, plus levels.

A bubble sits at the **price where the volume traded**, never pinned to a bar end (§6.6.2); one at a
bar extreme gets a halo (the ``heavy_extreme`` case). Radius scales with √volume (§6.6.3). Every
bubble here is a ``VOLUME_BURST``: prints are derived from cumulative volume (``TRADE_SIZE_DERIVED``,
§6.6.4), so none may be described as one large order.

Clusters are emitted as instances of the ``order_block`` / ``liquidity_pool`` primitives
(§6.6.6) — never a separate scoring path.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from engine.core import percentile_rank
from engine.ob.footprint import Bar
from engine.ob.pctile import Dist

__all__ = ["Bubble", "Cluster", "ClusterBook", "bubble_radius", "select_bubbles"]


@dataclass(frozen=True, slots=True)
class Bubble:
    bar_ts: int
    price_ticks: int  # bucket
    side: str  # BUY | SELL
    vol: int
    at_extreme: bool  # halo
    label: str  # VOLUME_BURST (+ TRADE_SIZE_DERIVED) — never LARGE_PRINT from a derived feed


def bubble_radius(v: float, vmin: float, vmax: float, r_min: float, r_max: float) -> float | None:
    """``R_MIN + (R_MAX − R_MIN)·√((v − vmin)/(vmax − vmin))``, capped at ``R_MAX`` (§6.6.3)."""
    if vmax <= vmin:
        return None
    x = min(max((v - vmin) / (vmax - vmin), 0.0), 1.0)
    return r_min + (r_max - r_min) * math.sqrt(x)


def select_bubbles(bar: Bar, dist: Dist, min_pctile: float, bucket_ticks: int, derived: bool) -> list[Bubble]:
    """Cells at or above ``BUBBLE_MIN_PCTILE`` of this session's per-bucket-per-bar volumes (§6.6.3).

    The bubble's side is the cell's dominant aggressor; an exactly balanced cell has no side and is
    not drawn as one.
    """
    out = []
    hi_b = (bar.high // bucket_ticks) * bucket_ticks
    lo_b = (bar.low // bucket_ticks) * bucket_ticks
    for k, c in bar.cells.items():
        r = dist.rank(c.vol)
        if r is None or r < min_pctile or c.ask_vol == c.bid_vol:
            continue
        side = "BUY" if c.ask_vol > c.bid_vol else "SELL"
        out.append(Bubble(bar.bar_ts, k, side, c.vol, k in (hi_b, lo_b), "VOLUME_BURST" if derived else "LARGE_PRINT"))
    return sorted(out, key=lambda b: (b.price_ticks, b.side))


@dataclass
class Cluster:
    zone_id: str
    side: str
    lo: int  # ticks
    hi: int
    first_bar_ts: int
    members: list[Bubble]
    state: str = "FORMING"  # FORMING → ACTIVE → TESTED → BROKEN → EXPIRED
    last_state_ts: int = 0
    inside: bool = False  # price currently inside the zone (for TESTED)
    entered_from: str | None = None

    @property
    def volume(self) -> int:
        return sum(m.vol for m in self.members)

    @property
    def primitive(self) -> str:
        """§6.6.6: a heavy one-sided cluster is an ``order_block`` instance; its id carries the side."""
        return f"order_block:{'bullish' if self.side == 'BUY' else 'bearish'}"


@dataclass
class ClusterBook:
    min_bubbles: int
    band_ticks: int
    window_bars: int
    clear_ticks: int
    clusters: list[Cluster] = field(default_factory=list)
    bubbles: list[Bubble] = field(default_factory=list)
    _seq: int = 0

    def add_bar(self, bar: Bar, new: list[Bubble], bar_index: dict[int, int]) -> list[Cluster]:
        """Add a bar's bubbles; form clusters; advance lifecycles on the bar's close. Returns new clusters."""
        self.bubbles.extend(new)
        formed = []
        for b in new:
            if any(c.side == b.side and c.lo <= b.price_ticks <= c.hi and c.state != "BROKEN" for c in self.clusters):
                for c in self.clusters:
                    if c.side == b.side and c.lo <= b.price_ticks <= c.hi and c.state != "BROKEN":
                        c.members.append(b)
                        break
                continue
            i_now = bar_index[b.bar_ts]
            cands = [
                x
                for x in self.bubbles
                if x.side == b.side
                and 0 <= i_now - bar_index.get(x.bar_ts, -(10**9)) < self.window_bars
                and not any(c.side == x.side and c.lo <= x.price_ticks <= c.hi for c in self.clusters)
            ]
            # the densest band of width CLUSTER_BAND_PTS containing this bubble
            best: list[Bubble] = []
            for lo in sorted(
                {x.price_ticks for x in cands if b.price_ticks - self.band_ticks <= x.price_ticks <= b.price_ticks}
            ):
                grp = [x for x in cands if lo <= x.price_ticks <= lo + self.band_ticks]
                if len(grp) > len(best):
                    best = grp
            if len(best) >= self.min_bubbles:
                self._seq += 1
                c = Cluster(
                    f"{b.side[0]}{self._seq}",
                    b.side,
                    min(x.price_ticks for x in best),
                    max(x.price_ticks for x in best),
                    min(x.bar_ts for x in best),
                    best,
                    last_state_ts=bar.bar_ts,
                )
                self.clusters.append(c)
                formed.append(c)
        self._advance(bar)
        return formed

    def _advance(self, bar: Bar) -> None:
        for c in self.clusters:
            if c.state in ("BROKEN", "EXPIRED"):
                continue
            if c.state == "FORMING" and bar.bar_ts > c.last_state_ts:
                c.state, c.last_state_ts = "ACTIVE", bar.bar_ts
            # BROKEN: a close beyond the far edge by CLUSTER_CLEAR_PTS with agreeing delta (§6.6.5)
            if c.side == "BUY" and bar.close <= c.lo - self.clear_ticks and bar.delta < 0:
                c.state, c.last_state_ts = "BROKEN", bar.bar_ts
                continue
            if c.side == "SELL" and bar.close >= c.hi + self.clear_ticks and bar.delta > 0:
                c.state, c.last_state_ts = "BROKEN", bar.bar_ts
                continue
            touched = bar.low <= c.hi and bar.high >= c.lo
            if touched and not c.inside:
                c.inside = True
                c.entered_from = "ABOVE" if bar.open > c.hi else "BELOW" if bar.open < c.lo else c.entered_from
            elif c.inside and not touched:
                c.inside = False
                left = "ABOVE" if bar.low > c.hi else "BELOW"
                if c.state in ("ACTIVE", "TESTED") and left == c.entered_from:
                    c.state, c.last_state_ts = "TESTED", bar.bar_ts

    def strength(self, c: Cluster) -> float | None:
        """Percentile strength of the cluster's volume among this session's clusters — opacity only."""
        vols = [x.volume for x in self.clusters]
        r = percentile_rank(c.volume, vols, 1)
        return None if r is None else r / 100.0

    def alpha(self, c: Cluster, base: float, top: float) -> float | None:
        s = self.strength(c)
        return None if s is None else base + (top - base) * s
