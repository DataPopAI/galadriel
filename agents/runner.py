"""The agent service (``python -m agents.runner``, unit ``galadriel-agents``).

Two threads:
* the code loop, every ``loop_sec``: reads the live view, enforces the open position's stop / target /
  hard-flat / daily-loss limit, applies approved decisions, writes ``agents_view.json`` for the dashboard;
* the agent thread: asks the five desk agents for briefs when due (in parallel), then the Execution agent
  when due, and hands its decision to the code loop. A slow or failed model call never delays a stop.

Trading is armed by the owner's START and disarmed by STOP (``galadriel.engine_commands``, newest wins).
Disarmed: no model is called and no entry is made; an open PAPER position stays under its code stop.
"""

from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import json
import logging
import os
import queue
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agents.desks import DeskAgent
from agents.execution import ExecutionAgent
from agents.facts import DESKS, desk_facts, near_atm_quotes
from agents.llm import CostMeter, LlmGate, client_from_env
from agents.plans import trade_plans
from agents.prompts import strategy_cards
from agents.risk import PaperBook, RiskGuard, quote_for
from agents.settings import Settings
from engine.mem.lessons import weekend_lessons
from engine.plumbing.clock import IST
from engine.plumbing.live_view import failed_desks, read_live_view
from engine.plumbing.paths import state_dir
from engine.risk.regime import regime_size_mult
from engine.strat.registry import load_registry
from engine.strat.runner_exit import runner_start, scale_lots

__all__ = ["AgentRuntime", "agents_dir", "agents_view_path", "main", "read_armed"]

log = logging.getLogger("galadriel.agents")

CLOSE_GRACE_MIN = 16
REPO = Path(__file__).resolve().parents[1]


def agents_dir() -> Path:
    p = state_dir() / "agents"
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


def agents_view_path() -> Path:
    return agents_dir() / "agents_view.json"


def read_armed() -> bool:
    """START arms trading, STOP disarms it: the newest of the two in the owner's command queue."""
    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        return False
    try:
        import psycopg  # noqa: PLC0415

        with psycopg.connect(dsn, autocommit=True, connect_timeout=3) as conn:
            row = conn.execute(
                "SELECT command FROM galadriel.engine_commands WHERE command IN ('START','STOP') "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
    except Exception:
        log.warning("command queue unreadable: trading treated as stopped")
        return False
    return bool(row and row[0] == "START")


def _hours(cfg: Any) -> tuple[dt.time, dt.time]:
    """Index options trade 09:15-15:30 (Options §2.4, CHAIN_POLL_WINDOW)."""
    a, b = (dt.time.fromisoformat(x) for x in cfg.opt.CHAIN_POLL_WINDOW)
    return a, b


BRIEF_GRACE_SEC = 180.0  # a brief may lag its brief_every_sec cycle by a slow model call, never more


def brief_age(b: Mapping[str, Any], now: dt.datetime) -> float:
    try:
        return (now - dt.datetime.fromisoformat(str(b.get("ts")))).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


class AgentRuntime:
    """Everything except the clock and the files: tests drive ``tick`` and ``think`` directly."""

    def __init__(self, cfg: Any, s: Settings, gate: LlmGate, book: PaperBook, lot: int = 65):
        self.cfg, self.s, self.gate, self.book, self.lot = cfg, s, gate, book, lot
        self.reg = load_registry(float(cfg.exe.MIN_TIME_STOP_MIN), float(cfg.exe.MIN_TARGET_PTS))
        cards = strategy_cards(self.reg)
        self.desks = {d: DeskAgent(d, gate, s, cards if d == "strategies" else "") for d in DESKS}
        self.exe = ExecutionAgent(gate, s)
        self.guard = RiskGuard(cfg, s, lot)
        self.pool = cf.ThreadPoolExecutor(max_workers=len(DESKS), thread_name_prefix="desk")
        self.decisions: queue.Queue[dict[str, Any]] = queue.Queue()
        self.recent: list[dict[str, Any]] = []  # decisions + risk verdicts (Memory desk, dashboard)
        self.view: dict[str, Any] | None = None
        self.armed = False
        self.t_open, self.t_close = _hours(cfg)
        self.lock = threading.Lock()
        self.alerts: list[dict[str, Any]] = []

    # -- facts -------------------------------------------------------------------------------------
    def price(self) -> float | None:
        v = self.view or {}
        p = (v.get("orderbook") or {}).get("last_price") or (v.get("live") or {}).get("price")
        return None if p is None else float(p)

    def memory_facts(self) -> dict[str, Any]:
        st = self.book.st
        pos = self.book.position
        r = self.guard.rooms(self.book)
        return {
            "capital": round(float(st["capital"]), 2), "pnl_day": round(float(st["pnl_day"]), 2),
            "daily_loss_room": round(r.daily, 2), "trades_today": len(st["trades_today"]),
            "trades": st["trades_today"][-6:], "open_position_side": None if pos is None else pos["side"],
            "open_position": pos, "recent_decisions": [
                {k: x.get(k) for k in ("ts", "action", "strategy", "side", "strike", "confidence", "verdict", "thesis")}
                for x in self.recent[-6:]],
            "previous_sessions": [{k: p.get(k) for k in ("session_date", "high", "low", "close", "poc", "vah", "val")}
                                  for p in ((self.view or {}).get("previous") or [])[:2]],
            # the weekend review's lessons (engine/mem/review.py): evidence from replaying every past week
            "lessons": weekend_lessons(),
        }  # fmt: skip

    def exec_context(self, now: dt.datetime) -> dict[str, Any]:
        v = self.view or {}
        st = self.book.st
        r = self.guard.rooms(self.book)
        return {
            "nifty_fut": self.price(),
            "entry_window": self.guard.window(now, self.t_open, self.t_close) or "OPEN",
            "account": {"capital": round(float(st["capital"]), 2), "pnl_day": round(float(st["pnl_day"]), 2),
                        "daily_loss_room": round(r.daily, 2), "trades_today": len(st["trades_today"]),
                        "max_trades_day": self.s.max_trades_day, "lot_size": self.lot},
            "position": self.book.position,
            "trade_plans": trade_plans(v, self.reg, self.cfg, now),
            "options_near_atm": [{k: q.get(k) for k in ("strike", "type", "bid", "ask", "delta", "book")}
                                 for q in near_atm_quotes(v, 2, now) if q.get("ask")],
        }  # fmt: skip

    # -- the agent thread ----------------------------------------------------------------------------
    def data_health(self) -> dict[str, dict[str, Any]]:
        """Each desk's own input check, from the live view (owner 2026-12-04); every desk fails when there is
        no fresh view at all."""
        if self.view is None:
            return failed_desks("live market view is not updating")
        return dict((self.view.get("live") or {}).get("desks") or {})

    def think(self, now: dt.datetime) -> None:
        v = self.view
        if not (self.armed or self.s.briefs_when_stopped):
            return
        if not self.t_open <= now.time() <= self.t_close:
            return
        health = self.data_health()
        failed = {d for d, h in health.items() if not h.get("ok", True)}
        for d in failed & set(self.desks):
            self.desks[d].data_failed(now, str(health[d].get("reason") or "input not updating"))
        if v is None:
            return
        price = self.price()
        mem = self.memory_facts()
        jobs = {}
        for d, agent in self.desks.items():
            if d in failed:
                continue
            facts = desk_facts(d, v, now, mem)
            why = agent.due(now, facts, price)
            if why:
                jobs[d] = self.pool.submit(agent.run, now, facts, price, why)
        for f in jobs.values():
            f.result()
        if not self.armed:
            return
        briefs = {d: a.brief for d, a in self.desks.items() if a.brief is not None}
        if len(briefs) < len(DESKS):
            return
        has_pos = self.book.position is not None
        old = [d for d, b in briefs.items() if brief_age(b, now) > self.s.brief_every_sec + BRIEF_GRACE_SEC]
        if old and not has_pos:
            return  # no entry on a desk view older than its own refresh cycle (owner 2026-12-07: no stale data)
        if not has_pos and failed & {"orderbook", "indicators", "options", "strategies"}:
            return  # no new entry on data that failed its check (an open position stays under its code stop)
        flat_blocked = not has_pos and (
            self.guard.window(now, self.t_open, self.t_close) is not None
            or len(self.book.st["trades_today"]) >= self.s.max_trades_day
            or self.guard.daily_breached(self.book)
        )
        if flat_blocked:
            return
        cands = tuple(
            (c.get("ts"), c.get("strategy")) for c in (briefs["strategies"]["facts"].get("candidates_10m") or [])
        )
        why = self.exe.due(now, briefs, cands, has_pos)
        if why:
            self.decisions.put(self.exe.run(now, why, self.exec_context(now), briefs, cands))

    # -- the code loop -------------------------------------------------------------------------------
    def apply(self, d: dict[str, Any], now: dt.datetime) -> None:
        v = self.view or {}
        pos = self.book.position
        act = d["action"]
        verdict = "NO_ACTION"
        if act == "ENTER":
            q = quote_for(v, str(d["side"]), float(d["strike"]), now)
            plan = next(
                (p for p in trade_plans(v, self.reg, self.cfg, now) if p["strategy"] == d.get("strategy")), None
            )
            res = self.guard.check_entry(d, q, self.book, now, self.t_open, self.t_close, self.armed, plan,
                                         regime_size_mult(self.view or {}))  # fmt: skip
            verdict = res.reason
            if res.ok and q is not None:
                p = self.book.open(now, q, res, d, self.lot, plan)
                self.alert(now, "ENTRY", f"PAPER BUY {p['lots']}×{int(p['strike'])}{p['side']} @ {p['entry']:.2f}, "
                                         f"stop {p['stop']:.2f}, target {p['target']:.2f}")  # fmt: skip
            d["risk_detail"] = dict(res.detail or {})
        elif act == "EXIT" and pos is not None:
            q = quote_for(v, pos["side"], float(pos["strike"]), now)
            if q is not None and q.bid is not None:
                self.close(now, q.bid, f"AGENT_EXIT: {d.get('exit_reason') or ''}".strip(), q)
                verdict = "EXITED"
            else:
                verdict = "NO_QUOTE_EXIT_DEFERRED"
                self.decisions.put(d)  # retried next second
                return
        elif act == "ADJUST_STOP" and pos is not None:
            q = quote_for(v, pos["side"], float(pos["strike"]), now)
            res = self.guard.check_stop_change(float(d["stop_premium"]), pos, q)
            verdict = res.reason
            if res.ok:
                pos["stop"] = res.stop
                self.book.save()
                self.book.log({"ts": now.isoformat(timespec="seconds"), "event": "STOP_MOVED", "stop": res.stop})
        d["verdict"] = verdict
        self.recent = [*self.recent, d][-50:]
        self.book.log({"event": "DECISION", **d})

    def first_target(self, now: dt.datetime, price: float, q: Any) -> None:
        """Trap reversal at its first target: sell half, trail the rest (engine/strat/runner_exit.py)."""
        pos = self.book.position
        assert pos is not None
        k = scale_lots(int(pos["lots"]))
        if k:
            spread = 0.0 if q is None or q.ask is None or q.bid is None else q.ask - q.bid
            cost = self.guard.costs(float(pos["entry"]), price, k * self.lot, spread)
            self.book.scale_out(now, price, k, self.lot, cost)
        fut = self.price()
        risk = abs(float(pos["entry_fut"]) - float(pos["invalidation"]))
        pos["runner"] = runner_start(str(pos["side"]), float(pos["entry_fut"]), risk,
                                     float(fut if fut is not None else pos["entry_fut"]))  # fmt: skip
        self.book.save()
        self.alert(now, "SCALE_OUT", f"PAPER SELL {k}×{int(pos['strike'])}{pos['side']} @ {price:.2f} (first target); "
                                     f"{pos['lots']} lot(s) run on a breakeven → ATR trail")  # fmt: skip

    def close(self, now: dt.datetime, price: float, reason: str, q: Any) -> None:
        pos = self.book.position
        assert pos is not None
        spread = 0.0 if q is None or q.ask is None or q.bid is None else q.ask - q.bid
        cost = self.guard.costs(float(pos["entry"]), price, int(pos["units"]), spread)
        t = self.book.close(now, price, reason, cost)
        self.alert(now, "EXIT", f"PAPER SELL {t['lots']}×{int(t['strike'])}{t['side']} @ {price:.2f} ({reason}), "
                                f"P&L ₹{t['pnl']:,.0f}")  # fmt: skip

    def alert(self, now: dt.datetime, kind: str, msg: str) -> None:
        log.info("%s %s", kind, msg)
        self.alerts = [*self.alerts, {"ts": now.isoformat(timespec="seconds"), "kind": kind, "message": msg}][-50:]

    def set_armed(self, armed: bool, now: dt.datetime) -> None:
        """START arms; STOP disarms and flattens (the dashboard's STOP asks "Flatten everything?"): an open
        PAPER position is sold at the live bid at once."""
        was, self.armed = self.armed, armed
        if was == armed:
            return
        self.alert(now, "START" if armed else "STOP", "trading armed by START" if armed else "trading stopped by STOP")
        pos = self.book.position
        if not armed and pos is not None and self.view is not None:
            q = quote_for(self.view, pos["side"], float(pos["strike"]), now)
            if q is not None and q.bid is not None:
                self.close(now, q.bid, "STOPPED_BY_OWNER", q)

    def rung(self) -> str:
        """The readiness rung the dashboard shows for the trading engine (the AI agents)."""
        if self.view is None:
            return "PREPARING"
        if not self.armed:
            return "STOPPED"
        return "TRADING" if self.book.position is not None else "ARMED"

    def tick(self, now: dt.datetime) -> None:
        self.book.roll(now)
        pos = self.book.position
        if pos is not None and self.view is not None:
            q = quote_for(self.view, pos["side"], float(pos["strike"]), now)
            atr = (self.view or {}).get("orderbook", {}).get("atr_1m") if isinstance(self.view, dict) else None
            hit = self.guard.manage(self.book, q, now, self.price(), None if atr is None else float(atr))
            if hit and hit[0] == "FIRST_TARGET":
                self.first_target(now, hit[1], q)
            elif hit:
                self.close(now, hit[1], hit[0], q)
        while True:
            try:
                d = self.decisions.get_nowait()
            except queue.Empty:
                break
            self.apply(d, now)

    def snapshot(self, now: dt.datetime) -> dict[str, Any]:
        briefs = {}
        for d, a in self.desks.items():
            if a.brief is not None:
                briefs[d] = {k: v for k, v in a.brief.items() if k != "facts"}
        return {
            "ts": now.isoformat(timespec="seconds"), "mode": "PAPER", "armed": self.armed, "rung": self.rung(),
            "configured": self.gate.configured, "last_error": self.gate.last_error,
            "models": {"desks": self.s.desk_model, "execution": self.s.exec_model},
            "view_ok": self.view is not None, "briefs": briefs, "decision": self.exe.decision,
            "recent_decisions": self.recent[-10:], "position": self.book.position,
            "trades_today": self.book.st["trades_today"], "capital": self.book.st["capital"],
            "pnl_day": self.book.st["pnl_day"], "spend": self.gate.meter.view(), "alerts": self.alerts[-15:],
            "exec_calls_today": self.exe.calls_day, "data_health": self.data_health(),
        }  # fmt: skip


def _write(obj: Mapping[str, Any], path: Path) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, default=str))
    os.replace(tmp, path)


def run(stop_at: dt.datetime | None = None) -> int:
    from shared.config import startup  # noqa: PLC0415

    cfg = startup()
    s = Settings.from_env()
    d = agents_dir()
    client = client_from_env(s.base_url, s.timeout_sec, s.retries_on_timeout)
    meter = CostMeter(d / "ai_spend.json", s.daily_budget_usd, s.monthly_budget_usd)
    gate = LlmGate(client, meter, d / "llm_calls.jsonl")
    book = PaperBook(d / "paper_book.json", d / "agents_journal.jsonl", float(cfg.risk.PAPER_CAPITAL))
    rt = AgentRuntime(cfg, s, gate, book)
    today = dt.datetime.now(IST).date()
    stop_at = stop_at or dt.datetime.combine(today, rt.t_close, IST) + dt.timedelta(minutes=CLOSE_GRACE_MIN)
    if not gate.configured:
        log.warning("no AI API key in /etc/galadriel/env: agents cannot be asked; code guards still run")
    stop = threading.Event()

    def brain() -> None:
        while not stop.is_set():
            try:
                rt.think(dt.datetime.now(IST))
            except Exception:
                log.exception("agent thread error")
            stop.wait(2.0)

    th = threading.Thread(target=brain, name="agents", daemon=True)
    th.start()
    last_arm = 0.0
    log.info("agents up: desks %s, execution %s, PAPER", s.desk_model, s.exec_model)
    while (now := dt.datetime.now(IST)) < stop_at:
        if time.monotonic() - last_arm >= 5.0:
            rt.set_armed(read_armed(), now)
            last_arm = time.monotonic()
        rt.view = read_live_view(now)
        try:
            rt.tick(now)
        except Exception:
            log.exception("code loop error")
        _write(rt.snapshot(now), agents_view_path())
        time.sleep(s.loop_sec)
    stop.set()
    if book.position is not None:  # past the close: the hard flat should already have closed it
        log.error("position still open at shutdown: %s", book.position)
    _write(rt.snapshot(dt.datetime.now(IST)), agents_view_path())
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stderr)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
