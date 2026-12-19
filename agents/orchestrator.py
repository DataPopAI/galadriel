"""The Backend Orchestrator (owner brief 2026-12-12 §4, §12, §13): code, not an AI agent.

Two separate workflows; a market-analysis cycle never touches an open position's state.

A. Entry — the agent thread (``Orchestrator.think``, every 2 s; model calls only when due):
   1 one shared snapshot (agents/protocol.py) and the code's trade plans of that snapshot
   2 memory: code retrieval (agents/memory_ctx.py; pre-session + on demand) and the Memory agent's curation
     when the setups on the table change — context for every agent, never a vote
   3 Orderbook ║ Options ║ Indicators agents in parallel, all on that snapshot, with the memory context
   4 the Strategies agent on the three reports + memory + plans → a setup (or none)
   5 the Central Decision Engine (agents/decision.py) → LONG / SHORT / NO_TRADE, with the market-bias hysteresis
   6 a LONG / SHORT goes to the code loop's queue; risk approval and execution happen there (B's thread), so
     one thread owns the book: approval (agents/approval.py) → idempotent order (agents/broker.py) → the
     supervisor records the confirmed fill and the approved plan.
   An entry cycle runs only when a new unblocked plan appears (or the last cycle is older than the flat review
   time), never closer than ``entry_cycle_min_gap_sec``; without plans the specialists refresh on their timers
   for the dashboard's market bias. Nothing runs while trading is stopped (no model cost).

B. Position management — the code loop (``Orchestrator.tick``, every second): reconciliation, the supervisor's
   HOLD / PROTECT / PARTIAL_EXIT / CLOSE from the approved plan (agents/supervisor.py), then queued entries.
   While a position is open the specialists keep refreshing on their timers (position thesis view on the
   dashboard); their opinions never reach the supervisor.
"""

from __future__ import annotations

import concurrent.futures as cf
import contextlib
import copy
import datetime as dt
import json
import logging
import os
import queue
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from agents.approval import RiskApprover, review_structure
from agents.broker import Broker
from agents.compat import load_matrix
from agents.counterfactual import CounterfactualLedger
from agents.daytype import ROUTER_RULES, bars5, context_from_db, day_type, direction_5m, route, session_vwap
from agents.decision import (
    SPECIALISTS,
    WEIGHTS,
    MarketBias,
    decide,
    entry_gate,
    evidence_record,
    overall_direction,
    specialist_score,
)
from agents.desks import DeskAgent
from agents.direction import direction, live_extras
from agents.facts import desk_facts
from agents.learning import FACTORS, Learner
from agents.memory_ctx import MemoryStore
from agents.mrtie import MRTIE
from agents.options_score import OptionsCallScorer
from agents.options_score import load_rows as load_scored_rows
from agents.orb import STRATEGY_ID as ORB_ID
from agents.orb import orb_plan
from agents.orb_review import evaluate as orb_evaluate
from agents.plans import trade_plans
from agents.prepare import ASK_MIN_GAP_SEC, REFRESH_MARGIN_SEC, EntryPreparer
from agents.protocol import make_snapshot, usable
from agents.quality import QualityConfig, QualityModel, calibration, outcome_from_signal, session_phase, voc
from agents.regime import RegimeClassifier
from agents.risk import PaperBook, RiskGuard, quote_for
from agents.selection import DEFAULT_CONFIG, select
from agents.settings import Settings
from agents.store import Store
from agents.straddle import STRATEGY_ID as STRADDLE_ID
from agents.straddle import straddle_plan
from agents.strategist import MemoryAgent, StrategiesAgent
from agents.strategy_ledgers import StrategyLedgers
from agents.supervisor import Supervisor, open_structure
from agents.trace import Tracer, report_status, view_inputs
from agents.trend import STRATEGY_ID as TREND_ID
from agents.trend import trend_plan, trend_state
from agents.trend_evidence import kappas_from_rows
from agents.trend_lifecycle import TrendLifecycle
from agents.trend_read import load_params as load_trend_params
from engine.opt.buildup import chain_buildup
from engine.opt.gamma_regime import GammaCalibration
from engine.plumbing.opportunities import read_signals, taken_trades
from engine.plumbing.paths import state_dir
from engine.risk.regime import profile_shape, regime_size_mult
from engine.strat.arbitration import market_read
from engine.strat.day_context import context_size_factor, day_context, vix_of
from engine.strat.dtme import load_config_rows, merge_config
from engine.strat.inputs import _event_near

__all__ = ["Orchestrator", "load_selection_config"]

PERF_COLS = ("n", "win_rate", "expectancy_r", "shrunk_r", "profit_factor", "max_dd_r", "avg_r", "recent_r", "costs",
             "slippage", "status")  # fmt: skip
ORB_RANGE_BARS = 3  # owner 2026-12-12 16:13: the opening range is the first 15-minute candle (3 five-minute bars)


def load_selection_config(dsn: str | None) -> dict[str, Any]:
    """galadriel.selection_config rows (key → JSON value); empty when unavailable (the code defaults stand)."""
    if not dsn:
        return {}
    try:
        import psycopg  # noqa: PLC0415

        with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as conn:
            return {str(k): v for k, v in conn.execute("SELECT key, value FROM galadriel.selection_config")}
    except Exception:
        logging.getLogger("galadriel.agents.orchestrator").warning(
            "selection_config unreadable: code defaults (mode SHADOW) are used"
        )
        return {}


log = logging.getLogger("galadriel.agents.orchestrator")
PRIOR_WEIGHTS = dict(WEIGHTS)  # the decision weights before any learning (agents/learning.py moves from these)

FLAT_REVIEW_SEC = 300.0


MAX_STRIKE_SHIFT_PTS = 50.0  # one NIFTY strike step: the most a decision is re-priced across at approval


def reprice_to_plan(
    dec: dict[str, Any], plan_now: Mapping[str, Any] | None
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Owner 2026-12-14 10:41: Risk re-derives the plan ~20-30 s after the decision's snapshot; when the market moved
    enough for the delta band to pick the neighbouring strike, the trade was rejected (STRIKE_NOT_PLAN_STRIKE) though
    the strategy still signalled it. Now, when the current plan is the same strategy and side, is not blocked, and its
    strike is at most ``MAX_STRIKE_SHIFT_PTS`` away, the decision takes the current plan's strike and premiums
    (entry / stop / target / paid, symbol, delta, expiry) and EVERY risk check then runs on the new strike (sizing,
    quote, window, loss limits, reward / risk). A larger jump, a blocked plan or another side is left to Risk to reject
    as before. Returns the (possibly new) decision and what changed (None = unchanged)."""
    p = dec.get("plan") or {}
    if plan_now is None or plan_now.get("blocked") or plan_now.get("side") != p.get("side"):
        return dec, None
    try:
        old, new = float(p.get("strike")), float(plan_now.get("strike"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return dec, None
    if abs(new - old) < 1e-6 or abs(new - old) > MAX_STRIKE_SHIFT_PTS + 1e-6:
        return dec, None
    keys = ("strike", "symbol", "entry_premium", "stop_premium", "target_premium", "paid_premium", "delta", "expiry",
            "bid", "ask", "spread_pct", "reward_risk")  # fmt: skip
    new_plan = {**p, **{k: plan_now[k] for k in keys if plan_now.get(k) is not None}}
    info = {"from_strike": old, "to_strike": new, "from_entry": p.get("entry_premium"),
            "to_entry": new_plan.get("entry_premium"), "reason": "STRIKE_SHIFTED_SINCE_DECISION"}  # fmt: skip
    out = {**dec, "plan": new_plan, "repriced": info}
    return out, info


class Orchestrator:
    def __init__(  # noqa: PLR0917
        self,
        cfg: Any,
        s: Settings,
        reg: Any,
        desks: Mapping[str, DeskAgent],
        strategies: StrategiesAgent,
        memory_agent: MemoryAgent,
        memory: MemoryStore,
        guard: RiskGuard,
        book: PaperBook,
        broker: Broker,
        store: Store | None,
        lot: int,
        alert: Callable[[dt.datetime, str, str], None],
    ) -> None:
        self.cfg, self.s, self.reg, self.desks = cfg, s, reg, desks
        self.strategies, self.memory_agent, self.memory = strategies, memory_agent, memory
        self.guard, self.book, self.broker, self.store, self.lot, self.alert = guard, book, broker, store, lot, alert
        self.approver = RiskApprover(guard)
        from agents.sr_paper import SrPaper  # noqa: PLC0415

        self.sr_paper = SrPaper(self, book.path.with_name("sr_paper_seen.json"))
        self.supervisor = Supervisor(cfg, s, guard, book, broker, store, lot, alert)
        self.supervisor.reports = lambda: self.reports  # evidence for the trade-management engine, never orders
        self.supervisor.day_ctx = lambda: self.day_ctx  # gamma regime + expected range for the exit engine
        self.gate: dict[str, Any] = {}
        self.trend: dict[str, Any] = {}
        self.trend_entries: list[dt.datetime] = []
        # entry preparation on MRTIE's early / developing flags (owner 2026-12-16 09:54; agents/prepare.py)
        self.prep = EntryPreparer()
        self.prep_traced: str | None = None
        # day-type router + 5-minute direction (agents/daytype.py) and the confirmed ORB (agents/orb.py)
        self.router: dict[str, Any] = {}
        self.orb_ctx: dict[str, Any] = {}
        self.orb_state: dict[str, Any] = {}
        # day context (engine/strat/day_context.py; owner 2026-12-14): India VIX expected range, the 15-minute
        # opening-range gate, the gamma regime; the VIX is taken at the session's first quote from 09:15
        self.day_ctx: dict[str, Any] = {}
        self.vix_open: float | None = None
        self.ctx_size: dict[str, Any] | None = None
        # measured gamma regime: historical VR distribution + per-convention evidence (tools/gamma_calibrate.py, live)
        self.gamma_cal = GammaCalibration(state_dir() / "agents" / "gamma_calibration.json")
        self.gamma_saved: dt.datetime | None = None
        # ORB paper statistics (owner 2026-12-14 02:01: keep the ORB; its tested win rate is 48.9 %) — shown, no rule
        self.orb_review: dict[str, Any] | None = None
        # continuous calibration of the day-context multipliers and the expected-range correction (agents/learning.py)
        self.learner = Learner(state_dir() / "agents" / "learned_values.json")
        self.learn_day: dt.date | None = None
        self.learn_saved: dt.datetime | None = None
        # strategy selection and orchestration engine (agents/selection.py; owner brief 2026-12-12 16:13)
        self.regime_clf = RegimeClassifier()
        # the day's trend (5-/15-minute structure) and immediate 1-minute pressure, kept apart (owner 17:08)
        self.lifecycle_eng = TrendLifecycle()
        self.lifecycle: dict[str, Any] = {}
        # MRTIE: the unified market-state report from all desks (agents/mrtie.py; owner 2026-12-12 17:36)
        # + the fast trend read with its fitted parameters (state/learned/trend_read.json; defaults in tests / replays)
        self.mrtie = MRTIE(load_trend_params(state_dir() if store is not None else None), s.trend_gate)
        # the trend lifecycle's append-only event file (rebuilt from it after a restart); None in tests / replays
        self.lifecycle_dir = state_dir() / "agents" / "mrtie_lifecycle" if store is not None else None
        self.market_state: dict[str, Any] = {}
        # central event and decision trace (agents/trace.py): file only when a journal is configured (live service);
        # replays point it at their output folder
        self.tracer = Tracer(
            state_dir() / "agents" / "trace" if store is not None else None,
            sink=self._trace_sink,
        )
        # trade-quality evaluator (owner 2026-12-12 21:05): the counterfactual ledger of every candidate, the
        # expected-value model refitted daily on sessions before today, the Strategies agent's calibration
        self.ledger = CounterfactualLedger(
            cfg, state_dir() / "agents" / "counterfactual_ledger.json" if store is not None else None, lot,
            sink=self._trace_sink)  # fmt: skip
        # per-strategy paper ledgers (owner 2026-12-15 07:46): every strategy's signals paper traded independently on
        # live bid / ask until the 2027-04-15 review; and the options view scored as a direction call every minute
        self.strategy_ledgers = StrategyLedgers(
            cfg, state_dir() / "agents" / "strategy_ledgers.json" if store is not None else None, lot,
            sink=self._trace_sink)  # fmt: skip
        self.options_scorer = OptionsCallScorer(sink=self._trace_sink)
        self.qcfg = QualityConfig.from_settings(s)
        self.quality = QualityModel([], self.qcfg)
        self.calib: dict[str, Any] = calibration([])
        self.quality_day: dt.date | None = None
        self.signals_reader: Callable[[str], list[dict[str, Any]]] = read_signals  # replays read the live history
        self.quality_last: dict[str, Any] = {}
        self.confirm_tries: dict[tuple[str, str, str], int] = {}
        self.regime: dict[str, Any] = {}
        self.direction: dict[str, Any] = {}
        self.compat: dict[str, Any] = load_matrix(None)
        self.sel_cfg: dict[str, Any] = dict(DEFAULT_CONFIG)
        self.perf_stats: dict[str, Any] = {}
        self.selection: dict[str, Any] = {}
        self.sel_key: str | None = None
        self.bias = MarketBias()
        self.pool = cf.ThreadPoolExecutor(max_workers=len(SPECIALISTS), thread_name_prefix="specialist")
        # fast decisions (owner 2026-12-14 17:30): desk runs and the Strategies agent are background jobs; the decision
        # never waits for a model unless a desk's report is missing or past its validity
        self.desk_jobs: dict[str, tuple[cf.Future[Any], dict[str, Any]]] = {}
        self.strat_pool = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="strategies")
        self.strat_job: tuple[cf.Future[Any], dict[str, Any]] | None = None
        self.strat_last: dt.datetime | None = None
        self.queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self.lock = threading.Lock()
        self.reports: dict[str, dict[str, Any]] = {}
        self.setup: dict[str, Any] | None = None
        self.decision: dict[str, Any] | None = None
        self.risk: dict[str, Any] | None = None
        self.execution: dict[str, Any] | None = None
        self.status = "WAITING"
        self.last_cycle: dt.datetime | None = None
        self.seen_plans: set[tuple[str, str, str]] = set()
        self.cycles_day: int = 0
        self.day: dt.date | None = None
        self.recent: list[dict[str, Any]] = []
        self.last_plans: list[dict[str, Any]] = []
        self.last_buildup: dict[str, Any] | None = None
        pos = book.position
        if pos is not None and not broker.positions():  # deploy with a position open: the ledger adopts it
            adopt = getattr(broker, "adopt", None)
            if adopt is not None:
                adopt(str(pos["symbol"]), int(pos["units"]), dt.datetime.now(dt.UTC))

    # == A. entry workflow (agent thread) ==========================================================
    def entry_block(self, now: dt.datetime, t_open: dt.time, t_close: dt.time) -> str | None:
        """Why no new entry may be considered now (None = it may)."""
        if self.book.position is not None:
            return "POSITION_OPEN"
        if self.supervisor.error:
            return "RECONCILIATION_ERROR"
        w = self.guard.window(now, t_open, t_close)
        if w:
            return w
        if self.s.max_trades_day > 0 and self.book.entries_today() >= self.s.max_trades_day:
            return "MAX_TRADES_DAY"
        if self.guard.daily_breached(self.book):
            return "DAILY_LOSS_LIMIT"
        return None

    def _specialists(  # noqa: PLR0917
        self,
        now: dt.datetime,
        view: Mapping[str, Any],
        snap: Mapping[str, Any],
        mem_ctx: Mapping[str, Any],
        failed: set[str],
        force: bool,
        only: set[str] | None = None,
        wait: bool = False,
    ) -> None:
        """Desk analysis as background jobs (one per desk at a time). ``force`` re-runs ``only`` (default all) now;
        ``wait`` blocks until those runs are done (used only when a report is missing / past its validity)."""
        price = snap.get("price")
        jobs = {}
        self._harvest_desks(now)
        for d in SPECIALISTS:
            agent = self.desks[d]
            if d in failed or d in self.desk_jobs:
                continue
            if only is not None and force and d not in only:
                continue
            facts = desk_facts(d, view, now)
            facts["memory_context"] = {
                "rules": [r["text"] for r in mem_ctx.get("rules") or []][:7],
                "relevant": [x["text"] for x in mem_ctx.get("relevant") or []][:5],
            }
            facts["sr_zones"] = view.get("sr_zones") or view.get("key_levels")
            # the shared market-state report (MRTIE, all desks fused; owner 17:36) — context only: each desk judges its
            # own data; its report re-enters the fusion at half weight inside its family, so echoing gains nothing
            ms = self.market_state
            facts["market_state_context"] = None if not ms else {
                "note": "shared context from all desks; judge YOUR data, do not copy this",
                "summary": ms.get("summary"), "conflicts": (ms.get("day") or {}).get("conflicts"),
                "uncertainty": (ms.get("uncertainty") or {}).get("value"),
                "lifecycle": {k: (ms.get("lifecycle") or {}).get(k) for k in (
                    "current_lifecycle_phase", "confirmed_direction", "developing_direction", "trend_maturity")},
                "trend_read": _tr_brief(ms),
            }  # fmt: skip
            # market structure on closed 5-minute bars (engine/ind/smc.py; owner 2026-12-14 17:19): BOS / CHoCH / MSS,
            # open fair value gaps and valid order blocks — the Indicators desk reads structure, the Orderbook desk
            # whether order flow defends or consumes those zones
            if d in ("indicators", "orderbook"):
                sm = ((ms or {}).get("lifecycle") or {}).get("smc") or {}
                facts["market_structure_smc"] = None if not sm else {
                    "trend": sm.get("trend"), "last_bos": sm.get("last_bos"), "last_choch": sm.get("last_choch"),
                    "last_mss": sm.get("last_mss"), "open_fvg": (sm.get("fvg") or [])[:4],
                    "order_blocks": (sm.get("order_blocks") or [])[:3], "price_in": sm.get("price_in"),
                }  # fmt: skip
            why = "entry_cycle" if force else agent.due(now, facts, price)
            if why:
                if self.store is not None:
                    self.store.snapshot(snap, now)  # the report's snapshot row (foreign key) before the report
                jobs[d] = self.pool.submit(self._timed_run, d, agent, now, facts, price, why, snap)
                self.desk_jobs[d] = (jobs[d], dict(snap))
        if wait:
            for f in jobs.values():
                with contextlib.suppress(Exception):  # a failed run leaves the desk's previous (or failed) brief
                    f.result()
        self._harvest_desks(now)

    def _harvest_desks(self, now: dt.datetime) -> None:
        """Finished desk runs → ``self.reports`` (and the journal)."""
        for d, (f, snap) in list(self.desk_jobs.items()):
            if not f.done():
                continue
            self.desk_jobs.pop(d, None)
            if f.exception() is not None:
                log.warning("desk %s run failed: %r", d, f.exception())
            b = self.desks[d].brief
            if b is not None and b.get("report"):
                rep = b["report"]
                if self.store is not None and rep.get("market_snapshot_id") == snap.get("id"):
                    self.store.report(rep, self.s.desk_model, now)
                self.reports[d] = rep
        for d in SPECIALISTS:  # a desk's own data check (DATA UPDATE FAILED) replaces its brief synchronously
            b = self.desks[d].brief
            if d not in self.desk_jobs and b is not None and b.get("report"):
                self.reports[d] = b["report"]

    def _report_stale(self, d: str, now: dt.datetime) -> bool:
        """A desk report the decision may not use: missing, failed or past its validity (``report_ttl_sec``)."""
        return usable(self.reports.get(d), None, now) is not None

    def _trace_sink(self, table: str, row: Mapping[str, Any], now: dt.datetime) -> None:
        """Trace rows to the journal (WAL → Supabase) whenever one is attached — looked up at write time."""
        if self.store is not None:
            self.store.put(table, row, now)

    def _timed_run(self, d: str, agent: Any, *args: Any) -> None:
        """One specialist's run, timed for the trace (model latency per desk)."""
        with self.tracer.span(f"desk.{d}"):
            agent.run(*args)

    def think(  # noqa: PLR0917
        self,
        now: dt.datetime,
        view: Mapping[str, Any] | None,
        armed: bool,
        health: Mapping[str, Mapping[str, Any]],
        t_open: dt.time,
        t_close: dt.time,
    ) -> None:
        if self.day != now.date():
            self.day, self.cycles_day = now.date(), 0
            self.seen_plans = set()
            # trade-management weights / bands / mode from galadriel.dtme_config (else the code's defaults)
            self.supervisor.dtme_cfg = merge_config(load_config_rows(os.environ.get("ENGINE_DSN")))
            # daily context for the router / ORB: daily ATR, previous 5-minute closes, time-of-day volume
            self.orb_ctx = context_from_db(os.environ.get("ENGINE_DSN"), now.date())
            # the trend read's live streams (full option chain, order flow): their weight from their measured hit
            # rate over the last sessions (agents/trend_evidence.py; owner 2026-12-15 11:25)
            if self.store is not None:
                self.mrtie.evidence_kappa = kappas_from_rows(load_scored_rows(os.environ.get("ENGINE_DSN"), now.date()))
            self.orb_state = {}
            self._learn(now)
            self.day_ctx, self.vix_open, self.ctx_size = {}, None, None
            self._review_orb(now)
            self._load_selection(now)
            self._restore_lifecycle(now)
        stopped = not (armed or self.s.briefs_when_stopped)
        if not t_open <= now.time() <= t_close:
            self.status = "MARKET_CLOSED"
            return
        failed = {d for d, h in health.items() if not h.get("ok", True)}
        for d in failed & set(self.desks) if not stopped else set():
            self.desks[d].data_failed(now, str(health[d].get("reason") or "input not updating"))
        if view is None:
            self.status = "NO_MARKET_DATA"
            return
        self.memory.preload(now.date())
        t_cycle = time.perf_counter()
        timing: dict[str, float] = {}
        snap = make_snapshot(view, now)
        tr = self.tracer
        tr.sample("data_age_ms", None if snap.get("age_sec") is None else float(snap["age_sec"]) * 1000)
        vin = view_inputs(view, now)  # market event → desks → view → agent (trace stage CYCLE.inputs)
        tr.sample("ingest_to_view_ms", vin["ingest_to_view_ms"])
        tr.sample("view_to_agent_ms", vin["view_to_agent_ms"])
        for d, h in health.items():
            if h.get("age_sec") is not None:
                tr.sample(f"feed_age_ms.{d}", float(h["age_sec"]) * 1000)
        if snap.get("stale"):
            tr.count("snapshots_stale")
        with tr.span("plans", timing):
            plans = self._plans(view, now)
        self.last_plans = [
            {
                k: p.get(k)
                for k in (
                    "strategy",
                    "side",
                    "strike",
                    "blocked",
                    "archetype",
                    "at_level",
                    "entry_premium",
                    "reward_risk",
                    "conditions",
                    "signal_ts",
                )
            }
            for p in plans
        ][-12:]
        o = view.get("options") or {}
        self.last_buildup = {
            "futures": view.get("fut_buildup"),
            "chain": chain_buildup(o.get("rows") or [], (o.get("desk") or {}).get("atm_strike")),
        }
        with tr.span("mrtie", timing):
            self._market_state(view, now, plans)
        with tr.span("strategy_ledgers", timing):
            self._strategy_ledgers(view, now, plans)
        with tr.span("selection", timing):
            self._select(plans, view, snap, now, failed, t_open, t_close, armed)
        tr.sample("analysis_cycle", (time.perf_counter() - t_cycle) * 1000)
        if stopped:
            # owner 2026-12-12: without START (or after STOP) the data and the code's analysis keep running —
            # plans, buildup, S/R, memory — but no model is called and nothing is traded
            self.status = "STOPPED"
            return
        live = [p for p in plans if not p.get("blocked")]
        if self.quality_day != now.date():
            self._refit_quality(now)
        mem_ctx = self.memory.context_for(
            live or plans,
            {
                "trades_today": self.book.entries_today(),
                "pnl_day": round(float(self.book.st["pnl_day"]), 2),
                "trades": self.book.st["trades_today"][-6:],
                "recent_decisions": self.recent[-5:],
            },
        )
        block = self.entry_block(now, t_open, t_close) if armed else "TRADING_STOPPED"
        # early-transition preparation (owner 2026-12-16 09:54; agents/prepare.py): prepare the flagged side's plans,
        # warm the desks and the Strategies agent, and re-review the prepared plans on the cycle the confirmed
        # direction (the unchanged gate) turns to them instead of after FLAT_REVIEW_SEC
        self._prepare(now, view, snap, mem_ctx, failed, plans, block, t_open, t_close, armed)
        # an opportunity is (strategy, side, level to 10 points): the same setup re-firing with a new signal time
        # is not new — it is re-reviewed every FLAT_REVIEW_SEC instead of starting a full model cycle every 45 s,
        # which used up the day's cycle cap by midday on 8 Dec (audit 2026-12-12, finding M5)
        new = {_opportunity_key(p) for p in live} - self.seen_plans
        gap = None if self.last_cycle is None else (now - self.last_cycle).total_seconds()
        entry_due = (
            block is None
            and bool(live)
            and not snap.get("stale")
            and not failed & {*SPECIALISTS, "strategies"}
            and (gap is None or gap >= self.s.entry_cycle_min_gap_sec)
            and (bool(new) or gap is None or gap >= FLAT_REVIEW_SEC)
        )
        # why an entry cycle did or did not run, step by step (dashboard + replays: "no trade" must be explainable)
        self.gate = {
            "block": block, "live_plans": len(live), "new_plans": len(new),
            "gap_sec": None if gap is None else round(gap), "stale_snapshot": bool(snap.get("stale")),
            "failed_desks": sorted(failed & {*SPECIALISTS, "strategies"}), "entry_due": entry_due,
        }  # fmt: skip
        if not entry_due:
            # periodic analysis on the desks' own timers (market bias, the open position's thesis view)
            self._specialists(now, view, snap, mem_ctx, failed, force=False)
            self._harvest_strategies(now)
            self.bias.update(specialist_score(self.reports), now.isoformat(timespec="seconds"))
            self.status = block or ("NO_LIVE_PLAN" if not live else "WAITING")
            return
        # ---- an entry cycle on ONE snapshot ----
        self.status = "ANALYSING"
        self.last_cycle = now
        self.cycles_day += 1
        self.seen_plans |= new
        key = tuple(sorted(str(p["strategy"]) for p in live))
        if self.memory_agent.due(now, key):
            self.memory_agent.run(now, key, mem_ctx, live)
        if self.store is not None:
            self.store.snapshot(snap, now)
        # fast decisions (owner 2026-12-14 17:30): the desks' latest VALID reports are used; only a desk whose report is
        # missing, failed or past report_ttl_sec is re-run now (and waited for)
        stale = {a for a in SPECIALISTS if self._report_stale(a, now)}
        with tr.span("specialists", timing):
            self._specialists(now, view, snap, mem_ctx, failed, force=bool(stale), only=stale or None,
                              wait=bool(stale))  # fmt: skip
        score = specialist_score(self.reports)
        self.bias.update(score, now.isoformat(timespec="seconds"))
        # synchronisation (owner 2026-12-14 16:21): MRTIE and the selection engine ran at the top of the cycle on the
        # PREVIOUS cycle's desk reports (the specialists take 7–17 s); they are re-run on this cycle's reports so the
        # strategies agent, the decision and the gate all read ONE market state (same snapshot, same reports)
        with tr.span("mrtie_sync", timing):
            self._market_state(view, now, plans)
            self._select(plans, view, snap, now, failed, t_open, t_close, armed)
        payload = self._strategies_payload(view, plans, mem_ctx)
        # the Strategies agent advises in the background (Opus, 8–14 s): its latest answer (≤ setup_ttl_sec) is what
        # this decision sees; a new one is asked for at most every strategies_min_gap_sec
        self._harvest_strategies(now)
        self._ask_strategies(now, snap, payload, plans, bool(live))
        setup = self._current_setup(now)
        # statistical expected-value evaluation of every live candidate (the agent's refusal is one conditioning input)
        quality = self._evaluate_candidates(now, setup, live)
        chosen = self._choose(plans, quality)
        with tr.span("decision", timing):
            dec = decide(snap, self.reports, setup, plans, self.bias, now, selected=chosen, quality=quality,
                         market=self.market_state)  # fmt: skip
        took = time.perf_counter() - t_cycle
        if took > float(self.s.decision_max_cycle_sec) and dec.get("decision") in ("LONG", "SHORT", "STRADDLE"):
            tr.count("decisions_rejected_slow_cycle")
            dec = {**dec, "decision": "NO_TRADE", "rejected_decision": dec.get("decision"),
                   "reasoning": [*(dec.get("reasoning") or []),
                                 f"stage 1: analysis took {took:.0f} s > {self.s.decision_max_cycle_sec:.0f} s — "
                                 "evidence too old at decision time"]}  # fmt: skip
        dec["selection"] = {k: self.selection.get(k) for k in ("result", "fingerprint", "no_trade_reason")} | {
            "selected": (self.selection.get("selected") or {}).get("strategy"),
            "mode": self.sel_cfg.get("mode"),
        }
        dec["decision_id"] = f"D{now:%Y%m%d-%H%M%S}-{snap['id'][-6:]}"
        self._ledger_cycle(now, view, setup, live, quality, dec)
        self.decision = dec
        self.recent = [
            *self.recent,
            {k: dec.get(k) for k in ("ts", "decision", "strategy", "side", "consensus_score")},
        ][-20:]
        if self.store is not None:
            self.store.decision(dec, now)
        if dec.get("code_setup"):  # a trend-day entry: the setup is the code's trend engine, the agent's view kept
            setup = {**dec["code_setup"], "strategies_agent": dict(setup or {})}
        tr.sample("entry_cycle", (time.perf_counter() - t_cycle) * 1000)
        ms = self.market_state.get("day") or {}
        tr.event(now, "CYCLE", snap["id"], data_age_sec=snap.get("age_sec"), timing_ms=timing, inputs=vin,
                 reports={a: report_status(self.reports.get(a)) for a in SPECIALISTS},
                 strategies={"status": setup.get("status"), "strategy": setup.get("strategy"),
                             "setup_valid": setup.get("setup_valid")},
                 mrtie={"direction": ms.get("direction"), "strength": ms.get("strength"), "health": ms.get("health"),
                        "score": ms.get("score")},
                 selection={k: self.selection.get(k) for k in ("result", "fingerprint", "no_trade_reason")},
                 live_plans=[str(p.get("strategy")) for p in live],
                 quality={k: (v or {}).get("verdict") for k, v in quality.items()},
                 advisory_refusal=setup.get("veto_reason_code"))  # fmt: skip
        tr.event(now, "DECISION", snap["id"], decision_id=dec["decision_id"], decision=dec["decision"],
                 strategy=dec.get("strategy"), side=dec.get("side"), consensus=dec.get("consensus_score"),
                 stage=dec.get("stage"), why=(dec.get("reasoning") or [])[-1:])  # fmt: skip
        if dec["decision"] in ("LONG", "SHORT", "STRADDLE"):
            self.status = "PENDING_RISK_APPROVAL"
            tr.count("decisions_enqueued")
            self.queue.put({"decision": dec, "setup": setup, "reports": dict(self.reports), "snapshot": snap,
                            "t_enq": time.monotonic()})  # fmt: skip
        else:
            self.status = "NO_TRADE"
            self._proposal(dec, setup, snap, None, None, None, now)

    def _strategies_payload(
        self, view: Mapping[str, Any], plans: Sequence[Mapping[str, Any]], mem_ctx: Mapping[str, Any]
    ) -> dict[str, Any]:
        """What the Strategies agent reasons from (one snapshot's desks, memory, plans, the market state)."""
        return {
            "reports": {a: {k: v for k, v in r.items() if k != "errors"} for a, r in self.reports.items()},
            "memory": {
                "curated": self.memory_agent.out,
                "rules": [r["text"] for r in mem_ctx.get("rules") or []],
                "strategy_record": mem_ctx.get("strategy_record"),
                "today": mem_ctx.get("today"),
            },
            "trade_plans": [_slim_plan(p) for p in plans],
            "sr_zones": view.get("sr_zones") or view.get("key_levels"),
            "market_bias": self.bias.state,
            # the deterministic selection engine's ranking (agents/selection.py): to explain, not to re-vote
            "selection_engine": {
                k: self.selection.get(k)
                for k in (
                    "result",
                    "no_trade_reason",
                    "regime",
                    "regime_probabilities",
                    "direction",
                    "direction_score",
                    "selected",
                    "clusters",
                )
            }
            if self.selection
            else None,
            # the day's trend (5-/15-minute structure) vs immediate 1-minute pressure: a pullback is not a reversal
            "trend_lifecycle": self.lifecycle or None,
            # the unified market state (all desks fused): the trend the strategies must reason from
            "market_state": _ms_brief(self.market_state),
            # India VIX expected range (VIX / 19 % of the open), the opening-range gate and the gamma regime
            "day_context": self.day_ctx or None,
        }

    def _prepare(  # noqa: PLR0917
        self,
        now: dt.datetime,
        view: Mapping[str, Any],
        snap: Mapping[str, Any],
        mem_ctx: Mapping[str, Any],
        failed: set[str],
        plans: Sequence[Mapping[str, Any]],
        block: str | None,
        t_open: dt.time,
        t_close: dt.time,
        armed: bool,
    ) -> None:
        """Entry preparation on an early / developing flag (agents/prepare.py). Authorises nothing: it prepares the
        flagged side's plans (levels, strike, premiums, a dry-run of the Risk desk's sizing), refreshes expiring desk
        reports in the background, asks the Strategies agent once per flag, and — when the unchanged gate direction
        turns to the prepared side — makes those plans due for review on this cycle."""
        early = self.market_state.get("early") if self.market_state else None
        try:
            st = self.prep.update(now, early, plans, lambda p: self._prep_quote(view, p, now),
                                  lambda p, q: self._prep_size(view, p, now, t_open, t_close, armed))  # fmt: skip
        except Exception:  # preparation never stops the cycle
            log.exception("entry preparation")
            return
        if isinstance(early, dict):
            early["preparation"] = {
                k: st.get(k)
                for k in (
                    "status",
                    "side",
                    "flag_state",
                    "flag_since",
                    "ready",
                    "strategies_asked_for_flag",
                    "woken_on_confirmation",
                )
            }
            early["preparation"]["candidates"] = [
                {k: c.get(k) for k in ("strategy", "strike", "entry_premium", "stop_premium", "target_premium",
                                       "reward_risk", "at_level", "level_price", "blocked")}
                | {"lots": (c.get("sizing") or {}).get("lots"), "sizing": (c.get("sizing") or {}).get("reason")}
                for c in st.get("candidates") or []
            ][:6]  # fmt: skip
        if st.get("status") != "PREPARED":
            return
        tr = self.tracer
        if st.get("flag_key") != self.prep_traced:
            self.prep_traced = st.get("flag_key")
            tr.count("entries_prepared")
            tr.event(now, "PREPARED", snap.get("id"), flag=st.get("flag_key"), state=st.get("flag_state"),
                     side=st.get("side"), candidates=[c.get("strategy") for c in st.get("candidates") or []],
                     ready=st.get("ready"))  # fmt: skip
        if block is not None:
            return  # no entry possible now: nothing is warmed or woken (the preparation is still shown)
        later = now + dt.timedelta(seconds=REFRESH_MARGIN_SEC)
        soon = {a for a in SPECIALISTS if usable(self.reports.get(a), None, later) is not None} - failed
        if soon:
            self._specialists(now, view, snap, mem_ctx, failed, force=True, only=soon, wait=False)
        if self.prep.ask_due(now):
            flag = {k: (early or {}).get(k) for k in ("state", "direction", "confidence", "relation_to_day",
                                                      "trigger_price")}  # fmt: skip
            payload = {**self._strategies_payload(view, plans, mem_ctx), "early_transition": flag,
                       "prepared_entries": (early or {}).get("preparation")}  # fmt: skip
            if self._ask_strategies(now, snap, payload, plans, any_live=True, early=True):
                self.prep.asked(now)
        md = overall_direction(self.market_state, self.bias.state, now)
        woken = self.prep.confirmed_wake(md)
        for c in woken:
            key = _opportunity_key(c)
            self.seen_plans.discard(key)
            self.confirm_tries.pop(key, None)
        if woken:
            tr.count("prepared_woken_on_confirmation")
            tr.event(now, "PREPARED_WAKE", snap.get("id"), flag=st.get("flag_key"), side=st.get("side"),
                     direction=md.get("direction"), plans=[c.get("strategy") for c in woken])  # fmt: skip

    def _prep_quote(self, view: Mapping[str, Any], p: Mapping[str, Any], now: dt.datetime) -> dict[str, Any] | None:
        if p.get("strike") is None or p.get("side") not in ("CE", "PE"):
            return None
        q = quote_for(view, str(p["side"]), float(p["strike"]), now)
        if q is None:
            return None
        return {"symbol": q.symbol, "bid": q.bid, "ask": q.ask, "ltp": q.ltp, "age_sec": q.age_sec, "source": q.source}

    def _prep_size(  # noqa: PLR0917
        self,
        view: Mapping[str, Any],
        p: Mapping[str, Any],
        now: dt.datetime,
        t_open: dt.time,
        t_close: dt.time,
        armed: bool,
    ) -> dict[str, Any]:
        """A read-only dry run of the Risk desk's own entry check at the multipliers known now (regime × selection
        allocation × day context; the trade-quality verdict, known at the decision, may still halve it). Confidence
        is checked at the decision, so the dry run uses the minimum. Nothing is approved or recorded."""
        if None in (p.get("strike"), p.get("stop_premium"), p.get("target_premium")) or p.get("side") not in (
            "CE",
            "PE",
        ):
            return {"ok": False, "reason": "INCOMPLETE_PLAN"}
        q = quote_for(view, str(p["side"]), float(p["strike"]), now)
        ctx = 1.0
        if self.day_ctx:
            ctx = float(context_size_factor(p, self.day_ctx, _price(view), self._learned()).get("factor") or 1.0)
        mult = regime_size_mult(view) * self._allocation({"strategy": p.get("strategy")}) * ctx
        req = {"strategy": p.get("strategy"), "side": p.get("side"), "strike": p.get("strike"),
               "stop_premium": p.get("stop_premium"), "target_premium": p.get("target_premium"),
               "confidence": float(self.guard.s.min_confidence), "lots": None}  # fmt: skip
        v = self.guard.check_entry(req, q, self.book, now, t_open, t_close, armed and not self.supervisor.error, p,
                                   mult)  # fmt: skip
        return {"ok": bool(v.ok), "reason": v.reason, "lots": v.lots if v.ok else 0, "entry": v.entry,
                "stop": v.stop, "target": v.target, "size_mult": round(mult, 3)}  # fmt: skip

    # == trade-quality evaluator (owner 2026-12-12 21:05) =======================================================
    def _ask_strategies(
        self,
        now: dt.datetime,
        snap: Mapping[str, Any],
        payload: Mapping[str, Any],
        plans: Sequence[Mapping[str, Any]],
        any_live: bool,
        *,
        early: bool = False,
    ) -> bool:
        """True when a request was submitted. ``early``: a new early / developing flag (agents/prepare.py) — asked
        once per flag at most every ASK_MIN_GAP_SEC instead of strategies_min_gap_sec (the daily cap still applies)."""
        if self.strat_job is not None or not any_live:
            return False
        gap = ASK_MIN_GAP_SEC if early else self.s.strategies_min_gap_sec
        if self.strat_last is not None and (now - self.strat_last).total_seconds() < gap:
            return False
        if self.s.exec_max_calls_day and self.strategies.calls_day >= self.s.exec_max_calls_day:
            return False  # the day's Opus cost cap: the decision goes on without a fresh opinion
        self.strat_last = now
        self.strat_job = (self.strat_pool.submit(self.strategies.run, now, snap, dict(payload), list(plans)),
                          dict(snap))  # fmt: skip
        if self.s.strategies_sync:  # replays / tests: the answer belongs to this very decision
            with contextlib.suppress(Exception):
                self.strat_job[0].result()
            self._harvest_strategies(now)
        return True

    def _harvest_strategies(self, now: dt.datetime) -> None:
        if self.strat_job is None or not self.strat_job[0].done():
            return
        f, snap = self.strat_job
        self.strat_job = None
        try:
            setup = f.result()
        except Exception:
            log.exception("strategies agent failed")
            return
        self.setup = setup
        if self.store is not None:
            self.store.report({**setup, "timestamp": setup["ts"], "market_snapshot_id": snap["id"],
                               "direction": setup.get("direction"), "confidence": setup.get("confidence"),
                               "data_quality": "HIGH", "status": setup["status"]},
                              self.s.strategies_model, now)  # fmt: skip

    def _current_setup(self, now: dt.datetime) -> dict[str, Any]:
        """The Strategies agent's latest answer if it is still current, else no setup (the code paths decide)."""
        st = dict(self.setup or {})
        try:
            age = (now - dt.datetime.fromisoformat(str(st.get("ts")))).total_seconds()
        except ValueError:
            return {"setup_valid": False, "status": "NONE", "thesis": "no current Strategies agent answer"}
        if age > self.s.setup_ttl_sec:
            return {"setup_valid": False, "status": "EXPIRED", "thesis": f"last answer {age:.0f} s old"}
        return {**st, "age_sec": round(age, 1)}

    def _refit_quality(self, now: dt.datetime) -> None:
        """Once a day: the EV model on every closed simulated candidate of the sessions BEFORE today (signals files —
        the live view's code simulation — and the counterfactual ledger), one outcome per plan, per lot, net of
        costs; and the Strategies agent's calibration on its resolved forecasts."""
        today = now.date()
        rows: dict[tuple[Any, ...], dict[str, Any]] = {}
        for k in range(1, int(self.qcfg.lookback_days) * 7 // 5 + 1):
            d = today - dt.timedelta(days=k)
            if d.weekday() >= 5:
                continue
            for o in self.signals_reader(d.isoformat()):
                if o.get("kind") != "SIGNAL":
                    continue
                r = outcome_from_signal(o)
                if r is not None:
                    rows[(r["strategy"], r["side"], r["ts"][:16])] = r
        led = self.ledger.outcomes(before_day=today.isoformat())
        for r in led:  # the ledger's own simulation of the same plan replaces the tracker's (no double count)
            rows[(r["strategy"], r["side"], str(r["ts"])[:16])] = r
        self.quality = QualityModel(rows.values(), self.qcfg)
        self.calib = calibration([r for r in led if r.get("p_win") is not None], self.qcfg.oos_frac,
                                 self.qcfg.calib_min_n, self.qcfg.agent_w_max)  # fmt: skip
        self.quality_day = today
        self.confirm_tries = {}
        log.info(
            "trade-quality model: %d outcomes, %d sessions; agent calibration n=%s weight=%s",
            len(rows),
            len({r["day"] for r in rows.values()}),
            self.calib.get("n"),
            self.calib.get("weight"),
        )

    def _evaluate_candidates(self, now: dt.datetime, setup: Mapping[str, Any], live: list[dict[str, Any]],
                             ) -> dict[str, dict[str, Any]]:  # fmt: skip
        """The EV verdict of every live code plan. The Strategies agent's refusal enters as a conditioning variable
        (its reason code's own track record) and its probability only with an out-of-sample-earned weight."""
        refused = not setup.get("setup_valid")
        named = setup.get("strategy")
        out: dict[str, dict[str, Any]] = {}
        for p in live:
            sid = str(p.get("strategy"))
            mine = named == sid
            reason = setup.get("veto_reason_code") if refused and (mine or not named) else None
            cand = {"strategy": sid, "side": p.get("side"), "regime": self.regime.get("regime") or "UNKNOWN",
                    "session": session_phase(now.isoformat())}  # fmt: skip
            out[sid] = self.quality.evaluate(cand, reason, setup.get("p_win") if mine else None,
                                             float(self.calib.get("weight") or 0.0))  # fmt: skip
        self.quality_last = {"ts": now.isoformat(timespec="seconds"), "candidates": out}
        return out

    def _choose(self, plans: list[dict[str, Any]], quality: Mapping[str, Mapping[str, Any]],
                ) -> dict[str, Any] | None:  # fmt: skip
        """Strategy evaluation → the plan that goes on: the selection engine's pick, or its next queued
        alternative when the pick is statistically vetoed (positive-expectancy candidates are prioritised)."""
        if str(self.sel_cfg.get("mode")).upper() != "ACTIVE" or self.selection.get("result") != "SELECTED":
            return None
        sel = self.selection.get("selected") or {}
        order = [(sel.get("strategy"), sel.get("score")),
                 *[(a.get("strategy"), a.get("final")) for a in self.selection.get("alternatives") or []]]  # fmt: skip
        reg = self.selection.get("regime")
        for sid, score in order:
            if sid and (quality.get(sid) or {}).get("verdict") != "STATISTICAL_VETO":
                p = next((x for x in plans if x.get("strategy") == sid and not x.get("blocked")), None)
                if p is not None:
                    return {**p, "selection_score": score, "selection_regime": reg}
        top = order[0][0] if order else None
        p0 = next((x for x in plans if x.get("strategy") == top), None) if top else None
        return None if p0 is None else {**p0, "selection_score": order[0][1], "selection_regime": reg}

    def _learn(self, now: dt.datetime) -> None:
        """Session start: the finished session's realised range joins the range calibration; every day-context
        factor takes at most one evidence-based step from the counterfactual outcomes of the days before."""
        try:
            # the services restart every morning, so the finished session's range is read from the learner's file
            cur = self.learner.d["range"].get("current") or {}
            if cur.get("day") and cur["day"] < now.date().isoformat() and cur.get("range_pts"):
                self.learner.add_range_obs(str(cur["day"]), float(cur["high"]) - float(cur["low"]),
                                           float(cur["range_pts"]))  # fmt: skip
                self.learner.d["range"]["current"] = None
            outs = self.ledger.outcomes()
            # specialist desk weights from their directional accuracy (applied to the central decision's WEIGHTS)
            WEIGHTS.update(self.learner.update_desk_weights(outs, PRIOR_WEIGHTS, now.date()))
            for ch in self.learner.update_factors(outs, now.date()):
                self.alert(
                    now,
                    "LEARNED",
                    f"{ch['factor']} {ch['from']} → {ch['to']} (z {ch['z']}, mean/lot in "
                    f"₹{ch['mean_in']} vs out ₹{ch['mean_out']}, n {ch['n_in']}/{ch['n_out']})",
                )
            self.learner.save()
        except Exception:  # learning never stops trading
            log.exception("learning step failed")
        self.learn_day = now.date()

    def _review_orb(self, now: dt.datetime) -> None:
        """The ORB's closed PAPER / LIVE trades (all sessions): statistics for the dashboard and the learning report."""
        try:
            jp = state_dir() / "agents" / "agents_journal.jsonl"
            days = sorted({ln[8:18] for ln in jp.read_text().splitlines() if ln.startswith('{"ts": "')}) if (
                jp.exists()) else []  # fmt: skip
            trades = [t for d in days for t in taken_trades(d)]
            self.orb_review = orb_evaluate(state_dir() / "agents" / "orb_review.json", now.date(), ORB_ID, trades)
        except Exception:  # the review never stops trading; it is retried next session
            log.exception("ORB statistics failed")

    def _learned(self) -> dict[str, float]:
        return {k: self.learner.value(k) for k in FACTORS}

    def _ctx_factor(self, dec: Mapping[str, Any], view: Mapping[str, Any]) -> float:
        """Gamma-regime fit × room left in the India VIX expected range (≤ 1; engine/strat/day_context.py)."""
        p = dec.get("plan") or {}
        if not self.day_ctx:
            self.ctx_size = None
            return 1.0
        self.ctx_size = {**context_size_factor(p, self.day_ctx, _price(view), self._learned()),
                         "strategy": p.get("strategy")}  # fmt: skip
        return float(self.ctx_size["factor"])

    def _ledger_cycle(  # noqa: PLR0917
        self, now: dt.datetime, view: Mapping[str, Any], setup: Mapping[str, Any], live: list[dict[str, Any]],
        quality: Mapping[str, Mapping[str, Any]], dec: dict[str, Any],
    ) -> None:  # fmt: skip
        """Every live candidate of this cycle into the counterfactual ledger with what was known now; a desk
        conflict re-opens the opportunity for the next cycle (≤ 3 times a day)."""
        ms = self.market_state.get("day") or {}
        for p in live:
            sid = str(p.get("strategy"))
            key = _opportunity_key(p)
            mine = setup.get("strategy") == sid or not setup.get("strategy")
            refused = not setup.get("setup_valid") and mine
            q = quality.get(sid) or {}
            if dec.get("strategy") == sid and dec.get("decision") in ("LONG", "SHORT", "STRADDLE"):
                verdict, vetoed = "TO_RISK", None
            elif dec.get("strategy") == sid and dec.get("vetoed_by") == "STATISTICAL":
                verdict, vetoed = "STATISTICAL_VETO", "STATISTICAL"
            elif dec.get("strategy") == sid and dec.get("confirmation_requested"):
                verdict, vetoed = "CONFIRMATION_REQUESTED", "DESK_CONFLICT"
            elif dec.get("strategy") == sid:
                verdict, vetoed = "NO_TRADE", "DECISION"
            else:
                verdict, vetoed = "NOT_SELECTED", "SELECTION"
            self.ledger.record(now, "|".join(key), p, quote_for(view, str(p.get("side")), float(p.get("strike") or 0),
                                                                 now), {
                "pipeline_verdict": verdict, "vetoed_by": vetoed, "traded": False,
                "reason": setup.get("veto_reason_code") if refused else None,
                "evidence": setup.get("veto_evidence") if refused else None,
                "agent_p_win": setup.get("p_win") if mine else None,
                "agent_verdict": "REFUSED" if refused else "CHOSEN" if setup.get("strategy") == sid else "OTHER",
                "agent_confidence": setup.get("raw_confidence"), "quality": {k: q.get(k) for k in (
                    "verdict", "ev", "ev_sd", "p_ev_negative", "n_equivalent", "sufficient")},
                "agents": {a: {k: (self.reports.get(a) or {}).get(k) for k in ("direction", "confidence",
                                                                               "data_quality", "status")}
                           for a in SPECIALISTS},
                "market_state": {k: ms.get(k) for k in ("direction", "strength", "health", "score")},
                "regime": self.regime.get("regime"), "session": session_phase(now.isoformat()),
                "decision_id": dec.get("decision_id"),
                # the day context at decision time: what agents/learning.py calibrates the size factors on
                "day_context": {k: cs.get(k) for k in ("or_state", "group", "g", "gamma_mismatch", "room_ratio",
                                                       "gamma_fit", "range_room", "opening_range", "factor")}
                if (cs := context_size_factor(p, self.day_ctx, _price(view), self._learned())) and self.day_ctx
                else None,
            })  # fmt: skip
            if verdict == "CONFIRMATION_REQUESTED":
                n = self.confirm_tries.get(key, 0)
                if n < 3:
                    self.confirm_tries[key] = n + 1
                    self.seen_plans.discard(key)  # re-checked at the next cycle (≥ entry_cycle_min_gap_sec)

    def _ledger_bid(
        self, view: Mapping[str, Any] | None, now: dt.datetime
    ) -> Callable[[Mapping[str, Any]], float | None]:
        def bid(r: Mapping[str, Any]) -> float | None:
            if view is None:
                return None
            q = quote_for(view, str(r.get("side")), float(r.get("strike") or 0), now)
            return None if q is None or q.bid is None else float(q.bid)

        return bid

    def _leg_bid(self, view: Mapping[str, Any] | None, now: dt.datetime) -> Callable[[str, float], float | None]:
        def bid(side: str, strike: float) -> float | None:
            if view is None:
                return None
            q = quote_for(view, side, strike, now)
            return None if q is None or q.bid is None else float(q.bid)

        return bid

    def _strategy_ledgers(self, view: Mapping[str, Any], now: dt.datetime, plans: Sequence[Mapping[str, Any]]) -> None:
        """Every strategy's new signal into its own paper ledger, and this minute's options call into the scorer."""
        try:
            fam = (((self.market_state.get("fusion") or {}).get("families") or {}).get("OPTIONS") or {}).get("value")
            day = self.market_state.get("day") or {}
            self.strategy_ledgers.consider(
                now, plans, lambda side, k: quote_for(view, side, k, now), self.reports.get("options"),
                None if fam is None else float(fam),
                {"fut": _price(view), "regime": self.regime.get("regime"), "session": session_phase(now.isoformat()),
                 "mrtie": {k: day.get(k) for k in ("direction", "strength", "health", "score", "confirmed")},
                 "lifecycle": (self.market_state.get("lifecycle") or {}).get("current_lifecycle_phase"),
                 "agents": {a: {k: (self.reports.get(a) or {}).get(k) for k in ("direction", "confidence")}
                            for a in SPECIALISTS}},
            )  # fmt: skip
            self.options_scorer.observe(now, _price(view), self.market_state, self.reports.get("options"))
        except Exception:  # the measurement ledgers never stop the trading loop
            log.exception("strategy ledgers / options scorer")

    def _plans(self, view: Mapping[str, Any], now: dt.datetime, recheck: bool = False) -> list[dict[str, Any]]:
        """The code's single-leg plans plus the hedged two-leg (straddle) plan of this moment.

        ``recheck=True`` is the risk approval's re-check on the code-loop thread: it reads the analysis state the
        agent thread last computed and changes NOTHING (no hysteresis step of the direction / lifecycle / regime
        engines, no ORB day state, no router record). Before 2026-12-12 the re-check advanced those state machines
        a second time from another thread (a race: audit 2026-12-12, finding C1)."""
        if not recheck:
            self._price_state(view, now)
        plans = trade_plans(view, self.reg, self.cfg, now)
        fut = view.get("orderbook", {}).get("last_price") if isinstance(view.get("orderbook"), Mapping) else None
        sp = straddle_plan(view, self.cfg, now, market_read(view, None if fut is None else float(fut)))
        if sp is not None:
            plans = [*plans, sp]
        today = [t for t in self.trend_entries if t.date() == now.date()]
        tp = trend_plan(view, self.cfg, now, self.trend, today)
        dtype, dir5 = self.router.get("day_type") or {"type": "NO_DATA"}, self.router.get("dir5") or {}
        if tp is not None and not tp.get("blocked"):
            ok, why = route("TREND_DAY", str(tp["side"]), dtype, dir5)
            tp = {**tp, "router": why} if ok else {**tp, "blocked": f"ROUTER: {why}", "router": why}
        if tp is not None and str(self.s.trend_mode).upper() != "ACTIVE" and not tp.get("blocked"):
            tp = {**tp, "blocked": "SHADOW_MODE", "shadow_signal": True}  # shown and logged, never decided
        for p in plans:  # level / reversal strategies: the day-type router is ENFORCED (owner 2026-12-12 21:05: nothing
            # in shadow mode; untested on history — its effect is measured in the counterfactual ledger)
            if p.get("side") in ("CE", "PE") and p.get("strategy") not in (TREND_ID, ORB_ID):
                ok, why = route("LEVEL", str(p["side"]), dtype, dir5)
                p["router"] = "allowed" if ok else why
                if not ok and not p.get("blocked"):
                    p["blocked"] = f"ROUTER: {why}"
        if not recheck:
            if self.vix_open is None and now.time() >= dt.time(9, 15):
                self.vix_open = vix_of(view)
            self.day_ctx = day_context(view, now, self.orb_ctx.get("prev_close"), self.vix_open, self.gamma_cal,
                                       self.learner.range_multiplier())  # fmt: skip
            er = self.day_ctx.get("expected_range") or {}
            if er.get("range_pts"):  # this session's range so far (closed bars), persisted for tomorrow's calibration
                self.learner.d["range"]["current"] = {"day": now.date().isoformat(), "high": er["high"],
                                                      "low": er["low"], "range_pts": er["range_pts"],
                                                      "asof": now.isoformat(timespec="seconds")}  # fmt: skip
                if self.learn_saved is None or (now - self.learn_saved).total_seconds() >= 300:
                    self.learner.save()
                    self.learn_saved = now
            # online scoring of every gamma sign convention against realised behaviour (persisted across sessions)
            g = (((view.get("options") or {}).get("desk") or {}).get("gamma") or {}).get("net_gex") or {}
            self.gamma_cal.observe(now, g, view.get("bars") or [])
            if self.gamma_cal.dirty and (self.gamma_saved is None or (now - self.gamma_saved).total_seconds() >= 60):
                self.gamma_cal.save()
                self.gamma_saved = now
        # owner 2026-12-14 00:55: the 15-minute opening range is a soft input (sizing + context), never a block
        ost = copy.deepcopy(self.orb_state) if recheck else self.orb_state
        op = orb_plan(view, self.cfg, now, self.orb_ctx, ost) if self.orb_ctx.get("atr_d") else None
        if op is not None and str(self.s.orb_mode).upper() != "ACTIVE" and not op.get("blocked"):
            op = {**op, "blocked": "SHADOW_MODE", "shadow_signal": True}
        if not recheck:
            self.router["orb"] = None if op is None else {k: op.get(k) for k in (
                "side", "bar_t", "blocked", "orb", "desk_checks", "at_level", "strike", "entry_premium")}  # fmt: skip
        extra = [x for x in (op, tp) if x is not None]
        out = [*plans, *extra]
        # owner 2026-12-14 02:01: the "no trade inside the opening range" rule (01:13) is removed; the opening range
        # stays a soft sizing / context input (engine/strat/day_context.py)
        return out

    def _execute_structure(  # noqa: PLR0917
        self,
        dec: Mapping[str, Any],
        setup: Mapping[str, Any],
        snap: Mapping[str, Any],
        now: dt.datetime,
        view: Mapping[str, Any],
        armed: bool,
        t_open: dt.time,
        t_close: dt.time,
    ) -> None:
        """Risk approval and the two orders of a straddle. Both legs get the same units: a partly filled leg is
        matched by selling the other's excess; a leg that does not fill at all unwinds the other at once."""
        p = dec.get("plan") or {}
        k = float(p.get("strike") or 0)
        qce, qpe = quote_for(view, "CE", k, now), quote_for(view, "PE", k, now)
        plan_now = next((x for x in self._plans(view, now, recheck=True) if x.get("strategy") == STRADDLE_ID), None)
        if self._gate_at_approval(dec, setup, snap, plan_now, now):
            return
        risk = review_structure(
            self.approver,
            dec,
            setup,
            qce,
            qpe,
            self.book,
            now,
            t_open,
            t_close,
            armed and not self.supervisor.error,
            plan_now,
            regime_size_mult(view) * self._allocation(dec) * _size_factor(dec) * self._ctx_factor(dec, view),
        )
        self.risk = risk
        self.tracer.event(now, "RISK", snap.get("id"), decision_id=dec.get("decision_id"),
                          approval_id=risk.get("approval_id"), verdict=risk.get("verdict"), reason=risk.get("reason"),
                          lots=risk.get("lots"))  # fmt: skip
        if risk["verdict"] != "APPROVE" or qce is None or qpe is None:
            self.status = "RISK_" + str(risk["verdict"])
            self.execution = {"status": "NOT_SENT", "reason": risk.get("reason")}
            self._proposal(dec, setup, snap, risk, self.execution, None, now)
            return
        if dt.datetime.fromisoformat(str(risk["expires"])) < now or self.book.position is not None:
            self.execution = {"status": "NOT_SENT", "reason": "APPROVAL_EXPIRED_OR_STATE_CHANGED"}
            self._proposal(dec, setup, snap, risk, self.execution, None, now)
            return
        aid, units = str(risk["approval_id"]), int(risk["lots"]) * self.lot
        orders = {
            side: self.broker.place(f"{aid}:{side}", q.symbol, "BUY", units, self.lot, q, now)
            for side, q in (("CE", qce), ("PE", qpe))
        }
        quotes = {"CE": qce, "PE": qpe}
        for side, o in orders.items():
            self.tracer.event(now, "ORDER", snap.get("id"), decision_id=dec.get("decision_id"),
                              approval_id=risk.get("approval_id"), order_id=o.order_id, status=o.status,
                              filled=o.filled, units=units, avg_price=o.avg_price, duplicate=o.duplicate,
                              reason=o.reason, leg=side)  # fmt: skip
        lo = min(o.filled for o in orders.values())
        for side, o in orders.items():
            extra = o.filled - lo
            if extra > 0:  # match the legs: sell the excess (or the whole leg when the other did not fill)
                back = self.broker.place(f"{aid}:{side}:BALANCE", o.symbol, "SELL", extra, self.lot, quotes[side], now)
                if back.filled < extra:
                    self.alert(now, "RECONCILE", f"straddle {side} excess {extra} units not sold back ({back.reason})")
        self.execution = {
            "status": "FILLED" if lo == units else "PARTIALLY_FILLED" if lo > 0 else "LEG_FAILED_UNWOUND",
            "legs": {
                s_: {
                    "order_id": o.order_id,
                    "status": o.status,
                    "filled": o.filled,
                    "avg_price": o.avg_price,
                    "reason": o.reason,
                }
                for s_, o in orders.items()
            },
        }
        pos = None
        if lo > 0 and not any(o.duplicate for o in orders.values()):
            matched = {s_: replace(o, filled=lo) for s_, o in orders.items()}
            pos = open_structure(
                self.supervisor,
                matched,
                risk,
                dec,
                setup,
                snap,
                {s_: q for s_, q in quotes.items() if q is not None},
                now,
            )
        self.status = "EXECUTED" if pos is not None else "EXECUTION_" + str(self.execution["status"])
        self._proposal(dec, setup, snap, risk, self.execution, None if pos is None else pos["trade_id"], now)

    # == B. position management + approved entries (code loop, every second) ========================
    def tick(  # noqa: PLR0917
        self,
        now: dt.datetime,
        view: Mapping[str, Any] | None,
        fut: float | None,
        atr: float | None,
        armed: bool,
        t_open: dt.time,
        t_close: dt.time,
    ) -> None:
        self.supervisor.tick(now, view, fut, atr)
        if getattr(self.s, "sr_battle_paper", False):  # owner 2026-12-19 23:13: S/R battle signals, paper only
            try:
                self.sr_paper.tick(now, view, armed, t_open, t_close)
            except Exception:  # never stops the trading loop
                log.exception("S/R paper trading")
        self.ledger.update(now, fut, self._ledger_bid(view, now), atr)
        try:
            self.strategy_ledgers.update(now, fut, self._leg_bid(view, now), atr)
        except Exception:  # the measurement ledgers never stop the trading loop
            log.exception("strategy ledgers update")
        while True:
            try:
                item = self.queue.get_nowait()
            except queue.Empty:
                break
            try:
                self._approve_and_execute(
                    item, now, view, armed and bool(getattr(self.s, "paper_trading", True)), t_open, t_close
                )
            except Exception as exc:  # audit 2026-12-14: a dequeued decision was lost silently on an exception
                log.exception("decision processing failed; nothing was ordered for it")
                self.tracer.count("decisions_failed")
                dec = item.get("decision") or {}
                why = f"PROCESSING_ERROR: {exc!r}"[:300]
                sid = (item.get("snapshot") or {}).get("id")
                self.tracer.event(now, "NOT_SENT", sid, decision_id=dec.get("decision_id"), reason=why)
        self.tracer.counters["decisions_pending"] = self.queue.qsize()

    def drain_queue(self, now: dt.datetime, reason: str) -> int:
        """Every decision still waiting for risk review is closed out as NOT_SENT (shutdown): none is lost silently."""
        n = 0
        while True:
            try:
                item = self.queue.get_nowait()
            except queue.Empty:
                break
            dec = item.get("decision") or {}
            self.tracer.event(now, "NOT_SENT", (item.get("snapshot") or {}).get("id"),
                              decision_id=dec.get("decision_id"), reason=reason)  # fmt: skip
            self.tracer.count("decisions_lost")
            n += 1
        return n

    def _approve_and_execute(  # noqa: PLR0917
        self,
        item: Mapping[str, Any],
        now: dt.datetime,
        view: Mapping[str, Any] | None,
        armed: bool,
        t_open: dt.time,
        t_close: dt.time,
    ) -> None:
        dec, setup, snap = item["decision"], item["setup"], item["snapshot"]
        p = dec.get("plan") or {}
        tr = self.tracer
        tr.count("decisions_processed")
        if item.get("t_enq") is not None:
            tr.sample("decision_to_risk_ms", (time.monotonic() - float(item["t_enq"])) * 1000)
        if view is None:
            self.risk = {"verdict": "REJECT", "reason": "NO_MARKET_DATA"}
            self._proposal(dec, setup, snap, self.risk, None, None, now)
            return
        if dec.get("decision") == "STRADDLE":
            self._execute_structure(dec, setup, snap, now, view, armed, t_open, t_close)
            return
        plan_now = next((x for x in self._plans(view, now, recheck=True) if x["strategy"] == p.get("strategy")), None)
        dec, repriced = reprice_to_plan(dec, plan_now)
        if repriced is not None:  # owner 2026-12-14 10:41: re-priced on the current strike, not rejected
            p = dec.get("plan") or {}
            tr.count("decisions_repriced")
            tr.event(now, "REPRICED", snap.get("id"), decision_id=dec.get("decision_id"), **repriced)
        prepared = self.prep.match(p, now)
        if prepared is not None:  # the trace shows the lead the preparation gave (its values are never used)
            tr.event(now, "PREPARED_MATCH", snap.get("id"), decision_id=dec.get("decision_id"), **prepared)
        if self._gate_at_approval(dec, setup, snap, plan_now, now):
            return
        q = quote_for(view, str(p.get("side")), float(p.get("strike") or 0), now)
        t_risk = time.perf_counter()
        risk = self.approver.review(
            dec,
            setup,
            q,
            self.book,
            now,
            t_open,
            t_close,
            armed and not self.supervisor.error,
            plan_now,
            regime_size_mult(view) * self._allocation(dec) * _size_factor(dec) * self._ctx_factor(dec, view),
        )
        tr.sample("risk_review", (time.perf_counter() - t_risk) * 1000)
        tr.event(now, "RISK", snap.get("id"), decision_id=dec.get("decision_id"), approval_id=risk.get("approval_id"),
                 verdict=risk.get("verdict"), reason=risk.get("reason"), lots=risk.get("lots"),
                 quote_age_sec=None if q is None else getattr(q, "age_sec", None))  # fmt: skip
        self.risk = risk
        self.ledger.mark(now, "|".join(_opportunity_key(p)), traded=risk["verdict"] == "APPROVE" and q is not None,
                         vetoed_by=None if risk["verdict"] == "APPROVE" else "RISK",
                         pipeline_verdict="RISK_" + str(risk["verdict"]))  # fmt: skip
        if risk["verdict"] != "APPROVE" or q is None:
            self.status = "RISK_" + str(risk["verdict"])
            self.execution = {"status": "NOT_SENT", "reason": risk.get("reason")}
            self._proposal(dec, setup, snap, risk, self.execution, None, now)
            return
        # Execution: verify the approval is valid and nothing changed, then one idempotent order
        if dt.datetime.fromisoformat(str(risk["expires"])) < now or self.book.position is not None:
            self.execution = {"status": "NOT_SENT", "reason": "APPROVAL_EXPIRED_OR_STATE_CHANGED"}
            tr.count("approvals_expired_or_state_changed")
            tr.event(now, "NOT_SENT", snap.get("id"), decision_id=dec.get("decision_id"),
                     approval_id=risk.get("approval_id"), reason=self.execution["reason"])  # fmt: skip
            self._proposal(dec, setup, snap, risk, self.execution, None, now)
            return
        units = int(risk["lots"]) * self.lot
        with tr.span("order"):
            order = self.broker.place(str(risk["approval_id"]), q.symbol, "BUY", units, self.lot, q, now)
        if order.duplicate:
            tr.count("orders_duplicate")
        tr.event(now, "ORDER", snap.get("id"), decision_id=dec.get("decision_id"), approval_id=risk.get("approval_id"),
                 order_id=order.order_id, status=order.status, filled=order.filled, units=units,
                 avg_price=order.avg_price, duplicate=order.duplicate, reason=order.reason)  # fmt: skip
        self.execution = {
            "status": order.status,
            "order_id": order.order_id,
            "filled": order.filled,
            "avg_price": order.avg_price,
            "reason": order.reason,
            "duplicate": order.duplicate,
        }
        pos = None
        if order.filled > 0 and not order.duplicate:
            pos = self.supervisor.open_from(order, risk, dec, setup, item.get("reports") or {}, snap, q, now)
            if pos is not None and dec.get("strategy") == TREND_ID:
                self.trend_entries.append(now)  # cooldown and the day's cap of trend entries
            if pos is not None and dec.get("strategy") == ORB_ID:
                self.orb_state["taken"] = True  # one ORB trade a day
        self.status = "EXECUTED" if pos is not None else "EXECUTION_" + order.status
        self._proposal(dec, setup, snap, risk, self.execution, None if pos is None else pos["trade_id"], now)

    def _gate_at_approval(
        self,
        dec: Mapping[str, Any],
        setup: Mapping[str, Any],
        snap: Mapping[str, Any],
        plan_now: Mapping[str, Any] | None,
        now: dt.datetime,
    ) -> bool:
        """The mandatory entry gate again, on the market state of THIS moment (owner 2026-12-14 16:21): the decision
        was taken on the cycle's snapshot; if the overall direction turned NEUTRAL / stale / contradictory, the
        strategy's trigger lapsed, the plan is gone or blocked, or the independent desk support is gone, nothing is
        sent. True when the entry is refused (traced RISK REJECT with the reason code)."""
        md = overall_direction(self.market_state, self.bias.state, now)
        codes = entry_gate(plan_now, md, now, self.reports)
        side = str((plan_now or dec.get("plan") or {}).get("side") or "")
        th = self._thesis_block(side)
        if th:
            codes.append(th)
        if not codes:
            return False
        ev = evidence_record(dec, plan_now, md, self.reports, now)
        risk = {"ts": now.isoformat(timespec="seconds"), "decision_id": dec.get("decision_id"), "verdict": "REJECT",
                "reason": codes[0],
                "detail": {"entry_gate": codes, "market_direction": md, "evidence": ev}}  # fmt: skip
        self.risk = risk
        self.tracer.count("entries_refused_at_approval_gate")
        self.tracer.event(now, "RISK", snap.get("id"), decision_id=dec.get("decision_id"), verdict="REJECT",
                          reason=codes[0], gate=codes,
                          market_direction=md.get("code") or md.get("direction"))  # fmt: skip
        p = dec.get("plan") or {}
        self.ledger.mark(now, "|".join(_opportunity_key(p)), traded=False, vetoed_by="ENTRY_GATE",
                         pipeline_verdict="GATE_" + codes[0])  # fmt: skip
        self.status = "RISK_REJECT"
        self.execution = {"status": "NOT_SENT", "reason": codes[0]}
        self._proposal(dec, setup, snap, risk, self.execution, None, now)
        return True

    # a loss exit = the thesis failed at the market (stop / invalidation / structure / backstop), not a protective exit
    THESIS_FAILED = frozenset({"STOP", "INVALIDATED", "PREMIUM_BACKSTOP", "STRUCTURE_REVERSED_5M",
                               "STRUCTURE_BROKEN_5M", "STRUCTURAL_INVALIDATION"})  # fmt: skip

    def _thesis_block(self, side: str) -> str | None:
        """Re-entry discipline (14 Dec audit: four PE entries in 55 min on the same resistance after stop-outs): after
        a trade on ``side`` ended because its thesis failed, a new entry on that side needs NEW market structure — a
        trend-lifecycle transition recorded after that exit. No new information → no new trade."""
        trades = [t for t in self.book.st.get("trades_today") or [] if not t.get("partial")]
        last = next((t for t in reversed(trades) if t.get("side") == side), None)
        if last is None or str(last.get("reason")) not in self.THESIS_FAILED:
            return None
        closed = str(last.get("closed") or "")
        moved = any(str(h.get("ts") or "") > closed for h in self.mrtie.lifecycle.history)
        return None if moved else "SAME_SIDE_THESIS_FAILED_NO_NEW_STRUCTURE"

    def _allocation(self, dec: Mapping[str, Any]) -> float:
        """The selection engine's risk fraction (≤ 1, a multiplier on the existing risk limit) — only when it runs
        ACTIVE and the decision is its selected strategy; 1 otherwise (SHADOW changes nothing)."""
        if str(self.sel_cfg.get("mode")).upper() != "ACTIVE":
            return 1.0
        sel = self.selection.get("selected") or {}
        al = self.selection.get("allocation") or {}
        if sel.get("strategy") != dec.get("strategy") or al.get("risk_fraction") is None:
            return 1.0
        return max(0.0, min(1.0, float(al["risk_fraction"])))

    def _load_selection(self, now: dt.datetime) -> None:
        """Daily: the compatibility matrix and selection config from the database (else the code defaults), and
        the strategy × regime performance from every closed trade before today (no look-ahead)."""
        dsn = os.environ.get("ENGINE_DSN")
        self.compat = load_matrix(dsn)
        self.sel_cfg = {**DEFAULT_CONFIG, **load_selection_config(dsn)}
        self.memory.preload(now.date(), force=True)
        self.perf_stats = self.memory.perf  # the Memory store supplies performance to the ranking engine
        if self.store is not None:
            for cell, st in self.perf_stats.items():
                self.store.put("strategy_performance", {"asof": now.date().isoformat(), "cell": cell,
                                                        **{k: st.get(k) for k in PERF_COLS}}, now)  # fmt: skip

    def _price_state(self, view: Mapping[str, Any], now: dt.datetime) -> None:
        """Before the plans (the ORB reads the direction score): trend-day engine, day-type router and 5-minute
        direction, market direction (previous sessions + today) and the price lifecycle (5-/15-minute structure)."""
        # the trend-day engine (agents/trend.py): the session's regime from the price path, and its plan
        self.trend = trend_state(view, view.get("orderbook", {}).get("atr_1m") if isinstance(
            view.get("orderbook"), Mapping) else None)  # fmt: skip
        # the day-type router and the 5-minute direction filter (owner 2026-12-12 15:22): the day type decides which
        # strategy families may speak; the 5-minute direction decides the side; 1-minute bars only time entries
        raw = view.get("bars") or []
        b5 = bars5(raw, now)
        vw = (((view.get("ind_live") or {}).get("vwap") or {}).get("value")) or session_vwap(raw)
        vw = None if vw is None else float(vw)
        dtype = day_type(b5, vw, self.orb_ctx.get("atr_d")) if b5 else {"type": "NO_DATA"}
        dir5 = direction_5m(b5, vw, self.orb_ctx.get("prior_closes") or ())
        self.router = {"day_type": dtype, "dir5": dir5, "rules": ROUTER_RULES, "ctx_sessions":
                       self.orb_ctx.get("sessions"), "ctx_error": self.orb_ctx.get("error")}  # fmt: skip
        # market direction (previous sessions + today, all desks) and the regime probabilities
        ext = live_extras(view, self.reports, specialist_score(self.reports) if self.reports else None)
        ext["or_bars"] = ORB_RANGE_BARS
        self.direction = direction(self.orb_ctx, b5, vw, now, ext)
        self.orb_ctx["dir_score"] = self.direction.get("score")
        b1 = [b for b in raw if not b.get("forming")]
        imb = (view.get("orderbook") or {}).get("imbalance")
        ofi = imb.get("ofi_window") if isinstance(imb, Mapping) else None
        self.lifecycle = self.lifecycle_eng.update(
            self.orb_ctx,
            b1,
            now,
            (self.direction.get("groups") or {}).get("multi_day", {}).get("value"),
            float(ofi) if ofi is not None else None,
            b5,
        )

    def _market_state(self, view: Mapping[str, Any], now: dt.datetime, plans: Sequence[Mapping[str, Any]]) -> None:
        """After the plans, BEFORE strategy selection (also when stopped, so the dashboard and the shadow selection
        see this cycle's state): the MRTIE fusion of all desks (agents/mrtie.py; owner 2026-12-12 17:36) and the
        regime classifier on the fused day score / strength."""
        raw = view.get("bars") or []
        b5 = bars5(raw, now)
        b1 = [b for b in raw if not b.get("forming")]
        vw = (((view.get("ind_live") or {}).get("vwap") or {}).get("value")) or session_vwap(raw)
        vw = None if vw is None else float(vw)
        iv = ((view.get("options") or {}).get("desk") or {}).get("iv_atm")
        open_day = float(self.book.st.get("open_day") or 0.0)
        budget = float(self.guard.cfg.risk.DAILY_LOSS_PCT) * open_day
        risk_ctx = {
            "d_day": profile_shape(view) == "D",
            "loss_used": max(0.0, -float(self.book.st.get("pnl_day") or 0.0)) / budget if budget > 0 else 0.0,
            "regime_mixed": bool(self.regime.get("mixed")),
            "event_window": bool(_event_near(dict(getattr(self.cfg.opt, "EVENT_CALENDAR", None) or {}), now)),
        }
        self.market_state = self.mrtie.update(now, view, self.reports, plans, self.lifecycle, self.direction,
                                              risk=risk_ctx, ctx=self.orb_ctx)  # fmt: skip
        self._persist_lifecycle(now, self.market_state.pop("lifecycle_events", None) or [])
        self.regime = self.regime_clf.update(self.orb_ctx, b1, b5, vw, self.direction, self.trend, now,
                                             float(iv) if iv is not None else None,
                                             self.market_state.get("day"))  # fmt: skip
        self.market_state["regime"] = {k: self.regime.get(k) for k in ("regime", "held_regime", "probabilities",
                                                                       "confidence", "mixed")}  # fmt: skip

    def _restore_lifecycle(self, now: dt.datetime) -> None:
        """After a restart the lifecycle continues from today's persisted events (never re-derived, never doubled)."""
        lc = self.mrtie.lifecycle
        lc.reset(now.date())
        if self.lifecycle_dir is None:
            return
        f = self.lifecycle_dir / f"{now.date().isoformat()}.jsonl"
        try:
            rows = [json.loads(x) for x in f.read_text().splitlines() if x.strip()]
        except (OSError, ValueError):
            return
        lc.load(rows)
        log.info("trend lifecycle restored: %s events, phase %s", len(rows), lc.s.get("phase"))

    def _persist_lifecycle(self, now: dt.datetime, events: Sequence[Mapping[str, Any]]) -> None:
        """Every lifecycle event: the local append-only file (restart) and galadriel.mrtie_lifecycle_events."""
        if not events:
            return
        ms = (self.market_state or {}).get("day") or {}
        lc = (self.market_state or {}).get("lifecycle") or {}
        for e in events:
            row = {**e, "session_date": now.date().isoformat(), "symbol": self.mrtie.lifecycle.symbol,
                   "strength": ms.get("strength"), "health": ms.get("health"),
                   "confidence": lc.get("transition_confidence"), "maturity": lc.get("trend_maturity"),
                   "developing_direction": lc.get("developing_direction"),
                   "data_ts": lc.get("data_timestamp"), "data_age_sec": lc.get("data_age_seconds")}  # fmt: skip
            if self.lifecycle_dir is not None:
                try:
                    self.lifecycle_dir.mkdir(parents=True, exist_ok=True)
                    with (self.lifecycle_dir / f"{now.date().isoformat()}.jsonl").open("a") as fh:
                        fh.write(json.dumps(row, default=str) + "\n")
                except OSError:
                    log.exception("lifecycle event file")
            if self.store is not None:
                self.store.put("mrtie_lifecycle_events", {
                    "event_key": row["event_key"], "ts": row["ts"], "session_date": row["session_date"],
                    "symbol": row["symbol"], "lifecycle_id": row.get("lifecycle_id"), "seq": row.get("seq"),
                    "kind": row["kind"], "prev_phase": row.get("prev_phase"), "phase": row.get("phase"),
                    "prev_direction": row.get("prev_direction"), "confirmed_direction": row.get("confirmed_direction"),
                    "developing_direction": row.get("developing_direction"), "strength": row.get("strength"),
                    "health": row.get("health"), "confidence": row.get("confidence"), "maturity": row.get("maturity"),
                    "trigger": row.get("trigger"), "reason": row.get("reason"), "status": row.get("status"),
                    "data_ts": row.get("data_ts"), "data_age_sec": row.get("data_age_sec"),
                    "detail": {k: v for k, v in row.items() if k not in (
                        "event_key", "ts", "session_date", "symbol", "lifecycle_id", "seq", "kind")},
                }, now)  # fmt: skip

    def _select(  # noqa: PLR0917
        self,
        plans: Sequence[Mapping[str, Any]],
        view: Mapping[str, Any],
        snap: Mapping[str, Any],
        now: dt.datetime,
        failed: set[str],
        t_open: dt.time,
        t_close: dt.time,
        armed: bool,
    ) -> None:
        """The selection engine on this cycle's plans (shadow by default); a changed result is journalled."""
        veto = None
        if snap.get("stale"):
            veto = f"snapshot stale ({snap.get('age_sec')} s)"
        elif failed & {*SPECIALISTS, "strategies"}:
            veto = "critical data failed: " + ", ".join(sorted(failed & {*SPECIALISTS, "strategies"}))
        else:
            block = self.entry_block(now, t_open, t_close)
            if block:
                veto = f"risk / session restriction: {block}"
        try:
            self.perf_stats = self.memory.perf or self.perf_stats
            mem = self.memory.strategy_evidence([str(p.get("strategy")) for p in plans if p.get("strategy")])
            self.selection = select(plans, self.regime, self.compat, self.perf_stats, self.reports, view, now,
                                    veto, self.sel_cfg, memory=mem,
                                    trend=self.market_state or None)  # fmt: skip
        except Exception:
            log.exception("strategy selection failed")
            self.selection = {"result": "ERROR"}
            return
        fp = self.selection.get("fingerprint")
        if fp and fp != self.sel_key and self.store is not None:
            self.sel_key = fp
            sel = self.selection.get("selected") or {}
            self.store.put("strategy_selection", {
                "decision_key": f"SEL{now:%Y%m%d-%H%M%S}-{fp}", "ts": now.isoformat(), "snapshot_id": snap.get("id"),
                "session_date": now.date().isoformat(), "mode": self.selection.get("mode"),
                "regime": self.selection.get("regime"), "regime_probs": self.selection.get("regime_probabilities"),
                "regime_report": {**{k: v for k, v in self.regime.items() if k != "parts"},
                                  "trend_lifecycle": self.lifecycle, "market_state": self.market_state},
                "direction": self.direction, "result": self.selection.get("result"),
                "no_trade_reason": self.selection.get("no_trade_reason"), "selected_strategy": sel.get("strategy"),
                "side": sel.get("side"), "score": sel.get("score"), "signal_quality": sel.get("signal_quality"),
                "candidates": self.selection.get("candidates"), "rejected": self.selection.get("rejected"),
                "clusters": self.selection.get("clusters"),
            }, now)  # fmt: skip

    def _proposal(  # noqa: PLR0917
        self,
        dec: Mapping[str, Any],
        setup: Mapping[str, Any] | None,
        snap: Mapping[str, Any],
        risk: Mapping[str, Any] | None,
        execution: Mapping[str, Any] | None,
        trade_id: str | None,
        now: dt.datetime,
    ) -> None:
        if self.store is not None and dec.get("decision_id"):
            sel = dec.get("selection") or {}
            st = (execution or {}).get("status") or ("RISK_" + str(risk.get("verdict")) if risk else
                                                    dec.get("decision"))  # fmt: skip
            self.store.put("strategy_selection_execution", {
                "exec_key": f"{dec['decision_id']}:{st}", "decision_id": dec["decision_id"],
                "ts": now.isoformat(), "selection_fingerprint": sel.get("fingerprint"),
                "selection_result": sel.get("result"), "selected_strategy": sel.get("selected"),
                "selection_mode": sel.get("mode"), "actual_decision": dec.get("decision"),
                "actual_strategy": dec.get("strategy"), "execution_status": st, "trade_id": trade_id,
            }, now)  # fmt: skip
        if self.store is None or not (setup or {}).get("strategy"):
            return
        side = (dec.get("plan") or {}).get("side") or dec.get("side")
        self.store.proposal(
            {
                "proposal_id": dec["decision_id"],
                "snapshot_id": snap["id"],
                "ts": now.isoformat(),
                "session_date": now.date().isoformat(),
                "strategy_id": dec.get("strategy") or (setup or {}).get("strategy"),
                "side": side if side in ("CE", "PE") else None,
                "decision": dec["decision"],
                "consensus_score": dec.get("consensus_score"),
                "decision_body": dict(dec),
                "setup": dict(setup or {}),
                "risk_verdict": None if risk is None else risk.get("verdict"),
                "risk_body": None if risk is None else dict(risk),
                "approval_id": None if risk is None else risk.get("approval_id"),
                "execution": None if execution is None else dict(execution),
                "trade_id": trade_id,
            },
            now,
        )

    # == the dashboard's view =========================================================================
    def _pm(self, pos: Mapping[str, Any], m: Mapping[str, Any], sup: Mapping[str, Any]) -> dict[str, Any]:
        return _pm_structure(pos, sup) if pos.get("structure") else _pm_single(pos, m, sup)

    def view(self) -> dict[str, Any]:
        pos = self.book.position
        m = (pos or {}).get("mgmt") or {}
        sup = self.supervisor.last_action or {}
        return {
            "market_bias": self.bias.state,
            "decision_status": self.status,
            "reports": {
                a: {
                    k: r.get(k)
                    for k in (
                        "direction",
                        "confidence",
                        "data_quality",
                        "status",
                        "market_snapshot_id",
                        "timestamp",
                        "evidence",
                        "contradictory_evidence",
                        "invalidation_conditions",
                    )
                }
                for a, r in self.reports.items()
            },
            "strategies": None
            if self.setup is None
            else {
                k: self.setup.get(k)
                for k in (
                    "setup_valid",
                    "strategy",
                    "direction",
                    "confidence",
                    "quality",
                    "thesis",
                    "mandatory_conditions",
                    "supporting_evidence",
                    "contradictory_evidence",
                    "contradiction_explanation",
                    "status",
                    "ts",
                )
            },
            "memory": {
                "status": (self.memory_agent.out or {}).get("status")
                or ("CONTEXT LOADED" if self.memory.loaded_at else "NOT LOADED"),
                "items": len(self.memory.items),
                "database": self.memory.db_ok,
                "curated": (self.memory_agent.out or {}).get("context"),
            },
            "decision": None
            if self.decision is None
            else {
                k: self.decision.get(k)
                for k in (
                    "decision_id",
                    "ts",
                    "decision",
                    "strategy",
                    "side",
                    "consensus_score",
                    "supporting_agents",
                    "contradicting_agents",
                    "neutral_agents",
                    "reasoning",
                    "setup_valid",
                    "mandatory_conditions_met",
                    "market_snapshot_id",
                    "decision_expiry",
                )
            },
            "risk": None
            if self.risk is None
            else {k: self.risk.get(k) for k in ("verdict", "reason", "lots", "ts", "approval_id", "limits")},
            "execution": self.execution or {"status": "IDLE"},
            "position_management": None if pos is None else self._pm(pos, m, sup),
            "plans": self.last_plans,
            "buildup": self.last_buildup,
            "recent_decisions": self.recent[-12:],
            "rules": [r["text"] for r in self.memory.rules] or None,
            "entry_gate": self.gate or None,
            "trend": self.trend or None,
            "router": self.router or None,
            "day_context": {**self.day_ctx, "size": self.ctx_size} if self.day_ctx else None,
            "orb_review": self.orb_review,
            "learning": self.learner.report(),
            "regime": self.regime or None,
            "direction": self.direction or None,
            "selection": self.selection or None,
            "trend_lifecycle": self.lifecycle or None,
            "market_state": self.market_state or None,
            "trace": self.tracer.summary(),
            "trade_quality": {
                "last": self.quality_last,
                "outcomes": len(self.quality.rows),
                "sessions": len({r["day"] for r in self.quality.rows}),
                "agent_calibration": self.calib,
                "voc": voc(
                    [
                        *self.ledger.outcomes(),
                        *[
                            {**r, "vetoed_by": "STRATEGIES_AGENT (advisory)"}
                            for r in self.ledger.outcomes()
                            if r.get("refused")
                        ],
                    ]
                ),
                "thresholds": {
                    k: getattr(self.qcfg, k)
                    for k in ("veto_p", "positive_p", "n_floor", "min_sessions", "oos_p", "uncertain_size")
                },
            },
            "supervisor_error": self.supervisor.error,
            "journal": None if self.store is None else self.store.status(),
            "cycles_today": self.cycles_day,
        }


def _price(view: Mapping[str, Any]) -> float | None:
    ob = view.get("orderbook")
    v = ob.get("last_price") if isinstance(ob, Mapping) else None
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _size_factor(dec: Mapping[str, Any]) -> float:
    """The trade-quality verdict's multiplier on the existing risk limit (≤ 1): POSITIVE 1, UNCERTAIN 0.5."""
    return max(0.0, min(1.0, float(dec.get("size_factor") or 1.0)))


def _opportunity_key(p: Mapping[str, Any]) -> tuple[str, str, str]:
    """One trading opportunity: strategy, side and its level rounded to 10 points (level-less plans: no level)."""
    lv = p.get("level_price")
    try:
        lk = "-" if lv is None else str(int(round(float(lv) / 10.0) * 10))
    except (TypeError, ValueError):
        lk = "-"
    return str(p.get("strategy")), str(p.get("side")), lk


def _ms_brief(ms: Mapping[str, Any]) -> dict[str, Any] | None:
    """The market-state report without the raw evidence list (agents' context, kept short)."""
    if not ms:
        return None
    out = {k: ms.get(k) for k in ("summary", "day", "immediate", "uncertainty", "regime", "explanation",
                                  "strategy_evidence")}  # fmt: skip
    lc = ms.get("lifecycle") or {}
    out["lifecycle"] = {k: lc.get(k) for k in (
        "current_lifecycle_phase", "previous_lifecycle_phase", "confirmed_direction", "developing_direction",
        "trend_maturity", "legs", "transition_reason", "transition_confidence", "reversal_status", "fakeout_status",
        "continuation_status", "supporting_desks", "contradicting_desks", "timeframes", "phase_duration_min",
        "smc")} | {
        "history": (lc.get("history") or [])[-8:]}  # fmt: skip
    fu = ms.get("fusion") or {}
    return {**out, "families": fu.get("families"), "weights": fu.get("weights"), "n_eff": fu.get("n_eff"),
            "trend_read": _tr_brief(ms)}  # fmt: skip


def _tr_brief(ms: Mapping[str, Any]) -> dict[str, Any] | None:
    """The fast trend read for the agents (agents/trend_read.py): probabilities, the move's age, the open read and
    the live option-chain / order-flow evidence with their earned weights."""
    tr = ms.get("trend_read") or {}
    if tr.get("status") != "OK":
        return None
    op = tr.get("opening") or {}
    return {"direction": tr.get("direction"), "conviction": tr.get("conviction"), "p_up": tr.get("p_up"),
            "p_balance": tr.get("p_balance"), "p_down": tr.get("p_down"), "late": tr.get("late"),
            "fading": tr.get("fading"), "move": tr.get("move"), "gate": ms.get("trend_gate"),
            "open_type_30m": (op.get("30") or op.get("15") or {}).get("type"),
            "open_location": (tr.get("prior") or {}).get("location"), "ib": op.get("ib"),
            "evidence": {k: {"score": v.get("score"), "weight": v.get("kappa")}
                         for k, v in (tr.get("evidence") or {}).items()}}  # fmt: skip


def _pm_single(pos: Mapping[str, Any], m: Mapping[str, Any], sup: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "position": f"NIFTY {'LONG' if pos['side'] == 'CE' else 'SHORT'} {pos['lots']}×{pos['strike']}{pos['side']}",
        "state": m.get("state"),
        "thesis": pos.get("thesis_status") or "VALID",
        "action": sup.get("kind") or "HOLD",
        "exit_condition": "Not triggered" if sup.get("kind") in (None, "HOLD", "PROTECT") else sup.get("reason"),
        "stop_fut": m.get("stop_fut"),
        "stop_fut0": m.get("stop_fut0"),
        "t1_fut": m.get("t1_fut"),
        "t2_fut": m.get("t2_fut"),
        "breakeven": m.get("be_done"),
        "t1_done": m.get("t1_done"),
        "trail_k": m.get("trail_k"),
        "mae_pts": pos.get("mae_pts"),
        "mfe_pts": pos.get("mfe_pts"),
        "entry": pos.get("entry"),
        "mark": pos.get("mark"),
        "unrealized": pos.get("unrealized"),
        "lots": pos.get("lots"),
        "partial_exits": pos.get("partial_exits"),
        "dtme": _dtme_view(pos),
    }


def _dtme_view(pos: Mapping[str, Any]) -> dict[str, Any] | None:
    """The trade-management engine's live read of the position (Trading System page)."""
    ds = pos.get("dtme")
    if not ds:
        return None
    return {k: ds.get(k) for k in ("score", "band", "coverage", "quality", "structure", "components", "warnings",
                                   "breakout_mode", "last_eval", "structure5", "confirmation",
                                   "exit_engine")} | {
        "events": list(ds.get("events") or [])[-8:], "last_decision": pos.get("last_decision"),
        "previous_rules": {k: (pos.get("legacy") or {}).get(k) for k in ("exits", "done")},
    }  # fmt: skip


def _pm_structure(pos: Mapping[str, Any], sup: Mapping[str, Any]) -> dict[str, Any]:
    m = pos.get("smgmt") or {}
    return {
        "position": f"NIFTY STRADDLE {pos['lots']}×{int(float(pos['strike']))} CE+PE",
        "structure": "STRADDLE",
        "state": m.get("state"),
        "thesis": pos.get("thesis_status") or "VALID",
        "action": sup.get("kind") or "HOLD",
        "exit_condition": "Not triggered" if sup.get("kind") in (None, "HOLD", "PROTECT") else sup.get("reason"),
        "entry": pos.get("entry"),
        "mark": pos.get("mark"),
        "unrealized": pos.get("unrealized"),
        "stop_premium": m.get("stop"),
        "target_premium": pos.get("target"),
        "breakeven": m.get("be_done"),
        "legs": [{k: lg.get(k) for k in ("side", "strike", "entry", "units", "exit")} for lg in pos.get("legs") or []],
        "capital_split": pos.get("capital_split"),
    }


def _slim_plan(p: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "strategy",
        "name",
        "side",
        "strike",
        "delta",
        "entry_premium",
        "stop_premium",
        "target_premium",
        "reward_risk",
        "invalidation",
        "nifty_fut",
        "points_to_invalidation",
        "points_to_target",
        "time_stop_min",
        "archetype",
        "family",
        "regime",
        "evidence",
        "at_level",
        "level_score",
        "room_pts",
        "next_level",
        "market_read",
        "agreeing",
        "why",
        "exit_rule",
        "blocked",
        "management",
        "signal_ts",
        "age_sec",
    )
    return {k: p.get(k) for k in keys if p.get(k) is not None}
