"""IV percentile and VRP percentile for the live gates (owner approval 2026-12-07 18:07).

Registry ``opt_iv_percentile_entry``: ``effective_ivp`` = the ATM IV's percentile over the last ``IVP_WINDOW_D``
(252) sessions, or India VIX's percentile when the two disagree by more than ``VIX_DISAGREE_PCTILE`` (25)
(``engine.opt.vol.ivp_ivr``, Options §2.6 / §5.4). At or above ``IVP_BLOCK`` (80) new long premium is blocked,
except jump-driven strategies (``guards.JUMP_DRIVEN``).

Registry ``opt_vrp_timing``: VRP = IV_atm − RV_intraday (Garman–Klass on the session's 1-minute bars,
annualised), in vol points; its percentile over ``VRP_LOOKBACK_D`` (252) sessions of the same quantity, each
session's ATM IV (``iv_history_atm``, the 8-year backfill) less that session's own Garman–Klass RV
(``candles_1m`` SPOT). At or above ``VRP_BLOCK_PCTILE`` (75) the size is halved (``engine.risk.regime``).

History is read once at start (the live view's static load); the live reading is pure arithmetic on what the
desks already publish (ATM IV from the Options desk, VIX from the data socket, today's 1-minute bars).
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.opt.vol import garman_klass_rv, ivp_ivr

__all__ = ["BARS_PER_YEAR", "VolGate", "load_vol_history", "pct_points"]

BARS_PER_YEAR = 375 * 252  # 1-minute bars in a 09:15-15:30 session x trading days
MIN_DAYS = 60  # a percentile needs at least this many sessions (else null: the gate fails closed)
MIN_RV_BARS = 15  # an intraday RV needs this many 1-minute bars


def pct_points(iv: float | None) -> float | None:
    """IV as vol points (14.5), whether stored as a fraction (0.145) or already in points."""
    if iv is None:
        return None
    v = float(iv)
    return v * 100.0 if v < 3.0 else v


def load_vol_history(conn: Any, day: dt.date, window: int = 252) -> dict[str, list[float]]:
    """The last ``window`` sessions before ``day``: ATM IV (points), India VIX closes, and VRP (points)."""
    rows = conn.execute(
        "SELECT trade_date, atm_iv FROM galadriel.iv_history_atm WHERE trade_date < %s "
        "ORDER BY trade_date DESC LIMIT %s",
        (day, window),
    ).fetchall()
    iv = {r[0]: pct_points(float(r[1])) for r in rows if r[1] is not None}
    vix = [
        float(r[0])
        for r in conn.execute(
            "SELECT close FROM galadriel.candles_daily WHERE instrument = 'VIX' AND trade_date < %s "
            "ORDER BY trade_date DESC LIMIT %s",
            (day, window),
        ).fetchall()
    ]
    bars: dict[dt.date, list[tuple[float, float, float, float]]] = defaultdict(list)
    if iv:
        for d, o, h, lo, c in conn.execute(
            "SELECT session_date, open, high, low, close FROM galadriel.candles_1m "
            "WHERE instrument = 'SPOT' AND session_date = ANY(%s) ORDER BY ts",
            (list(iv),),
        ).fetchall():
            bars[d].append((float(o), float(h), float(lo), float(c)))
    vrp = []
    for d, v in iv.items():
        b = bars.get(d) or []
        rv = garman_klass_rv(b, BARS_PER_YEAR) if len(b) >= MIN_RV_BARS else None
        if v is not None and rv is not None:
            vrp.append(v - rv * 100.0)
    return {"iv": [v for v in iv.values() if v is not None], "vix": vix, "vrp": vrp}


def _rank(x: float | None, xs: Sequence[float]) -> float | None:
    if x is None or len(xs) < MIN_DAYS:
        return None
    return 100.0 * sum(1 for v in xs if v < x) / len(xs)


@dataclass
class VolGate:
    """The live readings: ``effective_ivp``, ``vrp``, ``vrp_pctile`` and what they were built from."""

    hist: Mapping[str, Sequence[float]]
    disagree_pctile: float = 25.0
    last: dict[str, Any] = field(default_factory=dict)

    def read(
        self, iv_atm: float | None, vix: float | None, bars: Sequence[tuple[float, float, float, float]]
    ) -> dict[str, Any]:
        iv = pct_points(iv_atm)
        r = ivp_ivr(iv, list(self.hist.get("iv") or []), vix, list(self.hist.get("vix") or []), MIN_DAYS,
                    self.disagree_pctile)  # fmt: skip
        rv = garman_klass_rv(bars, BARS_PER_YEAR) if len(bars) >= MIN_RV_BARS else None
        vrp = None if iv is None or rv is None else iv - rv * 100.0
        self.last = {
            "effective_ivp": None if r.used is None else round(r.used, 1),
            "ivp_own": None if r.ivp_own is None else round(r.ivp_own, 1),
            "ivp_vix": None if r.ivp_vix is None else round(r.ivp_vix, 1),
            "iv_atm_pts": None if iv is None else round(iv, 2),
            "vix": vix,
            "rv_intraday_pts": None if rv is None else round(rv * 100.0, 2),
            "vrp_pts": None if vrp is None else round(vrp, 2),
            "vrp_pctile": None if (p := _rank(vrp, list(self.hist.get("vrp") or []))) is None else round(p, 1),
            "flags": list(r.flags),
            "history_days": {k: len(v) for k, v in self.hist.items()},
        }
        return self.last
