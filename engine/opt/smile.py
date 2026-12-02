"""The smile, its residuals, IV walls and skew context (Options §4.12, §3.3 IV-outlier stage).

Per expiry, over the filtered chain: ``σ̂(k) = a + b·k + c·k²`` in log-moneyness ``k = ln(K/F)``, fitted
robustly (Huber IRLS, weights = vega). CE and PE at one strike are the same quantity by put-call parity;
a pair that disagrees by more than ``PCP_IV_TOL`` vol points is ``PARITY_BREAK`` and kept out of walls.
Residuals are standardised by 1.4826 × MAD (robust σ) and EWMA-smoothed per strike.

An IV wall is a **persistent** deviation with real OI behind it; a transient bump is never a wall and
never a confluence family (§4.12.6). Below ``SMILE_MIN_STRIKES`` valid strikes or above
``SMILE_MAX_RMSE`` the fit is not trusted: every IV-wall output is null, flag ``SMILE_UNFIT``.
"""

from __future__ import annotations

import math
import statistics
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.opt.chain import Leg

__all__ = ["IvWall", "SmileFit", "SmileTracker", "fit_smile", "rr_bf_25", "vex"]

VOL_PT = 0.01  # one vol point, in decimal IV


@dataclass(frozen=True, slots=True)
class SmileFit:
    a: float
    b: float
    c: float
    rmse_pts: float  # vol points
    n: int
    residual: Mapping[float, float]  # strike -> ε, vol points
    z: Mapping[float, float | None]  # strike -> z_ε
    parity_break: frozenset[float]

    def iv_at(self, k_log: float) -> float:
        return self.a + self.b * k_log + self.c * k_log * k_log


def _solve3(m: list[list[float]], v: list[float]) -> list[float] | None:
    """3×3 linear solve by Gaussian elimination with partial pivoting."""
    a = [[*row, v[i]] for i, row in enumerate(m)]
    for i in range(3):
        p = max(range(i, 3), key=lambda r: abs(a[r][i]))
        if abs(a[p][i]) < 1e-18:
            return None
        a[i], a[p] = a[p], a[i]
        for r in range(i + 1, 3):
            f = a[r][i] / a[i][i]
            for c in range(i, 4):
                a[r][c] -= f * a[i][c]
    x = [0.0] * 3
    for i in (2, 1, 0):
        x[i] = (a[i][3] - sum(a[i][c] * x[c] for c in range(i + 1, 3))) / a[i][i]
    return x


def _wls(ks: Sequence[float], ys: Sequence[float], ws: Sequence[float]) -> list[float] | None:
    s = [[0.0] * 3 for _ in range(3)]
    t = [0.0] * 3
    for k, y, w in zip(ks, ys, ws, strict=True):
        basis = (1.0, k, k * k)
        for i in range(3):
            t[i] += w * basis[i] * y
            for j in range(3):
                s[i][j] += w * basis[i] * basis[j]
    return _solve3(s, t)


def fit_smile(  # noqa: PLR0917
    legs: Sequence[Leg], forward: float | None, min_strikes: int, max_rmse_pts: float, pcp_tol_pts: float,
    huber_c: float = 1.345, iters: int = 10,
) -> tuple[SmileFit | None, list[str]]:  # fmt: skip
    """Robust quadratic smile on strike-level IVs (CE/PE averaged where both exist and agree)."""
    if forward is None or forward <= 0:
        return None, ["SMILE_UNFIT"]
    by: dict[float, dict[str, Leg]] = {}
    for x in legs:
        if x.iv is not None and x.vega is not None and x.vega > 0:
            by.setdefault(x.strike, {})[x.kind] = x
    pts: list[tuple[float, float, float]] = []  # (k_log, iv, weight)
    pbreak: set[float] = set()
    for k, d in by.items():
        ivs = [d[t].iv for t in ("CE", "PE") if t in d]
        if len(ivs) == 2 and abs(ivs[0] - ivs[1]) / VOL_PT > pcp_tol_pts:  # type: ignore[operator]
            pbreak.add(k)
        iv = statistics.mean(v for v in ivs if v is not None)
        wt = statistics.mean(d[t].vega or 0.0 for t in d)
        pts.append((math.log(k / forward), iv, wt))
    if len(pts) < min_strikes:
        return None, ["SMILE_UNFIT"]
    ks, ys, w0 = [p[0] for p in pts], [p[1] for p in pts], [p[2] for p in pts]
    w = list(w0)
    coef = _wls(ks, ys, w)
    for _ in range(iters):
        if coef is None:
            return None, ["SMILE_UNFIT"]
        res = [y - (coef[0] + coef[1] * k + coef[2] * k * k) for k, y in zip(ks, ys, strict=True)]
        mad = statistics.median(abs(r) for r in res) * 1.4826 or 1e-12
        w = [wi * (1.0 if abs(r) <= huber_c * mad else huber_c * mad / abs(r)) for wi, r in zip(w0, res, strict=True)]
        coef = _wls(ks, ys, w)
    if coef is None:
        return None, ["SMILE_UNFIT"]
    res = [(y - (coef[0] + coef[1] * k + coef[2] * k * k)) / VOL_PT for k, y in zip(ks, ys, strict=True)]
    rmse = math.sqrt(sum(r * r for r in res) / len(res))
    mad = 1.4826 * statistics.median(abs(r) for r in res)
    strikes = [p[0] for p in pts]
    kk = [forward * math.exp(k) for k in strikes]
    resid = {round(k, 6): r for k, r in zip(kk, res, strict=True)}
    z = {k: (None if mad == 0 else r / mad) for k, r in resid.items()}
    fit = SmileFit(coef[0], coef[1], coef[2], rmse, len(pts), resid, z, frozenset(pbreak))
    if rmse > max_rmse_pts:
        return fit, ["SMILE_UNFIT"]
    return fit, []


@dataclass(frozen=True, slots=True)
class IvWall:
    strike: float
    kind: str  # IV_DEMAND_WALL | IV_SUPPLY_WALL
    z_bar: float
    strength: float


@dataclass
class SmileTracker:
    """EWMA of z_ε per strike and its sign persistence, for walls and the §3.3 outlier exception."""

    halflife_sec: float
    persist_sec: float
    persist_frac: float
    zbar: dict[float, tuple[float, float]] = field(default_factory=dict)  # strike -> (value, ts)
    signs: dict[float, deque[tuple[float, int]]] = field(default_factory=dict)

    def update(self, z: Mapping[float, float | None], ts: float) -> None:
        for k, v in z.items():
            if v is None:
                continue
            prev = self.zbar.get(k)
            if prev is None:
                self.zbar[k] = (v, ts)
            else:
                a = 1 - math.exp(-math.log(2) * max(ts - prev[1], 0.0) / self.halflife_sec)
                self.zbar[k] = (prev[0] + a * (v - prev[0]), ts)
            d = self.signs.setdefault(k, deque())
            d.append((ts, 1 if v > 0 else -1 if v < 0 else 0))
            while d and ts - d[0][0] > self.persist_sec:
                d.popleft()

    def persistent(self, k: float, now: float) -> bool:
        """Sign unchanged in ≥ IV_WALL_PERSIST_FRAC of refreshes over IV_WALL_PERSIST_MIN (window covered)."""
        d = self.signs.get(k)
        if not d or now - d[0][0] < self.persist_sec * 0.9:
            return False
        last = d[-1][1]
        return last != 0 and sum(1 for _, s in d if s == last) / len(d) >= self.persist_frac

    def walls(  # noqa: PLR0917
        self, fit: SmileFit | None, oi_share: Mapping[float, float], oi_norm: Mapping[float, float],
        prox: Mapping[float, float], wall_z: float, min_share: float, now: float,
    ) -> list[IvWall]:  # fmt: skip
        if fit is None:
            return []
        out = []
        for k, (zb, _) in self.zbar.items():
            if k in fit.parity_break or abs(zb) < wall_z or not self.persistent(k, now):
                continue
            if oi_share.get(k, 0.0) < min_share:
                continue
            strength = min(abs(zb) / 4, 1.0) * oi_norm.get(k, 0.0) * prox.get(k, 0.0)
            out.append(IvWall(k, "IV_DEMAND_WALL" if zb > 0 else "IV_SUPPLY_WALL", zb, strength))
        return sorted(out, key=lambda w: -w.strength)


def rr_bf_25(legs: Sequence[Leg], iv_atm: float | None) -> tuple[float | None, float | None]:
    """(RR25, BF25) in vol points, from the strikes whose |delta| is nearest 0.25 on each side."""
    ce = [x for x in legs if x.kind == "CE" and x.delta is not None and x.iv is not None]
    pe = [x for x in legs if x.kind == "PE" and x.delta is not None and x.iv is not None]
    if not ce or not pe:
        return None, None
    c = min(ce, key=lambda x: abs(abs(x.delta) - 0.25))  # type: ignore[arg-type]
    p = min(pe, key=lambda x: abs(abs(x.delta) - 0.25))  # type: ignore[arg-type]
    if c.iv is None or p.iv is None:
        return None, None
    rr = (c.iv - p.iv) / VOL_PT
    bf = None if iv_atm is None else ((c.iv + p.iv) / 2 - iv_atm) / VOL_PT
    return rr, bf


def vex(vega_per_pt: float | None, q_w: float | None, lot: int | None) -> float | None:
    """₹ writers lose per one vol-point rise at the strike: vega × Q_w × LOT (§4.12.4)."""
    if vega_per_pt is None or q_w is None or lot is None:
        return None
    return vega_per_pt * q_w * lot
