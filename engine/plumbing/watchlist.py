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

import contextlib
import datetime as dt
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engine.plumbing.symbols import SymbolError, SymbolMaster

log = logging.getLogger("galadriel.watchlist")

__all__ = ["QuoteBoard", "StockChainPoller", "WatchItem", "resolve", "tbt_groups"]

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


# Index entries of the swing watchlist (owner 2027-01-01: NIFTYFUT replaces JIOFIN in the TBT list): the watchlist
# name → (the symbol master's underlying for the near future, the cash line). An index trades no volume of its own,
# so its live volume and VWAP are its future's (the VWAP shifted by the basis); its candles get the future's volume
# in the post-session store (tools/swing_archive.py).
INDEX_NAMES: dict[str, tuple[str, str]] = {"NIFTYFUT": ("NIFTY", "NSE:NIFTY50-INDEX")}


def is_index(name: str) -> bool:
    return str(name).upper() in INDEX_NAMES


def cash_symbol(name: str) -> str:
    """The watchlist name's cash line: ``NSE:<SYM>-EQ`` for a stock, the index for an index entry."""
    n = str(name).upper()
    return INDEX_NAMES[n][1] if n in INDEX_NAMES else f"NSE:{n}-EQ"


def master_name(name: str) -> str:
    """The symbol master's underlying for the watchlist name (NIFTYFUT → NIFTY)."""
    n = str(name).upper()
    return INDEX_NAMES[n][0] if n in INDEX_NAMES else n


QUOTE_WRITE_SEC = 1.0
BARS_WRITE_SEC = 3.0
IST_TZ = dt.timezone(dt.timedelta(hours=5, minutes=30))
QUOTE_FIELDS = (("ltp", "ltp"), ("open", "open_price"), ("high", "high_price"), ("low", "low_price"),
                ("prev_close", "prev_close_price"), ("ch", "ch"), ("chp", "chp"), ("vol", "vol_traded_today"),
                ("ltt", "last_traded_time"), ("atp", "avg_trade_price"))  # fmt: skip  # atp: the day's VWAP


class QuoteBoard:
    """The watchlist's live prices from the data socket (owner 2026-12-22 12:44: the chart's price in real time):
    each stock's cash line and future, written to ``path`` (state/swing/quotes.json) at most every
    QUOTE_WRITE_SEC, atomically, with the lot size the option picks need."""

    def __init__(self, items: Sequence[WatchItem], path: Path, bar_names: Sequence[str] = ()) -> None:
        """``bar_names``: the stocks whose chart line (the cash line; an index entry's future) is also kept as live
        1-minute bars (state/swing/bars_live.json) for the VWAP signal (owner 2027-01-01)."""
        self.path = path
        self.by_ticker: dict[str, tuple[str, str]] = {}
        self.data: dict[str, dict[str, Any]] = {}
        self.bar_sym: dict[str, str] = {}
        for i in items:
            if i.name in set(bar_names):
                sym = i.fut if is_index(i.name) else i.eq
                if sym:
                    self.bar_sym[sym] = i.name
        self.bars: dict[str, dict[int, list[float]]] = {}  # name → minute epoch → [o, h, l, c, v, atp]
        self._cum: dict[str, float] = {}  # name → the day's cumulative volume at the last tick
        self._bars_day: str | None = None
        self._bars_last = 0.0
        for i in items:
            self.data[i.name] = {"lot": i.lot, "tick": i.tick}
            if is_index(i.name):
                self.data[i.name]["fut_symbol"] = i.fut
            self.by_ticker[i.fut] = (i.name, "FUT")
            if i.eq:
                self.by_ticker[i.eq] = (i.name, "EQ")
        self._last = 0.0
        self._lock = threading.Lock()

    def update(self, msg: Any, now: float | None = None) -> None:
        if not isinstance(msg, Mapping):
            return
        hit = self.by_ticker.get(str(msg.get("symbol")))
        if hit is None or msg.get("ltp") is None:
            return
        name, kind = hit
        q = self.data[name].setdefault(kind, {})
        for out, key in QUOTE_FIELDS:
            if msg.get(key) is not None:
                q[out] = msg[key]
        now = time.time() if now is None else now
        q["ts"] = now
        bname = self.bar_sym.get(str(msg.get("symbol")))
        if bname is not None:
            self._bar(bname, msg, now)
        if is_index(name):
            self._index_from_future(self.data[name])
        if now - self._last >= QUOTE_WRITE_SEC:
            self.write(now)

    def _bar(self, name: str, msg: Mapping[str, Any], now: float) -> None:
        """The chart line's live minute: OHLC from each tick, volume from the day's cumulative volume, the exchange's
        average traded price (the session VWAP) at the minute's last tick."""
        ltt = msg.get("last_traded_time")
        ts = float(ltt) if isinstance(ltt, int | float) and abs(float(ltt) - now) < 3600 else now
        day = dt.datetime.fromtimestamp(ts, IST_TZ).date().isoformat()
        if day != self._bars_day:
            self._bars_day, self.bars, self._cum = day, {}, {}
        m = int(ts) // 60 * 60
        px = float(msg["ltp"])
        cum = msg.get("vol_traded_today")
        dv = 0.0
        if isinstance(cum, int | float):
            prev = self._cum.get(name)
            dv = max(0.0, float(cum) - prev) if prev is not None else 0.0
            self._cum[name] = float(cum)
        b = self.bars.setdefault(name, {}).get(m)
        atp = msg.get("avg_trade_price")
        if b is None:
            self.bars[name][m] = [px, px, px, px, dv, float(atp) if atp else 0.0]
        else:
            b[1], b[2], b[3] = max(b[1], px), min(b[2], px), px
            b[4] += dv
            if atp:
                b[5] = float(atp)
        if now - self._bars_last >= BARS_WRITE_SEC:
            self._bars_last = now
            try:
                stocks = {n: [[k, *v] for k, v in sorted(d.items())] for n, d in self.bars.items()}
                body = {"day": self._bars_day, "ts": now, "stocks": stocks}
                p = self.path.parent / "bars_live.json"
                tmp = p.with_suffix(".tmp")
                tmp.write_text(json.dumps(body, separators=(",", ":")))
                os.replace(tmp, p)
            except OSError as exc:
                log.warning("live bars not written: %s", exc)

    @staticmethod
    def _index_from_future(d: dict[str, Any]) -> None:
        """An index line carries no volume or VWAP: its future's volume, and the future's VWAP less the basis."""
        eq, fut = d.get("EQ"), d.get("FUT")
        if not isinstance(eq, dict) or not isinstance(fut, dict):
            return
        if fut.get("vol") is not None:
            eq["vol"] = fut["vol"]
        if fut.get("atp") and fut.get("ltp") and eq.get("ltp"):
            eq["atp"] = round(float(fut["atp"]) - (float(fut["ltp"]) - float(eq["ltp"])), 2)

    def write(self, now: float) -> None:
        with self._lock:
            self._last = now
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"ts": now, "stocks": self.data}))
                os.replace(tmp, self.path)
            except OSError as exc:  # the chart falls back to its minute candles
                log.warning("quotes not written: %s", exc)


FLOW_WRITE_SEC = 5.0


class LiveFlow:
    """Today's order flow per stock future, live (owner 2026-12-25: delta, volume coloured by bar delta and CVD on
    every watchlist chart, as on the Nifty chart). The same method as the post-session Tier B replay
    (engine/plumbing/swing_store.replay_l1): each print from the data socket's cumulative volume (the order-book
    desk's ``TradeDeriver``), classified by its ``Classifier`` against the same message's best bid / ask. Per minute
    [start epoch s, volume, bought at the ask, sold at the bid, unclassified], written to ``path``
    (state/swing/flow_live.json) at most every FLOW_WRITE_SEC. The stored minutes (swing_flow_1m; TBT for Tier A)
    replace these once the post-session archive has run."""

    def __init__(self, items: Sequence[WatchItem], path: Path, t_open: dt.time, t_close: dt.time) -> None:
        from engine.ob.flow import Classifier, TradeDeriver  # noqa: PLC0415

        self.path = path
        self.t_open, self.t_close = t_open, t_close
        self._deriver, self._classifier = TradeDeriver, Classifier
        self.items = {i.fut: i for i in items}
        self.day: dt.date | None = None
        self.st: dict[str, dict[str, Any]] = {}
        self._last = 0.0
        self._lock = threading.Lock()

    def _window(self, day: dt.date) -> tuple[int, int]:
        from engine.plumbing.clock import IST  # noqa: PLC0415

        a = dt.datetime.combine(day, self.t_open, IST).timestamp()
        b = dt.datetime.combine(day, self.t_close, IST).timestamp()
        return int(a * 1e9), int(b * 1e9)

    def update(self, msg: Any, local_ns: int, now: float | None = None) -> None:
        from engine.ob.flow import Side  # noqa: PLC0415
        from engine.plumbing.clock import IST  # noqa: PLC0415

        if not isinstance(msg, Mapping):
            return
        sym = str(msg.get("symbol"))
        item = self.items.get(sym)
        if item is None:
            return
        day = dt.datetime.fromtimestamp(local_ns / 1e9, IST).date()
        if day != self.day:  # a new session starts from nothing
            self.day, self.st = day, {}
        x = self.st.get(sym)
        if x is None:
            tk = float(item.tick or 0.05)
            x = self.st[sym] = {"der": self._deriver(tk), "cls": self._classifier(), "bid": None, "ask": None,
                                "tick": tk, "m": {}, "cells": {}}  # fmt: skip
        tick = x["tick"]
        bid, ask = msg.get("bid_price"), msg.get("ask_price")
        if bid and ask and float(ask) >= float(bid) > 0:
            x["bid"], x["ask"] = round(float(bid) / tick), round(float(ask) / tick)
        ltt = msg.get("last_traded_time")
        trade_ns = int(ltt) * 1_000_000_000 if ltt else local_ns
        rp = x["der"].on_quote(msg, local_ns, trade_ns)
        open_ns, close_ns = self._window(day)
        if rp is not None and open_ns <= trade_ns < close_ns:
            pr = x["cls"].classify(rp, x["bid"], x["ask"], 0.0 if x["bid"] is not None else None, 1.0)
            m = trade_ns // 60_000_000_000 * 60
            b = x["m"].setdefault(m, [m, 0, 0, 0, 0])
            b[1] += rp.qty
            b[2 if pr.side is Side.BUY else 3 if pr.side is Side.SELL else 4] += rp.qty
            # the minute's footprint (owner 2026-12-30, traps): price ticks → [sold at bid, bought at ask, unclassified]
            cell = x["cells"].setdefault(m, {}).setdefault(rp.price_ticks, [0, 0, 0])
            cell[1 if pr.side is Side.BUY else 0 if pr.side is Side.SELL else 2] += rp.qty
        now = time.time() if now is None else now
        if now - self._last >= FLOW_WRITE_SEC:
            self.write(now)

    def snapshot(self) -> dict[str, Any]:
        return {
            "day": self.day.isoformat() if self.day else None, "method": "L1",
            "stocks": {self.items[s].name: {"symbol": s, "m": [x["m"][k] for k in sorted(x["m"])]}
                       for s, x in self.st.items() if x["m"]},
        }  # fmt: skip

    def flush_cells(self, now: float) -> None:
        """Appends each completed minute's footprint, one line per stock and minute, to ``flow_cells_<day>.jsonl``
        beside the live file: [price, sold at bid, bought at ask, unclassified] cells, as swing_flow_1m.cells."""
        if self.day is None:
            return
        cur = int(now) // 60 * 60
        lines = []
        for sym, x in self.st.items():
            for m in sorted(k for k in x["cells"] if k < cur):
                cells = x["cells"].pop(m)
                tick = x["tick"]
                lines.append(json.dumps({"n": self.items[sym].name, "m": m,
                                         "c": [[round(k * tick, 4), *v] for k, v in sorted(cells.items())]},
                                        separators=(",", ":")))  # fmt: skip
        if not lines:
            return
        try:
            with (self.path.parent / f"flow_cells_{self.day.isoformat()}.jsonl").open("a") as fh:
                fh.write("\n".join(lines) + "\n")
        except OSError as exc:
            log.warning("live footprint not written: %s", exc)

    def write(self, now: float) -> None:
        with self._lock:
            self._last = now
            self.flush_cells(now)
            try:
                body = self.snapshot() | {"ts": now}
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(body, separators=(",", ":")))
                os.replace(tmp, self.path)
            except OSError as exc:  # the chart shows the stored minutes only
                log.warning("live flow not written: %s", exc)


def resolve(master: SymbolMaster, names: Sequence[str], today: dt.date) -> list[WatchItem]:
    out: list[WatchItem] = []
    for name in dict.fromkeys(str(n).strip().upper() for n in names if str(n).strip()):
        try:
            fut = master.near_future(master_name(name), today)
        except SymbolError as exc:
            log.error("watchlist %s skipped: %s", name, exc)
            continue
        eq = cash_symbol(name)
        if is_index(name):  # the master's own index row (its ticker is read, not built)
            with contextlib.suppress(SymbolError):
                eq = master.index(master_name(name)).ticker
        out.append(WatchItem(name, fut.ticker, eq if eq in master.by_ticker else None, fut.lot_size, fut.tick_size,
                             fut.expiry))  # fmt: skip
    return out


def tbt_groups(nifty_fut: str, items: Sequence[WatchItem]) -> list[list[str]]:
    """The TBT symbols per connection, 5 a connection, at most 3: the watchlist futures first (owner 2026-12-21
    14:34: 15 stocks fill Prime's 15 slots), the Nifty future only while a slot is free."""
    cap = TBT_PER_CONN * TBT_CONNS
    stocks = list(dict.fromkeys(i.fut for i in items))
    syms = [*stocks, nifty_fut] if len(stocks) < cap and nifty_fut not in stocks else stocks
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
        extra: Sequence[WatchItem] = (), extra_every_sec: float | None = None,
    ) -> None:  # fmt: skip
        self.items = [i for i in items if i.eq]
        # Tier B (owner 2026-12-23): polled every extra_every_sec, interleaved with the Tier A pairs, which come round
        # extra_every_sec / every_sec times per cycle
        self.extra = [i for i in extra if i.eq and i.name not in {x.name for x in self.items}]
        self.extra_every_sec = float(extra_every_sec or every_sec)
        self.fetch, self.acquire, self.record = fetch, acquire, record
        self.every_sec, self.in_window = float(every_sec), in_window
        self.expiries: dict[str, list[tuple[str, str]]] = {}  # name → [(date dd-mm-yyyy, epoch)], nearest first
        self.k = 0
        self.stats = {"sent": 0, "skipped_budget": 0, "errors": 0}
        self.stop = threading.Event()

    def _pairs(self) -> list[tuple[WatchItem, int]]:
        """One cycle (``cycle_sec``): each Tier A pair ``reps`` times, each Tier B pair once, evenly interleaved."""
        a = [(it, e) for it in self.items for e in range(self.EXPIRIES)]
        b = [(it, e) for it in self.extra for e in range(self.EXPIRIES)]
        if not b:
            return a
        reps = self.reps
        chunks = [b[k::reps] for k in range(reps)]
        return [p for k in range(reps) for p in (*a, *chunks[k])]

    @property
    def reps(self) -> int:
        return max(1, round(self.extra_every_sec / self.every_sec)) if self.extra else 1

    @property
    def cycle_sec(self) -> float:
        return self.every_sec * self.reps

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
        if not self.acquire():  # the budget is full: the same pair goes out on the next turn (no gap in its cadence)
            self.stats["skipped_budget"] += 1
            self.k -= 1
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
        gap = self.cycle_sec / max(1, len(self._pairs()))
        while not self.stop.is_set():
            if self.in_window():
                self.step()
            self.stop.wait(gap)

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.run, name="stock-chains", daemon=True)
        t.start()
        return t
