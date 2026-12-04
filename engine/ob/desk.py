"""The Orderbook Desk: every message into state, a feature snapshot every ``PUBLISH_MS`` (Orderbook §2, §12).

Inputs are the TBT depth updates and the data-socket quotes for the near-month future. Outputs are
the §12.1 snapshot, the §12.2 flags, ``fired[]`` and ``confirmed[]`` (§6.8.3), templated terminal
events, and the archive rows (footprint, extreme ticks, unfinished auctions).

**This desk has no order path** (§12.3): no function here creates, proposes or sizes an order, and
the snapshot has no ``mode``, ``action`` or ``intent`` field. Orderbook §16 test 12 drives every
detector at once and checks exactly that.

Constants the spec names without a value (``status: spec_gap``) arrive as ``None``; the functions
that need them publish ``null`` and the snapshot lists them under ``spec_gaps``. Where a null sits
in a hard data-quality test the flag is **raised** — a test that cannot be evaluated fails closed
(§6.9 Rule 3).
"""

from __future__ import annotations

import collections
import dataclasses
import datetime as dt
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from engine.exe.swing import ZigZag
from engine.ob.book import Book, bucket_ask, bucket_bid
from engine.ob.bubbles import Bubble, ClusterBook, bubble_radius, select_bubbles
from engine.ob.flow import Classifier, CvdState, Print, TradeDeriver, cvd_divergence
from engine.ob.footprint import Bar, BarDetections, FootprintEngine, FootprintParams, rollup
from engine.ob.levels import (
    Development,
    MagnetCandidate,
    MagnetSelector,
    TrapBook,
    magnet_score,
    magnet_weights,
    trapped_trader,
)
from engine.ob.liquidity import ExcursionTracker, LiquidityParams, liquidity_pools
from engine.ob.pctile import Dist
from engine.ob.rows import AbsorptionTracker, BigTagger, IcebergTracker, LevelDiff, RollingSums, RowFlow
from engine.ob.terminal import Terminal
from engine.opt.atr import WilderAtr
from engine.plumbing.clock import IST
from engine.plumbing.tbt_decode import DepthUpdate
from shared.config.schema import Config

__all__ = ["HARD_FLAGS", "OrderbookDesk", "SnapshotNaNError", "assert_no_nan"]

HARD_FLAGS = (
    "BOOK_STALE",
    "BOOK_CROSSED",
    "BOOK_RESYNC_PENDING",
    "SEQUENCE_GAP",
    "CLASSIFICATION_LOW",
    "CVD_QUALITY_LOW",
    "COVERAGE_INSUFFICIENT",
    "CLOCK_SKEW",
)
NS_MIN = 60_000_000_000


class SnapshotNaNError(RuntimeError):
    """§6.9 Rule 4: NaN or infinity in a published snapshot is a hard halt."""


def assert_no_nan(obj: Any, path: str = "snapshot") -> None:
    if isinstance(obj, float) and not math.isfinite(obj):
        raise SnapshotNaNError(f"{path} = {obj}")
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            assert_no_nan(v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            assert_no_nan(v, f"{path}[{i}]")


@dataclass
class ProfileInput:
    """The Indicators Desk snapshot fields this desk consumes (§7.1). Built in Phase 7."""

    ts_ns: int
    poc: float | None
    vah: float | None
    val: float | None
    shape: str | None
    hvn: tuple[tuple[float, float], ...] = ()  # zones (low, high), prices
    lvn: tuple[tuple[float, float], ...] = ()
    vol_at: Mapping[float, float] = field(default_factory=dict)  # bucket low price -> volume
    bucket: float = 5.0  # PROFILE_TICK the vol_at keys step by

    def row_volume(self, lo: float, hi: float) -> float:
        """Profile volume in the price range ``[lo, hi)``: the buckets whose low edge falls inside it."""
        return sum(v for px, v in self.vol_at.items() if lo <= px < hi)

    def row_is_poc_or_hvn(self, lo: float, hi: float) -> bool:
        if self.poc is not None and lo <= self.poc < hi:
            return True
        return any(z_lo < hi and z_hi > lo for z_lo, z_hi in self.hvn)


@dataclass
class OrderbookDesk:
    cfg: Config
    ticker: str
    tick: float
    lot_size: int
    session_date: dt.date
    session_open: dt.time
    session_close: dt.time
    profile_tick: float | None = None  # Indicators PROFILE_TICK, asserted equal to FOOTPRINT_TICK
    prior: Mapping[str, list[float]] = field(default_factory=dict)  # §6.10 prior-session samples
    profile: ProfileInput | None = None
    atr_for_traps: float | None = None  # "current ATR": Wilder ATR(opt.ATR_PERIOD) on 1-minute bars, null until warm
    pdh: float | None = None  # prior day's high/low, for liquidity pools (loaded at START)
    pdl: float | None = None

    def __post_init__(self) -> None:
        ob, exe = self.cfg.ob, self.cfg.exe
        fp_tick = float(ob.FOOTPRINT_TICK)
        pt = float(self.cfg.ind.PROFILE_TICK) if self.profile_tick is None else self.profile_tick
        if fp_tick != pt:  # assert_footprint_tick (§6.5.1): the profile identity depends on it
            raise RuntimeError(f"FOOTPRINT_TICK {fp_tick} != PROFILE_TICK {pt}: halt")
        n = int(exe.PCTILE_MIN_SAMPLES)
        self.book = Book(self.ticker, self.tick)
        self.deriver = TradeDeriver(self.tick)
        self.last_frame_skew_ms: float | None = None
        self._session_printed = False
        self.classifier = Classifier()
        self.cvd = CvdState(float(ob.CVD_WINDOW_SEC), float(ob.FLOW_WINDOW_SEC), float(ob.MAX_UNCLASSIFIED_PCT))
        self.fp = FootprintEngine(
            FootprintParams(
                tick=self.tick,
                footprint_tick_pts=fp_tick,
                imbalance_ratio=float(ob.IMBALANCE_RATIO),
                imbalance_min_vol_pctile=float(ob.IMBALANCE_MIN_VOL_PCTILE),
                stack_min_rows=int(ob.STACK_MIN_ROWS),
                unfinished_min_both_pctile=float(ob.UNFINISHED_MIN_BOTH_PCTILE),
                unfinished_clear_ticks=int(ob.UNFINISHED_CLEAR_TICKS),
                unfinished_extreme_ticks=int(ob.UNFINISHED_EXTREME_TICKS),
                bar_div_min_prior=float(ob.BAR_DIV_MIN_PRIOR),
                bar_div_ratio=float(ob.BAR_DIV_RATIO),
                flip_lookback_min=float(ob.FLIP_LOOKBACK_MIN),
                flip_min_delta_pctile=float(ob.FLIP_MIN_DELTA_PCTILE),
                poc_mig_bars=int(ob.POC_MIG_BARS),
                poc_mig_min_mono=float(ob.POC_MIG_MIN_MONO),
                max_unclassified_pct=float(ob.MAX_UNCLASSIFIED_PCT),
                pctile_min_samples=n,
            ),
            dist_cell_vol=Dist("fp_cell_vol", n, prior=self.prior.get("fp_cell_vol")),
            dist_native_vol=Dist("fp_native_side_vol", n, prior=self.prior.get("fp_native_side_vol")),
            dist_cell_absdelta=Dist("fp_cell_abs_delta", n, prior=self.prior.get("fp_cell_abs_delta")),
        )
        self.bucket_ticks = self.fp.p.bucket_ticks
        self.zigzag = ZigZag(float(exe.SWING_ATR_MULT))
        self.swing_atr = WilderAtr(int(exe.SWING_ATR_WIN))
        # "current ATR" (trap tolerances, Indicators ER guards): Wilder ATR(opt.ATR_PERIOD) on 1-minute bars
        ap = self.cfg.opt.ATR_PERIOD
        self.atr_1m = None if ap is None else WilderAtr(int(ap))
        self._atr_tf_ns = int(exe.SWING_ATR_TF_MIN) * NS_MIN
        self._atr_bar: list[Bar] = []
        self.clusters = ClusterBook(
            int(ob.CLUSTER_MIN_BUBBLES),
            round(float(ob.CLUSTER_BAND_PTS) / self.tick),
            int(ob.CLUSTER_WINDOW_BARS),
            round(float(ob.CLUSTER_CLEAR_PTS) / self.tick),
        )
        self.bubbles: list[Bubble] = []
        self.dev = Development(
            round(float(exe.CONTEXT_BAND_PTS) / self.tick),
            int(exe.STALE_BARS),
            {k: int(v) for k, v in (exe.MIN_BARS_CONTEXT or {}).items()},
        )
        self.traps = TrapBook(int(ob.TRAP_RELEASE_FADE_MIN) * NS_MIN, int(ob.MAX_TRAP_ZONES))
        self.dist_bar_vol = Dist("bar_vol", n, prior=self.prior.get("bar_vol"))
        self.bar_vol: dict[int, int] = {}
        self.liq = ExcursionTracker(
            LiquidityParams(
                buffer_atr=float(ob.POOL_BUFFER_ATR),
                buffer_min_pts=float(ob.POOL_BUFFER_MIN_PTS),
                min_swing_pts=float(ob.POOL_MIN_SWING_PTS),
                round_step=float(ob.ROUND_NUMBER_STEP),
                sweep_pen_atr=float(ob.SWEEP_MIN_PENETRATION_ATR),
                sweep_max_beyond_sec=float(ob.SWEEP_MAX_TIME_BEYOND_SEC),
                sweep_rev_atr=float(ob.SWEEP_MIN_REVERSAL_ATR),
                sweep_min_vol_pctile=float(ob.SWEEP_MIN_VOL_PCTILE),
                sweep_confirm_bars=int((exe.MIN_BARS_CONTEXT or {})["liquidity_sweep"]),
                fa_max_min=float(ob.FAILED_AUCTION_MAX_MIN),
                fa_max_vol_pctile=float(ob.FAILED_AUCTION_MAX_VOL_PCTILE),
            ),
            self.tick,
        )
        hold = ob.MAGNET_HOLD_SEC
        self.magnets = {
            s: MagnetSelector(s, float(ob.MAGNET_HYSTERESIS), None if hold is None else int(float(hold) * 1e9))
            for s in ("BUY", "SELL")
        }
        # §9.1 row window W = ROW_WINDOW_SEC (provisional, = CVD_WINDOW_SEC); executions from the print stream
        row_w = int(float(ob.ROW_WINDOW_SEC) * 1e9)
        self.row_roll = RollingSums(row_w)
        self.rowflow = RowFlow(rolling=[self.row_roll])
        self.exec_roll = RollingSums(row_w)
        self.exec_1s = RollingSums(1_000_000_000)
        self.absorb = AbsorptionTracker(
            float(ob.ABSORB_MULT), int(float(ob.ABSORB_HOLD_SEC) * 1e9), float(ob.ICE_REFILL_PCT), row_w
        )
        self.absorb_events: list[dict[str, Any]] = []
        self.big = BigTagger(
            int(ob.BIG_LOOKBACK_MIN) * NS_MIN,
            float(ob.BIG_Z),
            float(ob.BIG_PCT_OF_SIDE_DEPTH),
            int(ob.BIG_MIN_PERSIST_MS) * 1_000_000,
        )
        refill = ob.ICE_REFILL_MS
        self.ice = IcebergTracker(float(ob.ICE_REFILL_PCT), None if refill is None else int(refill) * 1_000_000)
        self.terminal = Terminal(
            int(self.cfg.ui.TERM_DEDUP_SEC) * 1_000_000_000, int(self.cfg.ui.TERM_INFO_MAX_PER_MIN)
        )
        self.archive: list[tuple[str, dict[str, Any]]] = []
        # consumers of the classified print stream and completed bars (the Indicators Desk, §7.2)
        self.print_sinks: list[Callable[[Print, int], None]] = []
        self.bar_sinks: list[Callable[[Bar], None]] = []
        self.bar_index: dict[int, int] = {}
        # §5.2 CVD divergence: (high, low, session CVD at close) per completed 1-minute bar
        self.div_bars: list[tuple[float, float, int]] = []
        self.cvd_div: str | None = None
        # §8.2 persistence samples per magnet side and row: (ns, scored ≥ PERSIST_MIN_SCORE)
        self.persist: dict[str, dict[int, collections.deque[tuple[int, bool]]]] = {}
        self.last_detections: BarDetections | None = None
        self.flags_latched: set[str] = set()
        self.last_print: Print | None = None
        self.last_quote_ns = 0
        self.last_exch_ns = 0
        self.last_local_ns = 0
        self.spread_samples: list[int] = []
        self.best_queue_samples: list[int] = []
        self.published = 0
        open_dt = dt.datetime.combine(self.session_date, self.session_open, IST)
        close_dt = dt.datetime.combine(self.session_date, self.session_close, IST)
        self._open_ns = int(open_dt.timestamp()) * 1_000_000_000
        self._close_ns = int(close_dt.timestamp()) * 1_000_000_000

    # -- spec gaps -----------------------------------------------------------------------------------

    def spec_gaps(self) -> list[str]:
        ob = self.cfg.ob
        names = [
            "CVD_SLOPE_SEC",
            "FLOW_MIN_VOL",
            "OFI_WINDOW_SEC",
            "MAGNET_HOLD_SEC",
            "PERSIST_MIN_SCORE",
            "ICE_REFILL_MS",
            "SWEEP_LEVELS",
            "SWEEP_WINDOW_MS",
            "ABSORB_MULT",
            "ABSORB_HOLD_SEC",
            "MIN_COVERAGE_PTS",
            "MAX_CLOCK_SKEW_MS",
        ]
        gaps = [n for n in names if getattr(ob, n) is None]
        if self.atr_for_traps is None:
            gaps.append("opt.ATR_PERIOD (trap tolerance)")
        return gaps

    # -- ingestion -----------------------------------------------------------------------------------

    def on_depth(self, u: DepthUpdate, local_ns: int) -> None:
        if u.ticker != self.ticker:
            return
        self.last_local_ns = local_ns
        flag = self.book.apply(u, local_ns)
        if flag:
            self.flags_latched.add(flag)
            self.terminal.emit(
                local_ns,
                "ERROR",
                "error",
                "Orderbook SEQUENCE_GAP: depth packet missed — book resync pending, NO_TRADE",
            )
        if u.snapshot or not self.book.resync_pending:  # a snapshot, or the field-level heal (book.py)
            self.flags_latched.discard("SEQUENCE_GAP")
        if u.exch_ns:
            self.last_exch_ns = u.exch_ns
            self.last_frame_skew_ms = abs(local_ns - u.exch_ns) / 1e6
        prev_levels = {side: dict(self.rowflow.levels[side]) for side in ("BID", "ASK")}
        diffs = self.rowflow.on_book(
            local_ns,
            [(s.price, s.qty, s.nord) for s in self.book.live_bids()],
            [(s.price, s.qty, s.nord) for s in self.book.live_asks()],
        )
        for d in diffs:
            old = prev_levels[d.side].get(d.price, (0, 0))[0]
            new = self.rowflow.levels[d.side].get(d.price, (0, 0))[0]
            self.ice.on_diff(d, new, old)

    def on_quote(self, msg: Mapping[str, Any], local_ns: int, exch_ns: int) -> None:
        """A data-socket ``SymbolUpdate`` for the future: derive the print, classify, fold into every state."""
        if msg.get("symbol") != self.ticker:
            return
        self.last_local_ns = local_ns
        self.last_quote_ns = local_ns
        trade_ns = _trade_ns(msg, exch_ns, local_ns)
        rp = self.deriver.on_quote(msg, local_ns, trade_ns)
        if rp is None or not self._open_ns <= trade_ns < self._close_ns:
            return
        if not self._session_printed:
            self._session_printed = True
            block = self.deriver.opening_block(rp, msg.get("avg_trade_price"))
            if block is not None:  # the pre-open auction: one print, no aggressor side
                self._fold_print(
                    Print(block.local_ns, block.exch_ns, block.price_ticks, block.qty, None, None, auction=True),
                    trade_ns,
                )
        age = (
            None
            if self.book.last_update_ns == 0 or not self.book.top_valid()
            else (local_ns - self.book.last_update_ns) / 1e6
        )
        pr = self.classifier.classify(
            rp, self.book.best_bid(), self.book.best_ask(), age, float(self.cfg.ob.QUOTE_TRADE_SKEW_MS)
        )
        self.last_print = pr
        self._fold_print(pr, trade_ns)

    def _fold_print(self, pr: Print, trade_ns: int) -> None:
        self.cvd.on_print(pr)  # skips the auction block itself
        if not pr.auction:  # an auction fill is not executed resting depth at a ladder row
            self.rowflow.on_print(pr.price_ticks, pr.qty, None if pr.side is None else pr.side.value)
            if pr.side is not None:  # a BUY aggressor hits the asks, a SELL the bids (§9.1 executed(r, W))
                hit = LevelDiff(
                    pr.local_ns, "ASK" if pr.side.value == "BUY" else "BID", pr.price_ticks, 0, pr.qty, 0, 0
                )
                self.exec_roll.add(hit)
                self.exec_1s.add(hit)
        bar_ts = trade_ns - trade_ns % NS_MIN
        if self.fp.current is not None and bar_ts < self.fp.current.bar_ts:
            bar_ts = self.fp.current.bar_ts  # a late-stamped push never reopens a closed minute
        closed = self.fp.on_print(pr, bar_ts)
        if closed is not None:
            self._on_bar_close(closed)
        for sink in self.print_sinks:
            sink(pr, trade_ns)
        if not pr.auction:
            self.liq.on_print(pr.price_ticks, pr.qty, trade_ns, self.fp.current.bar_ts if self.fp.current else bar_ts)

    def advance(self, now_ns: int) -> None:
        """Clock tick: expire windows; close the current bar once its minute has passed."""
        self.cvd.advance(now_ns)
        cur = self.fp.current
        if cur is not None and now_ns >= cur.bar_ts + NS_MIN + 2_000_000_000:
            closed = self.fp.close_bar()
            if closed is not None:
                self._on_bar_close(closed)

    # -- per completed 1-minute bar ------------------------------------------------------------------

    def _on_bar_close(self, b: Bar) -> None:
        if self.atr_1m is not None:
            self.atr_1m.update(b.high * self.tick, b.low * self.tick, b.close * self.tick)
            self.atr_for_traps = self.atr_1m.value
        for sink in self.bar_sinks:
            sink(b)
        pv, span = self.cfg.ob.CVD_DIV_PIVOT_BARS, self.cfg.ob.CVD_DIV_MAX_SPAN_BARS
        self.div_bars.append((b.high * self.tick, b.low * self.tick, self.cvd.session_cvd))
        if pv is not None and span is not None:
            self.div_bars = self.div_bars[-(int(span) + 2 * int(pv) + 2) :]
        tot = self.cvd.session_buy + self.cvd.session_sell + self.cvd.session_uncl
        sess_ok = tot > 0 and self.cvd.session_uncl / tot <= float(self.cfg.ob.MAX_UNCLASSIFIED_PCT)
        ready = pv is not None and span is not None and sess_ok
        self.cvd_div = cvd_divergence(self.div_bars, int(pv), int(span)) if ready else None
        self.bar_index[b.bar_ts] = len(self.bar_index)
        idx = self.bar_index[b.bar_ts]
        # swing ATR on SWING_ATR_TF_MIN bars, from 1-minute bars by summation
        bucket = b.bar_ts - b.bar_ts % self._atr_tf_ns
        if self._atr_bar and self._atr_bar[0].bar_ts - self._atr_bar[0].bar_ts % self._atr_tf_ns != bucket:
            agg = rollup(self._atr_bar, self._atr_tf_ns // NS_MIN)[0]
            self.swing_atr.update(agg.high * self.tick, agg.low * self.tick, agg.close * self.tick)
            self._atr_bar = []
        self._atr_bar.append(b)
        atr = self.swing_atr.value
        self.zigzag.update(b.bar_ts, b.high * self.tick, b.low * self.tick, atr)
        sh, sl = self.zigzag.last("HIGH"), self.zigzag.last("LOW")
        det = self.fp.detect(
            b,
            None if sh is None else (sh.price / self.tick, sh.bar_ts),
            None if sl is None else (sl.price / self.tick, sl.bar_ts),
        )
        self.last_detections = det
        # archive rows (P2): the footprint grid, native extreme cells, unfinished auctions
        for k, c in sorted(b.cells.items()):
            self.archive.append(
                (
                    "footprint_1m",
                    {
                        "bar_ts": b.bar_ts,
                        "price": k * self.tick,
                        "buy_vol": c.ask_vol,
                        "sell_vol": c.bid_vol,
                        "unclassified_vol": c.uncl,
                        "trades": c.trades,
                    },
                )
            )
        for which, k, c in b.extreme_cells(int(self.cfg.ob.UNFINISHED_EXTREME_TICKS)):
            self.archive.append(
                (
                    "extreme_tick_cells",
                    {
                        "bar_ts": b.bar_ts,
                        "side": which,
                        "price": k * self.tick,
                        "buy_vol": c.ask_vol,
                        "sell_vol": c.bid_vol,
                    },
                )
            )
        # bubbles and clusters
        new_b = select_bubbles(
            b, self.fp.dist_cell_vol or Dist("x", 1), float(self.cfg.ob.BUBBLE_MIN_PCTILE), self.bucket_ticks, True
        )
        self.bubbles.extend(new_b)
        self.clusters.add_bar(b, new_b, self.bar_index)
        # trap zones: trapped_trader, liquidity_sweep and failed_auction (§6.7.8)
        self.bar_vol[b.bar_ts] = b.volume
        self.dist_bar_vol.add(b.volume)
        liq_traps = self.liq.on_bar_close(
            b.bar_ts, b.close, self.bar_index, self.atr_for_traps, self.bar_vol, self.dist_bar_vol.rank
        )
        self.liq.set_pools(
            liquidity_pools(
                self.zigzag.swings, self.pdh, self.pdl, b.close * self.tick, self.atr_for_traps, self.liq.p, self.tick
            )
        )
        new_traps = liq_traps + trapped_trader(
            b,
            det.imbalances,
            self.bucket_ticks,
            self.atr_for_traps,
            float(self.cfg.ob.TRAP_DIST_FROM_EXTREME_ATR),
            float(self.cfg.ob.TRAP_DIST_FLOOR_PTS),
            self.tick,
        )
        for z in self.traps.on_bar(b, new_traps):
            if z.state in ("ACTIVE", "RELEASED"):
                who = "buyers" if z.side == "TRAPPED_BUYERS" else "sellers"
                verb = "Trapped" if z.state == "ACTIVE" else "Released: trapped"
                self.terminal.emit(
                    b.bar_ts, "LEVELS", "level", f"{verb} {who} {_fmt(z.low * self.tick)}–{_fmt(z.high * self.tick)}"
                )
        # development states: one observation per concept and band per bar
        fired: list[tuple[str, int]] = [("stacked_imbalance", lo) for _, lo, _ in det.stacked]
        fired += [
            ("liquidity_sweep", z.low if z.side == "TRAPPED_SELLERS" else z.high)
            for z in liq_traps
            if z.source == "liquidity_sweep"
        ]
        if det.unfinished_high:
            fired.append(("unfinished_auction", b.high))
        if det.unfinished_low:
            fired.append(("unfinished_auction", b.low))
        if det.bar_delta_divergence in ("BEARISH", "BULLISH"):
            fired.append(("bar_delta_divergence", b.high if det.bar_delta_divergence == "BEARISH" else b.low))
        for concept, band, state in self.dev.on_bar(idx, fired):
            if state == "CONFIRMED" and concept == "stacked_imbalance":
                self._flow_event(b.bar_ts, f"Stacked imbalance confirmed at {_fmt(band * self.tick)}")

    def _flow_event(self, ts: int, msg: str) -> None:
        """FLOW prints only near a published level or an open position (UI_SPEC §1.4): neither exists yet here."""
        del ts, msg

    # -- 1S publication ------------------------------------------------------------------------------

    def hard_dq_flags(self, now_ns: int) -> list[str]:
        ob = self.cfg.ob
        flags = set(self.flags_latched)
        if self.book.last_update_ns == 0 or (now_ns - self.book.last_update_ns) / 1e6 > float(ob.STALE_MS):
            flags.add("BOOK_STALE")
        if self.book.crossed():
            flags.add("BOOK_CROSSED")
        if self.book.resync_pending:
            flags.add("BOOK_RESYNC_PENDING")
        uncl = self.cvd.unclassified_pct()
        if uncl is None or uncl > float(ob.MAX_UNCLASSIFIED_PCT):
            flags.add("CLASSIFICATION_LOW")
        if self.cvd.rolling_cvd() is None:
            flags.add("CVD_QUALITY_LOW")
        lo, hi = self.book.depth_coverage()
        bb, ba = self.book.best_bid(), self.book.best_ask()
        # reach is measured from the mid (as MIN_COVERAGE_PTS was calibrated), not from a possibly
        # stale last trade; the last trade is the fallback when one side of the touch is empty
        ref = (bb + ba) / 2 * self.tick if bb is not None and ba is not None else self._last_price()
        mcp = ob.MIN_COVERAGE_PTS
        if mcp is None or lo is None or hi is None or ref is None or min(ref - lo, hi - ref) < float(mcp):
            flags.add("COVERAGE_INSUFFICIENT")
        # §10.A.2 skew of the newest depth frame at its own receipt (exchange stamp vs local), not
        # "now − last frame's stamp", which grew with every quiet gap between frames
        skew_max = ob.MAX_CLOCK_SKEW_MS
        if skew_max is None or self.last_frame_skew_ms is None or self.last_frame_skew_ms > float(skew_max):
            flags.add("CLOCK_SKEW")
        return [f for f in HARD_FLAGS if f in flags]

    def _last_price(self) -> float | None:
        return None if self.last_print is None else self.last_print.price_ticks * self.tick

    def publish_snapshot(self, now_ns: int) -> dict[str, Any]:
        """The §12.1 schema. Levels as prices only; every unknown is null, never 0."""
        ob, exe = self.cfg.ob, self.cfg.exe
        b = self.book
        self.advance(now_ns)
        if b.spread_ticks() is not None:
            self.spread_samples.append(b.spread_ticks() or 0)
            bb, ba = b.bids[0], b.asks[0]
            if bb.live() and ba.live():
                self.best_queue_samples.append(bb.qty)
                self.best_queue_samples.append(ba.qty)
        flags = self.hard_dq_flags(now_ns)
        soft = []
        # owner 2026-12-04 09:35: thin visible depth on one side (Nifty's 50 levels can sit inside ~6 pts when
        # a side is packed tick by tick) is a warning, not a reason to stop trading — DEGRADED, not NO_TRADE
        if "COVERAGE_INSUFFICIENT" in flags:
            flags = [f for f in flags if f != "COVERAGE_INSUFFICIENT"]
            soft.append("COVERAGE_INSUFFICIENT")
        prof_ok = self.profile is not None and (now_ns - self.profile.ts_ns) / 1e9 <= float(ob.INDICATORS_STALE_SEC)
        if not prof_ok:
            soft.append("PROFILE_UNAVAILABLE")
        if self.fp.quality_low():
            soft.append("FOOTPRINT_QUALITY_LOW")
        soft.append("TRADE_SIZE_DERIVED")
        last = self._last_price()
        det = self.last_detections
        fp_null = det is None or det.quality_low
        rows = b.rows(float(ob.BUCKET))
        side_depth = {
            "BID": sum(r.sum_qty for r in rows if r.side == "BID"),
            "ASK": sum(r.sum_qty for r in rows if r.side == "ASK"),
        }
        self.big.sample(now_ns, [r.sum_qty for r in rows], [s.qty for s in b.live_bids() + b.live_asks()])
        tags = self.big.evaluate(now_ns, [(r.side, r.bucket, r.sum_qty, r.max_level_qty) for r in rows], side_depth)
        dp, dv, ddiv = self.fp.delta_profile(
            None
            if not prof_ok or self.profile is None or self.profile.poc is None
            else round(self.profile.poc / self.tick)
        )
        lo, hi = b.depth_coverage()
        magnets = self._magnets(rows, last, prof_ok, now_ns)
        cq = self.cvd.cq_joint(float(exe.CQ_W_MED), float(exe.CQ_W_LOW))
        snap: dict[str, Any] = {
            "ts_exchange": self.last_exch_ns or None,
            "ts_receive": now_ns,
            "contract": self.ticker,
            "tick_size": self.tick,
            "lot_size": self.lot_size,
            "last_price": last,
            "atr_1m": self.atr_for_traps,
            "best_bid": b.px(b.best_bid()),
            "best_ask": b.px(b.best_ask()),
            "spread": None if b.spread_ticks() is None else round((b.spread_ticks() or 0) * self.tick, 10),
            "microprice": b.microprice(),
            "imbalance": {
                "I1": b.imbalance(1),
                "I5": b.imbalance(5),
                "I10": b.imbalance(10),
                "I20": b.imbalance(20),
                "I50": b.imbalance(50),
                "flow_FI_60s": self.cvd.flow_imbalance(
                    None if ob.FLOW_MIN_VOL is None else float(ob.FLOW_MIN_VOL) * self.lot_size
                ),
                "ofi_window": b.ofi_window(now_ns, None if ob.OFI_WINDOW_SEC is None else float(ob.OFI_WINDOW_SEC), 1),
                "ofi_depth2": b.ofi_window(now_ns, None if ob.OFI_WINDOW_SEC is None else float(ob.OFI_WINDOW_SEC), 2),
                "ofi_depth3": b.ofi_window(now_ns, None if ob.OFI_WINDOW_SEC is None else float(ob.OFI_WINDOW_SEC), 3),
            },
            "cvd": {
                "session": self.cvd.session_cvd if self.cvd.quality_ok() else None,
                "rolling": self.cvd.rolling_cvd(),
                "slope": self.cvd.cvd_slope(now_ns, None if ob.CVD_SLOPE_SEC is None else float(ob.CVD_SLOPE_SEC)),
                "divergence": self.cvd_div,  # §5.2 pivot-based (CVD_DIV_PIVOT_BARS / MAX_SPAN_BARS, provisional)
                "quality": "OK" if self.cvd.quality_ok() else "LOW",
                "cq_joint": cq,
                "unclassified_pct": self.cvd.unclassified_pct(),
            },
            "footprint": {
                "delta_poc": None if dp is None else dp * self.tick,
                "delta_poc_value": dv,
                "delta_poc_divergence": None if ddiv is None else ddiv * self.tick,
                "unfinished_high": None if fp_null or det is None else det.unfinished_high,
                "unfinished_low": None if fp_null or det is None else det.unfinished_low,
                "bar_delta_divergence": None if fp_null or det is None else det.bar_delta_divergence,
                "poc_migration": None if fp_null or det is None else det.poc_migration,
                "delta_flips": [] if fp_null or det is None else [[k * self.tick, d] for k, d in det.delta_flips],
                "open_unfinished": [[u.which, u.price_ticks * self.tick] for u in self.fp.open_unfinished()],
                "bar_tf": "1m",
                "quality": "LOW" if self.fp.quality_low() else "OK",
                "unclassified_pct": self.fp.unclassified_pct(),
            },
            "profile_passthrough": self._profile_passthrough(prof_ok),
            "magnets": magnets,
            "per_row": self._per_row(now_ns, rows, tags, det),
            "per_level": self._per_level(now_ns),
            "row_window_sec": float(ob.ROW_WINDOW_SEC),
            "absorption": list(self.absorb_events[-20:]),
            "coverage": {"depth_low": lo, "depth_high": hi},
            "signals": self._signals(),
            "fired": [
                {"concept": t.concept, "band": t.band * self.tick, "bars_seen": t.bars_seen, "state": t.state}
                for t in self.dev.fired()
            ],
            "confirmed": [
                {"concept": t.concept, "band": t.band * self.tick, "bars_seen": t.bars_seen}
                for t in self.dev.confirmed()
            ],
            "trap_zones": [
                {
                    "side": z.side,
                    "low": z.low * self.tick,
                    "high": z.high * self.tick,
                    "source": z.source,
                    "state": z.state,
                    "confirmed_at": z.confirmed_at,
                    "bar_ts": z.bar_ts,
                }
                for z in self.traps.visible(None if self.last_print is None else self.last_print.price_ticks)
            ],
            "clusters": [
                {
                    "zone_id": c.zone_id,
                    "side": c.side,
                    "low": c.lo * self.tick,
                    "high": c.hi * self.tick,
                    "state": c.state,
                    "primitive": c.primitive,
                    "volume": c.volume,
                    "alpha": self.clusters.alpha(c, float(ob.CLUSTER_ALPHA_BASE), float(ob.CLUSTER_ALPHA_MAX)),
                }
                for c in self.clusters.clusters
                if c.state != "EXPIRED"
            ],
            "pctile_source": {
                d.name: d.source().value
                for d in (self.fp.dist_cell_vol, self.fp.dist_native_vol, self.fp.dist_cell_absdelta)
                if d
            },
            "tick_regime": self.tick_regime_diag(),
            "data_quality_flags": flags + soft,
            "spec_gaps": self.spec_gaps(),
            "confidence": None,  # conviction is the Execution Desk's ECS (§0 rule 7)
            "data_state": "NO_TRADE" if flags else ("DEGRADED" if set(soft) - {"TRADE_SIZE_DERIVED"} else "OK"),
        }
        assert_no_nan(snap)
        self.published += 1
        return snap

    def _per_row(
        self, now_ns: int, rows: list[Any], tags: dict[tuple[str, int], bool], det: Any
    ) -> list[dict[str, Any]]:
        """§9.1 / §12.1 per display row over the row window W. Native levels map to rows by the §3 rules.

        Quantities are lots (the feed's quantity ÷ lot size); ``pulled_est`` is an order count from the
        feed's ``nord`` (estimated, §9.1); ``cancelled_lots`` is the yellow pulled segment of the bar.
        """
        ob = self.cfg.ob
        bt = round(float(ob.BUCKET) / self.tick)
        lot = float(self.lot_size)

        def row_of(side: str, p: int) -> tuple[str, int]:
            return side, bucket_bid(p, bt) if side == "BID" else bucket_ask(p, bt)

        flow: dict[tuple[str, int], list[int]] = {}
        for (side, p), v in self.row_roll.get(now_ns).items():
            f = flow.setdefault(row_of(side, p), [0, 0, 0])
            f[0] += v["added"]
            f[1] += v["cancelled"]
            f[2] += v["pulled"]
        ex: dict[tuple[str, int], int] = {}
        for (side, p), v in self.exec_roll.get(now_ns).items():
            k = row_of(side, p)
            ex[k] = ex.get(k, 0) + v["executed"]
        ex1: dict[tuple[str, int], int] = {}
        for (side, p), v in self.exec_1s.get(now_ns).items():
            k = row_of(side, p)
            ex1[k] = ex1.get(k, 0) + v["executed"]
        ice: dict[tuple[str, int], float] = {}
        for side, p in list(self.ice.levels):
            sc = self.ice.score(side, p, float(ob.ICE_CV_REF), int(ob.ICE_MIN_REFILLS), float(ob.ICE_EXEC_MULT))
            if sc is not None:
                k = row_of(side, p)
                ice[k] = max(ice.get(k, 0.0), sc)
        w = float(ob.ROW_WINDOW_SEC)
        resting = {(r.side, r.bucket): r.sum_qty for r in rows}
        last = None if self.last_print is None else self.last_print.price_ticks
        for side, b in self.absorb.update(now_ns, ex1, {k: v / w for k, v in ex.items()}, resting, last, bt):
            self.absorb_events.append({"label": f"ABSORBED_AT_{b * self.tick:g}", "side": side,
                                       "price": b * self.tick, "ts": now_ns})  # fmt: skip
        stacked = [] if det is None or det.quality_low else list(det.stacked)
        out = []
        for r in rows:
            k = (r.side, r.bucket)
            lo, hi = (r.bucket, r.bucket + bt - 1) if r.side == "BID" else (r.bucket - bt + 1, r.bucket)
            f = flow.get(k, [0, 0, 0])
            out.append({
                "price": r.bucket * self.tick, "side": r.side, "resting_lots": r.sum_qty / lot,
                "orders": r.sum_orders, "added": f[0] / lot, "executed": ex.get(k, 0) / lot,
                "cancelled_lots": f[1] / lot, "pulled_est": f[2], "big_tag": bool(tags.get(k)),
                "iceberg_score": ice.get(k), "absorbed": self.absorb.absorbed(k),
                "stacking": any(s_lo <= hi and lo <= s_hi for _, s_lo, s_hi in stacked),
                "levels": r.level_count,
            })  # fmt: skip
        return out

    def _per_level(self, now_ns: int) -> list[dict[str, Any]]:
        """Every live native level of the 50-deep TBT book (both sides) with the §9.1 window metrics at that
        exact price, so the ladder can show the full book at any price step (display only; estimated as
        per_row). Called after ``_per_row`` in the same publish, so the rolling sums are already expired."""
        ob = self.cfg.ob
        lot = float(self.lot_size)
        flow = self.row_roll.sums
        ex = self.exec_roll.sums
        out = []
        for side, lv in (("BID", self.book.live_bids()), ("ASK", self.book.live_asks())):
            for sl in lv:
                k = (side, sl.price)
                f = flow.get(k, [0, 0, 0, 0])
                sc = self.ice.score(side, sl.price, float(ob.ICE_CV_REF), int(ob.ICE_MIN_REFILLS),
                                    float(ob.ICE_EXEC_MULT)) if k in self.ice.levels else None  # fmt: skip
                out.append({"price": sl.price * self.tick, "side": side, "lots": sl.qty / lot, "orders": sl.nord,
                            "added": f[0] / lot, "executed": ex.get(k, [0, 0, 0, 0])[1] / lot,
                            "cancelled_lots": f[2] / lot, "pulled": f[3], "iceberg_score": sc})  # fmt: skip
        return out

    def _profile_passthrough(self, ok: bool) -> dict[str, Any]:
        p = self.profile
        if not ok or p is None:
            return {
                "source": "INDICATORS_DESK",
                "available": False,
                "ts": None,
                "poc": None,
                "vah": None,
                "val": None,
                "shape": None,
                "hvn": [],
                "lvn": [],
            }
        return {
            "source": "INDICATORS_DESK",
            "available": True,
            "ts": p.ts_ns,
            "poc": p.poc,
            "vah": p.vah,
            "val": p.val,
            "shape": p.shape,
            "hvn": list(p.hvn),
            "lvn": list(p.lvn),
        }

    def _magnets(self, rows: list[Any], last: float | None, prof_ok: bool, now_ns: int) -> dict[str, Any]:
        ob = self.cfg.ob
        out: dict[str, Any] = {"buy": None, "sell": None}
        if last is None:
            return out
        w = magnet_weights(dict(ob.MAGNET_WEIGHTS or {}), prof_ok, dict(ob.MAGNET_WEIGHTS_DEGRADED or {}))
        if not w:
            return out
        min_score = float(ob.MAGNET_MIN_SCORE) + (0.0 if prof_ok else float(ob.DEGRADED_SCORE_BUMP))
        last_t = round(last / self.tick)
        p = self.profile if prof_ok else None
        bw = float(ob.BUCKET)
        for side, book_side, key in (("BUY", "BID", "buy"), ("SELL", "ASK", "sell")):
            cands = []
            for r in rows:
                if r.side != book_side:
                    continue
                # a bid row floors its prices into [b, b+B); an ask row ceils them into (b−B, b] (§3)
                lo = r.bucket * self.tick if book_side == "BID" else r.bucket * self.tick - bw
                vol = None if p is None else p.row_volume(lo, lo + bw)
                poc_hvn = None if p is None else p.row_is_poc_or_hvn(lo, lo + bw)
                cands.append(MagnetCandidate(r.bucket, float(r.sum_qty), vol, poc_hvn, None, f"{book_side}_LIQ"))
            cands = self._with_persistence(side, cands, w, now_ns)
            scored = [(c, magnet_score(c, cands, w)) for c in cands]
            sel = self.magnets[side].select(
                scored, last_t, round(float(ob.MAGNET_MIN_DIST) / self.tick), min_score, now_ns
            )
            if sel is not None:
                out[key] = {
                    "price": sel[0] * self.tick,
                    "score": sel[1],
                    "source": f"{book_side}_LIQ",
                    "degraded": not prof_ok,
                }
        return out

    def _with_persistence(
        self, side: str, cands: list[MagnetCandidate], w: Mapping[str, float], now_ns: int
    ) -> list[MagnetCandidate]:
        """§8.2 persistence(L): the share of the last PERSIST_WINDOW_SEC (one sample per publish) in which the
        row's score without the persistence term, rescaled to 0-1, stayed ≥ PERSIST_MIN_SCORE."""
        ob = self.cfg.ob
        thr, win = ob.PERSIST_MIN_SCORE, ob.PERSIST_WINDOW_SEC
        if thr is None or win is None:
            return cands
        base_w = {**w, "w4": 0.0}
        tot = sum(v for k, v in base_w.items() if k != "w4") or 1.0
        hist = self.persist.setdefault(side, {})
        cutoff = now_ns - int(float(win) * 1e9)
        seen = set()
        for c in cands:
            b = magnet_score(c, cands, base_w)
            q = hist.setdefault(c.price_ticks, collections.deque())
            q.append((now_ns, b is not None and b / tot >= float(thr)))
            seen.add(c.price_ticks)
        for k in list(hist):
            q = hist[k]
            if k not in seen:
                q.append((now_ns, False))
            while q and q[0][0] < cutoff:
                q.popleft()
            if not q:
                del hist[k]
        return [
            dataclasses.replace(c, persistence=sum(v for _, v in hist[c.price_ticks]) / len(hist[c.price_ticks]))
            for c in cands
        ]

    def _signals(self) -> list[dict[str, Any]]:
        det = self.last_detections
        if det is None:
            return []
        return [
            {
                "name": f"STACKED_{d}_IMBALANCE",
                "price_range": [lo * self.tick, hi * self.tick],
                "inputs": {
                    "ratio": float(self.cfg.ob.IMBALANCE_RATIO),
                    "min_rows": int(self.cfg.ob.STACK_MIN_ROWS),
                    "bar_ts": det.bar_ts,
                },
            }
            for d, lo, hi in det.stacked
        ]

    def tick_regime_diag(self) -> dict[str, Any]:
        """``spread_one_tick_pct``, ``median_best_queue``: display only (is queue imbalance worth building?)."""
        n = len(self.spread_samples)
        one = sum(1 for s in self.spread_samples if s == 1)
        q = sorted(self.best_queue_samples)
        return {
            "spread_one_tick_pct": None if n == 0 else one / n,
            "median_best_queue": None if not q else q[len(q) // 2],
            "samples": n,
        }

    def agent_digest(self) -> dict[str, Any]:
        """``confirmed[]`` only — never ``fired[]`` (§6.8.3)."""
        return {
            "confirmed": [
                {"concept": t.concept, "band": t.band * self.tick, "bars_seen": t.bars_seen}
                for t in self.dev.confirmed()
            ]
        }

    def bubble_view(self) -> list[dict[str, Any]]:
        """Bubbles for the chart: √volume radius against the session's 99th-percentile volume (§6.6.3)."""
        if not self.bubbles:
            return []
        d = self.fp.dist_cell_vol
        vmax = None if d is None else d.value_at(99.0)
        vmin = min(x.vol for x in self.bubbles)
        ob = self.cfg.ob
        return [
            {
                "bar_ts": x.bar_ts,
                "price": x.price_ticks * self.tick,
                "side": x.side,
                "vol": x.vol,
                "halo": x.at_extreme,
                "label": x.label,
                "flags": ["TRADE_SIZE_DERIVED"],
                "r": None if vmax is None else bubble_radius(x.vol, vmin, vmax, float(ob.R_MIN), float(ob.R_MAX)),
            }
            for x in self.bubbles
        ]


def _trade_ns(msg: Mapping[str, Any], exch_ns: int, local_ns: int) -> int:
    """The print's exchange time (``last_traded_time``, seconds), else the feed time, else receipt."""
    ltt = msg.get("last_traded_time")
    if ltt:
        return int(ltt) * 1_000_000_000
    return exch_ns or local_ns


def _fmt(p: float) -> str:
    return f"{p:,.2f}".rstrip("0").rstrip(".")
