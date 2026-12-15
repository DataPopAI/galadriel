"""Trend NOWCAST lab (owner 2026-12-15 19:33: "find any other way … as we require that engine to identify trend faster
and accurately"). Read-only research on archived 1-minute futures (galadriel.candles_1m); prints JSON; with --write
saves the fitted model to state/learned/trend_nowcast.json only if it passes. Refuses 09:00–15:45 IST on weekdays.

Why a different test: the trend-read fit (tools/trend_read_fit.py) scored a call by whether the 15:15 close agreed —
a FORECAST of the rest of the day, which no detector beats by much (52–55 %, step 0). What the owner asks is to
IDENTIFY the trend in progress the way the chart shows it ("09:15–09:50 down, then balance"), fast. That is measured
here directly, against a hindsight segmentation of each day, and a model is TRAINED for it.

Truth (hindsight, uses the whole day — it is the answer key, never an input): trend scanning — every window of
``SCAN_L`` minutes in which price moved efficiently (net / path ≥ ``SCAN_ER``) by ≥ ``SCAN_MOVE_ATR`` × daily ATR is
a trend segment; minutes inside one are UP / DOWN (the whole leg), all others BALANCE. (Run 1–2 of 2026-12-15 labelled
only a segment's FIRST minute — a forecast of the next 20–45 minutes, which past data cannot make; superseded.)

Model: multinomial logistic regression (ridge, numpy) on past-only features at every minute — returns over 5 / 15 /
30 / 60 min, efficiency ratios, VWAP distance and slope, position in the day's range, new highs vs lows, bulk-volume
delta share, opening-range state, gap, realised-volatility ratio, the multi-day context, minutes since the open, and
a few interactions — then hysteresis on its probabilities (enter at P_ENTER, keep to P_ENTER − 0.15, hold ≥ HOLD
minutes), the thresholds chosen on DESIGN only.

Periods: fit and choose on DESIGN 2019–2022; report CONFIRM 2023–2024 and FINAL 2025–today, untouched.
Compared, on the same minutes, with the current backbone (agents/trend_lifecycle.py, 5-minute) and a simple rule
(efficiency ≥ 0.4 and 30-minute move ≥ 0.25 ATR).
Metrics: per-minute accuracy and macro-F1 against the truth; for every true trend leg ≥ ``EVAL_LEG_MIN`` minutes the
detection delay (minutes from the leg's start to the first minute labelled its way), the share detected and the
share of the leg's move already done at detection; wrong-direction minutes; false-trend share of balance minutes;
label changes per day.
PASS (declared before any run): on BOTH test periods the model's median detection delay ≤ the backbone's − 10 min,
its macro-F1 ≥ the backbone's + 0.03, and its wrong-direction share ≤ the backbone's.

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \\
        nice -n 19 .venv/bin/python -m tools.trend_nowcast_lab > /tmp/nowcast.json'
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sys
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from agents.daytype import bars5, bvc_buy_share
from agents.direction import multi_day
from agents.trend_lifecycle import TrendLifecycle
from tools.trend_read_fit import PERIODS, sessions

SCAN_L = (20, 30, 45)
SCAN_MOVE_ATR = 0.12
SCAN_ER = 0.50
EVAL_LEG_MIN = 15
START_MIN, END_MIN = 5, 330  # 09:20 … 14:45
RIDGE = 1.0
CLASSES = ("UP", "BALANCE", "DOWN")
ENTER_GRID = (0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80)
HOLD_GRID = (1, 3, 5, 10)
FEATURES = (
    "r5", "r15", "r30", "r60", "er10", "er30", "vw", "vwslope", "pos", "dhi", "dlo", "open_ret", "gap", "hhll",
    "delta15", "mins", "or_state", "rv", "trend20", "ret5", "r15_er10", "r30_er30", "vw_slope", "r5_r30",
    # owner 2026-12-15 20:49 — the textbook trend formulas, each causal (past bars only):
    "lz5", "lz15", "lz30", "lz60",  # log-return momentum, volatility-scaled: ln(P_t/P_t−k) / (σ₁ √k) (TSMOM)
    "ac1_30", "vr5_60",  # lag-1 autocorrelation of 1-min returns (30 min); variance ratio VR(5) (Lo–MacKinlay, 60 min)
    "ma10", "ma20", "ma50",  # price vs SMA_n, normalised: (P − SMA_n) / (σ₁ √n) (stationary across levels)
    "ts15", "ts30", "ts45",  # OLS slope t-statistic of log price over the last n minutes (backward trend scanning)
    "comp",  # weighted composite: ⅓ MA20 position + ⅓ open-to-now move + ⅓ close location in the day's range
    "cusum_up", "cusum_dn",  # symmetric CUSUM filter (structural-break detector), h = 3 σ₁, normalised by h
)  # fmt: skip
BASE_N = 24  # the first 24 features: the model of run 3 (to measure what the formulas add)


# -- truth ------------------------------------------------------------------------------------------------------
def truth(closes: Sequence[float], atr: float) -> list[int]:
    """+1 / 0 / −1 per minute (hindsight; trend scanning, López de Prado 2020): every window [s, s + L] (L in
    ``SCAN_L``) in which price moved ≥ ``SCAN_MOVE_ATR`` × daily ATR with an efficiency (net move / path) ≥ ``SCAN_ER``
    is a trend segment, and every minute inside one is labelled its way (minutes inside both an up and a down segment
    are BALANCE) — the whole leg, from its start to its end, as a chart reader marks it. Real time can only recognise a
    leg after part of it has happened; the detection delay measures exactly that."""
    n = len(closes)
    c = np.asarray(closes, dtype=float)
    path = np.concatenate([[0.0], np.cumsum(np.abs(np.diff(c)))])
    up = np.zeros(n, dtype=bool)
    dn = np.zeros(n, dtype=bool)
    for win in SCAN_L:
        for s0 in range(0, n - win):
            e = s0 + win
            mv = c[e] - c[s0]
            pth = path[e] - path[s0]
            if abs(mv) >= SCAN_MOVE_ATR * atr and pth > 0 and abs(mv) / pth >= SCAN_ER:
                seg = c[s0 : e + 1]
                # trimmed to the move itself: from the window's low to its high (up), or high to low (down)
                hi = int(np.argmax(seg)) if mv > 0 else int(np.argmin(seg))
                lo = int(np.argmin(seg[: hi + 1])) if mv > 0 else int(np.argmax(seg[: hi + 1]))
                (up if mv > 0 else dn)[s0 + lo + 1 : s0 + hi + 1] = True
    return [1 if u and not d else -1 if d and not u else 0 for u, d in zip(up, dn, strict=True)]


def legs(lab: Sequence[int]) -> list[tuple[int, int, int]]:
    """(start, end, direction) of the trend runs in a label sequence."""
    out = []
    i = 0
    while i < len(lab):
        if lab[i] == 0:
            i += 1
            continue
        j = i
        while j + 1 < len(lab) and lab[j + 1] == lab[i]:
            j += 1
        out.append((i, j, lab[i]))
        i = j + 1
    return out


# -- features -----------------------------------------------------------------------------------------------------
def features(bars: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any]) -> np.ndarray:
    atr = float(ctx["atr_d"])
    n = len(bars)
    c = np.array([float(b["c"]) for b in bars])
    h = np.array([float(b["h"]) for b in bars])
    lo = np.array([float(b["l"]) for b in bars])
    v = np.array([max(float(b["v"]), 0.0) for b in bars])
    o0 = float(bars[0]["o"])
    sg = ctx.get("sigma_1m")
    buy = np.array([(bvc_buy_share(float(b["o"]), float(b["c"]), sg) or 0.5) for b in bars])
    tp = (h + lo + c) / 3
    cv = np.cumsum(v)
    vwap = np.where(cv > 0, np.cumsum(tp * v) / np.maximum(cv, 1e-9), c)
    hi_run = np.maximum.accumulate(h)
    lo_run = np.minimum.accumulate(lo)
    dc = np.abs(np.diff(c, prepend=c[0]))
    path = np.cumsum(dc)
    md = multi_day(ctx)
    trend20 = float(md.get("trend20") or 0.0)
    ret5 = float(md.get("ret5") or 0.0)
    gap = (o0 - float(ctx.get("prev_close") or o0)) / atr
    orh = float(h[:15].max())
    orl = float(lo[:15].min())
    r1 = np.diff(c, prepend=c[0])
    sig = float(sg or 4e-4 * float(c[0])) or 1.0
    lp = np.log(c)
    lr1 = np.diff(lp, prepend=lp[0])
    # σ of 1-minute log returns from the PREVIOUS sessions (ctx sigma_1m, points) — never today's later bars
    sl = float(sg) / float(c[0]) if sg else 4e-4
    cs = np.cumsum(c)
    h_cu = 3 * sl
    cu_up, cu_dn = np.zeros(n), np.zeros(n)
    su = sd_ = 0.0
    for i in range(1, n):
        su, sd_ = max(0.0, su + lr1[i]), min(0.0, sd_ + lr1[i])
        cu_up[i], cu_dn[i] = su / h_cu, -sd_ / h_cu
        if su >= h_cu or -sd_ >= h_cu:
            su = sd_ = 0.0

    def tstat(i: int, k: int) -> float:
        j = max(0, i - k + 1)
        y = lp[j : i + 1]
        m = len(y)
        if m < 5:
            return 0.0
        t_ = np.arange(m, dtype=float)
        tt = t_ - t_.mean()
        b = float((tt * (y - y.mean())).sum() / (tt * tt).sum())
        res = y - (y.mean() + b * tt)
        se = math.sqrt(max(float((res * res).sum()) / (m - 2), 1e-18) / float((tt * tt).sum()))
        return max(-20.0, min(20.0, b / se))

    def sma(i: int, k: int) -> float:
        j = max(0, i - k + 1)
        return float((cs[i] - (cs[j - 1] if j > 0 else 0.0)) / (i - j + 1))

    x = np.zeros((n, len(FEATURES)))
    for i in range(n):

        def ret(k: int, i: int = i) -> float:
            return float((c[i] - c[max(0, i - k)]) / atr)

        def er(k: int, i: int = i) -> float:
            j = max(0, i - k)
            p = path[i] - path[j]
            return abs(c[i] - c[j]) / p if p > 0 else 0.0

        j15 = max(0, i - 15)
        rng = hi_run[i] - lo_run[i]
        w = slice(max(0, i - 14), i + 1)
        hh = sum(1 for k in range(max(1, i - 14), i + 1) if h[k] > hi_run[k - 1])
        ll = sum(1 for k in range(max(1, i - 14), i + 1) if lo[k] < lo_run[k - 1])
        rv = float(np.std(r1[w])) / sig if i >= 3 else 1.0
        ors = 0.0 if i < 15 else (1.0 if c[i] > orh else -1.0 if c[i] < orl else 0.0)
        f = {
            "r5": ret(5), "r15": ret(15), "r30": ret(30), "r60": ret(60), "er10": er(10), "er30": er(30),
            "vw": (c[i] - vwap[i]) / atr, "vwslope": (vwap[i] - vwap[j15]) / atr,
            "pos": ((c[i] - lo_run[i]) / rng - 0.5) if rng > 0 else 0.0,
            "dhi": (hi_run[i] - c[i]) / atr, "dlo": (c[i] - lo_run[i]) / atr, "open_ret": (c[i] - o0) / atr,
            "gap": gap, "hhll": (hh - ll) / 15.0, "delta15": float(np.mean(buy[w])) - 0.5, "mins": i / 375.0,
            "or_state": ors, "rv": min(rv, 5.0), "trend20": trend20, "ret5": ret5,
        }  # fmt: skip
        f["r15_er10"] = f["r15"] * f["er10"]
        f["r30_er30"] = f["r30"] * f["er30"]
        f["vw_slope"] = f["vw"] * (1.0 if f["vwslope"] > 0 else -1.0 if f["vwslope"] < 0 else 0.0)
        f["r5_r30"] = f["r5"] * (1.0 if f["r30"] > 0 else -1.0)
        for k in (5, 15, 30, 60):
            f[f"lz{k}"] = float(lp[i] - lp[max(0, i - k)]) / (sl * math.sqrt(k))
        a30 = lr1[max(1, i - 29) : i + 1]
        f["ac1_30"] = float(np.corrcoef(a30[:-1], a30[1:])[0, 1]) if len(a30) >= 10 and np.std(a30) > 0 else 0.0
        if not math.isfinite(f["ac1_30"]):
            f["ac1_30"] = 0.0
        a60 = lr1[max(1, i - 59) : i + 1]
        if len(a60) >= 20 and np.var(a60) > 0:
            r5_ = np.convolve(a60, np.ones(5), "valid")
            f["vr5_60"] = min(5.0, float(np.var(r5_)) / (5 * float(np.var(a60))))
        else:
            f["vr5_60"] = 1.0
        for k in (10, 20, 50):
            f[f"ma{k}"] = (c[i] - sma(i, k)) / (c[i] * sl * math.sqrt(k))
        for k in (15, 30, 45):
            f[f"ts{k}"] = tstat(i, k)
        f["comp"] = (max(-1.0, min(1.0, f["ma20"] / 2)) + max(-1.0, min(1.0, f["open_ret"] / 0.5)) + 2 * f["pos"]) / 3
        f["cusum_up"], f["cusum_dn"] = float(cu_up[i]), float(cu_dn[i])
        x[i] = [f[k] for k in FEATURES]
    return x


# -- model --------------------------------------------------------------------------------------------------------
def fit_logit(x: np.ndarray, y: np.ndarray, ridge: float = RIDGE, iters: int = 400) -> dict[str, Any]:
    """Multinomial logistic regression, standardised inputs, ridge on the weights (Adam, full batch)."""
    mu, sd = x.mean(0), x.std(0) + 1e-9
    z = np.hstack([(x - mu) / sd, np.ones((len(x), 1))])
    k = len(CLASSES)
    yy = np.zeros((len(y), k))
    yy[np.arange(len(y)), y] = 1.0
    w = np.zeros((z.shape[1], k))
    m = np.zeros_like(w)
    s = np.zeros_like(w)
    lr, b1, b2 = 0.05, 0.9, 0.999
    reg = np.ones_like(w)
    reg[-1] = 0.0
    # class-balanced weights: trends are ~14 % of minutes; unweighted, the model learns "always balance"
    cw = len(y) / (k * np.maximum(yy.sum(0), 1.0))
    sw = (yy * cw).sum(1, keepdims=True)
    for t in range(1, iters + 1):
        p = softmax(z @ w)
        g = z.T @ ((p - yy) * sw) / len(y) + ridge * reg * w / len(y)
        m = b1 * m + (1 - b1) * g
        s = b2 * s + (1 - b2) * g * g
        w -= lr * (m / (1 - b1**t)) / (np.sqrt(s / (1 - b2**t)) + 1e-8)
    return {"mu": mu.tolist(), "sd": sd.tolist(), "w": w.tolist(), "features": list(FEATURES), "classes": list(CLASSES)}


def softmax(a: np.ndarray) -> np.ndarray:
    a = a - a.max(1, keepdims=True)
    e = np.exp(a)
    return e / e.sum(1, keepdims=True)


def predict(model: Mapping[str, Any], x: np.ndarray) -> np.ndarray:
    z = np.hstack([(x - np.array(model["mu"])) / np.array(model["sd"]), np.ones((len(x), 1))])
    return softmax(z @ np.array(model["w"]))


def label_path(p: np.ndarray, enter: float, hold: int) -> list[int]:
    """Probabilities (UP, BALANCE, DOWN) → +1 / 0 / −1 with hysteresis: a trend is entered at ≥ enter, kept until it
    falls below enter − 0.15, and held ≥ hold minutes unless the opposite trend reaches enter."""
    out, cur, since = [], 0, 0
    for i in range(len(p)):
        up, dn = float(p[i, 0]), float(p[i, 2])
        new = cur
        if cur == 0:
            new = 1 if up >= enter and up >= dn else -1 if dn >= enter else 0
        else:
            mine, other = (up, dn) if cur > 0 else (dn, up)
            if other >= enter and other > mine:
                new = -cur
            elif mine < enter - 0.15 and i - since >= hold:
                new = 0
        if new != cur:
            cur, since = new, i
        out.append(cur)
    return out


def label_path_af(p: np.ndarray, ma: np.ndarray | None, af: Mapping[str, Any]) -> list[int]:
    """Anti-flicker labels (owner 2026-12-15 23:17). A trend side is a CANDIDATE while its probability ≥ enter (and,
    with the moving-average gate, price is on that side of both SMA10 and SMA20); balance is the candidate when the
    current trend's probability falls below enter − 0.15. The label switches only after the same candidate has held
    ``confirm`` consecutive minutes, and never sooner than ``hold`` minutes after the last switch.
    ``ma``: rows of (ma10, ma20) normalised positions, or None."""
    enter, confirm, hold, gate = float(af["enter"]), int(af["confirm"]), int(af["hold"]), bool(af["ma_gate"])
    out, cur, since, cand, run = [], 0, -(10**6), 0, 0
    for i in range(len(p)):
        up, dn = float(p[i, 0]), float(p[i, 2])
        ok_up = not gate or ma is None or (ma[i, 0] > 0 and ma[i, 1] > 0)
        ok_dn = not gate or ma is None or (ma[i, 0] < 0 and ma[i, 1] < 0)
        if up >= enter and up >= dn and ok_up:
            c = 1
        elif dn >= enter and dn > up and ok_dn:
            c = -1
        elif cur != 0 and (up if cur > 0 else dn) >= enter - 0.15:
            c = cur
        else:
            c = 0
        run = run + 1 if c == cand else 1
        cand = c
        if c != cur and run >= confirm and i - since >= hold:
            cur, since = c, i
        out.append(cur)
    return out


AF_GRID = [{"enter": e, "confirm": c, "hold": h, "ma_gate": g} for e in (0.5, 0.6, 0.7, 0.8)
           for c in (2, 3, 5) for h in (5, 10, 15) for g in (True, False)]  # fmt: skip
AF_MAX_CHANGES = 8.0  # the anti-flicker target: at most ~8 label changes a day (chosen on DESIGN as a hard limit)
MA_COLS = (FEATURES.index("ma10"), FEATURES.index("ma20"))


def choose_af(design: Sequence[Mapping[str, Any]], model: Mapping[str, Any], cols: Sequence[int]) -> dict[str, Any]:
    probs = [predict(model, s["x"][:, cols]) for s in design]
    best: tuple[float, dict[str, Any]] | None = None
    grid = []
    for af in AF_GRID:
        days = [(window(s["y"]), window(label_path_af(pp, s["x"][:, MA_COLS], af)), window(s["c"]))
                for s, pp in zip(design, probs, strict=True)]  # fmt: skip
        sc = score(days)
        row = {**af, **{k: sc[k] for k in ("macro_f1", "delay_median_min", "wrong_direction_share",
                                            "label_changes_per_day")}}  # fmt: skip
        grid.append(row)
        if (sc["label_changes_per_day"] or 99) > AF_MAX_CHANGES:
            continue
        key = sc["macro_f1"] - 0.002 * float(sc["delay_median_min"] or 60)
        if best is None or key > best[0]:
            best = (key, af)
    return {"af": None if best is None else best[1], "grid": grid}


# -- scoring ------------------------------------------------------------------------------------------------------
def score(days: Sequence[tuple[list[int], list[int], Sequence[float]]]) -> dict[str, Any]:
    """days: (truth, prediction, closes) over the evaluated minutes."""
    conf = np.zeros((3, 3))
    delays, dones, det, wrong, bal, fbal, flips = [], [], 0, 0, 0, 0, []
    nleg = tot = 0
    for tr, pr, cl in days:
        for a, b in zip(tr, pr, strict=True):
            conf[1 - a, 1 - b] += 1
            tot += 1
            if a != 0 and b == -a:
                wrong += 1
            if a == 0:
                bal += 1
                fbal += b != 0
        flips.append(sum(1 for i in range(1, len(pr)) if pr[i] != pr[i - 1]))
        for s, e, d in legs(tr):
            if e - s + 1 < EVAL_LEG_MIN:
                continue
            nleg += 1
            hit = next((i for i in range(s, e + 1) if pr[i] == d), None)
            mv = (cl[e] - cl[max(s - 1, 0)]) * d
            if hit is not None:
                det += 1
                delays.append(hit - s)
                dones.append((cl[hit] - cl[max(s - 1, 0)]) * d / mv if mv > 0 else 0.0)
            else:  # a missed leg counts as found at its end (the fair delay: a detector cannot win by missing legs)
                delays.append(e - s + 1)
                dones.append(1.0)
    f1 = []
    for k in range(3):
        tp_, fp_, fn_ = conf[k, k], conf[:, k].sum() - conf[k, k], conf[k, :].sum() - conf[k, k]
        f1.append(2 * tp_ / (2 * tp_ + fp_ + fn_) if tp_ > 0 else 0.0)

    def med(xs: Sequence[float]) -> float | None:
        return round(float(np.median(xs)), 2) if xs else None

    return {"minutes": tot, "accuracy": round(float(np.trace(conf) / max(tot, 1)), 4),
            "macro_f1": round(float(np.mean(f1)), 4), "f1_up_bal_down": [round(x, 3) for x in f1],
            "trend_legs": nleg, "detected_share": round(det / max(nleg, 1), 3),
            "delay_median_min": med(delays),
            "delay_p75_min": round(float(np.percentile(delays, 75)), 1) if delays else None,
            "done_at_detection_median": med(dones), "wrong_direction_share": round(wrong / max(tot, 1), 4),
            "false_trend_share_of_balance": round(fbal / max(bal, 1), 4),
            "label_changes_per_day": round(float(np.mean(flips)), 2) if flips else None}  # fmt: skip


def backbone_path(bars: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any]) -> list[int]:
    """The current backbone's direction per minute (MODERATE or stronger, else 0), updated on each 5-minute close."""
    sg = ctx.get("sigma_1m")
    md = multi_day(ctx)
    vals = [v for v in md.values() if v is not None]
    prior = sum(vals) / len(vals) if vals else None
    b1 = [{**b, "bvc_buy": (bvc_buy_share(b["o"], b["c"], sg) or 0.5) * b["v"]} for b in bars]
    full5 = bars5(b1)
    tl = TrendLifecycle()
    out = [0] * len(bars)
    cur, j = 0, 0
    t0 = bars[0]["t"]
    ends: dict[int, int] = {}
    for k in range(3, len(full5)):
        end = full5[k]["t"] + dt.timedelta(minutes=5)
        while j < len(b1) and b1[j]["t"] < end:
            j += 1
        day = tl.update(ctx, [{**x, "d": 0.0, "delta": None} for x in b1[:j]], end, prior, None, full5[: k + 1])["day"]
        u = {"BULLISH": 1, "BEARISH": -1}.get(str(day.get("direction")), 0)
        if day.get("strength") not in ("MODERATE", "STRONG", "VERY_STRONG"):
            u = 0
        ends[int((end - t0).total_seconds() // 60)] = u
    for i in range(len(bars)):
        cur = ends.get(i, cur)
        out[i] = cur
    return out


def rule_path(x: np.ndarray) -> list[int]:
    i_er, i_r = FEATURES.index("er30"), FEATURES.index("r30")
    return [
        (1 if r > 0 else -1) if e >= 0.4 and abs(r) >= 0.25 else 0 for e, r in zip(x[:, i_er], x[:, i_r], strict=True)
    ]


def load(dsn: str, d0: str, d1: str, with_backbone: bool) -> list[dict[str, Any]]:
    out = []
    for d, bars, ctx in sessions(dsn, d0, d1):
        atr = float(ctx.get("atr_d") or 0)
        if not atr or len(bars) < END_MIN + 30:
            continue
        cl = [float(b["c"]) for b in bars]
        out.append({"d": d, "x": features(bars, ctx), "y": truth(cl, atr), "c": cl,
                    "bb": backbone_path(bars, ctx) if with_backbone else None})  # fmt: skip
    return out


def window(seq: Sequence[Any]) -> list[Any]:
    return list(seq[START_MIN:END_MIN])


def detector(name: str, x: np.ndarray) -> list[int]:
    """The owner's formulas as stand-alone trend detectors (thresholds declared before any run, textbook values)."""
    col = {k: x[:, FEATURES.index(k)] for k in FEATURES}
    out: list[int] = []
    for i in range(len(x)):
        if name == "tsmom":  # 30-min log-return momentum ≥ 2 σ
            z = col["lz30"][i]
            out.append((1 if z > 0 else -1) if abs(z) >= 2.0 else 0)
        elif name == "tsmom_vr":  # the same, only while returns are positively autocorrelated (VR(5) > 1)
            z = col["lz30"][i]
            out.append((1 if z > 0 else -1) if abs(z) >= 2.0 and col["vr5_60"][i] > 1.0 else 0)
        elif name == "macross":  # price above SMA10 above SMA20 above SMA50 (each ≥ 0.5 σ apart), or the mirror
            m10, m20, m50 = col["ma10"][i], col["ma20"][i], col["ma50"][i]
            out.append(1 if m10 > 0.5 and m20 > 0.5 and m50 > 0.5 else -1 if m10 < -0.5 and m20 < -0.5 and m50 < -0.5
                       else 0)  # fmt: skip
        elif name == "regslope":  # the strongest backward OLS-slope t-statistic ≥ 3
            ts = [col["ts15"][i], col["ts30"][i], col["ts45"][i]]
            t = max(ts, key=abs)
            out.append((1 if t > 0 else -1) if abs(t) >= 3.0 else 0)
        elif name == "composite":  # weighted composite score ≥ 0.5
            v = col["comp"][i]
            out.append((1 if v > 0 else -1) if abs(v) >= 0.5 else 0)
        elif name == "cusum":  # the last CUSUM event's side, until the opposite one
            prev = out[-1] if out else 0
            up, dn = col["cusum_up"][i], col["cusum_dn"][i]
            out.append(1 if up >= 0.999 else -1 if dn >= 0.999 else prev)
        else:
            raise ValueError(name)
    return out


DETECTORS = ("tsmom", "tsmom_vr", "macross", "regslope", "composite", "cusum")
MAX_CHANGES = 6.0  # label changes a day a trader can use; more is penalised when choosing thresholds


def choose(design: Sequence[Mapping[str, Any]], model: Mapping[str, Any], cols: Sequence[int]) -> dict[str, Any]:
    best: tuple[float, float, int] | None = None
    grid = []
    for enter in ENTER_GRID:
        for hold in HOLD_GRID:
            days = []
            for s in design:
                p = predict(model, s["x"][:, cols])
                days.append((window(s["y"]), window(label_path(p, enter, hold)), window(s["c"])))
            sc = score(days)
            keep = ("macro_f1", "delay_median_min", "wrong_direction_share", "label_changes_per_day")
            grid.append({"enter": enter, "hold": hold, **{k: sc[k] for k in keep}})
            key = (sc["macro_f1"] - 0.002 * float(sc["delay_median_min"] or 60)
                   - 0.01 * max(0.0, float(sc["label_changes_per_day"] or 0) - MAX_CHANGES))  # fmt: skip
            if best is None or key > best[0]:
                best = (key, enter, hold)
    assert best is not None
    return {"enter": best[1], "hold": best[2], "grid": grid}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    if now.weekday() < 5 and dt.time(9, 0) <= now.time() < dt.time(15, 45):
        print(json.dumps({"refused": "market hours 09:00-15:45 IST"}))
        return 2
    dsn = os.environ["ENGINE_DSN"]
    d0, d1 = PERIODS["DESIGN"]
    design = load(dsn, d0, d1, with_backbone=False)
    ys = np.concatenate([[1 - v for v in window(s["y"])] for s in design])  # UP 0, BALANCE 1, DOWN 2
    models: dict[str, dict[str, Any]] = {}
    for name, cols in (("model_base", list(range(BASE_N))),):
        xs = np.vstack([s["x"][START_MIN:END_MIN][:, cols] for s in design])
        mdl = fit_logit(xs, ys)
        ch = choose(design, mdl, cols)
        wa = np.array(mdl["w"])[:-1]
        names = [FEATURES[c] for c in cols]
        models[name] = {"model": mdl, "cols": cols, "enter": ch["enter"], "hold": ch["hold"], "grid": ch["grid"],
                        "lean": dict(sorted(zip(names, np.round(wa[:, 0] - wa[:, 2], 3).tolist(), strict=True),
                                            key=lambda kv: -abs(kv[1]))[:12])}  # fmt: skip
    base = models["model_base"]
    afc = choose_af(design, base["model"], base["cols"])
    af = afc["af"]
    out: dict[str, Any] = {
        "anti_flicker": af,
        "af_grid_top": sorted(afc["grid"], key=lambda r: -r["macro_f1"])[:12],
        "design_sessions": len(design),
        "design_label_mix": [round(float((ys == k).mean()), 3) for k in range(3)],
        "models": {k: {kk: v[kk] for kk in ("enter", "hold", "lean")} for k, v in models.items()},
        "test": {},
    }
    ok = True
    for name in ("CONFIRM", "FINAL"):
        p0, p1 = PERIODS[name]
        data = load(dsn, p0, min(p1, now.date().isoformat()), with_backbone=True)
        res: dict[str, Any] = {}
        for arm in (*models, "model_af", "backbone", "rule", "macross", "tsmom"):
            if arm == "model_af" and af is None:
                continue
            days = []
            for s in data:
                if arm == "model_af":
                    pp = predict(base["model"], s["x"][:, base["cols"]])
                    path = label_path_af(pp, s["x"][:, MA_COLS], af or {})
                elif arm in models:
                    mm = models[arm]
                    path = label_path(predict(mm["model"], s["x"][:, mm["cols"]]), mm["enter"], mm["hold"])
                elif arm == "backbone":
                    path = s["bb"]
                elif arm == "rule":
                    path = rule_path(s["x"])
                else:
                    path = detector(arm, s["x"])
                days.append((window(s["y"]), window(path), window(s["c"])))
            res[arm] = score(days)
        m, b = res.get("model_af") or res["model_base"], res["backbone"]
        verdict = {
            "earlier": (m["delay_median_min"] or 1e9) <= (b["delay_median_min"] or 0) - 10,
            "more_accurate": m["macro_f1"] >= b["macro_f1"] + 0.03,
            "not_more_wrong": m["wrong_direction_share"] <= b["wrong_direction_share"],
            "usable_changes": (m["label_changes_per_day"] or 99) <= 2 * MAX_CHANGES,
        }
        res["verdict"] = verdict
        res["sessions"] = len(data)
        ok = ok and all(verdict.values())
        out["test"][name] = res
    out["passes"] = ok
    if a.write and af is not None:  # owner 23:17: deploy it (record mode: shown and logged, gating nothing)
        from pathlib import Path  # noqa: PLC0415

        from engine.plumbing.paths import state_dir  # noqa: PLC0415

        dest = Path(state_dir()) / "learned" / "trend_nowcast.json"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps({"model": base["model"], "cols": base["cols"], "anti_flicker": af,
                                    "passes": ok, "test": {n: t.get("model_af") for n, t in out["test"].items()},
                                    "fitted": now.isoformat()}, default=str))  # fmt: skip
        out["written"] = str(dest)
    json.dump(out, sys.stdout, default=str)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
