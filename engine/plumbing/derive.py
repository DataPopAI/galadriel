"""Archive derivations and the free retrospective tests (BUILD_PLAN 5.3 and 5.5; MASTER_PROMPT_NOTES M3).

Pure functions over stored 1-minute bars, one list per session (never across the overnight gap):
``Bar1 = (minute_index, open, high, low, close, volume)`` with prices in points.

5.3 tables (Execution §6.2B.1.1 step 8 loads them at START; each absent table is IMMATURE):
* ``er_tod_table`` — ER at each minute of the session over the trailing sessions (Indicators §6.7.1);
* ``session_atr`` — closing Wilder ATR(opt.ATR_PERIOD) on 1-minute bars, per session;
* ``swings`` / ``move_population`` — ATR-scaled ZigZag legs (Execution §15.2) → the ``u9`` population;
* ``pullback_lr`` — pullback depth likelihood ratio f_cont(d) / f_rev(d) (Execution §15.5);
* ``trend_hazard`` — h(n) by trend-age decile (Execution §15.7).

5.5 tests: ``seas_momentum_test`` (registry ``seas_intraday_momentum``) and the LR / hazard verdicts that
decide ``w_depth`` and ``w_maturity`` for ``exit_trend_continuation``. Each returns a written result.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from engine.core.stats import percentile_rank, spearman_rho
from engine.exe.swing import ZigZag
from engine.ind.auction import efficiency_ratio
from engine.opt.atr import WilderAtr
from engine.strat.research import t_sf

__all__ = [
    "Bar1",
    "er_tod_table",
    "move_population",
    "pullback_lr",
    "seas_momentum_test",
    "session_atr",
    "swings",
    "trend_episodes",
    "trend_hazard",
]

Bar1 = tuple[int, float, float, float, float, float]  # minute index, o, h, l, c, volume


# --- 5.3: ER by time of day, ATR -----------------------------------------------------------------


def _atr_path(bars: Sequence[Bar1], period: int) -> list[float | None]:
    """Causal Wilder ATR after each bar (null until warm)."""
    a = WilderAtr(period)
    return [a.update(b[2], b[3], b[4]) for b in bars]


def session_atr(bars: Sequence[Bar1], period: int) -> float | None:
    """The session's closing 1-minute ATR."""
    p = _atr_path(bars, period)
    return p[-1] if p else None


def er_tod_table(
    sessions: Sequence[Sequence[Bar1]], n: int, atr_period: int, path_mult: float, net_mult: float
) -> dict[int, list[float]]:
    """Minute index → the ER observed at that minute in each session (guarded ERs that are null are skipped).

    Causal: each ER uses that session's ATR as it stood at that bar, exactly as the live desk computes it.
    """
    out: dict[int, list[float]] = {}
    for bars in sessions:
        atr = _atr_path(bars, atr_period)
        closes: list[float] = []
        for b, a in zip(bars, atr, strict=True):
            closes.append(b[4])
            er, _ = efficiency_ratio(closes, n, a, path_mult, net_mult)
            if er is not None:
                out.setdefault(int(b[0]), []).append(er)
    return out


# --- swings (Execution §15.2) --------------------------------------------------------------------


@dataclass(frozen=True)
class Leg:
    kind: str  # HIGH | LOW: the swing that ENDS the leg
    price: float
    idx: int  # minute index of the swing bar
    confirmed_idx: int


def swings(bars: Sequence[Bar1], mult: float, atr_win: int, tf_min: int) -> list[Leg]:
    """Confirmed swings of one session: ZigZag on 1-minute bars with threshold mult · ATR(atr_win) on tf_min bars."""
    zz = ZigZag(mult)
    atr = WilderAtr(atr_win)
    bucket: list[Bar1] = []
    out: list[Leg] = []
    for b in bars:
        if bucket and b[0] // tf_min != bucket[0][0] // tf_min:
            atr.update(max(x[2] for x in bucket), min(x[3] for x in bucket), bucket[-1][4])
            bucket = []
        bucket.append(b)
        s = zz.update(int(b[0]), b[2], b[3], atr.value)
        if s is not None:
            out.append(Leg(s.kind, s.price, int(s.bar_ts), int(b[0])))
    return out


def move_population(sessions: Sequence[Sequence[Leg]]) -> list[float]:
    """Completed move sizes (points between consecutive confirmed swings) — the ``u9`` population."""
    return [abs(b.price - a.price) for legs in sessions for a, b in pairwise(legs)]


# --- pullback depth LR (§15.5) -------------------------------------------------------------------


def _pullbacks(legs: Sequence[Leg]) -> list[tuple[float, bool]]:
    """(depth, continued) for every pullback inside an established trend.

    Uptrend at a swing high H_k: H_k > H_{k-1} and the low between them L_k > L_{k-1}. The pullback is
    H_k → L_{k+1}; impulse = H_k − L_k; depth = (H_k − L_{k+1}) / impulse. Continued when L_{k+1} > L_k
    and the next high H_{k+1} > H_k; reversed otherwise. Mirror for downtrends. Labels use later swings
    — that is the point of an archive measurement; the live desk only reads the resulting table.
    """
    hs = [x for x in legs if x.kind == "HIGH"]
    ls = [x for x in legs if x.kind == "LOW"]
    out: list[tuple[float, bool]] = []
    for up, ext, opp in ((True, hs, ls), (False, ls, hs)):
        for k in range(1, len(ext) - 1):
            e_prev, e_k, e_next = ext[k - 1], ext[k], ext[k + 1]
            o_k = next((o for o in reversed(opp) if e_prev.idx < o.idx < e_k.idx), None)
            o_prev = next((o for o in reversed(opp) if o.idx < e_prev.idx), None)
            o_next = next((o for o in opp if e_k.idx < o.idx < e_next.idx), None)
            if o_k is None or o_prev is None or o_next is None:
                continue
            sgn = 1 if up else -1
            in_trend = (e_k.price - e_prev.price) * sgn > 0 and (o_k.price - o_prev.price) * sgn > 0
            impulse = (e_k.price - o_k.price) * sgn
            if not in_trend or impulse <= 0:
                continue
            depth = (e_k.price - o_next.price) * sgn / impulse
            cont = (o_next.price - o_k.price) * sgn > 0 and (e_next.price - e_k.price) * sgn > 0
            out.append((depth, cont))
    return out


def _chi2_sf(x: float, k: int) -> float:
    """Upper tail of chi-square with k dof (regularized gamma via series / continued fraction)."""
    if x <= 0:
        return 1.0
    a, z = k / 2.0, x / 2.0
    if z < a + 1:
        term = s = 1.0 / a
        n = a
        for _ in range(500):
            n += 1
            term *= z / n
            s += term
            if term < s * 1e-14:
                break
        return 1.0 - s * math.exp(-z + a * math.log(z) - math.lgamma(a))
    b, c, d = z + 1 - a, 1e300, 1 / (z + 1 - a)
    h = d
    for i in range(1, 500):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = 1 / (d if abs(d) > 1e-300 else 1e-300)
        c = b + an / c if abs(b + an / c) > 1e-300 else 1e-300
        h *= d * c
        if abs(d * c - 1) < 1e-14:
            break
    return math.exp(-z + a * math.log(z) - math.lgamma(a)) * h


def pullback_lr(sessions: Sequence[Sequence[Leg]], edges: Sequence[float]) -> dict[str, Any]:
    """LR(d) = f_cont(d)/f_rev(d) per depth bin (+1 smoothing), with a chi-square independence test.

    Verdict UNINFORMATIVE (→ w_depth = 0) unless the bins separate at p < 0.05 (§15.5: "if the measured
    LR sits near 1.0 across the whole range, set w_depth = 0 and say so")."""
    pbs = [p for legs in sessions for p in _pullbacks(legs)]
    nb = len(edges) - 1
    cont, rev = [0] * nb, [0] * nb
    for d, c in pbs:
        for i in range(nb):
            if edges[i] <= d < edges[i + 1]:
                (cont if c else rev)[i] += 1
                break
    nc, nr = sum(cont), sum(rev)
    rows = []
    for i in range(nb):
        fc = (cont[i] + 1) / (nc + nb)
        fr = (rev[i] + 1) / (nr + nb)
        rows.append({"lo": edges[i], "hi": edges[i + 1], "n_cont": cont[i], "n_rev": rev[i], "lr": fc / fr})
    chi2, dof = 0.0, 0
    tot = nc + nr
    for i in range(nb):
        col = cont[i] + rev[i]
        if col == 0 or tot == 0:
            continue
        dof += 1
        for obs, rt in ((cont[i], nc), (rev[i], nr)):
            exp = col * rt / tot
            if exp > 0:
                chi2 += (obs - exp) ** 2 / exp
    dof = max(dof - 1, 1)
    p = _chi2_sf(chi2, dof) if nc and nr else None
    informative = p is not None and p < 0.05 and nc >= 30 and nr >= 30
    return {
        "pullbacks": len(pbs),
        "continued": nc,
        "reversed": nr,
        "bins": rows,
        "chi2": chi2,
        "dof": dof,
        "p": p,
        "verdict": "INFORMATIVE" if informative else "UNINFORMATIVE",
        "w_depth": None if informative else 0.0,
    }


# --- trend hazard (§15.7) ------------------------------------------------------------------------


def trend_episodes(legs: Sequence[Leg], last_idx: int) -> list[tuple[int, bool]]:
    """(age in bars, ended) per trend episode. A trend starts when two rising highs and two rising lows are
    confirmed (mirror for down) and ends at the swing confirmation that breaks the pattern; an episode
    alive at the session end is censored (ended = False)."""
    eps: list[tuple[int, bool]] = []
    state, start = "UNDEFINED", 0
    hs: list[Leg] = []
    ls: list[Leg] = []
    for leg in legs:
        (hs if leg.kind == "HIGH" else ls).append(leg)
        new = "UNDEFINED"
        if len(hs) >= 2 and len(ls) >= 2:
            if hs[-1].price > hs[-2].price and ls[-1].price > ls[-2].price:
                new = "UP"
            elif hs[-1].price < hs[-2].price and ls[-1].price < ls[-2].price:
                new = "DOWN"
        if new != state:
            if state != "UNDEFINED":
                eps.append((leg.confirmed_idx - start, True))
            state, start = new, leg.confirmed_idx
    if state != "UNDEFINED":
        eps.append((last_idx - start, False))
    return [(a, e) for a, e in eps if a > 0]


def trend_hazard(episodes: Sequence[tuple[int, bool]], deciles: int = 10) -> dict[str, Any]:
    """h(n) = P(trend ends at bar n+1 | survived n), pooled by age decile (bounds from the ended-episode ages).

    Verdict by Spearman ρ of h across deciles: |ρ| < 0.6 → FLAT (w_maturity = 0), else INCREASING /
    DECREASING."""
    ended = sorted(a for a, e in episodes if e)
    if len(ended) < 30:
        return {"episodes": len(episodes), "ended": len(ended), "verdict": "TOO_FEW", "w_maturity": 0.0, "table": []}
    bounds = sorted({ended[min(len(ended) - 1, math.floor(q * len(ended) / deciles))] for q in range(deciles)})
    bounds.append(max(a for a, _ in episodes) + 1)
    table: list[dict[str, Any]] = []
    for lo, hi in pairwise(bounds):
        at_risk = ends = 0
        for a, e in episodes:
            # bars n in [lo, hi) survived by this episode, and whether it ended inside the band
            at_risk += max(0, min(a, hi) - lo)
            ends += 1 if e and lo <= a < hi else 0
        table.append({"age_lo": lo, "age_hi": hi, "at_risk_bars": at_risk, "ends": ends,
                      "h": ends / at_risk if at_risk else None})  # fmt: skip
    hs = [float(r["h"]) for r in table if r["h"] is not None]
    mids = [(float(r["age_lo"]) + float(r["age_hi"])) / 2 for r in table if r["h"] is not None]
    rho = spearman_rho(mids, hs) if len(hs) >= 3 else None
    if rho is None or abs(rho) < 0.6:
        verdict, w = "FLAT", 0.0
    else:
        verdict, w = ("INCREASING" if rho > 0 else "DECREASING"), None
    return {"episodes": len(episodes), "ended": len(ended), "rho": rho, "verdict": verdict, "w_maturity": w,
            "table": table}  # fmt: skip


# --- 5.5: seas_intraday_momentum -----------------------------------------------------------------


def _price_at(bars: Sequence[Bar1], idx: int) -> float | None:
    """Close of the bar at minute index ``idx`` (the bar that closes at open + idx + 1 minutes)."""
    return next((b[4] for b in bars if b[0] == idx), None)


def seas_momentum_test(  # noqa: PLR0917
    sessions: Sequence[tuple[Any, Sequence[Bar1]]],
    r1_idx: int,
    entry_idx: int,
    exit_idx: int,
    min_sigma: float,
    vol_pctile: float,
    trailing: int,
    delta: float,
    cost_pts: float,
) -> dict[str, Any]:
    """The registry rule on the archive: r1 = close(09:45)/prev close − 1; signal when |r1 / σ_trailing| ≥
    R1_MIN_SIGMA and volume-to-09:45 pctile ≥ R1_VOL_PCTILE; enter at ENTRY_WINDOW, exit at the fund's
    clock exit. Reports the signed underlying points and a cost-aware option proxy
    (delta · points − round-trip cost in premium points; theta ignored, so the proxy is optimistic).
    Also the paper's unconditional regression of the last-window return on r1."""
    r1s: list[float] = []
    vols: list[float] = []
    trades: list[dict[str, Any]] = []
    xs: list[float] = []
    ys: list[float] = []
    prev_close: float | None = None
    for day, bars in sessions:
        p945, pin, pout = _price_at(bars, r1_idx), _price_at(bars, entry_idx), _price_at(bars, exit_idx)
        vol = sum(b[5] for b in bars if b[0] <= r1_idx)
        if prev_close and p945 and pin and pout:
            r1 = p945 / prev_close - 1
            xs.append(r1)
            ys.append(pout / pin - 1)
            sig = statistics.stdev(r1s[-trailing:]) if len(r1s[-trailing:]) >= 20 else None
            vp = percentile_rank(vol, vols[-trailing:], 20)
            if sig and vp is not None and abs(r1 / sig) >= min_sigma and vp >= vol_pctile and r1 != 0:
                d = 1 if r1 > 0 else -1
                move = (pout - pin) * d
                trades.append({"date": str(day), "dir": "CE" if d > 0 else "PE", "pts": move,
                               "opt_proxy_pts": delta * move - cost_pts})  # fmt: skip
            r1s.append(r1)
            vols.append(vol)
        if bars:
            prev_close = bars[-1][4]
    pts: list[float] = [float(tr["pts"]) for tr in trades]
    proxy: list[float] = [float(tr["opt_proxy_pts"]) for tr in trades]
    n = len(pts)
    mean = statistics.fmean(pts) if pts else None
    sd = statistics.stdev(pts) if n >= 2 else None
    tstat = None if mean is None or not sd else mean / (sd / math.sqrt(n))
    p = None if tstat is None else t_sf(tstat, n - 1)
    beta = None
    if len(xs) >= 3:
        mx, my = statistics.fmean(xs), statistics.fmean(ys)
        sxx = sum((x - mx) ** 2 for x in xs)
        beta = None if sxx == 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx
    proxy_mean = statistics.fmean(proxy) if proxy else None
    if n < 30:
        verdict = "TOO_FEW_SIGNALS"
    elif proxy_mean is not None and proxy_mean <= 0:
        verdict = "DISQUALIFIED"  # registry: a negative backtest disqualifies before any paper trading
    elif p is not None and p < 0.05:
        verdict = "SUPPORTED"
    else:
        verdict = "NOT_SUPPORTED"
    return {
        "sessions": len(sessions),
        "signals": n,
        "hit_rate": sum(1 for x in pts if x > 0) / n if n else None,
        "mean_pts": mean,
        "t": tstat,
        "p_one_sided": p,
        "option_proxy_mean_pts": proxy_mean,
        "regression_beta_last_on_r1": beta,
        "regression_n": len(xs),
        "verdict": verdict,
        "trades": trades,
    }
