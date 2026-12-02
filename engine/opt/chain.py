"""The option chain as data: one expiry per ``options-chain-v3`` response (Options §2.1–2.3).

The v3 response holds one row per strike × type **plus one row for the underlying** (``option_type``
"", ``strike_price`` −1, carrying ``ltp`` and ``fp``), greeks nested under ``greeks`` when ``greeks="1"``
was requested, ``iv`` in **percent** (V5, resolved 2026-12-01), ``indiavixData``, ``expiryData`` and the
chain totals ``callOi`` / ``putOi``. A response holds one expiry; ``timestamp`` selects which.

Everything is parsed defensively: a missing or non-numeric field is ``None`` — never 0 — so a filter or
formula downstream sees the absence (§0 rule 1). IV is converted to a decimal here, once, and a value
that cannot be a percent IV is flagged ``IV_UNIT_SUSPECT`` (test 1).
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import Any

from engine.opt.parity import CLOSE, MINUTES_PER_YEAR

__all__ = ["IST", "Chain", "Leg", "parse_chain", "strike_step", "t_years"]

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
IV_PCT_MAX = 300.0  # a percent IV above 300 (or a "decimal" IV that is really a percent ×100) is not a quote


def _num(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


@dataclass(frozen=True, slots=True)
class Leg:
    strike: float
    kind: str  # CE | PE
    symbol: str
    ltp: float | None
    bid: float | None
    ask: float | None
    oi: float | None
    oich: float | None
    prev_oi: float | None
    volume: float | None
    delta: float | None
    gamma: float | None
    theta: float | None  # per day as the feed reports it (V8); sign normalised by the sanity stage
    vega: float | None  # per 1 vol point (feed convention)
    iv: float | None  # DECIMAL (0.13 = 13%)

    @property
    def mid(self) -> float | None:
        if self.bid is None or self.ask is None or self.bid <= 0 or self.ask <= 0 or self.ask < self.bid:
            return None
        return (self.bid + self.ask) / 2


@dataclass
class Chain:
    ts_ns: int  # local receive time of the response
    expiry: dt.date | None
    expiry_flag: str | None  # W | M
    spot: float | None
    fp: float | None
    vix: float | None
    call_oi_total: float | None
    put_oi_total: float | None
    legs: list[Leg]
    expiries: list[tuple[dt.date, str, str]] = field(default_factory=list)  # (date, epoch, flag)
    flags: list[str] = field(default_factory=list)

    def by_strike(self) -> dict[float, dict[str, Leg]]:
        out: dict[float, dict[str, Leg]] = {}
        for x in self.legs:
            out.setdefault(x.strike, {})[x.kind] = x
        return out

    def strikes(self) -> list[float]:
        return sorted({x.strike for x in self.legs})


def strike_step(strikes: Sequence[float]) -> float | None:
    """The chain's strike interval: the most common gap between adjacent strikes."""
    s = sorted(set(strikes))
    gaps = [round(b - a, 6) for a, b in pairwise(s) if b > a]
    if not gaps:
        return None
    return max(set(gaps), key=lambda g: (gaps.count(g), -g))


def t_years(now: dt.datetime, expiry: dt.date) -> float:
    """Minutes to the expiry's 15:30 close over 525,600 (the India VIX convention, §2.6 v2). ≥ 0."""
    end = dt.datetime.combine(expiry, CLOSE, IST)
    return max((end - now).total_seconds() / 60.0, 0.0) / MINUTES_PER_YEAR


def _date(s: Any) -> dt.date | None:
    try:
        return dt.datetime.strptime(str(s), "%d-%m-%Y").date()
    except ValueError:
        return None


def parse_chain(resp: Mapping[str, Any], ts_ns: int, expiry_epoch: str | None = None) -> Chain:
    """One v3 response → ``Chain``. ``expiry_epoch`` is the ``timestamp`` requested (None = nearest)."""
    flags: list[str] = []
    data = resp.get("data") if isinstance(resp, Mapping) else None
    if not isinstance(data, Mapping) or resp.get("s") not in ("ok", None):
        return Chain(ts_ns, None, None, None, None, None, None, None, [], [], ["CHAIN_ERROR"])
    exps: list[tuple[dt.date, str, str]] = []
    for e in data.get("expiryData") or []:
        d = _date(e.get("date"))
        if d is not None:
            exps.append((d, str(e.get("expiry")), str(e.get("expiry_flag") or "")))
    exps.sort()
    chosen = next((x for x in exps if expiry_epoch is not None and x[1] == str(expiry_epoch)), None)
    if chosen is None and exps and expiry_epoch is None:
        chosen = exps[0]  # the API's default is the nearest expiry
    spot = fp = None
    legs: list[Leg] = []
    ivs: list[float] = []
    for r in data.get("optionsChain") or []:
        kind = r.get("option_type")
        if kind not in ("CE", "PE"):
            spot = _num(r.get("ltp"))
            fp = _num(r.get("fp")) if r.get("fp") is not None else fp
            continue
        g = r.get("greeks") or {}
        iv = _num(g.get("iv"))
        if iv is not None:
            ivs.append(iv)
        strike = _num(r.get("strike_price"))
        if strike is None:
            continue
        legs.append(
            Leg(
                strike, kind, str(r.get("symbol") or ""), _num(r.get("ltp")), _num(r.get("bid")), _num(r.get("ask")),
                _num(r.get("oi")), _num(r.get("oich")), _num(r.get("prev_oi")), _num(r.get("volume")),
                _num(g.get("delta")), _num(g.get("gamma")), _num(g.get("theta")), _num(g.get("vega")),
                None if iv is None else iv / 100.0,
            )
        )  # fmt: skip
    if ivs and (max(ivs) > IV_PCT_MAX or (sorted(ivs)[len(ivs) // 2] < 1.0)):
        # median < 1 means the feed switched to decimals; > 300% is not an index option IV: never trust either
        flags.append("IV_UNIT_SUSPECT")
        legs = [replace(x, iv=None) for x in legs]
    vix = (data.get("indiavixData") or {}).get("ltp")
    return Chain(
        ts_ns, None if chosen is None else chosen[0], None if chosen is None else chosen[2], spot, fp, _num(vix),
        _num(data.get("callOi")), _num(data.get("putOi")), legs, exps, flags,
    )  # fmt: skip
