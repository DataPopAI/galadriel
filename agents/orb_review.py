"""ORB paper / live statistics (owner 2026-12-14 02:01: "Keep and use the ORB strategy in trading system as its winning
rate is 48.9 %" — the 60 % win-rate removal rule of 01:13 is withdrawn).

Every session start the closed PAPER / LIVE trades of ``orb_15m_confirmed`` (the journal's TAKEN trades, all days) are
counted: n, wins (net P&L > 0), win rate with its Wilson 95 % interval, net P&L, profit factor, average win / loss,
expectancy, every trade listed — shown on the dashboard and in the learning report, compared with the history test
(48.9 % of 237 trades, PF 1.30). Nothing is removed automatically. File: `<state>/agents/orb_review.json`.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from engine.opt.gamma_regime import wilson

__all__ = ["HISTORY_TEST", "evaluate", "orb_stats"]

HISTORY_TEST = {"trades": 237, "win_rate": 0.489, "profit_factor": 1.30, "avg_r": 0.158}  # tools/router_backtest.py F2


def orb_stats(trades: Iterable[dict[str, Any]], strategy: str) -> dict[str, Any]:
    closed = [t for t in trades if t.get("strategy") == strategy and t.get("status") not in (None, "OPEN")
              and t.get("pnl") is not None]  # fmt: skip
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
            "list": [{"day": str(t.get("ts"))[:10], "mode": t.get("mode"), "side": t.get("side"),
                      "strike": t.get("strike"), "entry": t.get("entry_premium"), "exit": t.get("exit_premium"),
                      "status": t.get("status"), "pnl": t.get("pnl")} for t in closed]}  # fmt: skip


def evaluate(path: Path, today: dt.date, strategy: str, trades: Iterable[dict[str, Any]]) -> dict[str, Any]:
    out = {"verdict": "KEEP", "stats": orb_stats(trades, strategy), "history_test": HISTORY_TEST,
           "checked": today.isoformat()}  # fmt: skip
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1, default=str))
    return out
