"""One-time history backfill and the IV archive (BUILD_PLAN 5.2; Options §2.3A, §2.6; Indicators §8.4).

Jobs, each guarded by ``backfill_runs`` (one COMPLETED run per job; re-running needs ``--force``):

* ``spot_1m``     NIFTY 50 index, 1-minute, ``IV_BACKFILL_YEARS`` back
* ``futures_1m``  each monthly NIFTY future over its near-month window (expired-contracts API),
                  plus the live contract — so every bar carries its own contract and lot size
* ``daily``       index, VIX and near-month futures daily candles
* ``rfr``         the futures-basis carry rate per day (RISK_FREE_RATE_METHOD)
* ``iv_atm``      daily ATM IV for ``IV_HISTORY_DAYS`` by Black-76 inversion of daily closes
* ``iv_strikes``  daily IV for ATM ±5 strikes for ``IV_SKEW_HISTORY_DAYS``

IV inversion honours the Options §2.6 caveats: option and underlying closes are matched at the
same timestamp (the daily close); only near-ATM strikes are used; a day whose option close did not
change while the underlying moved is discarded as stale; the rate used is recorded on every row.
The underlying reference is chosen per expiry exactly as §2.3A says.
Day count: ACT/365, close (15:30 IST) to expiry close — recorded.
Archive rows are never overwritten (ON CONFLICT DO NOTHING), so a re-run cannot rewrite history.
"""

from __future__ import annotations

import bisect
import datetime as dt
import logging
import math
import re
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from engine.core import implied_vol
from engine.plumbing.history import Candle, HistoryClient

__all__ = [
    "OPTION_RE",
    "AtmIv",
    "carry_rate",
    "iv_for_day",
    "nearest_after",
    "parse_option",
    "rfr_series",
    "round_to_strike",
    "underlying_ref",
    "year_frac",
]

log = logging.getLogger("galadriel.backfill")
UNDERLYING = "NSE:NIFTY50-INDEX"
VIX = "NSE:INDIAVIX-INDEX"
CLOSE = dt.time(15, 30)
DAY_COUNT = "ACT/365 close-to-close 15:30 IST"
CALC_VERSION = 1

# NSE:NIFTY + YY + (MON | month-code DD) + strike + CE/PE, e.g. NSE:NIFTY24FEB21900CE, NSE:NIFTY26D0825850PE
OPTION_RE = re.compile(r"^NSE:NIFTY(?P<code>\d{2}(?:[A-Z]{3}|[1-9OND]\d{2}))(?P<strike>\d+)(?P<kind>CE|PE)$")


def parse_option(ticker: str) -> tuple[float, str] | None:
    m = OPTION_RE.match(ticker)
    if not m:
        return None
    return float(m.group("strike")), m.group("kind")


def year_frac(d: dt.date, expiry: dt.date) -> float:
    """ACT/365 from ``d`` 15:30 to ``expiry`` 15:30."""
    return (expiry - d).days / 365.0


def nearest_after(xs: Sequence[dt.date], d: dt.date, strictly: bool) -> dt.date | None:
    i = bisect.bisect_right(xs, d) if strictly else bisect.bisect_left(xs, d)
    return xs[i] if i < len(xs) else None


def round_to_strike(price: float, interval: float) -> float:
    return round(price / interval) * interval


def carry_rate(fut_close: float, spot_close: float, t_years: float) -> float | None:
    """``ln(F/S) / T`` — the carry implied by the futures basis (r minus dividend yield)."""
    if fut_close <= 0 or spot_close <= 0 or t_years <= 0:
        return None
    return math.log(fut_close / spot_close) / t_years


@dataclass(frozen=True)
class RfrRow:
    trade_date: dt.date
    carry: float | None
    rate: float
    fut_symbol: str | None
    fut_close: float | None
    spot_close: float | None
    t_years: float | None


def rfr_series(
    days: Sequence[dt.date],
    spot: dict[dt.date, float],
    fut: dict[dt.date, tuple[str, float, dt.date]],
    window: int,
    min_days: int,
) -> list[RfrRow]:
    """Per day: that day's carry rate (excluded within ``min_days`` of expiry) and the trailing median
    of the last ``window`` valid carry rates. Days before the first valid carry rate have no rate."""
    out: list[RfrRow] = []
    valid: list[float] = []
    for d in days:
        s = spot.get(d)
        f = fut.get(d)
        carry = None
        t = None
        if s is not None and f is not None:
            t = year_frac(d, f[2])
            if (f[2] - d).days >= min_days:
                carry = carry_rate(f[1], s, t)
        if carry is not None:
            valid.append(carry)
        if valid:
            rate = statistics.median(valid[-window:])
            out.append(RfrRow(d, carry, rate, f[0] if f else None, f[1] if f else None, s, t))
    return out


def underlying_ref(
    d: dt.date,
    option_expiry: dt.date,
    spot_close: float,
    fut_close: float,
    fut_expiry: dt.date,
    spot_ref_days: int,
) -> tuple[float, str] | None:
    """Options §2.3A, per expiry: futures when the expiries coincide; spot within SPOT_REF_DAYS;
    otherwise the forward interpolated from the basis.

    Null on the near future's own expiry day when the option expires later: the basis has
    collapsed to settlement, so it says nothing about the later expiry's forward.
    """
    t_opt = (option_expiry - d).days
    if option_expiry == fut_expiry:
        return fut_close, "FUT"
    if t_opt <= spot_ref_days:
        return spot_close, "SPOT"
    t_fut = (fut_expiry - d).days
    if t_fut <= 0:
        return None
    basis = fut_close - spot_close
    return spot_close + basis * (t_opt / t_fut), "FORWARD_INTERP"


@dataclass(frozen=True)
class AtmIv:
    ce_iv: float | None
    pe_iv: float | None

    @property
    def atm_iv(self) -> float | None:
        vals = [v for v in (self.ce_iv, self.pe_iv) if v is not None]
        return sum(vals) / len(vals) if vals else None


def _stale(today: Candle | None, prev: Candle | None, und_today: float, und_prev: float | None) -> bool:
    """Option close unchanged while the underlying moved: a stale print, not a price (Options §2.6)."""
    if today is None:
        return True
    if prev is None or und_prev is None:
        return False
    return today.close == prev.close and und_today != und_prev


def iv_for_day(
    kind: str,
    opt_today: Candle | None,
    opt_prev: Candle | None,
    ref: float,
    ref_prev: float | None,
    strike: float,
    t_years: float,
    r: float,
) -> float | None:
    if t_years <= 0 or _stale(opt_today, opt_prev, ref, ref_prev):
        return None
    assert opt_today is not None
    return implied_vol("CE" if kind == "CE" else "PE", opt_today.close, ref, strike, t_years, r)


def by_date(candles: Iterable[Candle]) -> dict[dt.date, Candle]:
    return {c.trade_date: c for c in candles}


def fetch_daily(client: HistoryClient, symbol: str, start: dt.date, end: dt.date, expired: bool) -> list[Candle]:
    return client.candles(symbol, "D", start, end, "IV_BACKFILL", expired=expired)
