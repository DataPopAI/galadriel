"""Step 4: risk code. Checks every agent decision against the owner's limits, sizes it with the AFFORD
policy (``engine.risk.sizing.size_afford``), fills it on PAPER and places the stop at once; then, every second,
enforces the stop, the target, the hard-flat time and the daily loss limit — no model involved.

PAPER only: a buy fills at the live ask, a sell at the live bid (the conservative side of the spread).
State (capital, period P&L, the open position, today's trades) persists in ``paper_book.json``; every fill
and every decision is appended to ``agents_journal.jsonl``.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agents.facts import leg_quote
from agents.settings import Settings
from engine.exe.session import last_entry_time
from engine.opt.economics import CostSchedule, round_trip_cost
from engine.risk.regime import apply_size_mult
from engine.risk.sizing import Multipliers, Room, size_afford
from engine.strat.runner_exit import RUNNER_STRATEGIES, runner_step

__all__ = ["PaperBook", "Quote", "RiskGuard", "Verdict", "quote_for"]


@dataclass(frozen=True)
class Quote:
    symbol: str
    strike: float
    side: str
    bid: float | None
    ask: float | None
    ltp: float | None
    age_sec: float | None
    delta: float | None = None
    ask_qty5: int | None = None  # units resting in the option's top 5 ask levels (Prime TBT depth); None = no book
    source: str = "quote"  # "depth" (the option's own TBT book) | "quote" (data socket) | "chain"


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str
    lots: int = 0
    entry: float | None = None
    stop: float | None = None
    target: float | None = None
    detail: Mapping[str, Any] | None = None


def _t(x: str) -> dt.time:
    return dt.time.fromisoformat(str(x))


def quote_for(view: Mapping[str, Any], side: str, strike: float, now: dt.datetime) -> Quote | None:
    """The trade-expiry leg ``strike``/``side`` at its freshest price (agents.facts.leg_quote: the option's own
    book, the data socket or the chain, whichever is newest) with that price's true age — a stale one is
    returned with its age so check_entry refuses it (STALE_QUOTE), never priced from it."""
    opt = view.get("options") or {}
    for r in opt.get("rows") or []:
        if r.get("type") != side or r.get("strike") is None or abs(float(r["strike"]) - strike) > 1e-6:
            continue
        lq = leg_quote(view, r, now)
        delta = None if r.get("delta") is None else float(r["delta"])
        book = lq["book"]
        return Quote(str(r.get("symbol") or ""), float(r["strike"]), side, lq["bid"], lq["ask"], lq["ltp"],
                     lq["age_sec"], delta, None if book is None else int(book.get("ask_qty5") or 0),
                     str(lq["src"] or "none"))  # fmt: skip
    return None


class PaperBook:
    def __init__(self, path: Path, journal: Path, capital: float):
        self.path, self.journal = path, journal
        self.mode = "PAPER"  # set by the Supervisor from the broker that fills (PAPER | LIVE)
        self.time_stop = False  # owner 2026-12-14 14:23: no strategy time stop (Settings.time_stop)
        self.st: dict[str, Any] = {"capital": capital, "peak": capital, "day": "", "week": "", "month": "",
                                   "pnl_day": 0.0, "pnl_week": 0.0, "pnl_month": 0.0, "open_day": capital,
                                   "open_week": capital, "open_month": capital, "position": None,
                                   "trades_today": []}  # fmt: skip
        with contextlib.suppress(OSError, ValueError):
            self.st.update(json.loads(path.read_text()))

    def roll(self, now: dt.datetime) -> None:
        d, w, m = now.date().isoformat(), f"{now.isocalendar()[0]}-W{now.isocalendar()[1]:02d}", now.strftime("%Y-%m")
        cap = float(self.st["capital"])
        if self.st["month"] != m:
            self.st.update(month=m, pnl_month=0.0, open_month=cap)
        if self.st["week"] != w:
            self.st.update(week=w, pnl_week=0.0, open_week=cap)
        if self.st["day"] != d:
            self.st.update(day=d, pnl_day=0.0, open_day=cap, trades_today=[], entries_today=0)

    @property
    def position(self) -> dict[str, Any] | None:
        return self.st.get("position")

    def entries_today(self) -> int:
        """Trades ENTERED today (owner 2026-12-12: at most 6 a day): a partial exit is not another trade."""
        legacy = len([t for t in self.st["trades_today"] if not t.get("partial")]) + (self.position is not None)
        return max(int(self.st.get("entries_today") or 0), legacy)

    def open_position(self, pos: dict[str, Any]) -> dict[str, Any]:
        """The supervisor's entry (agents/supervisor.py): the broker-confirmed fill becomes the position."""
        prev = self.entries_today()
        self.st["position"] = pos
        self.st["entries_today"] = prev + 1
        self.log({"ts": pos["opened"], "event": "FILL_BUY", "mode": self.mode, **pos})
        self.save()
        return pos

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.st, default=str))
        os.replace(tmp, self.path)

    def log(self, row: Mapping[str, Any]) -> None:
        with self.journal.open("a") as f:
            f.write(json.dumps(row, default=str) + "\n")

    def open(  # noqa: PLR0917
        self, now: dt.datetime, q: Quote, v: Verdict, decision: Mapping[str, Any], lot: int,
        plan: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        assert v.entry is not None
        assert v.stop is not None
        assert v.target is not None
        pos = {"symbol": q.symbol, "side": q.side, "strike": q.strike, "lots": v.lots, "units": v.lots * lot,
               "entry": v.entry, "stop": v.stop, "target": v.target, "opened": now.isoformat(timespec="seconds"),
               "thesis": decision.get("thesis"), "invalidation": None,
               "agent_invalidation": decision.get("underlying_invalidation"),
               "confidence": decision.get("confidence"), "desks": decision.get("desks_agreeing"),
               "mark": v.entry, "unrealized": 0.0}  # fmt: skip
        if plan is not None:
            # the strategy's own exits travel with the position (code enforces time stop and invalidation)
            # code enforces the plan's invalidation; the agent's own (underlying_invalidation) is kept as
            # context and acted on by the agent with EXIT
            pos.update({"strategy": plan.get("strategy"),
                        "time_stop_min": plan.get("time_stop_min") if self.time_stop else None,
                        "paid_premium": plan.get("paid_premium"), "invalidation": plan.get("invalidation"),
                        "agent_invalidation": decision.get("underlying_invalidation"),
                        "exit_rule": plan.get("exit_rule"), "thesis_target": plan.get("thesis_target"),
                        "level_price": plan.get("level_price"), "entry_fut": plan.get("nifty_fut")})  # fmt: skip
        self.st["position"] = pos
        self.log({"ts": pos["opened"], "event": "FILL_BUY", "mode": self.mode, **pos})
        self.save()
        return pos

    def scale_out(  # noqa: PLR0917
        self, now: dt.datetime, price: float, lots: int, unit: int, cost: float, reason: str = "FIRST_TARGET"
    ) -> dict[str, Any]:
        """Sell ``lots`` of the open position (trap-reversal first target); the rest stays open as the runner."""
        pos = self.st["position"]
        assert pos is not None
        units = lots * unit
        gross = (price - float(pos["entry"])) * units
        pnl = gross - cost
        for k in ("pnl_day", "pnl_week", "pnl_month"):
            self.st[k] = float(self.st[k]) + pnl
        self.st["capital"] = float(self.st["capital"]) + pnl
        self.st["peak"] = max(float(self.st["peak"]), float(self.st["capital"]))
        part = {"side": pos["side"], "strike": pos["strike"], "lots": lots, "entry": pos["entry"], "exit": price,
                "pnl": round(pnl, 2), "costs": round(cost, 2), "reason": reason, "opened": pos["opened"],
                "closed": now.isoformat(timespec="seconds"), "partial": True}  # fmt: skip
        pos["lots"], pos["units"] = int(pos["lots"]) - lots, int(pos["units"]) - units
        self.st["trades_today"] = [*self.st["trades_today"], part]
        self.log({"ts": part["closed"], "event": "FILL_SELL_PART", "mode": self.mode, "symbol": pos["symbol"], **part})
        self.save()
        return part

    def close(self, now: dt.datetime, price: float, reason: str, cost: float) -> dict[str, Any]:
        pos = self.st["position"]
        assert pos is not None
        gross = (price - float(pos["entry"])) * int(pos["units"])
        pnl = gross - cost
        for k in ("pnl_day", "pnl_week", "pnl_month"):
            self.st[k] = float(self.st[k]) + pnl
        self.st["capital"] = float(self.st["capital"]) + pnl
        self.st["peak"] = max(float(self.st["peak"]), float(self.st["capital"]))
        held = (now - dt.datetime.fromisoformat(str(pos["opened"]))).total_seconds() / 60
        trade = {"side": pos["side"], "strike": pos["strike"], "lots": pos["lots"], "entry": pos["entry"],
                 "exit": price, "pnl": round(pnl, 2), "costs": round(cost, 2), "reason": reason,
                 "opened": pos["opened"], "closed": now.isoformat(timespec="seconds"), "held_min": round(held, 1),
                 "thesis": pos.get("thesis")}  # fmt: skip
        self.st["trades_today"] = [*self.st["trades_today"], trade]
        self.st["position"] = None
        self.log({"ts": trade["closed"], "event": "FILL_SELL", "mode": self.mode, "symbol": pos["symbol"], **trade})
        self.save()
        return trade


class RiskGuard:
    def __init__(self, cfg: Any, s: Settings, lot: int):
        self.cfg, self.s, self.lot = cfg, s, lot
        o = cfg.opt
        self.cost = CostSchedule(*(float(getattr(o, k)) for k in (
            "COST_BROKERAGE_PER_ORDER", "COST_STT_SELL_FRAC", "COST_EXCH_TXN_FRAC", "COST_CLEARING_FRAC",
            "COST_SEBI_FRAC", "COST_IPFT_FRAC", "COST_GST_FRAC", "COST_STAMP_BUY_FRAC")))  # fmt: skip

        # the spec's own limits bind when tighter than the agent settings
        self.spread_max = min(s.max_spread_frac, float(o.SPREAD_HARD_MAX))
        self.stop_max = min(s.max_stop_frac, float(o.PREMIUM_STOP_PCT))
        self.min_rr = float(cfg.risk.MIN_RR)

    def costs(self, entry: float, exit_: float, units: int, spread: float) -> float:
        return round_trip_cost(entry, exit_, units, spread / 2, self.cost)

    def window(self, now: dt.datetime, t_open: dt.time, t_close: dt.time) -> str | None:
        """Entry window: not in the first OPEN_BLACKOUT_MIN, not in the last CLOSE_BLACKOUT_MIN, before hard flat."""
        e, r = self.cfg.exe, self.cfg.risk
        o = dt.datetime.combine(now.date(), t_open, now.tzinfo) + dt.timedelta(minutes=int(e.OPEN_BLACKOUT_MIN))
        c = dt.datetime.combine(now.date(), t_close, now.tzinfo) - dt.timedelta(minutes=int(r.CLOSE_BLACKOUT_MIN))
        c = min(c, dt.datetime.combine(now.date(), last_entry_time(e), now.tzinfo))
        if now < o:
            return "OPEN_BLACKOUT"
        if now >= c or now.time() >= _t(e.HARD_FLAT_TIME):
            return "CLOSE_BLACKOUT"
        return None

    def rooms(self, book: PaperBook) -> Room:
        r, st = self.cfg.risk, book.st

        def room(pct: float, open_: float, pnl: float) -> float:
            return max(0.0, pct * open_ + min(0.0, pnl))

        dd = float(st["peak"]) - float(st["capital"])
        return Room(daily=room(float(r.DAILY_LOSS_PCT), float(st["open_day"]), float(st["pnl_day"])),
                    weekly=room(float(r.WEEKLY_LOSS_PCT), float(st["open_week"]), float(st["pnl_week"])),
                    monthly=room(float(r.MONTHLY_LOSS_PCT), float(st["open_month"]), float(st["pnl_month"])),
                    drawdown=max(0.0, float(r.MAX_TOLERABLE_DD) * float(st["peak"]) - dd))  # fmt: skip

    def daily_breached(self, book: PaperBook, unrealized: float = 0.0) -> bool:
        st = book.st
        return float(st["pnl_day"]) + unrealized <= -float(self.cfg.risk.DAILY_LOSS_PCT) * float(st["open_day"])

    def check_entry(  # noqa: PLR0917
        self, d: Mapping[str, Any], q: Quote | None, book: PaperBook, now: dt.datetime, t_open: dt.time,
        t_close: dt.time, armed: bool, plan: Mapping[str, Any] | None = None, size_mult: float = 1.0,
    ) -> Verdict:  # fmt: skip
        if not armed:
            return Verdict(False, "TRADING_STOPPED")
        if book.position is not None:
            return Verdict(False, "POSITION_OPEN")
        w = self.window(now, t_open, t_close)
        if w:
            return Verdict(False, w)
        if self.s.max_trades_day > 0 and book.entries_today() >= self.s.max_trades_day:
            return Verdict(False, "MAX_TRADES_DAY")
        if self.daily_breached(book):
            return Verdict(False, "DAILY_LOSS_LIMIT")
        if float(d.get("confidence") or 0) < self.s.min_confidence:
            return Verdict(False, "LOW_CONFIDENCE")
        if self.s.require_strategy_plan:
            # the trade must be one the registry's strategy signalled in the last 10 min, on its side and strike
            if plan is None:
                return Verdict(False, "NO_STRATEGY_SIGNAL", detail={"strategy": d.get("strategy")})
            if plan.get("blocked"):
                return Verdict(False, f"PLAN_BLOCKED_{plan['blocked']}")
            if plan.get("side") != d.get("side"):
                return Verdict(False, "SIDE_NOT_STRATEGY_SIDE")
            if plan.get("strike") is None or abs(float(plan["strike"]) - float(d["strike"])) > 1e-6:
                return Verdict(False, "STRIKE_NOT_PLAN_STRIKE", detail={"plan_strike": plan.get("strike")})
        if q is None:
            return Verdict(False, "STRIKE_NOT_IN_CHAIN")
        if q.bid is None or q.ask is None or q.ask <= 0 or q.bid <= 0:
            return Verdict(False, "NO_QUOTE")
        if q.age_sec is None or q.age_sec > self.s.quote_max_age_sec:
            return Verdict(False, "STALE_QUOTE")
        spread = q.ask - q.bid
        if spread / q.ask > self.spread_max:
            return Verdict(False, "SPREAD_TOO_WIDE")
        entry, stop, target = q.ask, float(d["stop_premium"]), float(d["target_premium"])
        if not entry * (1 - self.stop_max) <= stop <= entry * (1 - self.s.min_stop_frac):
            return Verdict(False, "STOP_OUT_OF_RANGE", detail={"entry": entry, "stop": stop})
        if target <= entry + spread:
            return Verdict(False, "TARGET_BELOW_ENTRY", detail={"entry": entry, "target": target})
        if plan is not None and plan.get("entry_premium") and plan.get("stop_premium") is not None:
            # the plan's stop moved with the ask since it was computed: compare distances, never wider
            plan_dist = float(plan["entry_premium"]) - float(plan["stop_premium"])
            if entry - stop > plan_dist * 1.02 + 0.05:
                return Verdict(False, "STOP_WIDER_THAN_PLAN", detail={"stop_dist": entry - stop, "plan": plan_dist})
        rr = (target - entry) / (entry - stop)
        if rr < self.min_rr:  # risk.MIN_RR on premium
            return Verdict(False, "RR_BELOW_MIN", detail={"rr": round(rr, 2), "min": self.min_rr})
        units = self.lot
        req = {"premium_per_lot": entry * units, "risk_per_lot": (entry - stop) * units,
               "round_trip_cost_per_lot": self.costs(entry, stop, units, spread)}  # fmt: skip
        cap = float(book.st["capital"])
        res = size_afford(req, Multipliers(), self.rooms(book), cap, cap, 0, self.lot, self.cfg)
        sized = apply_size_mult(res.lots, size_mult)  # ×0.5 on a ranging (D-shaped) day, engine/risk/regime.py
        lots = sized if d.get("lots") is None else min(sized, int(d["lots"]))
        if lots < 1:
            return Verdict(False, res.reason, detail={"message": res.message, **res.steps})
        if q.ask_qty5 is not None:  # never walk the option's book past its top 5 ask levels (Prime TBT depth)
            fit = q.ask_qty5 // units
            if fit < 1:
                return Verdict(False, "OPTION_BOOK_THIN", detail={"ask_qty5": q.ask_qty5, "lot": units})
            if fit < lots:
                res.steps["book_cap_lots"] = fit
                lots = fit
        return Verdict(True, "APPROVED", lots, entry, stop, target, detail={"binding": res.binding, **res.steps})

    def check_structure(  # noqa: PLR0917
        self, plan: Mapping[str, Any], qce: Quote | None, qpe: Quote | None, book: PaperBook, now: dt.datetime,
        t_open: dt.time, t_close: dt.time, armed: bool, confidence: float, size_mult: float = 1.0,
    ) -> Verdict:  # fmt: skip
        """Two-leg (straddle) entry: the same hard limits as a single leg, sized on the PAIR (agents/straddle.py).
        Equal lots on both legs; cash per pair = both asks × lot + both legs' costs; risk = the stop fraction of
        the pair premium; capped by the thinner leg's top-5 ask depth."""
        if not armed:
            return Verdict(False, "TRADING_STOPPED")
        if book.position is not None:
            return Verdict(False, "POSITION_OPEN")
        w = self.window(now, t_open, t_close)
        if w:
            return Verdict(False, w)
        if self.s.max_trades_day > 0 and book.entries_today() >= self.s.max_trades_day:
            return Verdict(False, "MAX_TRADES_DAY")
        if self.daily_breached(book):
            return Verdict(False, "DAILY_LOSS_LIMIT")
        if confidence < self.s.min_confidence:
            return Verdict(False, "LOW_CONFIDENCE")
        if plan.get("blocked"):
            return Verdict(False, f"PLAN_BLOCKED_{plan['blocked']}")
        legs = []
        for q in (qce, qpe):
            if q is None or q.bid is None or q.ask is None or q.ask <= 0 or q.bid <= 0:
                return Verdict(False, "NO_QUOTE")
            if q.age_sec is None or q.age_sec > self.s.quote_max_age_sec:
                return Verdict(False, "STALE_QUOTE")
            if (q.ask - q.bid) / q.ask > self.spread_max:
                return Verdict(False, "SPREAD_TOO_WIDE")
            legs.append(q)
        assert qce is not None
        assert qpe is not None
        assert qce.ask is not None
        assert qpe.ask is not None
        assert qce.bid is not None
        assert qpe.bid is not None
        entry = qce.ask + qpe.ask
        mg = plan.get("management") or {}
        stop = entry * (1 - float(mg.get("sl_frac") or 0.2))
        target = entry * (1 + float(mg.get("tp_frac") or 0.3))
        if (target - entry) / (entry - stop) < self.min_rr - 1e-9:
            return Verdict(False, "RR_BELOW_MIN")
        units = self.lot
        cost = self.costs(qce.ask, qce.ask, units, qce.ask - qce.bid) + self.costs(
            qpe.ask, qpe.ask, units, qpe.ask - qpe.bid
        )
        req = {
            "premium_per_lot": entry * units,
            "risk_per_lot": (entry - stop) * units,
            "round_trip_cost_per_lot": cost,
        }
        cap = float(book.st["capital"])
        res = size_afford(req, Multipliers(), self.rooms(book), cap, cap, 0, self.lot, self.cfg)
        lots = apply_size_mult(res.lots, size_mult)
        if lots < 1:
            return Verdict(False, res.reason, detail={"message": res.message, **res.steps})
        for q in legs:
            if q.ask_qty5 is not None:
                fit = q.ask_qty5 // units
                if fit < 1:
                    return Verdict(False, "OPTION_BOOK_THIN", detail={"symbol": q.symbol, "ask_qty5": q.ask_qty5})
                lots = min(lots, fit)
        split = {"CE": round(qce.ask / entry, 3), "PE": round(qpe.ask / entry, 3)}
        return Verdict(True, "APPROVED", lots, round(entry, 2), round(stop, 2), round(target, 2),
                       detail={"binding": res.binding, "capital_split": split, **res.steps})  # fmt: skip

    def check_stop_change(self, new_stop: float, pos: Mapping[str, Any], q: Quote | None) -> Verdict:
        if new_stop <= float(pos["stop"]):
            return Verdict(False, "STOP_ONLY_TIGHTENS")
        if q is not None and q.bid is not None and new_stop >= q.bid:
            return Verdict(False, "STOP_ABOVE_BID")
        return Verdict(True, "APPROVED", stop=new_stop)

    def manage(
        self, book: PaperBook, q: Quote | None, now: dt.datetime, fut: float | None = None, atr: float | None = None
    ) -> tuple[str, float] | None:
        """The every-second code guard on an open position: returns (reason, exit price) when it must close.
        Order: hard flat, premium stop, premium target, thesis invalidated (futures through the strategy's
        level), daily loss limit, strategy time stop (unpaid after time_stop_min)."""
        pos = book.position
        if pos is None or q is None or q.bid is None:
            return None
        if q.age_sec is None or q.age_sec > self.s.quote_max_age_sec:
            # no fill and no mark on a stale price (owner 2026-12-07): the guard waits for a live one, flagged
            pos["price_stale_sec"] = q.age_sec
            return None
        pos.pop("price_stale_sec", None)
        pos["mark"] = q.bid
        pos["unrealized"] = round((q.bid - float(pos["entry"])) * int(pos["units"]), 2)
        if now.time() >= _t(self.cfg.exe.HARD_FLAT_TIME):
            return "HARD_FLAT", q.bid
        run = pos.get("runner")
        if run is not None:  # trap-reversal runner after its first target (engine/strat/runner_exit.py)
            if fut is not None and runner_step(run, fut, atr):
                return "TRAIL", q.bid
            if self.daily_breached(book, float(pos["unrealized"])):
                return "DAILY_LOSS_LIMIT", q.bid
            return None
        if q.bid <= float(pos["stop"]):
            return "STOP", q.bid
        if q.bid >= float(pos["target"]):
            if pos.get("strategy") in RUNNER_STRATEGIES and fut is not None and pos.get("entry_fut") is not None \
                    and pos.get("invalidation") is not None:  # fmt: skip
                return "FIRST_TARGET", q.bid
            return "TARGET", q.bid
        inv = pos.get("invalidation")
        if fut is not None and inv is not None and (fut - float(inv)) * (1 if pos["side"] == "CE" else -1) < 0:
            return "INVALIDATED", q.bid
        if self.daily_breached(book, float(pos["unrealized"])):
            return "DAILY_LOSS_LIMIT", q.bid
        ts_min, paid = pos.get("time_stop_min"), pos.get("paid_premium")
        if self.s.time_stop and ts_min is not None and paid is not None:
            held = (now - dt.datetime.fromisoformat(str(pos["opened"]))).total_seconds() / 60
            if held >= float(ts_min) and q.bid < float(paid):
                return "TIME_STOP", q.bid
        return None
