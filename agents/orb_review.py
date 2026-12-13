"""ORB win-rate rule (owner 2026-12-14 01:13): "While paper trading If ORB strategy gives less than 60% win rate then
remove the ORB strategy from trading system. Provide win rate details before removing the strategy."

Every session start the closed PAPER trades of ``orb_15m_confirmed`` (the journal's TAKEN trades, all days) are
counted: n, wins (net P&L > 0), win rate with its Wilson 95 % interval, net P&L, profit factor, average win / loss,
expectancy. The rule is judged once ``MIN_TRADES`` trades have closed (a win rate of 1–9 trades is noise: one trade
moves it 10–100 points). Win rate < 60 % → verdict REMOVE: the details are sent at once (Telegram / dashboard) and the
strategy stops trading from the NEXT session (``effective_from``), so the owner always sees the numbers before it is
removed. The verdict file is `<state>/agents/orb_review.json`; deleting it (owner) restores the ORB.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from engine.opt.gamma_regime import wilson

__all__ = ["MIN_TRADES", "WIN_RATE_MIN", "evaluate", "orb_stats"]

WIN_RATE_MIN = 0.60  # owner 2026-12-14
MIN_TRADES = 10


def orb_stats(trades: Iterable[dict[str, Any]], strategy: str) -> dict[str, Any]:
    closed = [t for t in trades if t.get("strategy") == strategy and t.get("status") not in (None, "OPEN")
              and t.get("pnl") is not None and str(t.get("mode") or "PAPER") == "PAPER"]  # fmt: skip
    pnl = [float(t["pnl"]) for t in closed]
    wins, losses = [x for x in pnl if x > 0], [x for x in pnl if x <= 0]
    n = len(pnl)
    lo, hi = wilson(len(wins), n)
    gl = -sum(losses)
    return {"strategy": strategy, "trades": n, "wins": len(wins), "losses": len(losses),
            "win_rate": None if n == 0 else round(len(wins) / n, 4), "win_rate_ci95": [round(lo, 3), round(hi, 3)],
            "net_pnl": round(sum(pnl), 2), "profit_factor": None if gl <= 0 else round(sum(wins) / gl, 3),
            "avg_win": None if not wins else round(sum(wins) / len(wins), 2),
            "avg_loss": None if not losses else round(sum(losses) / len(losses), 2),
            "expectancy": None if n == 0 else round(sum(pnl) / n, 2),
            "list": [{"day": str(t.get("ts"))[:10], "side": t.get("side"), "strike": t.get("strike"),
                      "entry": t.get("entry_premium"), "exit": t.get("exit_premium"), "status": t.get("status"),
                      "pnl": t.get("pnl")} for t in closed]}  # fmt: skip


def evaluate(path: Path, today: dt.date, strategy: str, trades: Iterable[dict[str, Any]],
             alert: Callable[[str], None] | None = None) -> dict[str, Any]:  # fmt: skip
    """Recompute the stats, apply the rule, persist; returns the verdict (KEEP / COLLECTING / REMOVE / REMOVED)."""
    prev: dict[str, Any] = {}
    if path.exists():
        try:
            prev = json.loads(path.read_text())
        except (OSError, ValueError):
            prev = {}
    st = orb_stats(trades, strategy)
    if prev.get("verdict") in ("REMOVE", "REMOVED"):
        eff = dt.date.fromisoformat(str(prev["effective_from"]))
        out = {**prev, "verdict": "REMOVED" if today >= eff else "REMOVE", "stats_now": st}
    elif st["trades"] < MIN_TRADES:
        out = {"verdict": "COLLECTING", "stats": st, "rule": f"win rate ≥ {WIN_RATE_MIN:.0%} after ≥ {MIN_TRADES}"}
    elif (st["win_rate"] or 0.0) < WIN_RATE_MIN:
        nxt = today + dt.timedelta(days=1)
        while nxt.weekday() >= 5:
            nxt += dt.timedelta(days=1)
        rule = f"win rate {st['win_rate']:.1%} < {WIN_RATE_MIN:.0%} over {st['trades']} paper trades"
        out = {"verdict": "REMOVE", "stats": st, "decided": today.isoformat(), "effective_from": nxt.isoformat(),
               "rule": rule}  # fmt: skip
        if alert is not None:
            ci = st["win_rate_ci95"]
            alert(
                f"ORB win-rate rule: {st['wins']}/{st['trades']} paper trades won = {st['win_rate']:.1%} "
                f"(95 % CI {ci[0]:.0%}–{ci[1]:.0%}) < 60 %. Net ₹{st['net_pnl']:,.0f}, PF {st['profit_factor']}, "
                f"avg win ₹{st['avg_win']}, avg loss ₹{st['avg_loss']}, expectancy ₹{st['expectancy']}/trade. "
                f"ORB is removed from {out['effective_from']} (delete orb_review.json to keep it)."
            )
    else:
        out = {"verdict": "KEEP", "stats": st, "rule": f"win rate ≥ {WIN_RATE_MIN:.0%} after ≥ {MIN_TRADES}"}
    out["checked"] = today.isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1, default=str))
    return out
