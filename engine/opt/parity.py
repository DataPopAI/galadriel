"""Put-call-parity forward and the parity ATM IV (Options §2.6 calc_version 2, §5.1).

One definition for the history backfill and the live desk, so the live ``IV_atm`` is measured exactly
like the 756-day series IVP compares it against: one synchronized snapshot, ``K0 = argmin |C − P|``,
``F = K0 + e^(rT)·(C − P)``, ``T`` in minutes to the 15:30 expiry close over 525,600 (India VIX).
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

from engine.core import implied_vol

__all__ = ["CLOSE", "MINUTES_PER_YEAR", "ParityIv", "minutes_to_expiry", "parity_forward", "parity_iv"]

CLOSE = dt.time(15, 30)  # expiry close: the option's own settlement time, not the futures' 15:40
MINUTES_PER_YEAR = 525_600


def minutes_to_expiry(at: dt.datetime, expiry: dt.date) -> float:
    """Minutes from ``at`` to the 15:30 IST close of the expiry day, as a year fraction."""
    end = dt.datetime.combine(expiry, CLOSE, at.tzinfo)
    return (end - at).total_seconds() / 60.0 / MINUTES_PER_YEAR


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
