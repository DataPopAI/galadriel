"""The clearance protocol — one deterministic answer per request, always with the full breakdown
(Risk §8; §4.1 request, §8.2 response, §8.3 codes).

``clearance_respond`` is a pure function of (request, desk state, context, config): no clock, no I/O,
no randomness. Identical inputs give a byte-identical response (§8.4; acceptance test 18). The caller
measures CLEARANCE_TIMEOUT_MS; a late answer is a refusal (``timed_out``).
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.risk.halts import HaltBook
from engine.risk.ledger import Ledger
from engine.risk.limits import (
    blackout_check,
    delta_caps,
    exposure,
    limit_state,
    loss_limits,
)
from engine.risk.sizing import BaseRisk, Multipliers, Room, base_risk, rr_validate, size_lots

REQUIRED = ("proposal_id", "premium_per_lot", "max_loss_per_lot", "risk_per_lot", "rr", "strategy", "symbol",
            "type")  # fmt: skip


@dataclass(frozen=True)
class Context:
    """What the desk reads at decision time; every field from the live feed or the broker, never filled in."""

    mode: str  # effective_mode of this order (Execution §6.2B.7.3)
    now: dt.time
    session_open: dt.time
    session_end: dt.time
    lot_size: int | None
    underlying: float | None
    iv_atm: float | None
    session_minutes: float | None
    ecs_min_eff: float
    open_positions: Sequence[Mapping[str, Any]] = ()  # this ledger's: symbol, type, lots, delta, unrealised, max_loss
    pooled_outcomes: Sequence[int] = ()  # PAPER + LIVE in trade order (r₁, §6.2B.7.1)
    recon_clean: bool = True
    kill_switch: bool = False


@dataclass
class DeskState:
    """Per-ledger risk state. ``books`` is keyed by mode; a HARD halt on either is a hard halt on both."""

    ledgers: dict[str, Ledger]
    books: dict[str, HaltBook] = field(default_factory=lambda: {"PAPER": HaltBook(), "LIVE": HaltBook()})
    perf_mult: dict[str, float] = field(default_factory=lambda: {"PAPER": 1.0, "LIVE": 1.0})
    dd_mult: dict[str, float | None] = field(default_factory=lambda: {"PAPER": None, "LIVE": None})
    goal_mult: dict[str, float] = field(default_factory=lambda: {"PAPER": 1.0, "LIVE": 1.0})


def _resp(req: Mapping[str, Any], lots: int, reason: str, **kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "proposal_id": req.get("proposal_id"),
        "approved_lots": lots,
        "reason": reason,
        "risk_budget": round(float(kw.get("risk_budget", 0.0)), 2),
        "effective_risk_pct": round(float(kw.get("effective_risk_pct", 0.0)), 6),
        "multipliers": kw.get("multipliers", {"performance": 1.0, "goal": 1.0, "drawdown": 1.0}),
        "limits_remaining": kw.get("limits_remaining", {"daily": 0.0, "weekly": 0.0, "monthly": 0.0}),
        "max_loss_if_filled": round(float(kw.get("max_loss_if_filled", 0.0)), 2),
        "rr_checked": round(float(kw.get("rr_checked", 0.0)), 4),
        "flags": sorted(set(kw.get("flags", ()))),
        "message": kw.get("message", ""),
        "mode": kw.get("mode"),
    }
    if "base" in kw:
        out["base_risk"] = kw["base"]
    return out


def canonical(resp: Mapping[str, Any]) -> str:
    """The byte form for audit and the determinism test."""
    return json.dumps(resp, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def clearance_respond(req: Mapping[str, Any], st: DeskState, ctx: Context, cfg: Any) -> dict[str, Any]:
    """§8. Check order: kill switch → hard halts (either ledger) → this ledger's soft halts → reconciliation
    → blackout → unevaluable inputs → goal stop → no addition to losers → R:R → sizing chain."""
    r = cfg.risk
    mode = ctx.mode
    missing = [k for k in REQUIRED if req.get(k) is None]
    if missing:
        return _resp(req, 0, "POSITION_LIMIT", flags=["REQUEST_INCOMPLETE"], message=f"missing {missing}", mode=mode)
    if ctx.kill_switch or bool(r.KILL_SWITCH):
        return _resp(req, 0, "KILL_SWITCH_ACTIVE", mode=mode)
    led = st.ledgers.get(mode)
    if led is None:
        return _resp(req, 0, "CAPITAL_UNKNOWN", message=f"no {mode} ledger seeded", mode=mode)
    book = st.books[mode]
    for m, b in st.books.items():
        h = b.blocking()
        if h is not None and h.hard:
            return _resp(req, 0, b.clearance_code() or h.kind, flags=[f"HARD_HALT:{h.kind}:{m}"], message=h.detail,
                         mode=mode)  # fmt: skip
    h = book.blocking()
    if h is not None:
        return _resp(
            req, 0, book.clearance_code() or h.kind, flags=[f"SOFT_HALT:{h.kind}"], message=h.detail, mode=mode
        )
    if mode == "LIVE" and not ctx.recon_clean:
        return _resp(req, 0, "RECONCILIATION_FAILED", mode=mode)
    bo = blackout_check(ctx.now, ctx.session_open, ctx.session_end, cfg)
    if bo is not None:
        return _resp(req, 0, "BLACKOUT_WINDOW", flags=[bo], mode=mode)
    if not ctx.lot_size:
        return _resp(req, 0, "POSITION_LIMIT", flags=["LOT_SIZE_UNKNOWN"], mode=mode)
    lim = loss_limits(led.equity_start_of_day, led.equity_start_of_week, led.equity_start_of_month, r)
    ls = limit_state(led.equity_current, {"daily": led.equity_start_of_day, "weekly": led.equity_start_of_week,
                                          "monthly": led.equity_start_of_month}, led.peak_equity, lim, r)  # fmt: skip
    remaining = {"daily": round(ls.room_daily, 2), "weekly": round(ls.room_weekly, 2),
                 "monthly": round(ls.room_monthly, 2)}  # fmt: skip
    mults = {"performance": st.perf_mult[mode], "goal": st.goal_mult[mode],
             "drawdown": 1.0 if st.dd_mult[mode] is None else float(st.dd_mult[mode] or 0.0)}  # fmt: skip
    common = {"limits_remaining": remaining, "multipliers": mults, "mode": mode}
    for br, code in (("MAX_DRAWDOWN", "DRAWDOWN_HALT"), ("MONTHLY_LOSS", "MONTHLY_LIMIT_REACHED"),
                     ("WEEKLY_LOSS", "WEEKLY_LIMIT_REACHED"), ("DAILY_LOSS", "DAILY_LIMIT_REACHED")):  # fmt: skip
        if br in ls.breaches:  # the halt is imposed by the 1-s loop; the clearance never waits for it
            return _resp(req, 0, code, flags=[f"BREACH:{br}", *lim.flags], **common)
    caps = delta_caps(lim.daily, ctx.underlying, ctx.iv_atm, ctx.session_minutes)
    expo = exposure(ctx.open_positions, ctx.lot_size)
    if caps is None or expo is None:
        why = "net-delta cap needs underlying, ATM IV, session minutes and every open delta"
        return _resp(req, 0, "POSITION_LIMIT", flags=["EXPOSURE_UNEVALUABLE"], message=why, **common)
    if mults["goal"] <= 0.0:
        return _resp(req, 0, "GOAL_ACHIEVED_STOP", **common)
    for p in ctx.open_positions:
        if p.get("symbol") == req["symbol"] and float(p.get("unrealised") or 0.0) < 0:
            return _resp(req, 0, "POSITION_LIMIT", flags=["NO_ADDITION_TO_LOSER"], **common)
        if p.get("type") != req["type"] and str(cfg.exe.OPPOSITE_SIDE_POLICY) == "BLOCK":
            return _resp(req, 0, "POSITION_LIMIT", flags=["OPPOSITE_SIDE_BLOCKED"], **common)
    rr = rr_validate(req, r)
    if not rr.ok:
        return _resp(
            req, 0, "RR_BELOW_MINIMUM", rr_checked=rr.rr_net, flags=list(rr.flags), message=rr.detail, **common
        )
    exp = led.expectancy(r)
    base: BaseRisk = base_risk(list(ctx.pooled_outcomes), exp.win_rate, exp.payoff, exp.n, r)
    base_view = {"pct": round(base.pct, 6), "source": base.source, "derivation": base.derivation(r)}
    if base.source == "ZERO_NEGATIVE_EDGE":
        return _resp(req, 0, "NEGATIVE_EXPECTANCY", flags=list(base.flags), base=base_view, rr_checked=rr.rr_net,
                     **common)  # fmt: skip
    sz = size_lots(
        req,
        base,
        Multipliers(mults["performance"], mults["goal"], mults["drawdown"], book.resume_mult()),
        Room(
            ls.room_daily,
            ls.room_weekly,
            ls.room_monthly,
            max(0.0, float(r.MAX_TOLERABLE_DD) * led.peak_equity - (led.peak_equity - led.equity_current)),
        ),
        led.sizing_base(r),
        led.deployable_cash(r),
        sum(int(p["lots"]) for p in ctx.open_positions),
        sum(float(p.get("max_loss") or 0.0) for p in ctx.open_positions),
        len(ctx.open_positions),
        ctx.ecs_min_eff,
        ctx.lot_size,
        cfg,
    )
    lots = sz.lots
    flags = [*base.flags, *sz.flags, *rr.flags, *lim.flags]
    if lots > 0:
        delta = req.get("delta")
        if delta is None:
            return _resp(req, 0, "POSITION_LIMIT", flags=[*flags, "EXPOSURE_UNEVALUABLE"], base=base_view, **common)
        side = 1.0 if req["type"] == "CE" else -1.0
        per_lot = ctx.lot_size * abs(float(delta))
        room_units = caps - abs(expo[0] + 0.0)
        fit = int(room_units // per_lot) if per_lot > 0 else lots
        if side * expo[0] < 0:  # opposite direction already blocked above; defensive
            fit = 0
        if fit < lots:
            flags.append("NET_DELTA_CAP")
            lots = max(0, fit)
            if lots == 0:
                return _resp(req, 0, "POSITION_LIMIT", flags=flags, base=base_view, rr_checked=rr.rr_net, **common,
                             message=f"net delta {expo[0]:.0f} of cap {caps:.0f} units")  # fmt: skip
    reason = sz.reason if lots == 0 else ("RESUME_PROBATION" if book.resume_mult() < 1.0 else "APPROVED")
    return _resp(req, lots, reason, risk_budget=sz.risk_budget, effective_risk_pct=sz.effective_risk_pct,
                 max_loss_if_filled=lots * float(req["max_loss_per_lot"]), rr_checked=rr.rr_net, flags=flags,
                 message=sz.message, base=base_view, **common)  # fmt: skip


def timed_out(resp: Mapping[str, Any] | None, elapsed_ms: float, cfg: Any) -> dict[str, Any] | None:
    """§8.4 / acceptance test 20: no answer inside CLEARANCE_TIMEOUT_MS is a refusal; the trade does not occur."""
    if resp is None or elapsed_ms > float(cfg.risk.CLEARANCE_TIMEOUT_MS):
        return None
    return dict(resp)
