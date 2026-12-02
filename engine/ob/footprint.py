"""Footprint grid, native extreme ticks and the four stored-grid detectors (Orderbook §6.3, §6.5).

One 1-minute bar at a time, aligned to the minute (09:15:00 IST is a minute boundary). Every cell
is a **reconstructed** aggressor classification (§6.5.6): ``ask_vol`` is volume bought by BUY
aggressors, ``bid_vol`` volume sold by SELL aggressors, and unclassified volume is stored apart and
never spread across the two sides.

Detectors run on completed 1-minute bars only and publish ``bar_tf: 1m``. Under
``FOOTPRINT_QUALITY_LOW`` all four publish null (§6.5.6) — not a degraded value.
Thresholds are percentile ranks of this session's own distributions (§6.5.7), with the §6.10
prior-session fallback.
"""

from __future__ import annotations

import collections
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from engine.core import ols_slope, safe_div
from engine.ob.flow import Print, Side
from engine.ob.pctile import Dist

__all__ = [
    "Bar",
    "BarDetections",
    "Cell",
    "FootprintEngine",
    "FootprintParams",
    "bar_poc",
    "diagonal_imbalances",
    "rollup",
    "stacked_runs",
]

NS_MIN = 60_000_000_000


@dataclass(slots=True)
class Cell:
    bid_vol: int = 0  # SELL aggressors hit the bid
    ask_vol: int = 0  # BUY aggressors lifted the ask
    trades: int = 0
    uncl: int = 0  # unclassified volume at this price: kept apart, never split across the sides (§6.5.6)

    @property
    def vol(self) -> int:
        return self.bid_vol + self.ask_vol

    @property
    def delta(self) -> int:
        return self.ask_vol - self.bid_vol


@dataclass
class Bar:
    bar_ts: int  # ns, minute start
    open: int  # ticks
    high: int
    low: int
    close: int
    volume: int = 0
    delta: int = 0
    unclassified: int = 0
    auction: int = 0  # pre-open auction volume (no aggressor; not unclassified)
    cells: dict[int, Cell] = field(default_factory=dict)  # bucket (ticks) -> cell
    native: dict[int, Cell] = field(default_factory=dict)  # native tick -> cell (extreme ticks read from here)

    def add(self, p: Print, bucket_ticks: int) -> None:
        t = p.price_ticks
        self.high, self.low, self.close = max(self.high, t), min(self.low, t), t
        self.volume += p.qty
        self.delta += p.delta
        if p.auction:
            self.auction += p.qty
            return
        if p.side is None:
            # the Indicators profile counts every print (Indicators §5.8), so the bucket keeps it — apart
            self.unclassified += p.qty
            self.cells.setdefault((t // bucket_ticks) * bucket_ticks, Cell()).uncl += p.qty
            return
        for grid, key in ((self.cells, (t // bucket_ticks) * bucket_ticks), (self.native, t)):
            c = grid.setdefault(key, Cell())
            if p.side is Side.BUY:
                c.ask_vol += p.qty
            else:
                c.bid_vol += p.qty
            c.trades += 1

    def extreme_cells(self, window_ticks: int) -> list[tuple[str, int, Cell]]:
        """``extreme_ticks`` rows: native cells within ``window_ticks`` of the bar's high and low (§6.5.3a)."""
        out: list[tuple[str, int, Cell]] = []
        for k, c in sorted(self.native.items()):
            if k >= self.high - window_ticks:
                out.append(("HIGH", k, c))
            if k <= self.low + window_ticks:
                out.append(("LOW", k, c))
        return out


def bar_poc(bar: Bar) -> int | None:
    """Bucket with the highest ``bid + ask`` volume; tie → closest to the bar's close, then lower."""
    if not bar.cells:
        return None
    return min(bar.cells, key=lambda k: (-bar.cells[k].vol, abs(k - bar.close), k))


def diagonal_imbalances(
    cells: dict[int, Cell], bucket_ticks: int, ratio: float, level_ok: dict[int, bool | None]
) -> dict[int, str]:
    """§6.3: BUY at P if ``askVol(P) ≥ ratio·bidVol(P−B)``; SELL at P if ``bidVol(P) ≥ ratio·askVol(P+B)``.

    ``level_ok[P]`` is the minimum-volume test (``IMBALANCE_MIN_VOL_PCTILE``); a level whose test is
    unknown (no percentile source) cannot be an imbalance.
    """
    out: dict[int, str] = {}
    for p, c in cells.items():
        if level_ok.get(p) is not True:
            continue
        below = cells.get(p - bucket_ticks, Cell())
        above = cells.get(p + bucket_ticks, Cell())
        buy = c.ask_vol > 0 and c.ask_vol >= ratio * below.bid_vol
        sell = c.bid_vol > 0 and c.bid_vol >= ratio * above.ask_vol
        if buy and not sell:
            out[p] = "BUY"
        elif sell and not buy:
            out[p] = "SELL"
    return out


def stacked_runs(imb: dict[int, str], bucket_ticks: int, min_rows: int) -> list[tuple[str, int, int]]:
    """Runs of ≥ ``min_rows`` consecutive same-direction imbalance rows: ``(dir, low, high)`` (§6.3)."""
    runs = []
    for direction in ("BUY", "SELL"):
        rows = sorted(p for p, d in imb.items() if d == direction)
        start = prev = None
        for p in [*rows, None]:
            if p is not None and prev is not None and p == prev + bucket_ticks:
                prev = p
                continue
            if start is not None and prev is not None and (prev - start) // bucket_ticks + 1 >= min_rows:
                runs.append((direction, start, prev))
            start = prev = p
    return sorted(runs, key=lambda r: (r[1], r[0]))


def rollup(bars: Sequence[Bar], tf_min: int) -> list[Bar]:
    """5- and 15-minute bars by summation of 1-minute bars — display only (§6.5.2)."""
    groups: dict[int, list[Bar]] = collections.defaultdict(list)
    for b in bars:
        groups[b.bar_ts - b.bar_ts % (tf_min * NS_MIN)].append(b)
    out = []
    for ts, grp in sorted(groups.items()):
        bs = sorted(grp, key=lambda x: x.bar_ts)
        agg = Bar(ts, bs[0].open, max(b.high for b in bs), min(b.low for b in bs), bs[-1].close)
        for b in bs:
            agg.volume += b.volume
            agg.delta += b.delta
            agg.unclassified += b.unclassified
            for grid_name in ("cells", "native"):
                tgt = getattr(agg, grid_name)
                for k, c in getattr(b, grid_name).items():
                    t = tgt.setdefault(k, Cell())
                    t.bid_vol += c.bid_vol
                    t.ask_vol += c.ask_vol
                    t.trades += c.trades
                    t.uncl += c.uncl
        out.append(agg)
    return out


@dataclass(frozen=True)
class FootprintParams:
    tick: float
    footprint_tick_pts: float
    imbalance_ratio: float
    imbalance_min_vol_pctile: float
    stack_min_rows: int
    unfinished_min_both_pctile: float
    unfinished_clear_ticks: int
    unfinished_extreme_ticks: int
    bar_div_min_prior: float
    bar_div_ratio: float
    flip_lookback_min: float
    flip_min_delta_pctile: float
    poc_mig_bars: int
    poc_mig_min_mono: float
    max_unclassified_pct: float
    pctile_min_samples: int

    @property
    def bucket_ticks(self) -> int:
        bt = round(self.footprint_tick_pts / self.tick)
        if bt <= 0 or abs(bt * self.tick - self.footprint_tick_pts) > 1e-9:
            raise ValueError("FOOTPRINT_TICK is not a whole number of ticks")
        return bt


@dataclass
class UnfinishedLevel:
    which: str  # HIGH | LOW
    price_ticks: int
    origin_ts: int
    cleared_ts: int | None = None


@dataclass
class _Test:
    start_ts: int
    last_ts: int
    delta: int
    flipped: bool = False


@dataclass
class BarDetections:
    bar_ts: int
    bar_tf: str
    quality_low: bool
    imbalances: dict[int, str]
    stacked: list[tuple[str, int, int]]
    unfinished_high: bool | None
    unfinished_low: bool | None
    bar_delta_divergence: str | None  # BEARISH | BULLISH | NONE; None = undefined
    delta_flips: list[tuple[int, str]]  # (bucket, BULLISH | BEARISH)
    poc_migration: str | None  # UP | DOWN | NONE; None = undefined
    bar_poc: int | None


@dataclass
class FootprintEngine:
    p: FootprintParams
    bars: list[Bar] = field(default_factory=list)
    current: Bar | None = None
    unfinished: list[UnfinishedLevel] = field(default_factory=list)
    session_cells: dict[int, Cell] = field(default_factory=dict)
    session_uncl: int = 0
    session_vol: int = 0
    tests: dict[int, list[_Test]] = field(default_factory=dict)
    dist_cell_vol: Dist | None = None
    dist_native_vol: Dist | None = None
    dist_cell_absdelta: Dist | None = None

    def __post_init__(self) -> None:
        n = self.p.pctile_min_samples
        self.dist_cell_vol = self.dist_cell_vol or Dist("fp_cell_vol", n)
        self.dist_native_vol = self.dist_native_vol or Dist("fp_native_side_vol", n)
        self.dist_cell_absdelta = self.dist_cell_absdelta or Dist("fp_cell_abs_delta", n)

    # -- ingestion -----------------------------------------------------------------------------------

    def on_print(self, pr: Print, bar_ts: int) -> Bar | None:
        """Add a print; returns the previous bar when this print opens a new one."""
        closed = None
        if self.current is not None and bar_ts != self.current.bar_ts:
            closed = self.close_bar()
        if self.current is None:
            t = pr.price_ticks
            self.current = Bar(bar_ts, t, t, t, t)
        self.current.add(pr, self.p.bucket_ticks)
        self.session_vol += pr.qty
        if pr.side is None and not pr.auction:
            self.session_uncl += pr.qty
        for u in self.unfinished:
            if u.cleared_ts is None:
                beyond = (u.which == "HIGH" and pr.price_ticks >= u.price_ticks + self.p.unfinished_clear_ticks) or (
                    u.which == "LOW" and pr.price_ticks <= u.price_ticks - self.p.unfinished_clear_ticks
                )
                if beyond:
                    u.cleared_ts = pr.local_ns
        return closed

    def close_bar(self) -> Bar | None:
        b, self.current = self.current, None
        if b is None:
            return None
        self.bars.append(b)
        for k, c in b.cells.items():
            s = self.session_cells.setdefault(k, Cell())
            s.bid_vol += c.bid_vol
            s.ask_vol += c.ask_vol
            s.trades += c.trades
            s.uncl += c.uncl
            assert self.dist_cell_vol is not None
            assert self.dist_cell_absdelta is not None
            if c.vol > 0:  # a cell holding only unclassified volume is not a classified level
                self.dist_cell_vol.add(c.vol)
                self.dist_cell_absdelta.add(abs(c.delta))
        assert self.dist_native_vol is not None
        for c in b.native.values():
            self.dist_native_vol.add(c.bid_vol)
            self.dist_native_vol.add(c.ask_vol)
        return b

    # -- quality -------------------------------------------------------------------------------------

    def unclassified_pct(self) -> float | None:
        return safe_div(self.session_uncl, self.session_vol)

    def quality_low(self) -> bool:
        u = self.unclassified_pct()
        return u is None or u > self.p.max_unclassified_pct

    # -- detectors -----------------------------------------------------------------------------------

    def detect(
        self, b: Bar, prior_high: tuple[float, int] | None, prior_low: tuple[float, int] | None
    ) -> BarDetections:
        """All §6.3 and §6.5.3 detections for the bar just closed.

        ``prior_high`` / ``prior_low`` are the most recent confirmed swing (price in ticks, bar_ts).
        """
        assert self.dist_cell_vol is not None
        level_ok = {}
        for k, c in b.cells.items():
            r = self.dist_cell_vol.rank(c.vol)
            level_ok[k] = None if r is None else r >= self.p.imbalance_min_vol_pctile
        imb = diagonal_imbalances(b.cells, self.p.bucket_ticks, self.p.imbalance_ratio, level_ok)
        stacked = stacked_runs(imb, self.p.bucket_ticks, self.p.stack_min_rows)
        poc = bar_poc(b)
        low_q = self.quality_low()
        if low_q:
            return BarDetections(b.bar_ts, "1m", True, imb, stacked, None, None, None, [], None, poc)
        uh, ul = self._unfinished(b)
        return BarDetections(
            b.bar_ts,
            "1m",
            False,
            imb,
            stacked,
            uh,
            ul,
            self._bar_divergence(b, prior_high, prior_low),
            self._delta_flips(b),
            self._poc_migration(),
            poc,
        )

    def _unfinished(self, b: Bar) -> tuple[bool | None, bool | None]:
        assert self.dist_native_vol is not None
        out: list[bool | None] = []
        for which, t in (("HIGH", b.high), ("LOW", b.low)):
            c = b.native.get(t, Cell())
            rb, ra = self.dist_native_vol.rank(c.bid_vol), self.dist_native_vol.rank(c.ask_vol)
            if rb is None or ra is None:
                out.append(None)
                continue
            fired = c.bid_vol > 0 and c.ask_vol > 0 and min(rb, ra) >= self.p.unfinished_min_both_pctile
            out.append(fired)
            if fired:
                self.unfinished.append(UnfinishedLevel(which, t, b.bar_ts))
        return out[0], out[1]

    def bar_delta(self, bar_ts: int) -> int | None:
        for x in reversed(self.bars):
            if x.bar_ts == bar_ts:
                return x.delta
            if x.bar_ts < bar_ts:
                return None
        return None

    def _bar_divergence(
        self, b: Bar, prior_high: tuple[float, int] | None, prior_low: tuple[float, int] | None
    ) -> str | None:
        """§6.5.3b, signed-safe. Null when the prior extreme's delta makes the comparison undefined."""
        bear: bool | None = None
        bull: bool | None = None
        if prior_high is not None:
            d = self.bar_delta(prior_high[1])
            if d is not None and d > self.p.bar_div_min_prior:
                bear = b.high > prior_high[0] and 0 < b.delta < self.p.bar_div_ratio * d
        if prior_low is not None:
            d = self.bar_delta(prior_low[1])
            if d is not None and d < -self.p.bar_div_min_prior:
                bull = b.low < prior_low[0] and self.p.bar_div_ratio * d < b.delta < 0
        if bear:
            return "BEARISH"
        if bull:
            return "BULLISH"
        if bear is None and bull is None:
            return None
        return "NONE"

    def _delta_flips(self, b: Bar) -> list[tuple[int, str]]:
        """§6.5.3c: a bucket tested twice, ≥ ``FLIP_LOOKBACK_MIN`` apart, with the delta changing sign."""
        assert self.dist_cell_absdelta is not None
        prev_ts = self.bars[-2].bar_ts if len(self.bars) >= 2 else None
        out = []
        for k, c in b.cells.items():
            tests = self.tests.setdefault(k, [])
            if tests and prev_ts is not None and tests[-1].last_ts == prev_ts:
                tests[-1].last_ts = b.bar_ts
                tests[-1].delta += c.delta
            else:
                tests.append(_Test(b.bar_ts, b.bar_ts, c.delta))
            if len(tests) < 2 or tests[-1].flipped:
                continue
            now, prior = tests[-1], tests[-2]
            gap_min = (now.start_ts - prior.last_ts) / NS_MIN
            if gap_min < self.p.flip_lookback_min or now.delta == 0 or prior.delta == 0:
                continue
            if (now.delta > 0) == (prior.delta > 0):
                continue
            r_now = self.dist_cell_absdelta.rank(abs(now.delta))
            r_prior = self.dist_cell_absdelta.rank(abs(prior.delta))
            if r_now is None or r_prior is None or min(r_now, r_prior) < self.p.flip_min_delta_pctile:
                continue
            now.flipped = True
            out.append((k, "BULLISH" if now.delta > 0 else "BEARISH"))
        return out

    def _poc_migration(self) -> str | None:
        """§6.5.3d: slope of the last ``POC_MIG_BARS`` bar POCs and monotone agreement of the steps."""
        n = self.p.poc_mig_bars
        if len(self.bars) < n:
            return None
        pocs = [bar_poc(x) for x in self.bars[-n:]]
        if any(p is None for p in pocs):
            return None
        ys = [float(p) for p in pocs if p is not None]
        slope = ols_slope(ys)
        if slope is None or slope == 0:
            return "NONE" if slope == 0 else None
        steps = [ys[i + 1] - ys[i] for i in range(len(ys) - 1)]
        mono = sum(1 for s in steps if s != 0 and math.copysign(1, s) == math.copysign(1, slope)) / len(steps)
        if mono < self.p.poc_mig_min_mono:
            return "NONE"
        return "UP" if slope > 0 else "DOWN"

    # -- session aggregates --------------------------------------------------------------------------

    def delta_profile(self, poc_ticks: int | None) -> tuple[int | None, int | None, int | None]:
        """§6.5.4: ``(delta_poc, delta_poc_value, delta_poc_divergence)`` in ticks; value is signed."""
        if not self.session_cells:
            return None, None, None
        k = min(self.session_cells, key=lambda x: (-abs(self.session_cells[x].delta), x))
        v = self.session_cells[k].delta
        return k, v, (None if poc_ticks is None else k - poc_ticks)

    def open_unfinished(self) -> list[UnfinishedLevel]:
        return [u for u in self.unfinished if u.cleared_ts is None]

    def all_bars(self) -> Iterable[Bar]:
        yield from self.bars
        if self.current is not None:
            yield self.current
