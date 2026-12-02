"""Naked (virgin) POCs (Indicators §5.7).

A prior session's POC that price has not traded back through. It is consumed the moment a print trades
at or through it (a touch is a trade through: the bucket price is no longer untested), and its
consumption date is recorded (test 12). Origins older than ``NAKED_POC_LOOKBACK`` sessions expire.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, field

__all__ = ["NakedPoc", "NakedPocs"]


@dataclass
class NakedPoc:
    origin_date: dt.date
    price: float
    status: str = "NAKED"  # NAKED | CONSUMED
    consumed_date: dt.date | None = None


@dataclass
class NakedPocs:
    lookback: int  # sessions
    max_published: int
    items: list[NakedPoc] = field(default_factory=list)
    _lo: float | None = None
    _hi: float | None = None

    def start_session(self, today: dt.date, session_dates: Sequence[dt.date]) -> None:
        """Expire origins outside the last ``lookback`` sessions (by the exchange calendar, not by days)."""
        keep = set(sorted(d for d in session_dates if d < today)[-self.lookback :])
        self.items = [x for x in self.items if x.origin_date in keep]
        self._lo = self._hi = None

    def on_price(self, price: float, today: dt.date) -> list[NakedPoc]:
        """Every print: consume any naked POC inside the range traded so far today. Returns the consumed."""
        lo = price if self._lo is None else min(self._lo, price)
        hi = price if self._hi is None else max(self._hi, price)
        self._lo, self._hi = lo, hi
        out = []
        for x in self.items:
            if x.status == "NAKED" and lo <= x.price <= hi:
                x.status, x.consumed_date = "CONSUMED", today
                out.append(x)
        return out

    def add(self, origin_date: dt.date, price: float) -> None:
        if not any(x.origin_date == origin_date for x in self.items):
            self.items.append(NakedPoc(origin_date, price))

    def published(self, price_now: float | None) -> list[dict[str, object]]:
        naked = [x for x in self.items if x.status == "NAKED"]
        if price_now is not None:
            naked.sort(key=lambda x: (abs(x.price - price_now), x.origin_date))
        else:
            naked.sort(key=lambda x: x.origin_date, reverse=True)
        return [
            {
                "price": x.price,
                "origin_date": x.origin_date.isoformat(),
                "distance_pts": None if price_now is None else x.price - price_now,
            }
            for x in naked[: self.max_published]
        ]
