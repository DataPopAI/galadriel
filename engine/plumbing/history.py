"""Historical Data Desk client (BUILD_PLAN 5.1; Indicators §7.3, §7.5, §8.6, §8.9).

The one owner of every Fyers history request: pagination to the per-request caps, the shared
API budget at HISTORY priority, -429 backoff through the rate-limit guard, and a log line for every
call (``history_request_log``). Other desks ask this desk; none calls the history API directly.

Response formats were read from the live API on 2026-12-02:

* ``history``: ``{"s": "ok", "candles": [[epoch_s, o, h, l, c, v(, oi)], …]}``
* ``expiry_dates`` (underlying ``NSE:NIFTY50-INDEX``): ``data.expiry_dates.{futures, options}``
* ``history_underlying_symbols``: ``data.contracts.{futures, options}``
* ``fno_historical_data``: ``{"s": "ok", "columns": [...], "candles": [...]}`` — at daily resolution
  ``greeks=1`` returns no greek columns (V10 is not confirmed at that resolution).
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from fyers_apiv3 import fyersModel

from engine.plumbing.budget import AUTH_ERROR_CODES, RATE_LIMIT_CODES, ApiBudget, Category, Priority, RateLimitGuard
from engine.plumbing.clock import IST

__all__ = ["Candle", "HistoryClient", "HistoryError", "pages", "parse_candles"]

log = logging.getLogger("galadriel.history")


class HistoryError(RuntimeError):
    pass


@dataclass(frozen=True)
class Candle:
    ts: int  # epoch seconds (bar open; daily bars carry midnight UTC of the trade date)
    open: float
    high: float
    low: float
    close: float
    volume: int | None
    oi: int | None

    @property
    def ist(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self.ts, tz=IST)

    @property
    def trade_date(self) -> dt.date:
        """The exchange date. Daily bars are stamped at 00:00 UTC of the trade date."""
        return dt.datetime.fromtimestamp(self.ts, tz=dt.UTC).date() if self.ts % 86400 == 0 else self.ist.date()


def parse_candles(resp: Any) -> list[Candle]:
    """Candles from a history response. ``s: no_data`` is a valid empty result (Fyers expired-F&O docs: "treat this
    as an empty result, not a failure"); optional columns are read by NAME from ``columns`` when present."""
    if isinstance(resp, dict) and resp.get("s") == "no_data":
        return []
    if not isinstance(resp, dict) or resp.get("s") != "ok":
        msg = resp.get("message") if isinstance(resp, dict) else resp
        raise HistoryError(f"history refused: {msg}")
    rows = resp.get("candles") or []
    cols = list(resp.get("columns") or [])
    i_oi = cols.index("open_interest") if "open_interest" in cols else (6 if not cols else None)
    out = []
    for r in rows:
        vol = int(r[5]) if len(r) > 5 and r[5] is not None else None
        oi = int(r[i_oi]) if i_oi is not None and len(r) > i_oi and r[i_oi] is not None else None
        o, h, lo, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
        # a vendor bar whose high / low does not contain its open and close (seen in old daily history,
        # 2026-12-07 8-year backfill: candles_daily_check violation) is widened to contain them, never dropped
        h, lo = max(o, h, lo, c), min(o, h, lo, c)
        out.append(Candle(int(r[0]), o, h, lo, c, vol, oi))
    return out


GREEK_COLUMNS = {"implied_volatility": "iv", "iv": "iv", "delta": "delta", "gamma": "gamma", "theta": "theta",
                 "vega": "vega"}  # fmt: skip


def parse_expired_rows(resp: Any) -> list[dict[str, Any]]:
    """Expired-F&O rows as dicts by column name (Fyers: only the first six columns are fixed). Greek values may
    be null for a candle and stay null — never carried forward or zeroed. ``no_data`` → []."""
    if isinstance(resp, dict) and resp.get("s") == "no_data":
        return []
    if not isinstance(resp, dict) or resp.get("s") != "ok":
        msg = resp.get("message") if isinstance(resp, dict) else resp
        raise HistoryError(f"expired history refused: {msg} {resp.get('data') if isinstance(resp, dict) else ''}")
    cols = list(resp.get("columns") or ["timestamp", "open", "high", "low", "close", "volume"])
    out = []
    for r in resp.get("candles") or []:
        row: dict[str, Any] = {GREEK_COLUMNS.get(c, c): (r[i] if i < len(r) else None) for i, c in enumerate(cols)}
        o, h, lo, c = (float(row[k]) for k in ("open", "high", "low", "close"))
        row.update(ts=int(row.pop("timestamp")), open=o, high=max(o, h, lo, c), low=min(o, h, lo, c), close=c)
        out.append(row)
    return out


def pages(start: dt.date, end: dt.date, max_days: int) -> Iterator[tuple[dt.date, dt.date]]:
    """Inclusive date ranges no longer than ``max_days`` days, covering ``start..end``."""
    if end < start:
        return
    cur = start
    while cur <= end:
        stop = min(cur + dt.timedelta(days=max_days - 1), end)
        yield cur, stop
        cur = stop + dt.timedelta(days=1)


LogHook = Callable[[dict[str, Any]], None]


class HistoryClient:
    def __init__(
        self,
        model: fyersModel.FyersModel,
        budget: ApiBudget,
        guard: RateLimitGuard,
        max_days: dict[str, int],
        on_request: LogHook | None = None,
        sleep: Callable[[float], None] = time.sleep,
        stop_check: Callable[[], str | None] | None = None,
    ) -> None:
        self.m = model
        self.budget = budget
        self.guard = guard
        self.max_days = max_days
        self.on_request = on_request
        self.sleep = sleep
        self.stop_check = stop_check  # returns a reason to stop before the next request, e.g. the market window
        self.requests = 0

    # -- budgeted call ---------------------------------------------------------------------------

    def _stop(self) -> None:
        reason = self.stop_check() if self.stop_check else None
        if reason:
            raise HistoryError(f"history stopped: {reason}")

    def _call(self, fn: Callable[[dict[str, Any]], Any], params: dict[str, Any], purpose: str) -> Any:
        self._stop()
        self.budget.mark_waiting(Category.DATA, Priority.HISTORY, +1)
        try:
            while not self.budget.try_acquire(Category.DATA, Priority.HISTORY, time.monotonic()):
                self._stop()  # a budget wait must never run into the session
                self.sleep(max(self.budget.wait_hint(Category.DATA, Priority.HISTORY, time.monotonic()), 0.05))
        finally:
            self.budget.mark_waiting(Category.DATA, Priority.HISTORY, -1)
        for attempt in range(5):
            resp = fn(params)
            self.requests += 1
            code = resp.get("code") if isinstance(resp, dict) else None
            if self.on_request is not None:
                self.on_request(
                    {
                        "params": params,
                        "purpose": purpose,
                        "code": code,
                        "rows": len(resp.get("candles") or []) if isinstance(resp, dict) else None,
                    }
                )
            if code in AUTH_ERROR_CODES:
                raise HistoryError(f"history: Fyers token rejected (code {code}); sign in again")
            if code in RATE_LIMIT_CODES:
                state = self.guard.on_http_429()
                log.error("history 429 (%s) — backing off", state)
                if state == "RATE_LIMIT_HALT":
                    raise HistoryError("rate limit halted: history stops for today")
                self.sleep(min(60.0, 5.0 * (2**attempt)))
                continue
            return resp
        raise HistoryError("history: too many 429s")

    # -- endpoints -------------------------------------------------------------------------------

    def candles(
        self,
        symbol: str,
        resolution: str,
        start: dt.date,
        end: dt.date,
        purpose: str,
        *,
        oi: bool = False,
        expired: bool = False,
    ) -> list[Candle]:
        cap = self.max_days["daily" if resolution in ("D", "1D") else "minute"]
        out: list[Candle] = []
        for a, b in pages(start, end, cap):
            params: dict[str, Any] = {
                "symbol": symbol,
                "resolution": resolution,
                "date_format": "1",
                "range_from": a.isoformat(),
                "range_to": b.isoformat(),
            }
            if expired:
                params["date_format"] = 1
                if oi:
                    params["include_oi"] = 1  # expired F&O API flag (the live API calls it oi_flag)
                resp = self._call(self.m.fno_historical_data, params, purpose)
            else:
                if oi:
                    params["oi_flag"] = "1"
                resp = self._call(self.m.history, params, purpose)
            try:
                out += parse_candles(resp)
            except HistoryError as exc:
                if "no data" in str(exc).lower():
                    continue
                raise
        seen: set[int] = set()
        uniq = []
        for c in sorted(out, key=lambda c: c.ts):
            if c.ts not in seen:
                seen.add(c.ts)
                uniq.append(c)
        return uniq

    def expired_rows(
        self,
        symbol: str,
        resolution: str,
        start: dt.date,
        end: dt.date,
        purpose: str,
        *,
        oi: bool = True,
        greeks: bool = False,
    ) -> list[dict[str, Any]]:
        """Expired F&O candles with OI and, for CE / PE, Greeks (iv in percent, delta, gamma, theta, vega) —
        Fyers ``/data/history/fno/expired/historical-data``: 100 days a request for minute resolutions, 30 for
        seconds (``5S``); data from 10 Oct 2018 on NSE. ``include_greeks`` is refused for futures."""
        if greeks and not (symbol.endswith("CE") or symbol.endswith("PE")):
            raise HistoryError(f"{symbol}: Greeks exist only for CE / PE contracts")
        cap = 30 if resolution.upper().endswith("S") else self.max_days["minute"]
        out: dict[int, dict[str, Any]] = {}
        for a, b in pages(start, end, cap):
            params: dict[str, Any] = {"symbol": symbol, "resolution": resolution, "date_format": 1,
                                      "range_from": a.isoformat(), "range_to": b.isoformat(),
                                      "include_oi": 1 if oi else 0, "include_greeks": 1 if greeks else 0}  # fmt: skip
            for row in parse_expired_rows(self._call(self.m.fno_historical_data, params, purpose)):
                out[int(row["ts"])] = row
        return [out[k] for k in sorted(out)]

    def expiry_dates(self, underlying: str, start: dt.date, end: dt.date) -> tuple[list[dt.date], list[dt.date]]:
        """(futures expiries, option expiries) in ``start..end`` — read from Fyers, never assumed."""
        fut: set[dt.date] = set()
        opt: set[dt.date] = set()
        for a, b in pages(start, end, 366):
            resp = self._call(
                self.m.expiry_dates,
                {"symbol": underlying, "range_from": a.isoformat(), "range_to": b.isoformat(), "date_format": 1},
                "EXPIRY_DATES",
            )
            if not isinstance(resp, dict) or resp.get("s") != "ok":
                raise HistoryError(f"expiry_dates: {resp}")
            ed = (resp.get("data") or {}).get("expiry_dates") or {}
            fut |= {dt.date.fromisoformat(d) for d in ed.get("futures") or []}
            opt |= {dt.date.fromisoformat(d) for d in ed.get("options") or []}
        return sorted(fut), sorted(opt)

    def expired_contracts(self, underlying: str, expiry: dt.date) -> tuple[list[str], list[str]]:
        """(futures, options) symbol strings for one past expiry — read, never constructed (Options V10)."""
        resp = self._call(
            self.m.history_underlying_symbols,
            {"symbol": underlying, "expiry_date": expiry.isoformat()},
            "EXPIRED_CONTRACTS",
        )
        if not isinstance(resp, dict) or resp.get("s") != "ok":
            raise HistoryError(f"underlying_symbols {expiry}: {resp}")
        c = (resp.get("data") or {}).get("contracts") or {}
        return list(c.get("futures") or []), list(c.get("options") or [])
