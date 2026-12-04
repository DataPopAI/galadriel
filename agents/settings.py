"""Agent-layer settings (claude/AI_AGENTS_SPEC.md §Decision record). Each can be overridden from the
environment as ``AGENTS_<NAME>`` (e.g. ``AGENTS_DAILY_BUDGET_USD=1.5``) in /etc/galadriel/env."""

from __future__ import annotations

import os
from dataclasses import dataclass, fields, replace

__all__ = ["PRICES_USD_PER_M", "Settings"]

# xAI prices, USD per million tokens: (input, cached input, output). Read from the account's own
# /v1/language-models on 2026-12-04 00:05 IST — the account has grok-4.6 and grok-4.7 only (no grok-4.3).
PRICES_USD_PER_M: dict[str, tuple[float, float, float]] = {
    "grok-4.6": (2.00, 0.50, 6.00),
    "grok-4.7": (2.00, 0.50, 6.00),
    "grok-4.3": (1.25, 0.20, 2.50),
}


@dataclass(frozen=True)
class Settings:
    base_url: str = "https://api.x.ai/v1"
    desk_model: str = "grok-4.7"  # the five desk agents: reasoning off (grok-4.3 is not on this account)
    desk_reasoning: str = "low"  # grok-4.7 refuses "none"
    exec_model: str = "grok-4.7"  # the Execution agent: flagship
    exec_reasoning: str = "low"
    # 2026-12-04 live: grok-4.7 desk answers p50 10.5 s, p90 16.7 s, max 19.8 s; 6/122 hit the old 20 s
    # read timeout. 60 s + one retry on a timeout; a slow answer never delays a stop (agent thread).
    timeout_sec: float = 60.0
    retries_on_timeout: int = 1
    keep_brief_min: float = 15.0  # a failed refresh keeps the last valid brief this long (marked)
    desk_max_tokens: int = 300  # a brief is ~150-230 tokens; a lower cap ends the answer sooner
    exec_max_tokens: int = 700
    # cadence
    loop_sec: float = 1.0  # code loop: stops, target, hard flat, quotes — every second
    brief_every_sec: float = 600.0  # each desk re-briefs at least this often while trading is armed
    brief_min_gap_sec: float = 120.0  # and at most this often, even on material change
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
    max_trades_day: int = 6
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
