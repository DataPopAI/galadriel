"""Memory retrieval for the orchestrator (owner brief 2026-12-12 §5.5): context, never a directional vote.

Two levels:
* pre-session (``MemoryStore.preload``, once a day and every ``REFRESH_SEC``): the permanent trading rules
  (from the configuration — no limit is invented here), the weekend review's lessons, each strategy's recorded
  outcomes over the last ``LOOKBACK_DAYS`` sessions (SIM, replay and PAPER trades in ``signals/<day>.json``),
  and the rows of ``galadriel.trading_rules`` / ``galadriel.trading_memory`` when the database answers;
* on demand (``context_for``): the items relevant to the setups now on the table, ranked HIGH (same strategy),
  MEDIUM (same side / archetype) and LOW (general), plus today's trades and decisions.

Every item carries its source, date and relevance. Historical memory informs the agents; it never overrides
live evidence (the prompts say so, and memory has no weight in the decision engine).
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from engine.mem.lessons import weekend_lessons
from engine.plumbing.opportunities import read_signals

__all__ = ["MemoryStore", "permanent_rules", "regime6"]

log = logging.getLogger("galadriel.agents.memory")

_REGIME6 = {"IMBALANCE_UP": "STRONG_BULL", "IMBALANCE_DOWN": "STRONG_BEAR", "BALANCE": "RANGE"}


def regime6(item: Mapping[str, Any]) -> str:
    """A closed trade's regime in the six-regime scheme (agents/regime.py): its own label when recorded, else the
    auction-state regime it was taken in (IMBALANCE_UP / DOWN → STRONG_BULL / BEAR, BALANCE → RANGE, else
    TRANSITION)."""
    if item.get("regime6"):
        return str(item["regime6"])
    return _REGIME6.get(str(item.get("regime") or ""), "TRANSITION")


LOOKBACK_DAYS = 20
REFRESH_SEC = 1800.0
MAX_ITEMS = 14


def permanent_rules(cfg: Any, max_trades_day: int) -> list[dict[str, Any]]:
    """The rules every agent must respect, as configured (risk.*, exe.*)."""
    r, e = cfg.risk, cfg.exe
    rules = [
        "Long options only (BUY CE / BUY PE), PAPER mode; "
        + (f"at most {max_trades_day} trades a day" if max_trades_day > 0 else "no limit on trades a day"),
        f"Stop trading for the day once the day's loss reaches {100 * float(r.DAILY_LOSS_PCT):.0f} % of capital",
        f"Reward/risk on premium at least {float(r.MIN_RR):g}",
        f"No entry in the first {int(e.OPEN_BLACKOUT_MIN)} minutes; last new entry {e.LAST_ENTRY_TIME}; "
        f"flat by {e.HARD_FLAT_TIME}",
        "Stops are on the index and only tighten; breakeven at +1R; half at T1, trail the rest",
        "An agent changing its opinion never closes a position; only the approved plan's exits do",
        "Reversals only at a major anchor (previous-day / week profile and extremes, IB, untouched extremes, OI walls)",
    ]
    return [{"text": t, "source": "configuration", "date": None, "relevance": "RULE"} for t in rules]


class MemoryStore:
    def __init__(self, cfg: Any, max_trades_day: int, dsn: str | None = None) -> None:
        self.cfg, self.max_trades_day = cfg, max_trades_day
        self.dsn = dsn if dsn is not None else os.environ.get("ENGINE_DSN")
        self.loaded_at: float | None = None
        self.day: dt.date | None = None
        self.rules: list[dict[str, Any]] = []
        self.items: list[dict[str, Any]] = []
        self.by_strategy: dict[str, dict[str, Any]] = {}
        self.db_ok: bool | None = None
        # for the strategy ranking engine (agents/selection.py; owner 2026-12-12 16:56: "The Memory Agent should
        # continuously provide relevant historical strategy performance, previous mistakes and market-regime outcomes
        # to the ranking engine. It should not independently select or veto strategies.")
        self.perf: dict[str, dict[str, Any]] = {}

    # -- pre-session ---------------------------------------------------------------------------------
    def preload(self, today: dt.date, force: bool = False) -> None:
        if not force and self.day == today and self.loaded_at and time.monotonic() - self.loaded_at < REFRESH_SEC:
            return
        self.day, self.loaded_at = today, time.monotonic()
        self.rules = permanent_rules(self.cfg, self.max_trades_day)
        items: list[dict[str, Any]] = []
        les = weekend_lessons()
        for x in (les or {}).get("lessons") or []:
            text = x if isinstance(x, str) else (x.get("text") or x.get("lesson") or str(x))
            items.append(
                {
                    "text": " ".join(str(text).split())[:220],
                    "source": "weekend review",
                    "date": (les or {}).get("date"),
                    "relevance": "LOW",
                    "strategy": x.get("strategy") if isinstance(x, Mapping) else None,
                }
            )
        self.by_strategy = self._strategy_record(today)
        for sid, st in self.by_strategy.items():
            items.append(
                {
                    "text": f"{sid}: {st['n']} trades in {LOOKBACK_DAYS} sessions, {st['wins']} won, "
                    f"net ₹{st['net']:,.0f}; exits {st['exits']}",
                    "source": "signals (SIM / replay / PAPER outcomes)",
                    "date": st["last"],
                    "relevance": "LOW",
                    "strategy": sid,
                }
            )
        items.extend(self._db_rows())
        self.items = items
        self.perf = self._performance(today)

    def _performance(self, today: dt.date) -> dict[str, dict[str, Any]]:
        """Strategy × regime × volatility statistics from every closed trade before today (agents/perf.py)."""
        try:
            from agents.perf import strategy_stats  # noqa: PLC0415
            from engine.strat.learned import training_items  # noqa: PLC0415

            return strategy_stats([{**it, "regime6": regime6(it)} for it in training_items()], today)
        except Exception:  # memory is best-effort: performance is then MISSING in the ranking, never invented
            log.exception("memory: strategy performance not computed")
            return {}

    def strategy_evidence(self, sids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """What memory knows per strategy, for the ranking engine: its recorded outcomes, performance cells by
        regime (n ≥ 1 shown; only n ≥ 20 is ever scored) and the lessons / mistakes written about it. Evidence
        only — memory never selects or vetoes."""
        out: dict[str, dict[str, Any]] = {}
        for sid in sids:
            cells = {k.split("|")[1]: {kk: v.get(kk) for kk in ("n", "win_rate", "expectancy_r", "status")}
                     for k, v in self.perf.items() if k.startswith(f"{sid}|") and k.endswith("|*")}  # fmt: skip
            notes = [x["text"] for x in self.items if x.get("strategy") == sid
                     and not str(x.get("source", "")).startswith("signals")][:3]  # fmt: skip
            rec = self.by_strategy.get(sid)
            if cells or notes or rec:
                out[sid] = {"record": rec, "by_regime": cells, "lessons": notes}
        return out

    def _strategy_record(self, today: dt.date) -> dict[str, dict[str, Any]]:
        rec: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"n": 0, "wins": 0, "net": 0.0, "exits": defaultdict(int), "last": None}
        )
        for k in range(1, LOOKBACK_DAYS * 2):
            d = today - dt.timedelta(days=k)
            if d.weekday() >= 5:
                continue
            for o in read_signals(d.isoformat()):
                sid = o.get("strategy")
                if not sid or o.get("status") in (None, "OPEN"):
                    continue
                st = rec[str(sid)]
                st["n"] += 1
                raw = o.get("pnl_net") if o.get("pnl_net") is not None else o.get("pnl")
                net = float(raw or 0)
                st["net"] += net
                st["wins"] += net > 0
                st["exits"][str(o.get("status"))] += 1
                st["last"] = st["last"] or d.isoformat()
        return {k: {**v, "exits": dict(v["exits"])} for k, v in rec.items()}

    def _db_rows(self) -> list[dict[str, Any]]:
        if not self.dsn:
            self.db_ok = None
            return []
        try:
            import psycopg  # noqa: PLC0415

            with psycopg.connect(self.dsn, autocommit=True, connect_timeout=3) as conn:
                mem = conn.execute(
                    "SELECT text, source, created_at::date, strategy_id, relevance FROM galadriel.trading_memory "
                    "WHERE active ORDER BY created_at DESC LIMIT 40"
                ).fetchall()
                rules = conn.execute(
                    "SELECT rule FROM galadriel.trading_rules WHERE active ORDER BY rule_id"
                ).fetchall()
        except Exception as exc:  # memory is best-effort: a database outage never stops the trading loop
            log.warning("memory: database not readable (%r); local memory only", exc)
            self.db_ok = False
            return []
        self.db_ok = True
        for (r,) in rules:
            if not any(x["text"] == r for x in self.rules):
                self.rules.append({"text": str(r), "source": "trading_rules", "date": None, "relevance": "RULE"})
        return [
            {
                "text": str(t),
                "source": f"trading_memory ({s})",
                "date": None if d is None else d.isoformat(),
                "relevance": str(rv or "LOW"),
                "strategy": sid,
            }
            for t, s, d, sid, rv in mem
        ]

    # -- on demand -----------------------------------------------------------------------------------
    def context_for(
        self, plans: Sequence[Mapping[str, Any]], today_state: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        sids = {str(p.get("strategy")) for p in plans}
        sides = {str(p.get("side")) for p in plans}
        ranked = []
        for it in self.items:
            rel = it.get("relevance") or "LOW"
            if it.get("strategy") in sids:
                rel = "HIGH"
            elif any(s in str(it.get("text")) for s in sides) and rel == "LOW":
                rel = "MEDIUM"
            ranked.append({**it, "relevance": rel})
        order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
        ranked.sort(key=lambda x: order.get(str(x["relevance"]), 3))
        rec = {s: self.by_strategy[s] for s in sids if s in self.by_strategy}
        return {
            "rules": self.rules,
            "relevant": [{k: v for k, v in x.items() if v is not None} for x in ranked[:MAX_ITEMS]],
            "strategy_record": rec,
            "today": dict(today_state or {}),
            "loaded": self.loaded_at is not None,
            "database": self.db_ok,
            "note": "context only: live evidence outranks memory",
        }
