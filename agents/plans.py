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
* blocked as ``LEVEL_TOO_FAR_FROM_PRICE`` when the invalidation is further from price than the stop allowance
  max(``STOP_MAX_FLOOR_PTS``, ``STOP_MAX_MULT`` × the minimum target, ``STOP_MAX_ATR`` × ATR): the trigger's
  level is stale, not a trade at the level;
* volatility-scaled windows (owner 2026-12-06 03:47: a fixed 8 pts misses sweep reversals): a level is a zone
  ± max(``LEVEL_TOL_FLOOR_PTS``, ``LEVEL_TOL_ATR`` × the 1-minute ATR(14)) — stop orders cluster just beyond
  levels (Osler 2003), so a sweep's pool sits a little past the drawn level, by an amount that scales with
  volatility; a reversal enters after the reclaim bar closes, up to the stop allowance from its level;
* every scored level counts for location (``trade_levels``), not only the 3 a side the chart draws;
* blocked as ``NOT_AT_KEY_LEVEL`` unless the futures price is within the level tolerance of a key support (a CE)
  or resistance (a PE) as the levels stand now (owner 2026-12-06 03:02: no entries at random price levels);
  ``at_level`` names the level and its evidence;
* strategy arbitration (engine/strat/arbitration.py, owner 2026-12-06 03:28): the regime gate (REGIME_*), an
  opposite-side strategy within 10 min (TWO_SIDED_MARKET) and no confirmation from another evidence family
  (NO_INDEPENDENT_CONFIRMATION); ``archetype`` / ``family`` / ``regime`` / ``evidence`` are on every plan;
* the nearest opposing key level (engine/ind/key_levels.py: a resistance above for a CE, a support below for a
  PE) and the room to it in index points; ``KEY_LEVEL_BEFORE_MIN_TARGET`` when that level stands before the
  strategy's minimum target (owner 2026-12-06: trade into room, not into a wall);
* a confirmed breakout (arbitration D, owner 2026-12-07 15:12): a plan WITH it counts the broken session
  extreme as its key level and is not blocked as two-sided; a plan AGAINST it is AGAINST_CONFIRMED_BREAKOUT;
* reward/risk on premium, and the minimum-target premium that counts as "paid" for the time stop.

Delta-only estimates (gamma helps a long option, theta hurts it): they are starting points the agent may
tighten, not promises.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

from agents.facts import near_atm_quotes
from engine.mem.approvals import relaxed
from engine.strat.arbitration import (
    ARCHETYPE,
    LEAN_MIN,
    ONE_SIDED_MIN,
    confirmed_breakout,
    evidence,
    family_of,
    market_read,
    market_two_sided,
    regime_block,
)
from engine.strat.guards import Candidate, strategy_exit_plan
from engine.strat.learned import Learned
from engine.strat.position_rules import BE_R, T2_MULT, index_stop
from engine.strat.registry import Registry

__all__ = ["CANDIDATE_MAX_AGE_SEC", "STOP_BUFFER_PTS", "at_key_level", "key_level_at", "trade_plans"]

CANDIDATE_MAX_AGE_SEC = 600.0
LEARNED = Learned()
STOP_BUFFER_PTS = 5.0
STOP_MAX_MULT = 2.0  # the invalidation may be at most this × the strategy's minimum target from price …
STOP_MAX_FLOOR_PTS = 30.0  # … and at least this (2026-12-04 replay: a sweep of the day's low re-fired 260 pts above it)
STOP_MAX_ATR = 3.0  # … or this × the 1-minute ATR on a volatile day (a reclaim bar can be 2-3 ATR long)
LEVEL_TOL_FLOOR_PTS = 5.0  # a key level is a zone ± max(this, LEVEL_TOL_ATR × ATR(14) of 1-minute bars)
LEVEL_TOL_ATR = 1.0
LEVEL_TOL_CAP_PTS = 25.0
AT_LEVEL_PTS = 8.0  # used only when no ATR is known yet (first 14 minutes)
# owner 2026-12-07 15:30 (catch trending moves): archetypes that trade WITH the move, and the score a level ahead
# needs to stop such a trade in a one-sided market (prev-day / weekly anchors score >= 3; today's own high / low 2)
TREND_ARCHETYPES = ("CONTINUATION", "BREAKOUT")
TARGET_MAX_MULT = 2.0
# a reversal (trap, sweep, divergence, exhaustion) needs one of these anchors among its key level's sources
# (engine/ind/key_levels.py labels): the previous day's and week's profile and extremes, the calendar and long
# extremes, the Initial Balance, untouched swing extremes, today's extremes (a sweep of the day's high / low),
# option-OI walls, and swing S/R respected 3+ times. HVNs, today's developing POC / VAH / VAL, order blocks,
# anchored VWAPs and the week open are context, not anchors.
MAJOR_ANCHORS = ("prev-day POC", "prev-day high", "prev-day low", "prev-day VAH", "prev-day VAL", "prev-day close",
                 "week POC", "week VAH", "week VAL", "prev-week", "prev-month", "prev-quarter", "6-month",
                 "52-week", "IB high", "IB low", "untouched", "today high", "today low", "call OI wall",
                 "put OI wall")  # fmt: skip


def major_anchor(lv: Mapping[str, Any]) -> bool:
    """True when a key level carries an important anchor (MAJOR_ANCHORS, or swing S/R touched 3+ times)."""
    for src in lv.get("sources") or []:
        s = str(src)
        if s.startswith(MAJOR_ANCHORS):
            return True
        if s.startswith("swing S/R ×"):
            try:
                if int(s.split("×", 1)[1].split(maxsplit=1)[0]) >= 3:
                    return True
            except (ValueError, IndexError):
                continue
    return False  # the premium-risk target floor may ask at most this × the planned index travel


WALL_MIN_SCORE = 3.0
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
    quotes = near_atm_quotes(view, 4, now)
    # D (engine/strat/arbitration.py): a confirmed break of the session extreme that price is still beyond
    brk = confirmed_breakout((view.get("strategies") or {}).get("fired") or [], now, fut)
    # C (engine/strat/arbitration.py): the market's direction from all the evidence together
    read = market_read(view, fut)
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
        atr = _f((view.get("orderbook") or {}).get("atr_1m"))
        # the stop is on the index (engine/strat/position_rules.py): beyond the level by a volatility buffer and
        # never inside the noise band (1.5 × ATR); with no level, the signal price ∓ min_target / 2
        invalid = index_stop(side, fut, level, atr, max(0.0, (fut - cand.signal_price) * up) + min_t / 2)
        ot = e.raw.get("options_translation") or {}
        floor = _f(ot.get("stop_floor_pts"))
        if floor is not None and (fut - invalid) * up < floor:  # the setup's own minimum stop distance
            invalid = fut - up * floor
        stop_pts = (fut - invalid) * up
        tgt = ep["target_price"]
        tgt_pts = max(min_t, (float(tgt) - fut) * up) if tgt is not None else min_t
        if "1.5 * stop" in str(ot.get("target_rule") or ""):  # knowledge setups: max(15, 1.5 × stop distance)
            tgt_pts = max(tgt_pts, 1.5 * stop_pts)
        # never below the owner's floor risk.MIN_RR × the stop distance (owner 2026-12-07: 1.5)
        tgt_pts = max(tgt_pts, float(cfg.risk.MIN_RR) * stop_pts)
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
        allowance = max(STOP_MAX_FLOOR_PTS, STOP_MAX_MULT * min_t, STOP_MAX_ATR * (atr or 0.0))
        tol = AT_LEVEL_PTS if atr is None else min(LEVEL_TOL_CAP_PTS, max(LEVEL_TOL_FLOOR_PTS, LEVEL_TOL_ATR * atr))
        plan.update(atr_1m=atr, level_tol_pts=round(tol, 1), stop_allowance_pts=round(allowance, 1))
        if stop_pts > allowance:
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
        # the premium expected at the INDEX stop (delta × points + the spread paid back on exit), floored at
        # 5 % of the ask: what sizing and reward/risk use. The option-bid stop itself is only the catastrophic
        # backstop at PREMIUM_STOP_PCT (2026-12-07: a 5 % bid stop, half of it spread, stopped trades in 20 s)
        risk_unit = max(d * stop_pts + (ask - bid), MIN_STOP_FRAC * ask)
        stop = ask - risk_unit
        if risk_unit > max_stop * ask:
            plan["blocked_detail"] = f"index stop {stop_pts:.0f} pts costs {100 * risk_unit / ask:.0f} % of premium"
            plan["blocked"] = "STOP_TOO_WIDE_FOR_PREMIUM"
        # the target is floored at MIN_RR × the PREMIUM risk, not only the index stop: when the 5 % noise floor
        # widens a tight structural stop, a target sized on index points alone fell below 1.5R and the plan was
        # REWARD_RISK_BELOW_MIN_RR (2026-12-07: 806 plans, e.g. 14:58 absorption_breakout CE at R/R 1.39 with
        # the move still running). Owner 2026-12-07 15:30: fix what kept the system out of trends. A target
        # needing more than TARGET_MAX_MULT × the minimum target of index travel is left as it was (blocked).
        need = float(cfg.risk.MIN_RR) * (ask - stop) / d if d > 0 else tgt_pts
        if tgt_pts < need <= TARGET_MAX_MULT * max(min_t, tgt_pts):
            tgt_pts = need
            plan["points_to_target"] = round(tgt_pts, 2)
            plan["target_floor"] = "MIN_RR x premium risk"
        target = ask + d * tgt_pts
        plan.update({
            "strike": leg["strike"], "symbol": leg.get("symbol"), "delta": round(d, 3), "bid": bid, "ask": ask,
            "spread_pct": round(100 * (ask - bid) / ask, 2), "entry_premium": round(ask, 2),
            "stop_premium": round(stop, 2), "target_premium": round(target, 2),
            "paid_premium": round(ask + d * min_t, 2),
            "reward_risk": round((target - ask) / (ask - stop), 2) if ask > stop else None,
            "expiry": leg.get("expiry"),
        })  # fmt: skip
        # the approved trade-management plan (engine/strat/position_rules.py), fixed before entry
        thesis_pts = (float(tgt) - fut) * up if tgt is not None else None
        t2_pts = max(T2_MULT * tgt_pts, thesis_pts or 0.0)
        plan["management"] = {
            "stop_fut": round(invalid, 2), "risk_pts": round(stop_pts, 2), "t1_pts": round(tgt_pts, 2),
            "t2_pts": round(t2_pts, 2), "breakeven_at_r": BE_R, "partial_at_t1": "half (2+ lots); 1 lot: all",
            "trail": "after T1: best index price - k x ATR(14, 1-min), k 3 -> 2 (2R / 4 ATR) -> 1.5 (4R)",
            "backstop_premium": round(ask * (1 - max_stop), 2), "time_stop_min": ep["time_stop_min"],
            "full_exit": ["index stop", "T2", "time stop unpaid", "hard flat", "daily loss limit"],
        }  # fmt: skip
        if (ask - bid) / ask > float(cfg.opt.SPREAD_HARD_MAX):
            plan["blocked"] = "SPREAD_TOO_WIDE"
        elif plan["reward_risk"] is not None and plan["reward_risk"] < float(cfg.risk.MIN_RR):
            plan["blocked"] = "REWARD_RISK_BELOW_MIN_RR"
        arch = ARCHETYPE.get(sid, "UNCLASSIFIED")
        lean = -9.0 if read.get("score") is None else float(read["score"]) * up  # unknown read: never one-sided
        trend_ok = arch in TREND_ARCHETYPES
        plan["market_read"] = read
        # a with-trend continuation in a one-sided market is not stopped by a weak level ahead (today's own
        # high / low, a swing zone): only a level scoring WALL_MIN_SCORE or more is a wall (owner 2026-12-07 15:30)
        _room(plan, view, fut, up, min_t, WALL_MIN_SCORE if trend_ok and lean >= ONE_SIDED_MIN else 0.0)
        hit = key_level_at(view, fut, side, level, allowance, tol)
        if hit is not None and arch == "REVERSAL" and not major_anchor(hit[1]):
            # owner 2026-12-07 18:39: traps happen at every price; a reversal is traded only where the trap sits on
            # an important level (major_anchor) — volume nodes and today's own developing POC / VA are not one
            # (12:03 trapped_reversal CE at "today POC + prev-day HVN + week HVN" and 12:06 divergence CE at
            # "today VAL + prev-day HVN" were both stopped out in a short-term downtrend)
            plan["minor_level"] = f"{hit[0]}: no major anchor"
            hit = None
        plan["at_level"] = None if hit is None else hit[0]
        plan["level_score"] = None if hit is None else hit[1].get("score")
        if plan["at_level"] is None and brk is not None and brk["side"] == side \
                and 0 < (fut - float(brk["level"])) * up <= allowance:  # fmt: skip
            # trading WITH a confirmed breakout: the broken extreme is the key level (owner 2026-12-07 15:12)
            plan["at_level"] = (f"with the confirmed move from {float(brk['level']):.0f} ({brk['strategy']}, "
                                f"{brk['age_min']:.0f} min ago): price {abs(fut - float(brk['level'])):.0f} pts "
                                f"beyond it")  # fmt: skip
        if plan["at_level"] is None and trend_ok and lean >= LEAN_MIN:
            # a with-trend continuation stands at its OWN structure — the pullback extreme, the broken edge, the
            # surge bar's low — not at a random price; a level-less one needs a one-sided market read
            if level is not None and 0 < (fut - float(level)) * up <= allowance:
                plan["at_level"] = (f"at its own structure {float(level):.0f} ({c.get('level') or 'signal level'}, "
                                    f"{abs(fut - float(level)):.0f} pts {'below' if up > 0 else 'above'}; "
                                    f"market read {float(read['score']):+.2f})")  # fmt: skip
            elif level is None and lean >= ONE_SIDED_MIN:
                plan["at_level"] = f"with a one-sided market (read {float(read['score']):+.2f}, {read['parts']})"
        if not plan.get("blocked") and plan["at_level"] is None:
            _block(plan, "NOT_AT_KEY_LEVEL")
        _arbitrate(plan, c, e, reg, view, now, float(cfg.exe.RESPONSIVE_MIN_Z), brk, read)
        if not plan.get("blocked") and plan.get("room_pts") is not None and plan["room_pts"] < min_t:
            _block(plan, "KEY_LEVEL_BEFORE_MIN_TARGET")
        # D / E (engine/strat/learned.py): shadow values until the PAPER month ends, then they gate
        p, w, why = LEARNED.score(plan, now.date())
        plan.update(p_win=None if p is None else round(p, 3), strategy_weight=w,
                    learned_active=LEARNED.active(now.date()))  # fmt: skip
        if not plan.get("blocked") and why is not None:
            plan["blocked"] = why
        plans.append(plan)
    return plans


def _arbitrate(  # noqa: PLR0917
    plan: dict[str, Any],
    c: Mapping[str, Any],
    e: Any,
    reg: Registry,
    view: Mapping[str, Any],
    now: dt.datetime,
    min_z: float,
    brk: Mapping[str, Any] | None = None,
    read: Mapping[str, Any] | None = None,
) -> None:
    """Strategy arbitration (engine/strat/arbitration.py): regime gate, independent confirmation, two-sided
    market. Fields are always filled (the Execution agent and the meta model read them); the first failing
    rule blocks the plan."""
    sid, side = str(plan["strategy"]), str(plan["side"])
    fam = family_of(sid, e.raw.get("family"))
    arch = ARCHETYPE.get(sid, "UNCLASSIFIED")
    regime = str((((view.get("ind_live") or {}).get("auction") or {}).get("auction_state")) or "UNDEFINED")
    agreeing = [(a, family_of(a, reg.get(a).raw.get("family"))) for a in c.get("agreeing") or []
                if a != sid and a in reg.entries]  # fmt: skip
    ev = evidence(side, fam, agreeing, view)
    fired = (view.get("strategies") or {}).get("fired") or []
    tol = _f(plan.get("level_tol_pts"))
    ob = view.get("orderbook") or {}
    cvd = ob.get("cvd")
    ofi = ob.get("ofi") if ob.get("ofi") is not None else (ob.get("imbalance") or {}).get("ofi_depth3")
    flow = {"ofi": _f(ofi), "cvd_slope": _f(cvd.get("slope")) if isinstance(cvd, Mapping) else None}
    read = read if read is not None else market_read(view, _f(plan.get("nifty_fut")))

    def fam_of(x: str) -> str:
        return family_of(x, reg.get(x).raw.get("family") if x in reg.entries else None)

    ms = market_two_sided(fired, side, now, _f(plan.get("nifty_fut")), tol if tol is not None else AT_LEVEL_PTS,
                          flow, read, fam_of)  # fmt: skip
    both = ms["two_sided"]
    # the price action itself as an independent family (owner 2026-12-07 15:30): VWAP side and slope, the
    # 15-minute move and bar structure, when they agree our way by ONE_SIDED_MIN and the strategy is not a price one
    pp = [v for k, v in (read.get("parts") or {}).items() if k in ("vwap", "vwap_slope", "move", "structure")]
    up = 1.0 if side == "CE" else -1.0
    if fam != "price" and len(pp) >= 3 and up * sum(pp) / len(pp) >= ONE_SIDED_MIN:
        ev.append(f"price action: VWAP, move and structure {'up' if up > 0 else 'down'} "
                  f"({up * sum(pp) / len(pp):+.2f})")  # fmt: skip
    if ms["note"]:
        plan["two_sided_ignored"] = ms["note"]
    if both is not None and brk is not None and brk["side"] == side:
        # D: a confirmed breakout this trade goes with — the opposite signal is a lone burst or a fade price has
        # run through, not an undecided market (owner 2026-12-07 15:12)
        plan["two_sided_ignored"] = f"{both}; overridden by the confirmed break of {float(brk['level']):.0f}"
        both = None
    vz = _f(((view.get("ind_live") or {}).get("vwap") or {}).get("z_at_snapshot"))
    plan.update(archetype=arch, family=fam, regime=regime, evidence=ev, two_sided=both, vwap_z=vz,
                breakout=None if brk is None else dict(brk))  # fmt: skip
    if plan.get("blocked"):
        return
    if brk is not None and brk["side"] != side and _block(plan, "AGAINST_CONFIRMED_BREAKOUT"):
        return
    rb = regime_block(arch, side, regime, vz, min_z, read.get("score"))
    if rb is not None and _block(plan, rb):
        return
    if both is not None and _block(plan, "TWO_SIDED_MARKET"):
        return
    if not ev:
        _block(plan, "NO_INDEPENDENT_CONFIRMATION")


def _block(plan: dict[str, Any], gate: str) -> bool:
    """Block the plan on ``gate`` unless the owner approved relaxing that gate for this strategy (weekend-review
    proposal, engine/mem/approvals.py); a relaxed gate is recorded on the plan instead. True when blocked."""
    if (gate, str(plan.get("strategy"))) in relaxed():
        plan["relaxed"] = [*plan.get("relaxed", []), gate]
        return False
    plan["blocked"] = gate
    return True


def at_key_level(  # noqa: PLR0917
    view: Mapping[str, Any],
    fut: float,
    side: str,
    defended: float | None = None,
    max_dist: float | None = None,
    tol: float = AT_LEVEL_PTS,
) -> str | None:
    """The key support (CE) / resistance (PE) the trade stands at, with its evidence; None when none."""
    hit = key_level_at(view, fut, side, defended, max_dist, tol)
    return None if hit is None else hit[0]


def key_level_at(  # noqa: PLR0917
    view: Mapping[str, Any],
    fut: float,
    side: str,
    defended: float | None = None,
    max_dist: float | None = None,
    tol: float = AT_LEVEL_PTS,
) -> tuple[str, Mapping[str, Any]] | None:
    """(description, level). Either price itself is within ``tol`` of the level, or — a reversal
    (sweep, trap, failed break) — the level the strategy defends (its invalidation sits just beyond it) is that
    key level and price is still within the stop allowance (``max_dist``) of it: a sweep reclaim enters after
    price is back above the swept level, never at it (2026-12-04 10:07, BUY 25600 CE, +₹6,081/lot)."""
    role = "SUPPORT" if side == "CE" else "RESISTANCE"
    up = 1.0 if side == "CE" else -1.0
    for lv in view.get("trade_levels") or view.get("key_levels") or []:
        if lv.get("role") != role:
            continue
        # a merged level's band can be wide (a swing zone, an order-block candle); location is judged against
        # the level itself, so the band is clipped to price ± τ before the τ tolerance is added (rp6
        # 2026-12-04 12:14: a 25,806 sweep matched a "25,705" level through its 100-pt band, −₹4,717)
        p = float(lv["price"])
        lo = max(float(lv["low"]), p - tol) - tol
        hi = min(float(lv["high"]), p + tol) + tol
        src = " + ".join(list(lv.get("sources") or [])[:3])
        if lo <= fut <= hi:
            return f"at key {role.lower()} {float(lv['price']):.0f} ({src})", lv
        if defended is not None and max_dist is not None and lo <= defended <= hi:
            dist = (fut - defended) * up
            if 0 < dist <= max_dist:
                return (f"defends key {role.lower()} {p:.0f} ({src}): swept {defended:.0f}, price {dist:.0f} pts "
                        f"{'above' if up > 0 else 'below'} it"), lv  # fmt: skip
    return None


def _room(  # noqa: PLR0917
    plan: dict[str, Any], view: Mapping[str, Any], fut: float, up: float, min_t: float, min_score: float = 0.0
) -> None:
    """The nearest key level against the trade (scoring at least ``min_score``) and the points to its near
    edge."""
    role = "RESISTANCE" if up > 0 else "SUPPORT"
    ahead = []
    for lv in view.get("key_levels") or []:
        if lv.get("role") != role or float(lv.get("score") or 0.0) < min_score:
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
