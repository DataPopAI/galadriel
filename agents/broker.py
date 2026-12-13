"""The broker interface and its PAPER implementation (owner brief 2026-12-12 §5.7, §11, §14).

The Execution step talks to a broker only through ``place`` (one order, one idempotency key) and reads back the
order's real status; it never assumes a fill because a request was accepted. ``PaperBroker`` keeps its own order
ledger and net positions (``paper_broker.json``), separate from the supervisor's position state, so
reconciliation compares two independent records exactly as it would against Fyers.

PAPER fill model (conservative, as before): BUY at the live ask, SELL at the live bid, only on a quote no older
than ``quote_max_age_sec``. Immediate-or-cancel: a BUY fills only what the option's top-5 ask levels hold (Prime
TBT depth, whole lots); the rest is cancelled → PARTIALLY_FILLED. No depth known → filled in full. A key seen
before returns the original order (``duplicate``) — the same approved trade can never be ordered twice.

LIVE (Fyers orders, broker-side stop orders, Fyers position / order-book reconciliation) is NOT built: LIVE stays
locked (OPEN_VALUES "PAPER / LIVE switch"). ``LiveBroker`` refuses every call; the gated Fyers broker is
agents/live_broker.py.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

__all__ = ["Broker", "LiveBroker", "Order", "PaperBroker", "reconcile"]

TERMINAL = ("FILLED", "PARTIALLY_FILLED", "REJECTED", "CANCELLED")


@dataclass
class Order:
    order_id: str
    key: str  # idempotency key: approval id (entries) / trade id + exit tag (exits)
    symbol: str
    side: str  # BUY | SELL
    qty: int  # units
    status: str = "SUBMITTED"
    filled: int = 0
    avg_price: float | None = None
    reason: str | None = None
    ts: str = ""
    duplicate: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


class QuoteLike(Protocol):
    @property
    def bid(self) -> float | None: ...
    @property
    def ask(self) -> float | None: ...
    @property
    def age_sec(self) -> float | None: ...
    @property
    def ask_qty5(self) -> int | None: ...


class Broker(Protocol):
    def place(  # noqa: PLR0917
        self, key: str, symbol: str, side: str, qty: int, lot: int, q: QuoteLike | None, now: dt.datetime
    ) -> Order: ...
    def position(self, symbol: str) -> int: ...
    def positions(self) -> dict[str, int]: ...


class PaperBroker:
    mode = "PAPER"

    def __init__(self, path: Path, quote_max_age_sec: float = 10.0) -> None:
        self.path, self.max_age = path, quote_max_age_sec
        self.st: dict[str, Any] = {"day": "", "orders": {}, "positions": {}, "seq": 0}
        with contextlib.suppress(OSError, ValueError):
            self.st.update(json.loads(path.read_text()))

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.st, default=str))
        os.replace(tmp, self.path)

    def roll(self, now: dt.datetime) -> None:
        """A new day keeps the positions (a position is never left overnight; reconciliation would flag it) and
        drops yesterday's orders from the idempotency ledger."""
        d = now.date().isoformat()
        if self.st["day"] != d:
            self.st.update(day=d, orders={})
            self._save()

    def place(  # noqa: PLR0917
        self, key: str, symbol: str, side: str, qty: int, lot: int, q: QuoteLike | None, now: dt.datetime
    ) -> Order:
        old = self.st["orders"].get(key)
        if old is not None:
            o = Order(**{k: v for k, v in old.items() if k in Order.__dataclass_fields__})
            o.duplicate = True
            return o
        self.st["seq"] = int(self.st["seq"]) + 1
        o = Order(
            f"P{now:%Y%m%d}-{self.st['seq']:05d}", key, symbol, side, int(qty), ts=now.isoformat(timespec="seconds")
        )
        px = None if q is None else (q.ask if side == "BUY" else q.bid)
        if qty <= 0 or side not in ("BUY", "SELL"):
            o.status, o.reason = "REJECTED", "BAD_ORDER"
        elif q is None or px is None or px <= 0:
            o.status, o.reason = "REJECTED", "NO_QUOTE"
        elif q.age_sec is None or q.age_sec > self.max_age:
            o.status, o.reason = "REJECTED", "STALE_QUOTE"
        elif side == "SELL" and qty > self.position(symbol):
            o.status, o.reason = "REJECTED", "SELL_MORE_THAN_HELD"
        else:
            fill = qty
            if side == "BUY" and q.ask_qty5 is not None:
                fill = min(qty, (int(q.ask_qty5) // lot) * lot)  # whole lots the top 5 ask levels hold
            if fill <= 0:
                o.status, o.reason = "REJECTED", "NO_LIQUIDITY"
            else:
                o.filled, o.avg_price = fill, float(px)
                o.status = "FILLED" if fill == qty else "PARTIALLY_FILLED"
                if fill < qty:
                    o.reason = f"IOC: {qty - fill} units cancelled (book held {q.ask_qty5})"
                pos = self.position(symbol) + (fill if side == "BUY" else -fill)
                self.st["positions"][symbol] = pos
                if pos == 0:
                    self.st["positions"].pop(symbol, None)
        self.st["orders"][key] = asdict(o)
        self._save()
        return o

    def adopt(self, symbol: str, units: int, now: dt.datetime) -> None:
        """A position opened before this ledger existed (deploy during a position): recorded, flagged."""
        self.st["positions"][symbol] = int(units)
        self.st.setdefault("adopted", []).append({"symbol": symbol, "units": units, "ts": now.isoformat()})
        self._save()

    def position(self, symbol: str) -> int:
        return int(self.st["positions"].get(symbol) or 0)

    def positions(self) -> dict[str, int]:
        return {k: int(v) for k, v in self.st["positions"].items() if int(v)}


class LiveBroker:
    """The locked placeholder: every call refuses. The real Fyers broker is agents/live_broker.FyersLiveBroker, built
    by agents/runner.make_broker only when every LIVE gate passes."""

    mode = "LIVE"

    def place(self, *_a: Any, **_k: Any) -> Order:
        raise RuntimeError("LIVE is locked; PAPER only")

    def position(self, _symbol: str) -> int:
        raise RuntimeError("LIVE is locked; PAPER only")

    def positions(self) -> dict[str, int]:
        raise RuntimeError("LIVE is locked; PAPER only")


def reconcile(book_pos: Mapping[str, Any] | None, broker: Broker) -> str | None:
    """None when the supervisor's position and the broker's agree, else what differs (the broker is the truth)."""
    held = broker.positions()
    if book_pos is None:
        return None if not held else f"broker holds {held} but no position is managed"
    if book_pos.get("legs"):  # a two-leg structure: every open leg must match the broker's quantity
        want = {str(lg["symbol"]): int(lg.get("units") or 0) for lg in book_pos["legs"] if int(lg.get("units") or 0)}
        if held != want:
            return f"structure legs {want}, broker {held}"
        return None
    sym = str(book_pos.get("symbol"))
    units = int(book_pos.get("units") or 0)
    b = held.get(sym, 0)
    others = {k: v for k, v in held.items() if k != sym}
    if b != units:
        return f"{sym}: managed {units} units, broker {b}"
    if others:
        return f"broker also holds {others}"
    return None
