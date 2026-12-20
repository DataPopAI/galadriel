"""The S/R battle engine's learning engine (owner 2026-12-21 03:19): it keeps every setup the 16 S/R families
evaluated (``candidates_<date>.json``, written by engine/ind/sr_battle.SrBattle._cand), grades each one on the
futures' own 1-minute candles, and re-tunes the engine's settings within safe bounds.

What it may change, and how (owner's choice "Auto-tune within safe bounds"):

* **Auto** settings (``AUTO``): the displacement tiers, the stop buffer, the wick limit, the level-quality floor. A
  change is applied only when the setting's new value would have given **≥ 20 trades**, an expectancy at least
  **0.10 R better** than today's value, and a paired bootstrap over sessions gives **≥ 90 %** that it is better. At
  most **±15 %** of the current value per step, inside hard bounds; one change a night; a setting just changed is not
  changed again until it has **10 new graded candidates**.
* **Rollback**: once a change has ≥ 10 new graded candidates, it is undone if its expectancy since the change is
  more than 0.20 R below what the old value would have scored on the same candidates.
* **Proposal only** (``PROPOSE``): the volume / delta limits and the reward-to-risk floor (owner 17 Dec: never loosen
  volume / delta limits by itself; risk controls are the owner's). They are evaluated the same way and written to
  ``proposals.json`` for the owner; nothing applies them.

A candidate is re-admitted under other settings only from the numbers it recorded. Candidates that failed for a reason
the learner cannot model (context, data, pressure, structure: ``untuned``), or whose recorded numbers do not reproduce
the engine's own decision at today's settings, keep their real outcome (traded or not) under every setting.

Grading is deterministic: entry at the signal candle's close, stop first when one candle touches both, target at the
signal's target, otherwise marked to market at 15:15. The nightly AI review (``review``) only writes a summary and
flags for the owner; it decides nothing."""

from __future__ import annotations

import datetime as dt
import json
import logging
import random
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger("galadriel.learner")

MIN_TRADES = 20
MIN_GAIN_R = 0.10
MIN_PROB = 0.90
MAX_STEP = 0.15
STEPS = (-0.15, -0.10, -0.05, 0.05, 0.10, 0.15)
ROLLBACK_MIN_N = 10
ROLLBACK_DROP_R = 0.20
LOOKBACK_DAYS = 30
BOOT = 2000
EOD = dt.time(15, 15)
IST = ZoneInfo("Asia/Kolkata")

# name: (lower, upper) hard bounds
AUTO: dict[str, tuple[float, float]] = {
    "BREAK_DISP_TIERS.NORMAL": (0.20, 0.45),
    "BREAK_DISP_TIERS.STRONG": (0.12, 0.35),
    "BREAK_DISP_TIERS.VERY_STRONG": (0.10, 0.30),
    "REBREAK_DISP_TIERS.STRONG": (0.10, 0.30),
    "REBREAK_DISP_TIERS.MODERATE": (0.12, 0.35),
    "REBREAK_DISP_TIERS.WEAK": (0.20, 0.45),
    "STOP_BUFFER_ATR": (0.10, 0.40),
    "TRAP_MAX_WICK": (0.35, 0.65),
    "QUALITY_MIN": (30.0, 60.0),
}
PROPOSE: dict[str, tuple[float, float]] = {
    "TRAP_MIN_RVOL": (0.8, 2.0),
    "TRAP_MIN_DELTA_Z": (0.2, 1.0),
    "CONF_MIN_DELTA_SHARE": (0.0, 0.2),
    "RR_MIN": (1.0, 2.5),
}
# families whose stop is placed with STOP_BUFFER_ATR (A–D keep their own 0.25 buffer); K / L record the trap candle's
# wick, which is not the confirmation wick limit
STOP_FAMS = tuple("EFGHIJKLMNOP")
REBREAK_FAMS = ("O", "P")
TIER_ORDER = {"BREAK_DISP_TIERS": ("VERY_STRONG", "STRONG", "NORMAL"),
              "REBREAK_DISP_TIERS": ("STRONG", "MODERATE", "WEAK")}  # fmt: skip


@dataclass
class Graded:
    cand: dict[str, Any]
    r_actual: float | None  # R at the recorded stop / target
    path: list[tuple[float, float, float]]  # (high, low, close) after entry, to 15:15


def load_candidates(root: Path, today: dt.date, days: int = LOOKBACK_DAYS) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in sorted(root.glob("candidates_*.json")):
        try:
            d = dt.date.fromisoformat(p.stem.split("_", 1)[1])
        except ValueError:
            continue
        if not (today - dt.timedelta(days=days) < d <= today):
            continue
        try:
            rows = json.loads(p.read_text())
        except (OSError, ValueError):
            log.warning("candidates %s unreadable", p)
            continue
        out.extend(r for r in rows if isinstance(r, dict) and r.get("entry") is not None)
    return out


def _ts(c: Mapping[str, Any]) -> dt.datetime:
    t = dt.datetime.fromisoformat(str(c["t"]))
    return t if t.tzinfo else t.replace(tzinfo=IST)


def entry_time(c: Mapping[str, Any]) -> dt.datetime:
    return _ts(c) + dt.timedelta(minutes=int(c.get("bar_min") or 5))


def outcome(
    path: Sequence[tuple[float, float, float]], buy: bool, entry: float, stop: float, target: float | None,
) -> float | None:  # fmt: skip
    """R of one trade on the futures' 1-minute candles after entry: stop first when a candle touches both."""
    risk = abs(entry - stop)
    if risk <= 0 or not path:
        return None
    for h, lo, _c in path:
        if (lo <= stop) if buy else (h >= stop):
            return -1.0
        if target is not None and ((h >= target) if buy else (lo <= target)):
            return abs(target - entry) / risk
    last = path[-1][2]
    return ((last - entry) if buy else (entry - last)) / risk


def grade(cands: Iterable[dict[str, Any]], bars: Callable[[dt.date], Sequence[tuple[dt.datetime, float, float, float]]],
          ) -> list[Graded]:  # fmt: skip
    """``bars(day)`` → the day's futures 1-minute candles as (start, high, low, close), oldest first."""
    cache: dict[dt.date, Sequence[tuple[dt.datetime, float, float, float]]] = {}
    out = []
    for c in cands:
        et = entry_time(c)
        day = et.date()
        if day not in cache:
            cache[day] = bars(day)
        end = dt.datetime.combine(day, EOD, et.tzinfo)
        path = [(h, lo, cl) for t, h, lo, cl in cache[day] if et <= t < end]
        buy = str(c.get("direction")) == "BUY"
        r = outcome(path, buy, float(c["entry"]), float(c["stop"]), c.get("target"))
        out.append(Graded(c, r, path))
    return out


def _tier_param(c: Mapping[str, Any]) -> str | None:
    tier = (c.get("m") or {}).get("tier")
    if not tier:
        return None
    grp = "REBREAK_DISP_TIERS" if str(c["family"])[:1] in REBREAK_FAMS else "BREAK_DISP_TIERS"
    name = f"{grp}.{tier}"
    return name if name in AUTO else None


def stop_for(c: Mapping[str, Any], p: Mapping[str, float], base: Mapping[str, float]) -> float:
    """The candidate's stop with the stop buffer changed from ``base`` to ``p`` (A–D: unchanged)."""
    stop = float(c["stop"])
    if str(c["family"])[:1] not in STOP_FAMS:
        return stop
    atr = (c.get("m") or {}).get("atr")
    if not atr:
        return stop
    rec = (c.get("m") or {}).get("stop_buf", base["STOP_BUFFER_ATR"])  # the buffer the stop was placed with
    shift = (p["STOP_BUFFER_ATR"] - float(rec)) * float(atr)
    return stop - shift if str(c.get("direction")) == "BUY" else stop + shift


def admitted(c: Mapping[str, Any], p: Mapping[str, float], base: Mapping[str, float]) -> bool:
    """Would the candidate's recorded numbers pass the tunable gates at settings ``p``? Missing numbers are not
    checked; reasons the learner cannot tune (``untuned``) keep it out under every setting."""
    if c.get("untuned"):
        return False
    m = c.get("m") or {}
    fam = str(c["family"])[:1]
    tp = _tier_param(c)
    disp_min = p[tp] if tp else m.get("disp_min")
    checks = [
        m.get("disp") is None or disp_min is None or float(m["disp"]) >= float(disp_min),
        m.get("rvol") is None or float(m["rvol"]) >= p["TRAP_MIN_RVOL"],
        m.get("dz") is None or float(m["dz"]) >= p["TRAP_MIN_DELTA_Z"],
        m.get("share") is None or float(m["share"]) >= p["CONF_MIN_DELTA_SHARE"],
        fam in ("K", "L") or m.get("wick") is None or float(m["wick"]) < p["TRAP_MAX_WICK"],
        m.get("q") is None or float(m["q"]) >= p["QUALITY_MIN"],
    ]
    if c.get("target") is not None:
        risk = abs(float(c["entry"]) - stop_for(c, p, base))
        rr = abs(float(c["target"]) - float(c["entry"])) / risk if risk > 0 else 0.0
        checks.append(rr >= p["RR_MIN"])
    return all(checks)


def modelled(g: Graded, base: Mapping[str, float]) -> bool:
    """The recorded numbers reproduce the engine's own decision at today's settings."""
    return admitted(g.cand, base, base) == bool(g.cand.get("passed"))


def trades(gs: Sequence[Graded], p: Mapping[str, float], base: Mapping[str, float]) -> list[tuple[str, float]]:
    """(session day, R) of every candidate that trades at settings ``p``."""
    out = []
    for g in gs:
        c = g.cand
        take = admitted(c, p, base) if modelled(g, base) else bool(c.get("passed"))
        if not take:
            continue
        buy = str(c.get("direction")) == "BUY"
        r = outcome(g.path, buy, float(c["entry"]), stop_for(c, p, base), c.get("target"))
        if r is not None:
            out.append((str(c["t"])[:10], r))
    return out


def _mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def boot_prob(new: Sequence[tuple[str, float]], old: Sequence[tuple[str, float]], n: int = BOOT,
              seed: int = 7) -> float:  # fmt: skip
    """Share of session-resampled draws in which ``new`` has the higher expectancy (paired by session)."""
    days = sorted({d for d, _ in new} | {d for d, _ in old})
    if not days:
        return 0.0
    by_new: dict[str, list[float]] = defaultdict(list)
    by_old: dict[str, list[float]] = defaultdict(list)
    for d, r in new:
        by_new[d].append(r)
    for d, r in old:
        by_old[d].append(r)
    rng = random.Random(seed)  # noqa: S311 — statistics, not secrets
    wins = 0
    for _ in range(n):
        pick = [rng.choice(days) for _ in days]
        a = [r for d in pick for r in by_new[d]]
        b = [r for d in pick for r in by_old[d]]
        if a and (not b or _mean(a) > _mean(b)):
            wins += 1
    return wins / n


def _ordered(name: str, val: float, p: Mapping[str, float]) -> bool:
    """Tier floors keep their order (the stronger tier never needs more displacement than a weaker one)."""
    grp, _, tier = name.partition(".")
    order = TIER_ORDER.get(grp)
    if not order:
        return True
    vals = {t: (val if t == tier else p[f"{grp}.{t}"]) for t in order}
    return all(vals[order[i]] <= vals[order[i + 1]] for i in range(len(order) - 1))


def evaluate(gs: Sequence[Graded], base: Mapping[str, float], name: str, bounds: tuple[float, float],
             ) -> dict[str, Any] | None:  # fmt: skip
    """The best ±15 % step of one setting; None when no step qualifies."""
    old = trades(gs, base, base)
    e_old = _mean([r for _, r in old])
    best = None
    for k in STEPS:
        v = round(min(max(base[name] * (1 + k), bounds[0]), bounds[1]), 4)
        if v == base[name] or not _ordered(name, v, base):
            continue
        p = {**base, name: v}
        new = trades(gs, p, base)
        if len(new) < MIN_TRADES:
            continue
        e_new = _mean([r for _, r in new])
        if e_new - e_old < MIN_GAIN_R:
            continue
        prob = boot_prob(new, old)
        if prob < MIN_PROB:
            continue
        cand: dict[str, Any] = {"param": name, "old": base[name], "new": v, "n_old": len(old), "n_new": len(new),
                "e_old": round(e_old, 3), "e_new": round(e_new, 3), "prob": round(prob, 3)}  # fmt: skip
        if best is None or float(cand["e_new"]) > float(best["e_new"]):
            best = cand
    return best


def family_stats(gs: Sequence[Graded], base: Mapping[str, float]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    by: dict[str, list[Graded]] = defaultdict(list)
    for g in gs:
        by[str(g.cand["family"])].append(g)
    for fam, rows in sorted(by.items()):
        tr = [r for _, r in trades(rows, base, base)]
        out[fam] = {"candidates": len(rows), "trades": len(tr), "wins": sum(r > 0 for r in tr),
                    "expectancy_r": round(_mean(tr), 3), "total_r": round(sum(tr), 2),
                    "not_modelled": sum(not modelled(g, base) for g in rows)}  # fmt: skip
    return out


def read_json(p: Path, default: Any) -> Any:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def write_json(p: Path, obj: Any) -> None:
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=str))
    tmp.replace(p)


def learn(gs: Sequence[Graded], base: Mapping[str, float], ldir: Path, now: dt.datetime) -> dict[str, Any]:
    """One nightly pass: rollback check, then at most one auto change, then proposals. Writes overrides.json,
    changes.jsonl, proposals.json and stats.json in ``ldir``; returns the night's report."""
    ldir.mkdir(parents=True, exist_ok=True)
    ov = read_json(ldir / "overrides.json", {}) or {}
    params: dict[str, float] = dict(ov.get("params") or {})
    history: list[dict[str, Any]] = list(ov.get("history") or [])
    report: dict[str, Any] = {"ts": now.isoformat(timespec="seconds"), "graded": len(gs), "rollback": None,
                              "change": None, "held": []}  # fmt: skip
    events = []
    # rollback: the newest change still on trial
    live = [h for h in history if h.get("state") == "TRIAL"]
    for h in live:
        since = [g for g in gs if _ts(g.cand) > dt.datetime.fromisoformat(h["ts"]).astimezone(IST)]
        if len(since) < ROLLBACK_MIN_N:
            report["held"].append(h["param"])
            continue
        old_p = {**base, h["param"]: h["old"]}
        e_new = _mean([r for _, r in trades(since, base, base)])
        e_old = _mean([r for _, r in trades(since, old_p, base)])
        if e_new < e_old - ROLLBACK_DROP_R:
            params[h["param"]] = h["old"]
            base = {**base, h["param"]: h["old"]}
            h["state"] = "ROLLED_BACK"
            ev = {"ts": report["ts"], "event": "ROLLBACK", "param": h["param"], "back_to": h["old"],
                  "e_since_new": round(e_new, 3), "e_since_old": round(e_old, 3), "n_since": len(since)}  # fmt: skip
            report["rollback"] = ev
        else:
            h["state"] = "KEPT"
            ev = {"ts": report["ts"], "event": "KEPT", "param": h["param"], "value": h["new"],
                  "e_since_new": round(e_new, 3), "e_since_old": round(e_old, 3), "n_since": len(since)}  # fmt: skip
        events.append(ev)
    on_trial = {h["param"] for h in history if h.get("state") == "TRIAL"}
    best = None
    if report["rollback"] is None:  # a rollback night changes nothing else
        for name, bounds in AUTO.items():
            if name in on_trial:
                continue
            res = evaluate(gs, base, name, bounds)
            if res and (best is None or res["e_new"] - res["e_old"] > best["e_new"] - best["e_old"]):
                best = res
    if best:
        params[best["param"]] = best["new"]
        history.append({**best, "ts": report["ts"], "state": "TRIAL"})
        report["change"] = best
        events.append({"ts": report["ts"], "event": "CHANGE", **best})
    proposals = [res for name, bounds in PROPOSE.items() if (res := evaluate(gs, base, name, bounds))]
    report["proposals"] = proposals
    write_json(ldir / "overrides.json", {"updated": report["ts"], "params": params, "history": history[-50:]})
    write_json(ldir / "proposals.json", {"updated": report["ts"], "proposals": proposals,
                                         "note": "owner approval needed; never applied by the learner"})  # fmt: skip
    report["families"] = family_stats(gs, {**base, **params})
    report["params"] = {**base, **params}
    write_json(ldir / "stats.json", report)
    with (ldir / "changes.jsonl").open("a") as fh:
        for ev in events or [{"ts": report["ts"], "event": "NO_CHANGE", "graded": len(gs)}]:
            fh.write(json.dumps(ev, default=str) + "\n")
    return report


REVIEW_SYSTEM = (
    "You review the nightly report of a paper-trading S/R breakout engine on Nifty 50 futures. The numbers were "
    "computed deterministically; you decide nothing and must not invent numbers. Reply with JSON only: "
    '{"summary": "<= 120 words: what changed, which families did well or badly, and why it may be so", '
    '"flags": ["short items the owner should look at, e.g. a family with many losses, a family never trading, '
    'too few trades to judge, many candidates not modelled"]}'
)


def review(report: Mapping[str, Any], gate: Any, model: str, now: dt.datetime) -> dict[str, Any] | None:
    """The nightly AI review: summary and flags for the owner, written beside the report. None when unavailable."""
    res = gate.call("LEARNER", model, REVIEW_SYSTEM, json.dumps(report, default=str)[:20000], reasoning=None,
                    max_tokens=800, now=now)  # fmt: skip
    if res is None:
        return None
    obj = res.obj if isinstance(res.obj, dict) else {}
    return {"summary": str(obj.get("summary") or "")[:2000],
            "flags": [str(f)[:300] for f in (obj.get("flags") or [])][:12]}  # fmt: skip
