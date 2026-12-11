"""Exchange 1-minute candles for the future, polled inside the recorder (owner report 2026-12-03).

The live footprint builds its bars from prints derived off the data socket, which Fyers conflates: a
push carries the last trade only, so trades between pushes never reach us. On 2026-12-02 the derived
bars matched Fyers' own candles at the median but differed in 131 of 385 opens, 71 highs and 72 lows
(up to 24 pts) — the extremes and the first trade of a minute fall between pushes. Fyers' candles come
from every exchange trade, so they are the authority for OHLCV; the prints stay the authority for
everything the candles cannot carry (aggressor side, delta, footprint cells, CVD).

One ``history`` request (resolution 1, today) a few seconds after every minute closes, plus one at
start — which also recovers the minutes before the daily sign-in. ``Priority.HISTORY`` on the shared DATA
budget: a refused slot is skipped (the next minute's request carries the whole day again). Each response
is recorded verbatim in the ``candles`` stream.
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from engine.plumbing.budget import AUTH_ERROR_CODES, RATE_LIMIT_CODES, ApiBudget, Category, Priority

__all__ = ["CandlePoller", "day_candles", "exchange_candles", "exchange_oi"]

NS = 1_000_000_000

Ohlcv = tuple[float, float, float, float, float]


def exchange_oi(objs: Iterable[Any]) -> dict[int, float]:
    """bar_ts (ns) → open interest from recorded ``candles`` responses that carry it (oi_flag, 7th column)."""
    out: dict[int, float] = {}
    for obj in objs:
        resp = obj.get("resp") if isinstance(obj, Mapping) else None
        if not isinstance(resp, Mapping) or resp.get("s") != "ok":
            continue
        for c in resp.get("candles") or []:
            if isinstance(c, (list, tuple)) and len(c) > 6 and c[6] is not None:
                try:
                    out[int(c[0]) * NS] = float(c[6])
                except (TypeError, ValueError):
                    continue
    return out


def exchange_candles(objs: Iterable[Any]) -> dict[int, Ohlcv]:
    """bar_ts (ns, minute start) → (o, h, l, c, v) from recorded ``candles`` responses; later wins."""
    out: dict[int, Ohlcv] = {}
    for obj in objs:
        resp = obj.get("resp") if isinstance(obj, Mapping) else None
        if not isinstance(resp, Mapping) or resp.get("s") != "ok":
            continue
        for c in resp.get("candles") or []:
            try:
                ts, o, h, lo, cl, v = (c[0], c[1], c[2], c[3], c[4], c[5])
                out[int(ts) * NS] = (float(o), float(h), float(lo), float(cl), float(v or 0))
            except (TypeError, ValueError, IndexError):
                continue
    return out


@dataclass
class CandlePoller:
    fetch: Callable[[dt.date], Mapping[str, Any]]  # day -> raw history response
    record: Callable[[int, Mapping[str, Any]], None]
    budget: ApiBudget
    on_rate_limit: Callable[[], str]
    stats: dict[str, int] = field(default_factory=lambda: {"sent": 0, "skipped_budget": 0, "errors": 0})
    stopped: str | None = None

    def step(self, today: dt.date, now_mono: float) -> None:
        if self.stopped:
            return
        if not self.budget.try_acquire(Category.DATA, Priority.HISTORY, now_mono):
            self.stats["skipped_budget"] += 1
            return
        resp = self.fetch(today)
        self.stats["sent"] += 1
        self.record(time.time_ns(), {"resolution": "1", "resp": resp})
        code = resp.get("code") if isinstance(resp, Mapping) else None
        if code in RATE_LIMIT_CODES:
            self.stats["errors"] += 1
            self.on_rate_limit()
        elif code in AUTH_ERROR_CODES:
            self.stopped = f"auth error {code}: sign in again"
        elif not isinstance(resp, Mapping) or resp.get("s") != "ok":
            self.stats["errors"] += 1


def day_candles(app_id: str, access_token: str, symbol: str, day: dt.date, log_path: str) -> Mapping[str, Any]:
    """One raw 1-minute history response for ``symbol`` on ``day`` (diagnostic / repair tools; the SDK
    stays inside engine/plumbing per GAL003)."""
    from fyers_apiv3 import fyersModel  # noqa: PLC0415

    m = fyersModel.FyersModel(client_id=app_id, token=access_token, is_async=False, log_path=log_path)
    resp: Mapping[str, Any] = m.history({"symbol": symbol, "resolution": "1", "date_format": "1",
                                         "range_from": day.isoformat(), "range_to": day.isoformat()})  # fmt: skip
    return resp
