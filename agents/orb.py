"""Confirmed 15-minute opening-range breakout, entered on 5-minute closes (owner 2026-12-12 15:22 and 16:13:
"While the ORB breakout is about to take place check orderflow, options data (whether it's call writers waiting or put
writers waiting around the range breakout levels and levels above it), volume of breakout, delta, check for fakeout,
indicators etc. … after closing of candle out of opening/closing range of first 5 minute candle with high confidence and proof backed by data then only trade ORB
setup. Take entries backed by data analysis from all desks."; 16:13: "use 15 minutes candle to mark opening range.
Decide direction, analyze data from all other desks, check if the breakout is powerful … if there is any resistance or
support right around breakout").

The setup (plan ``orb_15m_confirmed``, archetype BREAKOUT; ``orb_5m_confirmed`` before 2026-12-12 17:30), evaluated
only when a 5-minute bar CLOSES:
* opening range (OR) = the first 15 minutes, 09:15–09:30 (three 5-minute bars);
* trigger = the FIRST 5-minute close beyond the OR high (CE) or low (PE), 09:30–11:30, one ORB trade a day;
* market direction (agents/direction.py: previous sessions, the open, VWAP, 5-minute EMAs, the OR, delta, options and
  futures OI buildup, book, the desks) must be ≥ +0.25 for a CE / ≤ −0.25 for a PE;
* support / resistance within 1 R beyond the entry (previous high / low / close / value area / POC, week high / low)
  unless the breakout bar is powerful (relative volume ≥ 2, close location ≥ 0.8): computed and shown, not enforced;
* routing (agents/daytype.py ``route``): day type EARLY or TREND in this direction, never RANGE / WIDE_OPEN, and the
  5-minute direction filter agreeing — computed and shown, NOT enforced: neither improved the ORB in the history test
  (``LIVE_CHECKS``);
* exit (management style HOLD_TO_CLOSE, agents/supervisor.py ``hold_to_close``): the other side of the OR on the
  index, the premium backstop, the daily loss limit or 15:15 — the exit the test measured (the managed exits with
  partial / trail / time stop were worse on train).

Fakeout checks on the breakout bar (price / volume — measured on history, tools/router_backtest.py):
* close location: (C − L)/(H − L) ≥ 0.6 for a CE (≤ 0.4 for a PE) — a close near the bar's extreme, not a wick;
* relative volume: the bar's volume ≥ 1.2 × the mean volume of the same 5-minute clock slot over 14 sessions (the
  open is always loud: time-of-day baseline, not a rolling mean);
* aggressor share: buyer-initiated share ≥ 0.55 (CE; ≤ 0.45 PE) — the exchange's delta when the bars carry it
  (0.5 + ½·delta/volume), else bulk volume classification Φ(ΔP/σ) summed over the bar's 1-minute bars;
* risk: stop = the other side of the OR, at least 0.08 × daily ATR away; no trade when it is more than 0.6 × daily
  ATR away (the premium stop would be too wide).

Desk checks at the moment of the close (LIVE ONLY — there is no option-chain or order-book history before the Prime
recordings of 2026-12-02, so these gates are designed from the research, run in paper, and logged for measurement;
they are not part of the historical test):
* OPTIONS — writers around the level: summed OI of the trade-expiry CE strikes from the breakout level to +150 pts
  (CE) compared with the same strikes at the OR close (09:30 baseline): falling = call writers covering (fuel),
  rising > 5 % = call writers defending → BLOCK; put strikes from the level to −150: rising = put writers adding
  support (fuel), falling > 5 % = puts unwinding → BLOCK; mirrored for a PE. A CE-OI wall (≥ 1.5 × the median CE OI
  of the near strikes) within 1 R above the entry → BLOCK (no room to the first target). No fresh chain → BLOCK.
* ORDER FLOW — the breakout bar's real delta share ≥ 0.10 in the trade's direction when delta is present; the CVD
  slope not against; no recent absorption of the trade's side within ¼ OR width of the level unless price has
  already moved ½ OR width beyond it; no active trap zone over the level.
* INDICATORS / desks' agents — in agents/decision.py: the three specialists' weighted score ≥ 0 (all desks broadly
  with the trade, stricter than the trend engine's −0.30) and none against at confidence ≥ 60.

All thresholds are declared research defaults (OPEN_VALUES), fixed before the history test.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

from agents.daytype import bars5, bvc_buy_share, day_type, direction_5m, route, session_vwap
from agents.facts import near_atm_quotes
from agents.plans import MIN_STOP_FRAC, _pick_strike

__all__ = ["STRATEGY_ID", "live_checks", "orb_plan", "orb_signal"]

STRATEGY_ID = "orb_15m_confirmed"  # was orb_5m_confirmed (5-minute range, R1) until 2026-12-12 17:30
# owner 2026-12-12 16:13: the opening range is the FIRST 15-MINUTE candle (09:15–09:30); the market's direction from
# the previous sessions + today (agents/direction.py) must agree. Out-of-sample test (tools/router_backtest.py, variants
# F0–F6 declared 16:45 IST): F2 = fakeout checks + direction, chosen on train 2019–2022 (PF 1.36, +0.167 R, t 1.91), run
# once on test 2023-01-01 … 2026-12-08: 237 trades, PF 1.30, +0.158 R, t 1.58, every year positive. The support /
# resistance room check (F3, train PF 1.35) and the re-break after a fakeout (F4 / F5) did not improve it: shown, not
# enforced.
LIVE_CHECKS = ("clv", "relvol", "flow", "risk", "dir")
OR_BARS = 3
LAST_ENTRY = dt.time(11, 30)
CLV_MIN = 0.6
RELVOL_MIN = 1.2
BUY_SHARE_MIN = 0.55
RISK_MIN_ATR_D, RISK_MAX_ATR_D = 0.08, 0.6
T1_R, T2_R = 1.5, 4.0
DELTA_BAND = (0.45, 0.65)
OI_BAND_PTS = 150.0
OI_CHANGE_BLOCK = 0.05
WALL_MULT = 1.5
DELTA_SHARE_MIN = 0.10
DIR_MIN = 0.25  # agents/direction.py THRESHOLD
STRONG_RELVOL, STRONG_CLV = 2.0, 0.8  # a bar powerful enough to be expected to break a level inside 1 R


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def orb_signal(  # noqa: PLR0917
    b5: Sequence[Mapping[str, Any]],
    ctx: Mapping[str, Any],
    vwap: float | None,
    checks: Sequence[str] = LIVE_CHECKS,
    or_bars: int = 1,
    last_entry: dt.time = LAST_ENTRY,
    rebreak: bool = False,
) -> dict[str, Any]:
    """The ORB verdict at the LAST closed 5-minute bar of ``b5`` (today's closed 5-minute bars). ``or_bars``: the
    opening range is the first ``or_bars`` 5-minute bars (1 = 5 minutes, 3 = 15 minutes). ``checks`` selects the
    pre-declared fakeout / direction / room checks (the backtest's variants switch them). ``rebreak``: after a
    breakout that closed back inside the range, one more attempt on the same side is allowed (a fakeout that resumes).
    Returns ``trigger`` None when the last bar is not a fresh breakout close."""
    out: dict[str, Any] = {"trigger": None}
    if len(b5) < or_bars + 1 or b5[0]["t"].time() != dt.time(9, 15):
        out["why"] = "no opening range yet"
        return out
    orb, last = b5[:or_bars], b5[-1]
    hi, lo = max(float(b["h"]) for b in orb), min(float(b["l"]) for b in orb)
    if last["t"].time() >= last_entry:
        out["why"] = "after the ORB entry window"
        return out
    prior = b5[or_bars:-1]
    c = float(last["c"])
    side = "CE" if c > hi else "PE" if c < lo else None
    if side is None:
        out["why"] = "inside the opening range"
        return out
    up = side == "CE"

    def beyond(b: Mapping[str, Any]) -> bool:
        return (float(b["c"]) > hi) if up else (float(b["c"]) < lo)

    episodes = sum(1 for i, b in enumerate(prior) if beyond(b) and (i == 0 or not beyond(prior[i - 1])))
    if prior and beyond(prior[-1]):
        out["why"] = "not a fresh close beyond (already beyond)"
        return out
    if episodes >= (2 if rebreak else 1):
        out["why"] = "not the first close beyond (one attempt per side)" if not rebreak else "third attempt"
        return out
    out["attempt"] = episodes + 1
    level = hi if up else lo
    stop = lo if up else hi
    atr_d = _f(ctx.get("atr_d"))
    out.update(trigger="ORB_CLOSE_BEYOND", side=side, level=round(level, 2), stop_fut=round(stop, 2),
               or_high=round(hi, 2), or_low=round(lo, 2), bar_t=last["t"].strftime("%H:%M"),
               close=round(c, 2))  # fmt: skip
    rows: list[dict[str, Any]] = []
    h, low_, v = float(last["h"]), float(last["l"]), float(last["v"])
    clv = (c - low_) / (h - low_) if h > low_ else 0.5
    clv_dir = clv if up else 1 - clv
    rows.append({"check": "close location", "value": round(clv_dir, 2), "need": f"≥ {CLV_MIN}",
                 "ok": clv_dir >= CLV_MIN, "on": "clv" in checks})  # fmt: skip
    base = (ctx.get("slot_vol") or {}).get(last["t"].strftime("%H:%M"))
    rv = v / base if base else None
    rows.append({"check": "relative volume (time of day)", "value": None if rv is None else round(rv, 2),
                 "need": f"≥ {RELVOL_MIN}", "ok": rv is not None and rv >= RELVOL_MIN,
                 "on": "relvol" in checks})  # fmt: skip
    d = _f(last.get("d")) or 0.0
    if d and v:
        share, src = 0.5 + 0.5 * d / v, "exchange delta"
    elif last.get("bvc_buy") is not None and v:
        share, src = float(last["bvc_buy"]) / v, "bulk volume classification"
    else:
        share, src = None, "none"
    sdir = None if share is None else (share if up else 1 - share)
    rows.append({"check": f"aggressor share ({src})", "value": None if sdir is None else round(sdir, 3),
                 "need": f"≥ {BUY_SHARE_MIN}", "ok": sdir is not None and sdir >= BUY_SHARE_MIN,
                 "on": "flow" in checks})  # fmt: skip
    risk = abs(c - stop)
    floor = RISK_MIN_ATR_D * atr_d if atr_d else 0.0
    if risk < floor:
        risk = floor
        out["stop_fut"] = round(c - floor if up else c + floor, 2)
    out["risk_pts"] = round(risk, 2)
    rows.append({"check": "risk ≤ 0.6 × daily ATR", "value": None if not atr_d else round(risk / atr_d, 3),
                 "need": f"≤ {RISK_MAX_ATR_D}", "ok": atr_d is not None and risk <= RISK_MAX_ATR_D * atr_d,
                 "on": "risk" in checks})  # fmt: skip
    dt_ = day_type(b5, vwap, atr_d)
    d5 = direction_5m(b5, vwap, ctx.get("prior_closes") or ())
    want = 1 if up else -1
    rows.append({"check": "5-minute direction filter", "value": d5.get("dir"), "need": f"{want:+d}",
                 "ok": d5.get("dir") == want, "on": "dir5" in checks})  # fmt: skip
    ok_t, why_t = route("ORB", side, dt_, {"dir": want})  # the day-type part of the router alone
    rows.append({"check": "day-type router", "value": why_t, "need": "EARLY / TREND this way, not RANGE / WIDE_OPEN",
                 "ok": ok_t, "on": "daytype" in checks})  # fmt: skip
    ds = _f(ctx.get("dir_score"))
    rows.append({"check": "market direction (multi-day + live)", "value": ds, "need": f"{'≥' if up else '≤'} "
                 f"{'' if up else '−'}{DIR_MIN}", "ok": ds is not None and (ds if up else -ds) >= DIR_MIN,
                 "on": "dir" in checks})  # fmt: skip
    room = levels_in_room(ctx, c, float(out["risk_pts"]), up)
    strong = rv is not None and rv >= STRONG_RELVOL and clv_dir >= STRONG_CLV
    rows.append({"check": "no support / resistance within 1 R (unless a powerful bar)", "value": room or None,
                 "need": f"none, or rel. volume ≥ {STRONG_RELVOL} and close location ≥ {STRONG_CLV}",
                 "ok": not room or strong, "on": "room" in checks})  # fmt: skip
    out.update(day_type=dt_, dir5=d5, checks=rows)
    failed = [r["check"] for r in rows if r["on"] and not r["ok"]]
    out["passed"] = not failed
    if failed:
        out["blocked"] = "ORB_FAKEOUT_RISK: " + "; ".join(failed)
    return out


LEVEL_KEYS = ("prev_high", "prev_low", "prev_close", "prev_vah", "prev_val", "prev_poc", "week_high", "week_low")


def levels_in_room(ctx: Mapping[str, Any], close: float, risk: float, up: bool) -> list[str]:
    """Previous-session and weekly levels (high, low, close, value area, POC, week high / low) standing between the
    entry and 1 R beyond it in the trade's direction — where a breakout must still break something."""
    out = []
    for k in LEVEL_KEYS:
        v = _f(ctx.get(k))
        if v is not None and ((close < v <= close + risk) if up else (close - risk <= v < close)):
            out.append(f"{k} {round(v, 1)}")
    return out


def _oi_sum(
    rows: Sequence[Mapping[str, Any]], kind: str, lo: float, hi: float, base: Mapping[str, float] | None
) -> tuple[float, float, int]:
    now = then = 0.0
    n = 0
    for r in rows:
        k = _f(r.get("strike"))
        if r.get("type") != kind or k is None or not lo <= k <= hi:
            continue
        oi = _f(r.get("oi"))
        if oi is None:
            continue
        sym = str(r.get("symbol") or f"{kind}{k}")
        b = (base or {}).get(sym)
        if b is None:
            continue
        now += oi
        then += b
        n += 1
    return now, then, n


def oi_baseline(view: Mapping[str, Any]) -> dict[str, float]:
    """The trade-expiry chain's OI per leg at this moment (taken once, when the opening range is complete)."""
    out: dict[str, float] = {}
    for r in (view.get("options") or {}).get("rows") or []:
        oi = _f(r.get("oi"))
        k = _f(r.get("strike"))
        if oi is not None and k is not None:
            out[str(r.get("symbol") or f"{r.get('type')}{k}")] = oi
    return out


def live_checks(
    view: Mapping[str, Any], sig: Mapping[str, Any], base_oi: Mapping[str, float] | None, now: dt.datetime
) -> list[dict[str, Any]]:
    """Options-writer and order-flow checks at the breakout (module docstring). Each row: check, value, ok, why."""
    up = sig["side"] == "CE"
    level = float(sig["level"])
    risk = float(sig.get("risk_pts") or 0)
    rows: list[dict[str, Any]] = []
    opt = view.get("options") or {}
    chain = opt.get("rows") or []
    if not chain or not base_oi:
        rows.append({"desk": "options", "check": "option chain + 09:20 OI baseline", "ok": False,
                     "why": "no chain" if not chain else "no OI baseline taken at the OR close"})  # fmt: skip
    else:
        a_lo, a_hi = (level, level + OI_BAND_PTS) if up else (level - OI_BAND_PTS, level)
        b_lo, b_hi = (level - OI_BAND_PTS, level) if up else (level, level + OI_BAND_PTS)
        res_kind, sup_kind = ("CE", "PE") if up else ("PE", "CE")
        n1, t1, k1 = _oi_sum(chain, res_kind, a_lo, a_hi, base_oi)
        n2, t2, k2 = _oi_sum(chain, sup_kind, b_lo, b_hi, base_oi)
        ch1 = (n1 - t1) / t1 if t1 else None
        ch2 = (n2 - t2) / t2 if t2 else None
        w = "call" if up else "put"
        rows.append({"desk": "options", "check": f"{w} writers beyond the level ({res_kind} OI since 09:20)",
                     "value": None if ch1 is None else round(100 * ch1, 1), "strikes": k1,
                     "ok": ch1 is not None and ch1 <= OI_CHANGE_BLOCK,
                     "why": "no strikes" if ch1 is None else "writers covering (fuel)" if ch1 < 0 else
                     "flat" if ch1 <= OI_CHANGE_BLOCK else "writers adding: defending the level"})  # fmt: skip
        w2 = "put" if up else "call"
        rows.append({"desk": "options", "check": f"{w2} writers behind the level ({sup_kind} OI since 09:20)",
                     "value": None if ch2 is None else round(100 * ch2, 1), "strikes": k2,
                     "ok": ch2 is not None and ch2 >= -OI_CHANGE_BLOCK,
                     "why": "no strikes" if ch2 is None else "writers adding support (fuel)" if ch2 > 0 else
                     "flat" if ch2 >= -OI_CHANGE_BLOCK else "writers unwinding: support leaving"})  # fmt: skip
        near = [r for r in chain if r.get("type") == res_kind and _f(r.get("oi")) is not None
                and abs(float(r["strike"]) - level) <= 4 * OI_BAND_PTS]  # fmt: skip
        ois = sorted(float(r["oi"]) for r in near)
        med = ois[len(ois) // 2] if ois else None
        entry = float(sig.get("close") or level)
        room_lo, room_hi = (entry, entry + risk) if up else (entry - risk, entry)
        walls = [
            r for r in near if med and float(r["oi"]) >= WALL_MULT * med and room_lo < float(r["strike"]) <= room_hi
        ]
        rows.append({"desk": "options", "check": f"no {res_kind} OI wall within 1 R of the entry",
                     "value": [r["strike"] for r in walls] or None, "ok": not walls,
                     "why": "room to the first target" if not walls else "an OI wall before 1 R"})  # fmt: skip
    ob = view.get("orderbook") or {}
    d, v = _f(sig.get("bar_delta")), _f(sig.get("bar_volume"))
    if d is not None and v:
        sh = d / v * (1 if up else -1)
        rows.append({"desk": "orderflow", "check": "breakout bar delta share", "value": round(sh, 3),
                     "ok": sh >= DELTA_SHARE_MIN, "why": f"need ≥ {DELTA_SHARE_MIN}"})  # fmt: skip
    slope = _f((ob.get("cvd") or {}).get("slope"))
    rows.append({"desk": "orderflow", "check": "CVD slope not against", "value": slope,
                 "ok": slope is None or (slope >= 0 if up else slope <= 0),
                 "why": "no CVD slope (not a block)" if slope is None else ""})  # fmt: skip
    wid = abs(float(sig["or_high"]) - float(sig["or_low"]))
    last = _f(ob.get("last_price")) or float(sig.get("close") or level)
    beyond = (last - level) * (1 if up else -1)
    bad_side = ("ask", "sell", "SELL", "ASK") if up else ("bid", "buy", "BUY", "BID")
    absorbed = [a for a in ob.get("absorption") or [] if str(a.get("side")) in bad_side and _f(a.get("price")) is not
                None and abs(float(a["price"]) - level) <= 0.25 * wid][-3:]  # fmt: skip
    rows.append({"desk": "orderflow", "check": "no absorption against at the level",
                 "value": [a.get("price") for a in absorbed] or None,
                 "ok": not absorbed or beyond >= 0.5 * wid,
                 "why": "absorbed, already ½ OR width beyond" if absorbed and beyond >= 0.5 * wid else ""})  # fmt: skip
    traps = [z for z in ob.get("trap_zones") or [] if str(z.get("state", "")).upper() in ("ACTIVE", "ARMED", "LIVE")
             and _f(z.get("low")) is not None and _f(z.get("high")) is not None
             and float(z["low"]) <= level <= float(z["high"])]  # fmt: skip
    rows.append({"desk": "orderflow", "check": "no active trap zone over the level", "value": len(traps) or None,
                 "ok": not traps, "why": ""})  # fmt: skip
    return rows


def orb_plan(
    view: Mapping[str, Any], cfg: Any, now: dt.datetime, ctx: Mapping[str, Any], state: dict[str, Any]
) -> dict[str, Any] | None:
    """The ORB plan at this moment (None while there is no fresh breakout close). ``state`` is the orchestrator's
    per-day dict: the 09:20 OI baseline, the bar already evaluated, the trade already taken."""
    raw = view.get("bars") or []
    sigma = _f(ctx.get("sigma_1m"))
    b1 = []
    for b in raw:
        if b.get("forming"):
            continue
        o, c = _f(b.get("o")), _f(b.get("c"))
        v = _f(b.get("v")) or 0.0
        bvc = bvc_buy_share(o, c, sigma) if o is not None and c is not None else None
        b1.append({**b, "bvc_buy": None if bvc is None else bvc * v})
    b5 = bars5(b1, now)
    if not b5:
        return None
    if len(b5) >= OR_BARS and b5[0]["t"].time() == dt.time(9, 15) and not state.get("base_oi"):
        bo = oi_baseline(view)
        if bo:
            state["base_oi"], state["base_ts"] = bo, now.isoformat(timespec="seconds")
    vw = _f(((view.get("ind_live") or {}).get("vwap") or {}).get("value")) or session_vwap(raw)
    sig = orb_signal(b5, ctx, vw, LIVE_CHECKS, OR_BARS, LAST_ENTRY)
    if sig.get("trigger") is None:  # the breakout bar stays the last closed bar for 5 minutes: the plan lives that long
        return None
    last = b5[-1]
    sig.update(bar_delta=_f(last.get("d")) if last.get("d") else None, bar_volume=_f(last.get("v")))
    side = str(sig["side"])
    fut = _f((view.get("orderbook") or {}).get("last_price")) or _f((view.get("live") or {}).get("price"))
    plan: dict[str, Any] = {
        "strategy": STRATEGY_ID, "name": "15-minute ORB, confirmed (code)", "side": side, "archetype": "BREAKOUT",
        "signal_ts": last["t"].isoformat(), "bar_t": sig["bar_t"], "nifty_fut": fut, "trigger": sig["trigger"],
        "orb": {k: sig.get(k) for k in ("or_high", "or_low", "level", "stop_fut", "risk_pts", "close", "checks",
                                        "day_type", "dir5")},
        "time_stop_min": None, "delta_band": list(DELTA_BAND),
        "why": [f"5-minute close {sig['close']} beyond the opening range {sig['or_low']}–{sig['or_high']}"],
    }  # fmt: skip
    if state.get("taken"):
        plan["blocked"] = "ORB_ALREADY_TRADED_TODAY"
    elif sig.get("blocked"):
        plan["blocked"] = sig["blocked"]
    lc = live_checks(view, sig, state.get("base_oi"), now)
    plan["desk_checks"] = lc
    bad = [f"{r['desk']}: {r['check']}" + (f" ({r['why']})" if r.get("why") else "") for r in lc if not r["ok"]]
    if bad and not plan.get("blocked"):
        plan["blocked"] = "ORB_DESK_CHECK: " + "; ".join(bad)
    state["plan"] = plan
    if fut is None:
        plan.setdefault("blocked", "NO_PRICE")
        return plan
    stop_fut = float(sig["stop_fut"])
    stop_pts = max(abs(fut - stop_fut), float(sig.get("risk_pts") or 0))
    leg = _pick_strike([q for q in near_atm_quotes(view, 4, now) if q.get("type") == side], DELTA_BAND)
    if leg is None:
        plan.setdefault("blocked", "NO_LIQUID_STRIKE")
        return plan
    ask, bid, dl = float(leg["ask"]), float(leg["bid"]), abs(float(leg["delta"]))
    risk_unit = max(dl * stop_pts + (ask - bid), MIN_STOP_FRAC * ask)
    t1_pts = max(T1_R * stop_pts, float(cfg.risk.MIN_RR) * risk_unit / dl if dl > 0 else 0.0)
    target = ask + dl * t1_pts
    max_stop = float(cfg.opt.PREMIUM_STOP_PCT)
    plan.update({
        "strike": leg["strike"], "symbol": leg.get("symbol"), "expiry": leg.get("expiry"), "delta": round(dl, 3),
        "bid": bid, "ask": ask, "spread_pct": round(100 * (ask - bid) / ask, 2), "entry_premium": round(ask, 2),
        "stop_premium": round(ask - risk_unit, 2), "target_premium": round(target, 2),
        "paid_premium": round(ask + dl * 0.5 * stop_pts, 2),
        "reward_risk": round((target - ask) / risk_unit, 2) if risk_unit > 0 else None,
        "invalidation": round(stop_fut, 2), "points_to_invalidation": round(stop_pts, 1),
        "points_to_target": round(t1_pts, 1), "level_price": sig["level"],
        "at_level": f"5-minute close {sig['close']} beyond the opening range "
                    f"{'high' if side == 'CE' else 'low'} {sig['level']} — {sig['day_type'].get('type')}, "
                    f"5-minute direction {sig['dir5'].get('dir'):+d}",
        "management": {
            "stop_fut": round(stop_fut, 2), "risk_pts": round(stop_pts, 2), "t1_pts": round(t1_pts, 2),
            "t2_pts": round(T2_R * stop_pts, 2), "breakeven_at_r": 1.0,
            "style": "HOLD_TO_CLOSE", "partial_at_t1": "none (the tested exit holds the whole position)",
            "trail": "none — the trade-management engine's recommendations are logged beside it",
            "backstop_premium": round(ask * (1 - max_stop), 2), "time_stop_min": None,
            "full_exit": ["other side of the opening range (index)", "premium backstop", "hard flat 15:15",
                          "daily loss limit"],
        },
    })  # fmt: skip
    if not plan.get("blocked"):
        if risk_unit > max_stop * ask:
            plan["blocked"] = "STOP_TOO_WIDE_FOR_PREMIUM"
        elif (ask - bid) / ask > float(cfg.opt.SPREAD_HARD_MAX):
            plan["blocked"] = "SPREAD_TOO_WIDE"
    return plan
