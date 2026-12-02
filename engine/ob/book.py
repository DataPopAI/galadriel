"""Native-tick 50-level book, display buckets, book imbalance and OFI (Orderbook §3, §6.1, §6.4).

**Prices are integer ticks** (``ticks = price / tick``), never floats (§2.2). The TBT socket sends a
snapshot after (re)subscribing and then **positional** diffs: each level carries its slot ``num``
(0 = best) and only the fields that changed (verified 2026-12-02 against a recorded snapshot of
``NSE:NIFTY26DECFUT``: prices in paise, ``num`` 0..49, ``sequenceNo`` per message, tick 0.1).

A missed or out-of-order packet means the book can no longer be trusted: ``SEQUENCE_GAP`` and
``BOOK_RESYNC_PENDING`` until the next snapshot (§1.1, §12.2). Before the first snapshot the book
is ``BOOK_RESYNC_PENDING`` too. The sequence rule (+1 per message) is assumption A1 and is checked
against every recorded session by ``tools/ob_replay.py``.
"""

from __future__ import annotations

import collections
from collections.abc import Iterable
from dataclasses import dataclass, field

from engine.core import safe_div
from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate

__all__ = [
    "Book",
    "DepthUpdate",
    "LevelUpdate",
    "Row",
    "bucket_ask",
    "bucket_bid",
    "ofi_event",
]

N_LEVELS = 50
OFI_DEPTH = 3  # §6.4: report at depth 1, 2 and 3


def bucket_bid(ticks: int, bucket_ticks: int) -> int:
    """A bid goes to ``floor(p / B) · B`` (§3)."""
    return (ticks // bucket_ticks) * bucket_ticks


def bucket_ask(ticks: int, bucket_ticks: int) -> int:
    """An ask goes to ``ceil(p / B) · B`` (§3)."""
    return -((-ticks) // bucket_ticks) * bucket_ticks


@dataclass(slots=True)
class _Slot:
    price: int = 0  # ticks; 0 = empty slot
    qty: int = 0
    nord: int = 0

    def live(self) -> bool:
        return self.price > 0 and self.qty > 0


@dataclass(frozen=True, slots=True)
class Row:
    """One display row: one side only, by construction of the bucket rules (§3)."""

    bucket: int  # ticks
    side: str
    sum_qty: int
    sum_orders: int
    max_level_qty: int
    level_count: int
    vwap_ticks: float  # quantity-weighted price inside the row
    best_ticks: int  # best native price inside the row


def ofi_event(prev: tuple[int, int, int, int], cur: tuple[int, int, int, int]) -> int:
    """Cont–Kukanov–Stoikov ``e_n`` for one level: ``(bid_px, bid_q, ask_px, ask_q)`` before and after (§6.4)."""
    pbp, pbq, pap, paq = prev
    bp, bq, ap, aq = cur
    return (bq if bp >= pbp else 0) - (pbq if bp <= pbp else 0) - (aq if ap <= pap else 0) + (paq if ap >= pap else 0)


_FIELDS = ("price", "qty", "nord")


@dataclass
class Book:
    """The futures book for one ticker. ``apply`` processes every message; analytics read the state."""

    ticker: str
    tick: float
    bids: list[_Slot] = field(default_factory=lambda: [_Slot() for _ in range(N_LEVELS)])
    asks: list[_Slot] = field(default_factory=lambda: [_Slot() for _ in range(N_LEVELS)])
    tbq: int | None = None
    tsq: int | None = None
    seq: int | None = None
    resync_pending: bool = True
    sequence_gaps: int = 0
    seq_jumps: collections.Counter[int] = field(default_factory=collections.Counter)  # A1 evidence
    updates: int = 0
    last_update_ns: int = 0  # local receive time of the last applied message
    last_exch_ns: int = 0
    price_unit_errors: int = 0
    ofi_ready: bool = False  # the first three levels have been populated on both sides at least once
    ofi_events: collections.deque[tuple[int, tuple[int, ...]]] = field(default_factory=collections.deque)
    # Field-level heal after a SEQUENCE_GAP (A1: Fyers TBT conflates to ~2 frames/s and skips sequence
    # numbers). A missed diff can only have changed fields; once every (side, level, field) has been
    # rewritten after the gap, the missed diff no longer affects any value and the book is exact again.
    unhealed: set[tuple[str, int, str]] = field(default_factory=set)
    gap_since_ns: int = 0
    heals: int = 0
    heal_ms: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        paise = round(self.tick * 100)
        if paise <= 0 or abs(paise - self.tick * 100) > 1e-9:
            raise ValueError(f"tick {self.tick} is not a whole number of paise")
        self._tick_paise = paise

    # -- ingestion -----------------------------------------------------------------------------------

    def apply(self, u: DepthUpdate, local_ns: int) -> str | None:
        """Apply one update. Returns ``"SEQUENCE_GAP"`` when the message breaks the sequence."""
        flag = None
        if u.seq is not None and self.seq is not None and not u.snapshot:
            step = u.seq - self.seq
            self.seq_jumps[max(min(step, 3), -1)] += 1
            if step != 1:
                self.sequence_gaps += 1
                if not self.resync_pending or not self.unhealed:
                    self.gap_since_ns = local_ns
                self.resync_pending = True
                self.unhealed = {(sd, k, f) for sd in ("BID", "ASK") for k in range(N_LEVELS) for f in _FIELDS}
                flag = "SEQUENCE_GAP"
        if u.seq is not None:
            self.seq = u.seq
        if u.snapshot:
            self.bids = [_Slot() for _ in range(N_LEVELS)]
            self.asks = [_Slot() for _ in range(N_LEVELS)]
            self.resync_pending = False
            self.unhealed.clear()
        prev_top = self._top(OFI_DEPTH)
        for lv in u.levels:
            if not 0 <= lv.num < N_LEVELS:
                continue
            slot = (self.bids if lv.side == "BID" else self.asks)[lv.num]
            if lv.price_paise is not None:
                if lv.price_paise % self._tick_paise:
                    self.price_unit_errors += 1
                slot.price = lv.price_paise // self._tick_paise
            if lv.qty is not None:
                slot.qty = lv.qty
            if lv.nord is not None:
                slot.nord = lv.nord
            if self.unhealed:
                for f, val in (("price", lv.price_paise), ("qty", lv.qty), ("nord", lv.nord)):
                    if val is not None:
                        self.unhealed.discard((lv.side, lv.num, f))
        if self.resync_pending and flag is None and not u.snapshot and self.gap_since_ns and not self.unhealed:
            self.resync_pending = False  # healed field by field (see ``unhealed``)
            self.heals += 1
            self.heal_ms.append((local_ns - self.gap_since_ns) / 1e6)
        if u.tbq is not None:
            self.tbq = u.tbq
        if u.tsq is not None:
            self.tsq = u.tsq
        self.updates += 1
        self.last_update_ns = local_ns
        if u.exch_ns:
            self.last_exch_ns = u.exch_ns
        cur_top = self._top(OFI_DEPTH)
        if cur_top is not None and not self.resync_pending:
            self.ofi_ready = True
        if not self.resync_pending and prev_top and cur_top and prev_top != cur_top:
            self.ofi_events.append((local_ns, tuple(ofi_event(p, c) for p, c in zip(prev_top, cur_top, strict=True))))
        return flag

    def _top(self, depth: int) -> list[tuple[int, int, int, int]] | None:
        """The first ``depth`` levels on both sides, or None unless all of them are populated."""
        out = []
        for k in range(depth):
            b, a = self.bids[k], self.asks[k]
            if not (b.live() and a.live()):
                return None
            out.append((b.price, b.qty, a.price, a.qty))
        return out

    # -- reads ---------------------------------------------------------------------------------------

    def top_valid(self) -> bool:
        """Best bid and best ask are exact: no gap pending, or both level-0 prices rewritten since it.

        A missed diff can only have set fields, so level 0's price, once rewritten after the gap, is the
        current best price even while deeper fields await their heal — enough for trade classification."""
        if not self.resync_pending:
            return True
        if not self.gap_since_ns:  # never had a snapshot: nothing is known to be exact
            return False
        return ("BID", 0, "price") not in self.unhealed and ("ASK", 0, "price") not in self.unhealed

    def live_bids(self) -> list[_Slot]:
        return [s for s in self.bids if s.live()]

    def live_asks(self) -> list[_Slot]:
        return [s for s in self.asks if s.live()]

    def best_bid(self) -> int | None:
        b = self.bids[0]
        return b.price if b.live() else None

    def best_ask(self) -> int | None:
        a = self.asks[0]
        return a.price if a.live() else None

    def px(self, ticks: int | None) -> float | None:
        return None if ticks is None else round(ticks * self.tick, 10)

    def crossed(self) -> bool:
        """``BOOK_CROSSED``: bid at or above ask. Equivalent to one row holding both sides (§3)."""
        b, a = self.best_bid(), self.best_ask()
        return b is not None and a is not None and b >= a

    def rows(self, bucket_pts: float) -> list[Row]:
        bt = round(bucket_pts / self.tick)
        if bt <= 0 or abs(bt * self.tick - bucket_pts) > 1e-9:
            raise ValueError(f"bucket {bucket_pts} is not a whole number of ticks of {self.tick}")
        out = []
        for side, slots, fn in (("BID", self.live_bids(), bucket_bid), ("ASK", self.live_asks(), bucket_ask)):
            groups: dict[int, list[_Slot]] = collections.defaultdict(list)
            for s in slots:
                groups[fn(s.price, bt)].append(s)
            for bucket, ss in groups.items():
                q = sum(s.qty for s in ss)
                out.append(
                    Row(
                        bucket,
                        side,
                        q,
                        sum(s.nord for s in ss),
                        max(s.qty for s in ss),
                        len(ss),
                        sum(s.price * s.qty for s in ss) / q,
                        max(s.price for s in ss) if side == "BID" else min(s.price for s in ss),
                    )
                )
        return sorted(out, key=lambda r: r.bucket)

    def depth_coverage(self) -> tuple[float | None, float | None]:
        """``(depth_low, depth_high)``: beyond these the ladder has **no data**, never zero (§3)."""
        bs, as_ = self.live_bids(), self.live_asks()
        return (
            self.px(min(s.price for s in bs)) if bs else None,
            self.px(max(s.price for s in as_)) if as_ else None,
        )

    def imbalance(self, n: int) -> float | None:
        """``I_N = (Σ bidQ − Σ askQ) / Σ both`` over the first ``n`` native levels (§6.1)."""
        bq = sum(s.qty for s in self.bids[:n] if s.live())
        aq = sum(s.qty for s in self.asks[:n] if s.live())
        if not self.bids[0].live() or not self.asks[0].live():
            return None
        return safe_div(bq - aq, bq + aq)

    def microprice(self) -> float | None:
        """``(bidPx·askQ + askPx·bidQ) / (bidQ + askQ)`` at level 1 (§6.1)."""
        b, a = self.bids[0], self.asks[0]
        if not (b.live() and a.live()):
            return None
        m = safe_div(b.price * a.qty + a.price * b.qty, b.qty + a.qty)
        return None if m is None else m * self.tick

    def spread_ticks(self) -> int | None:
        b, a = self.best_bid(), self.best_ask()
        return None if b is None or a is None else a - b

    def ofi_window(self, now_ns: int, sec: float | None, depth: int) -> int | None:
        """Σ ``e_n`` over the window, summed across the first ``depth`` levels. Null without a window (SPEC_GAP)."""
        if sec is None or not 1 <= depth <= OFI_DEPTH or not self.ofi_ready or self.resync_pending:
            return None
        cutoff = now_ns - int(sec * 1e9)
        while self.ofi_events and self.ofi_events[0][0] < cutoff - int(600e9):
            self.ofi_events.popleft()  # keep 10 minutes beyond any window in use
        return sum(sum(e[:depth]) for t, e in self.ofi_events if t >= cutoff)


def total_qty(rows: Iterable[Row], side: str) -> int:
    return sum(r.sum_qty for r in rows if r.side == side)
