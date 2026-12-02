"""Volume profile: buckets, POC, value area, nodes, shape, maturity, naked POCs (Indicators §5, §6.5).

Buckets are keyed by integer index ``k`` at ``PROFILE_TICK``: the bucket spans ``[k·T, (k+1)·T)`` and
the published edges are prices, never centres (§5.3). The traded range is contiguous from the lowest
to the highest bucket touched; a bucket inside it that traded nothing is a real zero, and it counts in
the mean bucket volume used by ``poc_strength`` and the node multiples.

A footprint-sourced profile carries buy/sell per bucket and a real delta; a candle-rebuilt one carries
``delta: null`` per bucket and is labelled ``CANDLE_*`` — a split is never guessed (§5.1, test 11).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from engine.core import safe_div, weighted_skewness

__all__ = [
    "Node",
    "Poc",
    "Profile",
    "Shape",
    "ValueArea",
    "candle_profile",
    "hvn_lvn_zones",
    "maturity",
    "profile_vs_prior",
    "shape",
    "va_overlap",
    "value_area",
]


@dataclass
class Profile:
    tick: float  # PROFILE_TICK
    source: str = "FOOTPRINT"  # FOOTPRINT | CANDLE_TYPICAL | CANDLE_UNIFORM | CANDLE_TRIANGULAR
    buy: dict[int, float] = field(default_factory=dict)
    sell: dict[int, float] = field(default_factory=dict)
    uncl: dict[int, float] = field(default_factory=dict)  # unclassified (footprint) or all (candle)
    # pre-open auction volume, held inside ``uncl`` per bucket (it has no side) but never counted as
    # unclassified: the auction has no aggressor by construction
    auction_vol: float = 0.0

    def key(self, price: float) -> int:
        return math.floor(price / self.tick + 1e-9)

    def add(self, price: float, vol: float, side: str | None) -> None:
        k = self.key(price)
        d = self.buy if side == "BUY" else self.sell if side == "SELL" else self.uncl
        d[k] = d.get(k, 0.0) + vol
        if side == "AUCTION":
            self.auction_vol += vol

    def add_bucket(self, k: int, buy: float, sell: float, uncl: float) -> None:
        for d, v in ((self.buy, buy), (self.sell, sell), (self.uncl, uncl)):
            if v:
                d[k] = d.get(k, 0.0) + v

    def keys(self) -> list[int]:
        ks = set(self.buy) | set(self.sell) | set(self.uncl)
        return list(range(min(ks), max(ks) + 1)) if ks else []

    def vol(self, k: int) -> float:
        return self.buy.get(k, 0.0) + self.sell.get(k, 0.0) + self.uncl.get(k, 0.0)

    def total(self) -> float:
        return sum(self.buy.values()) + sum(self.sell.values()) + sum(self.uncl.values())

    def unclassified_pct(self) -> float | None:
        if self.source != "FOOTPRINT":
            return None
        return safe_div(max(0.0, sum(self.uncl.values()) - self.auction_vol), self.total())

    def delta(self, k: int) -> float | None:
        if self.source != "FOOTPRINT":
            return None
        return self.buy.get(k, 0.0) - self.sell.get(k, 0.0)

    def mean(self) -> float | None:
        ks = self.keys()
        return safe_div(self.total(), len(ks)) if ks else None

    def buckets(self) -> list[dict[str, float | None]]:
        fp = self.source == "FOOTPRINT"
        return [
            {
                "price_low": k * self.tick,
                "price_high": (k + 1) * self.tick,
                "buy": self.buy.get(k, 0.0) if fp else None,
                "sell": self.sell.get(k, 0.0) if fp else None,
                "volume": self.vol(k),
                "delta": self.delta(k),
            }
            for k in self.keys()
        ]

    def copy(self) -> Profile:
        return Profile(self.tick, self.source, dict(self.buy), dict(self.sell), dict(self.uncl), self.auction_vol)


@dataclass(frozen=True, slots=True)
class Poc:
    key: int
    price: float  # bucket centre: the POC is a bucket, its price is where volume concentrated
    volume: float
    strength: float | None
    tie: bool
    weak: bool


def poc(p: Profile, price_now: float | None, min_strength: float) -> Poc | None:
    """§5.2: the max-volume bucket; a tie resolves to the bucket nearest price with ``POC_TIE``."""
    ks = p.keys()
    if not ks or p.total() == 0:
        return None
    top = max(p.vol(k) for k in ks)
    best = [k for k in ks if p.vol(k) == top]
    if len(best) > 1 and price_now is not None:
        best.sort(key=lambda k: (abs((k + 0.5) * p.tick - price_now), k))
    k = best[0]
    strength = safe_div(top, p.mean())
    return Poc(k, (k + 0.5) * p.tick, top, strength, len(best) > 1, strength is not None and strength < min_strength)


@dataclass(frozen=True, slots=True)
class ValueArea:
    val: float  # lower edge of the lowest bucket included
    vah: float  # upper edge of the highest bucket included
    lo_key: int
    hi_key: int
    volume: float
    step_buckets: int
    tie_prefer: str


def value_area(p: Profile, poc_key: int, pct: float, step: int, tie_prefer: str) -> ValueArea | None:
    """§5.3 Market-Profile stepping: add the side with more volume (one or two buckets per step)."""
    ks = p.keys()
    if not ks:
        return None
    lo_k, hi_k = ks[0], ks[-1]
    target = pct * p.total()
    lo = hi = poc_key
    acc = p.vol(poc_key)
    while acc < target and (lo > lo_k or hi < hi_k):
        up = list(range(hi + 1, min(hi + step, hi_k) + 1))
        dn = list(range(lo - 1, max(lo - step, lo_k) - 1, -1))
        vu, vd = sum(p.vol(k) for k in up), sum(p.vol(k) for k in dn)
        take_up = bool(up) and (not dn or vu > vd or (vu == vd and tie_prefer == "ABOVE"))
        if take_up:
            hi, acc = up[-1], acc + vu
        else:
            lo, acc = dn[-1], acc + vd
    return ValueArea(lo * p.tick, (hi + 1) * p.tick, lo, hi, acc, step, tie_prefer)


@dataclass(frozen=True, slots=True)
class Node:
    kind: str  # HVN | LVN
    low: float
    high: float
    volume: float
    keys: tuple[int, ...]


def hvn_lvn_zones(p: Profile, hvn_mult: float, lvn_mult: float) -> tuple[list[Node], list[Node]]:
    """§5.4: HVN ≥ mult × mean; LVN ≤ mult × mean **and between two HVNs**; adjacent buckets merged."""
    ks, m = p.keys(), p.mean()
    if not ks or not m:
        return [], []
    hv = [k for k in ks if p.vol(k) >= hvn_mult * m]
    if not hv:
        return [], []
    lv = [k for k in ks if p.vol(k) <= lvn_mult * m and hv[0] < k < hv[-1]]

    def merge(kind: str, keys: Sequence[int]) -> list[Node]:
        out: list[list[int]] = []
        for k in keys:
            if out and k == out[-1][-1] + 1:
                out[-1].append(k)
            else:
                out.append([k])
        return [Node(kind, g[0] * p.tick, (g[-1] + 1) * p.tick, sum(p.vol(k) for k in g), tuple(g)) for g in out]

    hvn = merge("HVN", hv)
    # an LVN zone must sit strictly between two HVN zones (not merely inside the HVN span via one zone)
    lvn = [
        z
        for z in merge("LVN", lv)
        if any(h.keys[-1] < z.keys[0] for h in hvn) and any(h.keys[0] > z.keys[-1] for h in hvn)
    ]
    return hvn, lvn


@dataclass(frozen=True, slots=True)
class Shape:
    shape: str | None  # B | TREND | P | b | D | None
    poc_share: float | None
    skew: float | None
    n_hvn: int
    lvn_between: bool
    lvn_decision_price: float | None
    provisional: bool = True


def shape(  # noqa: PLR0917
    p: Profile,
    poc_vol: float | None,
    hvn: Sequence[Node],
    lvn: Sequence[Node],
    maturity_v: float | None,
    min_maturity: float,
    trend_poc_max: float,
    skew_min: float,
) -> Shape:
    """§5.5.1, first match in order: B → TREND → P → b → D; null when immature or empty."""
    total = p.total()
    if total == 0 or poc_vol is None or maturity_v is None or maturity_v < min_maturity:
        return Shape(None, None, None, len(hvn), False, None)
    ks = p.keys()
    poc_share = poc_vol / total
    skew = weighted_skewness([(k + 0.5) * p.tick for k in ks], [p.vol(k) for k in ks])
    two = sorted(hvn, key=lambda z: z.volume, reverse=True)[:2]
    between: Node | None = None
    if len(two) == 2:
        a, b = sorted(two, key=lambda z: z.low)
        mids = [z for z in lvn if z.low >= a.high and z.high <= b.low]
        between = min(mids, key=lambda z: z.volume) if mids else None
    lvn_price = None if between is None else (between.low + between.high) / 2
    if len(hvn) >= 2 and between is not None:
        s = "B"
    elif poc_share < trend_poc_max:
        s = "TREND"
    elif skew is not None and skew <= -skew_min:
        s = "P"
    elif skew is not None and skew >= skew_min:
        s = "b"
    else:
        s = "D"
    return Shape(s, poc_share, skew, len(hvn), between is not None, lvn_price)


def maturity(session_vol: float, trailing_full_session_vols: Sequence[float]) -> float | None:
    """§5.6: session volume ÷ trailing median full-session volume; null without history."""
    xs = sorted(trailing_full_session_vols)
    if not xs:
        return None
    n = len(xs)
    med = xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2
    return safe_div(session_vol, med)


def va_overlap(val: float | None, vah: float | None, pdval: float | None, pdvah: float | None) -> float | None:
    """§6.5: overlap length ÷ prior VA width; null when either VA is null or the prior VA has no width."""
    if val is None or vah is None or pdval is None or pdvah is None or pdvah == pdval:
        return None
    return max(0.0, min(vah, pdvah) - max(val, pdval)) / (pdvah - pdval)


def profile_vs_prior(  # noqa: PLR0917
    poc_px: float | None,
    val: float | None,
    vah: float | None,
    pd_poc: float | None,
    pd_val: float | None,
    pd_vah: float | None,
    tick: float,
    overlap_min: float,
) -> str | None:
    """§6.5 display label: MIGRATING_HIGHER/LOWER, SEPARATE_HIGHER/LOWER, BALANCE, INSIDE_DAY."""
    if poc_px is None or val is None or vah is None or pd_poc is None or pd_val is None or pd_vah is None:
        return None
    if val >= pd_val and vah <= pd_vah and abs(poc_px - pd_poc) >= tick:
        return "INSIDE_DAY"
    if abs(poc_px - pd_poc) < tick:
        return "BALANCE"
    ov = va_overlap(val, vah, pd_val, pd_vah)
    side = "HIGHER" if poc_px > pd_poc else "LOWER"
    return f"MIGRATING_{side}" if ov is not None and ov >= overlap_min else f"SEPARATE_{side}"


def candle_profile(tick: float, bars: Iterable[tuple[float, float, float, float]], method: str) -> Profile:
    """§5.1 backfill fallback from (high, low, close, volume): TYPICAL, UNIFORM or TRIANGULAR. No delta."""
    p = Profile(tick, f"CANDLE_{method}")
    for h, low, c, v in bars:
        if v <= 0:
            continue
        typ = (h + low + c) / 3
        if method == "TYPICAL" or h == low:
            p.add(typ, v, None)
            continue
        lo_k, hi_k = p.key(low), p.key(h)
        keys = list(range(lo_k, hi_k + 1))
        if method == "UNIFORM":
            ws = [1.0] * len(keys)
        elif method == "TRIANGULAR":
            half = max((h - low) / 2, tick)
            ws = [max(1.0 - abs((k + 0.5) * tick - typ) / half, 0.0) + 1e-12 for k in keys]
        else:
            raise ValueError(f"CANDLE_PROFILE_METHOD {method!r}")
        tw = sum(ws)
        for k, w in zip(keys, ws, strict=True):
            p.uncl[k] = p.uncl.get(k, 0.0) + v * w / tw
    return p


def bucket_rows(m: Mapping[int, tuple[float, float, float]], tick: float) -> Profile:
    """A footprint-sourced profile from ``{bucket_key: (buy, sell, unclassified)}``."""
    p = Profile(tick)
    for k, (b, s, u) in m.items():
        p.add_bucket(k, b, s, u)
    return p
