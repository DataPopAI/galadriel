"""Liquidity pools, sweeps and failed auctions — the two remaining trap-zone sources (Orderbook §6.7.8).

Primitives from ``orderflow_knowledge.yaml`` (``liquidity_primitives``), encoded as mechanics, never
as folklore; every threshold is **provisional** and PAPER-only until the Training Desk fits it.

``liquidity_pool``: stops rest just beyond a swing high/low, the prior day's extremes, or a round
number. ``pool_price = level ± max(POOL_BUFFER_ATR · atr, POOL_BUFFER_MIN_PTS)``. A swing counts only
if it is at least ``POOL_MIN_SWING_PTS`` from the previous opposite swing.

``liquidity_sweep``: price trades beyond ``pool_price`` by ``≥ SWEEP_MIN_PENETRATION_ATR · atr``,
stays beyond for ``≤ SWEEP_MAX_TIME_BEYOND_SEC``, returns inside by ``≥ SWEEP_MIN_REVERSAL_ATR · atr``,
on a bar-volume percentile ``≥ SWEEP_MIN_VOL_PCTILE``. Trap band: swept level → sweep extreme.

``failed_auction``: price trades beyond the level, the volume beyond ranks ``≤
FAILED_AUCTION_MAX_VOL_PCTILE``, and it returns inside within ``FAILED_AUCTION_MAX_MIN``. Distinct from a
sweep (slower, no spike): an excursion that qualifies as a sweep is never also a failed auction.
Trap band: level → furthest excursion.

Interpretations, stated so they can be challenged:

* *Time beyond* is measured on prints (exchange-derived trade time), from the first print beyond
  ``pool_price`` to the first print back inside it.
* The sweep's reversal must be reached by the close of the bar after the return bar, i.e. within
  ``MIN_BARS_CONTEXT.liquidity_sweep`` (2) bars — the book's "bar closes back against the extreme".
* ``volume_pctile`` (sweep) is the highest 1-minute bar volume among the bars of the excursion;
  ``volume_beyond_pctile`` (failed auction) is the volume traded beyond the level per minute beyond,
  both ranked against the session's 1-minute bar volumes (§6.10 sources: TODAY / PRIOR / NONE).
* A level is consumed by its first resolved excursion (sweep, failed auction or acceptance beyond
  ``FAILED_AUCTION_MAX_MIN``): its stops are gone. A null ATR or a null percentile detects nothing.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from engine.exe.swing import Swing
from engine.ob.levels import TrapZone

__all__ = ["ExcursionTracker", "LiquidityParams", "Pool", "liquidity_pools"]

NS = 1_000_000_000


@dataclass(frozen=True, slots=True)
class LiquidityParams:
    buffer_atr: float
    buffer_min_pts: float
    min_swing_pts: float
    round_step: float
    sweep_pen_atr: float
    sweep_max_beyond_sec: float
    sweep_rev_atr: float
    sweep_min_vol_pctile: float
    sweep_confirm_bars: int
    fa_max_min: float
    fa_max_vol_pctile: float


@dataclass(frozen=True, slots=True)
class Pool:
    side: str  # BUY_SIDE (above: short stops) | SELL_SIDE (below: long stops)
    level: int  # ticks
    pool_price: int  # ticks
    source: str  # SWING_HIGH | SWING_LOW | PDH | PDL | ROUND


def liquidity_pools(  # noqa: PLR0917
    swings: Sequence[Swing],
    pdh: float | None,
    pdl: float | None,
    price: float,
    atr: float | None,
    p: LiquidityParams,
    tick: float,
) -> list[Pool]:
    """Pools on the correct side of ``price``: buy-side above, sell-side below. Null ATR → none."""
    if atr is None:
        return []
    buf = max(p.buffer_atr * atr, p.buffer_min_pts)
    levels: list[tuple[str, float, str]] = []
    for i, s in enumerate(swings):
        prev = next((x for x in reversed(swings[:i]) if x.kind != s.kind), None)
        if prev is not None and abs(s.price - prev.price) >= p.min_swing_pts:
            levels.append(("BUY_SIDE" if s.kind == "HIGH" else "SELL_SIDE", s.price, f"SWING_{s.kind}"))
    if pdh is not None:
        levels.append(("BUY_SIDE", pdh, "PDH"))
    if pdl is not None:
        levels.append(("SELL_SIDE", pdl, "PDL"))
    up = math.floor(price / p.round_step) * p.round_step + p.round_step
    dn = math.ceil(price / p.round_step) * p.round_step - p.round_step
    levels += [("BUY_SIDE", up, "ROUND"), ("SELL_SIDE", dn, "ROUND")]
    out: dict[tuple[str, int], Pool] = {}
    for side, lvl, src in levels:
        if (side == "BUY_SIDE" and lvl <= price) or (side == "SELL_SIDE" and lvl >= price):
            continue  # already through: not a pool any more
        pp = lvl + buf if side == "BUY_SIDE" else lvl - buf
        key = (side, round(lvl / tick))
        out.setdefault(key, Pool(side, key[1], round(pp / tick), src))
    return sorted(out.values(), key=lambda x: (x.side, x.level))


@dataclass
class _Excursion:
    pool: Pool
    entered_ns: int  # first print beyond the level
    ext: int  # furthest price reached (ticks)
    vol_beyond: int = 0
    pool_in_ns: int | None = None  # first print beyond pool_price
    pool_out_ns: int | None = None  # first print back inside pool_price after pool_in
    bars: set[int] = field(default_factory=set)
    returned_ns: int | None = None  # first print back inside the level
    return_bar: int | None = None
    sweep_candidate: bool = False


@dataclass
class ExcursionTracker:
    p: LiquidityParams
    tick: float
    pools: list[Pool] = field(default_factory=list)
    consumed: set[tuple[str, int]] = field(default_factory=set)
    live: dict[tuple[str, int], _Excursion] = field(default_factory=dict)

    def set_pools(self, pools: Sequence[Pool]) -> None:
        """Refresh the watched pools (each bar); an open excursion keeps its own pool."""
        self.pools = [x for x in pools if (x.side, x.level) not in self.consumed]

    def on_print(self, price: int, qty: int, ts_ns: int, bar_ts: int) -> None:
        watched = {(x.side, x.level): x for x in self.pools}
        for k, x in list(watched.items()) + [(k, e.pool) for k, e in self.live.items() if k not in watched]:
            up = x.side == "BUY_SIDE"
            beyond_level = price > x.level if up else price < x.level
            beyond_pool = price > x.pool_price if up else price < x.pool_price
            e = self.live.get(k)
            if e is None:
                if beyond_level:
                    self.live[k] = e = _Excursion(x, ts_ns, price)
                else:
                    continue
            if e.returned_ns is not None:
                if beyond_level and not e.sweep_candidate:
                    e.returned_ns = e.return_bar = None  # back out before resolution: one excursion
                elif beyond_pool and e.sweep_candidate:
                    e.sweep_candidate = False  # re-penetrated: not a sweep; the excursion continues
                    e.returned_ns = e.return_bar = None
                    e.pool_out_ns = None
                else:
                    continue
            if beyond_level:
                e.vol_beyond += qty
                e.bars.add(bar_ts)
                e.ext = max(e.ext, price) if up else min(e.ext, price)
            if beyond_pool and e.pool_in_ns is None:
                e.pool_in_ns = ts_ns
            if e.pool_in_ns is not None and e.pool_out_ns is None and not beyond_pool:
                e.pool_out_ns = ts_ns
            if not beyond_level:
                e.returned_ns, e.return_bar = ts_ns, bar_ts

    def on_bar_close(  # noqa: PLR0917
        self,
        bar_ts: int,
        bar_close: int,
        bar_index: dict[int, int],
        atr: float | None,
        bar_vol: Mapping[int, int],
        rank: Callable[[float], float | None],
    ) -> list[TrapZone]:
        """Resolve excursions on a completed bar. ``rank`` ranks a volume against 1-minute bar volumes."""
        out: list[TrapZone] = []
        now = bar_index[bar_ts]
        for k, e in list(self.live.items()):
            x = e.pool
            up = x.side == "BUY_SIDE"
            trap_side = "TRAPPED_BUYERS" if up else "TRAPPED_SELLERS"
            band = (x.level, e.ext) if up else (e.ext, x.level)
            if e.returned_ns is None:
                if (bar_ts + 60 * NS - e.entered_ns) / 60e9 > self.p.fa_max_min:
                    self._consume(k)  # accepted beyond: a genuine break, the stops are gone
                continue
            if atr is None:
                self._consume(k)
                continue
            # liquidity_sweep
            pen = (e.ext - x.pool_price if up else x.pool_price - e.ext) * self.tick
            brief = (
                e.pool_in_ns is not None
                and e.pool_out_ns is not None
                and (e.pool_out_ns - e.pool_in_ns) / NS <= self.p.sweep_max_beyond_sec
            )
            if pen >= self.p.sweep_pen_atr * atr and brief:
                ranks = [rank(bar_vol[b]) for b in sorted(e.bars) if b in bar_vol]
                on_volume = any(r is not None and r >= self.p.sweep_min_vol_pctile for r in ranks)
                rev = (x.pool_price - bar_close if up else bar_close - x.pool_price) * self.tick
                if on_volume and rev >= self.p.sweep_rev_atr * atr:
                    out.append(TrapZone(trap_side, band[0], band[1], "liquidity_sweep", bar_ts))
                    self._consume(k)
                    continue
                assert e.return_bar is not None
                if on_volume and now - bar_index[e.return_bar] < self.p.sweep_confirm_bars - 1:
                    e.sweep_candidate = True  # reversal may still come on the next bar
                    continue
                if on_volume:
                    self._consume(k)  # a sweep that never reversed far enough: nothing
                    continue
            # failed_auction
            minutes = max((e.returned_ns - e.entered_ns) / 60e9, 1.0)
            if minutes <= self.p.fa_max_min:
                r = rank(e.vol_beyond / minutes)
                if r is not None and r <= self.p.fa_max_vol_pctile:
                    out.append(TrapZone(trap_side, band[0], band[1], "failed_auction", bar_ts))
            self._consume(k)
        return out

    def _consume(self, k: tuple[str, int]) -> None:
        self.consumed.add(k)
        self.live.pop(k, None)
        self.pools = [x for x in self.pools if (x.side, x.level) != k]
