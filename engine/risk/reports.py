"""Reporting numbers (Risk §10). Refusals are reported as prominently as approvals (§10.4)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from engine.risk.ledger import Ledger


def refusal_counts(responses: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Count by reason code; APPROVED and RESUME_PROBATION included so the ratio is legible."""
    return dict(sorted(Counter(str(r["reason"]) for r in responses).items()))


def daily(  # noqa: PLR0917
    led: Ledger,
    responses: Sequence[Mapping[str, Any]],
    multipliers: Mapping[str, float],
    limits_remaining: Mapping[str, float],
    goal: Mapping[str, Any] | None,
    cfg_risk: Any,
) -> dict[str, Any]:
    """§10.2. One ledger only — LIVE and PAPER are reported separately, never summed."""
    taken = [r for r in responses if int(r.get("approved_lots") or 0) > 0]
    return {
        "mode": led.mode,
        "equity": round(led.equity_current, 2),
        "realised_today": round(led.equity_realised - led.equity_start_of_day + 0.0, 2),
        "unrealised": round(led.unrealised, 2),
        "trades_approved": len(taken),
        "refusals": refusal_counts([r for r in responses if int(r.get("approved_lots") or 0) == 0]),
        "limits_remaining": dict(limits_remaining),
        "drawdown": round(led.drawdown, 6),
        "multipliers": dict(multipliers),
        "goal": dict(goal) if goal else None,
        "sizing_base": round(led.sizing_base(cfg_risk), 2),
    }


def weekly(led: Ledger, cfg_risk: Any, perf_change: tuple[float, float, str]) -> dict[str, Any]:
    """§10.3: expectancy with its CI, the multiplier move with its reason, and the largest loss against its
    predicted maximum (a loss beyond max_loss_if_filled means the stop or the model failed)."""
    e = led.expectancy(cfg_risk)
    worst = min(led.system_trades(), key=lambda t: t.pnl, default=None)
    return {
        "mode": led.mode,
        "n": e.n,
        "win_rate": e.win_rate,
        "win_rate_ci95": e.win_rate_ci,
        "payoff": e.payoff,
        "expectancy_r": e.expectancy_r,
        "expectancy_r_ci95": e.expectancy_r_ci,
        "sample_ok": e.sample_ok,
        "performance_multiplier": {"from": perf_change[0], "to": perf_change[1], "why": perf_change[2]},
        "largest_loss": None
        if worst is None
        else {
            "trade_id": worst.trade_id,
            "pnl": worst.pnl,
            "max_loss_if_filled": worst.max_loss_if_filled,
            "model_failed": -worst.pnl > worst.max_loss_if_filled + 1.0,
        },
    }
