"""Chain aggregates and the volatility regime (Options §4.1, §4.5–4.7, §5.1–5.6).

PCR and max pain are context only — never a trigger, never a gate (§4.6, §4.7, test 22). ``IV_atm`` is
measured exactly like the history it is ranked against (§5.1, §2.6 v2): one snapshot, parity forward
at ``K0``, ``T`` in calendar minutes to the 15:30 close, then EWMA-smoothed. IVP is published over the
fund's own window **and** India VIX's, and an unavailable IVP **fails** the gate (§5.4, test 8).

Time conventions, stated as §5.5 requires: IV is annualised on **calendar** minutes (525,600 a year,
the India VIX convention). ``EM_to_expiry`` uses the same. ``EM_for_holding_period`` is an intraday
horizon and uses **trading** time: the holding minutes as a fraction of a session, over 252 sessions.
"""

from __future__ import annotations

import datetime as dt
import math
import statistics
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

from engine.core import annualised_rv, safe_div
from engine.opt.chain import Leg
from engine.opt.parity import ParityIv, parity_iv

__all__ = [
    "IvSpike",
    "Ivp",
    "MaxPain",
    "atm",
    "expected_move",
    "garman_klass_rv",
    "iv_crush",
    "ivp_ivr",
    "max_pain",
    "parity_atm",
    "pcr",
    "realized_vol",
    "straddle_em",
    "vrp",
]

TRADING_DAYS = 252


def atm(ref: float | None, strikes: Sequence[float]) -> tuple[float | None, float | None]:
    """(ATM strike, atm_offset = ref − ATM) — nearest strike to the per-expiry reference (§4.1, test 2)."""
    if ref is None or not strikes:
        return None, None
    k = min(strikes, key=lambda s: (abs(s - ref), s))
    return k, ref - k


def pcr(legs: Sequence[Leg]) -> tuple[float | None, float | None]:
    """(PCR_OI, PCR_VOL) over the full requested chain, before Stage 2 (§3.1 exception)."""
    co = sum(x.oi or 0 for x in legs if x.kind == "CE")
    po = sum(x.oi or 0 for x in legs if x.kind == "PE")
    cv = sum(x.volume or 0 for x in legs if x.kind == "CE")
    pv = sum(x.volume or 0 for x in legs if x.kind == "PE")
    return safe_div(po, co), safe_div(pv, cv)


@dataclass(frozen=True, slots=True)
class MaxPain:
    price: float
    curvature: float | None  # (mean of neighbours' loss − min loss) / min loss: depth of the well
    flat: bool  # weak signal: the well has no depth
    label: str = "CONTEXT_ONLY"  # never a trigger or a gate (§4.7)


def max_pain(legs: Sequence[Leg], flat_frac: float) -> MaxPain | None:
    """§4.7 over the chain's strikes; a flat-bottomed curve is reported as weak (test 5, 22)."""
    calls = {x.strike: x.oi or 0.0 for x in legs if x.kind == "CE"}
    puts = {x.strike: x.oi or 0.0 for x in legs if x.kind == "PE"}
    ks = sorted(set(calls) | set(puts))
    if not ks or not (sum(calls.values()) + sum(puts.values())):
        return None
    loss = {
        s: sum(oi * max(0.0, s - k) for k, oi in calls.items()) + sum(oi * max(0.0, k - s) for k, oi in puts.items())
        for s in ks
    }
    i = min(range(len(ks)), key=lambda j: (loss[ks[j]], ks[j]))
    lo = loss[ks[i]]
    nb = [loss[ks[j]] for j in (i - 1, i + 1) if 0 <= j < len(ks)]
    curv = None if not nb else ((statistics.mean(nb) - lo) / lo if lo > 0 else math.inf)
    return MaxPain(ks[i], None if curv is None or math.isinf(curv) else curv, curv is not None and curv < flat_frac)


def parity_atm(legs: Sequence[Leg], r: float, t: float) -> ParityIv | None:
    """IV_atm measured like the history: CE and PE mids from ONE refresh, parity forward at K0 (§5.1)."""
    by: dict[float, dict[str, float]] = {}
    for x in legs:
        m = x.mid
        if m is not None:
            by.setdefault(x.strike, {})[x.kind] = m
    quotes = {k: (v["CE"], v["PE"]) for k, v in by.items() if "CE" in v and "PE" in v}
    return parity_iv(quotes, r, t)


def straddle_em(legs: Sequence[Leg], atm_k: float | None) -> float | None:
    """EM ≈ 1.25 × (ATM CE mid + ATM PE mid) (§5.5)."""
    if atm_k is None:
        return None
    m = {x.kind: x.mid for x in legs if x.strike == atm_k}
    c, p = m.get("CE"), m.get("PE")
    return None if c is None or p is None else 1.25 * (c + p)


def expected_move(
    ref: float | None, iv: float | None, t_years: float | None, hold_min: float | None, session_min: float
) -> tuple[float | None, float | None]:
    """(EM_to_expiry, EM_for_holding_period) — formula estimate; conventions in the module docstring."""
    if ref is None or iv is None:
        return None, None
    to_exp = None if t_years is None or t_years <= 0 else ref * iv * math.sqrt(t_years)
    hold = None
    if hold_min is not None and hold_min > 0 and session_min > 0:
        hold = ref * iv * math.sqrt(hold_min / session_min / TRADING_DAYS)
    return to_exp, hold


def realized_vol(closes: Sequence[float], bars_per_year: float) -> float | None:
    """§5.2 close-to-close RV, annualised; null below 3 returns."""
    if len(closes) < 4:
        return None
    rets = [math.log(b / a) for a, b in pairwise(closes) if a > 0 and b > 0]
    return annualised_rv(rets, bars_per_year)


def garman_klass_rv(bars: Sequence[tuple[float, float, float, float]], bars_per_year: float) -> float | None:
    """``rv_intraday`` (registry must_be_built): Garman–Klass from (o, h, l, c) 1-minute bars — range-based,
    never close-to-close, before VRP is trusted (opt_vrp_timing)."""
    terms = []
    for o, h, lo, c in bars:
        if min(o, h, lo, c) <= 0:
            continue
        terms.append(0.5 * math.log(h / lo) ** 2 - (2 * math.log(2) - 1) * math.log(c / o) ** 2)
    if len(terms) < 3:
        return None
    return math.sqrt(max(statistics.mean(terms), 0.0) * bars_per_year)


def vrp(iv_atm: float | None, rv: float | None) -> float | None:
    """``IV_atm − RV_recent`` in vol POINTS (the thresholds are in IV points, §5.3)."""
    return None if iv_atm is None or rv is None else (iv_atm - rv) * 100.0


@dataclass(frozen=True, slots=True)
class Ivp:
    ivp_own: float | None
    ivr_own: float | None
    ivp_vix: float | None
    used: float | None  # the reading the gate uses
    flags: tuple[str, ...]


def ivp_ivr(  # noqa: PLR0917
    iv_now: float | None,
    own: Sequence[float],
    vix_now: float | None,
    vix_hist: Sequence[float],
    min_days: int,
    disagree_pctile: float,
) -> Ivp:
    """§5.4 / §2.6: both windows published; VIX preferred when they disagree; unavailable → the gate fails."""
    flags: list[str] = []

    def pct(x: float | None, xs: Sequence[float]) -> float | None:
        if x is None or len(xs) < min_days:
            return None
        return 100.0 * sum(1 for v in xs if v < x) / len(xs)

    p_own = pct(iv_now, own)
    p_vix = pct(vix_now, vix_hist)
    r_own = None
    if p_own is not None and iv_now is not None and max(own) > min(own):
        r_own = 100.0 * (iv_now - min(own)) / (max(own) - min(own))
    used = p_own
    if p_own is not None and p_vix is not None and abs(p_own - p_vix) > disagree_pctile:
        flags.append("IVP_WINDOW_UNREPRESENTATIVE")
        used = p_vix
    if used is None:
        used = p_vix
    if used is None:
        flags.append("IVP_UNAVAILABLE")
    return Ivp(p_own, r_own, p_vix, used, tuple(flags))


@dataclass
class IvSpike:
    """IV_atm history over ``IV_SPIKE_MIN`` for the spike test of §5.6."""

    window_sec: float
    q: deque[tuple[float, float]] = field(default_factory=deque)

    def add(self, ts: float, iv: float | None) -> None:
        if iv is None:
            return
        self.q.append((ts, iv))
        while len(self.q) > 1 and ts - self.q[1][0] >= self.window_sec:
            self.q.popleft()

    def rise(self, now: float) -> float | None:
        if not self.q or now - self.q[0][0] < self.window_sec:
            return None
        return safe_div(self.q[-1][1] - self.q[0][1], self.q[0][1])


def iv_crush(  # noqa: PLR0917
    ivp: float | None,
    spike_rise: float | None,
    spike_pct: float,
    events_in_hold: bool | None,
    after_decay_time: bool | None,
    expiry_today: bool,
) -> tuple[bool | None, list[str]]:
    """§5.6 → (IV_CRUSH_RISK, flags). ``events_in_hold`` None = no event calendar configured: crush risk is
    unknown, which fails the gate while IVP > 70. True blocks; None blocks where the rule says so."""
    flags: list[str] = []
    risk: bool | None = False
    if events_in_hold is None:
        flags.append("EVENT_CALENDAR_MISSING")
        if ivp is None or ivp > 70:
            risk = None
    elif events_in_hold and (ivp is None or ivp > 60):
        risk = True
    if spike_rise is not None and spike_rise > spike_pct:
        flags.append("IV_SPIKE")
        risk = True
    if expiry_today:
        if after_decay_time is None:
            flags.append("EXPIRY_IV_DECAY_TIME_UNSET")
            risk = None if risk is False else risk
        elif after_decay_time:
            flags.append("EXPIRY_AFTERNOON_DECAY")
            risk = True
    if risk:
        flags.append("IV_CRUSH_RISK")
    return risk, flags


def events_in_hold(calendar: Mapping[str, Mapping[str, Any]] | None, now: dt.datetime, hold_min: float) -> bool | None:
    """§5.6: does a scheduled event's window [start, end] intersect [now, now + hold]? None = no calendar."""
    if calendar is None:
        return None
    end_hold = now + dt.timedelta(minutes=hold_min)
    for ev in calendar.values():
        d = dt.date.fromisoformat(str(ev["date"]))
        a = dt.datetime.combine(d, dt.time.fromisoformat(str(ev["start"])), now.tzinfo)
        b = dt.datetime.combine(d, dt.time.fromisoformat(str(ev.get("end") or ev["start"])), now.tzinfo)
        if a <= end_hold and now <= b:
            return True
    return False
