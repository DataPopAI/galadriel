"""Option-chain cleaning for the evidence layer (owner 2026-12-21 01:30): what the system reads from the chain and how
its noise is removed. Display / recording only — no gate reads it until live grading has shown it predicts.

What is read, per strike within ``BAND`` of the spot (both sides):
* OI on EXCHANGE UPDATES only. The exchange publishes OI in batches; between batches the ~3-second polls repeat the
  same number, so a poll-to-poll difference is a false zero and the next is a jump. A change is recorded only when
  the value itself changes (``updates``), and the cadence of those updates is measured (``cadence_sec``).
* Mid price = (bid + ask) / 2, only when the spread is ≤ ``MAX_SPREAD_PCT`` of the mid (stale / illiquid strikes out).
* IV: one smile per snapshot — a quadratic in log-moneyness fitted to the out-of-the-money IVs (puts below the
  forward, calls above), so one bad strike cannot move a reading; ATM IV and the 25-delta-like risk reversal (IV at
  +1 σ moneyness minus IV at −1 σ) come from the fit, then an EWMA (half-life ``EWMA_HALF_SEC``).
* Spikes: a Hampel filter (median ± 3 MAD of the last ``HAMPEL_N`` values) on the fitted ATM IV. OI is NOT
  Hampel-filtered — a real wall change is exactly an outlier; an OI value is a glitch only when it is ≤ 0 or moves
  more than ``OI_GLITCH_FRAC`` of the strike's OI in one exchange update.
* Persistence: an OI change "counts" only when, over ``CHG_WINDOW_SEC``, it is ≥ ``Z_MIN`` robust z against that
  strike's own recent update sizes AND it is made of ≥ ``PERSIST_UPDATES`` updates in the same direction.
* Who acted: OI ↑ with the mid ↓ = WRITING (the wall strengthens); OI ↓ with the mid ↑ = COVERING (it weakens);
  OI ↑ with the mid ↑ = BUYING; OI ↓ with the mid ↓ = LONG UNWINDING.
* Strikes are read together with their neighbours (± one strike step), never alone.
* Look-ahead: a reading is stamped with its snapshot time; the battle engine asks for the state at or before a time.
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
import statistics
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["BAND", "ChainCleaner", "hampel_ok", "robust_z"]

BAND = 0.03  # strikes within ±3 % of the spot
MAX_SPREAD_PCT = 5.0  # a mid is used only when the spread is ≤ 5 % of it
EWMA_HALF_SEC = 180.0  # smoothing of the fitted ATM IV and risk reversal
HAMPEL_N = 20  # the rolling window of the spike filter
CHG_WINDOW_SEC = 300.0  # OI change is judged over 5 minutes
Z_MIN = 2.0  # robust z of that change against the strike's own update sizes
PERSIST_UPDATES = 2  # made of ≥ 2 exchange updates in the same direction
KEEP_SEC = 3600.0  # history kept per strike
OI_GLITCH_FRAC = 0.5  # one update moving OI by more than half of it is a data glitch


def robust_z(x: float, hist: Sequence[float]) -> float | None:
    """x against the median / 1.4826·MAD of ``hist`` (None with fewer than 5 values or no spread)."""
    if len(hist) < 5:
        return None
    med = statistics.median(hist)
    mad = 1.4826 * statistics.median([abs(h - med) for h in hist])
    return None if mad <= 0 else (x - med) / mad


def hampel_ok(x: float, hist: Sequence[float], k: float = 3.0) -> bool:
    """Whether x is not a spike: within median ± k·1.4826·MAD of the recent values (True with too few values)."""
    if len(hist) < 5:
        return True
    med = statistics.median(hist)
    mad = 1.4826 * statistics.median([abs(h - med) for h in hist])
    return mad <= 0 or abs(x - med) <= k * mad


def _fit_smile(pts: Sequence[tuple[float, float]]) -> tuple[float, float, float] | None:
    """Least-squares quadratic iv = a + b·m + c·m² over (m, iv) points (m = log-moneyness); None with < 4 points."""
    if len(pts) < 4:
        return None
    n = len(pts)
    sx = [sum(m**k for m, _ in pts) for k in range(5)]
    sy = [sum(iv * m**k for m, iv in pts) for k in range(3)]
    a_ = [[sx[0], sx[1], sx[2]], [sx[1], sx[2], sx[3]], [sx[2], sx[3], sx[4]]]
    b_ = [sy[0], sy[1], sy[2]]
    try:  # 3x3 solve by Cramer's rule (no numpy needed here)

        def det(m: list[list[float]]) -> float:
            a0 = m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
            a1 = m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            a2 = m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
            return a0 - a1 + a2

        d = det(a_)
        if abs(d) < 1e-18 or n < 4:
            return None
        sol = []
        for col in range(3):
            m = [row[:] for row in a_]
            for r in range(3):
                m[r][col] = b_[r]
            sol.append(det(m) / d)
        return sol[0], sol[1], sol[2]
    except (ArithmeticError, ValueError):
        return None


class ChainCleaner:
    """Fed every chain snapshot; keeps clean per-strike OI-update histories and a smoothed smile."""

    def __init__(self) -> None:
        self.oi: dict[tuple[float, str], deque[tuple[dt.datetime, float, float | None]]] = {}
        self.last_oi: dict[tuple[float, str], float] = {}
        self.upd_sizes: dict[tuple[float, str], deque[float]] = {}
        self.upd_times: deque[dt.datetime] = deque(maxlen=200)
        self.iv_hist: deque[float] = deque(maxlen=HAMPEL_N)
        self.atm_iv: float | None = None
        self.rr: float | None = None
        self.t_last: dt.datetime | None = None
        self.spot: float | None = None
        self.step = 50.0
        self.smile: tuple[float, float, float] | None = None
        self.rejected = {"spread": 0, "spike": 0}

    @property
    def cadence_sec(self) -> float | None:
        """Median seconds between exchange OI updates (measured, not assumed)."""
        ts = sorted(set(self.upd_times))
        gaps = [(b - a).total_seconds() for a, b in itertools.pairwise(ts) if (b - a).total_seconds() > 1]
        return None if len(gaps) < 3 else round(statistics.median(gaps), 1)

    def update(self, now: dt.datetime, rows: Sequence[Mapping[str, Any]], spot: float | None) -> None:
        if not rows or spot is None or spot <= 0:
            return
        self.spot = spot
        ks = sorted({float(r["strike"]) for r in rows if r.get("strike") is not None})
        steps = [b - a for a, b in itertools.pairwise(ks) if b > a]
        self.step = min(steps) if steps else 50.0
        pts: list[tuple[float, float]] = []
        for r in rows:
            k, kind = r.get("strike"), str(r.get("type") or "")
            if k is None or kind not in ("CE", "PE") or abs(float(k) - spot) > BAND * spot:
                continue
            k = float(k)
            key = (k, kind)
            bid, ask = r.get("bid"), r.get("ask")
            mid = None
            if bid is not None and ask is not None and float(bid) > 0 and float(ask) >= float(bid):
                m = (float(bid) + float(ask)) / 2
                if m > 0 and (float(ask) - float(bid)) / m * 100 <= MAX_SPREAD_PCT:
                    mid = m
                else:
                    self.rejected["spread"] += 1
            oi = r.get("oi")
            if oi is not None:
                oi = float(oi)
                prev = self.last_oi.get(key)
                if prev is None or oi != prev:
                    hist = self.oi.setdefault(key, deque())
                    sizes = self.upd_sizes.setdefault(key, deque(maxlen=HAMPEL_N))
                    if prev is not None:
                        chg = oi - prev
                        if oi <= 0 or abs(chg) > OI_GLITCH_FRAC * prev:
                            self.rejected["spike"] += 1  # a glitch: neither recorded nor allowed to move the baseline
                            continue
                        sizes.append(chg)
                        self.upd_times.append(now)
                    hist.append((now, oi, mid))
                    self.last_oi[key] = oi
                    while hist and (now - hist[0][0]).total_seconds() > KEEP_SEC:
                        hist.popleft()
            iv = r.get("iv")
            if iv is not None and float(iv) > 0:
                ivf = float(iv) / 100 if float(iv) > 3 else float(iv)
                otm = (kind == "PE" and k <= spot) or (kind == "CE" and k >= spot)
                if otm:
                    pts.append((math.log(k / spot), ivf))
        fit = _fit_smile(pts)
        if fit is not None:
            a, b, c = fit
            atm = a
            sig_m = max(0.002, atm * math.sqrt(1 / 365))  # ~one day's 1-σ log move
            rr = (b * sig_m + c * sig_m**2) - (-b * sig_m + c * sig_m**2)
            if 0.01 < atm < 2.0 and hampel_ok(atm, list(self.iv_hist)):
                self.iv_hist.append(atm)
                if self.atm_iv is None or self.t_last is None:
                    self.atm_iv, self.rr = atm, rr
                else:
                    w = 1 - 0.5 ** (max(0.0, (now - self.t_last).total_seconds()) / EWMA_HALF_SEC)
                    self.atm_iv += w * (atm - self.atm_iv)
                    self.rr = (self.rr or 0.0) + w * (rr - (self.rr or 0.0))
                self.smile = fit
            else:
                self.rejected["spike"] += 1
        self.t_last = now

    def strike_flow(self, k: float, kind: str, now: dt.datetime) -> dict[str, Any]:
        """OI change over the last CHG_WINDOW_SEC at strike ``k`` and its neighbours (± one step), with its robust z,
        persistence and who acted. Only snapshots at or before ``now`` are read."""
        tot, n_same, z_vals, mids = 0.0, 0, [], []
        for kk in (k - self.step, k, k + self.step):
            hist = [h for h in self.oi.get((kk, kind), ()) if h[0] <= now]
            win = [h for h in hist if (now - h[0]).total_seconds() <= CHG_WINDOW_SEC]
            before = [h for h in hist if (now - h[0]).total_seconds() > CHG_WINDOW_SEC]
            if not win:
                continue
            base = before[-1] if before else win[0]
            chg = win[-1][1] - base[1]
            tot += chg
            steps = [b[1] - a[1] for a, b in zip([base, *win], win, strict=False) if b[1] != a[1]]
            n_same = max(n_same, sum(1 for s in steps if s * chg > 0))
            z = robust_z(chg, list(self.upd_sizes.get((kk, kind), ())))
            if z is not None:
                z_vals.append(z)
            if base[2] is not None and win[-1][2] is not None:
                mids.append(win[-1][2] - base[2])
        z = max(z_vals, key=abs) if z_vals else None
        counts = z is not None and abs(z) >= Z_MIN and n_same >= PERSIST_UPDATES
        dmid = statistics.fmean(mids) if mids else None
        who = None
        if counts and dmid is not None:
            who = ("WRITING" if dmid < 0 else "BUYING") if tot > 0 else ("COVERING" if dmid > 0 else "LONG_UNWINDING")
        return {"strike": k, "type": kind, "oi_chg": round(tot), "z": None if z is None else round(z, 2),
                "updates": n_same, "counts": counts, "who": who}  # fmt: skip

    def summary(self) -> dict[str, Any]:
        return {"atm_iv": None if self.atm_iv is None else round(self.atm_iv * 100, 2),
                "rr": None if self.rr is None else round(self.rr * 100, 3), "cadence_sec": self.cadence_sec,
                "strikes": len(self.oi), "rejected": dict(self.rejected),
                "t": None if self.t_last is None else self.t_last.isoformat()}  # fmt: skip
