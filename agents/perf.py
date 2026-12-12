"""Strategy performance learning and the overfitting check (owner brief 2026-12-12 16:13, §11).

``strategy_stats`` — rolling, chronological statistics per strategy × market regime × volatility state from closed
trades whose exit is BEFORE the as-of date (no look-ahead): trades n, win rate, net expectancy in R and in rupees,
profit factor, maximum drawdown in R, average R, the last-20 average R, mean costs and slippage, trade frequency
(trades per session with a trade) and signal reliability (mean predicted win probability − realised win rate). A
cell is used for ranking only when n ≥ MIN_N (else reported as INSUFFICIENT_SAMPLE, never as zero); its mean is
shrunk toward 0 by n / (n + K) so one trade cannot swing a weight (K = 10 trades of prior), and a strategy is never
disabled by a short losing streak — it ranks lower, it is not removed.

``pbo`` — Probability of Backtest Overfitting by combinatorially symmetric cross-validation (Bailey, Borwein, López de
Prado & Zhu 2017): split the variants' daily P&L into S blocks; for every half of the blocks taken as in-sample, take
the variant with the best in-sample Sharpe and find its rank among the variants in the other half; PBO = the share of
splits in which that rank falls at or below the median (logit ≤ 0). PBO near 0.5 or above = the selection is noise.
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

__all__ = ["K_PRIOR", "MIN_N", "pbo", "performance_score", "strategy_stats"]

MIN_N = 20
K_PRIOR = 10.0
RECENT = 20


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _r(item: Mapping[str, Any]) -> float | None:
    for k in ("R", "r_multiple", "outcome_r"):
        v = _f(item.get(k))
        if v is not None:
            return v
    pnl, risk = _f(item.get("pnl")), _f(item.get("risk_inr"))
    return pnl / risk if pnl is not None and risk else None


def _cell(rs: list[float], items: list[Mapping[str, Any]]) -> dict[str, Any]:
    n = len(rs)
    wins = [x for x in rs if x > 0]
    losses = [x for x in rs if x <= 0]
    eq = peak = dd = 0.0
    for x in rs:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    mean = sum(rs) / n
    costs = [v for v in (_f(i.get("costs")) for i in items) if v is not None]
    slip = [v for v in (_f(i.get("slippage")) for i in items) if v is not None]
    pnl = [v for v in (_f(i.get("pnl")) for i in items) if v is not None]
    days = {str(i.get("exit_ts") or i.get("ts") or i.get("t") or "")[:10] for i in items}
    pred: list[tuple[float, float]] = []
    for i, r in zip(items, rs, strict=True):
        pp = _f(i.get("pred_p"))
        if pp is not None:
            pred.append((pp, r))
    gap = (sum(p for p, _ in pred) / len(pred) - sum(1 for _, r in pred if r > 0) / len(pred)) if pred else None
    return {"n": n, "win_rate": round(len(wins) / n, 3), "expectancy_r": round(mean, 3),
            "shrunk_r": round(n / (n + K_PRIOR) * mean, 3),
            "expectancy_inr": round(sum(pnl) / len(pnl), 2) if pnl else None,
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
            "max_dd_r": round(dd, 2), "avg_r": round(mean, 3),
            "recent_r": round(sum(rs[-RECENT:]) / len(rs[-RECENT:]), 3),
            "costs": round(sum(costs) / len(costs), 2) if costs else None,
            "slippage": round(sum(slip) / len(slip), 2) if slip else None,
            "trades_per_session": round(n / max(len(days), 1), 2),
            # signal reliability: the predicted win probability recorded at entry vs the realised win rate (None
            # until trades carry a prediction); a positive gap = the signals promised more than they delivered
            "reliability_gap": None if gap is None else round(gap, 3),
            "status": "OK" if n >= MIN_N else "INSUFFICIENT_SAMPLE"}  # fmt: skip


def strategy_stats(items: Iterable[Mapping[str, Any]], asof: dt.date | None = None) -> dict[str, dict[str, Any]]:
    """{"<strategy>|<regime>|<vol>": cell, "<strategy>|*|*": cell, "<strategy>|<regime>|*": cell} from closed trades
    exited before ``asof``, in time order."""
    rows = []
    for it in items:
        r = _r(it)
        if r is None:
            continue
        ts = str(it.get("exit_ts") or it.get("ts") or it.get("t") or "")
        if asof is not None and ts[:10] >= asof.isoformat():
            continue  # chronological: only what was known before the day
        rows.append((ts, it, r))
    rows.sort(key=lambda x: x[0])
    groups: dict[str, list[tuple[float, Mapping[str, Any]]]] = defaultdict(list)
    for _, it, r in rows:
        sid = str(it.get("strategy") or "?")
        reg = str(it.get("regime6") or it.get("regime") or "UNKNOWN")
        vol = str(it.get("vol_state") or "UNKNOWN")
        for key in (f"{sid}|{reg}|{vol}", f"{sid}|{reg}|*", f"{sid}|*|*"):
            groups[key].append((r, it))
    return {k: _cell([r for r, _ in v], [i for _, i in v]) for k, v in groups.items()}


def performance_score(stats: Mapping[str, Mapping[str, Any]], sid: str, regime: str) -> dict[str, Any]:
    """0–100 from the most specific cell with n ≥ MIN_N (strategy × regime, else the strategy overall):
    50 + 50·tanh(shrunk R / 0.3). Fewer trades → MISSING (never read as 50)."""
    for key, scope in ((f"{sid}|{regime}|*", "regime"), (f"{sid}|*|*", "overall")):
        c = stats.get(key)
        if c and c.get("n", 0) >= MIN_N:
            sr = float(c["shrunk_r"])
            return {"score": round(50 + 50 * math.tanh(sr / 0.3), 1), "scope": scope, "n": c["n"],
                    "shrunk_r": sr, "recent_r": c.get("recent_r")}  # fmt: skip
    have = max((stats.get(k) or {}).get("n", 0) for k in (f"{sid}|{regime}|*", f"{sid}|*|*"))
    return {"score": None, "scope": None, "n": have, "status": f"MISSING (n {have} < {MIN_N})"}


def _sharpe(xs: Sequence[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m / sd if sd > 0 else 0.0


def pbo(series: Sequence[Sequence[float]], names: Sequence[str] | None = None, s: int = 10) -> dict[str, Any]:
    """CSCV probability of backtest overfitting; ``series``: one equal-length daily P&L list per variant."""
    n_var = len(series)
    t = min(len(x) for x in series)
    if n_var < 2 or t < 2 * s:
        return {"pbo": None, "why": "too few variants or days"}
    size = t // s
    blocks = [list(range(i * size, (i + 1) * size)) for i in range(s)]
    logits = []
    picks: dict[str, int] = defaultdict(int)
    for ins in itertools.combinations(range(s), s // 2):
        idx_in = [j for b in ins for j in blocks[b]]
        idx_out = [j for b in range(s) if b not in ins for j in blocks[b]]
        sr_in = [_sharpe([x[j] for j in idx_in]) for x in series]
        sr_out = [_sharpe([x[j] for j in idx_out]) for x in series]
        best = max(range(n_var), key=lambda i: sr_in[i])
        picks[(names or [str(i) for i in range(n_var)])[best]] += 1
        rank = sum(1 for v in sr_out if v < sr_out[best]) + 1  # 1 … n_var
        w = rank / (n_var + 1)
        logits.append(math.log(w / (1 - w)))
    p = sum(1 for x in logits if x <= 0) / len(logits)
    return {"pbo": round(p, 3), "splits": len(logits), "blocks": s, "variants": n_var,
            "mean_logit": round(sum(logits) / len(logits), 3), "in_sample_picks": dict(picks)}  # fmt: skip
