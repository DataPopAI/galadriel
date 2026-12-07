"""Weekend review — the Memory Desk's learning loop (owner 2026-12-06 12:03; BUILD_PLAN 12.1 / 12.6).

Every Saturday and Sunday (markets closed) the week's recorded sessions are replayed through the current code
(``tools/weekend_review.py``), and this module grades what happened:

1. **Every trade taken** — outcome in R (P&L ÷ the risk taken), how it ended, and mistake tags with their
   evidence: ``FAST_FAIL`` (stopped / invalidated within 5 minutes — entered against live momentum),
   ``WINNER_TURNED_LOSER`` (was at or past its first target in premium, closed at a loss),
   ``NO_FOLLOW_THROUGH`` (time stop: the move never came), ``TRAIL_GAVE_BACK`` / ``TRAIL_ADDED`` (runner exit
   against the all-at-first-target arm).
2. **Every setup the gates refused** — a counterfactual on the recorded futures path: from the minute after
   the refusal, would the trade have reached its minimum target (max(15, 1.5 × stop distance)) before its
   invalidation, within the strategy time stop? A bar that touches both counts as a loss (conservative).
   Refusals are de-duplicated per strategy, side and 5-minute bucket (a trigger re-fires every 2 s).
3. **What each gate is worth** — per gate × strategy: wins it blocked, losses it saved, timeouts, with a Wilson
   95 % interval on the blocked win rate. A gate whose blocked trades win clearly more often than the
   break-even rate (1 ÷ (1 + R:R) = 40 % at R:R 1.5), on ≥ 30 refusals, is PROPOSED for relaxing; one whose
   blocked trades lose clearly is CONFIRMED. Proposals are never applied by code: rule changes stay the
   owner's (standing rule), and the learned layers D / E (engine/strat/learned.py) take over automatically
   after the PAPER month.
4. **Lessons** — short, numbered, evidence-bearing lines the agents read with their memory facts.

Everything is cumulative: each review appends to ``learning/history.jsonl`` (a re-run of a day replaces it),
so the statistics grow with every weekend.
"""

from __future__ import annotations

import datetime as dt
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

__all__ = [
    "BREAKEVEN_WR",
    "counterfactual",
    "dedupe_rejects",
    "gate_stats",
    "grade_trade",
    "lessons",
    "wilson",
]

FAST_FAIL_MIN = 5.0
CF_TIME_STOP_MIN = 25
CF_BUCKET_MIN = 5
MIN_TARGET_PTS = 15.0
RR = 1.5  # the plans' target rule max(15, 1.5 × stop) (risk.MIN_RR 1.0 is only the floor)
BREAKEVEN_WR = 1.0 / (1.0 + RR)  # 0.40: the win rate at which a 1.5 R:R trade breaks even before costs
MIN_EVIDENCE = 30
NOT_SIMULATED = frozenset({"PRICE_ALREADY_BEYOND_INVALIDATION", "NO_LIQUID_STRIKE", "QUOTE_STALE", "POSITION_OPEN",
                           "MAX_TRADES_DAY", "CAPITAL_INSUFFICIENT"})  # fmt: skip


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for k successes in n."""
    if n <= 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def _ts(s: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(s))
    except ValueError:
        return None


def grade_trade(t: Mapping[str, Any]) -> dict[str, Any]:
    """One replayed / taken trade → outcome, R and mistake tags (with the numbers behind each)."""
    entry = float(t.get("entry_premium") or 0.0)
    stop = float(t.get("stop_premium") or 0.0)
    lots = int(t.get("lots") or 0)
    lot = int(t.get("lot") or 65)
    risk = max((entry - stop) * lot * max(lots, 1), 1e-9)
    net = float(t.get("pnl_net") or 0.0)
    status = str(t.get("status") or "")
    held = float(t.get("held_min") or 0.0)
    tags: list[str] = []
    if net < 0 and status in {"STOP", "INVALIDATED"} and held <= FAST_FAIL_MIN:
        tags.append("FAST_FAIL")
    tgt = t.get("target_premium")
    if net < 0 and tgt is not None and float(t.get("mfe") or 0.0) >= float(tgt) - entry:
        tags.append("WINNER_TURNED_LOSER")
    if status == "TIME_STOP":
        tags.append("NO_FOLLOW_THROUGH")
    fixed = (t.get("fixed_arm") or {}).get("pnl_net")
    if t.get("legs") and fixed is not None and "first_target_ts" in t:
        tags.append("TRAIL_ADDED" if net > float(fixed) else "TRAIL_GAVE_BACK")
    when = _ts(t.get("ts"))
    return {
        "day": None if when is None else when.date().isoformat(), "ts": t.get("ts"), "strategy": t.get("strategy"),
        "side": t.get("side"), "strike": t.get("strike"), "status": status, "lots": lots, "net": round(net, 2),
        "r": round(net / risk, 2), "win": net > 0, "held_min": held, "tags": tags,
        "fixed_net": None if fixed is None else round(float(fixed), 2),
        "regime": t.get("regime"), "archetype": t.get("archetype"), "profile_shape": t.get("profile_shape"),
        "vwap_z": t.get("vwap_z"), "at_level": t.get("at_level"), "evidence": t.get("evidence") or [],
        "hour": None if when is None else when.hour,
    }  # fmt: skip


def dedupe_rejects(rows: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """First refusal per (strategy, side, reason, 5-minute bucket): a trigger re-fires every 2 s."""
    seen: set[tuple[Any, ...]] = set()
    out = []
    for r in rows:
        t = _ts(r.get("ts"))
        if t is None:
            continue
        b = (t.hour * 60 + t.minute) // CF_BUCKET_MIN
        k = (r.get("strategy"), r.get("side"), r.get("why"), t.date(), b)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def counterfactual(r: Mapping[str, Any], bars: Sequence[Mapping[str, Any]]) -> str | None:
    """WIN / LOSS / TIMEOUT for a refused setup on the recorded 1-minute futures bars; None when it cannot be
    simulated (no price, no invalidation, or a refusal reason that is not about the setup)."""
    if r.get("why") in NOT_SIMULATED or r.get("fut") is None or r.get("invalidation") is None:
        return None
    t0 = _ts(r.get("ts"))
    if t0 is None:
        return None
    up = 1.0 if r.get("side") == "CE" else -1.0
    fut, inv = float(r["fut"]), float(r["invalidation"])
    stop_pts = (fut - inv) * up
    if stop_pts <= 0:
        return None
    tgt = fut + up * max(MIN_TARGET_PTS, RR * stop_pts)
    n = 0
    for b in bars:
        bt = _ts(b.get("t"))
        if bt is None or bt <= t0 or b.get("h") is None or b.get("l") is None:
            continue
        hi, lo = float(b["h"]), float(b["l"])
        hit_stop = lo <= inv if up > 0 else hi >= inv
        hit_tgt = hi >= tgt if up > 0 else lo <= tgt
        if hit_stop:
            return "LOSS"
        if hit_tgt:
            return "WIN"
        n += 1
        if n >= CF_TIME_STOP_MIN:
            return "TIMEOUT"
    return "TIMEOUT"


def gate_stats(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Per gate × strategy over every counterfactual so far: blocked wins / losses / timeouts and a verdict."""
    acc: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {"WIN": 0, "LOSS": 0, "TIMEOUT": 0})
    for r in rows:
        if r.get("cf") in ("WIN", "LOSS", "TIMEOUT"):
            acc[(str(r.get("why")), str(r.get("strategy")))][str(r["cf"])] += 1
    out = []
    for (why, sid), c in sorted(acc.items()):
        n = c["WIN"] + c["LOSS"] + c["TIMEOUT"]
        lo, hi = wilson(c["WIN"], n)
        verdict = "COLLECTING"
        if n >= MIN_EVIDENCE:
            verdict = "PROPOSE_RELAX" if lo > BREAKEVEN_WR else "CONFIRMED" if hi < BREAKEVEN_WR else "INCONCLUSIVE"
        out.append({"gate": why, "strategy": sid, "n": n, "blocked_wins": c["WIN"], "saved_losses": c["LOSS"],
                    "timeouts": c["TIMEOUT"], "win_rate": round(c["WIN"] / n, 3) if n else None,
                    "ci95": [round(lo, 3), round(hi, 3)], "verdict": verdict})  # fmt: skip
    return out


def lessons(grades: Sequence[Mapping[str, Any]], gates: Sequence[Mapping[str, Any]], top: int = 8) -> list[str]:
    """Short evidence-bearing lines for the agents and the owner (deterministic; no model writes them)."""
    out: list[str] = []
    by: dict[tuple[Any, Any], list[Mapping[str, Any]]] = defaultdict(list)
    for g in grades:
        by[(g.get("strategy"), g.get("regime"))].append(g)
    cells = []
    for (sid, reg), gs in by.items():
        wins = sum(1 for g in gs if g["win"])
        net = sum(float(g["net"]) for g in gs)
        cells.append((net, sid, reg, len(gs), wins))
    for net, sid, reg, n, wins in sorted(cells)[:3]:
        if net < 0:
            out.append(f"{sid} in {reg}: {n} trades, {wins} won, net ₹{net:,.0f} — weakest cell so far")
    for net, sid, reg, n, wins in sorted(cells, reverse=True)[:2]:
        if net > 0:
            out.append(f"{sid} in {reg}: {n} trades, {wins} won, net +₹{net:,.0f} — strongest cell so far")
    tags: dict[str, int] = defaultdict(int)
    for g in grades:
        for t in g["tags"]:
            tags[t] += 1
    for t, k in sorted(tags.items(), key=lambda x: -x[1]):
        out.append(f"{t}: {k} trade(s)")
    for g in sorted(gates, key=lambda x: -int(x["blocked_wins"])):
        if g["verdict"] in ("PROPOSE_RELAX", "CONFIRMED"):
            out.append(
                f"gate {g['gate']} on {g['strategy']}: {g['verdict']} — blocked {g['blocked_wins']} wins, "
                f"saved {g['saved_losses']} losses of {g['n']} (win rate {g['win_rate']}, CI {g['ci95']})"
            )
    return out[:top]
