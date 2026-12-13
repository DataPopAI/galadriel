"""Continuous calibration (owner 2026-12-14 02:01: "keep on paper trading and instruct the trading system to keep on
learning and improving and calibrating these values in paper and live trading … getting better and better every day").

What already learns from outcomes every session (unchanged, listed in the learning report):
* the trade-quality model (agents/quality.py) — EV per strategy / side / regime / session, refitted every session;
* the learned meta-label and strategy × regime layers (engine/strat/learned.py) — refitted after every session;
* the gamma regime (engine/opt/gamma_regime.py) — every sign convention scored live every 30 minutes;
* strategy × regime performance (agents/perf.py) — feeds the selection engine's performance component;
* the Strategies agent's calibration (Brier skill → weight, agents/quality.py).

What this module adds — the day-context multipliers and the expected-range correction, learned from the counterfactual
ledger (every candidate of every entry cycle, simulated forward 1 lot at ask in / bid out with costs, taken or not, so
the evidence does not depend on what was traded) and from each session's realised range:

* **Bucket factors** (``FACTORS``): a size multiplier applied to a condition (opening range not yet broken; a
  directional trade against the break side; a strong gamma mismatch; a first target beyond the expected range). At
  each session start, with the outcomes of the days before: mean net P&L per lot of candidates IN the condition vs NOT
  in it, Welch z = (m_in − m_out) / √(v_in/n_in + v_out/n_out), both sides ≥ ``MIN_N``. z ≤ −1.645 (one-sided 95 %:
  the condition is worse) → the multiplier steps DOWN by ``STEP`` (not below its floor); z ≥ +1.645 (the condition is
  better) → it steps UP by ``STEP`` (never above 1: a learned factor never raises size beyond the base risk limit);
  otherwise unchanged. One step per session at most, so no single day can swing sizing.
* **Expected-range multiplier**: realised (high − low) of a session ÷ the India VIX expected range (open × VIX / 19 %)
  — seeded from the 8-year archive (tools/learn_seed.py) and extended by every session; m = 1 + (median − 1)·n/(n + 20)
  (shrunk toward the owner's formula), clipped [0.5, 1.5]. Used for the room / R_eff computations; the owner's
  VIX / 19 range is still shown beside it.

* **Specialist desk weights** (the central decision's ``WEIGHTS`` for orderbook / options / indicators): for every
  closed counterfactual candidate, each desk that took a side (LONG / SHORT) is right when its side agreed with the
  trade and the trade won, or disagreed and it lost. Accuracy shrunk toward ½ with ``DESK_K`` pseudo-observations;
  target weight = prior × clip(2 · accuracy, 0.5, 1.5), the three renormalised to their prior total (the Strategies
  agent's 0.25 is left to its own calibration); each weight moves at most ``DESK_STEP`` per session, only with ≥
  ``MIN_N`` scored calls per desk.

Never learned automatically (owner rules): risk limits, capital, loss limits, stop placement beyond tightening, LIVE
permissions. Every change is written to the history with its numbers. File: `<state>/agents/learned_values.json`.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import os
import statistics
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

__all__ = ["FACTORS", "MIN_N", "STEP", "Learner"]

MIN_N = 30
STEP = 0.05
DESK_K = 30
DESK_STEP = 0.03
DESKS = ("orderbook", "options", "indicators")
Z = 1.645
RANGE_K = 20


def _or_inside(c: Mapping[str, Any]) -> bool | None:
    st = c.get("or_state")
    return None if st is None else st in ("FORMING", "INSIDE")


def _or_against(c: Mapping[str, Any]) -> bool | None:
    st, side, grp = c.get("or_state"), c.get("side"), c.get("group")
    if st not in ("BROKEN_UP", "BROKEN_DOWN") or side not in ("CE", "PE") or grp == "FADE":
        return None
    return bool((side == "CE") != (st == "BROKEN_UP"))


def _gamma_mismatch(c: Mapping[str, Any]) -> bool | None:
    m = c.get("gamma_mismatch")
    return None if m is None else float(m) >= 0.3


def _range_short(c: Mapping[str, Any]) -> bool | None:
    r = c.get("room_ratio")
    return None if r is None else float(r) < 1.0


# name → (default, floor, condition, what it multiplies)
FACTORS: dict[str, tuple[float, float, Callable[[Mapping[str, Any]], bool | None], str]] = {
    "or_inside_factor": (0.75, 0.5, _or_inside, "size before a 5-minute close beyond the 15-minute opening range"),
    "or_against_factor": (0.75, 0.5, _or_against, "size of a directional trade against the opening-range break"),
    "gamma_mismatch_floor": (0.5, 0.25, _gamma_mismatch, "size at a full gamma mismatch (1 − κ)"),
    "range_room_floor": (0.5, 0.25, _range_short, "size floor when T1 lies beyond the expected range"),
}


def _stats(xs: list[float]) -> tuple[int, float, float]:
    n = len(xs)
    m = sum(xs) / n if n else 0.0
    v = sum((x - m) ** 2 for x in xs) / (n - 1) if n > 1 else 0.0
    return n, m, v


class Learner:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.d: dict[str, Any] = {"factors": {}, "range": {"obs": [], "seed": None, "multiplier": 1.0},
                                  "history": [], "updated": None, "last_run": None}  # fmt: skip
        if path is not None and path.exists():
            with contextlib.suppress(OSError, ValueError):
                self.d.update(json.loads(path.read_text()))
        for k, (dflt, floor, _, what) in FACTORS.items():
            self.d["factors"].setdefault(k, {"value": dflt, "default": dflt, "floor": floor, "ceiling": 1.0,
                                             "applies_to": what})  # fmt: skip

    def value(self, name: str) -> float:
        return float((self.d["factors"].get(name) or {}).get("value", FACTORS[name][0]))

    def range_multiplier(self) -> float:
        return float(self.d["range"].get("multiplier") or 1.0)

    def update_factors(self, outcomes: Iterable[Mapping[str, Any]], today: dt.date) -> list[dict[str, Any]]:
        """One calibration step per factor from closed counterfactual outcomes (days before ``today``)."""
        if self.d.get("last_run") == today.isoformat():
            return []
        rows = [
            o for o in outcomes if o.get("pnl") is not None and o.get("ctx") and o.get("day", "") < today.isoformat()
        ]
        changes = []
        for name, (_d, floor, cond, _w) in FACTORS.items():
            ins, out = [], []
            for o in rows:
                c = {**(o.get("ctx") or {}), "side": o.get("side")}
                b = cond(c)
                if b is True:
                    ins.append(float(o["pnl"]))
                elif b is False:
                    out.append(float(o["pnl"]))
            f = self.d["factors"][name]
            n1, m1, v1 = _stats(ins)
            n0, m0, v0 = _stats(out)
            se = math.sqrt(v1 / n1 + v0 / n0) if n1 > 1 and n0 > 1 else None
            z = None if not se else (m1 - m0) / se
            f.update(n_in=n1, n_out=n0, mean_in=round(m1, 2), mean_out=round(m0, 2),
                     z=None if z is None else round(z, 2), checked=today.isoformat())  # fmt: skip
            if n1 < MIN_N or n0 < MIN_N or z is None:
                f["status"] = f"COLLECTING ({n1} in / {n0} out of {MIN_N} each)"
                continue
            old = float(f["value"])
            new = max(floor, old - STEP) if z <= -Z else min(1.0, old + STEP) if z >= Z else old
            f["status"] = "LOWERED" if new < old else "RAISED" if new > old else "NO_SIGNIFICANT_DIFFERENCE"
            if new != old:
                f["value"] = round(new, 3)
                ch = {"date": today.isoformat(), "factor": name, "from": old, "to": round(new, 3), "z": round(z, 2),
                      "n_in": n1, "n_out": n0, "mean_in": round(m1, 2), "mean_out": round(m0, 2)}  # fmt: skip
                self.d["history"].append(ch)
                changes.append(ch)
        self.d["last_run"] = today.isoformat()
        return changes

    def update_desk_weights(self, outcomes: Iterable[Mapping[str, Any]], prior: Mapping[str, float],
                            today: dt.date) -> dict[str, float]:  # fmt: skip
        """Desk weights from each desk's directional accuracy on closed outcomes (days before ``today``)."""
        dw = self.d.setdefault("desks", {})
        if dw.get("last_run") == today.isoformat() and dw.get("weights"):
            return dict(dw["weights"])
        hits: dict[str, int] = dict.fromkeys(DESKS, 0)
        n: dict[str, int] = dict.fromkeys(DESKS, 0)
        for o in outcomes:
            if o.get("pnl") is None or o.get("day", "") >= today.isoformat() or o.get("side") not in ("CE", "PE"):
                continue
            want = "LONG" if o["side"] == "CE" else "SHORT"
            for a in DESKS:
                d = ((o.get("agents") or {}).get(a) or {}).get("direction")
                if d not in ("LONG", "SHORT"):
                    continue
                n[a] += 1
                hits[a] += int((d == want) == (float(o["pnl"]) > 0))
        cur = dict(dw.get("weights") or {a: float(prior[a]) for a in DESKS})
        total = sum(float(prior[a]) for a in DESKS)
        target = {}
        for a in DESKS:
            acc = (hits[a] + 0.5 * DESK_K) / (n[a] + DESK_K)
            target[a] = float(prior[a]) * max(0.5, min(1.5, 2 * acc)) if n[a] >= MIN_N else float(cur[a])
        tsum = sum(target.values()) or 1.0
        target = {a: v * total / tsum for a, v in target.items()}
        new = {a: round(cur[a] + max(-DESK_STEP, min(DESK_STEP, target[a] - cur[a])), 4) for a in DESKS}
        dw.update(weights=new, last_run=today.isoformat(), prior={a: float(prior[a]) for a in DESKS},
                  calls={a: {"n": n[a], "hits": hits[a], "accuracy": None if not n[a] else round(hits[a] / n[a], 3)}
                         for a in DESKS},
                  status={a: "LEARNING" if n[a] >= MIN_N else f"COLLECTING ({n[a]} of {MIN_N})"
                          for a in DESKS})  # fmt: skip
        if new != cur:
            self.d["history"].append({"date": today.isoformat(), "factor": "desk_weights", "from": cur, "to": new})
        return new

    def add_range_obs(self, day: str, realised: float, expected: float) -> None:
        if expected <= 0 or realised <= 0:
            return
        obs = [o for o in self.d["range"].get("obs") or [] if o.get("day") != day]
        obs.append({"day": day, "ratio": round(realised / expected, 4)})
        self.d["range"]["obs"] = obs[-500:]
        self._refit_range()

    def seed_range(self, ratios: list[float], frm: str, to: str) -> None:
        self.d["range"]["seed"] = {"n": len(ratios), "median": round(statistics.median(ratios), 4), "from": frm,
                                   "to": to}  # fmt: skip
        self._refit_range()

    def _refit_range(self) -> None:
        r = self.d["range"]
        seed = r.get("seed") or {}
        live = [float(o["ratio"]) for o in r.get("obs") or []]
        n_seed = int(seed.get("n") or 0)
        n = n_seed + len(live)
        if n == 0:
            return
        # pooled median: the seed's median counted n_seed times plus every session's own ratio
        med = statistics.median(live + [float(seed["median"])] * n_seed)
        m = 1.0 + (med - 1.0) * n / (n + RANGE_K)
        r.update(multiplier=round(max(0.5, min(1.5, m)), 4), n=n, pooled_median=round(med, 4))

    def save(self) -> None:
        if self.path is None:
            return
        self.d["updated"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, indent=1, default=str))
        os.replace(tmp, self.path)

    def report(self) -> dict[str, Any]:
        return {"factors": self.d["factors"], "range": {k: v for k, v in self.d["range"].items() if k != "obs"},
                "desks": self.d.get("desks"),
                "recent_changes": self.d["history"][-10:], "last_run": self.d.get("last_run")}  # fmt: skip
