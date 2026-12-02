"""Gamma exposure under every sign convention, the flip scan and the walls (Options §4.4).

``GEX(K) = γ(K) × OI(K) × lot_mult × ref² × 0.01 × sign(K)`` — rupees of delta per 1% move. Two clocks
(§4.4.10): OI and IV are snapshotted at chain cadence; γ is **recomputed locally at the current
reference** (sticky strike, Black-76) on every price update, because the feed's γ is stale the moment
price moves. Every output is **modeled, convention-dependent** and labelled ``UNVALIDATED_CONVENTION``
until the §4.4.8 test settles which convention is real; until then nothing gates on it (``v3 = 0``).

``lot_mult`` is ``LOT`` for ``OI_UNIT = CONTRACTS`` and 1 for ``UNITS`` — and None while ``OI_UNIT`` is
unverified, in which case every GEX number is null (§4.4.9: a 65× error would survive percentile gating
invisibly, so it is never guessed).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise

from engine.core import black76_greeks

__all__ = ["CONVENTIONS", "GexReading", "gex_reading", "net_gex"]

CONVENTIONS = ("DEALER_LONG_CALLS_SHORT_PUTS", "DEALER_SHORT_BOTH", "OI_CHANGE_INFERRED")


@dataclass(frozen=True, slots=True)
class Strike:
    strike: float
    kind: str
    oi: float
    iv: float
    writer: str | None  # the §4.11 classification, for OI_CHANGE_INFERRED


def _sign(conv: str, s: Strike) -> float:
    if conv == "DEALER_LONG_CALLS_SHORT_PUTS":
        return 1.0 if s.kind == "CE" else -1.0
    if conv == "DEALER_SHORT_BOTH":
        return -1.0
    # OI_CHANGE_INFERRED (§4.4.7): customers WRITING at a strike leave the dealer long gamma there;
    # customers BUYING leave it short. Read strike by strike from the §4.11 classification.
    if s.writer == "WRITING":
        return 1.0
    if s.writer == "BUYING_OPEN":
        return -1.0
    return 0.0  # no classification: no claim


def net_gex(strikes: Sequence[Strike], price: float, t: float, lot_mult: float | None, conv: str) -> float | None:
    if lot_mult is None or t <= 0 or price <= 0:
        return None
    tot = 0.0
    for s in strikes:
        g = black76_greeks(s.kind, price, s.strike, t, s.iv)  # type: ignore[arg-type]
        if g is None:
            continue
        tot += g.gamma * s.oi * lot_mult * price * price * 0.01 * _sign(conv, s)
    return tot


@dataclass(frozen=True, slots=True)
class GexReading:
    net: Mapping[str, float | None]  # per convention
    flip: Mapping[str, float | None]  # per convention: zero-crossing price, null when none in the scan
    flip_slope: Mapping[str, float | None]
    call_wall: float | None
    put_wall: float | None
    convention: str
    validated: bool
    oi_snapshot_age_sec: float | None
    flags: tuple[str, ...]


def gex_reading(  # noqa: PLR0917
    strikes: Sequence[Strike],
    price: float | None,
    t: float,
    lot_mult: float | None,
    step: float,
    scan_pts: float,
    convention: str,
    validated: bool,
    oi_age_sec: float | None,
    oi_max_age_sec: float,
) -> GexReading:
    flags = [] if validated else ["UNVALIDATED_CONVENTION"]
    if lot_mult is None:
        flags.append("OI_UNIT_UNVERIFIED")
    if oi_age_sec is not None and oi_age_sec > oi_max_age_sec:
        flags.append("GEX_OI_STALE")
    if price is None or not strikes:
        nul: dict[str, float | None] = dict.fromkeys(CONVENTIONS)
        return GexReading(nul, nul, nul, None, None, convention, validated, oi_age_sec, tuple(flags))
    nets = {c: net_gex(strikes, price, t, lot_mult, c) for c in CONVENTIONS}
    flips: dict[str, float | None] = {}
    slopes: dict[str, float | None] = {}
    n = int(scan_pts // step)
    grid = [price + i * step for i in range(-n, n + 1)]
    for c in CONVENTIONS:
        vals = [(p, net_gex(strikes, p, t, lot_mult, c)) for p in grid]
        flips[c] = slopes[c] = None
        best = None
        for (p0, v0), (p1, v1) in pairwise(vals):
            if v0 is None or v1 is None or v0 == v1 or (v0 > 0) == (v1 > 0):
                continue
            x = p0 + (p1 - p0) * (-v0) / (v1 - v0)  # linear interpolation of the zero crossing
            if best is None or abs(x - price) < abs(best - price):
                best, flips[c], slopes[c] = x, x, (v1 - v0) / (p1 - p0)
    # walls under the default convention: largest positive GEX above, largest negative below (§4.4.4)
    per: dict[float, float] = {}
    for s in strikes:
        g = black76_greeks(s.kind, price, s.strike, t, s.iv)  # type: ignore[arg-type]
        if g is None or lot_mult is None:
            continue
        v = g.gamma * s.oi * lot_mult * price * price * 0.01 * _sign("DEALER_LONG_CALLS_SHORT_PUTS", s)
        per[s.strike] = per.get(s.strike, 0.0) + v
    above = {k: v for k, v in per.items() if k > price and v > 0}
    below = {k: v for k, v in per.items() if k < price and v < 0}
    cw = max(above, key=lambda k: above[k]) if above else None
    pw = min(below, key=lambda k: below[k]) if below else None
    return GexReading(nets, flips, slopes, cw, pw, convention, validated, oi_age_sec, tuple(flags))


def strikes_from(
    legs: Sequence[tuple[float, str, float | None, float | None]], writer: Mapping[tuple[float, str], str]
) -> list[Strike]:
    """(strike, kind, oi, iv) rows with both known → GEX inputs."""
    return [Strike(k, kind, oi, iv, writer.get((k, kind))) for k, kind, oi, iv in legs if oi is not None and iv]
