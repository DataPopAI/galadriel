"""Independent risk approval before every entry (owner brief 2026-12-12 §5.6): code, with the existing limits.

``RiskApprover.review`` turns a central LONG / SHORT decision into APPROVE, REJECT or REQUEST_MODIFICATION:
* every hard limit of the risk code (agents/risk.py ``RiskGuard.check_entry``): trading armed, one position at a
  time (maximum simultaneous positions = 1; the fund trades one instrument, so correlated / concentrated
  exposure is that one position), entry window, trades per day, the daily loss limit (risk.DAILY_LOSS_PCT),
  setup confidence, the plan is live and unblocked, strike / side are the plan's, a fresh quote, the spread,
  stop range, reward/risk ≥ risk.MIN_RR, AFFORD sizing on the stop, the option's top-5 book depth;
* REQUEST_MODIFICATION when only the price moved since the plan (its stop distance or reward/risk no longer
  hold at the live ask): the next snapshot's plan is the modification; nothing is executed now;
* an approval carries its id and expires after ``APPROVAL_TTL_SEC``; Execution refuses an expired one.

No threshold is invented here: every number comes from config/constants.yaml or agents/settings.py.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping
from typing import Any

from agents.risk import PaperBook, Quote, RiskGuard

__all__ = ["APPROVAL_TTL_SEC", "MODIFY_REASONS", "RiskApprover", "review_structure"]

APPROVAL_TTL_SEC = 20.0
MODIFY_REASONS = frozenset({"STOP_WIDER_THAN_PLAN", "RR_BELOW_MIN", "TARGET_BELOW_ENTRY"})


class RiskApprover:
    def __init__(self, guard: RiskGuard) -> None:
        self.guard = guard

    def review(  # noqa: PLR0917
        self,
        decision: Mapping[str, Any],
        setup: Mapping[str, Any],
        q: Quote | None,
        book: PaperBook,
        now: dt.datetime,
        t_open: dt.time,
        t_close: dt.time,
        armed: bool,
        plan: Mapping[str, Any] | None,
        size_mult: float,
    ) -> dict[str, Any]:
        p = decision.get("plan") or {}
        req = {
            "strategy": p.get("strategy"),
            "side": p.get("side"),
            "strike": p.get("strike"),
            "stop_premium": p.get("stop_premium"),
            "target_premium": p.get("target_premium"),
            "confidence": float(setup.get("confidence") or 0) / 100,
            "lots": None,
        }
        base: dict[str, Any] = {
            "ts": now.isoformat(timespec="seconds"),
            "request": req,
            "decision_id": decision.get("decision_id"),
        }
        try:
            exp = dt.datetime.fromisoformat(str(decision.get("decision_expiry")))
        except ValueError:
            exp = now
        if decision.get("decision") not in ("LONG", "SHORT"):
            return {**base, "verdict": "REJECT", "reason": "NOT_A_TRADE_DECISION"}
        if exp < now:
            return {**base, "verdict": "REJECT", "reason": "DECISION_EXPIRED"}
        if None in (req["strike"], req["stop_premium"], req["target_premium"]):
            return {**base, "verdict": "REJECT", "reason": "INCOMPLETE_PLAN"}
        v = self.guard.check_entry(req, q, book, now, t_open, t_close, armed, plan, size_mult)
        detail = dict(v.detail or {})
        if not v.ok:
            verdict = "REQUEST_MODIFICATION" if v.reason in MODIFY_REASONS else "REJECT"
            return {**base, "verdict": verdict, "reason": v.reason, "detail": detail}
        return {
            **base,
            "verdict": "APPROVE",
            "reason": "APPROVED",
            "approval_id": f"A{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:8]}",
            "expires": (now + dt.timedelta(seconds=APPROVAL_TTL_SEC)).isoformat(timespec="seconds"),
            "lots": v.lots,
            "entry": v.entry,
            "stop": v.stop,
            "target": v.target,
            "detail": detail,
            "limits": {
                "daily_loss_room": round(self.guard.rooms(book).daily, 2),
                "trades_today": book.entries_today(),
                "max_trades_day": self.guard.s.max_trades_day or None,  # None = no cap
                "max_positions": 1,
            },
        }


def review_structure(  # noqa: PLR0917
    approver: RiskApprover,
    decision: Mapping[str, Any],
    setup: Mapping[str, Any],
    qce: Quote | None,
    qpe: Quote | None,
    book: PaperBook,
    now: dt.datetime,
    t_open: dt.time,
    t_close: dt.time,
    armed: bool,
    plan: Mapping[str, Any] | None,
    size_mult: float,
) -> dict[str, Any]:
    """Risk approval of a two-leg (straddle) decision: the same limits, sized on the pair (check_structure)."""
    base: dict[str, Any] = {
        "ts": now.isoformat(timespec="seconds"),
        "decision_id": decision.get("decision_id"),
        "structure": "STRADDLE",
    }
    try:
        exp = dt.datetime.fromisoformat(str(decision.get("decision_expiry")))
    except ValueError:
        exp = now
    if decision.get("decision") != "STRADDLE":
        return {**base, "verdict": "REJECT", "reason": "NOT_A_TRADE_DECISION"}
    if exp < now:
        return {**base, "verdict": "REJECT", "reason": "DECISION_EXPIRED"}
    if plan is None:
        return {**base, "verdict": "REJECT", "reason": "PLAN_GONE"}
    g = approver.guard
    v = g.check_structure(
        plan, qce, qpe, book, now, t_open, t_close, armed, float(setup.get("confidence") or 0) / 100, size_mult
    )
    if not v.ok:
        verdict = "REQUEST_MODIFICATION" if v.reason in MODIFY_REASONS else "REJECT"
        return {**base, "verdict": verdict, "reason": v.reason, "detail": dict(v.detail or {})}
    return {
        **base,
        "verdict": "APPROVE",
        "reason": "APPROVED",
        "approval_id": f"A{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:8]}",
        "expires": (now + dt.timedelta(seconds=APPROVAL_TTL_SEC)).isoformat(timespec="seconds"),
        "lots": v.lots,
        "entry": v.entry,
        "stop": v.stop,
        "target": v.target,
        "detail": dict(v.detail or {}),
        "limits": {
            "daily_loss_room": round(g.rooms(book).daily, 2),
            "trades_today": book.entries_today(),
            "max_trades_day": g.s.max_trades_day or None,  # None = no cap
            "max_positions": 1,
        },
    }
