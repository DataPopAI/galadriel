"""Strategy selection and orchestration engine (owner brief 2026-12-12 16:13, §4–§8).

Order of work, every entry cycle (and on every changed plan set in shadow mode):
1. REGIME — the classifier's probabilities (agents/regime.py) and the market direction (agents/direction.py).
2. ELIGIBILITY — only strategies whose OWN entry conditions fired compete (a code plan exists = its trigger fired).
   HARD VETO removes a candidate: invalid / expired setup, missing or stale critical data, its own invalidation, risk
   restrictions, liquidity, prohibited conditions (``HARD``), or expected regime compatibility C below C_MIN (0.35;
   0.45 when the regime is MIXED). SOFT DISAGREEMENT never removes one: an opposite-side signal, a two-sided market,
   no independent confirmation, a regime-label objection (``SOFT``) — each costs SOFT_PENALTY points.
3. RANKING — six components on 0–100, missing ones LEFT OUT (not read as 50) and the coverage reported:
   regime compatibility 100·C (25 %), live signal confidence (20 %), out-of-sample performance in this regime (20 %),
   order-flow confirmation (15 %), expected net profitability (10 %), data quality (10 %).
   S = Σ wᵢxᵢ / Σ wᵢ(present); coverage = Σ wᵢ(present) / Σ wᵢ. MIXED regime: S × (0.7 + 0.3·min(1, conf / 0.40)).
   · signal confidence = 100 × mean of: the plan's own checks passed (ORB) / trend score (trend plan); independent
     evidence families min(1, n / 3); at a key level (1 / 0); min(1, reward-risk / 3)
   · performance = 50 + 50·tanh(shrunk R / 0.3), shrunk R = n/(n+10)·mean R, only with n ≥ 20 (agents/perf.py)
   · order flow = 50 + 50·mean(Orderbook agent's signed confidence × quality, sign of the CVD slope vs the side)
   · net profitability = 50 + 50·tanh(EV / 0.5), EV = p·RR − (1 − p) in R, p = the cell's win rate (n ≥ 20)
   · data quality = 100 × mean(the three specialists' report quality, the regime report's coverage)
4. CLUSTERING — candidates on the same side with the same kind of opportunity (a breakout, a continuation and a trend
   entry are one directional move; reversals at one side are one fade; magnets; volatility) form one cluster. The best
   score is the PRIMARY; the others are supporting evidence, discounted by correlation ρ (0.9 same evidence family,
   0.6 different family): bonus = min(10, 10 · Σ(1 − ρⱼ)). Correlated signals never count as independent votes.
   The day trend's lifecycle (agents/trend_lifecycle.py) adds SOFT codes: DAY_TREND_FADING / DAY_TREND_REVERSING on
   a with-trend move, AGAINST_ / FADING_A_HEALTHY_DAY_TREND against a STRONG+ trend that is CONTINUING / SLOWING — each
   −SOFT_PENALTY; never a veto, never from 1-minute pressure (labels chosen by their measured forward drift).
5. CONFLICT — the best opposite-side cluster's score × 0.15 is subtracted from each cluster (soft disagreement), and
   when the best two opposite clusters end within CONFLICT_MARGIN (5) points of each other it is NO TRADE (genuinely
   two-sided). No single strategy can veto another.
6. SELECTION — the primary of the best cluster if its final score ≥ S_MIN (55) and coverage ≥ 0.60; else NO TRADE.
   RISK ALLOCATION — risk_fraction = max(0.5, min(1, 0.5 + 0.5·(S − S_MIN)/(100 − S_MIN))) × (0.75 if MIXED): a
   multiplier on the existing per-trade risk limit (never above it). Other clusters scoring ≥ S_MIN are independent
   opportunities listed as alternatives; with the exposure limit of one open position they wait, never stack.
   MEMORY — the Memory store's per-strategy record, performance by regime and lessons are attached to each candidate
   (the performance component comes from it); memory never selects or vetoes.
   The result then goes to the central decision (specialist checks) → risk approval → execution, unchanged.
All weights and thresholds are configurable (galadriel.selection_config) and are initial values, not optimal ones.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from agents.compat import expected_compat
from agents.perf import MIN_N, performance_score

__all__ = ["DEFAULT_CONFIG", "HARD", "SOFT", "select"]

HARD = {
    "PRICE_ALREADY_BEYOND_INVALIDATION": "strategy invalidation", "LEVEL_TOO_FAR_FROM_PRICE": "invalid setup",
    "NO_LIQUID_STRIKE": "liquidity", "SPREAD_TOO_WIDE": "liquidity", "NO_QUOTE": "missing data",
    "STALE_QUOTE": "stale data", "STOP_TOO_WIDE_FOR_PREMIUM": "risk", "REWARD_RISK_BELOW_MIN_RR": "risk",
    "NOT_AT_KEY_LEVEL": "invalid setup (no key level)", "KEY_LEVEL_BEFORE_MIN_TARGET": "risk (no room)",
    "NO_PRICE": "missing data", "NO_PRICE_OR_ATR": "missing data", "STOP_TOO_FAR_FROM_PRICE": "risk",
    "OUTSIDE_TREND_ENTRY_WINDOW": "prohibited time", "MAX_TREND_ENTRIES_DAY": "risk", "TREND_COOLDOWN": "risk",
    "ORB_ALREADY_TRADED_TODAY": "risk", "WAITING_FOR_PULLBACK_OR_BREAKOUT": "invalid setup (no trigger)",
    "EXTENDED_FROM_EMA9": "invalid setup (chasing)",
}  # fmt: skip
HARD_PREFIX = {
    "ORB_FAKEOUT_RISK": "strategy invalidation (fakeout checks)",
    "ORB_DESK_CHECK": "strategy invalidation (desk checks)",
    "ROUTER": "prohibited by day type",
}
SOFT = {
    "TWO_SIDED_MARKET",
    "NO_INDEPENDENT_CONFIRMATION",
    "AGAINST_ONE_SIDED_MARKET",
    "AGAINST_CONFIRMED_BREAKOUT",
    "REGIME_BALANCE_NO_CONTINUATION",
    "REGIME_TREND_DOWN_NO_CE",
    "REGIME_TREND_UP_NO_PE",
    "SHADOW_MODE",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "mode": "SHADOW",
    "weights": {
        "compat": 0.25,
        "signal": 0.20,
        "performance": 0.20,
        "orderflow": 0.15,
        "profit": 0.10,
        "quality": 0.10,
    },
    "c_min": 0.35,
    "c_min_mixed": 0.45,
    "s_min": 55.0,
    "coverage_min": 0.60,
    "soft_penalty": 5.0,
    "opposite_penalty": 0.15,
    "conflict_margin": 5.0,
    "support_cap": 10.0,
    "rho_same_family": 0.9,
    "rho_cross_family": 0.6,
    "max_positions": 1,
}
GROUP = {"BREAKOUT": "DIRECTIONAL_MOVE", "CONTINUATION": "DIRECTIONAL_MOVE", "TREND_DAY": "DIRECTIONAL_MOVE",
         "REVERSAL": "FADE", "MAGNET": "MAGNET", "VOLATILITY": "VOLATILITY"}  # fmt: skip
QUALITY = {"HIGH": 1.0, "MEDIUM": 0.7, "LOW": 0.4}


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _hard(code: str | None) -> str | None:
    if not code:
        return None
    if code in HARD:
        return HARD[code]
    for p, why in HARD_PREFIX.items():
        if code.startswith(p):
            return why
    return None if code in SOFT else f"blocked: {code}"


def _signal(p: Mapping[str, Any]) -> float | None:
    parts: list[float] = []
    orb = p.get("orb") or {}
    if orb.get("checks"):
        on = [c for c in orb["checks"] if c.get("on")] + list(p.get("desk_checks") or [])
        if on:
            parts.append(sum(1 for c in on if c.get("ok")) / len(on))
    tr = (p.get("trend") or {}).get("score")
    if tr is not None:
        parts.append(min(1.0, abs(float(tr))))
    ev = p.get("evidence")
    if isinstance(ev, list):
        parts.append(min(1.0, len(ev) / 3))
    if "at_level" in p and p.get("archetype") not in ("TREND_DAY", "VOLATILITY") and not orb:
        parts.append(1.0 if p.get("at_level") else 0.0)
    rr = _f(p.get("reward_risk"))
    if rr is not None:
        parts.append(min(1.0, max(0.0, rr / 3)))
    return round(100 * sum(parts) / len(parts), 1) if parts else None


def _orderflow(side: str, reports: Mapping[str, Any], view: Mapping[str, Any]) -> float | None:
    parts: list[float] = []
    r = reports.get("orderbook") or {}
    dirn = str(r.get("direction") or "")
    if dirn in ("LONG", "SHORT", "NEUTRAL") and r.get("confidence") is not None:
        sg = 0 if dirn == "NEUTRAL" or side == "BOTH" else (1 if (dirn == "LONG") == (side == "CE") else -1)
        parts.append(sg * float(r["confidence"]) / 100 * QUALITY.get(str(r.get("data_quality")), 0.4))
    slope = _f(((view.get("orderbook") or {}).get("cvd") or {}).get("slope"))
    if slope is not None and side in ("CE", "PE") and slope != 0:
        parts.append(1.0 if (slope > 0) == (side == "CE") else -1.0)
    return round(50 + 50 * sum(parts) / len(parts), 1) if parts else None


def _quality(reports: Mapping[str, Any], regime: Mapping[str, Any]) -> float | None:
    q = [QUALITY.get(str((reports.get(a) or {}).get("data_quality"))) for a in ("orderbook", "options",
                                                                                     "indicators")]  # fmt: skip
    vals = [x for x in q if x is not None]
    cov = _f(regime.get("coverage"))
    if cov is not None:
        vals.append(cov)
    return round(100 * sum(vals) / len(vals), 1) if vals else None


def _trend_soft(trend: Mapping[str, Any] | None, side: str, group: str) -> list[str]:
    """Soft disagreement from the day trend's lifecycle (agents/trend_lifecycle.py) — it lowers a score, never
    blocks: a with-trend move into a FADING / REVERSING day trend; a move against a STRONG+ day trend that is
    CONTINUING / SLOWING; a fade of such a trend. Only labels whose forward 30-minute drift held on BOTH history
    periods are used (tools/trend_lifecycle_backtest.py: FADING −1.7 / −1.5 pts, REVERSING −2.2 / −1.5, CONTINUING
    +0.1 / +0.9, SLOWING +1.2 / +0.9; ACCELERATING flipped sign out of sample and EXHAUSTED had no negative drift, so
    neither is used). Immediate 1-minute pressure is not used here."""
    day = (trend or {}).get("day") or {}
    u = {"BULLISH": 1, "BEARISH": -1}.get(str(day.get("direction")), 0)
    if not u or side not in ("CE", "PE"):
        return []
    s = 1 if side == "CE" else -1
    h, st = str(day.get("health")), str(day.get("strength"))
    out = []
    if group == "DIRECTIONAL_MOVE" and s == u and h in ("FADING", "REVERSING"):
        out.append(f"DAY_TREND_{h}")
    healthy = h in ("CONTINUING", "SLOWING") and st in ("STRONG", "VERY_STRONG")
    if s != u and healthy:
        out.append("FADING_A_HEALTHY_DAY_TREND" if group == "FADE" else "AGAINST_A_HEALTHY_DAY_TREND")
    return out


def _leaderboard(
    cands: Sequence[Mapping[str, Any]],
    rejected: Sequence[Mapping[str, Any]],
    prim: Mapping[str, Any] | None,
    best: Mapping[str, Any] | None,
    clusters: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Every strategy of this cycle with its score and status for the dashboard: SELECTED, SUPPORTING (same
    opportunity as the selection), ELIGIBLE (ranked, not chosen), INELIGIBLE (hard veto, with the reason)."""
    sup = {s["strategy"] for s in (best or {}).get("supporting") or []} if prim else set()
    rows = []
    for x in sorted(cands, key=lambda x: -x["score"]):
        st = ("SELECTED" if prim is not None and x["strategy"] == prim["strategy"] and x["side"] == prim["side"]
              else "SUPPORTING" if x["strategy"] in sup else "ELIGIBLE")  # fmt: skip
        rows.append({"strategy": x["strategy"], "side": x["side"], "score": x["score"], "status": st,
                     "coverage": x["coverage"], "soft": x["soft"], "missing": x["missing"],
                     "components": x["components"]})  # fmt: skip
    rows += [{"strategy": r["strategy"], "side": r["side"], "score": None, "status": "INELIGIBLE",
              "reason": r["reason"]} for r in rejected]  # fmt: skip
    return rows


def select(  # noqa: PLR0917
    plans: Sequence[Mapping[str, Any]],
    regime: Mapping[str, Any],
    matrix: Mapping[str, Mapping[str, Any]],
    stats: Mapping[str, Mapping[str, Any]],
    reports: Mapping[str, Any],
    view: Mapping[str, Any],
    now: dt.datetime,
    global_veto: str | None = None,
    cfg: Mapping[str, Any] | None = None,
    memory: Mapping[str, Mapping[str, Any]] | None = None,
    trend: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The selection result (module docstring)."""
    c = {**DEFAULT_CONFIG, **(cfg or {})}
    w = {**DEFAULT_CONFIG["weights"], **(c.get("weights") or {})}
    probs = regime.get("probabilities") or {}
    reg = str(regime.get("held_regime") or regime.get("regime") or "UNKNOWN")
    mixed = bool(regime.get("mixed"))
    conf = _f(regime.get("confidence")) or 0.0
    c_min = float(c["c_min_mixed"] if mixed else c["c_min"])
    rejected: list[dict[str, Any]] = []
    cands: list[dict[str, Any]] = []
    for p in plans:
        sid, side = str(p.get("strategy") or ""), str(p.get("side") or "")
        if not sid or side not in ("CE", "PE", "BOTH"):
            continue
        base = {"strategy": sid, "side": side, "archetype": p.get("archetype"), "family": p.get("family")}
        if global_veto:
            rejected.append({**base, "veto": "HARD", "reason": global_veto})
            continue
        code = p.get("blocked")
        hv = _hard(str(code) if code else None)
        if hv:
            rejected.append({**base, "veto": "HARD", "reason": f"{hv} ({code})"})
            continue
        row = matrix.get(sid)
        cc = expected_compat(row, side, probs) if probs else None
        if row is None:
            rejected.append({**base, "veto": "HARD", "reason": "no compatibility row (unregistered strategy)"})
            continue
        if cc is None or cc < c_min:
            rejected.append({**base, "veto": "HARD", "reason": f"regime incompatible: C {cc} < {c_min}"
                             f"{' (mixed regime)' if mixed else ''}", "compat": cc})  # fmt: skip
            continue
        perf = performance_score(stats, sid, reg)
        cell = stats.get(f"{sid}|{reg}|*") or stats.get(f"{sid}|*|*") or {}
        rr = _f(p.get("reward_risk"))
        profit = None
        if cell.get("n", 0) >= MIN_N and rr is not None:
            pw = float(cell["win_rate"])
            profit = round(50 + 50 * math.tanh((pw * rr - (1 - pw)) / 0.5), 1)
        comp = {"compat": round(100 * cc, 1), "signal": _signal(p), "performance": perf.get("score"),
                "orderflow": _orderflow(side, reports, view), "profit": profit,
                "quality": _quality(reports, regime)}  # fmt: skip
        num = sum(w[k] * v for k, v in comp.items() if v is not None)
        den = sum(w[k] for k, v in comp.items() if v is not None)
        tot = sum(w.values())
        s = num / den if den else 0.0
        if mixed:
            s *= 0.7 + 0.3 * min(1.0, conf / 0.40)
        soft = [str(code)] if code and str(code) in SOFT and code != "SHADOW_MODE" else []
        soft += _trend_soft(trend, side, GROUP.get(str(p.get("archetype")), "OTHER"))
        s -= float(c["soft_penalty"]) * len(soft)
        cands.append({**base, "components": comp, "missing": [k for k, v in comp.items() if v is None],
                      "coverage": round(den / tot, 2), "score": round(s, 1), "compat": cc, "soft": soft,
                      "performance": perf, "group": GROUP.get(str(p.get("archetype")), "OTHER"),
                      "shadow_only": code == "SHADOW_MODE", "memory": (memory or {}).get(sid),
                      "plan": p})  # fmt: skip
    # clusters: one opportunity per side × kind of opportunity
    clusters: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for x in cands:
        clusters.setdefault((x["side"], x["group"]), []).append(x)
    cl_out: list[dict[str, Any]] = []
    for (side, grp), xs in clusters.items():
        xs.sort(key=lambda x: -x["score"])
        head = xs[0]
        sup = 0.0
        for o in xs[1:]:
            rho = c["rho_same_family"] if o.get("family") == head.get("family") else c["rho_cross_family"]
            sup += 1 - float(rho)
        bonus = min(float(c["support_cap"]), 10 * sup)
        cl_out.append({"side": side, "group": grp, "primary": head, "supporting": xs[1:],
                       "support_bonus": round(bonus, 1), "score": head["score"] + bonus})  # fmt: skip
    for k in cl_out:  # soft disagreement from the other side
        opps = [o["score"] for o in cl_out if o["side"] not in (k["side"], "BOTH") and k["side"] != "BOTH"]
        k["opposite_best"] = round(max(opps), 1) if opps else None
        k["final"] = round(k["score"] - float(c["opposite_penalty"]) * (max(opps) if opps else 0.0), 1)
    cl_out.sort(key=lambda k: -k["final"])
    result, why = "NO_TRADE", None
    best = cl_out[0] if cl_out else None
    if global_veto:
        why = global_veto
    elif best is None:
        why = "no strategy has a valid entry now" if not rejected else "every candidate was vetoed"
    else:
        opp = next((k for k in cl_out[1:] if k["side"] != best["side"] and "BOTH" not in (k["side"], best["side"])),
                   None)  # fmt: skip
        if best["final"] < float(c["s_min"]):
            why = f"best score {best['final']} < {c['s_min']}"
        elif best["primary"]["coverage"] < float(c["coverage_min"]):
            why = f"evidence coverage {best['primary']['coverage']} < {c['coverage_min']}"
        elif opp is not None and best["final"] - opp["final"] < float(c["conflict_margin"]):
            why = f"unresolved conflict: {best['side']} {best['final']} vs {opp['side']} {opp['final']}"
        else:
            result = "SELECTED"
    prim: dict[str, Any] | None = best["primary"] if best and result == "SELECTED" else None
    # risk allocation (a multiplier ≤ 1 on the EXISTING per-trade risk budget — no limit is raised): the share of the
    # score above the bar, floored at half; × 0.75 in a mixed regime. Independent opportunities (other clusters) are
    # listed as alternatives; the exposure limit is one open position, so they wait for risk budget rather than stack.
    alloc = None
    if prim is not None and best is not None:
        smin = float(c["s_min"])
        frac = max(0.5, min(1.0, 0.5 + 0.5 * (best["final"] - smin) / max(100.0 - smin, 1.0)))
        if mixed:
            frac *= 0.75
        alloc = {"risk_fraction": round(frac, 2), "max_open_positions": int(c["max_positions"]),
                 "basis": "share of the score above S_MIN, floored at 0.5, ×0.75 when the regime is mixed; "
                          "a multiplier on the existing risk limit, never above it"}  # fmt: skip
    alternatives = [{"strategy": k["primary"]["strategy"], "side": k["side"], "group": k["group"],
                     "final": k["final"], "status": "QUEUED (exposure limit: one open position)"}
                    for k in cl_out[1:] if k["final"] >= float(c["s_min"])] if result == "SELECTED" else []  # fmt: skip
    pl = (prim or {}).get("plan") or {}
    out = {
        "ts": now.isoformat(timespec="seconds"), "mode": c["mode"], "result": result, "no_trade_reason": why,
        "regime": regime.get("regime"), "regime_probabilities": probs, "regime_confidence": regime.get("confidence"),
        "direction": regime.get("direction"), "direction_score": regime.get("direction_score"),
        "selected": None if prim is None else {
            "strategy": prim["strategy"], "side": prim["side"],
            "direction": {"CE": "LONG", "PE": "SHORT"}.get(prim["side"], "STRADDLE"),
            "score": best["final"] if best else None, "components": prim["components"],
            "missing": prim["missing"], "coverage": prim["coverage"],
            "entry_conditions": pl.get("at_level") or pl.get("trigger") or pl.get("why"),
            "signal_quality": "HIGH" if prim["coverage"] >= 0.8 else "MEDIUM",
            "reward_risk": pl.get("reward_risk"), "invalidation": pl.get("invalidation"),
            "holding_horizon_min": pl.get("time_stop_min"), "shadow_only": prim["shadow_only"],
            "supporting": [s["strategy"] for s in best["supporting"]] if best else [],
        },
        "clusters": [{"side": k["side"], "group": k["group"], "primary": k["primary"]["strategy"],
                      "score": k["primary"]["score"], "support_bonus": k["support_bonus"],
                      "opposite_best": k["opposite_best"], "final": k["final"],
                      "supporting": [s["strategy"] for s in k["supporting"]]} for k in cl_out],
        "candidates": [{kk: v for kk, v in x.items() if kk != "plan"} for x in cands],
        "rejected": rejected, "hard_vetoes": [r for r in rejected if r["veto"] == "HARD"],
        "allocation": alloc, "alternatives": alternatives,
        "leaderboard": _leaderboard(cands, rejected, prim, best, cl_out),
        "soft_disagreements": [{"strategy": x["strategy"], "side": x["side"], "codes": x["soft"]}
                               for x in cands if x["soft"]],
    }  # fmt: skip
    key = json.dumps(
        [
            out["result"],
            (out["selected"] or {}).get("strategy"),
            (out["selected"] or {}).get("side"),
            sorted((x["strategy"], x["side"]) for x in cands),
            sorted(r["strategy"] for r in rejected),
        ]
    )
    out["fingerprint"] = hashlib.sha1(key.encode()).hexdigest()[:12]  # noqa: S324 — a change detector, not security
    return out
