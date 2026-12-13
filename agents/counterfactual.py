"""Counterfactual trade ledger (spec §6): every candidate an entry cycle considered — taken, statistically vetoed,
refused by the Strategies agent, held for confirmation or rejected by Risk — is recorded with what was known at the
decision time and followed forward in an isolated 1-lot paper simulation.

Simulation rules (no look-ahead, no "the candle touched the target" wins):
* entry at the option's ASK at the decision time plus ``slip_ticks`` ticks (0.05), never the mid;
* forward only, tick by tick from the live view after the decision (each code-loop tick is one observation; within a
  tick the stop is checked before the target, so a tick that shows both counts as the stop);
* exits by the SAME shared position rules the supervisor and the tracker use (engine/strat/position_rules.step: index
  stop, breakeven at +1R, T1 (one lot: all out), the unpaid time stop, the premium backstop, the hard flat), sold at
  the BID minus ``slip_ticks``;
* costs from the Options cost schedule (round_trip_cost); MFE / MAE in premium and index points.

Each record: setup and timestamp, decision-time market state (the view's futures price, option bid / ask / age, MRTIE
day state, regime), strategy, side, archetype, session phase, every agent's direction / confidence, the Strategies
agent's verdict, reason code, evidence and probability, the quality model's verdict, the pipeline verdict, then the
hypothetical entry / exit, bid / ask, slippage, costs, MFE / MAE, net P&L and whether a veto prevented a loss or
missed a profit. Rows go to a local file and to ``galadriel.counterfactual_ledger`` (migration 0025) through the WAL.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from engine.opt.economics import CostSchedule, round_trip_cost
from engine.strat.position_rules import breakeven_pts, new_position_state, step

__all__ = ["CounterfactualLedger"]

log = logging.getLogger("galadriel.agents.counterfactual")
TICK = 0.05
CONTEXT_KEYS = (
    "pipeline_verdict",
    "vetoed_by",
    "traded",
    "reason",
    "evidence",
    "agent_p_win",
    "agent_verdict",
    "agent_confidence",
    "quality",
    "agents",
    "market_state",
    "decision_id",
    "day_context",
)


def _t(x: Any) -> dt.time:
    return x if isinstance(x, dt.time) else dt.time.fromisoformat(str(x))


class CounterfactualLedger:
    def __init__(self, cfg: Any, path: Path | None, lot: int = 65, slip_ticks: int = 1,
                 sink: Callable[[str, Mapping[str, Any], dt.datetime], None] | None = None) -> None:  # fmt: skip
        self.cfg, self.path, self.lot, self.slip, self.sink = cfg, path, lot, slip_ticks * TICK, sink
        o = cfg.opt
        self.costs = CostSchedule(*(float(getattr(o, k)) for k in (
            "COST_BROKERAGE_PER_ORDER", "COST_STT_SELL_FRAC", "COST_EXCH_TXN_FRAC", "COST_CLEARING_FRAC",
            "COST_SEBI_FRAC", "COST_IPFT_FRAC", "COST_GST_FRAC", "COST_STAMP_BUY_FRAC")))  # fmt: skip
        self.hard_flat = _t(cfg.exe.HARD_FLAT_TIME)
        self.lock = threading.Lock()
        self.rows: list[dict[str, Any]] = []
        if path is not None:
            try:
                self.rows = list(json.loads(path.read_text()).get("rows") or [])
            except (OSError, ValueError, AttributeError):
                self.rows = []

    # -- decision time -------------------------------------------------------------------------------
    def record(self, now: dt.datetime, opp: str, plan: Mapping[str, Any], quote: Any, context: Mapping[str, Any],
               ) -> dict[str, Any] | None:  # fmt: skip
        """One record per opportunity a day (re-evaluations only update the verdict history)."""
        day = now.date().isoformat()
        with self.lock:
            for r in self.rows:
                if r["day"] == day and r["opp"] == opp:
                    r["evaluations"] = int(r.get("evaluations") or 1) + 1
                    ev = {"ts": now.isoformat(timespec="seconds"), "pipeline": context.get("pipeline_verdict")}
                    r["verdicts"] = [*r.get("verdicts", []), ev][-20:]
                    for k in ("pipeline_verdict", "vetoed_by", "traded"):
                        if context.get(k) is not None and not r.get("traded"):
                            r[k] = context[k]
                    self._save()
                    return r
            ask = None if quote is None else getattr(quote, "ask", None)
            if ask is None or not plan.get("symbol"):
                return None
            entry = round(float(ask) + self.slip, 2)
            mg = plan.get("management") or {}
            fut = float(plan.get("nifty_fut") or 0)
            spread = float(ask) - float(getattr(quote, "bid", None) or ask)
            cost_unit = round_trip_cost(entry, entry, self.lot, 0.0, self.costs) / self.lot
            r = {"day": day, "ts": now.isoformat(timespec="seconds"), "opp": opp, "status": "OPEN",
                 "strategy": plan.get("strategy"), "side": plan.get("side"), "strike": plan.get("strike"),
                 "symbol": plan.get("symbol"), "archetype": plan.get("archetype"), "signal_ts": plan.get("signal_ts"),
                 "regime": context.get("regime") or "UNKNOWN", "session": context.get("session"),
                 "decision_fut": fut, "decision_bid": getattr(quote, "bid", None), "decision_ask": ask,
                 "quote_age_sec": getattr(quote, "age_sec", None), "entry_premium": entry, "slippage": self.slip,
                 "stop_fut": mg.get("stop_fut") or plan.get("invalidation"), "t1_pts": mg.get("t1_pts"),
                 "time_stop_min": plan.get("time_stop_min"), "target_premium": plan.get("target_premium"),
                 "paid_premium": plan.get("paid_premium"), "mfe": 0.0, "mae": 0.0, "mfe_pts": 0.0, "mae_pts": 0.0,
                 "evaluations": 1, **{k: context.get(k) for k in CONTEXT_KEYS}}  # fmt: skip
            r["mgmt"] = new_position_state(
                str(plan.get("side")), fut, float(r["stop_fut"] or fut), float(r["t1_pts"] or 20.0),
                mg.get("t2_pts"), 1, str(plan.get("strategy")),
                breakeven_pts(cost_unit, spread, float(plan.get("delta") or 0.5)), mg.get("backstop_premium"),
            )  # fmt: skip
            self.rows.append(r)
            self._emit("DECISION", r, now)
            self._save()
            return r

    def mark(self, now: dt.datetime, opp: str, **kv: Any) -> None:
        """Risk's verdict on a candidate the decision sent on (traded, or vetoed by RISK)."""
        with self.lock:
            for r in self.rows:
                if r["day"] == now.date().isoformat() and r["opp"] == opp:
                    r.update(kv)
                    self._save()
                    return

    # -- forward simulation (code loop) -------------------------------------------------------------
    def update(self, now: dt.datetime, fut: float | None, bid_of: Callable[[Mapping[str, Any]], float | None],
               atr: float | None) -> None:  # fmt: skip
        with self.lock:
            changed = False
            for r in self.rows:
                if r.get("status") != "OPEN":
                    continue
                if r["day"] != now.date().isoformat():  # a session ended without an exit (data gap): flat at last
                    self._close(r, now, float(r.get("mark") or r["entry_premium"]), "SESSION_END_NO_DATA")
                    changed = True
                    continue
                bid = bid_of(r)
                if bid is None:
                    continue
                bid = max(0.0, float(bid) - self.slip)
                e = float(r["entry_premium"])
                r["mfe"], r["mae"] = round(max(r["mfe"], bid - e), 2), round(min(r["mae"], bid - e), 2)
                if fut is not None and r.get("decision_fut"):
                    mv = (float(fut) - float(r["decision_fut"])) * (1 if r["side"] == "CE" else -1)
                    r["mfe_pts"], r["mae_pts"] = round(max(r["mfe_pts"], mv), 2), round(min(r["mae_pts"], mv), 2)
                act = step(r["mgmt"], fut, bid, atr, now, self.hard_flat, 1, dt.datetime.fromisoformat(r["ts"]),
                           r.get("time_stop_min"), r.get("paid_premium"), r.get("target_premium"))  # fmt: skip
                r["mark"] = round(bid, 2)
                if act.kind in ("CLOSE", "PARTIAL_EXIT"):  # one lot: T1 sells everything
                    self._close(r, now, bid, act.reason or act.kind)
                    changed = True
            if changed:
                self._save()

    def _close(self, r: dict[str, Any], now: dt.datetime, bid: float, why: str) -> None:
        e = float(r["entry_premium"])
        gross = (bid - e) * self.lot
        cost = round_trip_cost(e, bid, self.lot, 0.0, self.costs)
        net = gross - cost
        r.update(status=why, exit_ts=now.isoformat(timespec="seconds"), exit_premium=round(bid, 2),
                 pnl_gross=round(gross, 2), costs=round(cost, 2), pnl=round(net, 2), win=net > 0,
                 held_min=round((now - dt.datetime.fromisoformat(r["ts"])).total_seconds() / 60, 1))  # fmt: skip
        if r.get("vetoed_by"):
            r["veto_effect"] = "MISSED_PROFIT" if net > 0 else "PREVENTED_LOSS"
        self._emit("OUTCOME", r, now)

    # -- outputs --------------------------------------------------------------------------------------
    def outcomes(self, before_day: str | None = None) -> list[dict[str, Any]]:
        """Closed records as quality-model outcomes (per lot, net), optionally only days before ``before_day``."""
        with self.lock:
            out = []
            for r in self.rows:
                if r.get("pnl") is None or (before_day and r["day"] >= before_day):
                    continue
                out.append({"day": r["day"], "ts": r["ts"], "strategy": r.get("strategy"), "side": r.get("side"),
                            "regime": r.get("regime") or "UNKNOWN", "session": r.get("session"),
                            "archetype": r.get("archetype"), "reason": r.get("reason"), "pnl": r["pnl"],
                            "gross": r.get("pnl_gross"), "costs": r.get("costs"), "win": r["pnl"] > 0,
                            "source": "COUNTERFACTUAL", "vetoed_by": r.get("vetoed_by"),
                            "p_win": r.get("agent_p_win"),
                            "refused": r.get("agent_verdict") == "REFUSED",
                            "ctx": r.get("day_context"), "agents": r.get("agents")})  # fmt: skip
            return out

    def _emit(self, kind: str, r: Mapping[str, Any], now: dt.datetime) -> None:
        if self.sink is None:
            return
        detail = {k: v for k, v in r.items() if k != "mgmt"}
        self.sink("counterfactual_ledger", {
            "event_key": f"{kind}:{r['day']}:{r['opp']}", "ts": now.isoformat(), "session_date": r["day"], "kind": kind,
            "opportunity_key": r["opp"], "strategy": r.get("strategy"), "side": r.get("side"),
            "regime": r.get("regime"), "pipeline_verdict": r.get("pipeline_verdict"), "vetoed_by": r.get("vetoed_by"),
            "reason_code": r.get("reason"), "net_pnl": r.get("pnl"),
            "detail": json.loads(json.dumps(detail, default=str)),
        }, now)  # fmt: skip

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"rows": self.rows[-20000:]}, default=str))
            tmp.replace(self.path)
        except OSError:
            log.exception("counterfactual ledger write failed")
