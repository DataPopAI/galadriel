"""The Position Supervisor (owner brief 2026-12-12 §8): code, every second, from the APPROVED plan only.

Actions: HOLD, PROTECT (stop tightened by the plan's rules: breakeven at +1R, the trail after T1),
PARTIAL_EXIT (half at T1), CLOSE (index stop, T2, time stop unpaid, hard flat, daily loss limit, premium
backstop). Rules: engine/strat/position_rules.py — the same rules the SIM tracker grades.

* A change in any agent's opinion never closes or changes a position: no model output reaches this module.
* Stops only tighten and never pass the original approved risk boundary (``stop_fut0``).
* Exits go through the broker with an idempotency key per exit; the position changes only on the broker's
  confirmed fill. A refused exit (no fresh quote) leaves the position in EXIT_PENDING and is retried every second
  with a new attempt key — never two live exit orders for one exit.
* Reconciliation every second: the managed position against the broker's ledger. A mismatch puts the supervisor
  in ERROR: no new entry, an alert, and the broker's quantity is what gets managed and closed.
* States: OPEN → HOLDING → PROTECTING / PARTIAL_EXIT → RUNNER → EXIT_PENDING → CLOSED (or ERROR).

Dynamic Trade Management Engine (owner 2026-12-12 09:12; engine/strat/dtme.py): in mode ACTIVE (default) the
DTME decides HOLD / PROTECT / PARTIAL_EXIT / CLOSE for single-leg positions — continuation score from six
components with hysteresis, partial booking at the objective, the runner trailed by confirmed swings, closes only on
the approved stop, structural invalidation, objectives without continuation, time rule or hard risk — and the
previous rules (position_rules.step) run beside it as a SHADOW arm whose would-be exits are recorded for comparison.
In mode SHADOW the roles swap. Straddles keep their own combined-premium rules (agents/straddle.py).
One lock serialises every management action on the position (ticks, the owner's STOP): two requests can never
produce two transitions or two exit orders.
"""

from __future__ import annotations

import copy
import datetime as dt
import logging
import threading
from collections.abc import Callable, Mapping
from typing import Any

from agents.broker import Broker, Order, reconcile
from agents.risk import PaperBook, Quote, RiskGuard, quote_for
from agents.settings import Settings
from agents.store import Store
from agents.straddle import step_structure
from engine.exe.journal import inr, pts
from engine.strat.dtme import Decision, continuation, merge_config, new_dtme_state
from engine.strat.dtme import decide as dtme_decide
from engine.strat.position_rules import Action, breakeven_pts, new_position_state, step

__all__ = ["Supervisor", "open_structure", "sell_structure", "tick_structure"]

log = logging.getLogger("galadriel.agents.supervisor")


# every exit reason the management code can produce, by kind (owner 2026-12-14 16:21: an exit must be explainable; an
# unknown reason is reported as UNEXPLAINED, never assumed to be a rule)
EXIT_CLASS = {
    "STRUCTURE_REVERSED_5M": "STRUCTURE_ENGINE", "STRUCTURE_BROKEN_5M": "STRUCTURE_ENGINE",
    "STRUCTURE_BROKEN_5M_PARTIAL": "STRUCTURE_ENGINE", "STRUCTURAL_INVALIDATION": "STRUCTURE_ENGINE",
    "TRAIL": "STRUCTURE_ENGINE (5-min structural trailing stop)",
    "STOP": "HARD_STOP_LOSS (plan invalidation level)", "BREAKEVEN_STOP": "HARD_STOP_LOSS (moved to breakeven at +1R)",
    "PREMIUM_BACKSTOP": "HARD_STOP_LOSS (premium backstop)", "INVALIDATED": "HARD_STOP_LOSS (plan invalidation level)",
    "TARGET": "TARGET", "TARGET1": "TARGET", "TARGET2": "TARGET", "FIRST_TARGET": "TARGET",
    "WEAKENING": "CONTINUATION_DETERIORATION (Confirmation Engine)",
    "MAX_LOSS_EMERGENCY": "MAX_LOSS / RISK LIMIT", "DAILY_LOSS_LIMIT": "MAX_LOSS / RISK LIMIT",
    "HARD_FLAT": "RISK_LIMIT (hard flat time)", "TIME_STOP": "MAX_HOLDING_TIME (strategy time stop)",
    "STOPPED_BY_OWNER": "MANUAL", "STOP_FLATTEN": "MANUAL", "MANUAL": "MANUAL",
    "RECONCILED_FLAT": "TECHNICAL (broker reconciliation)",
}  # fmt: skip


def exit_class(reason: str) -> str:
    return EXIT_CLASS.get(str(reason), "UNEXPLAINED")


def _t(x: Any) -> dt.time:
    return dt.time.fromisoformat(str(x))


class Supervisor:
    def __init__(  # noqa: PLR0917
        self,
        cfg: Any,
        s: Settings,
        guard: RiskGuard,
        book: PaperBook,
        broker: Broker,
        store: Store | None,
        lot: int,
        alert: Callable[[dt.datetime, str, str], None],
    ) -> None:
        self.cfg, self.s, self.guard, self.book, self.broker, self.store = cfg, s, guard, book, broker, store
        self.lot, self.alert = lot, alert
        # the journal's mode comes from the broker that actually fills (owner 2026-12-14: paper AND live trades are
        # registered); before, every journal row was hard-coded PAPER — a LIVE fill would have been journalled as paper
        self.mode = str(getattr(broker, "mode", "PAPER"))
        self.fill_model = "PAPER_V1" if self.mode == "PAPER" else "BROKER_FILL"
        book.mode = self.mode
        self.error: str | None = None
        self.last_action: dict[str, Any] | None = None
        self.exit_attempts = 0
        self.dtme_cfg = merge_config(None)  # galadriel.dtme_config rows overlay these (Orchestrator)
        self.reports: Callable[[], Mapping[str, Mapping[str, Any]]] = dict  # the specialists' current reports
        self.day_ctx: Callable[[], Mapping[str, Any]] = dict  # gamma regime + India VIX expected range
        self.lock = threading.RLock()

    # -- entry ---------------------------------------------------------------------------------------
    def open_from(  # noqa: PLR0917
        self,
        order: Order,
        approval: Mapping[str, Any],
        decision: Mapping[str, Any],
        setup: Mapping[str, Any],
        reports: Mapping[str, Mapping[str, Any]],
        snapshot: Mapping[str, Any],
        q: Quote,
        now: dt.datetime,
    ) -> dict[str, Any] | None:
        """The broker-confirmed fill becomes the managed position with its approved plan."""
        if order.filled <= 0 or order.avg_price is None:
            return None
        p = decision.get("plan") or {}
        mg = dict(p.get("management") or {})
        lots = order.filled // self.lot
        entry = float(order.avg_price)
        fut = float(snapshot.get("price") or p.get("nifty_fut") or 0)
        delta = abs(float(p.get("delta") or q.delta or 0.5))
        spread = 0.0 if q.ask is None or q.bid is None else q.ask - q.bid
        cost_unit = self.guard.costs(entry, entry, order.filled, spread) / max(order.filled, 1)
        trade_id = f"T{now:%Y%m%d-%H%M%S}-{p.get('strategy')}"[:60]
        m = new_position_state(
            str(p["side"]),
            fut,
            float(mg.get("stop_fut") or p.get("invalidation") or fut),
            float(mg.get("t1_pts") or 0),
            mg.get("t2_pts"),
            lots,
            p.get("strategy"),
            breakeven_pts(cost_unit, spread, delta),
            mg.get("backstop_premium"),
        )
        pos = {
            "trade_id": trade_id,
            "symbol": order.symbol,
            "side": p["side"],
            "strike": p["strike"],
            "expiry": p.get("expiry"),
            "lots": lots,
            "units": order.filled,
            "lot": self.lot,
            "entry": entry,
            "stop": float(approval.get("stop") or p.get("stop_premium") or 0),
            "target": float(approval.get("target") or p.get("target_premium") or 0),
            "opened": now.isoformat(timespec="seconds"),
            "strategy": p.get("strategy"),
            "time_stop_min": p.get("time_stop_min") if self.s.time_stop else None,
            "paid_premium": p.get("paid_premium"),
            "invalidation": p.get("invalidation"),
            "entry_fut": fut,
            "thesis": setup.get("thesis") or "",
            "confidence": float(setup.get("confidence") or 0) / 100,
            "desks": decision.get("supporting_agents"),
            "management": mg,
            "mgmt": m,
            "delta": delta,
            # the previous rules on the same position, for comparison (the SHADOW arm in mode ACTIVE)
            "legacy": {"mgmt": copy.deepcopy(m), "lots": lots, "exits": [], "done": False},
            "approval_id": approval.get("approval_id"),
            "decision_id": decision.get("decision_id"),
            "snapshot_id": snapshot.get("id"),
            "order_id": order.order_id,
            "order_status": order.status,
            "thesis_status": "VALID",
            "last_action": "OPEN",
            "mark": entry,
            "unrealized": 0.0,
            "mae_pts": 0.0,
            "mfe_pts": 0.0,
            "reports_at_entry": {
                a: {"direction": r.get("direction"), "confidence": r.get("confidence")} for a, r in reports.items()
            },
            "setup_at_entry": {"direction": setup.get("direction"), "confidence": setup.get("confidence")},
        }
        self.book.open_position(pos)
        self._journal_entry(pos, decision, setup, approval, now)
        self.alert(
            now,
            "ENTRY",
            f"PAPER BUY {lots}×{int(float(p['strike']))}{p['side']} @ {entry:.2f} "
            f"({order.status}); index stop {pts(m['stop_fut'])}, T1 {pts(m['t1_fut'])}, "
            f"T2 {pts(m['t2_fut'])}",
        )
        return pos

    # -- every second --------------------------------------------------------------------------------
    def tick(self, now: dt.datetime, view: Mapping[str, Any] | None, fut: float | None, atr: float | None) -> None:
        with self.lock:
            self._tick(now, view, fut, atr)

    def _tick(self, now: dt.datetime, view: Mapping[str, Any] | None, fut: float | None, atr: float | None) -> None:
        pos = self.book.position
        bad = reconcile(pos, self.broker)
        if bad:
            if self.error != bad:
                self.alert(now, "RECONCILE", f"position mismatch: {bad} — no new entries")
            self.error = bad
            held = self.broker.positions()
            if pos is not None and pos.get("legs"):
                for lg in pos["legs"]:
                    lg["units"] = held.get(str(lg["symbol"]), 0)
                if not any(int(lg["units"]) for lg in pos["legs"]):
                    self.book.close(now, float(pos.get("mark") or pos["entry"]), "RECONCILED_FLAT", 0.0)
                    return
            elif pos is not None:
                pos["units"] = held.get(str(pos["symbol"]), 0)
                pos["lots"] = int(pos["units"]) // self.lot
                if pos["units"] <= 0:  # the broker holds nothing: the position is gone; record it closed
                    self.book.close(now, float(pos.get("mark") or pos["entry"]), "RECONCILED_FLAT", 0.0)
                    return
        else:
            self.error = None
        pos = self.book.position
        if pos is None or view is None:
            return
        if pos.get("structure"):
            tick_structure(self, pos, now, view)
            self.book.save()
            return
        if "mgmt" not in pos:  # a position opened before the supervisor existed: give it the plan's rules
            pos["mgmt"] = new_position_state(
                str(pos["side"]),
                float(pos.get("entry_fut") or fut or 0),
                float(pos.get("invalidation") or fut or 0),
                30.0,
                None,
                int(pos["lots"]),
                pos.get("strategy"),
                0.0,
                float(pos["entry"]) * (1 - float(self.cfg.opt.PREMIUM_STOP_PCT)),
            )
            pos.setdefault("trade_id", f"T{pos['opened']}"[:40])
        m = pos["mgmt"]
        q = quote_for(view, str(pos["side"]), float(pos["strike"]), now)
        fresh = q is not None and q.bid is not None and q.age_sec is not None and q.age_sec <= self.s.quote_max_age_sec
        bid = q.bid if fresh and q is not None else None
        if bid is not None:
            pos["mark"] = bid
            pos["unrealized"] = round((bid - float(pos["entry"])) * int(pos["units"]), 2)
            pos.pop("price_stale_sec", None)
        else:
            pos["price_stale_sec"] = None if q is None else q.age_sec
        if fut is not None:
            pos["last_fut"] = round(fut, 2)
        if fut is not None and m.get("entry_fut"):
            g = (fut - float(m["entry_fut"])) * (1 if m["side"] == "CE" else -1)
            pos["mae_pts"] = round(min(float(pos.get("mae_pts") or 0), g), 1)
            pos["mfe_pts"] = round(max(float(pos.get("mfe_pts") or 0), g), 1)
        hard = bid is not None and self.guard.daily_breached(self.book, float(pos["unrealized"]))
        opened = dt.datetime.fromisoformat(str(pos["opened"]))
        hard_flat = _t(self.cfg.exe.HARD_FLAT_TIME)
        cfg = self.dtme_cfg
        active = str(cfg.get("mode") or "ACTIVE") == "ACTIVE"
        ds = pos.get("dtme")
        if ds is None:
            ds = pos["dtme"] = new_dtme_state(float(m.get("entry_fut") or fut or 0), view, bid)
        delta = None if q is None or q.delta is None else float(q.delta)
        self._evaluate(pos, ds, view, now, atr, bid, fut, delta or pos.get("delta"))
        hold = (pos.get("management") or {}).get("style") == "HOLD_TO_CLOSE"
        dm = m if active and not hold else pos.setdefault("dtme_mgmt", copy.deepcopy(m))
        dec = dtme_decide(
            dm, ds, cfg, side=str(pos["side"]), fut=fut, bid=bid, atr=atr, now=now, hard_flat=hard_flat,
            lots=int(pos["lots"]), opened=opened, view=view, hard_loss=hard, time_stop_min=pos.get("time_stop_min"),
            paid_premium=pos.get("paid_premium"), target_premium=pos.get("target"), day_ctx=self.day_ctx(),
        )  # fmt: skip
        if dec.rejected_stop is not None:
            self._event(pos, "STOP_MODIFICATION_REJECTED", dec, now, {"proposed": dec.rejected_stop,
                                                                     "current": dm.get("stop_fut")})  # fmt: skip
        if hold:  # the tested ORB exit (tools/router_backtest.py R1): index stop, premium backstop, hard flat only
            act = hold_to_close(m, pos, fut, bid, now, hard_flat, hard)
            if dec.kind != "HOLD":
                self._event(pos, "SHADOW_RECOMMENDATION", dec, now)
        elif active:
            act = dec
            self._legacy_shadow(pos, fut, bid, atr, now, opened, hard_flat, hard)
        else:
            if hard:
                la = Action("CLOSE", "DAILY_LOSS_LIMIT")
            else:
                la = step(m, fut, bid, atr, now, hard_flat, int(pos["lots"]), opened, pos.get("time_stop_min"),
                          pos.get("paid_premium"), pos.get("target"))  # fmt: skip
            n = int(pos["lots"]) // 2 if la.kind == "PARTIAL_EXIT" else int(pos["lots"])
            act = Decision(la.kind, la.reason, la.stop_fut, lots=n)
            if dec.kind != "HOLD":
                self._event(pos, "SHADOW_RECOMMENDATION", dec, now)
        if pos.get("exit_pending") and act.kind not in ("CLOSE", "PARTIAL_EXIT"):
            act = Decision("CLOSE", str(pos["exit_pending"]), lots=int(pos["lots"]))  # a decided exit is finished first
        self.last_action = {"ts": now.isoformat(timespec="seconds"), "kind": act.kind, "reason": act.reason}
        pos["last_action"] = act.kind
        pos["last_decision"] = {"ts": now.isoformat(timespec="seconds"), **act.as_dict()}
        if act.kind == "PROTECT":
            self._event(pos, "TRAILING_STOP_UPDATED", act, now)
            self._protect(pos, Action("PROTECT", act.reason, act.stop_fut), now)
        elif act.kind == "PARTIAL_EXIT":
            self._sell(pos, min(int(act.lots), int(pos["lots"]) - 1), act.reason, q if fresh else None, now,
                       partial=True, decision=act)  # fmt: skip
        elif act.kind == "CLOSE":
            self._sell(pos, int(pos["lots"]), act.reason, q if fresh else None, now, decision=act)
        else:
            self._held(pos, now)
        self.book.save()

    # -- the Dynamic Trade Management Engine around the position ---------------------------------------------
    def _evaluate(self, pos: dict[str, Any], ds: dict[str, Any], view: Mapping[str, Any], now: dt.datetime,  # noqa: PLR0917
                  atr: float | None, bid: float | None, fut: float | None, delta: Any) -> None:  # fmt: skip
        """Continuation analysis: periodic (``eval_sec``) and at once on a newly closed bar (structure events)."""
        bars = view.get("bars") or []
        closed = [b for b in bars if not b.get("forming")]
        last_bar = str(closed[-1].get("t")) if closed else None
        due = ds.get("last_eval") is None or last_bar != ds.get("last_bar")
        if not due:
            age = (now - dt.datetime.fromisoformat(str(ds["last_eval"]))).total_seconds()
            due = age >= float(self.dtme_cfg["eval_sec"])
        if not due:
            return
        ds["last_bar"] = last_bar
        try:
            res = continuation(str(pos["side"]), view, pos["mgmt"], ds, self.dtme_cfg, now, atr, self.reports(), bid,
                               fut, None if delta is None else float(delta))  # fmt: skip
        except Exception:  # analysis must never stop the deterministic stops
            log.exception("continuation analysis failed; deterministic management continues")
            return
        for ev in res["events"]:
            self._event(pos, ev, None, now)

    def _held(self, pos: dict[str, Any], now: dt.datetime) -> None:
        ds = pos.get("dtme") or {}
        last = ds.get("last_held_report")
        if last is None or (now - dt.datetime.fromisoformat(str(last))).total_seconds() >= float(
            self.dtme_cfg["held_report_every_sec"]
        ):
            ds["last_held_report"] = now.isoformat(timespec="seconds")
            self._event(pos, "POSITION_HELD", None, now)

    def _audit(self, pos: Mapping[str, Any], act: Decision, now: dt.datetime) -> dict[str, Any]:
        """The structured explanation of a partial or full exit (brief §13)."""
        ds = pos.get("dtme") or {}
        c = ds.get("components") or {}
        return {
            "trade_id": pos["trade_id"], "action": act.kind, "direction": "LONG" if pos["side"] == "CE" else "SHORT",
            "lots": act.lots, "continuation_score": ds.get("score"), "band": ds.get("band"),
            "coverage": ds.get("coverage"), "price_action": ds.get("structure"),
            "orderflow": (c.get("orderflow") or {}).get("label"), "delta": (c.get("delta_cvd") or {}).get("label"),
            "volume_profile": (c.get("volume_profile") or {}).get("label"),
            "options": (c.get("options") or {}).get("label"), "warnings": list(ds.get("warnings") or []),
            "triggered_exit_rule": act.reason, "exit_class": exit_class(act.reason), "conditions": list(act.triggered),
            "structure_engine": ds.get("exit_engine"), "structure5": {k: (ds.get("structure5") or {}).get(k) for k in
                                                                       ("state", "pattern", "protective", "exit_level",
                                                                        "bars5")},
            "stop_overshoot_pts": None if pos.get("last_fut") is None or (pos.get("mgmt") or {}).get("stop_fut") is None
            or act.reason not in ("STOP", "BREAKEVEN_STOP", "TRAIL") else round(
                (float(pos["last_fut"]) - float(pos["mgmt"]["stop_fut"])) * (1 if pos["side"] == "PE" else -1), 2),
            "fut": pos.get("last_fut"), "entry_fut": (pos.get("mgmt") or {}).get("entry_fut"),
            "stop_fut": (pos.get("mgmt") or {}).get("stop_fut"), "mfe_pts": pos.get("mfe_pts"),
            "mae_pts": pos.get("mae_pts"),
            "exit_authorized_by": "DYNAMIC_TRADE_MANAGEMENT_ENGINE"
            if str(self.dtme_cfg.get("mode")) == "ACTIVE" else "POSITION_RULES",
            "risk_validation": "EMERGENCY" if act.emergency else "APPROVED",
            "timestamp": now.isoformat(timespec="seconds"),
        }  # fmt: skip

    def _event(self, pos: dict[str, Any], event: str, act: Decision | None, now: dt.datetime,
               extra: Mapping[str, Any] | None = None) -> None:  # fmt: skip
        ds = pos.get("dtme") or {}
        seq = int(pos.get("dtme_seq") or 0) + 1
        pos["dtme_seq"] = seq
        row = {
            "trade_id": pos["trade_id"], "mode": self.mode, "seq": seq, "ts": now.isoformat(timespec="seconds"),
            "event": event, "action": None if act is None else act.kind, "reason": None if act is None else act.reason,
            "continuation_score": ds.get("score"), "band": ds.get("band"), "structure": ds.get("structure"),
            "components": {k: v.get("score") for k, v in (ds.get("components") or {}).items()},
            "stop_fut": (pos.get("mgmt") or {}).get("stop_fut"), "lots": int(pos.get("lots") or 0),
            "detail": dict(extra or {}), "decision_key": f"{pos['trade_id']}:{seq}",
        }  # fmt: skip
        self.book.log({**row, "event": "DTME", "dtme_event": event})
        ev = ds.setdefault("events", [])
        ev.append({k: row[k] for k in ("ts", "event", "action", "reason", "continuation_score", "band")})
        del ev[:-30]
        if self.store is not None:
            self.store.put("trade_management_events", row, now)

    def _legacy_shadow(self, pos: dict[str, Any], fut: float | None, bid: float | None, atr: float | None,  # noqa: PLR0917
                       now: dt.datetime, opened: dt.datetime, hard_flat: dt.time, hard: bool) -> None:  # fmt: skip
        """The previous rules on a copy of the position: where they would have exited (at the bid)."""
        lg = pos.get("legacy")
        if not lg or lg.get("done") or bid is None:
            return
        lots = int(lg["lots"])
        a = Action("CLOSE", "DAILY_LOSS_LIMIT") if hard else step(
            lg["mgmt"], fut, bid, atr, now, hard_flat, lots, opened, pos.get("time_stop_min"),
            pos.get("paid_premium"), pos.get("target"))  # fmt: skip
        if a.kind == "PARTIAL_EXIT" and lots >= 2:
            n = lots // 2
            lg["exits"].append({"ts": now.isoformat(timespec="seconds"), "lots": n, "price": bid, "reason": a.reason})
            lg["lots"] = lots - n
        elif a.kind == "CLOSE":
            lg["exits"].append({"ts": now.isoformat(timespec="seconds"), "lots": lots, "price": bid,
                                "reason": a.reason})  # fmt: skip
            lg["lots"], lg["done"] = 0, True

    def _compare(self, pos: Mapping[str, Any], exit_price: float, now: dt.datetime) -> dict[str, Any] | None:
        lg = pos.get("legacy")
        if not lg:
            return None
        exits = list(lg.get("exits") or [])
        if int(lg.get("lots") or 0) > 0:  # still open under the old rules when this trade ended: marked here
            exits.append({"ts": now.isoformat(timespec="seconds"), "lots": int(lg["lots"]), "price": exit_price,
                          "reason": "OPEN_AT_DTME_EXIT"})  # fmt: skip
        entry = float(pos["entry"])
        pnl = 0.0
        for e in exits:
            units = int(e["lots"]) * self.lot
            pnl += (float(e["price"]) - entry) * units - self.guard.costs(entry, float(e["price"]), units, 0.0)
        return {"exits": exits, "pnl": round(pnl, 2),
                "last_exit_ts": exits[-1]["ts"] if exits else None}  # fmt: skip

    def _protect(self, pos: dict[str, Any], act: Action, now: dt.datetime) -> None:
        m = pos["mgmt"]
        up = 1 if m["side"] == "CE" else -1
        if act.stop_fut is not None and (act.stop_fut - float(m["stop_fut0"])) * up < 0:
            return  # never beyond the original approved risk boundary
        self.book.log(
            {
                "ts": now.isoformat(timespec="seconds"),
                "event": "STOP_MOVED",
                "stop_fut": act.stop_fut,
                "reason": act.reason,
            }
        )
        if self.store is not None:
            j = self.store.journal_for(now)
            j.stop(
                str(pos["trade_id"]),
                self.mode,
                now,
                float(act.stop_fut or 0),
                f"Stop to Nifty {pts(float(act.stop_fut or 0))} ({act.reason.lower()}).",
            )
            self.store.position_state(pos, now)

    def _sell(
        self, pos: dict[str, Any], lots: int, reason: str, q: Quote | None, now: dt.datetime, *,
        partial: bool | None = None, decision: Decision | None = None,
    ) -> None:  # fmt: skip
        """Sell ``lots``; the position changes only by what the broker reports FILLED. A partial fill of a full
        exit books what filled, keeps EXIT_PENDING and retries the rest (new attempt key: never a duplicate)."""
        with self.lock:
            self._sell_locked(pos, lots, reason, q, now, partial=partial, decision=decision)

    def _sell_locked(
        self, pos: dict[str, Any], lots: int, reason: str, q: Quote | None, now: dt.datetime, *,
        partial: bool | None = None, decision: Decision | None = None,
    ) -> None:  # fmt: skip
        if lots <= 0 or self.book.position is not pos:
            return
        part = reason == "TARGET1" if partial is None else partial
        tag = ("T1" if reason == "TARGET1" else "PART") if part else "EXIT"
        seq = int(pos.get("order_seq") or 0) + 1  # every sell order of this trade has its own key, never reused
        pos["order_seq"] = seq
        key = f"{pos['trade_id']}:{tag}:{seq}"
        o = self.broker.place(key, str(pos["symbol"]), "SELL", lots * self.lot, self.lot, q, now)
        if o.filled <= 0 or o.avg_price is None:
            self.exit_attempts += 1  # the next try is a new order (this one was refused, nothing filled)
            if tag == "EXIT":
                pos["exit_pending"] = reason
                pos["mgmt"]["state"] = "EXIT_PENDING"
            if self.exit_attempts in (1, 10, 60):
                self.alert(now, "EXIT_PENDING", f"{reason}: sell refused ({o.reason}); retrying every second")
            return
        self.exit_attempts = 0
        # PAPER fills already cross the spread (buy at the ask, sell at the bid): the fees only, no second spread
        # charge — as the straddle legs and the comparison arm already did (audit 2026-12-12, finding M3)
        cost = self.guard.costs(float(pos["entry"]), float(o.avg_price), o.filled, 0.0)
        sold = o.filled // self.lot
        dec = decision or Decision("PARTIAL_EXIT" if part else "CLOSE", reason, lots=lots)
        audit = {**self._audit(pos, dec, now), "filled_lots": sold, "fill_price": float(o.avg_price),
                 "order_id": o.order_id}  # fmt: skip
        if sold < int(pos["lots"]):  # a partial booking, or a full exit that filled only partly
            part_row = self.book.scale_out(now, float(o.avg_price), sold, self.lot, cost, reason)
            pos["realized"] = round(float(pos.get("realized") or 0) + float(part_row["pnl"]), 2)
            pos.setdefault("partial_exits", []).append({"ts": now.isoformat(timespec="seconds"), "lots": sold,
                                                        "price": float(o.avg_price), "reason": reason})  # fmt: skip
            self.book.log({"event": "DTME_AUDIT", **audit})
            self._event(pos, "PARTIAL_PROFIT_BOOKED" if part else "FULL_EXIT_TRIGGERED", dec, now, audit)
            if not part:
                pos["exit_pending"] = reason  # the rest goes on the next tick, as a new order
                pos["mgmt"]["state"] = "EXIT_PENDING"
            self.alert(
                now,
                "PARTIAL_EXIT",
                f"PAPER SELL {sold}×{int(float(pos['strike']))}{pos['side']} @ "
                f"{o.avg_price:.2f} ({reason}); {pos['lots']} lot(s) remain, stop "
                f"{pts(float(pos['mgmt']['stop_fut']))}",
            )
            if self.store is not None:
                self.store.journal_for(now).scale_out(
                    str(pos["trade_id"]),
                    self.mode,
                    now,
                    sold,
                    float(o.avg_price),
                    f"Sold {sold} of {sold + int(pos['lots'])} lots at {inr(float(o.avg_price))} ({reason.lower()}); "
                    f"the rest runs with the stop at Nifty {pts(float(pos['mgmt']['stop_fut']))}.",
                )
                self.store.position_state(pos, now)
            return
        self.book.log({"event": "DTME_AUDIT", **audit})
        self._event(pos, "STRUCTURAL_INVALIDATION" if reason == "STRUCTURAL_INVALIDATION" else "FULL_EXIT_TRIGGERED",
                    dec, now, audit)  # fmt: skip
        cmp = self._compare(pos, float(o.avg_price), now)
        if cmp is not None:
            self.book.log({"event": "DTME_COMPARE", "ts": now.isoformat(timespec="seconds"),
                           "trade_id": pos["trade_id"], "legacy": cmp})  # fmt: skip
        total_lots = int(pos.get("mgmt", {}).get("lots0") or pos["lots"])
        trade = self.book.close(now, float(o.avg_price), reason, cost)
        pnl_total = round(float(pos.get("realized") or 0) + float(trade["pnl"]), 2)
        self.alert(
            now,
            "EXIT",
            f"PAPER SELL {sold}×{int(float(pos['strike']))}{pos['side']} @ {o.avg_price:.2f} "
            f"({reason}), trade P&L {inr(pnl_total)}",
        )
        if self.store is not None:
            self._journal_exit(pos, trade, reason, pnl_total, total_lots, now)

    # -- journal ---------------------------------------------------------------------------------------
    def _journal_entry(
        self,
        pos: Mapping[str, Any],
        decision: Mapping[str, Any],
        setup: Mapping[str, Any],
        approval: Mapping[str, Any],
        now: dt.datetime,
    ) -> None:
        if self.store is None:
            return
        m = pos["mgmt"]
        expiry = pos.get("expiry") or now.date().isoformat()
        trade = {
            "trade_id": pos["trade_id"],
            "mode": self.mode,
            "fill_model": self.fill_model,
            "trade_group_id": pos["trade_id"],
            "session_date": now.date(),
            "session_type": "NORMAL",
            "strategy_id": str(pos.get("strategy")),
            "strategy_version": 1,
            "decision_id": str(decision.get("decision_id")),
            "symbol": pos["symbol"],
            "option_type": pos["side"],
            "strike": pos["strike"],
            "expiry": str(expiry)[:10],
            "lots": pos["lots"],
            "lot_size": self.lot,
            "quantity": pos["units"],
            "entry_ts": now,
            "entry_price": pos["entry"],
            "entry_ref_price": decision.get("plan", {}).get("entry_premium"),
            "stop_underlying": m["stop_fut"],
            "stop_premium": pos["stop"],
            "target_t1": m["t1_fut"],
            "scale_out_r": None,
            "risk_per_lot": round((float(pos["entry"]) - float(pos["stop"])) * self.lot, 2),
        }
        reasons = {
            "entry_reason": " ".join(str(x) for x in decision.get("reasoning") or [])[:500] or "orchestrator",
            "scores_entry": {
                "consensus": decision.get("consensus_score"),
                "setup": dict(setup),
                "approval": {k: approval.get(k) for k in ("approval_id", "lots", "limits")},
            },
            "regime_entry": {"market_bias": decision.get("market_bias")},
        }
        desc = (
            f"Bought {float(pos['strike']):g} {pos['side']} ×{pos['lots']} at {inr(float(pos['entry']))} "
            f"({pos.get('strategy')}). Index stop {pts(m['stop_fut'])}, T1 {pts(m['t1_fut'])}, T2 {pts(m['t2_fut'])}."
        )
        try:
            j = self.store.journal_for(now)
            j.entry(trade, reasons, desc)
            j.stop(
                str(pos["trade_id"]),
                self.mode,
                now,
                float(m["stop_fut"]),
                f"Stop set at Nifty {pts(m['stop_fut'])} (premium backstop {inr(float(m['backstop_premium'] or 0))}).",
                first=True,
            )
        except Exception:
            log.exception("journal entry")
        self.store.position_state(pos, now)

    def _journal_exit(  # noqa: PLR0917
        self,
        pos: Mapping[str, Any],
        trade: Mapping[str, Any],
        reason: str,
        pnl_total: float,
        lots0: int,
        now: dt.datetime,
    ) -> None:
        assert self.store is not None
        risk_lot = (float(pos["entry"]) - float(pos["stop"])) * self.lot
        r_mult = round(pnl_total / (risk_lot * max(lots0, 1)), 2) if risk_lot > 0 else None
        try:
            j = self.store.journal_for(now)
            j.exit(
                str(pos["trade_id"]),
                self.mode,
                now,
                int(trade["lots"]),
                float(trade["exit"]),
                reason,
                {
                    "fees": trade.get("costs"),
                    "gross_pnl": round(pnl_total + float(trade.get("costs") or 0), 2),
                    "net_pnl": pnl_total,
                    "r_multiple": r_mult,
                },
                f"Sold {trade['lots']} lots at {inr(float(trade['exit']))} ({reason}). Trade {inr(pnl_total)}.",
            )
        except Exception:
            log.exception("journal exit")
        self.store.position_state(pos, now, {"closed": now.isoformat(), "reason": reason, "pnl_total": pnl_total})
        held = (now - dt.datetime.fromisoformat(str(pos["opened"]))).total_seconds() / 60
        self.store.put(
            "trading_memory",
            {
                "kind": "TRADE_OUTCOME",
                "strategy_id": pos.get("strategy"),
                "source": "position supervisor",
                "relevance": "HIGH" if pnl_total < 0 else "MEDIUM",
                "trade_id": pos["trade_id"],
                "text": (
                    f"{pos.get('strategy')} {pos['side']}: {reason} after {held:.0f} min, {inr(pnl_total)}"
                    f"{'' if r_mult is None else f' ({r_mult:+.2f}R)'}; MAE {pos.get('mae_pts')} pts, "
                    f"MFE {pos.get('mfe_pts')} pts"
                ),
                "body": {"mae_pts": pos.get("mae_pts"), "mfe_pts": pos.get("mfe_pts"), "held_min": round(held, 1)},
            },
            now,
        )
        want = "LONG" if pos["side"] == "CE" else "SHORT"
        calls = {**dict(pos.get("reports_at_entry") or {}), "strategies": dict(pos.get("setup_at_entry") or {})}
        for agent, c in calls.items():
            d = c.get("direction")
            self.store.put(
                "agent_performance",
                {
                    "trade_id": pos["trade_id"],
                    "agent": agent,
                    "ts": now.isoformat(),
                    "direction": d,
                    "confidence": c.get("confidence"),
                    "trade_side": pos["side"],
                    "agreed": None if d in (None, "NEUTRAL") else d == want,
                    "outcome_r": r_mult,
                    "net_pnl": pnl_total,
                    "mae_pts": pos.get("mae_pts"),
                    "mfe_pts": pos.get("mfe_pts"),
                    "held_min": round(held, 1),
                    "exit_reason": reason,
                },
                now,
            )


# -- two-leg (straddle) positions: opened from two confirmed fills, managed on the pair's combined bid
#    (agents/straddle.py ``step_structure``), closed leg by leg through the broker


def _leg_quotes(view: Mapping[str, Any], pos: Mapping[str, Any], now: dt.datetime) -> dict[str, Quote | None]:
    return {str(lg["side"]): quote_for(view, str(lg["side"]), float(lg["strike"]), now) for lg in pos["legs"]}


def hold_to_close(  # noqa: PLR0917
    m: Mapping[str, Any],
    pos: Mapping[str, Any],
    fut: float | None,
    bid: float | None,
    now: dt.datetime,
    hard_flat: dt.time,
    hard_loss: bool,
) -> Decision:
    """HOLD_TO_CLOSE management (the confirmed ORB, agents/orb.py): out only at the index stop (the other side of the
    opening range), the premium backstop, the daily loss limit or the hard flat — no partial, no trail, no time stop.
    That is the exit the out-of-sample test measured (R1: PF 1.23 on 2023-01 … 2026-12; the managed exits R4 / R5 were
    worse on train). The trade-management engine still runs beside it and its recommendations are logged."""
    lots = int(pos.get("lots") or 0)
    if hard_loss:
        return Decision("CLOSE", "DAILY_LOSS_LIMIT", lots=lots)
    if now.time() >= hard_flat:
        return Decision("CLOSE", "HARD_FLAT", lots=lots)
    stop = m.get("stop_fut")
    if fut is not None and stop is not None:
        up = str(pos.get("side")) == "CE"
        if (up and fut <= float(stop)) or (not up and fut >= float(stop)):
            return Decision("CLOSE", "INDEX_STOP", lots=lots)
    back = (pos.get("management") or {}).get("backstop_premium")
    if bid is not None and back is not None and bid <= float(back):
        return Decision("CLOSE", "PREMIUM_BACKSTOP", lots=lots)
    return Decision("HOLD", "HOLD_TO_CLOSE", lots=0)


def open_structure(  # noqa: PLR0917
    sup: Supervisor,
    orders: Mapping[str, Order],
    approval: Mapping[str, Any],
    decision: Mapping[str, Any],
    setup: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    quotes: Mapping[str, Quote],
    now: dt.datetime,
) -> dict[str, Any] | None:
    """Both legs confirmed with the same units become one managed structure."""
    units = min(o.filled for o in orders.values())
    if units <= 0:
        return None
    p = decision.get("plan") or {}
    mg = dict(p.get("management") or {})
    legs = []
    for side in ("CE", "PE"):
        o = orders[side]
        legs.append(
            {
                "side": side,
                "strike": p["strike"],
                "symbol": o.symbol,
                "units": units,
                "entry": float(o.avg_price or 0),
                "order_id": o.order_id,
            }
        )
    entry = sum(float(lg["entry"]) for lg in legs)
    cost_unit = sum(sup.guard.costs(float(lg["entry"]), float(lg["entry"]), units, 0.0) for lg in legs) / max(
        units, 1
    ) + sum(max(0.0, (q.ask or 0) - (q.bid or 0)) for q in quotes.values())
    lots = units // sup.lot
    stop = entry * (1 - float(mg.get("sl_frac") or 0.2))
    trade_id = f"T{now:%Y%m%d-%H%M%S}-straddle"
    m = {
        "entry": round(entry, 2),
        "stop": round(stop, 2),
        "stop0": round(stop, 2),
        "best": round(entry, 2),
        "tp_frac": mg.get("tp_frac", 0.3),
        "be_frac": mg.get("be_frac", 0.15),
        "trail_frac": mg.get("trail_frac", 0.1),
        "time_stop_min": mg.get("time_stop_min", 30) if sup.s.time_stop else None,
        "paid_frac": mg.get("paid_frac", 0.1),
        "cost_unit": round(cost_unit, 2),
        "be_done": False,
        "state": "OPEN",
    }
    pos = {
        "trade_id": trade_id,
        "structure": "STRADDLE",
        "legs": legs,
        "side": "BOTH",
        "strike": p["strike"],
        "symbol": "+".join(str(lg["symbol"]) for lg in legs),
        "expiry": p.get("expiry"),
        "lots": lots,
        "units": units,
        "lot": sup.lot,
        "entry": round(entry, 2),
        "stop": round(stop, 2),
        "target": round(entry * (1 + float(m["tp_frac"])), 2),
        "opened": now.isoformat(timespec="seconds"),
        "strategy": p.get("strategy"),
        "time_stop_min": m["time_stop_min"],
        "entry_fut": snapshot.get("price"),
        "thesis": setup.get("thesis") or "",
        "confidence": float(setup.get("confidence") or 0) / 100,
        "management": mg,
        "smgmt": m,
        "approval_id": approval.get("approval_id"),
        "decision_id": decision.get("decision_id"),
        "snapshot_id": snapshot.get("id"),
        "thesis_status": "VALID",
        "last_action": "OPEN",
        "mark": entry,
        "unrealized": 0.0,
        "capital_split": (approval.get("detail") or {}).get("capital_split"),
    }
    sup.book.open_position(pos)
    sup.alert(
        now,
        "ENTRY",
        f"PAPER BUY STRADDLE {lots}×{int(float(p['strike']))} CE+PE @ {entry:.2f} "
        f"(CE {legs[0]['entry']:.2f} + PE {legs[1]['entry']:.2f}); stop {stop:.2f}, "
        f"target {pos['target']:.2f}",
    )
    if sup.store is not None:
        for lg in legs:
            try:
                sup.store.journal_for(now).entry(
                    {
                        "trade_id": f"{trade_id}-{lg['side']}",
                        "mode": sup.mode,
                        "fill_model": sup.fill_model,
                        "trade_group_id": trade_id,
                        "session_date": now.date(),
                        "session_type": "NORMAL",
                        "strategy_id": str(p.get("strategy")),
                        "strategy_version": 1,
                        "decision_id": str(decision.get("decision_id")),
                        "symbol": lg["symbol"],
                        "option_type": lg["side"],
                        "strike": lg["strike"],
                        "expiry": str(p.get("expiry") or now.date().isoformat())[:10],
                        "lots": lots,
                        "lot_size": sup.lot,
                        "quantity": units,
                        "entry_ts": now,
                        "entry_price": lg["entry"],
                        "stop_premium": None,
                        "target_t1": None,
                    },
                    {
                        "entry_reason": "long straddle (two legs, one structure)",
                        "scores_entry": {"setup": dict(setup), "approval": approval.get("approval_id")},
                        "regime_entry": {"market_bias": decision.get("market_bias")},
                    },
                    f"Bought {float(lg['strike']):g} {lg['side']} ×{lots} at {inr(float(lg['entry']))} (straddle leg).",
                )
            except Exception:
                log.exception("journal straddle entry")
        sup.store.position_state({**pos, "side": None, "mgmt": {"state": "OPEN"}}, now)
    return pos


def tick_structure(self: Supervisor, pos: dict[str, Any], now: dt.datetime, view: Mapping[str, Any]) -> None:
    qs = _leg_quotes(view, pos, now)
    m = pos["smgmt"]
    bids = [
        q.bid if q is not None and q.age_sec is not None and q.age_sec <= self.s.quote_max_age_sec else None
        for q in qs.values()
    ]
    comb = None if any(b is None for b in bids) else float(sum(b for b in bids if b is not None))
    if comb is not None:
        pos["mark"] = round(comb, 2)
        pos["unrealized"] = round((comb - float(pos["entry"])) * int(pos["units"]), 2)
    if comb is not None and self.guard.daily_breached(self.book, float(pos["unrealized"])):
        act, why = "CLOSE", "DAILY_LOSS_LIMIT"
    else:
        act, why = step_structure(
            m, comb, now, _t(self.cfg.exe.HARD_FLAT_TIME), dt.datetime.fromisoformat(str(pos["opened"]))
        )
    if pos.get("exit_pending"):
        act, why = "CLOSE", str(pos["exit_pending"])
    self.last_action = {"ts": now.isoformat(timespec="seconds"), "kind": act, "reason": why}
    pos["last_action"] = act
    if act == "PROTECT":
        pos["stop"] = m["stop"]
        m["state"] = "PROTECTING"
        self.book.log(
            {"ts": now.isoformat(timespec="seconds"), "event": "STOP_MOVED", "stop": m["stop"], "reason": why}
        )
    elif act == "CLOSE":
        sell_structure(self, pos, why, qs, now)
    elif m.get("state") == "OPEN":
        m["state"] = "HOLDING"


def sell_structure(
    self: Supervisor, pos: dict[str, Any], reason: str, qs: Mapping[str, Quote | None], now: dt.datetime
) -> None:
    """Sell every leg still held; the position closes when both are out (an exit refused for one leg stays
    EXIT_PENDING for that leg and is retried every second)."""
    for lg in pos["legs"]:
        if int(lg.get("units") or 0) <= 0:
            continue
        q = qs.get(str(lg["side"]))
        seq = int(pos.get("order_seq") or 0) + 1  # a fresh key per order: a partly filled leg never reuses one
        pos["order_seq"] = seq
        key = f"{pos['trade_id']}:EXIT:{lg['side']}:{seq}"
        o = self.broker.place(key, str(lg["symbol"]), "SELL", int(lg["units"]), self.lot, q, now)
        if o.filled > 0 and o.avg_price is not None:
            lg["exit"] = float(o.avg_price)
            lg["sold"] = int(lg.get("sold") or 0) + o.filled
            lg["units"] = int(lg["units"]) - o.filled
        else:
            self.exit_attempts += 1
    if any(int(lg.get("units") or 0) > 0 for lg in pos["legs"]):
        pos["exit_pending"] = reason
        pos["smgmt"]["state"] = "EXIT_PENDING"
        if self.exit_attempts in (1, 10, 60):
            self.alert(now, "EXIT_PENDING", f"{reason}: a straddle leg could not be sold yet; retrying every second")
        return
    self.exit_attempts = 0
    exit_px = sum(float(lg.get("exit") or 0) for lg in pos["legs"])
    units = int(pos["units"])
    cost = sum(self.guard.costs(float(lg["entry"]), float(lg.get("exit") or 0), units, 0.0) for lg in pos["legs"])
    pos["units"] = units  # book.close uses the per-leg units and the combined prices
    trade = self.book.close(now, exit_px, reason, cost)
    self.alert(
        now, "EXIT", f"PAPER SELL STRADDLE {pos['lots']}× @ {exit_px:.2f} ({reason}), P&L {inr(float(trade['pnl']))}"
    )
    if self.store is not None:
        for lg in pos["legs"]:
            try:
                gross = (float(lg.get("exit") or 0) - float(lg["entry"])) * units
                self.store.journal_for(now).exit(
                    f"{pos['trade_id']}-{lg['side']}",
                    self.mode,
                    now,
                    int(pos["lots"]),
                    float(lg.get("exit") or 0),
                    reason,
                    {"gross_pnl": round(gross, 2)},
                    f"Sold the {lg['side']} leg at {inr(float(lg.get('exit') or 0))} ({reason}).",
                )
            except Exception:
                log.exception("journal straddle exit")
        self.store.position_state(
            {**pos, "side": None, "mgmt": {"state": "CLOSED"}},
            now,
            {"closed": now.isoformat(), "reason": reason, "pnl_total": trade["pnl"]},
        )
