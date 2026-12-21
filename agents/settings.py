"""Agent-layer settings (claude/AI_AGENTS_SPEC.md §Decision record). Each can be overridden from the
environment as ``AGENTS_<NAME>`` (e.g. ``AGENTS_DAILY_BUDGET_USD=1.5``) in /etc/galadriel/env."""

from __future__ import annotations

import os
from dataclasses import dataclass, fields, replace

__all__ = ["PRICES_USD_PER_M", "Settings"]

# xAI prices, USD per million tokens: (input, cached input, output). Read from the account's own
# /v1/language-models on 2026-12-04 00:05 IST — the account has grok-4.6 and grok-4.7 only (no grok-4.3).
PRICES_USD_PER_M: dict[str, tuple[float, float, float]] = {
    # Claude: platform.claude.com/docs/en/about-claude/pricing, 2026-12-04 (Haiku: prompts ≤ 100K tokens)
    "claude-haiku-5-5": (0.10, 0.01, 0.50),
    "claude-opus-5-5": (4.00, 0.20, 20.00),
    "claude-sonnet-5-5": (2.00, 0.10, 10.00),
    "claude-fable-5-2": (8.00, 0.20, 40.00),
    "grok-4.6": (2.00, 0.50, 6.00),
    "grok-4.7": (2.00, 0.50, 6.00),
    "grok-4.3": (1.25, 0.20, 2.50),
}


@dataclass(frozen=True)
class Settings:
    base_url: str = "https://api.x.ai/v1"
    # owner 2026-12-04 10:25: Claude Haiku 5.5 for the five desks, Claude Opus 5.5 for Execution
    # (ANTHROPIC_API_KEY). Effort is Claude's thinking depth: low keeps the desks fast; medium is Opus's
    # default. grok-4.7 stays available by setting AGENTS_DESK_MODEL / AGENTS_EXEC_MODEL.
    desk_model: str = "claude-haiku-5-5"
    desk_reasoning: str = "low"
    exec_model: str = "claude-opus-5-5"
    exec_reasoning: str = "medium"
    # owner brief 2026-12-12: the Strategies agent evaluates the setup on one snapshot (Opus; it replaced the
    # Execution model's entry judgement — execution itself is code now)
    strategies_model: str = "claude-opus-5-5"
    strategies_reasoning: str = "medium"
    strategies_max_tokens: int = 6000
    # owner 2026-12-14 17:30 — fast decisions: the desks analyse CONTINUOUSLY (every brief_every_sec, sooner on a
    # material change) and an entry is decided at once on their latest valid reports; no model call sits between a
    # trigger and the order any more (the 14 Dec entry cycle took 20–36 s, so flow triggers had expired and 7 of 19
    # decisions had to be re-priced). The Strategies agent advises asynchronously.
    # the fast trend read (owner 2026-12-15 10:56; agents/trend_read.py, claude/TREND_DETECTION_REVIEW.md): RECORD =
    # computed, published and logged beside MRTIE's day direction, the entry gate unchanged; ACTIVE = the entry gate's
    # overall market direction comes from the trend read (its probability, conviction and late flag). ACTIVE only after
    # tools/trend_read_fit.py shows it earlier AND as accurate as the current read on 2023–2024 and 2025–2026.
    # NOWCAST (owner 2026-12-15 23:43 "Switch the trend gate on", choosing "new model, if it passes"): the gate follows
    # the anti-flicker trend nowcast (agents/trend_nowcast.py) while its fitted model passed the history test
    # (state/learned/trend_nowcast.json "passes"); otherwise the RECORD rules apply.
    # owner 2026-12-16 11:08: RULES = the lab-chosen entry rules (tools/entry_rules_lab.py, agents/noise_area.py)
    # once they passed their history test (state/learned/entry_rules.json "passes"); the RECORD rules until then
    trend_gate: str = "RULES"
    # owner 2026-12-17 08:30 "Stop paper trading": False = START does not arm entries (the agents stay disarmed: no
    # entry, no model call). Data fetching, the live view, the chart and the touch analysis run as before either way.
    paper_trading: bool = False
    # owner 2026-12-19 23:13: paper-trade the S/R battle engine's BUY / SELL signals (agents/sr_paper.py) through the
    # same Risk Desk, PaperBroker and Supervisor; START still arms it. ``paper_trading`` keeps the AI strategies off
    # owner 2026-12-21 13:55: the Nifty intraday system is stopped (the platform becomes a swing-trading watchlist):
    # no S/R paper trades. The recorder keeps the Nifty data; the live view still serves the chart
    sr_battle_paper: bool = False
    entry_cycle_min_gap_sec: float = 5.0  # entry decisions (code only now) at most this often
    report_ttl_sec: float = 90.0  # a specialist report is usable this long (agents/protocol.py)
    strategies_min_gap_sec: float = 120.0  # the Strategies agent (Opus) advises at most this often, asynchronously
    setup_ttl_sec: float = 180.0  # its latest answer is used by later decisions for this long
    strategies_sync: bool = False  # True = wait for the Strategies agent inside the decision (tests / replays)
    # an entry cycle whose analysis (specialists + Strategies agent) took longer than this decides NO_TRADE: its
    # evidence describes a market that has moved on (audit 2026-12-12, finding H1; brief: "excessive latency or stale
    # information results in a safe NO-TRADE decision"). Starting value: ~4× a normal cycle (15–25 s)
    decision_max_cycle_sec: float = 90.0
    # trade-quality evaluator (agents/quality.py; owner 2026-12-12 21:05 + spec §4): configurable thresholds
    quality_veto_p: float = 0.95  # posterior P(EV < 0) for a statistical veto
    quality_positive_p: float = 0.80  # posterior P(EV > 0) for POSITIVE
    quality_n_floor: float = 30.0  # minimum equivalent independent observations (20 is never enough)
    quality_min_sessions: int = 10  # distinct sessions of the strategy
    quality_rho: float = 0.2  # intraday correlation of outcomes (design effect)
    quality_oos_p: float = 0.80  # the train-only model must agree at this probability
    quality_uncertain_size: float = 0.5  # risk multiplier (≤ 1) for an UNCERTAIN candidate
    quality_lookback_days: int = 90
    # 2026-12-04 live: grok-4.7 desk answers p50 10.5 s, p90 16.7 s, max 19.8 s; 6/122 hit the old 20 s
    # read timeout. 60 s + one retry on a timeout; a slow answer never delays a stop (agent thread).
    timeout_sec: float = 60.0
    retries_on_timeout: int = 1
    keep_brief_min: float = 15.0  # a failed refresh keeps the last valid brief this long (marked)
    desk_max_tokens: int = 3000  # includes Claude's adaptive thinking; a report is ~300-500 tokens (2026-12-12)
    exec_max_tokens: int = 6000  # includes Opus's thinking at medium effort
    # cadence
    loop_sec: float = 1.0  # code loop: stops, target, hard flat, quotes — every second
    brief_every_sec: float = 60.0  # each desk re-briefs at least this often while trading is armed (fast decisions)
    brief_min_gap_sec: float = 30.0  # and at most this often, even on material change
    material_move_pts: float = 20.0  # a futures move this large since the last brief is a material change
    exec_min_gap_sec: float = 45.0
    exec_hold_review_sec: float = 120.0  # an open position is reviewed at least this often
    exec_flat_review_sec: float = 300.0  # flat: the Execution agent looks at least this often
    exec_max_calls_day: int = 120
    # money
    # owner 2026-12-04 10:04: "let the trading system consume credits as required" — the caps are now only a
    # runaway guard (a loop bug), not cost control; live spend ran ~$4-5/day at this cadence
    daily_budget_usd: float = 25.00
    monthly_budget_usd: float = 500.00
    # risk-code guards on agent decisions
    min_confidence: float = 0.55
    quote_max_age_sec: float = 10.0
    max_spread_frac: float = 0.025  # = opt.SPREAD_HARD_MAX (the code uses the smaller of the two)
    min_stop_frac: float = 0.05  # stop at least 5% below the entry premium
    max_stop_frac: float = 0.35  # and no more than opt.PREMIUM_STOP_PCT 35% below it (smaller of the two)
    # trend-day engine (agents/trend.py): SHADOW = its regime and plans are computed and shown, never traded;
    # ACTIVE = trend entries are decided. SHADOW until a variant has positive out-of-sample expectancy
    # (tools/trend_backtest.py, 2026-12-12: baseline test PF 0.86, −0.11 R a trade)
    trend_mode: str = "ACTIVE"  # owner 2026-12-12 21:05: nothing in shadow mode (paper); test PF was 0.86 — §23
    # confirmed 5-minute ORB (agents/orb.py): ACTIVE (paper) — tools/router_backtest.py's chosen variant R1 passed the
    # out-of-sample bar on 2026-12-12 (test 2023-01-01 … 2026-12-08: 348 trades, PF 1.23, +0.11 R, t 1.47); the
    # live-only desk checks (option writers, real delta, absorption) are on top of it and measured in paper
    orb_mode: str = "ACTIVE"
    # owner 2026-12-14 14:23: "remove the threshold of 6 trades only keep condition of losing 15% capital for a
    # day" — 0 = no trade-count cap; the day ends only on the daily loss limit (risk.DAILY_LOSS_PCT 15%)
    max_trades_day: int = 0
    # owner 2026-12-14 14:23: "Remove each strategy's Time stop (maximum holding time)" — False = no position is
    # closed for time held; stop, targets, invalidation, trail, daily loss limit and hard flat still apply
    time_stop: bool = False
    require_strategy_plan: bool = True  # ENTER only on a registry strategy's signal (last 10 min), its side/strike
    briefs_when_stopped: bool = False  # START/STOP: with trading stopped no model is called (no cost)

    @classmethod
    def from_env(cls) -> Settings:
        s = cls()
        upd: dict[str, object] = {}
        for f in fields(cls):
            raw = os.environ.get(f"AGENTS_{f.name.upper()}")
            if raw is None:
                continue
            cur = getattr(s, f.name)
            if isinstance(cur, bool):
                upd[f.name] = raw.strip().lower() in {"1", "true", "yes", "on"}
            elif isinstance(cur, int):
                upd[f.name] = int(raw)
            elif isinstance(cur, float):
                upd[f.name] = float(raw)
            else:
                upd[f.name] = raw
        return replace(s, **upd)  # type: ignore[arg-type]
