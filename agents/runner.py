"""The agent service (``python -m agents.runner``, unit ``galadriel-agents``) — the coordinated trading system
(owner brief 2026-12-12; design and as-built record: docs/ORCHESTRATOR.md).

Two threads:
* the code loop, every ``loop_sec``: reads the live view; the position supervisor (reconciliation, HOLD /
  PROTECT / PARTIAL_EXIT / CLOSE from the approved plan, hard flat, daily loss limit); approved entries (risk
  approval → idempotent order → confirmed fill); writes ``agents_view.json`` for the dashboard;
* the agent thread: the backend orchestrator's analysis and entry workflow (agents/orchestrator.py) — memory
  context, the three specialists in parallel on one snapshot, the Strategies agent, the central decision engine.
  A slow or failed model call never delays a stop.

Trading is armed by the owner's START and disarmed by STOP (``galadriel.engine_commands``, newest wins).
Disarmed: no model is called and no entry is made; STOP also sells an open PAPER position at the live bid.
A journal thread flushes the write-ahead log to Supabase every few seconds.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agents.broker import PaperBroker
from agents.decision import SPECIALISTS
from agents.desks import DeskAgent
from agents.llm import CostMeter, LlmGate, client_from_env
from agents.memory_ctx import MemoryStore
from agents.orchestrator import Orchestrator
from agents.prompts import strategy_cards
from agents.risk import PaperBook, RiskGuard, quote_for
from agents.settings import Settings
from agents.store import Store
from agents.strategist import MemoryAgent, StrategiesAgent
from agents.supervisor import sell_structure
from engine.plumbing.clock import IST
from engine.plumbing.live_view import failed_desks, read_live_view
from engine.plumbing.paths import state_dir
from engine.strat.registry import load_registry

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


def read_armed() -> bool | None:
    """START arms trading, STOP disarms it: the newest of the two in the owner's command queue. None when the queue
    cannot be read (database unreachable): the caller then blocks new entries but does NOT treat it as the owner's
    STOP — an open position stays under its code stops (audit 2026-12-12, finding H2)."""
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
        log.warning("command queue unreadable: new entries blocked, open position kept under its code stops")
        return None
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

    def __init__(  # noqa: PLR0917
        self,
        cfg: Any,
        s: Settings,
        gate: LlmGate,
        book: PaperBook,
        lot: int = 65,
        store: Store | None = None,
        broker: Any = None,
    ) -> None:
        self.cfg, self.s, self.gate, self.book, self.lot = cfg, s, gate, book, lot
        self.reg = load_registry(float(cfg.exe.MIN_TIME_STOP_MIN), float(cfg.exe.MIN_TARGET_PTS))
        cards = strategy_cards(self.reg)
        self.desks = {d: DeskAgent(d, gate, s) for d in SPECIALISTS}
        self.guard = RiskGuard(cfg, s, lot)
        # the broker is chosen once at start (make_broker): PAPER unless every LIVE gate passes
        self.broker = broker or PaperBroker(book.path.with_name("paper_broker.json"), s.quote_max_age_sec)
        self.mode = "LIVE" if broker is not None and not isinstance(broker, PaperBroker) else "PAPER"
        self.store = store
        self.memory = MemoryStore(cfg, s.max_trades_day)
        self.alerts: list[dict[str, Any]] = []
        self.orch = Orchestrator(
            cfg,
            s,
            self.reg,
            self.desks,
            StrategiesAgent(gate, s, cards),
            MemoryAgent(gate, s),
            self.memory,
            self.guard,
            book,
            self.broker,
            store,
            lot,
            self.alert,
        )
        self.view: dict[str, Any] | None = None
        self.armed = False
        self.unread_disarmed = False  # disarmed because the command queue was unreadable (not the owner's STOP)
        self.t_open, self.t_close = _hours(cfg)
        self.lock = threading.Lock()

    # -- facts -------------------------------------------------------------------------------------
    def price(self) -> float | None:
        v = self.view or {}
        p = (v.get("orderbook") or {}).get("last_price") or (v.get("live") or {}).get("price")
        return None if p is None else float(p)

    def atr(self) -> float | None:
        a = ((self.view or {}).get("orderbook") or {}).get("atr_1m")
        return None if a is None else float(a)

    def data_health(self) -> dict[str, dict[str, Any]]:
        """Each desk's own input check, from the live view (owner 2026-12-04); every desk fails when there is
        no fresh view at all."""
        if self.view is None:
            return failed_desks("live market view is not updating")
        return dict((self.view.get("live") or {}).get("desks") or {})

    # -- the agent thread: analysis and entry workflow ------------------------------------------------
    def think(self, now: dt.datetime) -> None:
        # one view for the whole cycle: the code loop may swap ``self.view`` meanwhile, and the desks' data health
        # must describe the same view the analysis reads (audit 2026-12-12, finding M2)
        view = self.view
        health = failed_desks("live market view is not updating") if view is None else dict(
            (view.get("live") or {}).get("desks") or {})  # fmt: skip
        # the AI strategies trade only with ``paper_trading`` on; START may be armed for the S/R paper trading alone
        ai_armed = self.armed and bool(getattr(self.s, "paper_trading", True))
        self.orch.think(now, view, ai_armed, health, self.t_open, self.t_close)

    # -- the code loop: position management and approved entries -------------------------------------
    def tick(self, now: dt.datetime) -> None:
        self.book.roll(now)
        self.broker.roll(now)
        self.orch.tick(now, self.view, self.price(), self.atr(), self.armed, self.t_open, self.t_close)

    def alert(self, now: dt.datetime, kind: str, msg: str) -> None:
        log.info("%s %s", kind, msg)
        self.alerts = [*self.alerts, {"ts": now.isoformat(timespec="seconds"), "kind": kind, "message": msg}][-50:]

    def set_armed(self, armed: bool | None, now: dt.datetime) -> None:
        """START arms; STOP disarms and flattens (the dashboard's STOP asks "Flatten everything?"): an open
        PAPER position is sold at the live bid at once, through the broker. ``None`` (the command queue could not be
        read) disarms new entries only: no flatten, because the owner did not ask for one."""
        if armed and not getattr(self.s, "paper_trading", True) and not getattr(self.s, "sr_battle_paper", False):
            # owner 2026-12-17 08:30: paper trading is stopped — START no longer arms entries (data runs as before)
            if not getattr(self, "_paper_off_noted", False):
                self._paper_off_noted = True
                self.alert(now, "PAPER_TRADING_OFF", "START received: paper trading is stopped by the owner; "
                           "data, chart and level analysis run as before, no entries")  # fmt: skip
            armed = False
        if armed is None:
            if self.armed:
                self.armed = False
                self.unread_disarmed = True
                self.alert(now, "COMMAND_QUEUE_UNREADABLE", "new entries blocked; open position kept under its stops")
            return
        if self.unread_disarmed:
            self.unread_disarmed = False
            if armed:  # the queue is back and still says START: re-arm without a STOP/START cycle
                self.armed = True
                self.alert(now, "START", "command queue readable again: trading re-armed (START still newest)")
                return
        was, self.armed = self.armed, armed
        if was == armed:
            return
        self.alert(now, "START" if armed else "STOP", "trading armed by START" if armed else "trading stopped by STOP")
        with self.orch.supervisor.lock:  # one management action at a time on the position
            pos = self.book.position
            if not armed and pos is not None and self.view is not None and pos.get("structure"):
                qs = {
                    str(lg["side"]): quote_for(self.view, str(lg["side"]), float(lg["strike"]), now)
                    for lg in pos["legs"]
                }
                sell_structure(self.orch.supervisor, pos, "STOPPED_BY_OWNER", qs, now)
            elif not armed and pos is not None and self.view is not None:
                q = quote_for(self.view, pos["side"], float(pos["strike"]), now)
                self.orch.supervisor._sell(pos, int(pos["lots"]), "STOPPED_BY_OWNER", q, now)

    def rung(self) -> str:
        """The readiness rung the dashboard shows for the trading engine (the AI agents)."""
        if self.view is None:
            return "PREPARING"
        if not self.armed:
            return "STOPPED"
        return "TRADING" if self.book.position is not None else "ARMED"

    def briefs(self) -> dict[str, Any]:
        """The five desk cards: the three specialists' briefs, the Strategies agent's setup and the Memory
        agent's context (memory has no direction; it is shown NEUTRAL)."""
        out: dict[str, Any] = {}
        for d, a in self.desks.items():
            if a.brief is not None:
                out[d] = {k: v for k, v in a.brief.items() if k != "facts"}
        st = self.orch.setup
        if st is not None:
            out["strategies"] = {
                "desk": "strategies",
                "ts": st.get("ts"),
                "valid": st.get("status") == "SUCCESS",
                "bias": st.get("direction") or "NEUTRAL",
                "conviction": float(st.get("confidence") or 0) / 100,
                "key_levels": [],
                "note": ("SETUP VALID: " if st.get("setup_valid") else "NO SETUP: ")
                + f"{st.get('strategy') or ''} {st.get('thesis') or ''}".strip(),
                "warnings": list(st.get("contradictory_evidence") or [])[:3] + list(st.get("errors") or [])[:2],
            }
        mo = self.orch.memory_agent.out
        out["memory"] = {
            "desk": "memory",
            "ts": None if mo is None else mo.get("ts"),
            "valid": True,
            "bias": "NEUTRAL",
            "conviction": 0.0,
            "key_levels": [],
            "note": (self.orch.view()["memory"]["status"] + (f": {mo['note']}" if mo and mo.get("note") else "")),
            "warnings": [] if mo is None else list(mo.get("warnings") or []),
        }
        return out

    def snapshot(self, now: dt.datetime) -> dict[str, Any]:
        ov = self.orch.view()
        d = ov.get("decision")
        legacy = (
            None
            if d is None
            else {
                "ts": d.get("ts"),
                "action": d.get("decision"),
                "side": d.get("side"),
                "strike": None,
                "confidence": (float((self.orch.setup or {}).get("confidence") or 0) / 100),
                "thesis": "; ".join(d.get("reasoning") or [])[-240:],
                "verdict": (ov.get("risk") or {}).get("verdict"),
            }
        )
        return {
            "ts": now.isoformat(timespec="seconds"),
            "mode": self.mode,
            "armed": self.armed,
            "rung": self.rung(),
            "configured": self.gate.configured,
            "last_error": self.gate.last_error,
            "models": {
                "desks": self.s.desk_model,
                "execution": f"{self.s.strategies_model} (strategies); code executes",
            },
            "view_ok": self.view is not None,
            "briefs": self.briefs(),
            "decision": legacy,
            "recent_decisions": self.orch.recent[-10:],
            "position": self.book.position,
            "trades_today": self.book.st["trades_today"],
            "trades_entered": self.book.entries_today(),
            "max_trades_day": self.s.max_trades_day,
            "capital": self.book.st["capital"],
            "pnl_day": self.book.st["pnl_day"],
            "spend": self.gate.meter.view(),
            "alerts": self.alerts[-15:],
            "exec_calls_today": self.orch.strategies.calls_day,
            "data_health": self.data_health(),
            "orchestrator": ov,
        }


def make_broker(cfg: Any, s: Settings, d: Path) -> Any:
    """PAPER unless EVERY LIVE gate passes (agents/live_broker.live_blockers: the PAPER trial done,
    LIVE_TRADING_ENABLED, profile PROD, the owner's dated authorisation file). Then the Fyers broker, capped at the
    owner's lot limit. Decided once per service start; any failure to build the LIVE client falls back to PAPER."""
    from agents.live_broker import FyersLiveBroker, live_blockers, paper_progress, read_authorization  # noqa: PLC0415

    sessions, _ = paper_progress(d / "agents_journal.jsonl")
    blockers = live_blockers(cfg, dt.datetime.now(IST).date(), sessions)
    if blockers:
        log.info("broker: PAPER (LIVE locked: %s)", "; ".join(blockers))
        return None
    try:
        from engine.plumbing.fyers_orders import order_client  # noqa: PLC0415

        client = order_client()
        auth = read_authorization() or {}
        log.warning("broker: LIVE (owner authorisation by %s dated %s, max %s lots)", auth.get("by"), auth.get("date"),
                    auth.get("max_lots"))  # fmt: skip
        return FyersLiveBroker(client, d / "live_orders.jsonl", s.quote_max_age_sec, int(auth.get("max_lots") or 1))
    except Exception:
        log.exception("broker: LIVE client could not be built — PAPER")
        return None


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
    store = Store(d / "wal", cfg.config_hash, os.environ.get("ENGINE_DSN"))
    rt = AgentRuntime(cfg, s, gate, book, store=store, broker=make_broker(cfg, s, d))
    if rt.mode == "LIVE":  # size on the real balance, never above it
        cash = getattr(rt.broker, "available_cash", lambda: None)()
        if cash is None:
            log.error("LIVE: broker balance unreadable — trading stays disarmed")
            rt.unread_disarmed = True
        else:
            book.st["capital"] = min(float(book.st["capital"]), cash)
            log.warning("LIVE: capital for sizing ₹%.0f (broker available ₹%.0f)", book.st["capital"], cash)
    today = dt.datetime.now(IST).date()
    stop_at = stop_at or dt.datetime.combine(today, rt.t_close, IST) + dt.timedelta(minutes=CLOSE_GRACE_MIN)
    if not gate.configured:
        log.warning("no AI API key in /etc/galadriel/env: agents cannot be asked; code guards still run")
    stop = threading.Event()
    term = threading.Event()  # SIGTERM (systemctl stop / restart, a deploy): finish the loop, account for the queue
    with contextlib.suppress(ValueError):  # not the main thread (tests): the default handler stays
        signal.signal(signal.SIGTERM, lambda *_: term.set())

    def brain() -> None:
        while not stop.is_set():
            try:
                rt.think(dt.datetime.now(IST))
            except Exception:
                log.exception("agent thread error")
            stop.wait(2.0)

    th = threading.Thread(target=brain, name="agents", daemon=True)
    th.start()

    def flusher() -> None:  # the journal: WAL -> Supabase, never on the trading path
        while not stop.is_set():
            store.flush()
            stop.wait(5.0)

    threading.Thread(target=flusher, name="journal", daemon=True).start()
    last_arm = 0.0
    log.info(
        "agents up: specialists %s, strategies %s, orchestrator + supervisor in code, PAPER",
        s.desk_model,
        s.strategies_model,
    )
    while (now := dt.datetime.now(IST)) < stop_at and not term.is_set():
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
    th.join(timeout=30.0)
    # audit 2026-12-14 §9.1: a decision enqueued just before a restart ended without a verdict — every decision still
    # queued is now traced NOT_SENT (nothing is ordered for it)
    rt.orch.drain_queue(dt.datetime.now(IST), "SHUTDOWN_BEFORE_RISK_REVIEW")
    if book.position is not None:  # past the close: the hard flat should already have closed it
        log.error("position still open at shutdown: %s", book.position)
    _write(rt.snapshot(dt.datetime.now(IST)), agents_view_path())
    store.flush()
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stderr)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
