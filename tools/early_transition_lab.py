"""Early trend-transition lab v3 (owner 2026-12-16 08:34 spec, 09:09 audit): calibrates agents/mrtie_early.py on
2019–2022 and replays the SAME sessions through the current MRTIE price backbone and the new layers on 2023–24 and
2025–26. Read-only (writes no production table); refuses 09:00–15:45 IST on weekdays. ``--write`` saves
state/learned/early_transition.json (the layer stays advisory either way).

Evaluation (ex-post labels are used ONLY here, never by the detector):
* truth = trend scanning (tools/trend_nowcast_lab.truth): every 20/30/45-minute window with |move| ≥ 0.12·ATR_d and
  efficiency ≥ 0.50 labels its whole leg UP / DOWN, the rest BALANCE; legs ≥ 15 minutes are scored.
* arms: EARLY (layer A: a potential or developing flag), DEVELOPING (layer B), BACKBONE (the current MRTIE price
  backbone at MODERATE or stronger — the confirmed layer's price part; order flow / options have no history).
* score(): fair delay (a missed leg counts its length), % of the leg done at detection, detected share,
  wrong-direction minutes, false trend minutes on BALANCE (the false-alarm rate), label changes a day.
* per leg (``legs_table``): leg start / end time and price, and for each arm the first flag in the leg's direction
  inside the leg (time, price, minutes after the start, % of the leg's move done).
* extra(): false transitions (a new flag with no same-direction truth within 5 minutes), false reversals (a flag that
  flips while the truth keeps the old side), missed transitions, MISSED REVERSALS (legs against the backbone's
  direction at their start that the arm never flags), consolidation precision / recall, warning→backbone within 60
  minutes, the futures move 15 / 30 minutes after a flag net of COST_PTS.
* features(): the correlation matrix of the price measures (z₅, z₁₅, z₃₀, CUSUM⁺ − CUSUM⁻, signed ER₁₅,
  acceleration) on DESIGN and each one's incremental contribution: a class-balanced multinomial logistic fit on DESIGN
  with all features vs leaving each out, scored (accuracy, log-loss) on CONFIRM — measured, not assumed (audit A6).
* choice on DESIGN only: the smallest DEVELOPING fair delay (then EARLY delay) among parameter sets with EARLY false
  alarms ≤ FA_EARLY, DEVELOPING false alarms ≤ FA_DEV and DEVELOPING wrong-direction minutes ≤ WRONG_MAX — separate
  caps for the separate layers (audit A2).
* pass: on BOTH test periods DEVELOPING is ≥ 10 minutes earlier (median fair delay) than the backbone with a
  false-alarm rate no higher than the backbone's and wrong-direction ≤ WRONG_MAX, AND it misses no more reversals.
Limits: 1-minute closes only — the live path's intrabar gain (0–60 s) and the order-flow family (OFI / VDI, recorded
since 2026-12-02) are measured on the recordings; option entry quality has no premium history (INSUFFICIENT DATA);
"a valid strategy entry earlier" needs a strategy replay with the early layer (REQUIRES FURTHER INVESTIGATION).
"""

from __future__ import annotations

import argparse
import datetime as dt
import itertools
import json
import os
import sys
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from agents.mrtie_early import DEFAULTS, LEARNED, early_trace, path_of
from engine.plumbing.paths import state_dir
from tools.trend_nowcast_lab import (
    END_MIN,
    EVAL_LEG_MIN,
    START_MIN,
    backbone_path,
    fit_logit,
    legs,
    predict,
    score,
    truth,
)
from tools.trend_read_fit import PERIODS, sessions

FA_EARLY = 0.25  # false trend minutes on BALANCE for EARLY warnings (the backbone runs at 0.34–0.36)
FA_DEV = 0.12  # … for DEVELOPING
WRONG_MAX = 0.02  # minutes flagged against the truth
COST_PTS = 3.0  # futures-point proxy for spread + slippage + fees of one option round trip (research default)
GRID = {"z_early": (1.0, 1.5, 2.0), "z_dev": (2.0, 2.5, 3.0), "floor_early": (0.04, 0.06, 0.08),
        "floor_dev": (0.04, 0.06, 0.08), "h": (3.0, 5.0)}  # fmt: skip
FEAT = ("z5", "z15", "z30", "cusum_net", "er15_signed", "acceleration")
ARMS = (("early", "early_layer_A"), ("dev", "developing_layer_B"), ("bb", "backbone_current"))


def win(seq: Sequence[Any]) -> list[Any]:
    return list(seq[START_MIN:END_MIN])


def load(dsn: str, d0: str, d1: str) -> list[dict[str, Any]]:
    out = []
    for d, bars, ctx in sessions(dsn, d0, d1):
        atr = float(ctx.get("atr_d") or 0)
        if not atr or len(bars) < END_MIN + 30:
            continue
        cl = [float(b["c"]) for b in bars]
        out.append({"d": d, "bars": bars, "ctx": ctx, "y": truth(cl, atr), "c": cl,
                    "bb": backbone_path(bars, ctx)})  # fmt: skip
    return out


def run(data: Sequence[dict[str, Any]], prm: Mapping[str, float], keep_features: bool = False) -> None:
    for s in data:
        tr = early_trace(s["bars"], s["ctx"], prm, s.get("bb"))
        st = [(a, b) for a, b, _ in tr]
        s["early"], s["dev"] = path_of(st, "EARLY"), path_of(st, "DEVELOPING")
        s["early_cons"] = [a == "POTENTIAL_CONSOLIDATION" for a, _ in st]
        if keep_features:
            rows = []
            for _, _, m in tr:
                er = m.get("er15")
                net = m.get("move15") or 0.0
                rows.append([m.get("z5"), m.get("z15"), m.get("z30"),
                             (m.get("cusum_up") or 0.0) - (m.get("cusum_down") or 0.0),
                             None if er is None else er * (1 if net > 0 else -1 if net < 0 else 0),
                             m.get("acceleration")])  # fmt: skip
            s["feat"] = rows


def scored(data: Sequence[Mapping[str, Any]], key: str) -> dict[str, Any]:
    return score([(win(s["y"]), win(s[key]), win(s["c"])) for s in data])


def events(path: Sequence[int]) -> list[tuple[int, int]]:
    """(minute, direction) where a flag starts or changes side."""
    return [(i, path[i]) for i in range(len(path)) if path[i] and (i == 0 or path[i] != path[i - 1])]


def extra(days: Sequence[Mapping[str, Any]], key: str) -> dict[str, Any]:
    ev_n = false_ev = conv = rev_n = false_rev = missed = nleg = 0
    rev_legs = rev_missed = 0
    cons_tp = cons_fp = cons_fn = 0
    fwd15: list[float] = []
    fwd30: list[float] = []
    for s in days:
        y, pth, cl, bb = win(s["y"]), win(s[key]), win(s["c"]), win(s["bb"])
        for i, u in events(pth):
            ev_n += 1
            false_ev += not any(y[j] == u for j in range(i, min(i + 6, len(y))))
            conv += any(bb[j] == u for j in range(i, min(i + 61, len(bb))))
            if i + 15 < len(cl):
                fwd15.append((cl[i + 15] - cl[i]) * u - COST_PTS)
            if i + 30 < len(cl):
                fwd30.append((cl[i + 30] - cl[i]) * u - COST_PTS)
        for i in range(1, len(pth)):
            if pth[i] and pth[i - 1] and pth[i] == -pth[i - 1]:
                rev_n += 1
                false_rev += y[i] == pth[i - 1]
        for a, b, d in legs(y):
            if b - a + 1 < EVAL_LEG_MIN:
                continue
            nleg += 1
            hit = any(pth[j] == d for j in range(a, b + 1))
            missed += not hit
            if bb[a] == -d:  # a leg against the backbone's held direction: a reversal
                rev_legs += 1
                rev_missed += not hit
        if key == "early":
            for c_, t_ in zip(win(s["early_cons"]), y, strict=True):
                cons_tp += bool(c_) and t_ == 0
                cons_fp += bool(c_) and t_ != 0
                cons_fn += (not c_) and t_ == 0

    def r(a: float, b: float) -> float | None:
        return round(a / b, 4) if b else None

    def q(xs: list[float]) -> dict[str, Any]:
        return {"n": len(xs), "mean_pts": round(float(np.mean(xs)), 2) if xs else None,
                "median_pts": round(float(np.median(xs)), 2) if xs else None,
                "win_share": round(float(np.mean([x > 0 for x in xs])), 3) if xs else None}  # fmt: skip

    out = {"events": ev_n, "false_transition_share": r(false_ev, ev_n), "missed_transition_share": r(missed, nleg),
           "reversal_legs": rev_legs, "missed_reversal_share": r(rev_missed, rev_legs), "flips": rev_n,
           "false_reversal_share": r(false_rev, rev_n), "warning_to_backbone_60m": r(conv, ev_n),
           "entry_fwd15_net": q(fwd15), "entry_fwd30_net": q(fwd30)}  # fmt: skip
    if key == "early":
        out["consolidation_precision"] = r(cons_tp, cons_tp + cons_fp)
        out["consolidation_recall"] = r(cons_tp, cons_tp + cons_fn)
    return out


def legs_table(days: Sequence[Mapping[str, Any]], limit: int = 40) -> dict[str, Any]:
    """Per leg: start / end and, per arm, the first flag in the leg's direction inside it (time, price, delay, % done);
    medians over all legs and the first ``limit`` rows."""
    rows: list[dict[str, Any]] = []
    stats: dict[str, dict[str, Any]] = {k: {"delay": [], "done": [], "hit": 0} for k, _ in ARMS}
    for s in days:
        y, cl = win(s["y"]), win(s["c"])
        ts = win([b["t"] for b in s["bars"]])
        for a, b, d in legs(y):
            if b - a + 1 < EVAL_LEG_MIN:
                continue
            base = cl[max(a - 1, 0)]
            mv = (cl[b] - base) * d
            row: dict[str, Any] = {"date": s["d"], "dir": "UP" if d > 0 else "DOWN", "start": str(ts[a])[11:16],
                                   "end": str(ts[b])[11:16], "start_price": base, "move_pts": round(mv, 1)}  # fmt: skip
            for key, _ in ARMS:
                pth = win(s[key])
                hit = next((i for i in range(a, b + 1) if pth[i] == d), None)
                if hit is None:
                    row[key] = None
                    continue
                done = (cl[hit] - base) * d / mv if mv > 0 else None
                row[key] = {"t": str(ts[hit])[11:16], "price": cl[hit], "after_min": hit - a,
                            "done": None if done is None else round(done, 3)}  # fmt: skip
                stats[key]["delay"].append(hit - a)
                stats[key]["hit"] += 1
                if done is not None:
                    stats[key]["done"].append(done)
            rows.append(row)

    def med(xs: list[float]) -> float | None:
        return round(float(np.median(xs)), 3) if xs else None

    summ = {lbl: {"legs": len(rows), "flagged": stats[k]["hit"],
                  "median_after_min_when_flagged": med(stats[k]["delay"]),
                  "median_done_when_flagged": med(stats[k]["done"])} for k, lbl in ARMS}  # fmt: skip
    return {"summary": summ, "rows": rows[:limit]}


def features(design: Sequence[Mapping[str, Any]], test: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Correlation of the price measures (DESIGN) and each one's incremental contribution (fit DESIGN, score test)."""

    def mat(days: Sequence[Mapping[str, Any]], step: int) -> tuple[np.ndarray, np.ndarray]:
        xs, ys = [], []
        for s in days:
            f, y = win(s["feat"]), win(s["y"])
            for i in range(0, len(f), step):
                if all(v is not None for v in f[i]):
                    xs.append(f[i])
                    ys.append(1 - y[i])  # UP 0, BALANCE 1, DOWN 2
        return np.asarray(xs, dtype=float), np.asarray(ys, dtype=int)

    xd, yd = mat(design, 3)
    xt, yt = mat(test, 3)
    if len(xd) < 100 or len(xt) < 100:
        return {"status": "INSUFFICIENT DATA", "rows_design": len(xd), "rows_test": len(xt)}
    corr = np.corrcoef(xd.T)

    def evaluate(cols: list[int]) -> dict[str, float]:
        mdl = fit_logit(xd[:, cols], yd, iters=250)
        p = predict(mdl, xt[:, cols])
        acc = float((p.argmax(1) == yt).mean())
        ll = float(-np.mean(np.log(p[np.arange(len(yt)), yt] + 1e-12)))
        return {"accuracy": round(acc, 4), "log_loss": round(ll, 4)}

    allc = list(range(len(FEAT)))
    full = evaluate(allc)
    loo = {}
    for j, name in enumerate(FEAT):
        e = evaluate([c for c in allc if c != j])
        loo[name] = {**e, "log_loss_increase_without": round(e["log_loss"] - full["log_loss"], 4)}
    alone = {name: evaluate([j]) for j, name in enumerate(FEAT)}
    return {"features": list(FEAT), "correlation": np.round(corr, 3).tolist(), "all": full,
            "leave_one_out": loo, "alone": alone, "rows_design": len(xd), "rows_test": len(xt)}  # fmt: skip


def choose(design: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    keys = list(GRID)
    for combo in itertools.product(*(GRID[k] for k in keys)):
        prm = {**DEFAULTS, **dict(zip(keys, combo, strict=True))}
        if prm["z_dev"] <= prm["z_early"] or prm["floor_dev"] < prm["floor_early"] - 1e-9:
            continue  # the developing layer is never looser than the early one
        run(design, prm)
        e, d = scored(design, "early"), scored(design, "dev")
        cols = ("delay_median_min", "false_trend_share_of_balance", "wrong_direction_share", "detected_share")
        rows.append({"params": {k: prm[k] for k in keys}, "early": {k: e[k] for k in cols},
                     "dev": {k: d[k] for k in cols}})  # fmt: skip
    ok = [r for r in rows if r["early"]["false_trend_share_of_balance"] <= FA_EARLY
          and r["dev"]["false_trend_share_of_balance"] <= FA_DEV
          and r["dev"]["wrong_direction_share"] <= WRONG_MAX]  # fmt: skip
    pool = ok or rows
    best = min(pool, key=lambda r: (r["dev"]["delay_median_min"] or 1e9, r["early"]["delay_median_min"] or 1e9))
    return {"best": best, "feasible": len(ok), "searched": len(rows),
            "grid_top": sorted(pool, key=lambda r: r["dev"]["delay_median_min"] or 1e9)[:15]}  # fmt: skip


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
    design = load(dsn, d0, d1)
    ch = choose(design)
    prm = {**DEFAULTS, **ch["best"]["params"]}
    out: dict[str, Any] = {
        "design_sessions": len(design), "chosen": ch["best"], "feasible": ch["feasible"], "searched": ch["searched"],
        "grid_top": ch["grid_top"], "params": prm, "test": {},
        "scale": {"atr_d_median": float(np.median([s["ctx"]["atr_d"] for s in design])),
                  "sigma_1m_median": float(np.median([s["ctx"].get("sigma_1m") or 0 for s in design]))},
    }  # fmt: skip
    run(design, prm, keep_features=True)
    ok = True
    for name in ("CONFIRM", "FINAL"):
        p0, p1 = PERIODS[name]
        data = load(dsn, p0, min(p1, now.date().isoformat()))
        run(data, prm, keep_features=name == "CONFIRM")
        res: dict[str, Any] = {"sessions": len(data)}
        for key, label in ARMS:
            res[label] = {**scored(data, key), **extra(data, key)}
        res["legs"] = legs_table(data)
        if name == "CONFIRM":
            out["price_features"] = features(design, data)
        dv, b = res["developing_layer_B"], res["backbone_current"]
        verdict = {
            "developing_earlier_10min": (dv["delay_median_min"] or 1e9) <= (b["delay_median_min"] or 0) - 10,
            "false_alarms_not_higher": dv["false_trend_share_of_balance"] <= b["false_trend_share_of_balance"],
            "wrong_direction_ok": dv["wrong_direction_share"] <= WRONG_MAX,
            "reversals_not_missed_more": (dv["missed_reversal_share"] or 0) <= (b["missed_reversal_share"] or 0),
        }
        res["verdict"] = verdict
        ok = ok and all(verdict.values())
        out["test"][name] = res
    out["passes"] = ok
    if a.write:
        dest = state_dir() / "learned" / LEARNED
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps({"params": prm, "passes": ok, "fitted": now.isoformat(timespec="seconds"),
                                    "test": {k: v["verdict"] for k, v in out["test"].items()}}, indent=1))  # fmt: skip
        out["written"] = str(dest)
    json.dump(out, sys.stdout, indent=1, default=str)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
