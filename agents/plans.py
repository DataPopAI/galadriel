"""Code-computed trade plans for the Execution agent — one per live strategy signal.

For every strategy candidate that fired in the last ``CANDIDATE_MAX_AGE_SEC``, code works out what the
registry says the trade is (``engine.strat.guards.strategy_exit_plan``: direction, delta band, time stop,
minimum target, thesis level, thesis exit rule) and turns it into option-premium numbers on the best
liquid strike, so the Execution agent chooses between ready, correct plans instead of doing arithmetic:

* strike: the trade-expiry leg of the signal's side whose |delta| sits in the strategy's delta band (floor
  0.35), tightest spread first; nearest to the band's middle if none sits inside;
* entry premium: the live ask;
* invalidation (index points): the signal's level ∓ ``STOP_BUFFER_PTS`` (beyond the level the thesis is wrong);
  with no level, the signal price ∓ min_target_pts / 2;
* stop premium ≈ ask − |delta| × points to the invalidation, clamped to 5 % … opt.PREMIUM_STOP_PCT below
  the ask (the risk code's range); target premium ≈ ask + |delta| × max(min_target_pts, points to target);
* blocked when the spread is over opt.SPREAD_HARD_MAX or reward/risk is under risk.MIN_RR;
* blocked as ``LEVEL_TOO_FAR_FROM_PRICE`` when the invalidation is more than ``STOP_MAX_MULT`` × the minimum
  target (≥ ``STOP_MAX_FLOOR_PTS``) from price: the trigger's level is stale, not a trade at the level;
* blocked as ``NOT_AT_KEY_LEVEL`` unless the futures price is within ``AT_LEVEL_PTS`` of a key support (a CE)
  or resistance (a PE) as the levels stand now (owner 2026-12-06 03:02: no entries at random price levels);
  ``at_level`` names the level and its evidence;
* the nearest opposing key level (engine/ind/key_levels.py: a resistance above for a CE, a support below for a
  PE) and the room to it in index points; ``KEY_LEVEL_BEFORE_MIN_TARGET`` when that level stands before the
  strategy's minimum target (owner 2026-12-06: trade into room, not into a wall);
* reward/risk on premium, and the minimum-target premium that counts as "paid" for the time stop.

Delta-only estimates (gamma helps a long option, theta hurts it): they are starting points the agent may
tighten, not promises.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

from agents.facts import near_atm_quotes
from engine.strat.guards import Candidate, strategy_exit_plan
from engine.strat.registry import Registry

__all__ = ["CANDIDATE_MAX_AGE_SEC", "STOP_BUFFER_PTS", "at_key_level", "trade_plans"]

CANDIDATE_MAX_AGE_SEC = 600.0
STOP_BUFFER_PTS = 5.0
STOP_MAX_MULT = 2.0  # the invalidation may be at most this × the strategy's minimum target from price …
AT_LEVEL_PTS = 8.0  # the entry must be within this of a key support (CE) / resistance (PE)
STOP_MAX_FLOOR_PTS = 30.0  # … and at least this (2026-12-04 replay: a sweep of the day's low re-fired 260 pts above it)
DELTA_FLOOR = 0.35
MIN_STOP_FRAC = 0.05


def _f(x: Any) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def _pick_strike(opts: list[dict[str, Any]], band: tuple[float, float]) -> dict[str, Any] | None:
    lo, hi = max(DELTA_FLOOR, min(band)), max(band)
    live = [o for o in opts if _f(o.get("ask")) and _f(o.get("bid")) and _f(o.get("delta")) is not None]
    if not live:
        return None

    def spread(o: Mapping[str, Any]) -> float:
        a, b = float(o["ask"]), float(o["bid"])
        return (a - b) / a if a > 0 else 9.9

    inside = [o for o in live if lo <= abs(float(o["delta"])) <= hi]
    if inside:
        return min(inside, key=spread)
    floor = [o for o in live if abs(float(o["delta"])) >= DELTA_FLOOR]
    mid = (lo + hi) / 2
    return min(floor or live, key=lambda o: abs(abs(float(o["delta"])) - mid))


def _exit_text(raw: Mapping[str, Any], thesis_exit: Any) -> str:
    """The strategy's own exit, wherever its registration keeps it (registry ``exit_rule``; knowledge setups'
    ``options_translation.stop_basis`` / ``target_rule``)."""
    ot = raw.get("options_translation") or {}
    parts = [str(thesis_exit or ""), f"stop: {ot['stop_basis']}" if ot.get("stop_basis") else "",
             f"target: {ot['target_rule']}" if ot.get("target_rule") else ""]  # fmt: skip
    return " ".join(" ".join(p for p in parts if p).split())[:400]


def trade_plans(view: Mapping[str, Any], reg: Registry, cfg: Any, now: dt.datetime) -> list[dict[str, Any]]:
    fut = _f((view.get("orderbook") or {}).get("last_price")) or _f((view.get("live") or {}).get("price"))
    if fut is None:
        return []
    quotes = near_atm_quotes(view, 4)
    plans: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in reversed((view.get("strategies") or {}).get("candidates") or []):
        sid, side = str(c.get("strategy") or ""), str(c.get("dir") or "")
        try:
            age = (now - dt.datetime.fromisoformat(str(c["ts"]))).total_seconds()
        except (KeyError, ValueError):
            continue
        if age > CANDIDATE_MAX_AGE_SEC or sid in seen or sid not in reg.entries or side not in {"CE", "PE"}:
            continue
        seen.add(sid)
        e = reg.get(sid)
        cand = Candidate(sid, side, str(c.get("relation") or ""), str(c.get("relation") or ""),
                         float(c.get("price") or fut), str(c["ts"]), c.get("level"), _f(c.get("level_price")),
                         _f(c.get("target")))  # fmt: skip
        ep = strategy_exit_plan(cand, e, cfg)
        if ep is None:
            continue
        up = 1.0 if side == "CE" else -1.0
        level = ep["level_price"]
        min_t = float(ep["min_target_pts"])
        invalid = float(level) - up * STOP_BUFFER_PTS if level is not None else cand.signal_price - up * min_t / 2
        ot = e.raw.get("options_translation") or {}
        floor = _f(ot.get("stop_floor_pts"))
        if floor is not None and (fut - invalid) * up < floor:  # the setup's own minimum stop distance
            invalid = fut - up * floor
        stop_pts = (fut - invalid) * up
        tgt = ep["target_price"]
        tgt_pts = max(min_t, (float(tgt) - fut) * up) if tgt is not None else min_t
        if "1.5 * stop" in str(ot.get("target_rule") or ""):  # knowledge setups: max(15, 1.5 × stop distance)
            tgt_pts = max(tgt_pts, 1.5 * stop_pts)
        plan: dict[str, Any] = {
            "strategy": sid, "name": e.raw.get("name"), "side": side, "signal_ts": c["ts"], "age_sec": int(age),
            "signal_price": cand.signal_price, "nifty_fut": fut, "level_price": level,
            "thesis_target": tgt, "target_source": ep["target_source"], "invalidation": round(invalid, 2),
            "points_to_invalidation": round(stop_pts, 2), "points_to_target": round(tgt_pts, 2),
            "time_stop_min": ep["time_stop_min"], "min_target_pts": min_t, "delta_band": ep["delta_band"],
            "agreeing": c.get("agreeing") or [], "why": c.get("why") or [],
            "exit_rule": _exit_text(e.raw, ep["thesis_exit"]),
        }  # fmt: skip
        if stop_pts <= 0:
            plan["blocked"] = "PRICE_ALREADY_BEYOND_INVALIDATION"
            plans.append(plan)
            continue
        if stop_pts > max(STOP_MAX_FLOOR_PTS, STOP_MAX_MULT * min_t):
            # the signal's level is far from where price is now: a stale trigger, not a trade at the level
            plan["blocked"] = "LEVEL_TOO_FAR_FROM_PRICE"
            plans.append(plan)
            continue
        leg = _pick_strike([q for q in quotes if q.get("type") == side], tuple(ep["delta_band"]))
        if leg is None:
            plan["blocked"] = "NO_LIQUID_STRIKE"
            plans.append(plan)
            continue
        ask, bid, d = float(leg["ask"]), float(leg["bid"]), abs(float(leg["delta"]))
        max_stop = float(cfg.opt.PREMIUM_STOP_PCT)  # the premium backstop (Options §9.2)
        stop = ask - d * stop_pts
        stop = min(ask * (1 - MIN_STOP_FRAC), max(ask * (1 - max_stop), stop))
        target = ask + d * tgt_pts
        plan.update({
            "strike": leg["strike"], "symbol": leg.get("symbol"), "delta": round(d, 3), "bid": bid, "ask": ask,
            "spread_pct": round(100 * (ask - bid) / ask, 2), "entry_premium": round(ask, 2),
            "stop_premium": round(stop, 2), "target_premium": round(target, 2),
            "paid_premium": round(ask + d * min_t, 2),
            "reward_risk": round((target - ask) / (ask - stop), 2) if ask > stop else None,
        })  # fmt: skip
        if (ask - bid) / ask > float(cfg.opt.SPREAD_HARD_MAX):
            plan["blocked"] = "SPREAD_TOO_WIDE"
        elif plan["reward_risk"] is not None and plan["reward_risk"] < float(cfg.risk.MIN_RR):
            plan["blocked"] = "REWARD_RISK_BELOW_MIN_RR"
        _room(plan, view, fut, up, min_t)
        plan["at_level"] = at_key_level(view, fut, side)
        if not plan.get("blocked") and plan["at_level"] is None:
            plan["blocked"] = "NOT_AT_KEY_LEVEL"
        if not plan.get("blocked") and plan.get("room_pts") is not None and plan["room_pts"] < min_t:
            plan["blocked"] = "KEY_LEVEL_BEFORE_MIN_TARGET"
        plans.append(plan)
    return plans


def at_key_level(view: Mapping[str, Any], fut: float, side: str) -> str | None:
    """The key support (CE) / resistance (PE) price stands at now, with its evidence; None when none."""
    role = "SUPPORT" if side == "CE" else "RESISTANCE"
    for lv in view.get("key_levels") or []:
        if lv.get("role") == role and float(lv["low"]) - AT_LEVEL_PTS <= fut <= float(lv["high"]) + AT_LEVEL_PTS:
            src = " + ".join(list(lv.get("sources") or [])[:3])
            return f"at key {role.lower()} {float(lv['price']):.0f} ({src})"
    return None


def _room(plan: dict[str, Any], view: Mapping[str, Any], fut: float, up: float, min_t: float) -> None:
    """The nearest key level against the trade and the points to its near edge."""
    role = "RESISTANCE" if up > 0 else "SUPPORT"
    ahead = []
    for lv in view.get("key_levels") or []:
        if lv.get("role") != role:
            continue
        edge = float(lv["low"]) if up > 0 else float(lv["high"])
        d = (edge - fut) * up
        if d > 0:
            ahead.append((d, lv))
    if not ahead:
        plan.update(room_pts=None, next_level=None)
        return
    d, lv = min(ahead, key=lambda x: x[0])
    plan.update(room_pts=round(d, 1), next_level={"price": lv["price"], "score": lv.get("score"),
                                                  "sources": list(lv.get("sources") or [])[:4]})  # fmt: skip
