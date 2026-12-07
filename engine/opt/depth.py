"""Order books of the at-the-money options (FYERS Prime TBT depth, owner 2026-12-07 09:54).

Prime allows 15 TBT symbols (3 connections × 5). The futures keep connection 1; the recorder streams
the trade expiry's ATM ±2 strikes (5 CE on connection 2, 5 PE on connection 3) to ``tbt_opt``. Each
option gets the same positional 50-level book as the futures (``engine.ob.book.Book``, tick ₹0.05);
this module only summarises it: best bid / ask, spread, the quantity resting in the top 5 levels each
side and their imbalance — what an entry would actually trade against. Quantities are the feed's
units (contracts × lot size), exactly as the futures book.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from engine.ob.book import Book

__all__ = ["OPTION_TICK", "TOP_LEVELS", "OptionDepth"]

OPTION_TICK = 0.05  # NSE index option tick
TOP_LEVELS = 5  # levels each side summarised: an order larger than these would walk the book


class OptionDepth:
    def __init__(self, tick: float = OPTION_TICK) -> None:
        self.tick = tick
        self.books: dict[str, Book] = {}

    def on_update(self, u: Any, local_ns: int) -> None:
        """One ``DepthUpdate`` (engine.plumbing.tbt_decode) for any option ticker."""
        b = self.books.get(u.ticker)
        if b is None:
            b = self.books[u.ticker] = Book(u.ticker, self.tick)
        b.apply(u, local_ns)

    def summary(self, sym: str, now_ns: int, lot: int) -> dict[str, Any] | None:
        b = self.books.get(sym)
        if b is None or not b.updates:
            return None
        bids, asks = b.live_bids()[:TOP_LEVELS], b.live_asks()[:TOP_LEVELS]
        bid, ask = b.px(b.best_bid()), b.px(b.best_ask())
        bq, aq = sum(s.qty for s in bids), sum(s.qty for s in asks)
        spread = None if bid is None or ask is None else round(ask - bid, 2)
        return {
            "bid": bid,
            "ask": ask,
            "spread": spread,
            "spread_pct": None if spread is None or not ask else round(spread / ask, 4),
            "bid_qty5": bq,
            "ask_qty5": aq,
            "bid_lots5": round(bq / lot, 1) if lot else None,
            "ask_lots5": round(aq / lot, 1) if lot else None,
            "imbalance5": None if bq + aq == 0 else round((bq - aq) / (bq + aq), 3),
            "total_bid_qty": b.tbq,
            "total_ask_qty": b.tsq,
            "bids": [[b.px(s.price), s.qty] for s in bids],
            "asks": [[b.px(s.price), s.qty] for s in asks],
            "valid": b.top_valid() and not b.crossed(),
            "age_sec": round(max(0.0, (now_ns - b.last_update_ns) / 1e9), 1),
        }

    def summaries(self, now_ns: int, lot: int, only: Iterable[str] | None = None) -> dict[str, dict[str, Any]]:
        out = {}
        for sym in only if only is not None else list(self.books):
            s = self.summary(sym, now_ns, lot)
            if s is not None:
                out[sym] = s
        return out
