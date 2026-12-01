"""Symbol master (Execution §6.2B.1.1 step 3; Options §2.5 V1, V2, V6).

Lot size, tick size, expiries and symbol strings are read from the Fyers symbol master — never
hardcoded, never guessed. The CSVs at public.fyers.in have no header; the column layout below was
read from the live files on 2026-12-02.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from collections.abc import Iterable
from dataclasses import dataclass

from engine.plumbing.clock import IST

__all__ = ["CM_URL", "FO_URL", "Instrument", "SymbolError", "SymbolMaster", "parse_master"]

FO_URL = "https://public.fyers.in/sym_details/NSE_FO.csv"
CM_URL = "https://public.fyers.in/sym_details/NSE_CM.csv"

# Column positions in the Fyers symbol-master CSV.
C_FYTOKEN, C_DESC, C_INST_TYPE, C_LOT, C_TICK, C_SESSION, C_EXPIRY, C_TICKER = 0, 1, 2, 3, 4, 6, 8, 9
C_UNDERLYING, C_STRIKE, C_OPT_TYPE = 13, 15, 16


class SymbolError(LookupError):
    """A required instrument is not in the master. START step 3 fails; nothing is guessed."""


@dataclass(frozen=True)
class Instrument:
    ticker: str  # 'NSE:NIFTY26DECFUT'
    description: str
    underlying: str
    kind: str  # FUT | CE | PE | INDEX | EQ
    lot_size: int
    tick_size: float
    expiry: dt.date | None
    strike: float | None
    trading_session: str


def _kind(row: list[str]) -> str:
    opt = row[C_OPT_TYPE].strip()
    if opt in ("CE", "PE"):
        return opt
    if row[C_TICKER].endswith("FUT"):
        return "FUT"
    if row[C_TICKER].endswith("-INDEX"):
        return "INDEX"
    return "EQ"


def parse_master(text: str) -> list[Instrument]:
    out: list[Instrument] = []
    for row in csv.reader(io.StringIO(text)):
        if len(row) <= C_OPT_TYPE or not row[C_TICKER].startswith("NSE:"):
            continue
        exp = row[C_EXPIRY].strip()
        strike = float(row[C_STRIKE]) if row[C_STRIKE] not in ("", "-1.0", "-1") else None
        out.append(
            Instrument(
                ticker=row[C_TICKER].strip(),
                description=row[C_DESC].strip(),
                underlying=row[C_UNDERLYING].strip(),
                kind=_kind(row),
                lot_size=int(float(row[C_LOT] or 0)),
                tick_size=float(row[C_TICK] or 0),
                expiry=dt.datetime.fromtimestamp(int(exp), tz=IST).date() if exp else None,
                strike=strike,
                trading_session=row[C_SESSION].strip(),
            )
        )
    return out


class SymbolMaster:
    def __init__(self, instruments: Iterable[Instrument]) -> None:
        self.by_ticker = {i.ticker: i for i in instruments}

    def get(self, ticker: str) -> Instrument:
        try:
            return self.by_ticker[ticker]
        except KeyError:
            raise SymbolError(f"{ticker}: not in the symbol master") from None

    def index(self, name: str) -> Instrument:
        """An index by its underlying name ('NIFTY', 'INDIAVIX') — the symbol string is read, not built."""
        hits = [i for i in self.by_ticker.values() if i.kind == "INDEX" and i.underlying == name]
        if len(hits) != 1:
            raise SymbolError(f"index {name}: expected one master row, found {len(hits)}")
        return hits[0]

    def near_future(self, underlying: str, today: dt.date) -> Instrument:
        """The nearest futures contract that has not expired."""
        futs = sorted(
            (
                i
                for i in self.by_ticker.values()
                if i.kind == "FUT" and i.underlying == underlying and i.expiry and i.expiry >= today
            ),
            key=lambda i: i.expiry or dt.date.max,
        )
        if not futs:
            raise SymbolError(f"{underlying}: no live futures contract on {today}")
        return futs[0]

    def option_expiries(self, underlying: str, today: dt.date) -> list[dt.date]:
        return sorted(
            {
                i.expiry
                for i in self.by_ticker.values()
                if i.kind in ("CE", "PE") and i.underlying == underlying and i.expiry and i.expiry >= today
            }
        )

    def options_around(self, underlying: str, expiry: dt.date, ref_price: float, n_each_side: int) -> list[Instrument]:
        """CE and PE at the ``n_each_side`` strikes nearest ``ref_price`` on each side, for one expiry."""
        chain = [
            i
            for i in self.by_ticker.values()
            if i.kind in ("CE", "PE") and i.underlying == underlying and i.expiry == expiry and i.strike is not None
        ]
        strikes = sorted({i.strike for i in chain if i.strike is not None})
        if not strikes:
            raise SymbolError(f"{underlying} {expiry}: no option strikes")
        below = [s for s in strikes if s <= ref_price][-n_each_side:]
        above = [s for s in strikes if s > ref_price][:n_each_side]
        keep = set(below + above)
        return sorted((i for i in chain if i.strike in keep), key=lambda i: (i.strike or 0.0, i.kind))
