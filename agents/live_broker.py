"""The LIVE broker: Fyers API v3 orders behind locks (built 2026-12-12 for live candidacy; NOT enabled).

Same interface as ``PaperBroker`` (agents/broker.py): ``place`` one order with one idempotency key and read back
the broker's real status, ``position`` / ``positions`` for reconciliation. Nothing here runs unless EVERY gate in
``live_blockers`` passes; the runner then still needs the owner's explicit, dated authorisation file. In this build
the gates do not pass (LIVE_TRADING_ENABLED is refused by the dashboard, no authorisation file exists), so the
runner keeps the PaperBroker.

Order mechanics (Fyers API v3, docs "Orders" / "Get Orders" / "Positions"):
* entries and exits are LIMIT orders (type 1) with validity IOC at the live ask (BUY) / bid (SELL), product
  INTRADAY, price rounded to the 0.05 tick away from the market: no resting order is ever left behind;
* idempotency: the key becomes ``orderTag`` (alphanumeric, ≤ 20 chars, a hash of the key). Before sending, the
  order book is searched for that tag (read-before-send): a hit returns the existing order as ``duplicate``;
* a 5xx, a timeout, an exception or an unrecognised response after the write is UNKNOWN — never re-sent; the
  order book is searched by tag and the order is reported as found (or SUBMITTED / UNCONFIRMED for the
  supervisor's reconciliation to settle);
* status mapping: 2 Traded (filledQty = qty → FILLED, else PARTIALLY_FILLED), 1 Cancelled / 7 Expired (an IOC's
  unfilled rest; filledQty > 0 → PARTIALLY_FILLED, else CANCELLED), 5 Rejected → REJECTED, 4 Transit / 6 Pending →
  polled until terminal or the poll budget ends (then SUBMITTED, reason UNCONFIRMED);
* a SELL larger than the broker's net position is refused (never a naked short option);
* kill switch: the file ``KILL_FILE`` (or env GALADRIEL_LIVE_KILL=1) refuses every new BUY; SELLs (exits) still go.
* the owner's authorisation file caps lots per order (``max_lots``).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import math
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any, Protocol

from agents.broker import Order, QuoteLike

__all__ = [
    "AUTH_FILE",
    "KILL_FILE",
    "FyersLiveBroker",
    "live_blockers",
    "order_tag",
    "paper_progress",
    "read_authorization",
]

log = logging.getLogger("galadriel.agents.live_broker")

AUTH_FILE = Path("/etc/galadriel/live_authorization.json")  # written by the owner only (root, 0600)
KILL_FILE = Path("/etc/galadriel/LIVE_KILL")
PAPER_TRIAL_SESSIONS = 22
TICK = 0.05
POLL_SEC, POLL_STEP_SEC = 5.0, 0.5
STATUS = {1: "CANCELLED", 2: "TRADED", 4: "TRANSIT", 5: "REJECTED", 6: "PENDING", 7: "EXPIRED"}


class FyersClient(Protocol):
    """The subset of ``fyers_apiv3.fyersModel.FyersModel`` the broker uses."""

    def place_order(self, data: dict[str, Any]) -> dict[str, Any]: ...
    def orderbook(self, data: dict[str, Any] | None = None) -> dict[str, Any]: ...
    def positions(self) -> dict[str, Any]: ...
    def funds(self) -> dict[str, Any]: ...


def order_tag(key: str) -> str:
    """The idempotency key as a Fyers orderTag: alphanumeric, 20 chars, deterministic."""
    return "G" + hashlib.sha256(key.encode()).hexdigest()[:19]


def read_authorization(path: Path = AUTH_FILE) -> dict[str, Any] | None:
    """The owner's LIVE authorisation: {"authorized": true, "by": "<name>", "date": "YYYY-MM-DD", "max_lots": n}.
    None when absent, unreadable or malformed."""
    try:
        a = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(a, dict) or a.get("authorized") is not True or not a.get("by") or not a.get("date"):
        return None
    try:
        dt.date.fromisoformat(str(a["date"]))
        int(a.get("max_lots") or 0)
    except (TypeError, ValueError):
        return None
    return a


def live_blockers(
    cfg: Any, today: dt.date, paper_sessions: int, auth_path: Path = AUTH_FILE, env: Mapping[str, str] | None = None
) -> list[str]:
    """Every reason LIVE may not run. Empty only when ALL hold: LIVE_TRADING_ENABLED true, FYERS_APP_PROFILE PROD,
    the 1-month PAPER trial done, and the owner's dated authorisation file present (dated today or earlier, with a
    positive lot cap). The order path itself is built (this module)."""
    e = os.environ if env is None else env
    out: list[str] = []
    if paper_sessions < PAPER_TRIAL_SESSIONS:
        out.append(f"1-month PAPER trial: {paper_sessions} of {PAPER_TRIAL_SESSIONS} sessions done")
    if not bool(cfg.exe.LIVE_TRADING_ENABLED):
        out.append("LIVE_TRADING_ENABLED is false")
    if str(e.get("FYERS_APP_PROFILE", "")).upper() != "PROD":
        out.append("FYERS_APP_PROFILE is not PROD")
    a = read_authorization(auth_path)
    if a is None:
        out.append(f"no owner LIVE authorisation ({auth_path})")
    elif dt.date.fromisoformat(str(a["date"])) > today or int(a.get("max_lots") or 0) <= 0:
        out.append("owner LIVE authorisation not yet valid (future date or no lot cap)")
    return out


def paper_progress(journal: Path) -> tuple[int, int]:
    """(PAPER sessions run, closed PAPER trades) from the agents' journal: a session = a day with a decision or a
    fill. Shared by the dashboard's PAPER / LIVE switch and the runner's broker selection."""
    days: set[str] = set()
    trades = 0
    try:
        with journal.open() as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("event") in {"DECISION", "FILL_BUY", "FILL_SELL"} and row.get("ts"):
                    days.add(str(row["ts"])[:10])
                trades += row.get("event") == "FILL_SELL"
    except OSError:
        pass
    return len(days), trades


def _tick(px: float, up: bool) -> float:
    n = px / TICK
    return round((math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)) * TICK, 2)


class FyersLiveBroker:
    mode = "LIVE"

    def __init__(  # noqa: PLR0917
        self,
        client: FyersClient,
        ledger: Path,
        quote_max_age_sec: float = 10.0,
        max_lots: int = 1,
        kill_file: Path = KILL_FILE,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.c, self.ledger, self.max_age, self.max_lots = client, ledger, quote_max_age_sec, max_lots
        self.kill_file, self.sleep = kill_file, sleep
        self.seq = 0

    # -- reads ------------------------------------------------------------------------------------
    def _orders(self) -> list[dict[str, Any]]:
        r = self.c.orderbook()
        if not isinstance(r, dict) or r.get("s") != "ok":
            raise RuntimeError(f"orderbook unreadable: {str(r)[:200]}")
        return list(r.get("orderBook") or [])

    def _by_tag(self, tag: str) -> dict[str, Any] | None:
        for o in self._orders():
            if str(o.get("orderTag", "")).split(":", 1)[-1] == tag:
                return o
        return None

    def _by_id(self, oid: str) -> dict[str, Any] | None:
        return next((o for o in self._orders() if str(o.get("id")) == oid), None)

    def positions(self) -> dict[str, int]:
        r = self.c.positions()
        if not isinstance(r, dict) or r.get("s") != "ok":
            raise RuntimeError(f"positions unreadable: {str(r)[:200]}")
        out: dict[str, int] = {}
        for p in r.get("netPositions") or []:
            q = int(p.get("netQty") or 0)
            if q and str(p.get("productType", "INTRADAY")) == "INTRADAY":
                out[str(p["symbol"])] = out.get(str(p["symbol"]), 0) + q
        return out

    def available_cash(self) -> float | None:
        """The broker's 'Available Balance' (Fyers funds API, fund_limit[] by title); None when unreadable. Risk
        sizes LIVE trades on min(this, the configured capital) — never on a typed figure above the real balance."""
        try:
            r = self.c.funds()
            for row in r.get("fund_limit") or []:
                if str(row.get("title", "")).strip().lower() == "available balance":
                    return float(row.get("equityAmount"))
        except Exception:
            log.exception("funds unreadable")
        return None

    def position(self, symbol: str) -> int:
        return self.positions().get(symbol, 0)

    def roll(self, now: dt.datetime) -> None:
        """Day roll (PaperBroker parity): the broker's own books roll on their own; nothing to do here."""

    def killed(self) -> bool:
        return self.kill_file.exists() or os.environ.get("GALADRIEL_LIVE_KILL") == "1"

    # -- the order --------------------------------------------------------------------------------
    def place(  # noqa: PLR0917
        self, key: str, symbol: str, side: str, qty: int, lot: int, q: QuoteLike | None, now: dt.datetime
    ) -> Order:
        tag = order_tag(key)
        self.seq += 1
        o = Order(f"L{now:%Y%m%d}-{self.seq:05d}", key, symbol, side, int(qty), ts=now.isoformat(timespec="seconds"))
        o.extra["orderTag"] = tag
        try:
            old = self._by_tag(tag)
        except RuntimeError as e:  # cannot verify idempotency: never send blind
            return self._done(o, "REJECTED", f"READ_BEFORE_SEND_FAILED: {e}")
        if old is not None:
            self._fill_from(o, old)
            o.duplicate = True
            return self._done(o, o.status, o.reason)
        px = None if q is None else (q.ask if side == "BUY" else q.bid)
        if qty <= 0 or side not in ("BUY", "SELL") or qty % max(lot, 1):
            return self._done(o, "REJECTED", "BAD_ORDER")
        if side == "BUY" and self.killed():
            return self._done(o, "REJECTED", "KILL_SWITCH")
        if side == "BUY" and qty // max(lot, 1) > self.max_lots:
            return self._done(o, "REJECTED", f"ABOVE_OWNER_LOT_CAP ({self.max_lots})")
        if q is None or px is None or px <= 0:
            return self._done(o, "REJECTED", "NO_QUOTE")
        if q.age_sec is None or q.age_sec > self.max_age:
            return self._done(o, "REJECTED", "STALE_QUOTE")
        if side == "SELL":
            try:
                held = self.position(symbol)
            except RuntimeError as e:
                return self._done(o, "REJECTED", f"POSITION_UNREADABLE: {e}")
            if qty > held:
                return self._done(o, "REJECTED", "SELL_MORE_THAN_HELD")
        data = {"symbol": symbol, "qty": int(qty), "type": 1, "side": 1 if side == "BUY" else -1,
                "productType": "INTRADAY", "limitPrice": _tick(float(px), up=side == "BUY"), "stopPrice": 0,
                "validity": "IOC", "disclosedQty": 0, "offlineOrder": False, "orderTag": tag}  # fmt: skip
        try:
            resp = self.c.place_order(data)
        except Exception as e:  # timeout / transport: UNKNOWN — never re-sent
            resp = {"s": "unknown", "message": repr(e)[:200]}
        if isinstance(resp, dict) and resp.get("s") == "ok" and resp.get("id"):
            o.extra["broker_id"] = str(resp["id"])
        elif isinstance(resp, dict) and resp.get("s") == "error" and int(resp.get("code") or 0) < 0:
            return self._done(o, "REJECTED", f"BROKER: {str(resp.get('message'))[:160]}")
        # accepted or UNKNOWN: the order book decides (polled; IOC orders settle within a second)
        waited = 0.0
        found: dict[str, Any] | None = None
        while waited <= POLL_SEC:
            try:
                bid = o.extra.get("broker_id")
                found = self._by_id(bid) if bid else self._by_tag(tag)
            except RuntimeError:
                found = None
            if found is not None and int(found.get("status") or 0) in (1, 2, 5, 7):
                break
            self.sleep(POLL_STEP_SEC)
            waited += POLL_STEP_SEC
        if found is None:
            return self._done(o, "SUBMITTED", "UNCONFIRMED: not in the order book yet — reconciliation settles it")
        self._fill_from(o, found)
        return self._done(o, o.status, o.reason)

    def _fill_from(self, o: Order, b: Mapping[str, Any]) -> None:
        st = int(b.get("status") or 0)
        filled = int(b.get("filledQty") or 0)
        o.extra["broker_id"] = str(b.get("id") or o.extra.get("broker_id") or "")
        o.filled = filled
        o.avg_price = float(b["tradedPrice"]) if filled and b.get("tradedPrice") is not None else None
        if st == 2:
            o.status = "FILLED" if filled >= o.qty else "PARTIALLY_FILLED"
        elif st in (1, 7):
            o.status = "PARTIALLY_FILLED" if filled > 0 else "CANCELLED"
            o.reason = "IOC: unfilled rest cancelled" if filled > 0 else f"IOC not filled ({STATUS[st]})"
        elif st == 5:
            o.status, o.reason = "REJECTED", f"BROKER: {str(b.get('message'))[:160]}"
        else:
            o.status, o.reason = "SUBMITTED", f"UNCONFIRMED: broker status {STATUS.get(st, st)}"

    def _done(self, o: Order, status: str, reason: str | None) -> Order:
        o.status, o.reason = status, reason
        try:
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger.open("a") as f:
                f.write(json.dumps(asdict(o), default=str) + "\n")
        except OSError:
            log.exception("live order ledger write failed")
        log.info("LIVE order %s %s %s x%s → %s %s", o.key, o.side, o.symbol, o.qty, o.status, o.reason or "")
        return o
