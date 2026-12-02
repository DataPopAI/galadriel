"""OI buildup, the aggressor arrow, and the writers' book (Options §4.3, §4.11).

**One classification function, two inputs** (§4.11.1, §4.3 amended): the price arrow is the strike's
IV change relative to the ATM, ``ΔIV_rel`` — buyers lift a strike's IV, writers press it (Bollen &
Whaley 2004; Gârleanu, Pedersen & Poteshman 2009). Where ``ΔIV_rel`` is null or inside ``IV_SIG``, the
raw mid change is the fallback, labelled ``confidence: LOW``, and it needs ``PRICE_SIGNIFICANCE``
(``max(2 ticks, 0.01 × mid)``) or the strike is NEUTRAL — a one-tick flicker must never flip writing
into buying (§4.3). OI must move by ``OI_SIGNIFICANCE`` of its prior value first. Everything here is
**estimated**: the feed never says who traded.

The writer book (``Q_w``, ``C_w``) is an average-cost estimate seeded at the first live refresh from
``WRITER_SEED_SHARE`` of prior OI and the previous close (``C_W_SEEDED``); within a session the
classified flow dominates the seed (§4.11.2).

OI units: ``lot_mult`` converts OI to units (``LOT`` when ``OI_UNIT = CONTRACTS``, 1 for ``UNITS``,
None while ``OI_UNIT`` is unverified — every rupee figure is then null; ratios such as NWB, which the
unit cancels out of, still compute).
"""

from __future__ import annotations

import statistics
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.core import ols_slope, percentile_rank

__all__ = [
    "Flow",
    "WriterBook",
    "WriterState",
    "centroid",
    "classify",
    "iv_sig",
    "net_writer_bias",
    "price_significance",
    "straddle_flag",
    "writer_wall",
]

BUILDUP = {
    ("CE", 1, 1): "CALL_LONG_BUILDUP",
    ("CE", 1, -1): "CALL_WRITING",
    ("CE", -1, 1): "CALL_SHORT_COVERING",
    ("CE", -1, -1): "CALL_LONG_UNWINDING",
    ("PE", 1, 1): "PUT_LONG_BUILDUP",
    ("PE", 1, -1): "PUT_WRITING",
    ("PE", -1, 1): "PUT_SHORT_COVERING",
    ("PE", -1, -1): "PUT_LONG_UNWINDING",
}
WRITER = {(1, -1): "WRITING", (1, 1): "BUYING_OPEN", (-1, 1): "COVERING", (-1, -1): "LONG_UNWINDING"}


def price_significance(mid: float | None, tick: float) -> float | None:
    """``max(2 ticks, 0.01 × mid)`` — provisional (§4.3)."""
    return None if mid is None else max(2 * tick, 0.01 * mid)


def iv_sig(d_iv_rel_pts: Sequence[float], floor_pts: float) -> float:
    """``IV_SIG = max(IV_SIG_FLOOR, 1.0 × MAD of ΔIV_rel across the filtered chain)`` — provisional."""
    if len(d_iv_rel_pts) < 3:
        return floor_pts
    med = statistics.median(d_iv_rel_pts)
    return max(floor_pts, statistics.median(abs(x - med) for x in d_iv_rel_pts))


@dataclass(frozen=True, slots=True)
class Flow:
    writer: str  # WRITING | BUYING_OPEN | COVERING | LONG_UNWINDING | NEUTRAL
    buildup: str  # the §4.3 eight-way label, or NEUTRAL
    confidence: str | None  # HIGH (IV arrow) | LOW (premium fallback) | None when NEUTRAL
    d_oi: float | None
    d_iv_rel_pts: float | None
    label: str = "estimated"


def classify(  # noqa: PLR0917
    kind: str,
    d_oi: float | None,
    base_oi: float | None,
    oi_sig: float,
    d_iv_rel_pts: float | None,
    iv_sig_pts: float,
    d_mid: float | None,
    mid: float | None,
    tick: float,
) -> Flow:
    if d_oi is None or not base_oi or abs(d_oi) < oi_sig * base_oi:
        return Flow("NEUTRAL", "NEUTRAL", None, d_oi, d_iv_rel_pts)
    oi_dir = 1 if d_oi > 0 else -1
    arrow, conf = 0, None
    if d_iv_rel_pts is not None and abs(d_iv_rel_pts) >= iv_sig_pts:
        arrow, conf = (1 if d_iv_rel_pts > 0 else -1), "HIGH"
    else:
        ps = price_significance(mid, tick)
        if d_mid is not None and ps is not None and abs(d_mid) >= ps:
            arrow, conf = (1 if d_mid > 0 else -1), "LOW"
    if arrow == 0:
        return Flow("NEUTRAL", "NEUTRAL", None, d_oi, d_iv_rel_pts)
    return Flow(WRITER[(oi_dir, arrow)], BUILDUP[(kind, oi_dir, arrow)], conf, d_oi, d_iv_rel_pts)


@dataclass
class WriterState:
    q: float  # Q_w, contracts as OI reports them
    c: float  # C_w, ₹ per unit
    seeded: bool
    hist: deque[tuple[float, float]] = field(default_factory=deque)  # (ts, Q_w)
    covered: deque[tuple[float, float]] = field(default_factory=deque)  # (ts, contracts covered)


@dataclass
class WriterBook:
    seed_share: float
    window_sec: float
    s: dict[str, WriterState] = field(default_factory=dict)

    def seed(self, symbol: str, prev_oi: float | None, prev_close: float | None, ts: float) -> None:
        if symbol in self.s or prev_oi is None or prev_close is None:
            return
        st = WriterState(prev_oi * self.seed_share, prev_close, True)
        st.hist.append((ts, st.q))
        self.s[symbol] = st

    def apply(self, symbol: str, flow: Flow, mid: float | None, ts: float) -> None:
        """On an OI change only (OI is not ticked, §4.4.10). WRITING adds at mid; COVERING reduces at cost."""
        st = self.s.get(symbol)
        if st is None or flow.d_oi is None:
            return
        if flow.writer == "WRITING" and mid is not None and flow.d_oi > 0:
            st.c = (st.c * st.q + mid * flow.d_oi) / (st.q + flow.d_oi) if st.q + flow.d_oi > 0 else mid
            st.q += flow.d_oi
        elif flow.writer == "COVERING" and flow.d_oi < 0:
            n = min(st.q, -flow.d_oi)
            st.q -= n
            st.covered.append((ts, n))
        st.hist.append((ts, st.q))
        while len(st.hist) > 1 and ts - st.hist[1][0] >= self.window_sec:
            st.hist.popleft()
        while st.covered and ts - st.covered[0][0] > self.window_sec:
            st.covered.popleft()

    def stress(self, symbol: str, mid: float | None) -> float | None:
        st = self.s.get(symbol)
        if st is None or mid is None or st.c <= 0:
            return None
        return (mid - st.c) / st.c

    def mtm(self, symbol: str, mid: float | None, lot_mult: float | None) -> float | None:
        st = self.s.get(symbol)
        if st is None or mid is None or lot_mult is None:
            return None
        return (st.c - mid) * st.q * lot_mult

    def cover_rate(self, symbol: str, now: float) -> float | None:
        st = self.s.get(symbol)
        if st is None or not st.hist:
            return None
        q0 = st.hist[0][1]
        covered = sum(n for t, n in st.covered if now - t <= self.window_sec)
        return None if q0 <= 0 else covered / q0

    def state(self, symbol: str, mid: float | None, now: float, stress_high: float, cover_min: float) -> str | None:
        s, cr = self.stress(symbol, mid), self.cover_rate(symbol, now)
        st = self.s.get(symbol)
        if s is None or st is None:
            return None
        if s >= stress_high and cr is not None and cr >= cover_min:
            return "WRITERS_SQUEEZED"
        if s <= -stress_high and st.hist and st.q > st.hist[0][1]:
            return "WRITERS_COMFORTABLE"
        return "NORMAL"

    def q(self, symbol: str) -> float | None:
        st = self.s.get(symbol)
        return None if st is None else st.q


def writer_wall(
    q_by_strike: Mapping[float, float], prox: Mapping[float, float], spot: float, above: bool
) -> float | None:
    """``argmax_{K > S} Q_w,CE(K)·prox(K)`` (calls) or ``argmax_{K < S} Q_w,PE(K)·prox(K)`` (puts)."""
    c = {k: q * prox.get(k, 0.0) for k, q in q_by_strike.items() if (k > spot if above else k < spot)}
    return max(c, key=lambda k: (c[k], -abs(k - spot))) if c and max(c.values()) > 0 else None


def centroid(q_by_strike: Mapping[float, float]) -> float | None:
    tot = sum(q_by_strike.values())
    return None if tot <= 0 else sum(k * q for k, q in q_by_strike.items()) / tot


def migration(series: Sequence[tuple[float, float]], window_sec: float, now: float) -> float | None:
    """OLS slope of a centroid over ``MIGRATION_MIN``, points per minute; null below 3 points."""
    pts = [(t, v) for t, v in series if now - t <= window_sec]
    return ols_slope([v for _, v in pts], [t / 60.0 for t, _ in pts])


def net_writer_bias(  # noqa: PLR0917
    flows: Sequence[tuple[float, str, Flow, float | None]],
    spot: float,
    step: float,
    band_pts: float | None,
    prox: Mapping[float, float],
    min_notional: float | None,
) -> tuple[float | None, float]:
    """§4.11.5 → (NWB ∈ [−1, +1], denominator). ``flows`` = (strike, kind, flow, mid); positive is bullish.

    ``min_notional`` None = not yet fitted → NWB null (fail closed) until the caller's session sample exists.
    Notional is |ΔOI| × mid; the lot multiplier cancels in the ratio, so it is left out."""
    num = den = 0.0
    if band_pts is None:
        return None, 0.0
    for k, kind, f, mid in flows:
        if mid is None or f.d_oi is None or abs(k - spot) > band_pts:
            continue
        n = abs(f.d_oi) * mid * prox.get(k, 0.0)
        if kind == "PE" and f.writer == "WRITING" and k <= spot + step:
            num, den = num + n, den + n
        elif kind == "CE" and f.writer == "WRITING" and k >= spot - step:
            num, den = num - n, den + n
        elif kind == "CE" and f.writer == "COVERING":
            num, den = num + n, den + n
        elif kind == "PE" and f.writer == "COVERING":
            num, den = num - n, den + n
    if min_notional is None or den < min_notional or den == 0:
        return None, den
    return num / den, den


def nwb_min_notional(session_dens: Sequence[float], min_n: int) -> float | None:
    """``NWB_MIN_NOTIONAL`` fitted as the 20th percentile of the session's denominators (§4.11.5)."""
    xs = sorted(d for d in session_dens if d > 0)
    if len(xs) < min_n:
        return None
    return xs[max(0, int(0.2 * len(xs)) - 1)]


def straddle_flag(  # noqa: PLR0917
    flows: Sequence[tuple[float, str, Flow, float | None]], atm_k: float | None, step: float,
    d_iv_atm_pts: float | None, notional_sample: Sequence[float], pctile: float, min_n: int,
) -> bool | None:  # fmt: skip
    """§4.11.6 ``WRITER_STRADDLE`` — advisory until validated. Null when an input is unknown."""
    if atm_k is None or d_iv_atm_pts is None:
        return None
    for k in (atm_k - step, atm_k, atm_k + step):
        sides = {}
        for kk, kind, f, mid in flows:
            if kk == k and f.writer == "WRITING" and f.d_oi is not None and mid is not None:
                sides[kind] = abs(f.d_oi) * mid
        if "CE" in sides and "PE" in sides:
            ok = all(
                (r := percentile_rank(v, notional_sample, min_n)) is not None and r >= pctile for v in sides.values()
            )
            if ok and d_iv_atm_pts <= 0:
                return True
    return False
