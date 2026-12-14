"""Hedged option buying: the long ATM straddle (owner 2026-12-12 02:49: "divide the capital as suitable and use
it to buy options on both sides (CE / PE) as required").

A long straddle buys the at-the-money call AND put in equal lots. It needs no direction: it pays when the index
moves far enough either way to outrun the two premiums' decay; it loses to theta when the index sits still.
Intraday on Nifty weeklies that is a narrow case, so the plan is offered only when all of these hold
(provisional; every reason a plan is blocked is shown):

* a catalyst — a scheduled release within ``EVENT_WINDOW_MIN`` (opt.EVENT_CALENDAR), or a COMPRESSION: the last
  ``COMPRESS_BARS`` 1-minute bars span ≤ ``COMPRESS_FRAC`` × the mean daily range of the last 5 sessions (a coil
  before expansion);
* cheap volatility — effective IV percentile ≤ ``MAX_IVP`` (a long straddle is long vega; never buy rich IV);
* a two-sided market — |market_read| ≤ ``MAX_LEAN`` (a directional market is traded with one leg instead);
* reachable payoff — the index move that pays the target, ≈ ``TP_FRAC`` × premium / (2 × 0.5 delta) …
  simplified to TP_FRAC × S / 1.0, within ``MAX_MOVE_FRAC`` × the mean daily range;
* time — between ``START`` and ``END`` and not on the expiry day (theta and pin risk);
* both legs liquid (fresh quotes, spread ≤ opt.SPREAD_HARD_MAX).

Two-leg sizing: equal lots on both legs (delta-neutral at the money), so the capital splits in proportion to the
two premiums; AFFORD sizing on the PAIR — cash per pair = (CE ask + PE ask) × lot + both legs' costs, loss at
the stop = ``SL_FRAC`` × the pair premium (agents/risk.py ``check_structure``).

Management (``step_structure``, on the combined bid of both legs): stop at −``SL_FRAC``; target +``TP_FRAC``;
breakeven (+ costs) once +``BE_FRAC``; then a give-back trail of ``TRAIL_FRAC`` of the best combined value;
time stop after ``TIME_STOP_MIN`` unless +``PAID_FRAC``; the hard flat. No partial exits.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

from agents.facts import leg_quote

__all__ = ["STRATEGY_ID", "step_structure", "straddle_plan"]

STRATEGY_ID = "long_straddle"
EVENT_WINDOW_MIN = 45
COMPRESS_BARS = 30
COMPRESS_FRAC = 0.30
MAX_IVP = 40.0
MAX_LEAN = 0.20
TP_FRAC = 0.30
SL_FRAC = 0.20
BE_FRAC = 0.15
TRAIL_FRAC = 0.10
PAID_FRAC = 0.10
TIME_STOP_MIN = 30
MAX_MOVE_FRAC = 0.5
START = dt.time(9, 45)
END = dt.time(14, 30)
REVIEW_MIN = 15  # a standing straddle plan is re-offered once per this many minutes


def _f(x: Any) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def _event_soon(events: Mapping[str, Any] | None, now: dt.datetime) -> str | None:
    for name, ev in (events or {}).items():
        if not isinstance(ev, Mapping) or str(ev.get("date")) != now.date().isoformat():
            continue
        start = dt.datetime.combine(now.date(), dt.time.fromisoformat(str(ev["start"])), now.tzinfo)
        if dt.timedelta(0) <= start - now <= dt.timedelta(minutes=EVENT_WINDOW_MIN):
            return f"{name} at {ev['start']}"
    return None


def straddle_plan(
    view: Mapping[str, Any], cfg: Any, now: dt.datetime, read: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """The ATM straddle plan for this moment, or None without a chain. ``blocked`` names the first unmet
    condition; ``conditions`` lists every check."""
    opt = view.get("options") or {}
    rows = [r for r in opt.get("rows") or [] if r.get("strike") is not None]
    atm = _f((opt.get("desk") or {}).get("atm_strike"))
    if not rows or atm is None:
        return None
    exp = sorted({str(r.get("expiry")) for r in rows if r.get("expiry")})
    expiry = exp[0] if exp else None
    rows = [r for r in rows if expiry is None or str(r.get("expiry")) == expiry]
    legs = {}
    for side in ("CE", "PE"):
        r = next((x for x in rows if x.get("type") == side and abs(float(x["strike"]) - atm) < 1e-6), None)
        if r is None:
            return None
        q = leg_quote(view, r, now)
        legs[side] = {
            "side": side,
            "strike": atm,
            "symbol": r.get("symbol"),
            "bid": q["bid"],
            "ask": q["ask"],
            "delta": _f(r.get("delta")),
            "fresh": q["fresh"],
            "expiry": r.get("expiry"),
        }
    fut = _f((view.get("orderbook") or {}).get("last_price")) or _f((view.get("live") or {}).get("price"))
    bars = [b for b in view.get("bars") or [] if not b.get("forming") and b.get("h") is not None]
    prev = [p for p in view.get("previous") or [] if _f(p.get("high")) is not None and _f(p.get("low")) is not None]
    day_rng = sum(float(p["high"]) - float(p["low"]) for p in prev[:5]) / len(prev[:5]) if prev else None
    ivp = _f((view.get("vol_gate") or {}).get("effective_ivp"))
    score = _f((read or {}).get("score"))
    events = dict(getattr(cfg.opt, "EVENT_CALENDAR", None) or {})
    cond: dict[str, Any] = {}
    ce, pe = legs["CE"], legs["PE"]
    fresh = bool(ce["fresh"] and pe["fresh"] and ce["ask"] and pe["ask"] and ce["bid"] and pe["bid"])
    s = (float(ce["ask"]) + float(pe["ask"])) if fresh else None
    cond["time"] = START <= now.time() <= END
    cond["not_expiry_day"] = expiry is None or expiry[:10] != now.date().isoformat()
    ev = _event_soon(events, now)
    span = (
        max(float(b["h"]) for b in bars[-COMPRESS_BARS:]) - min(float(b["l"]) for b in bars[-COMPRESS_BARS:])
        if len(bars) >= COMPRESS_BARS
        else None
    )
    coil = span is not None and day_rng is not None and span <= COMPRESS_FRAC * day_rng
    cond["catalyst"] = ev or (f"compression: {span:.0f} pts in {COMPRESS_BARS} min" if coil else None)
    cond["cheap_iv"] = ivp is not None and ivp <= MAX_IVP
    cond["two_sided"] = score is not None and abs(score) <= MAX_LEAN
    spread_ok = fresh and all(
        (float(x["ask"]) - float(x["bid"])) / float(x["ask"]) <= float(cfg.opt.SPREAD_HARD_MAX) for x in (ce, pe)
    )
    cond["liquid"] = spread_ok
    need_move = (
        None if s is None else TP_FRAC * s / max(abs(float(ce["delta"] or 0.5)) + abs(float(pe["delta"] or 0.5)), 0.5)
    )
    cond["reachable"] = need_move is not None and day_rng is not None and need_move <= MAX_MOVE_FRAC * day_rng
    order = ("time", "not_expiry_day", "liquid", "cheap_iv", "two_sided", "catalyst", "reachable")
    blocked = next((k for k in order if not cond[k]), None)
    bucket = now.replace(minute=now.minute - now.minute % REVIEW_MIN, second=0, microsecond=0)
    plan: dict[str, Any] = {
        "strategy": STRATEGY_ID,
        "name": "Long ATM straddle (hedged option buying)",
        "side": "BOTH",
        "structure": "STRADDLE",
        "archetype": "VOLATILITY",
        "family": "options",
        "strike": atm,
        "expiry": expiry,
        "signal_ts": bucket.isoformat(timespec="seconds"),
        "nifty_fut": fut,
        "legs": [ce, pe],
        "entry_premium": None if s is None else round(s, 2),
        "stop_premium": None if s is None else round(s * (1 - SL_FRAC), 2),
        "target_premium": None if s is None else round(s * (1 + TP_FRAC), 2),
        "paid_premium": None if s is None else round(s * (1 + PAID_FRAC), 2),
        "reward_risk": round(TP_FRAC / SL_FRAC, 2),
        "time_stop_min": TIME_STOP_MIN,
        "delta": None,
        "points_to_target": None if need_move is None else round(need_move, 1),
        "ivp": ivp,
        "market_read": read,
        "at_level": cond["catalyst"] or None,
        "conditions": cond,
        "management": {
            "structure": "STRADDLE",
            "sl_frac": SL_FRAC,
            "tp_frac": TP_FRAC,
            "be_frac": BE_FRAC,
            "trail_frac": TRAIL_FRAC,
            "time_stop_min": TIME_STOP_MIN,
            "paid_frac": PAID_FRAC,
            "full_exit": ["combined stop", "target", "time stop unpaid", "hard flat", "daily loss limit"],
        },
        "exit_rule": f"sell both legs at +{TP_FRAC:.0%} / −{SL_FRAC:.0%} of the pair premium; breakeven at "
        f"+{BE_FRAC:.0%}, then a {TRAIL_FRAC:.0%} give-back trail; {TIME_STOP_MIN} min unless +{PAID_FRAC:.0%}",
    }
    if blocked:
        plan["blocked"] = f"STRADDLE_{blocked.upper()}"
    return plan


def step_structure(
    m: dict[str, Any], combined_bid: float | None, now: dt.datetime, hard_flat: dt.time, opened: dt.datetime
) -> tuple[str, str]:
    """(HOLD | PROTECT | CLOSE, reason) on the pair's combined bid. ``m``: entry, stop, best, be_done, …"""
    if now.time() >= hard_flat:
        return "CLOSE", "HARD_FLAT"
    if combined_bid is None:
        return "HOLD", "NO_QUOTE"
    entry = float(m["entry"])
    if combined_bid <= float(m["stop"]):
        return "CLOSE", "BREAKEVEN_STOP" if m.get("be_done") else "STOP"
    if combined_bid >= entry * (1 + float(m["tp_frac"])):
        return "CLOSE", "TARGET"
    m["best"] = max(float(m.get("best") or entry), combined_bid)
    moved = False
    if not m.get("be_done") and combined_bid >= entry * (1 + float(m["be_frac"])):
        m["be_done"] = True
        be = entry + float(m.get("cost_unit") or 0)
        if be > float(m["stop"]):
            m["stop"], moved = round(be, 2), True
    if m.get("be_done"):
        trail = float(m["best"]) * (1 - float(m["trail_frac"]))
        if trail > float(m["stop"]) + 0.05:
            m["stop"], moved = round(trail, 2), True
    if moved:
        return "PROTECT", "BREAKEVEN" if combined_bid < entry * (1 + float(m["be_frac"])) + 1e-9 else "TRAIL"
    held = (now - opened).total_seconds() / 60
    if (
        m.get("time_stop_min") is not None
        and held >= float(m["time_stop_min"])
        and combined_bid < entry * (1 + float(m["paid_frac"]))
    ):
        return "CLOSE", "TIME_STOP"
    return "HOLD", ""
