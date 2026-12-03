"""Trade prints, aggressor classification, CVD and flow imbalance (Orderbook §5, §6.2).

**Where prints come from (A2/A3, verified 2026-12-02).** The TBT socket in depth mode carries no
trade fields. The data socket's ``SymbolUpdate`` carries ``ltp``, ``last_traded_qty``,
``vol_traded_today`` (cumulative, exchange quantity) and second-resolution times. A print is
therefore derived from the increase in cumulative volume, ``q_i = v_i − v_(i−1)`` (§5.3), and every
one is flagged ``TRADE_SIZE_DERIVED`` and ``TRADE_TIMING_APPROX``: several trades inside one push
cannot be separated, so a bubble built from them is a ``VOLUME_BURST``, never a ``LARGE_PRINT``.

**The quote for classification** is the TBT book as applied at the moment the print is received.
Its age is the time since the book last changed; older than ``QUOTE_TRADE_SKEW_MS`` and the quote
is not evidence about the print, so only the tick rule is used and quality is ``LOW`` (§5.1).

Quantities are exchange quantity (contracts) throughout; lots only where the spec says lots.
"""

from __future__ import annotations

import collections
import enum
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from engine.core import ols_slope, safe_div

__all__ = [
    "Classifier",
    "CvdState",
    "Print",
    "Quality",
    "Side",
    "TradeDeriver",
    "cq_joint",
    "cvd_divergence",
]


class Side(enum.StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class Quality(enum.StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


@dataclass(frozen=True, slots=True)
class RawPrint:
    local_ns: int
    exch_ns: int
    price_ticks: int
    qty: int


@dataclass(frozen=True, slots=True)
class Print:
    local_ns: int
    exch_ns: int
    price_ticks: int
    qty: int
    side: Side | None  # None = UNCLASSIFIED: excluded from delta, counted in unclassified_qty
    quality: Quality | None
    # the pre-open call auction block: volume with no aggressor by construction — counted in price and
    # volume (footprint bar, profile, VWAP) but never as UNCLASSIFIED and never in CVD/flow windows
    auction: bool = False

    @property
    def delta(self) -> int:
        return self.qty if self.side is Side.BUY else -self.qty if self.side is Side.SELL else 0


@dataclass
class TradeDeriver:
    """``q_i = v_i − v_(i−1)`` from the data socket's cumulative volume (§5.3)."""

    tick: float
    last_vol: int | None = None
    base_vol: int | None = None  # cumulative volume at the first message seen (the baseline)
    off_tick: int = 0
    vol_regressions: int = 0

    def on_quote(self, msg: Mapping[str, Any], local_ns: int, exch_ns: int) -> RawPrint | None:
        vol, ltp = msg.get("vol_traded_today"), msg.get("ltp")
        if vol is None or ltp is None:
            return None
        v = int(vol)
        prev, self.last_vol = self.last_vol, v
        if prev is None:  # the first message is the baseline, never a print
            self.base_vol = v
            return None
        if v < prev:
            self.vol_regressions += 1
            return None
        if v == prev:
            return None
        t = float(ltp) / self.tick
        ticks = round(t)
        if abs(t - ticks) > 1e-6:
            self.off_tick += 1
        return RawPrint(local_ns, exch_ns, ticks, v - prev)

    def opening_block(self, rp: RawPrint, atp: float | None) -> RawPrint | None:
        """Volume traded before the first in-session print — the futures pre-open call auction (NSE runs
        one 09:00–09:08 for index futures; its quotes carry the previous session's ``ltp`` and
        ``last_traded_time``, so it never yields an in-session print). The block is priced at the feed's
        ``atp`` on the first in-session quote, which then averages only the auction and this print, so
        the session VWAP includes the same volume the exchange ATP does. None when there was none."""
        if self.base_vol is None or self.last_vol is None or not atp or atp <= 0:
            return None
        block = self.last_vol - rp.qty - self.base_vol
        if block <= 0:
            return None
        return RawPrint(rp.local_ns, rp.exch_ns, round(float(atp) / self.tick), block)

    def reset(self) -> None:
        self.last_vol = None
        self.base_vol = None


@dataclass
class Classifier:
    """§5.1, in order. ``last_p`` never crosses a session boundary."""

    last_p: int | None = None
    last_side: Side | None = None

    def _tick_rule(self, p: int) -> Side | None:
        if self.last_p is None:
            return None
        if p > self.last_p:
            return Side.BUY
        if p < self.last_p:
            return Side.SELL
        return self.last_side

    def classify(
        self, rp: RawPrint, bid: int | None, ask: int | None, quote_age_ms: float | None, skew_ms: float
    ) -> Print:
        p = rp.price_ticks
        side: Side | None
        quality: Quality | None
        if bid is None or ask is None or quote_age_ms is None:
            side, quality = None, None  # step 5: no snapshot at all
        elif quote_age_ms > skew_ms:
            side = self._tick_rule(p)  # step 1, stale: tick rule alone
            quality = Quality.LOW if side is not None else None
        elif p >= ask:
            side, quality = Side.BUY, Quality.HIGH
        elif p <= bid:
            side, quality = Side.SELL, Quality.HIGH
        else:
            side = self._tick_rule(p)
            quality = Quality.MEDIUM if side is not None else None
        self.last_p = p
        if side is not None:
            self.last_side = side
        return Print(rp.local_ns, rp.exch_ns, p, rp.qty, side, quality)

    def reset(self) -> None:
        self.last_p = None
        self.last_side = None


def cq_joint(vol_high: float, vol_med: float, vol_low: float, w_med: float, w_low: float) -> float | None:
    """``(vol_HIGH + w_med·vol_MED + w_low·vol_LOW) / total_classified_vol`` (§5.1.1)."""
    return safe_div(vol_high + w_med * vol_med + w_low * vol_low, vol_high + vol_med + vol_low)


@dataclass
class _Win:
    """Running sums over a time window of prints."""

    sec: float
    items: collections.deque[Print] = field(default_factory=collections.deque)
    delta: int = 0
    buy: int = 0
    sell: int = 0
    uncl: int = 0
    by_q: dict[Quality, int] = field(default_factory=lambda: dict.fromkeys(Quality, 0))

    def _add(self, p: Print, sign: int) -> None:
        self.delta += sign * p.delta
        if p.side is Side.BUY:
            self.buy += sign * p.qty
        elif p.side is Side.SELL:
            self.sell += sign * p.qty
        else:
            self.uncl += sign * p.qty
        if p.quality is not None:
            self.by_q[p.quality] += sign * p.qty

    def push(self, p: Print) -> None:
        self.items.append(p)
        self._add(p, 1)

    def expire(self, now_ns: int) -> None:
        cutoff = now_ns - int(self.sec * 1e9)
        while self.items and self.items[0].local_ns < cutoff:
            self._add(self.items.popleft(), -1)

    @property
    def total(self) -> int:
        return self.buy + self.sell + self.uncl

    def unclassified_pct(self) -> float | None:
        return safe_div(self.uncl, self.total)


@dataclass
class CvdState:
    """Session CVD, rolling CVD, flow imbalance and classification quality (§5.2, §5.1.1, §6.2)."""

    cvd_window_sec: float
    flow_window_sec: float
    max_unclassified_pct: float
    session_cvd: int = 0
    session_buy: int = 0
    session_sell: int = 0
    session_uncl: int = 0
    session_q: dict[Quality, int] = field(default_factory=lambda: dict.fromkeys(Quality, 0))
    series: collections.deque[tuple[int, int]] = field(default_factory=collections.deque)  # (ns, cvd)
    _cvd_win: _Win | None = None
    _flow_win: _Win | None = None

    def __post_init__(self) -> None:
        self._cvd_win = _Win(self.cvd_window_sec)
        self._flow_win = _Win(self.flow_window_sec)

    @property
    def cvd_win(self) -> _Win:
        assert self._cvd_win is not None
        return self._cvd_win

    @property
    def flow_win(self) -> _Win:
        assert self._flow_win is not None
        return self._flow_win

    def on_print(self, p: Print) -> None:
        if p.auction:
            return
        self.session_cvd += p.delta
        if p.side is Side.BUY:
            self.session_buy += p.qty
        elif p.side is Side.SELL:
            self.session_sell += p.qty
        else:
            self.session_uncl += p.qty
        if p.quality is not None:
            self.session_q[p.quality] += p.qty
        self.series.append((p.local_ns, self.session_cvd))
        self.cvd_win.push(p)
        self.flow_win.push(p)

    def advance(self, now_ns: int) -> None:
        self.cvd_win.expire(now_ns)
        self.flow_win.expire(now_ns)
        cutoff = now_ns - int(max(self.cvd_window_sec, 900.0) * 1e9)
        while self.series and self.series[0][0] < cutoff:
            self.series.popleft()

    # -- published values ----------------------------------------------------------------------------

    def quality_ok(self) -> bool | None:
        """§5.2: the window's CVD is invalid when unclassified share exceeds ``MAX_UNCLASSIFIED_PCT``."""
        u = self.cvd_win.unclassified_pct()
        return None if u is None else u <= self.max_unclassified_pct

    def rolling_cvd(self) -> int | None:
        return self.cvd_win.delta if self.quality_ok() else None

    def unclassified_pct(self) -> float | None:
        return self.cvd_win.unclassified_pct()

    def cq_joint(self, w_med: float, w_low: float) -> float | None:
        """Over the rolling CVD window — the window the Flow family's CVD inputs are read from."""
        q = self.cvd_win.by_q
        return cq_joint(q[Quality.HIGH], q[Quality.MEDIUM], q[Quality.LOW], w_med, w_low)

    def flow_imbalance(self, min_vol: float | None) -> float | None:
        """``FI = (buy − sell)/(buy + sell)``; null below ``FLOW_MIN_VOL`` (a SPEC_GAP until set) (§6.2)."""
        if min_vol is None:
            return None
        w = self.flow_win
        if w.buy + w.sell < min_vol:
            return None
        return safe_div(w.buy - w.sell, w.buy + w.sell)

    def cvd_slope(self, now_ns: int, sec: float | None) -> float | None:
        """OLS slope of session CVD over the last ``sec`` seconds, per second. Null without a window (SPEC_GAP)."""
        if sec is None or not self.quality_ok():
            return None
        cutoff = now_ns - int(sec * 1e9)
        pts = [(t, c) for t, c in self.series if t >= cutoff]
        return ols_slope([float(c) for _, c in pts], [(t - cutoff) / 1e9 for t, _ in pts])

    def reset(self) -> None:
        self.__init__(self.cvd_window_sec, self.flow_window_sec, self.max_unclassified_pct)  # type: ignore[misc]


def _pivots(vals: list[float], n: int, high: bool) -> list[int]:
    """Indices of confirmed swing pivots: strictly beyond the ``n`` bars before, at least as far as the ``n``
    bars after (so a pivot is confirmed ``n`` bars late and never repaints)."""
    out = []
    for i in range(n, len(vals) - n):
        v, left, right = vals[i], vals[i - n : i], vals[i + 1 : i + n + 1]
        is_high = v > max(left) and v >= max(right)
        is_low = v < min(left) and v <= min(right)
        if is_high if high else is_low:
            out.append(i)
    return out


def cvd_divergence(bars: list[tuple[float, float, int]], pivot_bars: int, max_span: int) -> str | None:
    """OB §5.2 CVD divergence (estimated), pivot-based, on completed 1-minute bars
    ``(high, low, session CVD at close)``.

    The two most recent confirmed swing highs (``pivot_bars`` each side) no more than ``max_span`` bars
    apart: BEARISH when the later one is a higher high with a lower CVD. Mirror on swing lows for BULLISH.
    When both pairs diverge, the more recent pivot wins. NONE when neither does; null until enough bars
    exist to confirm two pivots."""
    n = pivot_bars
    if n < 1 or len(bars) < 2 * n + 2:
        return None
    hs, ls, cs = [b[0] for b in bars], [b[1] for b in bars], [b[2] for b in bars]
    found: list[tuple[int, str]] = []
    ph = _pivots(hs, n, high=True)
    if len(ph) >= 2 and ph[-1] - ph[-2] <= max_span and hs[ph[-1]] > hs[ph[-2]] and cs[ph[-1]] < cs[ph[-2]]:
        found.append((ph[-1], "BEARISH"))
    pl = _pivots(ls, n, high=False)
    if len(pl) >= 2 and pl[-1] - pl[-2] <= max_span and ls[pl[-1]] < ls[pl[-2]] and cs[pl[-1]] > cs[pl[-2]]:
        found.append((pl[-1], "BULLISH"))
    if not found:
        return "NONE"
    return max(found)[1]
