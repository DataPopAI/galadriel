"""Entry / exit rules lab (owner 2026-12-16 11:08: "change the rules that lead to late entry and losses … mathematical
and statistical models … early entry with accurate confirmation"). Read-only research on the archived 1-minute
futures (galadriel.candles_1m); writes no production table; refuses 09:00–15:45 IST on weekdays.

Every rule set is simulated as TRADES on the same sessions, with the same costs, so entries and exits are compared on
money, not on labels:
* entry at the NEXT bar's open after the signal minute (no look-ahead), one position at a time, at most MAX_ENTRIES a
  day, entries 09:16–14:30, flat at 15:15; a hard stop on every trade (owner rule: a stop from entry, always);
* cost COST_PTS futures points a round trip (an at-the-money option's spread + slippage + fees ≈ 1.5 premium points
  at delta ≈ 0.5 — a stated assumption; the option-premium replay on the recordings since 2026-12-02 checks it);
* results in futures points (net): trades, hit rate, mean, median, total, the daily-P&L Sharpe (√250), max drawdown,
  and ENTRY TIMING on the hindsight trend legs (tools/trend_nowcast_lab.truth, evaluation only): minutes after the
  leg's start and the share of the leg's move already done at entry.

Entry rules (the research behind each is in the project doc claude/ENTRY_RULES_RESEARCH.md):
* CURRENT — the confirmed-direction backbone today (MRTIE price backbone at MODERATE or stronger, no direction before
  two complete 15-minute bars). The live gate also needs order flow / options confirmation, which has no history, so
  this baseline is if anything EARLIER than the real system.
* NOISE — the time-of-day noise area (Zarattini, Aziz & Barbon 2024): σ_j = mean over the previous 14 sessions of
  |close at minute j / that session's open − 1|; UB_j = max(open, previous close)·(1 + b·σ_j), LB_j = min(open,
  previous close)·(1 − b·σ_j); long when a check-minute close is above UB, short below LB; checks every ``m`` minutes.
* EARLY — MRTIE's early layer v3 DEVELOPING flag (agents/mrtie_early.py), the same code as live.
* each with an optional EXTENSION GUARD: no entry when price is already more than ``ext``·ATR_d beyond VWAP in the
  trade's direction (the late-entry problem of 2026-12-16 09:57), and an optional META-LABEL filter (a logistic model
  fitted on DESIGN predicts whether the trade nets > 0 from what is known at entry; entries below ``p_min`` skipped).
Exit rules:
* VWAP — the paper's trailing stop: long stop = max(UB_t, VWAP_t), short = min(LB_t, VWAP_t), checked on each close;
  plus the hard initial stop.
* FIXED — stop ``s``·ATR_d, target 2R, breakeven after 1R (close to today's premium-stop plans, in index points).
Choice on DESIGN (2019–22) only; CONFIRM (2023–24) and FINAL (2025–) are tests. A rule set PASSES when on both tests
its daily Sharpe and total are above CURRENT's with no worse max drawdown, and its median entry is earlier in the leg.
"""

from __future__ import annotations

import argparse
import datetime as dt
import itertools
import json
import math
import os
import sys
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

import numpy as np

from agents.daytype import context_from_days
from agents.mrtie_early import early_states, path_of
from engine.plumbing.paths import state_dir
from tools.trend_nowcast_lab import EVAL_LEG_MIN, backbone_path, legs, truth
from tools.trend_read_fit import PERIODS

COST_PTS = 3.0
MAX_ENTRIES = 3
ENTRY_FROM, ENTRY_TO, FLAT_AT = dt.time(9, 16), dt.time(14, 30), dt.time(15, 15)
NOISE_DAYS = 14
HARD_STOP_ATR = 0.20  # the hard initial stop for every rule set: 0.20·ATR_d from entry (≈ 45–60 Nifty points)
CURRENT_FROM = dt.time(9, 45)
GRID_NOISE = {"m": (1, 5, 15, 30), "b": (0.8, 1.0, 1.25), "ext": (0.25, 0.4, 0.6, 9.0)}
GRID_FIXED = {"s": (0.10, 0.15, 0.20)}
META_FEATURES = ("min_since_open", "ext_vwap_atr", "band_excess_sigma", "er15", "move_open_atr", "gap_atr",
                 "first30_atr", "vwap_slope_atr", "rv_ratio")  # fmt: skip


# -- data ---------------------------------------------------------------------------------------------------------
def raw_sessions(dsn: str, d0: str, d1: str) -> Iterator[tuple[str, list[dict[str, Any]], dict[str, Any],
                                                                    list[list[dict[str, Any]]]]]:  # fmt: skip
    """(date, bars, context from the previous sessions, the previous NOISE_DAYS sessions' bars) for 09:15 sessions."""
    from tools.router_backtest import sessions as rb  # noqa: PLC0415

    hist: deque[list[dict[str, Any]]] = deque(maxlen=25)
    for d, bars in rb(dsn, d0, d1):
        if d0 <= d <= d1 and len(hist) >= 21 and bars and bars[0]["t"].time() == dt.time(9, 15) and len(bars) >= 360:
            yield d, bars, context_from_days(list(hist)), list(hist)[-NOISE_DAYS:]
        hist.append(bars)


def noise_sigma(prev: Sequence[Sequence[Mapping[str, Any]]], n: int) -> np.ndarray:
    """σ_j for minute j = 0 … n−1: the mean over the previous sessions of |close_j / open_0 − 1| (missing → NaN)."""
    rows = []
    for day in prev:
        o = float(day[0]["o"])
        c = np.full(n, np.nan)
        m = min(n, len(day))
        c[:m] = [abs(float(b["c"]) / o - 1) for b in day[:m]]
        rows.append(c)
    return np.nanmean(np.vstack(rows), axis=0) if rows else np.full(n, np.nan)


def session_arrays(bars: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any],
                   prev: Sequence[Sequence[Mapping[str, Any]]]) -> dict[str, Any]:  # fmt: skip
    n = len(bars)
    o = np.array([float(b["o"]) for b in bars])
    h = np.array([float(b["h"]) for b in bars])
    lo = np.array([float(b["l"]) for b in bars])
    c = np.array([float(b["c"]) for b in bars])
    v = np.array([float(b.get("v") or 0.0) for b in bars])
    tp = (h + lo + c) / 3
    cv = np.cumsum(v)
    vwap = np.where(cv > 0, np.cumsum(tp * v) / np.maximum(cv, 1e-9), np.cumsum(tp) / np.arange(1, n + 1))
    prof = ctx.get("noise_sigma") or {}
    if prof:  # the live system's own profile (agents/daytype.noise_profile), looked up by clock minute
        sig = np.array([prof.get(b["t"].strftime("%H:%M"), np.nan) for b in bars], dtype=float)
    else:
        sig = noise_sigma(prev, n)
    pc = float(ctx.get("prev_close") or o[0])
    return {"t": [b["t"] for b in bars], "o": o, "h": h, "l": lo, "c": c, "vwap": vwap, "sig": sig,
            "hi_ref": max(o[0], pc), "lo_ref": min(o[0], pc), "atr": float(ctx["atr_d"]), "prev_close": pc}  # fmt: skip


# -- features at a minute (known at its close) ----------------------------------------------------------------------
def features_at(a: Mapping[str, Any], i: int, side: int, b: float) -> list[float]:
    c, atr, vw, o0 = a["c"], a["atr"], a["vwap"], a["o"][0]
    sg = a["sig"][i] if np.isfinite(a["sig"][i]) else 0.0
    ub, lb = a["hi_ref"] * (1 + b * sg), a["lo_ref"] * (1 - b * sg)
    band_px = max(a["hi_ref"] * sg, 1e-6)
    excess = ((c[i] - ub) if side > 0 else (lb - c[i])) / band_px
    seg = c[max(0, i - 15) : i + 1]
    path = float(np.abs(np.diff(seg)).sum()) if len(seg) > 1 else 0.0
    er = abs(seg[-1] - seg[0]) / path if path > 0 else 0.0
    f30 = (c[min(i, 15)] - o0) / atr
    vs = (vw[i] - vw[max(0, i - 10)]) / atr * side
    rv = np.std(np.diff(c[max(0, i - 15) : i + 1])) if i >= 3 else 0.0
    rv0 = np.std(np.diff(c[: i + 1])) if i >= 3 else 0.0
    return [float(i), (c[i] - vw[i]) / atr * side, excess, er, (c[i] - o0) / atr * side,
            (o0 - a["prev_close"]) / atr * side, f30 * side, vs, rv / rv0 if rv0 > 0 else 1.0]  # fmt: skip


# -- signals --------------------------------------------------------------------------------------------------------
def noise_signal(a: Mapping[str, Any], b: float) -> np.ndarray:
    sg = np.nan_to_num(a["sig"], nan=np.inf)
    up = a["c"] > a["hi_ref"] * (1 + b * sg)
    dn = a["c"] < a["lo_ref"] * (1 - b * sg)
    return np.where(up, 1, np.where(dn, -1, 0))


def flips_to_signal(path: Sequence[int]) -> np.ndarray:
    """A state path (±1 / 0) as a signal that is on while the state is on (entries happen on its check minutes)."""
    return np.asarray(path, dtype=int)


# -- simulation -----------------------------------------------------------------------------------------------------
def simulate(a: Mapping[str, Any], sig: np.ndarray, rule: Mapping[str, Any],
             accept: Callable[[int, int], bool] | None = None) -> list[dict[str, Any]]:  # fmt: skip
    """Trades of one session. ``rule``: m (check every m minutes), ext (extension guard, ATR_d), exit (VWAP / FIXED),
    s (FIXED stop, ATR_d), b (noise multiplier for the VWAP exit's band). ``accept(i, side)`` = the meta filter."""
    c, o, h, lo, t, vw, atr = a["c"], a["o"], a["h"], a["l"], a["t"], a["vwap"], a["atr"]
    n = len(c)
    m, ext, ex, b = int(rule.get("m", 1)), float(rule.get("ext", 9.0)), str(rule.get("exit", "VWAP")), \
        float(rule.get("b", 1.0))  # fmt: skip
    sg = np.nan_to_num(a["sig"], nan=0.0)
    trades: list[dict[str, Any]] = []
    pos = None
    for i in range(n - 1):
        tm = t[i].time()
        if pos is not None:
            u = pos["side"]
            # hard / fixed stop touched inside bar i (checked before anything else: the conservative order)
            if (u > 0 and lo[i] <= pos["stop"]) or (u < 0 and h[i] >= pos["stop"]):
                px = pos["stop"] if (o[i] - pos["stop"]) * u > 0 else o[i]
                trades.append({**pos, "exit_i": i, "exit": px, "why": "STOP"})
                pos = None
            elif ex == "FIXED" and pos.get("target") is not None and (
                    (u > 0 and h[i] >= pos["target"]) or (u < 0 and lo[i] <= pos["target"])):  # fmt: skip
                trades.append({**pos, "exit_i": i, "exit": pos["target"], "why": "TARGET"})
                pos = None
            elif tm >= FLAT_AT:
                trades.append({**pos, "exit_i": i + 1, "exit": o[i + 1], "why": "EOD"})
                pos = None
            elif ex == "VWAP":
                band = a["hi_ref"] * (1 + b * sg[i]) if u > 0 else a["lo_ref"] * (1 - b * sg[i])
                trail = max(band, vw[i]) if u > 0 else min(band, vw[i])
                if (c[i] - trail) * u < 0:
                    trades.append({**pos, "exit_i": i + 1, "exit": o[i + 1], "why": "TRAIL"})
                    pos = None
            elif ex == "FIXED" and not pos.get("be") and (c[i] - pos["entry"]) * u >= pos["risk"]:
                pos["stop"], pos["be"] = pos["entry"], True  # breakeven after 1R (the stop only tightens)
            if pos is not None:
                continue
        if not (ENTRY_FROM <= tm <= ENTRY_TO) or len(trades) >= MAX_ENTRIES or i % m:
            continue
        u = int(sig[i])
        if not u or (c[i] - vw[i]) * u > ext * atr:
            continue
        if trades and trades[-1]["side"] == u and trades[-1]["exit_i"] > i - 5:
            continue  # no immediate same-side re-entry after an exit (5 minutes)
        if accept is not None and not accept(i, u):
            continue
        entry = o[i + 1]
        risk = (float(rule.get("s", HARD_STOP_ATR)) if ex == "FIXED" else HARD_STOP_ATR) * atr
        pos = {"side": u, "entry_i": i + 1, "signal_i": i, "entry": entry, "stop": entry - u * risk, "risk": risk,
               "target": entry + u * 2 * risk if ex == "FIXED" else None}  # fmt: skip
    if pos is not None:
        trades.append({**pos, "exit_i": n - 1, "exit": c[-1], "why": "EOD"})
    for tr in trades:
        tr["pts"] = (tr["exit"] - tr["entry"]) * tr["side"] - COST_PTS
    return trades


def summarise(days: Sequence[tuple[Mapping[str, Any], list[dict[str, Any]], Sequence[int]]]) -> dict[str, Any]:
    """days: (arrays, trades, truth labels)."""
    pts, daily, after, done = [], [], [], []
    for a, trades, y in days:
        daily.append(sum(tr["pts"] for tr in trades))
        pts += [tr["pts"] for tr in trades]
        c = a["c"]
        for s, e, d in legs(y):
            if e - s + 1 < EVAL_LEG_MIN:
                continue
            first = next((tr for tr in trades if tr["side"] == d and s <= tr["signal_i"] <= e), None)
            if first is None:
                continue
            base = c[max(s - 1, 0)]
            mv = (c[e] - base) * d
            after.append(first["signal_i"] - s)
            if mv > 0:
                done.append((first["entry"] - base) * d / mv)
    d_arr = np.asarray(daily)
    eq = np.cumsum(d_arr)
    dd = float(np.max(np.maximum.accumulate(eq) - eq)) if len(eq) else 0.0

    def r(x: float, k: int = 2) -> float:
        return round(float(x), k)

    return {"sessions": len(days), "trades": len(pts), "trades_per_day": r(len(pts) / max(len(days), 1)),
            "hit_rate": r(np.mean([p > 0 for p in pts]), 3) if pts else None,
            "mean_pts": r(np.mean(pts)) if pts else None, "median_pts": r(np.median(pts)) if pts else None,
            "total_pts": r(np.sum(pts), 1), "daily_sharpe": r(np.mean(d_arr) / np.std(d_arr) * math.sqrt(250))
            if len(d_arr) > 1 and np.std(d_arr) > 0 else None, "max_drawdown_pts": r(dd, 1),
            "entry_after_leg_start_median_min": r(np.median(after), 1) if after else None,
            "move_done_at_entry_median": r(np.median(done), 3) if done else None,
            "legs_entered": len(after)}  # fmt: skip


# -- meta-label (binary logistic, numpy) -----------------------------------------------------------------------------
def fit_binary(x: np.ndarray, y: np.ndarray, ridge: float = 1.0, iters: int = 500) -> dict[str, Any]:
    mu, sd = x.mean(0), x.std(0) + 1e-9
    z = np.hstack([(x - mu) / sd, np.ones((len(x), 1))])
    w = np.zeros(z.shape[1])
    pw = len(y) / (2 * max(y.sum(), 1))
    nw = len(y) / (2 * max(len(y) - y.sum(), 1))
    sw = np.where(y > 0, pw, nw)
    for _ in range(iters):
        p = 1 / (1 + np.exp(-z @ w))
        g = z.T @ ((p - y) * sw) / len(y) + ridge * np.r_[w[:-1], 0.0] / len(y)
        w -= 0.5 * g
    return {"mu": mu.tolist(), "sd": sd.tolist(), "w": w.tolist(), "features": list(META_FEATURES)}


def predict_binary(mdl: Mapping[str, Any], x: Sequence[float]) -> float:
    z = (np.asarray(x) - np.asarray(mdl["mu"])) / np.asarray(mdl["sd"])
    return float(1 / (1 + np.exp(-(z @ np.asarray(mdl["w"][:-1]) + mdl["w"][-1]))))


# -- the experiment -------------------------------------------------------------------------------------------------
def load(dsn: str, d0: str, d1: str) -> list[dict[str, Any]]:
    out = []
    for d, bars, ctx, prev in raw_sessions(dsn, d0, d1):
        if not ctx.get("atr_d"):
            continue
        a = session_arrays(bars, ctx, prev)
        y = truth(list(a["c"]), a["atr"])
        bb = backbone_path(bars, ctx)
        cur = [u if t.time() >= CURRENT_FROM else 0 for u, t in zip(bb, a["t"], strict=True)]
        dev = path_of(early_states(bars, ctx, None, bb), "DEVELOPING")
        out.append({"d": d, "a": a, "y": y, "current": cur, "early": dev})
    return out


def run_rule(data: Sequence[Mapping[str, Any]], entry: str, rule: Mapping[str, Any],
             meta: Mapping[str, Any] | None = None) -> tuple[dict[str, Any], list[Any]]:  # fmt: skip
    days = []
    bb = float(rule.get("b", 1.0))
    for s in data:
        a = s["a"]
        sig = noise_signal(a, bb) if entry == "NOISE" else flips_to_signal(s[entry.lower()])
        acc = None
        if meta is not None:
            mdl, pmin = meta["model"], float(meta["p_min"])

            def acc(i: int, u: int, a: Mapping[str, Any] = a, mdl: Mapping[str, Any] = mdl,
                    pmin: float = pmin) -> bool:  # fmt: skip
                return predict_binary(mdl, features_at(a, i, u, bb)) >= pmin

        days.append((a, simulate(a, sig, rule, acc), s["y"]))
    return summarise(days), days


def meta_fit(days: Sequence[tuple[Mapping[str, Any], list[dict[str, Any]], Any]], b: float) -> dict[str, Any] | None:
    xs, ys = [], []
    for a, trades, _ in days:
        for tr in trades:
            xs.append(features_at(a, tr["signal_i"], tr["side"], b))
            ys.append(1.0 if tr["pts"] > 0 else 0.0)
    if len(xs) < 200:
        return None
    return fit_binary(np.asarray(xs), np.asarray(ys))


def score_key(s: Mapping[str, Any]) -> float:
    return float(s.get("daily_sharpe") or -9.0)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--day", help="only replay this session (YYYY-MM-DD) with the chosen rules; prints its trades")
    ap.add_argument("--from-date", default=None, help="test sessions from this date (e.g. 2026-12-03) as an extra arm")
    ap.add_argument("--write", action="store_true", help="save the chosen rule set and its verdict for the live gate")
    a = ap.parse_args()
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    if now.weekday() < 5 and dt.time(9, 0) <= now.time() < dt.time(15, 45):
        print(json.dumps({"refused": "market hours 09:00-15:45 IST"}))
        return 2
    dsn = os.environ["ENGINE_DSN"]
    d0, d1 = PERIODS["DESIGN"]
    design = load(dsn, d0, d1)
    out: dict[str, Any] = {"design_sessions": len(design), "cost_pts": COST_PTS, "design": {}, "test": {}}
    # 1) exits, on the plain noise rule (m 30, b 1 — the paper's base) and on CURRENT entries
    ex_rows = []
    for entry in ("CURRENT", "NOISE"):
        exits: list[dict[str, Any]] = [{"exit": "VWAP"}, *({"exit": "FIXED", "s": s} for s in GRID_FIXED["s"])]
        for ex in exits:
            rule = {"m": 30 if entry == "NOISE" else 1, "b": 1.0, **ex}
            ex_rows.append({"entry": entry, "rule": rule, **run_rule(design, entry, rule)[0]})
    out["design"]["exits"] = ex_rows
    best_exit = max((r for r in ex_rows if r["entry"] == "NOISE"), key=score_key)["rule"]
    cur_exit = max((r for r in ex_rows if r["entry"] == "CURRENT"), key=score_key)["rule"]
    ex_keys = {k: v for k, v in best_exit.items() if k in ("exit", "s")}
    # 2) entries on the chosen exit: noise grid, early layer, each with the extension guard
    rows = []
    for m, b, ext in itertools.product(GRID_NOISE["m"], GRID_NOISE["b"], GRID_NOISE["ext"]):
        rule = {"m": m, "b": b, "ext": ext, **ex_keys}
        rows.append({"entry": "NOISE", "rule": rule, **run_rule(design, "NOISE", rule)[0]})
    for ext in GRID_NOISE["ext"]:
        rule = {"m": 1, "b": 1.0, "ext": ext, **ex_keys}
        rows.append({"entry": "EARLY", "rule": rule, **run_rule(design, "EARLY", rule)[0]})
    ok = [r for r in rows if (r["trades_per_day"] or 0) >= 0.3]
    best = max(ok or rows, key=score_key)
    out["design"]["entries_top"] = sorted(rows, key=score_key, reverse=True)[:15]
    out["chosen"] = {"entry": best["entry"], "rule": best["rule"]}
    # 3) meta-label on the chosen rule (fit on DESIGN trades; p_min chosen on DESIGN)
    _, best_days = run_rule(design, best["entry"], best["rule"])
    mdl = meta_fit(best_days, float(best["rule"].get("b", 1.0)))
    meta = None
    if mdl is not None:
        cands = []
        for p in (0.45, 0.50, 0.55, 0.60):
            s = run_rule(design, best["entry"], best["rule"], {"model": mdl, "p_min": p})[0]
            cands.append({"p_min": p, **s})
        out["design"]["meta"] = cands
        bm = max(cands, key=score_key)
        if score_key(bm) > score_key(best):
            meta = {"model": mdl, "p_min": bm["p_min"]}
    out["chosen"]["meta_p_min"] = None if meta is None else meta["p_min"]
    # 4) tests: CURRENT (its best exit) vs the chosen rule set, same sessions
    passes = True
    periods = [("CONFIRM", *PERIODS["CONFIRM"]), ("FINAL", *PERIODS["FINAL"])]
    if a.from_date:
        periods.append(("SINCE_" + a.from_date, a.from_date, PERIODS["FINAL"][1]))
    # the live change is the ENTRY gate only (exits stay with the position supervisor), so the deploy verdict compares
    # entries on the same exit: the FIXED stop / 2R target / breakeven exit, the closest to today's premium-stop plans
    live_exit = {"exit": "FIXED", "s": 0.15}
    new_live = {**{k: v for k, v in best["rule"].items() if k not in ("exit", "s")}, **live_exit}
    out["deploy_rule"] = {"entry": best["entry"], "rule": new_live}
    for name, p0, p1 in periods:
        data = load(dsn, p0, min(p1, now.date().isoformat()))
        cur = run_rule(data, "CURRENT", live_exit)[0]
        new = run_rule(data, best["entry"], new_live)[0]
        research = {
            "current_best_exit": run_rule(data, "CURRENT", cur_exit)[0],
            "new_chosen_exit": run_rule(data, best["entry"], best["rule"])[0],
            "new_chosen_exit_meta": run_rule(data, best["entry"], best["rule"], meta)[0] if meta else None,
        }
        v = {"sharpe_better": score_key(new) > score_key(cur), "total_better": new["total_pts"] > cur["total_pts"],
             "drawdown_not_worse": new["max_drawdown_pts"] <= cur["max_drawdown_pts"] * 1.1,
             "earlier": (new["entry_after_leg_start_median_min"] or 99) < (cur["entry_after_leg_start_median_min"]
                                                                          or 99)}  # fmt: skip
        out["test"][name] = {"current": cur, "new": new, "research_arms": research, "verdict": v}
        if not name.startswith("SINCE_"):
            passes = passes and all(v.values())
    out["passes"] = passes
    if a.day:
        data = load(dsn, a.day, a.day)
        for s in data:
            arms = (
                ("current", "CURRENT", live_exit, None),
                ("new", best["entry"], new_live, None),
                ("new_chosen_exit", best["entry"], best["rule"], None),
            )
            for label, ent, rule, mt in arms:
                _, days = run_rule([s], ent, rule, mt)
                out.setdefault("day", {})[label] = [
                    {"signal": str(s["a"]["t"][tr["signal_i"]])[11:16], "side": "CE" if tr["side"] > 0 else "PE",
                     "entry": round(tr["entry"], 1), "exit_t": str(s["a"]["t"][min(tr["exit_i"], len(s["a"]["t"]) - 1)])
                     [11:16], "exit": round(tr["exit"], 1), "why": tr["why"], "net_pts": round(tr["pts"], 1)}
                    for tr in days[0][1]]  # fmt: skip
    if mdl is not None:
        out["meta_model"] = mdl
    if a.write:  # the live gate reads this (agents/noise_area.py); passes False keeps the RECORD rules
        dest = state_dir() / "learned" / "entry_rules.json"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(
            json.dumps(
                {
                    "entry": best["entry"],
                    "rule": {k: new_live[k] for k in ("m", "b", "ext") if k in new_live},
                    "passes": passes,
                    "fitted": now.isoformat(timespec="seconds"),
                    "verdict": {k: v["verdict"] for k, v in out["test"].items()},
                },
                indent=1,
            )
        )
        out["written"] = str(dest)
    json.dump(out, sys.stdout, indent=1, default=str)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
