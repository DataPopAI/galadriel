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
8. at a key level (owner 2026-12-06 03:02: "loss making trades were taken at random price levels"): the
   futures price at the signal is within ``agents.plans.AT_LEVEL_PTS`` of a key support (a CE) or resistance
   (a PE) as the levels stood at that moment. Another strategy agreeing is reported, but never replaces the level.

Size and P&L as the account would see them: lots from the risk code's own AFFORD sizing on risk.PAPER_CAPITAL
(``engine.risk.sizing.size_afford``: 90 % of capital buys lots, loss at the stop ≤ 10 %), costs from the
Options cost schedule (brokerage, STT, exchange, SEBI, stamp, GST; entry at the ask and exit at the bid already
pay the spread). ``pnl_per_lot`` stays the gross per-lot figure; ``pnl_net`` is the position after costs.

Then each opportunity is followed forward on the same option's bid, the way the risk code manages a position:
TARGET (bid ≥ target premium), STOP (bid ≤ stop premium), INVALIDATED (futures through the invalidation),
TIME_STOP (time stop reached without the minimum-target premium), HARD_FLAT (15:15). Outcomes are never used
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

from engine.exe.session import last_entry_time
from engine.opt.economics import CostSchedule, round_trip_cost
from engine.plumbing.clock import IST
from engine.plumbing.paths import state_dir
from engine.risk.regime import apply_size_mult, profile_shape, regime_size_mult
from engine.risk.sizing import Multipliers, Room, size_afford
from engine.strat.position_rules import breakeven_pts, new_position_state, step
from engine.strat.runner_exit import scale_lots

__all__ = ["OpportunityTracker", "read_signals", "signals_path", "trade_tags", "write_rejects", "write_signals"]

QUOTE_MAX_AGE_SEC = 10.0
MAX_PER_DAY = 0  # = the agents' max_trades_day: 0 = no cap (owner 2026-12-14 14:23; was 6)
FRESH_SEC = 30.0
COOLDOWN_MIN = 15.0
REJECT_LOG_MAX = 20000


def signals_path(day: str) -> Path:
    """``signals/<day>.json`` in the state dir; ``GALADRIEL_SIGNALS_DIR`` redirects it (the weekend review's
    replays write there, so a replay never replaces the chart's record of the trades actually taken)."""
    over = os.environ.get("GALADRIEL_SIGNALS_DIR")
    p = Path(over) if over else state_dir() / "signals"
    p.mkdir(parents=True, exist_ok=True)
    return p / f"{day}.json"


def write_signals(day: str, items: list[dict[str, Any]], source: str = "LIVE_SIM") -> None:
    """``source``: REPLAY (a replay of a recorded day through the system — its simulated trades are the chart's
    trade tags for that day) or LIVE_SIM (the live view's own simulation alongside real trading — drawn only on a
    day the agents took no trade, marked sim; owner 2026-12-07 18:07)."""
    p = signals_path(day)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps([{**o, "source": source} for o in items], default=str))
    os.chmod(tmp, 0o644)
    os.replace(tmp, p)


def write_rejects(day: str, rows: list[dict[str, Any]]) -> None:
    """Every plan that did not become a trade, with its reason (for reviewing missed setups)."""
    p = signals_path(day).with_suffix(".rejects.json")
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, default=str))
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
    taken = [o for o in items if o.get("kind") == "TAKEN"]
    if taken:
        return taken
    # owner 2026-12-14 10:29: no simulation results are displayed — only trades actually taken (PAPER / LIVE) and
    # whole-system replay trades (was: the live view's simulated LIVE_SIM trades on a day the agents took none)
    return []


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
                     "symbol": r.get("symbol"), "expiry": r.get("expiry"), "entry_ts": r["ts"],
                     "entry_premium": r.get("entry"), "stop_premium": r.get("stop"),
                     "target_premium": r.get("target"), "strategy": r.get("strategy"), "lots": r.get("lots"),
                     "reason": r.get("thesis") or "", "status": "OPEN", "mode": r.get("mode") or "PAPER"}  # fmt: skip
            mg = r.get("mgmt") or {}
            open_.update(trade_id=r.get("trade_id"), fut=r.get("entry_fut") or mg.get("entry_fut"),
                         invalidation=mg.get("stop_fut0"), time_stop_min=r.get("time_stop_min"),
                         paid_premium=r.get("paid_premium"), t1_fut=mg.get("t1_fut"),
                         t2_fut=mg.get("t2_fut"))  # fmt: skip
            if r.get("structure"):  # a hedged two-leg position (long straddle): both legs, one trade
                open_.update(structure=r["structure"], side="CE+PE",
                             structure_legs=[{k: lg.get(k) for k in ("side", "strike", "entry", "units")}
                                             for lg in r.get("legs") or []])  # fmt: skip
            out.append(open_)
        elif r.get("event") == "DTME_AUDIT" and open_ is not None:  # the trade-management engine's exit record
            open_.setdefault("exit_audits", []).append({k: r.get(k) for k in (
                "timestamp", "action", "lots", "filled_lots", "fill_price", "triggered_exit_rule", "conditions",
                "continuation_score", "band", "coverage", "price_action", "orderflow", "delta", "volume_profile",
                "options", "warnings", "fut", "stop_fut", "mfe_pts", "mae_pts", "exit_authorized_by")})  # fmt: skip
        elif r.get("event") == "DTME_COMPARE" and open_ is not None:  # the previous exit rules on the same trade
            lg = r.get("legacy") or {}
            open_["legacy_arm"] = {"pnl_net": lg.get("pnl"), "exits": lg.get("exits"),
                                   "last_exit_ts": lg.get("last_exit_ts")}  # fmt: skip
        elif r.get("event") == "STOP_MOVED" and open_ is not None:
            # owner 2026-12-14 11:39: every trailing-stop move is drawn (stepped stop line + "Trailing SL n" tags)
            open_.setdefault("stop_moves", []).append(stop_move(open_, r))
        elif r.get("event") == "FILL_SELL_PART" and open_ is not None:
            # the runner's first-target half (owner 2026-12-07: every exit shows as it happens)
            open_.setdefault("legs", []).append({"ts": r.get("closed") or r.get("ts"), "lots": r.get("lots"),
                                                 "exit_premium": r.get("exit"), "why": r.get("reason"),
                                                 "pnl": r.get("pnl")})  # fmt: skip
            open_["status"] = "TRAIL"
        elif r.get("event") == "FILL_SELL" and open_ is not None:
            legs = open_.get("legs") or []
            if legs:
                legs.append({"ts": r.get("closed") or r.get("ts"), "lots": r.get("lots"), "exit_premium": r.get("exit"),
                             "why": r.get("reason"), "pnl": r.get("pnl")})  # fmt: skip
                sold = sum(int(x.get("lots") or 0) for x in legs) or 1
                avg = sum(float(x.get("exit_premium") or 0) * int(x.get("lots") or 0) for x in legs) / sold
                pnl = sum(float(x.get("pnl") or 0) for x in legs)
                open_.update(status=r.get("reason"), exit_ts=r.get("closed") or r.get("ts"),
                             exit_premium=round(avg, 2), pnl=round(pnl, 2), lots=sold)  # fmt: skip
            else:
                open_.update(status=r.get("reason"), exit_ts=r.get("closed") or r.get("ts"),
                             exit_premium=r.get("exit"), pnl=r.get("pnl"))  # fmt: skip
            open_ = None
    return out


def stop_move(trade: Mapping[str, Any], r: Mapping[str, Any]) -> dict[str, Any]:
    """One STOP_MOVED journal row as a chart point. A single-leg trade's stop is a Nifty-futures level; its premium
    equivalent uses the same premium-per-futures-point the entry's own stop premium was set with (entry premium −
    stop premium over entry futures − original futures stop), so it is an estimate and marked so. A two-leg
    structure's stop is already a premium."""
    out: dict[str, Any] = {"ts": r.get("ts"), "reason": r.get("reason"), "stop_fut": None, "stop_premium": None,
                           "estimated": False}  # fmt: skip
    if r.get("stop_fut") is None:
        if r.get("stop") is not None:
            out["stop_premium"] = round(float(r["stop"]), 2)
        return out
    sf = float(r["stop_fut"])
    out["stop_fut"] = round(sf, 2)
    try:
        e, sp = float(trade["entry_premium"]), float(trade["stop_premium"])
        ef, f0 = float(trade["fut"]), float(trade["invalidation"])
    except (KeyError, TypeError, ValueError):
        return out
    if abs(ef - f0) < 1e-6:
        return out
    k = (e - sp) / abs(ef - f0)
    adverse = (ef - sf) if trade.get("side") == "CE" else (sf - ef)
    out.update(stop_premium=round(max(0.05, e - k * adverse), 2), estimated=True)
    return out


def _confirmation(p: Mapping[str, Any], view: Mapping[str, Any]) -> str | None:
    """The key level the plan stands at (the plan's own check, ``agents.plans.at_key_level``) and any other
    strategy agreeing; None when the plan is not at a key level."""
    from agents.plans import at_key_level  # noqa: PLC0415

    at = p.get("at_level") or at_key_level(view, float(p.get("nifty_fut") or p["signal_price"]), str(p["side"]))
    if at is None:
        return None
    others = [a for a in p.get("agreeing") or [] if a != p["strategy"]]
    return at + (f"; also firing: {', '.join(others)}" if others else "")


def _t(x: Any) -> dt.time:
    return dt.time.fromisoformat(str(x))


class OpportunityTracker:
    """Qualifies fired strategy signals into opportunities and follows each to its outcome."""

    def __init__(self, cfg: Any, reg: Any, day: dt.date, t_open: dt.time, t_close: dt.time, lot: int) -> None:  # noqa: PLR0917
        self.cfg, self.reg, self.day, self.lot = cfg, reg, day, lot
        e, r = cfg.exe, cfg.risk
        self.win_open = dt.datetime.combine(day, t_open, IST) + dt.timedelta(minutes=int(e.OPEN_BLACKOUT_MIN))
        self.win_close = min(dt.datetime.combine(day, t_close, IST) - dt.timedelta(minutes=int(r.CLOSE_BLACKOUT_MIN)),
                             dt.datetime.combine(day, last_entry_time(e), IST))  # fmt: skip
        self.hard_flat = dt.datetime.combine(day, _t(e.HARD_FLAT_TIME), IST)
        self.items: list[dict[str, Any]] = []
        self.seen: set[tuple[str, str]] = set()  # (strategy, signal ts) already considered
        self.rejected: dict[str, int] = {}  # why fired signals were not opportunities (counts)
        self.reject_log: list[dict[str, Any]] = []  # each rejected plan: when, what, why (signals/<day>.rejects.json)
        o = cfg.opt
        self.costs = CostSchedule(*(float(getattr(o, k)) for k in (
            "COST_BROKERAGE_PER_ORDER", "COST_STT_SELL_FRAC", "COST_EXCH_TXN_FRAC", "COST_CLEARING_FRAC",
            "COST_SEBI_FRAC", "COST_IPFT_FRAC", "COST_GST_FRAC", "COST_STAMP_BUY_FRAC")))  # fmt: skip
        self.capital = float(cfg.risk.PAPER_CAPITAL)

    def _lots(self, entry: float, stop: float, mult: float = 1.0) -> int:
        """The risk code's AFFORD sizing on the PAPER capital (no other position, full limit room)."""
        r = self.cfg.risk
        cap = self.capital
        req = {"premium_per_lot": entry * self.lot, "risk_per_lot": (entry - stop) * self.lot,
               "round_trip_cost_per_lot": round_trip_cost(entry, stop, self.lot, 0.0, self.costs)}  # fmt: skip
        room = Room(daily=float(r.DAILY_LOSS_PCT) * cap, weekly=float(r.WEEKLY_LOSS_PCT) * cap,
                    monthly=float(r.MONTHLY_LOSS_PCT) * cap, drawdown=float(r.MAX_TOLERABLE_DD) * cap)  # fmt: skip
        try:
            full = int(size_afford(req, Multipliers(), room, cap, cap, 0, self.lot, self.cfg).lots)
            return apply_size_mult(full, mult)
        except ValueError:
            return 0

    def _reject(self, why: str, p: Mapping[str, Any] | None = None, now: dt.datetime | None = None) -> None:
        self.rejected[why] = self.rejected.get(why, 0) + 1
        if p is not None and len(self.reject_log) < REJECT_LOG_MAX:
            self.reject_log.append({
                "ts": now.isoformat(timespec="seconds") if now else None, "why": why,
                "strategy": p.get("strategy"), "side": p.get("side"), "signal_ts": p.get("signal_ts"),
                "fut": p.get("nifty_fut"), "level_price": p.get("level_price"), "invalidation": p.get("invalidation"),
                "strike": p.get("strike"), "reward_risk": p.get("reward_risk"), "atr_1m": p.get("atr_1m"),
                "level_tol_pts": p.get("level_tol_pts"), "stop_allowance_pts": p.get("stop_allowance_pts"),
                "detail": p.get("two_sided") if why == "TWO_SIDED_MARKET" else p.get("at_level"),
                "market_read": (p.get("market_read") or {}).get("score"), "archetype": p.get("archetype"),
            })  # fmt: skip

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
                self._reject(str(p["blocked"]), p, now)
                continue
            if not self.win_open <= now < self.win_close:
                self._reject("OUTSIDE_ENTRY_WINDOW", p, now)
                continue
            age = quote_age(p.get("symbol"))
            if age is None or age > QUOTE_MAX_AGE_SEC:
                self._reject("QUOTE_STALE", p, now)
                continue
            if self.open_item is not None:
                self._reject("POSITION_OPEN", p, now)
                continue
            if float(p.get("age_sec") or 0) > FRESH_SEC:
                self._reject("TRIGGER_NOT_FRESH", p, now)
                continue
            last = next((o for o in reversed(self.items)
                         if o["strategy"] == p["strategy"] and o["side"] == p["side"]), None)  # fmt: skip
            if (
                last is not None
                and (now - dt.datetime.fromisoformat(str(last["ts"]))).total_seconds() < 60 * COOLDOWN_MIN
            ):
                self._reject("COOLDOWN_SAME_SETUP", p, now)
                continue
            confirm = _confirmation(p, view)
            if confirm is None:
                self._reject("UNCONFIRMED", p, now)
                continue
            if MAX_PER_DAY > 0 and len(self.items) >= MAX_PER_DAY:
                self._reject("MAX_TRADES_DAY", p, now)
                continue
            mult = regime_size_mult(view)
            lots = self._lots(float(p["entry_premium"]), float(p["stop_premium"]), mult)
            if lots < 1:
                self._reject("CAPITAL_INSUFFICIENT", p, now)
                continue
            why = [str(w) for w in p.get("why") or []]
            self.items.append({
                "kind": "SIGNAL", "ts": now.isoformat(timespec="seconds"), "signal_ts": p["signal_ts"],
                "dir": "BUY" if p["side"] == "CE" else "SELL", "side": p["side"], "strategy": p["strategy"],
                "name": p.get("name"), "strike": p["strike"], "symbol": p.get("symbol"), "delta": p.get("delta"),
                "expiry": p.get("expiry"),
                "fut": p["nifty_fut"], "signal_price": p["signal_price"], "level_price": p.get("level_price"),
                "invalidation": p["invalidation"], "thesis_target": p.get("thesis_target"),
                "entry_premium": p["entry_premium"], "stop_premium": p["stop_premium"],
                "target_premium": p["target_premium"], "paid_premium": p["paid_premium"],
                "reward_risk": p["reward_risk"], "spread_pct": p["spread_pct"], "time_stop_min": p["time_stop_min"],
                "points_to_target": p["points_to_target"], "points_to_invalidation": p["points_to_invalidation"],
                "agreeing": [a for a in p.get("agreeing") or [] if a != p["strategy"]], "why": why[:4],
                "exit_rule": p.get("exit_rule"), "lot": self.lot, "status": "OPEN", "mfe": 0.0, "mae": 0.0,
                "room_pts": p.get("room_pts"), "next_level": p.get("next_level"),
                "min_target_pts": p.get("min_target_pts"), "confirmation": confirm, "lots": lots,
                # what the strategy arbitration and the learned layers read (and are refitted on)
                "archetype": p.get("archetype"), "family": p.get("family"), "regime": p.get("regime"),
                "evidence": p.get("evidence") or [], "vwap_z": p.get("vwap_z"), "level_score": p.get("level_score"),
                "at_level": p.get("at_level"), "p_win_shadow": p.get("p_win"),
                "weight_shadow": p.get("strategy_weight"), "atr_1m": p.get("atr_1m"),
                "level_tol_pts": p.get("level_tol_pts"), "stop_allowance_pts": p.get("stop_allowance_pts"),
                "capital": self.capital, "size_mult": mult, "profile_shape": profile_shape(view),
                "relaxed": p.get("relaxed") or [], "market_read": p.get("market_read"),
                "two_sided_ignored": p.get("two_sided_ignored"), "management": p.get("management"),
            })  # fmt: skip
            o = self.items[-1]
            mg = p.get("management") or {}
            entry = float(p["entry_premium"])
            spread = entry * float(p.get("spread_pct") or 0) / 100
            cost_unit = round_trip_cost(entry, entry, self.lot, 0.0, self.costs) / self.lot
            o["mgmt"] = new_position_state(
                str(p["side"]), float(p["nifty_fut"]), float(mg.get("stop_fut") or p["invalidation"]),
                float(mg.get("t1_pts") or p["points_to_target"]), mg.get("t2_pts"), lots, str(p["strategy"]),
                breakeven_pts(cost_unit, spread, float(p.get("delta") or 0.5)), mg.get("backstop_premium"),
            )  # fmt: skip

    def update(
        self, now: dt.datetime, fut: float | None, bid_of: Callable[[str | None], float | None],
        atr: float | None = None,
    ) -> None:  # fmt: skip
        """Follow the open opportunity on the SAME position rules the agents' supervisor uses
        (engine/strat/position_rules.py): the index stop, breakeven at +1R, half at T1 and the ATR trail, T2,
        the unpaid time stop, the premium backstop and the hard flat."""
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
        if "mgmt" not in o:  # an item recorded before the shared rules (old signals file): its old stop
            o["mgmt"] = new_position_state(str(o["side"]), float(o["fut"]), float(o["invalidation"]),
                                           float(o.get("points_to_target") or 20.0), None, int(o.get("lots") or 1),
                                           str(o.get("strategy")), 0.0, None)  # fmt: skip
        lots = int(o.get("runner_lots", o.get("lots") or 0))
        act = step(o["mgmt"], fut, bid, atr, now, self.hard_flat.time(), lots,
                   dt.datetime.fromisoformat(str(o["ts"])), o.get("time_stop_min"), o.get("paid_premium"),
                   o.get("target_premium"))  # fmt: skip
        if act.kind == "PARTIAL_EXIT":
            self._first_target(o, now, bid, lots)
            return
        if act.kind == "CLOSE":
            self._finish(o, now, bid, act.reason, held)
            return
        o["mark"] = round(bid, 2)
        o["pnl_per_lot"] = round((bid - entry) * self.lot, 2)
        m = o["mgmt"]
        o["runner_view"] = (f"index stop {float(m['stop_fut']):.1f}"
                            + (" (breakeven)" if m.get("be_done") and not m.get("t1_done") else "")
                            + (f", trail {m.get('trail_k')}×ATR" if m.get("t1_done") else ""))  # fmt: skip

    def _leg(self, o: dict[str, Any], lots: int, price: float) -> dict[str, float]:
        entry = float(o["entry_premium"])
        units = lots * self.lot
        cost = round_trip_cost(entry, price, units, 0.0, self.costs) if units else 0.0
        return {"lots": lots, "exit_premium": round(price, 2), "gross": round((price - entry) * units, 2),
                "costs": round(cost, 2)}  # fmt: skip

    def _first_target(self, o: dict[str, Any], now: dt.datetime, bid: float, lots: int) -> None:
        """T1: sell half (the shared rules only ask with 2+ lots); the rest trails from breakeven. The
        fixed-target arm (all lots here) is recorded alongside, for the exit comparison."""
        fixed = self._leg(o, lots, bid)
        o["fixed_arm"] = {"status": "TARGET", "exit_premium": fixed["exit_premium"], "pnl_gross": fixed["gross"],
                          "costs": fixed["costs"], "pnl_net": round(fixed["gross"] - fixed["costs"], 2),
                          "exit_ts": now.isoformat(timespec="seconds")}  # fmt: skip
        k = scale_lots(lots)
        o["legs"] = [{**self._leg(o, k, bid), "ts": now.isoformat(timespec="seconds"), "why": "TARGET1"}] if k else []
        o["runner_lots"] = lots - k
        o["first_target_ts"] = now.isoformat(timespec="seconds")
        o["mark"] = round(bid, 2)

    def _finish(self, o: dict[str, Any], now: dt.datetime, bid: float, why: str, held: float) -> None:
        entry = float(o["entry_premium"])
        lots = int(o.get("lots") or 0)
        rest = int(o.get("runner_lots", lots))
        legs = [*o.get("legs", []), {**self._leg(o, rest, bid), "ts": now.isoformat(timespec="seconds"), "why": why}]
        gross = sum(float(x["gross"]) for x in legs)
        cost = sum(float(x["costs"]) for x in legs)
        sold = sum(int(x["lots"]) for x in legs) or 1
        avg = sum(float(x["exit_premium"]) * int(x["lots"]) for x in legs) / sold
        o.update(status=why, exit_ts=now.isoformat(timespec="seconds"), exit_premium=round(avg, 2),
                 held_min=round(held, 1), pnl_per_lot=round((avg - entry) * self.lot, 2), legs=legs,
                 costs=round(cost, 2), pnl_gross=round(gross, 2), pnl_net=round(gross - cost, 2))  # fmt: skip
        if "fixed_arm" not in o:  # never reached the first target: both arms are the same trade
            o["fixed_arm"] = {"status": why, "exit_premium": round(bid, 2), "pnl_gross": round(gross, 2),
                              "costs": round(cost, 2), "pnl_net": round(gross - cost, 2),
                              "exit_ts": now.isoformat(timespec="seconds")}  # fmt: skip
        o.pop("runner_view", None)

    def summary(self) -> dict[str, Any]:
        done = [o for o in self.items if o["status"] != "OPEN"]
        wins = [o for o in done if float(o.get("pnl_per_lot") or 0) > 0]
        return {"opportunities": len(self.items), "closed": len(done), "wins": len(wins),
                "pnl_per_lot": round(sum(float(o.get("pnl_per_lot") or 0) for o in done), 2),
                "pnl_net": round(sum(float(o.get("pnl_net") or 0) for o in done), 2),
                "pnl_net_fixed_target": round(sum(float((o.get("fixed_arm") or {}).get("pnl_net") or 0)
                                                  for o in done), 2),
                "not_qualified": dict(self.rejected)}  # fmt: skip
