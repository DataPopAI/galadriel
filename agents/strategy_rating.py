"""Strategy tester: the catalogue, the keep / eliminate rules and the 0–10 rating meter (owner 2026-12-15 07:46).

"Create a tab in dashboard 'Strategy tester' and display all 25 strategies with it's testing performance, number of
times strategy used, win rate, lose rate, out of 10 rating meter displaying should we keep strategy or not and the
meter keeps on updating based on performance of each strategy. Write conditions and parameters to consider a strategy
to be eliminated based on performance." Paper trading runs until EVALUATION_END (2027-04-15), the final review.

Two sources of evidence, both measured after every cost (statutory charges, the bid-ask spread, slippage):
* HISTORY — the edge lab (tools/edge_lab.py): each price-testable strategy on 8 years of 1-minute Nifty futures, every
  signal converted to the option it would buy (strike, expiry, IV, theta), in three periods: DESIGN 2019–2022, CONFIRM
  2023–2024, FINAL 2025–today. Order-flow / order-book / option-chain strategies have no history before Dec 2026 and
  are judged on live evidence only.
* LIVE — the per-strategy paper ledgers (agents/strategy_ledgers.py): every signal each strategy fires, paper traded
  independently on live bid / ask, one position per strategy at a time, never a real order.

Everything here is pure arithmetic on those results (no I/O): the gateway and the nightly tool call it.

THE RULES (docs/STRATEGY_TESTER.md is the owner-facing copy; the numbers are the constants below).

History survival criteria (all seven must pass for HISTORY PASS):
  H1 sample        ≥ HIST_MIN_TRADES trades in total and ≥ HIST_MIN_PER_PERIOD in each period;
  H2 every period  average net ₹ per lot > 0 in DESIGN, CONFIRM and FINAL;
  H3 profit factor overall ≥ HIST_MIN_PF;
  H4 luck-adjusted deflated Sharpe ratio > 0 (corrected for the number of strategies tested);
  H5 no one year   no single calendar year earns more than HIST_MAX_YEAR_SHARE of the total net profit;
  H6 stability     ≥ HIST_MIN_STABILITY of the ±20 % parameter variants stay profitable (n/a: no parameters);
  H7 overfitting   probability of backtest overfitting (CSCV) ≤ HIST_MAX_PBO (n/a: fewer than two variants).
History FAIL = average net negative in ≥ 2 of the 3 periods and profit factor < HIST_FAIL_PF over ≥ HIST_MIN_TRADES.

Elimination (any one, once its sample minimum is met):
  E1 early cut     live ≥ E1_MIN_N trades, profit factor < E1_MAX_PF and total net < 0;
  E2 statistical   live ≥ E2_MIN_N trades and t-statistic of net ₹ per lot ≤ E2_MAX_T (≈ 84 % sure the edge is < 0);
  E3 final review  on / after EVALUATION_END: live ≥ FINAL_MIN_N and profit factor ≥ FINAL_MIN_PF, average net > 0 and
                   t ≥ FINAL_MIN_T → KEEP, otherwise ELIMINATE; fewer than FINAL_MIN_N trades → PAPER_ONLY (keeps
                   paper trading, never the main book, until it has the sample);
  E4 history fail  History FAIL, unless live evidence contradicts it (≥ E4_OVERRIDE_N trades with t ≥ E4_OVERRIDE_T:
                   the history is a reconstruction, the live ledger is the real thing).
Warnings (WATCH, never elimination on their own):
  W1 losing streak ≥ W1_STREAK consecutive live losses;
  W2 edge decay    the last W2_RECENT live trades have profit factor < W2_MAX_PF while the earlier ones were > 1.
KEEP before the final review: live ≥ KEEP_MIN_N, profit factor ≥ KEEP_MIN_PF, t ≥ KEEP_MIN_T and no History FAIL.
An eliminated strategy's meter is capped at ELIMINATE_CAP, so the needle and the verdict never disagree.

The meter (0–10; 5 = no evidence either way):
  history score H: +1 per period with ≥ HIST_MIN_PER_PERIOD trades and average net > 0 (max 3); + 2 × min(1,
    max(0, (PF − 1) / 0.3)); + 1.5 if deflated Sharpe > 0; + 0.75 stability ≥ HIST_MIN_STABILITY (0.375 n/a);
    + 0.75 PBO ≤ HIST_MAX_PBO (0.375 n/a); + min(1, n / HIST_MIN_TRADES); + 1 if no year > HIST_MAX_YEAR_SHARE.
  live score L = 5 + 5·tanh(t / 2), t = the t-statistic of net ₹ per lot (t = +2 → 8.8, 0 → 5, −2 → 1.2), from
    LIVE_MIN_N trades.
  rating = w·L + (1 − w)·H with w = n_live / (n_live + LIVE_WEIGHT_K): history leads at first, live evidence takes over
    as trades accumulate. One source only → that source.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

__all__ = [
    "EVALUATION_END",
    "LAB_STRATEGIES",
    "PERIODS",
    "catalogue",
    "history_criteria",
    "history_score",
    "live_stats",
    "rate",
]

ROOT = Path(__file__).resolve().parents[1]
EVALUATION_END = dt.date(2027, 4, 15)  # owner 2026-12-15 07:46: "Let the system paper trade till 15th April 2027"
PERIODS = {
    "DESIGN": ("2019-01-01", "2022-12-31"),
    "CONFIRM": ("2023-01-01", "2024-12-31"),
    "FINAL": ("2025-01-01", "2099-12-31"),
}

HIST_MIN_TRADES = 100
HIST_MIN_PER_PERIOD = 20
HIST_MIN_PF = 1.15
HIST_MAX_YEAR_SHARE = 0.5
HIST_MIN_STABILITY = 0.7
HIST_MAX_PBO = 0.5
HIST_FAIL_PF = 0.9
E1_MIN_N, E1_MAX_PF = 30, 0.7
E2_MIN_N, E2_MAX_T = 60, -1.0
FINAL_MIN_N, FINAL_MIN_PF, FINAL_MIN_T = 100, 1.10, 1.0
E4_OVERRIDE_N, E4_OVERRIDE_T = 30, 1.5
W1_STREAK = 12
W2_RECENT, W2_MAX_PF = 30, 0.8
KEEP_MIN_N, KEEP_MIN_PF, KEEP_MIN_T = 60, 1.2, 1.5
LIVE_MIN_N = 5
LIVE_WEIGHT_K = 50.0
PROMISING_MIN = 6.5
WATCH_MAX = 4.0
ELIMINATE_CAP = 3.0  # an eliminated strategy's meter shows at most this

# strategies the edge lab can rebuild from 1-minute futures bars (+ the ATM IV history); the rest are live-only
LAB_STRATEGIES: dict[str, str] = {
    "orb_15m_confirmed": "the live code (agents/orb.py) exactly, variant F2 as tested",
    "trend_day_momentum": "the live code (agents/trend.py) on closed 1-minute bars",
    "day_extreme_breakout": "registry trigger; bar delta approximated by bulk volume classification",
    "flow_surge_momentum": "registry trigger; bar delta approximated by bulk volume classification",
    "vp_ib_extension": "registry trigger; CVD slope approximated by bulk volume classification",
    "seas_intraday_momentum": "registry trigger (09:45 return, entry 15:00)",
    "opt_vrp_timing": "filter: ORB + trend trades split by the VRP percentile",
    "opt_iv_percentile_entry": "filter: ORB + trend trades split by the IV percentile",
    "new_gap_continuation": "new candidate, rules declared 2026-12-15",
    "new_gap_fill": "new candidate, rules declared 2026-12-15",
    "new_last_half_hour_momentum": "new candidate, rules declared 2026-12-15",
    "new_expiry_day_orb": "new candidate, rules declared 2026-12-15",
    "new_vol_timing_straddle": "new candidate, rules declared 2026-12-15",
}
NEW_CANDIDATES: dict[str, tuple[str, str]] = {
    "new_gap_continuation": ("Opening gap continuation", "gap"),
    "new_gap_fill": ("Opening gap fill", "gap"),
    "new_last_half_hour_momentum": ("First half-hour → last half-hour momentum (unfiltered)", "seasonality"),
    "new_expiry_day_orb": ("Expiry-day 15-minute ORB on the expiring option", "expiry"),
    "new_vol_timing_straddle": ("Volatility timing: long ATM straddle when realised vol > implied", "volatility"),
}
CODE_PLANS = {
    "orb_15m_confirmed": ("15-minute opening-range breakout, confirmed (code)", "price"),
    "trend_day_momentum": ("Trend-day momentum (code)", "trend_following"),
    "long_straddle": ("Long ATM straddle (code)", "options"),
}
FILTERS = {"opt_vrp_timing", "opt_iv_percentile_entry"}


def catalogue() -> list[dict[str, Any]]:
    """Every strategy the tester shows: the registry (25), the code plans (3), the book setups (6), new candidates."""
    reg = yaml.safe_load((ROOT / "spec/strategy_registry.yaml").read_text())
    kn = yaml.safe_load((ROOT / "spec/orderflow_knowledge.yaml").read_text())
    rows: list[dict[str, Any]] = []
    for s in reg["strategies"]:
        rel = s.get("auction_relation")
        kind = "ENTRY" if rel != "NOT_AN_ENTRY" else "FILTER" if s["id"] in FILTERS else "RULE"
        rows.append({"id": s["id"], "name": s.get("name"), "family": s.get("family"), "group": "Registry",
                     "tier": s.get("tier"), "kind": kind})  # fmt: skip
    for sid, (name, fam) in CODE_PLANS.items():
        rows.append({"id": sid, "name": name, "family": fam, "group": "Code plans", "tier": None, "kind": "ENTRY"})
    for key in ("setups", "liquidity_setups"):
        v = kn.get(key) or {}
        for sid in v if isinstance(v, dict) else [x.get("id") for x in v]:
            rows.append({"id": sid, "name": str(sid).replace("_", " ").capitalize(), "family": "order_flow",
                         "group": "Book setups", "tier": None, "kind": "ENTRY"})  # fmt: skip
    for sid, (name, fam) in NEW_CANDIDATES.items():
        rows.append({"id": sid, "name": name, "family": fam, "group": "New candidates", "tier": None,
                     "kind": "ENTRY"})  # fmt: skip
    for r in rows:
        r["testable"] = "HISTORY + LIVE" if r["id"] in LAB_STRATEGIES else "LIVE ONLY"
        if r["id"].startswith("new_"):
            r["testable"] = "HISTORY"
        r["lab_method"] = LAB_STRATEGIES.get(r["id"])
    return rows


# -- statistics -------------------------------------------------------------------------------------------------------
def _pf(pnl: Sequence[float]) -> float | None:
    w = sum(x for x in pnl if x > 0)
    lo = -sum(x for x in pnl if x <= 0)
    if lo <= 0:
        return None if w <= 0 else 99.0
    return round(w / lo, 3)


def _t(pnl: Sequence[float]) -> float | None:
    n = len(pnl)
    if n < 2:
        return None
    m = sum(pnl) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in pnl) / (n - 1))
    return None if sd <= 0 else round(m / (sd / math.sqrt(n)), 3)


def live_stats(trades: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Live ledger summary from closed trades (``pnl`` = net ₹ per lot, in time order; ``options_agreed``)."""
    pnl = [float(t["pnl"]) for t in trades if t.get("pnl") is not None]
    n = len(pnl)
    if not n:
        return {"n": 0}
    wins = sum(1 for x in pnl if x > 0)
    streak = best = 0
    for x in pnl:
        streak = streak + 1 if x <= 0 else 0
        best = max(best, streak)
    eq = peak = dd = 0.0
    for x in pnl:
        eq += x
        peak, dd = max(peak, eq), max(dd, peak - eq)
    agree = [float(t["pnl"]) for t in trades if t.get("pnl") is not None and t.get("options_agreed") is True]
    disagree = [float(t["pnl"]) for t in trades if t.get("pnl") is not None and t.get("options_agreed") is False]

    def split(xs: list[float]) -> dict[str, Any]:
        return {"n": len(xs), "win_rate": round(sum(1 for x in xs if x > 0) / len(xs), 3) if xs else None,
                "avg": round(sum(xs) / len(xs), 2) if xs else None}  # fmt: skip

    recent = pnl[-W2_RECENT:]
    earlier = pnl[:-W2_RECENT]
    return {
        "n": n, "wins": wins, "losses": n - wins, "win_rate": round(wins / n, 3), "loss_rate": round(1 - wins / n, 3),
        "net": round(sum(pnl), 2), "avg": round(sum(pnl) / n, 2), "pf": _pf(pnl), "t": _t(pnl),
        "max_dd": round(dd, 2), "max_losing_streak": best, "recent_pf": _pf(recent) if len(pnl) > W2_RECENT else None,
        "earlier_pf": _pf(earlier) if earlier else None,
        "options_agreed": split(agree), "options_disagreed": split(disagree),
    }  # fmt: skip


def history_criteria(h: Mapping[str, Any] | None) -> dict[str, Any]:
    """H1–H7 pass / fail (None = not applicable) and the History PASS / FAIL flags, from an edge-lab summary."""
    if not h or not h.get("n"):
        return {"available": False}
    per = h.get("periods") or {}
    n = int(h["n"])
    c: dict[str, bool | None] = {
        "H1_sample": n >= HIST_MIN_TRADES and all(int((per.get(p) or {}).get("n") or 0) >= HIST_MIN_PER_PERIOD
                                                  for p in PERIODS),
        "H2_every_period": all(float((per.get(p) or {}).get("avg") or 0) > 0 for p in PERIODS),
        "H3_profit_factor": (h.get("pf") or 0) >= HIST_MIN_PF,
        "H4_deflated_sharpe": None if h.get("dsr") is None else float(h["dsr"]) > 0,
        "H5_no_one_year": None if h.get("max_year_share") is None
        else float(h.get("net") or 0) > 0 and float(h["max_year_share"]) <= HIST_MAX_YEAR_SHARE,
        "H6_stability": None if h.get("stability") is None else float(h["stability"]) >= HIST_MIN_STABILITY,
        "H7_overfitting": None if h.get("pbo") is None else float(h["pbo"]) <= HIST_MAX_PBO,
    }  # fmt: skip
    neg = sum(1 for p in PERIODS if int((per.get(p) or {}).get("n") or 0) > 0 and float(per[p].get("avg") or 0) < 0)
    fail = n >= HIST_MIN_TRADES and neg >= 2 and (h.get("pf") or 0) < HIST_FAIL_PF
    return {"available": True, "criteria": c, "passed": all(v is not False for v in c.values()), "failed": fail,
            "failed_count": sum(1 for v in c.values() if v is False)}  # fmt: skip


def history_score(h: Mapping[str, Any] | None) -> float | None:
    if not h or int(h.get("n") or 0) < LIVE_MIN_N:
        return None
    per = h.get("periods") or {}
    s = float(sum(1 for p in PERIODS if int((per.get(p) or {}).get("n") or 0) >= HIST_MIN_PER_PERIOD
                  and float(per[p].get("avg") or 0) > 0))  # fmt: skip
    s += 2.0 * min(1.0, max(0.0, (float(h.get("pf") or 0) - 1.0) / 0.3))
    s += 1.5 if (h.get("dsr") is not None and float(h["dsr"]) > 0) else 0.0
    st, pbo = h.get("stability"), h.get("pbo")
    s += 0.375 if st is None else 0.75 if float(st) >= HIST_MIN_STABILITY else 0.0
    s += 0.375 if pbo is None else 0.75 if float(pbo) <= HIST_MAX_PBO else 0.0
    s += min(1.0, int(h["n"]) / HIST_MIN_TRADES)
    ys = h.get("max_year_share")
    s += 1.0 if ys is not None and float(h.get("net") or 0) > 0 and float(ys) <= HIST_MAX_YEAR_SHARE else 0.0
    return round(min(10.0, s), 2)


def _live_score(ls: Mapping[str, Any]) -> float | None:
    if int(ls.get("n") or 0) < LIVE_MIN_N or ls.get("t") is None:
        return None if int(ls.get("n") or 0) < LIVE_MIN_N else 5.0
    return round(5.0 + 5.0 * math.tanh(float(ls["t"]) / 2.0), 2)


def rate(kind: str, hist: Mapping[str, Any] | None, live: Mapping[str, Any], today: dt.date) -> dict[str, Any]:
    """The meter and the verdict for one strategy. ``hist``: the edge lab's summary (or None); ``live``: live_stats."""
    hc = history_criteria(hist)
    hs = history_score(hist)
    ls = _live_score(live)
    n = int(live.get("n") or 0)
    if hs is not None and ls is not None:
        w = n / (n + LIVE_WEIGHT_K)
        rating: float | None = round(w * ls + (1 - w) * hs, 1)
    else:
        rating = None if hs is None and ls is None else round(hs if ls is None else ls, 1)  # type: ignore[arg-type]
    reasons: list[str] = []
    pf, t, net = live.get("pf"), live.get("t"), float(live.get("net") or 0)
    override = n >= E4_OVERRIDE_N and t is not None and float(t) >= E4_OVERRIDE_T
    hist_fail = bool(hc.get("failed")) and not override
    elim: list[str] = []
    if n >= E1_MIN_N and pf is not None and float(pf) < E1_MAX_PF and net < 0:
        elim.append(f"E1 early cut: {n} live trades, profit factor {pf} < {E1_MAX_PF}, net ₹{net:,.0f}")
    if n >= E2_MIN_N and t is not None and float(t) <= E2_MAX_T:
        elim.append(f"E2 statistical: t = {t} ≤ {E2_MAX_T} over {n} live trades")
    if hist_fail:
        elim.append("E4 history fail: average net negative in ≥ 2 of 3 periods, profit factor "
                    f"{float((hist or {}).get('pf') or 0):.2f} < {HIST_FAIL_PF}")  # fmt: skip
    warn: list[str] = []
    if int(live.get("max_losing_streak") or 0) >= W1_STREAK:
        warn.append(f"W1 losing streak {live['max_losing_streak']}")
    if (
        live.get("recent_pf") is not None
        and float(live["recent_pf"]) < W2_MAX_PF
        and float(live.get("earlier_pf") or 0) > 1
    ):
        warn.append(f"W2 edge decay: last {W2_RECENT} trades profit factor {live['recent_pf']}")
    if kind != "ENTRY":
        verdict = "RULE" if kind == "RULE" else "FILTER"
        reasons.append("not an entry: judged by whether it improves the strategies it governs")
    elif today >= EVALUATION_END:
        ok = (n >= FINAL_MIN_N and pf is not None and float(pf) >= FINAL_MIN_PF and float(live.get("avg") or 0) > 0
              and t is not None and float(t) >= FINAL_MIN_T and not hist_fail)  # fmt: skip
        verdict = "KEEP" if ok else "PAPER_ONLY" if n < FINAL_MIN_N and not elim else "ELIMINATE"
        reasons.append(f"E3 final review ({EVALUATION_END.isoformat()})")
    elif elim:
        verdict = "ELIMINATE"
    elif (n >= KEEP_MIN_N and pf is not None and float(pf) >= KEEP_MIN_PF and t is not None
          and float(t) >= KEEP_MIN_T):  # fmt: skip
        verdict = "KEEP"
    elif rating is None:
        verdict = "NO_DATA"
    elif warn or rating < WATCH_MAX:
        verdict = "WATCH"
    elif rating >= PROMISING_MIN:
        verdict = "PROMISING"
    else:
        verdict = "TESTING"
    if verdict == "ELIMINATE" and rating is not None:  # the meter never reads "keep-ish" beside an elimination
        rating = min(rating, ELIMINATE_CAP)
    reasons += elim + warn
    if hc.get("available"):
        reasons.append("history " + ("PASS" if hc["passed"] else f"{hc['failed_count']} of 7 criteria failed"))
    return {"rating": rating, "history_score": hs, "live_score": ls, "live_weight": round(n / (n + LIVE_WEIGHT_K), 2),
            "verdict": verdict, "reasons": reasons, "history": hc}  # fmt: skip
