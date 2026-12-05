"""Trade opportunities for the chart's Buy / Sell tags (owner 2026-12-06).

A tag is shown only where the system would really have entered — every code gate the live trading loop
applies before the AI Execution agent can enter passes at that moment:

1. a registry strategy fired (its eligibility gates, data-quality gates and conflict resolution passed —
   ``LiveView._evaluate``);
2. a complete trade plan exists (``agents.plans.trade_plans``): a liquid trade-expiry strike in the strategy's
   delta band, spread ≤ opt.SPREAD_HARD_MAX, reward/risk ≥ risk.MIN_RR, price not already beyond the
   invalidation, and no key support / resistance against the trade before its minimum target;
3. the option quote it is priced from is ≤ ``QUOTE_MAX_AGE_SEC`` old (the risk code's live-quote rule);
4. inside the entry window: not in the first exe.OPEN_BLACKOUT_MIN or the last risk.CLOSE_BLACKOUT_MIN, before
   exe.HARD_FLAT_TIME;
5. flat: one position at a time, like the trading loop — a signal while a simulated trade is open is not a
   new opportunity; at most ``MAX_PER_DAY`` (the agents' max_trades_day);
6. fresh: the strategy's trigger is ≤ ``FRESH_SEC`` old (not a signal minutes old, re-priced);
7. not a repeat: the same strategy and side ≥ ``COOLDOWN_MIN`` after its last opportunity (2026-12-04 replay:
   the same setup re-fired seconds after each exit — churn, not new opportunities);
8. confirmed: another strategy agrees on the side, or the signal stands at a key level of the right role
   (a support within ``AT_LEVEL_PTS`` of the signal price for a CE, a resistance for a PE) — a reversal at a
   level institutions defend, not in the middle of nowhere.

Then each opportunity is followed forward on the same option's bid, the way the risk code manages a position:
TARGET (bid ≥ target premium), STOP (bid ≤ stop premium), INVALIDATED (futures through the invalidation),
TIME_STOP (time stop reached without the minimum-target premium), HARD_FLAT (15:29). Outcomes are never used
to choose which opportunities are shown — the record is honest, wins and losses alike. P&L per lot is before
costs. The AI Execution agent still makes the final call live; its actual PAPER fills are added as TAKEN by the
gateway (``agents_journal.jsonl``).
"""

from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from engine.plumbing.clock import IST
from engine.plumbing.paths import state_dir

__all__ = ["OpportunityTracker", "read_signals", "signals_path", "trade_tags", "write_signals"]

QUOTE_MAX_AGE_SEC = 10.0
MAX_PER_DAY = 6
FRESH_SEC = 30.0
COOLDOWN_MIN = 15.0
AT_LEVEL_PTS = 8.0


def signals_path(day: str) -> Path:
    p = state_dir() / "signals"
    p.mkdir(parents=True, exist_ok=True)
    return p / f"{day}.json"


def write_signals(day: str, items: list[dict[str, Any]], source: str = "LIVE_SIM") -> None:
    """``source``: REPLAY (a replay of a recorded day through the system — its simulated trades are the chart's
    trade tags for that day) or LIVE_SIM (the live view's own simulation alongside real trading — kept for
    analysis, never drawn: live days show only the trades actually entered and exited)."""
    p = signals_path(day)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps([{**o, "source": source} for o in items], default=str))
    os.chmod(tmp, 0o644)
    os.replace(tmp, p)


def read_signals(day: str) -> list[dict[str, Any]]:
    """Everything recorded for the day: simulated opportunities (REPLAY or LIVE_SIM) + actual trades (TAKEN).
    Files written before sources were recorded came from replays."""
    try:
        items = [{"source": "REPLAY", **o} for o in json.loads(signals_path(day).read_text())]
    except (OSError, ValueError):
        items = []
    return items + taken_trades(day)


def trade_tags(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the chart tags (owner 2026-12-06 02:27): only trades entered (and exited). A day replayed through
    the system shows the replay's trades; every other day shows the trades actually taken (PAPER or LIVE).
    Signals that never became trades are never drawn."""
    replay = [o for o in items if o.get("kind") == "SIGNAL" and o.get("source") == "REPLAY"]
    if replay:
        return replay
    return [o for o in items if o.get("kind") == "TAKEN"]


def taken_trades(day: str) -> list[dict[str, Any]]:
    """The AI Execution agent's PAPER fills that day (TAKEN tags)."""
    p = state_dir() / "agents" / "agents_journal.jsonl"
    out: list[dict[str, Any]] = []
    try:
        lines = p.read_text().splitlines()
    except OSError:
        return out
    open_: dict[str, Any] | None = None
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if not str(r.get("ts", "")).startswith(day):
            continue
        if r.get("event") == "FILL_BUY":
            open_ = {"kind": "TAKEN", "ts": r["ts"], "side": r.get("side"), "strike": r.get("strike"),
                     "symbol": r.get("symbol"), "entry_premium": r.get("entry"), "stop_premium": r.get("stop"),
                     "target_premium": r.get("target"), "strategy": r.get("strategy"), "lots": r.get("lots"),
                     "reason": r.get("thesis") or "", "status": "OPEN", "mode": r.get("mode") or "PAPER"}  # fmt: skip
            out.append(open_)
        elif r.get("event") == "FILL_SELL" and open_ is not None:
            open_.update(status=r.get("reason"), exit_ts=r.get("closed") or r.get("ts"), exit_premium=r.get("exit"),
                         pnl=r.get("pnl"))  # fmt: skip
            open_ = None
    return out


def _confirmation(p: Mapping[str, Any], view: Mapping[str, Any]) -> str | None:
    """Why the signal is more than one strategy's opinion, or None."""
    others = [a for a in p.get("agreeing") or [] if a != p["strategy"]]
    if others:
        return "also firing: " + ", ".join(others)
    role = "SUPPORT" if p["side"] == "CE" else "RESISTANCE"
    px = float(p.get("nifty_fut") or p["signal_price"])  # where price is now, not the signal's own level
    for lv in view.get("key_levels") or []:
        if lv.get("role") == role and float(lv["low"]) - AT_LEVEL_PTS <= px <= float(lv["high"]) + AT_LEVEL_PTS:
            src = " + ".join(list(lv.get("sources") or [])[:3])
            return f"at key {role.lower()} {float(lv['price']):.0f} ({src})"
    return None


def _t(x: Any) -> dt.time:
    return dt.time.fromisoformat(str(x))


class OpportunityTracker:
    """Qualifies fired strategy signals into opportunities and follows each to its outcome."""

    def __init__(self, cfg: Any, reg: Any, day: dt.date, t_open: dt.time, t_close: dt.time, lot: int) -> None:  # noqa: PLR0917
        self.cfg, self.reg, self.day, self.lot = cfg, reg, day, lot
        e, r = cfg.exe, cfg.risk
        self.win_open = dt.datetime.combine(day, t_open, IST) + dt.timedelta(minutes=int(e.OPEN_BLACKOUT_MIN))
        self.win_close = min(dt.datetime.combine(day, t_close, IST) - dt.timedelta(minutes=int(r.CLOSE_BLACKOUT_MIN)),
                             dt.datetime.combine(day, _t(e.HARD_FLAT_TIME), IST))  # fmt: skip
        self.hard_flat = dt.datetime.combine(day, _t(e.HARD_FLAT_TIME), IST)
        self.items: list[dict[str, Any]] = []
        self.seen: set[tuple[str, str]] = set()  # (strategy, signal ts) already considered
        self.rejected: dict[str, int] = {}  # why fired signals were not opportunities (counts)

    def _reject(self, why: str) -> None:
        self.rejected[why] = self.rejected.get(why, 0) + 1

    @property
    def open_item(self) -> dict[str, Any] | None:
        return next((o for o in self.items if o["status"] == "OPEN"), None)

    def on_signals(
        self, now: dt.datetime, view: Mapping[str, Any], quote_age: Callable[[str | None], float | None]
    ) -> None:
        """``view``: what ``trade_plans`` reads (orderbook last price, options rows, quotes, the new candidates);
        ``quote_age(symbol)``: seconds since the price used for that leg."""
        from agents.plans import trade_plans  # noqa: PLC0415  (agents builds on engine, not the reverse)

        for p in trade_plans(view, self.reg, self.cfg, now):
            key = (str(p["strategy"]), str(p["signal_ts"]))
            if key in self.seen:
                continue
            self.seen.add(key)
            if p.get("blocked"):
                self._reject(str(p["blocked"]))
                continue
            if not self.win_open <= now < self.win_close:
                self._reject("OUTSIDE_ENTRY_WINDOW")
                continue
            age = quote_age(p.get("symbol"))
            if age is None or age > QUOTE_MAX_AGE_SEC:
                self._reject("QUOTE_STALE")
                continue
            if self.open_item is not None:
                self._reject("POSITION_OPEN")
                continue
            if float(p.get("age_sec") or 0) > FRESH_SEC:
                self._reject("TRIGGER_NOT_FRESH")
                continue
            last = next((o for o in reversed(self.items)
                         if o["strategy"] == p["strategy"] and o["side"] == p["side"]), None)  # fmt: skip
            if (
                last is not None
                and (now - dt.datetime.fromisoformat(str(last["ts"]))).total_seconds() < 60 * COOLDOWN_MIN
            ):
                self._reject("COOLDOWN_SAME_SETUP")
                continue
            confirm = _confirmation(p, view)
            if confirm is None:
                self._reject("UNCONFIRMED")
                continue
            if len(self.items) >= MAX_PER_DAY:
                self._reject("MAX_TRADES_DAY")
                continue
            why = [str(w) for w in p.get("why") or []]
            self.items.append({
                "kind": "SIGNAL", "ts": now.isoformat(timespec="seconds"), "signal_ts": p["signal_ts"],
                "dir": "BUY" if p["side"] == "CE" else "SELL", "side": p["side"], "strategy": p["strategy"],
                "name": p.get("name"), "strike": p["strike"], "symbol": p.get("symbol"), "delta": p.get("delta"),
                "fut": p["nifty_fut"], "signal_price": p["signal_price"], "level_price": p.get("level_price"),
                "invalidation": p["invalidation"], "thesis_target": p.get("thesis_target"),
                "entry_premium": p["entry_premium"], "stop_premium": p["stop_premium"],
                "target_premium": p["target_premium"], "paid_premium": p["paid_premium"],
                "reward_risk": p["reward_risk"], "spread_pct": p["spread_pct"], "time_stop_min": p["time_stop_min"],
                "points_to_target": p["points_to_target"], "points_to_invalidation": p["points_to_invalidation"],
                "agreeing": [a for a in p.get("agreeing") or [] if a != p["strategy"]], "why": why[:4],
                "exit_rule": p.get("exit_rule"), "lot": self.lot, "status": "OPEN", "mfe": 0.0, "mae": 0.0,
                "room_pts": p.get("room_pts"), "next_level": p.get("next_level"),
                "min_target_pts": p.get("min_target_pts"), "confirmation": confirm,
            })  # fmt: skip

    def update(self, now: dt.datetime, fut: float | None, bid_of: Callable[[str | None], float | None]) -> None:
        """Follow the open opportunity on its option's bid (risk-code exits, in the risk code's order)."""
        o = self.open_item
        if o is None:
            return
        bid = bid_of(o.get("symbol"))
        if bid is None:
            return
        entry = float(o["entry_premium"])
        o["mfe"] = round(max(float(o["mfe"]), bid - entry), 2)
        o["mae"] = round(min(float(o["mae"]), bid - entry), 2)
        held = (now - dt.datetime.fromisoformat(str(o["ts"]))).total_seconds() / 60
        up = 1.0 if o["side"] == "CE" else -1.0
        why = None
        if now >= self.hard_flat:
            why = "HARD_FLAT"
        elif bid <= float(o["stop_premium"]):
            why = "STOP"
        elif bid >= float(o["target_premium"]):
            why = "TARGET"
        elif fut is not None and (fut - float(o["invalidation"])) * up <= 0:
            why = "INVALIDATED"
        elif o.get("time_stop_min") and held >= float(o["time_stop_min"]) and bid < float(o["paid_premium"]):
            why = "TIME_STOP"
        if why is not None:
            o.update(status=why, exit_ts=now.isoformat(timespec="seconds"), exit_premium=round(bid, 2),
                     held_min=round(held, 1), pnl_per_lot=round((bid - entry) * self.lot, 2))  # fmt: skip
        else:
            o["mark"] = round(bid, 2)
            o["pnl_per_lot"] = round((bid - entry) * self.lot, 2)

    def summary(self) -> dict[str, Any]:
        done = [o for o in self.items if o["status"] != "OPEN"]
        wins = [o for o in done if float(o.get("pnl_per_lot") or 0) > 0]
        return {"opportunities": len(self.items), "closed": len(done), "wins": len(wins),
                "pnl_per_lot": round(sum(float(o.get("pnl_per_lot") or 0) for o in done), 2),
                "not_qualified": dict(self.rejected)}  # fmt: skip
