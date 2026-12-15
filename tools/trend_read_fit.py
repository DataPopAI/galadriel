"""Calibrate and check the trend read (agents/trend_read.py) on archived 1-minute Nifty futures (owner 2026-12-15 10:56:
"Build steps 1–6 … Implement the Proposed fix"; claude/TREND_DETECTION_REVIEW.md step 7: prove each step before it
switches anything). Read-only on the market archive; with --write it writes ONLY state/learned/trend_read.json.

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        nice -n 19 .venv/bin/python -m tools.trend_read_fit [--write]'

Walk-forward, nothing fitted on the test periods:
  DESIGN  2019-01-01 … 2022-12-31 — every fitted number comes from here:
          * the day prior: two logistic regressions on the open's features (gap, open location, previous close
            location, 5- and 20-day trend, value migration): P(trend session) and P(up | trend);
          * the opening likelihood ratios: P(open type, its sign | day state) / P(open type) from counts with Laplace
            smoothing — the same for the initial-balance class and high relative opening volume (the day state is
            UP / BALANCE / DOWN by the 09:45 → 15:15 move ≥ TREND_ATR × daily ATR);
          * the filter's HAZARD and DRIFT on a small grid, by the Brier score of P(up) / (P(up) + P(down)) for the
            direction of the rest of the day, sampled every 5 minutes 09:20–14:45.
  CONFIRM 2023-01-01 … 2024-12-31 and FINAL 2025-01-01 … today — reported, never fitted:
          * Brier and hit rate of the read for the rest of the day; the FIRST call per session (time, share of the
            day's directional range already done, points to 15:15, points still available), for EARLY and CONFIRMED;
          * the same first-call numbers for the current day-trend backbone (agents/trend_lifecycle.py) — the lag
            the read is meant to remove, measured on the same sessions.
--write is refused unless the read beats the backbone on CONFIRM and FINAL: an earlier first call (median minutes)
with a hit rate no worse than the backbone's minus HIT_TOLERANCE.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sys
from collections import defaultdict, deque
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from agents.daytype import bars5, bvc_buy_share, context_from_days
from agents.direction import multi_day
from agents.trend_lifecycle import TrendLifecycle
from agents.trend_read import PARAMS, TrendRead, open_read, prior_features

FLAT = dt.time(15, 15)
PERIODS = {"DESIGN": ("2019-01-01", "2022-12-31"), "CONFIRM": ("2023-01-01", "2024-12-31"),
           "FINAL": ("2025-01-01", "2099-12-31")}  # fmt: skip
GRID = {"HAZARD": (1 / 15, 1 / 30, 1 / 45, 1 / 75), "DRIFT": (0.4, 0.6, 0.9, 1.2)}
# owner 2026-12-15 16:52: the call thresholds and the "stay in state" settings are searched too (DESIGN only). Each
# row: P_EARLY (a trend is called), P_BALANCE (a balance is called), MIN_HOLD_MIN; exits sit 0.15 / 0.10 below.
LABEL_GRID = [(pe, pb, mh) for pe in (0.45, 0.50, 0.55, 0.60, 0.65) for pb in (0.50, 0.60) for mh in (3, 5)]
MIN_CALL_SHARE = 0.70  # a candidate must call a trend (not late) on ≥ 70 % of DESIGN sessions
HIT_TOLERANCE = 0.02
STEP_MIN = 5
OPEN_TYPES = ("OPEN_DRIVE", "OPEN_TEST_DRIVE", "OPEN_REJECTION_REVERSE", "OPEN_AUCTION")


def sessions(dsn: str, d0: str, d1: str) -> Iterator[tuple[str, list[dict[str, Any]], dict[str, Any]]]:
    """(date, today's 1-minute bars, context from the previous sessions only) for complete 09:15 sessions."""
    from tools.router_backtest import sessions as rb  # noqa: PLC0415

    hist: deque[list[dict[str, Any]]] = deque(maxlen=25)
    for d, bars in rb(dsn, d0, d1):
        if d0 <= d <= d1 and len(hist) >= 21 and bars and bars[0]["t"].time() == dt.time(9, 15) and len(bars) >= 300:
            yield d, bars, context_from_days(list(hist))
        hist.append(bars)


def day_state(bars: Sequence[Mapping[str, Any]], atr: float, frm: dt.time = dt.time(9, 45)) -> int:
    p0 = next((float(b["o"]) for b in bars if b["t"].time() >= frm), None)
    p1 = next((float(b["c"]) for b in bars if b["t"].time() >= FLAT), float(bars[-1]["c"]))
    if p0 is None:
        return 0
    mv = (p1 - p0) / atr
    return 1 if mv >= float(PARAMS["TREND_ATR"]) else -1 if mv <= -float(PARAMS["TREND_ATR"]) else 0


def _flat(bars: Sequence[Mapping[str, Any]]) -> float:
    return next((float(b["c"]) for b in bars if b["t"].time() >= FLAT), float(bars[-1]["c"]))


# -- logistic regression (IRLS with a small ridge) ---------------------------------------------------------------------
def logistic(xs: list[list[float]], ys: list[int], ridge: float = 1.0) -> list[float]:
    import numpy as np  # noqa: PLC0415

    x = np.column_stack([np.ones(len(xs)), np.array(xs, dtype=float)])
    y = np.array(ys, dtype=float)
    w = np.zeros(x.shape[1])
    pen = ridge * np.eye(x.shape[1])
    pen[0, 0] = 0.0
    for _ in range(50):
        p = 1 / (1 + np.exp(-x @ w))
        g = x.T @ (p - y) + pen @ w
        h = (x * (p * (1 - p))[:, None]).T @ x + pen
        step = np.linalg.solve(h, g)
        w -= step
        if float(np.abs(step).max()) < 1e-8:
            break
    return [float(v) for v in w]


PRIOR_DIR = ("gap", "location", "clv", "ret5", "trend20", "migration")
PRIOR_TREND = ("abs_gap", "out_of_range")


def fit_prior(rows: list[tuple[dict[str, float], int]]) -> dict[str, Any]:
    trend = [(x, s) for x, s in rows if x]
    wt = logistic([[x[k] for k in PRIOR_TREND] for x, _ in trend], [1 if s != 0 else 0 for _, s in trend])
    tr = [(x, s) for x, s in trend if s != 0]
    wd = logistic([[x[k] for k in PRIOR_DIR] for x, _ in tr], [1 if s > 0 else 0 for _, s in tr])
    base = sum(1 for _, s in trend if s != 0) / max(len(trend), 1)
    z0 = math.log(base / (1 - base)) if 0 < base < 1 else 0.0
    return {"PRIOR_TREND": round(base, 4),
            "PRIOR_W_TREND": {"bias": round(wt[0] - z0, 4), **{k: round(v, 4) for k, v in zip(PRIOR_TREND, wt[1:],
                                                                                           strict=True)}},
            "PRIOR_W_DIR": {"bias": round(wd[0], 4), **{k: round(v, 4) for k, v in zip(PRIOR_DIR, wd[1:],
                                                                                    strict=True)}}}  # fmt: skip


def fit_ratios(obs: list[tuple[str, int, int]]) -> dict[str, list[float]]:
    """Likelihood ratios [UP, BALANCE, DOWN] for an UP-side observation (mirrored use for DOWN) from (key, sign of
    the observation, day state) triples, Laplace-smoothed. A DOWN-side observation in an UP day counts as the
    mirrored key in a DOWN day, so one table serves both sides."""
    cnt: dict[str, list[float]] = defaultdict(lambda: [1.0, 1.0, 1.0])
    tot = [3.0, 3.0, 3.0]
    for key, sgn, st in obs:
        s = st if sgn >= 0 else -st
        j = {1: 0, 0: 1, -1: 2}[s]
        cnt[key][j] += 1
        for k in range(3):
            tot[k] += 1 if k == j else 0
    n_state = [tot[0], tot[1], tot[2]]
    out = {}
    for key, c in cnt.items():
        pk = sum(c) / sum(n_state)
        out[key] = [round((c[j] / n_state[j]) / pk, 3) for j in range(3)]
    return out


# -- evaluation ----------------------------------------------------------------------------------------------------
def first_call(bars: Sequence[Mapping[str, Any]], t: dt.datetime, u: int, open_px: float) -> dict[str, Any]:
    px = next(float(b["c"]) for b in reversed(bars) if b["t"] < t)
    sess = [b for b in bars if b["t"].time() < FLAT]
    ext = max(float(b["h"]) for b in sess) if u > 0 else min(float(b["l"]) for b in sess)
    after = [b for b in sess if b["t"] >= t]
    best = (max(float(b["h"]) for b in after) if u > 0 else min(float(b["l"]) for b in after)) if after else px
    rng = (ext - open_px) * u
    fl = _flat(bars)
    done = None if rng <= 5 else max(-1.0, min(1.5, (px - open_px) * u / rng))
    return {
        "minute": (t - bars[0]["t"]).total_seconds() / 60,
        "done": done,
        "to_close": (fl - px) * u,
        "left": (best - px) * u,
        "hit": (fl - px) * u > 0,
    }


def summarize(rows: list[dict[str, Any]], n_days: int) -> dict[str, Any]:
    if not rows:
        return {"calls": 0}
    n = len(rows)

    def med(k: str) -> float | None:
        xs = sorted(float(r[k]) for r in rows if r.get(k) is not None)
        return round(xs[len(xs) // 2], 3) if xs else None

    hits = sum(1 for r in rows if r["hit"])
    return {"calls": n, "share_of_days": round(n / max(n_days, 1), 3), "hit_rate": round(hits / n, 3),
            "z": round((hits / n - 0.5) / math.sqrt(0.25 / n), 2), "minute_median": med("minute"),
            "done_median": med("done"), "to_close_mean": round(sum(r["to_close"] for r in rows) / n, 2),
            "left_median": med("left")}  # fmt: skip


def evaluate(dsn: str, d0: str, d1: str, params: Mapping[str, Any], backbone: bool = True) -> dict[str, Any]:
    brier: list[float] = []
    hit_dir: list[bool] = []
    calls: dict[str, list[dict[str, Any]]] = {"read_early": [], "read_confirmed": [], "backbone": [],
                                              "backbone_moderate": [], "read_early_not_late": []}  # fmt: skip
    nd = 0
    for _d, bars, ctx in sessions(dsn, d0, d1):
        atr = float(ctx.get("atr_d") or 0)
        if not atr:
            continue
        nd += 1
        fl = _flat(bars)
        tr = TrendRead(params)
        got: set[str] = set()
        o = float(bars[0]["o"])
        for n in range(STEP_MIN, len(bars) + 1, STEP_MIN):
            t = bars[n - 1]["t"] + dt.timedelta(minutes=1)
            if t.time() > dt.time(14, 45):
                break
            r = tr.update(ctx, bars[:n], t)
            if r.get("status") != "OK":
                continue
            pu, pd = float(r["p_up"]), float(r["p_down"])
            px = float(bars[n - 1]["c"])
            if fl != px:
                brier.append((pu / (pu + pd) - (1.0 if fl > px else 0.0)) ** 2)
            dirn = r["direction"]
            if dirn in ("UP", "DOWN"):
                u = 1 if dirn == "UP" else -1
                hit_dir.append((fl - px) * u > 0)
                if "read_early" not in got:
                    got.add("read_early")
                    calls["read_early"].append(first_call(bars, t, u, o))
                if not r["late"] and "read_early_not_late" not in got:
                    got.add("read_early_not_late")
                    calls["read_early_not_late"].append(first_call(bars, t, u, o))
                if r["conviction"] == "CONFIRMED" and "read_confirmed" not in got:
                    got.add("read_confirmed")
                    calls["read_confirmed"].append(first_call(bars, t, u, o))
        if backbone:
            sg = ctx.get("sigma_1m")
            md = multi_day(ctx)
            vals = [v for v in md.values() if v is not None]
            prior = sum(vals) / len(vals) if vals else None
            b1 = [{**b, "bvc_buy": (bvc_buy_share(b["o"], b["c"], sg) or 0.5) * b["v"]} for b in bars]
            full5 = bars5(b1)
            tl = TrendLifecycle()
            j = 0
            for k in range(3, len(full5)):
                end = full5[k]["t"] + dt.timedelta(minutes=5)
                if end.time() > dt.time(14, 45):
                    break
                while j < len(b1) and b1[j]["t"] < end:
                    j += 1
                day = tl.update(ctx, [{**x, "d": 0.0, "delta": None} for x in b1[:j]], end, prior, None,
                                full5[: k + 1])["day"]  # fmt: skip
                u = {"BULLISH": 1, "BEARISH": -1}.get(str(day.get("direction")), 0)
                if u and "backbone" not in got:
                    got.add("backbone")
                    calls["backbone"].append(first_call(bars, end, u, o))
                if (
                    u
                    and "backbone_moderate" not in got
                    and day.get("strength") in ("MODERATE", "STRONG", "VERY_STRONG")
                ):
                    got.add("backbone_moderate")
                    calls["backbone_moderate"].append(first_call(bars, end, u, o))
    return {"period": [d0, d1], "sessions": nd,
            "brier_rest_of_day": round(sum(brier) / len(brier), 4) if brier else None,
            "hit_rate_while_called": round(sum(hit_dir) / len(hit_dir), 3) if hit_dir else None,
            "first_call": {k: summarize(v, nd) for k, v in calls.items()}}  # fmt: skip


def brier_only(dsn: str, d0: str, d1: str, params: Mapping[str, Any]) -> float:
    tot = n = 0.0
    for _d, bars, ctx in sessions(dsn, d0, d1):
        if not ctx.get("atr_d"):
            continue
        fl = _flat(bars)
        tr = TrendRead(params)
        for m in range(STEP_MIN, len(bars) + 1, STEP_MIN):
            t = bars[m - 1]["t"] + dt.timedelta(minutes=1)
            if t.time() > dt.time(14, 45):
                break
            r = tr.update(ctx, bars[:m], t)
            if r.get("status") != "OK":
                continue
            px = float(bars[m - 1]["c"])
            if fl == px:
                continue
            pu, pd = float(r["p_up"]), float(r["p_down"])
            tot += (pu / (pu + pd) - (1.0 if fl > px else 0.0)) ** 2
            n += 1
    return tot / n if n else 1.0


def fit(dsn: str) -> dict[str, Any]:
    d0, d1 = PERIODS["DESIGN"]
    prior_rows: list[tuple[dict[str, float], int]] = []
    obs_open: list[tuple[str, int, int]] = []
    obs_ib: list[tuple[str, int, int]] = []
    rel_hi = [[1.0, 1.0, 1.0], [3.0, 3.0, 3.0]]  # counts with / all, per state (Laplace)
    for _d, bars, ctx in sessions(dsn, d0, d1):
        atr = float(ctx.get("atr_d") or 0)
        if not atr:
            continue
        st_open = day_state(bars, atr, dt.time(9, 15))
        st = day_state(bars, atr)
        prior_rows.append((prior_features(float(bars[0]["o"]), ctx), st_open))
        o30 = open_read(bars, atr, 30)
        if o30.get("type"):
            obs_open.append((o30["type"], int(o30["direction"]) or 1, st))
        ib = (max(float(b["h"]) for b in bars[:60]) - min(float(b["l"]) for b in bars[:60])) / atr
        cls = "NARROW" if ib <= float(PARAMS["IB_NARROW"]) else "WIDE" if ib >= float(PARAMS["IB_WIDE"]) else "NORMAL"
        obs_ib.append((cls, 1, st))
        slot = ctx.get("slot_vol") or {}
        hist = sum(float(v) for k, v in slot.items() if str(k) < "09:45") if slot else 0.0
        j = {1: 0, 0: 1, -1: 2}[st]
        rel_hi[1][j] += 1
        if hist > 0 and sum(float(b["v"]) for b in bars[:30]) / hist >= 1.5:
            rel_hi[0][j] += 1
    fitted: dict[str, Any] = {**fit_prior(prior_rows)}
    lo = fit_ratios(obs_open)
    fitted["LR_OPEN"] = {k: lo.get(k, PARAMS["LR_OPEN"][k]) for k in OPEN_TYPES}
    li = fit_ratios(obs_ib)
    fitted["LR_IB"] = {k: li.get(k, PARAMS["LR_IB"][k]) for k in ("NARROW", "NORMAL", "WIDE")}
    p_hi = [rel_hi[0][j] / rel_hi[1][j] for j in range(3)]
    base = sum(rel_hi[0]) / sum(rel_hi[1])
    fitted["LR_RELVOL_HIGH"] = [round(x / base, 3) for x in p_hi]
    best: tuple[float, dict[str, Any]] | None = None
    grid = []
    for hz in GRID["HAZARD"]:
        for dr in GRID["DRIFT"]:
            p = {**PARAMS, **fitted, "HAZARD": hz, "DRIFT": dr}
            b = brier_only(dsn, d0, d1, p)
            grid.append({"HAZARD": round(hz, 5), "DRIFT": dr, "brier": round(b, 5)})
            if best is None or b < best[0]:
                best = (b, {"HAZARD": hz, "DRIFT": dr})
    assert best is not None
    fitted.update(best[1])
    # the labels: on DESIGN, the earliest first call (not late) whose hit rate is no worse than the backbone's
    # moderate call on the same sessions (− HIT_TOLERANCE) and which calls on ≥ MIN_CALL_SHARE of the days
    base = evaluate(dsn, d0, d1, {**PARAMS, **fitted}, backbone=True)["first_call"]["backbone_moderate"]
    labels = []
    pick: tuple[tuple[float, float], dict[str, Any]] | None = None
    for pe, pb, mh in LABEL_GRID:
        lp = {"P_EARLY": pe, "P_EXIT": round(pe - 0.15, 2), "P_CONFIRM": round(max(pe + 0.15, 0.70), 2),
              "P_BALANCE": pb, "P_BALANCE_EXIT": round(pb - 0.10, 2), "MIN_HOLD_MIN": mh}  # fmt: skip
        fc = evaluate(dsn, d0, d1, {**PARAMS, **fitted, **lp}, backbone=False)["first_call"]["read_early_not_late"]
        row = {**lp, **{k: fc.get(k) for k in ("share_of_days", "hit_rate", "minute_median", "done_median")}}
        labels.append(row)
        ok = (fc.get("share_of_days") or 0) >= MIN_CALL_SHARE and (fc.get("hit_rate") or 0) >= (
            base.get("hit_rate") or 0
        ) - HIT_TOLERANCE
        if ok:
            key = (float(fc.get("minute_median") or 1e9), -float(fc.get("hit_rate") or 0))
            if pick is None or key < pick[0]:
                pick = (key, lp)
    if pick is not None:
        fitted.update(pick[1])
    return {"params": fitted, "design_grid": grid, "design_sessions": len(prior_rows), "label_grid": labels,
            "design_backbone_moderate": base, "labels_chosen": None if pick is None else pick[1]}  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--write", action="store_true", help="write state/learned/trend_read.json if it passes")
    a = ap.parse_args()
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    if now.weekday() < 5 and dt.time(9, 0) <= now.time() < dt.time(15, 45):
        print(json.dumps({"refused": "market hours 09:00-15:45 IST"}))
        return 2
    dsn = os.environ["ENGINE_DSN"]
    f = fit(dsn)
    params = {**PARAMS, **f["params"]}
    out: dict[str, Any] = {"fitted": f, "check": {}}
    for name in ("CONFIRM", "FINAL"):
        d0, d1 = PERIODS[name]
        out["check"][name] = evaluate(dsn, d0, min(d1, now.date().isoformat()), params)
    ok = True
    for name, ev in out["check"].items():
        fc = ev["first_call"]
        r, b = fc["read_early_not_late"], fc["backbone_moderate"]
        earlier = (r.get("minute_median") or 1e9) < (b.get("minute_median") or 0)
        accurate = (r.get("hit_rate") or 0) >= (b.get("hit_rate") or 0) - HIT_TOLERANCE
        out["check"][name]["verdict"] = {"earlier": earlier, "accurate": accurate}
        ok = ok and earlier and accurate
    out["passes"] = ok
    if a.write:
        if not ok:
            out["written"] = False
            out["why_not"] = "the read is not earlier AND as accurate as the backbone on both test periods"
        else:
            from engine.plumbing.paths import state_dir  # noqa: PLC0415

            p = state_dir() / "learned" / "trend_read.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"fitted_at": now.isoformat(timespec="seconds"), "params": f["params"],
                                     "check": out["check"]}, default=str, indent=1))  # fmt: skip
            out["written"] = str(p)
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
