"""One-time history backfill and the IV archive (BUILD_PLAN 5.2; Options §2.3A, §2.6; Indicators §8.4).

Jobs, each guarded by ``backfill_runs`` (one COMPLETED run per job; re-running needs ``--force``):

* ``spot_1m``     NIFTY 50 index, 1-minute, ``IV_BACKFILL_YEARS`` back
* ``futures_1m``  each monthly NIFTY future over its near-month window (expired-contracts API),
                  plus the live contract — so every bar carries its own contract and lot size
* ``daily``       index, VIX and near-month futures daily candles
* ``rfr``         the futures-basis carry rate per day (RISK_FREE_RATE_METHOD)
* ``iv``          daily ATM IV for ``IV_HISTORY_DAYS`` and ATM ±5 for ``IV_SKEW_HISTORY_DAYS``
                  (calc_version 2, below)

IV history honours the Options §2.6 caveats: CE and PE are read at the same 1-minute bar, the
forward comes from put-call parity at that bar, only near-ATM strikes are used, and the rate, the
snapshot time and the forward are recorded on every row. Time to expiry is in minutes to 15:30.
Archive rows are never overwritten (ON CONFLICT DO NOTHING), so a re-run cannot rewrite history.
"""

from __future__ import annotations

import bisect
import datetime as dt
import logging
import math
import re
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from engine.core import implied_vol
from engine.plumbing.history import Candle

__all__ = [
    "OPTION_RE",
    "ParityIv",
    "carry_rate",
    "expiry_for",
    "minutes_to_expiry",
    "nearest_after",
    "parity_forward",
    "parity_iv",
    "parse_option",
    "rfr_series",
    "round_to_strike",
    "snapshot_ts",
    "underlying_ref",
    "year_frac",
]

log = logging.getLogger("galadriel.backfill")
UNDERLYING = "NSE:NIFTY50-INDEX"
VIX = "NSE:INDIAVIX-INDEX"
CLOSE = dt.time(15, 30)
DAY_COUNT = "ACT/365 close-to-close 15:30 IST"
CALC_VERSION = 1
IV_CALC_VERSION = 2  # parity forward, synchronized 1-minute snapshot, minute-precision T
MINUTES_PER_YEAR = 525_600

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


# -- IV calc_version 2: synchronized snapshot + put-call-parity forward (Options §2.6) ----------------------
#
# Version 1 inverted each contract's DAILY close against the futures basis. Those closes are not
# synchronized (option last trades land at different times; the future trades to 15:40, options to
# 15:30), and one day before expiry a few rupees of mismatch became CE 10% / PE 30% at one strike.
# Version 2 follows the India VIX / CBOE method:
#   * CE and PE of every candidate strike are read at the SAME 1-minute bar (IV_SNAPSHOT_TIME, or the
#     latest bar both traded within IV_SNAPSHOT_MAX_LAG_MIN before it);
#   * the forward is implied by put-call parity at the strike where |C − P| is smallest:
#     F = K0 + e^(rT)·(C − P), so no futures or spot close enters the IV at all;
#   * T is measured in minutes to the 15:30 expiry close over 525,600 minutes a year.


def expiry_for(expiries: Sequence[dt.date], d: dt.date, min_dte: int) -> dt.date | None:
    """The nearest expiry the Options desk could trade on ``d``: ``DTE >= MIN_DTE`` (Options §6.7)."""
    for e in expiries:
        if (e - d).days >= min_dte:
            return e
    return None


def minutes_to_expiry(at: dt.datetime, expiry: dt.date) -> float:
    """Minutes from ``at`` to the 15:30 IST close of the expiry day, as a year fraction."""
    end = dt.datetime.combine(expiry, CLOSE, at.tzinfo)
    return (end - at).total_seconds() / 60.0 / MINUTES_PER_YEAR


def snapshot_ts(ce: dict[int, Candle], pe: dict[int, Candle], target: int, max_lag_sec: int) -> int | None:
    """The latest bar open ``<= target`` at which BOTH legs traded, no older than ``max_lag_sec``."""
    common = sorted(set(ce) & set(pe))
    i = bisect.bisect_right(common, target)
    if i == 0:
        return None
    ts = common[i - 1]
    return ts if target - ts <= max_lag_sec else None


def parity_forward(k: float, call: float, put: float, r: float, t: float) -> float:
    """``F = K + e^(rT)·(C − P)`` — put-call parity on forward-style European options."""
    return k + math.exp(r * t) * (call - put)


@dataclass(frozen=True)
class ParityIv:
    k0: float
    forward: float
    atm_strike: float
    ce_iv: float | None
    pe_iv: float | None
    t_years: float

    @property
    def atm_iv(self) -> float | None:
        vals = [v for v in (self.ce_iv, self.pe_iv) if v is not None]
        return sum(vals) / len(vals) if vals else None


def parity_iv(quotes: dict[float, tuple[float, float]], r: float, t: float) -> ParityIv | None:
    """K0 = argmin |C − P|; F from parity at K0; ATM = the strike nearest F; IV of both legs at F."""
    if t <= 0 or not quotes:
        return None
    k0 = min(quotes, key=lambda k: (abs(quotes[k][0] - quotes[k][1]), k))
    c0, p0 = quotes[k0]
    f = parity_forward(k0, c0, p0, r, t)
    if f <= 0:
        return None
    atm = min(quotes, key=lambda k: (abs(k - f), k))
    c, p = quotes[atm]
    return ParityIv(k0, f, atm, implied_vol("CE", c, f, atm, t, r), implied_vol("PE", p, f, atm, t, r), t)
