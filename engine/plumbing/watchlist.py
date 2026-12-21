"""The swing-trading watchlist's live data (owner 2026-12-21 13:55): which instruments each stock streams, the TBT
depth connections they share with the Nifty future, and the stock option-chain poller.

* **Instruments** are read from the Fyers symbol master, never built: each stock's near-month future (TBT depth and
  data socket) and its cash line ``NSE:<SYM>-EQ`` (data socket; the option chain's underlying). A name the master
  does not have is skipped and logged — one missing stock never stops the recorder.
* **TBT**: Prime allows 15 symbols on 3 connections × 5: the watchlist futures first, the Nifty future only while a
  slot is free (15 stocks: none — the Nifty intraday system is stopped). Every frame goes to the recording's
  ``tbt`` stream; each desk keeps only its
  own ticker (engine/ob/desk.py), so the Nifty replay and archive are unchanged.
* **Option chains**: each stock's three monthly expiries, each polled once per ``WATCHLIST_CHAIN_SEC``, round robin
  through the shared API budget (CHAIN priority), recorded to ``chain_sw`` with the stock's name and expiry.
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from engine.plumbing.symbols import SymbolError, SymbolMaster

log = logging.getLogger("galadriel.watchlist")

__all__ = ["StockChainPoller", "WatchItem", "resolve", "tbt_groups"]

TBT_PER_CONN = 5
TBT_CONNS = 3


@dataclass(frozen=True)
class WatchItem:
    name: str
    fut: str
    eq: str | None
    lot: int
    tick: float
    expiry: dt.date | None

    def meta(self) -> dict[str, Any]:
        return {"name": self.name, "fut": self.fut, "eq": self.eq, "lot": self.lot, "tick": self.tick,
                "expiry": None if self.expiry is None else self.expiry.isoformat()}  # fmt: skip


def resolve(master: SymbolMaster, names: Sequence[str], today: dt.date) -> list[WatchItem]:
    out: list[WatchItem] = []
    for name in dict.fromkeys(str(n).strip().upper() for n in names if str(n).strip()):
        try:
            fut = master.near_future(name, today)
        except SymbolError as exc:
            log.error("watchlist %s skipped: %s", name, exc)
            continue
        eq = f"NSE:{name}-EQ"
        out.append(WatchItem(name, fut.ticker, eq if eq in master.by_ticker else None, fut.lot_size, fut.tick_size,
                             fut.expiry))  # fmt: skip
    return out


def tbt_groups(nifty_fut: str, items: Sequence[WatchItem]) -> list[list[str]]:
    """The TBT symbols per connection, 5 a connection, at most 3: the watchlist futures first (owner 2026-12-21
    14:34: 15 stocks fill Prime's 15 slots), the Nifty future only while a slot is free."""
    cap = TBT_PER_CONN * TBT_CONNS
    stocks = [i.fut for i in items]
    syms = [*stocks, nifty_fut] if len(stocks) < cap else stocks
    if len(syms) > cap:
        log.error("TBT: %d symbols, Prime allows %d — dropped %s", len(syms), cap, syms[cap:])
        syms = syms[:cap]
    return [syms[k : k + TBT_PER_CONN] for k in range(0, len(syms), TBT_PER_CONN)]


class StockChainPoller:
    """Round-robin option chains for the watchlist stocks, ``EXPIRIES`` expiries each (owner 2026-12-21 19:42: the
    current month, the next and the month after — NSE lists three monthly stock-option expiries). A stock's expiries
    come from the first poll's ``expiryData`` (the nearest expiry's chain, requested without a timestamp) and are
    re-read each session; each later poll asks one expiry by its ``expiry`` epoch (the Fyers ``timestamp``).
    ``fetch(symbol, timestamp)`` returns the Fyers response; ``acquire()`` takes a slot from the shared API budget
    (False: skipped, tried next turn)."""

    EXPIRIES = 3

    def __init__(  # noqa: PLR0917
        self, items: Sequence[WatchItem], fetch: Callable[[str, str], Any], acquire: Callable[[], bool],
        record: Callable[[int, Mapping[str, Any]], None], every_sec: float, in_window: Callable[[], bool],
    ) -> None:  # fmt: skip
        self.items = [i for i in items if i.eq]
        self.fetch, self.acquire, self.record = fetch, acquire, record
        self.every_sec, self.in_window = float(every_sec), in_window
        self.expiries: dict[str, list[tuple[str, str]]] = {}  # name → [(date dd-mm-yyyy, epoch)], nearest first
        self.k = 0
        self.stats = {"sent": 0, "skipped_budget": 0, "errors": 0}
        self.stop = threading.Event()

    def _pairs(self) -> list[tuple[WatchItem, int]]:
        return [(it, e) for it in self.items for e in range(self.EXPIRIES)]

    def step(self) -> None:
        pairs = self._pairs()
        if not pairs:
            return
        it, e = pairs[self.k % len(pairs)]
        self.k += 1
        known = self.expiries.get(it.name)
        if known is None and e > 0:
            return  # the stock's expiries are learnt from its nearest-expiry poll first
        if known is not None and e >= len(known):
            return
        ts = "" if known is None else known[e][1]
        if not self.acquire():
            self.stats["skipped_budget"] += 1
            return
        try:
            resp = self.fetch(str(it.eq), ts)
        except Exception as exc:  # network: counted, the next poll goes out on time
            self.stats["errors"] += 1
            log.warning("stock chain %s expiry %d: %r", it.name, e, exc)
            return
        self.stats["sent"] += 1
        ok = isinstance(resp, Mapping) and resp.get("s") == "ok"
        if not ok:
            self.stats["errors"] += 1
        exp_list = []
        if ok:
            for x in ((resp.get("data") or {}).get("expiryData") or [])[: self.EXPIRIES]:
                if isinstance(x, Mapping) and x.get("date") and x.get("expiry"):
                    exp_list.append((str(x["date"]), str(x["expiry"])))
            if exp_list and (known is None or e == 0):
                self.expiries[it.name] = exp_list
        cur = self.expiries.get(it.name) or exp_list
        date = cur[e][0] if e < len(cur) else None
        self.record(time.time_ns(), {"underlying": it.name, "symbol": it.eq, "expiry": date, "expiry_index": e,
                                     "resp": resp})  # fmt: skip

    def run(self) -> None:
        gap = self.every_sec / max(1, len(self._pairs()))
        while not self.stop.is_set():
            if self.in_window():
                self.step()
            self.stop.wait(gap)

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.run, name="stock-chains", daemon=True)
        t.start()
        return t
