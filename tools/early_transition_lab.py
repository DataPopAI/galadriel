"""Early trend-transition lab (owner 2026-12-16 08:34): calibrates agents/mrtie_early.py on 2019–2022 and compares it
with MRTIE's current price backbone (MODERATE or stronger) on 2023–24 and 2025–26. Read-only (writes no production
table); refuses to run 09:00–15:45 IST on weekdays. ``--write`` saves state/learned/early_transition.json.

Evaluation (ex-post labels are used ONLY here, never by the detector):
* truth = trend scanning (tools/trend_nowcast_lab.truth): every 20/30/45-minute window with |move| ≥ 0.12·ATR_d and
  efficiency ≥ 0.50 labels its whole leg UP / DOWN, the rest BALANCE; legs ≥ 15 minutes are scored.
* per layer (EARLY = a potential or developing transition, DEVELOPING = developing only) and for the backbone:
  detection delay (fair: a missed leg counts its length), % of the leg's move done at detection, detected share,
  wrong-direction minutes, false trend minutes on BALANCE (false-alarm rate), label changes a day (score()).
* false transitions = EARLY events (a new potential) that are not inside a same-direction truth leg within 5 minutes;
  missed transitions = legs never flagged; false reversals = a flag flipping to the opposite side while the truth
  keeps the old direction; consolidation accuracy = precision / recall of POTENTIAL_CONSOLIDATION vs BALANCE;
  warning→confirmed conversion = EARLY events followed by the backbone in the same direction within 60 minutes;
  entry quality = the futures move in the flagged direction 15 / 30 minutes after an EARLY event and after the
  backbone's first call, net of a cost of COST_PTS futures points (spread + slippage + fees as a futures-point proxy;
  the option premium path has no history before 2026-12-02, so option entry quality is INSUFFICIENT DATA).
* choice on DESIGN only: the parameters with the smallest fair delay among those whose false-alarm rate on BALANCE
  ≤ FA_MAX and wrong-direction share ≤ WRONG_MAX (minimise delay subject to a measured false-alarm rate).
* pass (written to the json; the layer stays advisory either way): on BOTH test periods the EARLY layer detects
  ≥ 10 minutes earlier (median fair delay) than the backbone with a false-alarm rate no higher than the backbone's
  and a wrong-direction share ≤ WRONG_MAX.
Order flow (OFI / VDI) is not in the 1-minute history (recordings start 2026-12-02): price-only here, and the
order-flow weights are judged on the recordings (INSUFFICIENT DATA until enough sessions).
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

from agents.mrtie_early import DEFAULTS, LEARNED, early_states, path_of
from engine.plumbing.paths import state_dir
from tools.trend_nowcast_lab import END_MIN, EVAL_LEG_MIN, START_MIN, backbone_path, legs, score, truth
from tools.trend_read_fit import PERIODS, sessions

FA_MAX = 0.15  # false trend minutes on BALANCE (the backbone runs at 0.34–0.36)
WRONG_MAX = 0.02  # minutes flagged against the truth (the backbone runs at ~0.03)
COST_PTS = 3.0  # futures-point proxy for spread + slippage + fees of one option round trip (research default)
GRID = {"n_er": (20, 30, 45), "h": (6.0, 8.0, 10.0), "k": (0.25, 0.5), "t_enter": (0.35, 0.5),
        "disp_min": (0.10, 0.12, 0.15)}  # fmt: skip
# n_disp follows n_er (one look-back for the day scale)


def win(seq: Sequence[Any]) -> list[Any]:
    return list(seq[START_MIN:END_MIN])


def load(dsn: str, d0: str, d1: str, with_backbone: bool) -> list[dict[str, Any]]:
    out = []
    for d, bars, ctx in sessions(dsn, d0, d1):
        atr = float(ctx.get("atr_d") or 0)
        if not atr or len(bars) < END_MIN + 30:
            continue
        cl = [float(b["c"]) for b in bars]
        out.append({"d": d, "bars": bars, "ctx": ctx, "y": truth(cl, atr), "c": cl,
                    "bb": backbone_path(bars, ctx) if with_backbone else None})  # fmt: skip
    return out


def events(path: Sequence[int]) -> list[tuple[int, int]]:
    """(minute, direction) where a flag starts or changes side."""
    return [(i, path[i]) for i in range(len(path)) if path[i] and (i == 0 or path[i] != path[i - 1])]


def extra(days: Sequence[Mapping[str, Any]], key: str) -> dict[str, Any]:
    """The owner's additional metrics for the flag path stored under ``key`` in each day."""
    ev_n = false_ev = conv = rev_n = false_rev = 0
    missed = nleg = 0
    cons_tp = cons_fp = cons_fn = 0
    fwd15, fwd30 = [], []
    for s in days:
        y, pth, cl, bb = win(s["y"]), win(s[key]), win(s["c"]), win(s["bb"] or [0] * len(s["c"]))
        for i, u in events(pth):
            ev_n += 1
            if not any(y[j] == u for j in range(i, min(i + 6, len(y)))):
                false_ev += 1
            if any(bb[j] == u for j in range(i, min(i + 61, len(bb)))):
                conv += 1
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
            missed += not any(pth[j] == d for j in range(a, b + 1))
        cs = win(s.get(key + "_cons") or [False] * len(s["c"]))
        for c_, t_ in zip(cs, y, strict=True):
            cons_tp += bool(c_) and t_ == 0
            cons_fp += bool(c_) and t_ != 0
            cons_fn += (not c_) and t_ == 0

    def r(a: float, b: float) -> float | None:
        return round(a / b, 4) if b else None

    def q(xs: list[float]) -> dict[str, Any]:
        return {"n": len(xs), "mean_pts": round(float(np.mean(xs)), 2) if xs else None,
                "median_pts": round(float(np.median(xs)), 2) if xs else None,
                "win_share": round(float(np.mean([x > 0 for x in xs])), 3) if xs else None}  # fmt: skip

    return {"events": ev_n, "false_transition_share": r(false_ev, ev_n), "missed_transition_share": r(missed, nleg),
            "reversals": rev_n, "false_reversal_share": r(false_rev, rev_n),
            "warning_to_confirmed_60m": r(conv, ev_n),
            "consolidation_precision": r(cons_tp, cons_tp + cons_fp), "consolidation_recall": r(cons_tp,
                                                                                               cons_tp + cons_fn),
            "entry_fwd15_net": q(fwd15), "entry_fwd30_net": q(fwd30)}  # fmt: skip


def run(data: Sequence[dict[str, Any]], prm: Mapping[str, float]) -> None:
    for s in data:
        st = early_states(s["bars"], s["ctx"], prm, s.get("bb"))
        s["early"], s["dev"] = path_of(st, "EARLY"), path_of(st, "DEVELOPING")
        s["early_cons"] = [x == "POTENTIAL_CONSOLIDATION" for x, _ in st]


def scored(data: Sequence[Mapping[str, Any]], key: str) -> dict[str, Any]:
    return score([(win(s["y"]), win(s[key]), win(s["c"])) for s in data])


def choose(design: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    keys = list(GRID)
    for combo in itertools.product(*(GRID[k] for k in keys)):
        prm = {**DEFAULTS, **dict(zip(keys, combo, strict=True))}
        prm["n_disp"] = prm["n_er"]
        run(design, prm)
        sc = scored(design, "early")
        rows.append({"params": {k: prm[k] for k in keys}, **{k: sc[k] for k in (
            "delay_median_min", "false_trend_share_of_balance", "wrong_direction_share", "detected_share",
            "macro_f1", "label_changes_per_day")}})  # fmt: skip
    ok = [r for r in rows if r["false_trend_share_of_balance"] <= FA_MAX and r["wrong_direction_share"] <= WRONG_MAX]
    best = min(ok or rows, key=lambda r: (r["delay_median_min"] or 1e9, r["false_trend_share_of_balance"]))
    return {"best": best, "feasible": len(ok), "grid": sorted(rows, key=lambda r: r["delay_median_min"] or 1e9)}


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
    design = load(dsn, d0, d1, with_backbone=True)  # the confirmed day direction is the with / against context
    ch = choose(design)
    prm = {**DEFAULTS, **ch["best"]["params"]}
    prm["n_disp"] = prm["n_er"]
    out: dict[str, Any] = {"design_sessions": len(design), "chosen": ch["best"], "feasible": ch["feasible"],
                           "grid_top": ch["grid"][:15], "params": prm, "test": {}}  # fmt: skip
    ok = True
    for name in ("CONFIRM", "FINAL"):
        p0, p1 = PERIODS[name]
        data = load(dsn, p0, min(p1, now.date().isoformat()), with_backbone=True)
        run(data, prm)
        res: dict[str, Any] = {"sessions": len(data)}
        for key, label in (("early", "early_layer_A"), ("dev", "developing_layer_B"), ("bb", "backbone_current")):
            res[label] = {**scored(data, key), **extra(data, key)}
        e, b = res["early_layer_A"], res["backbone_current"]
        verdict = {"earlier_10min": (e["delay_median_min"] or 1e9) <= (b["delay_median_min"] or 0) - 10,
                   "false_alarms_not_higher": e["false_trend_share_of_balance"] <= b["false_trend_share_of_balance"],
                   "wrong_direction_ok": e["wrong_direction_share"] <= WRONG_MAX}  # fmt: skip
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
