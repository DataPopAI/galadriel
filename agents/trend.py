"""Trend-day detection and the trend-following entry (owner 2026-12-12 11:02: "Dec 7 and Dec 8 were days of big upside
moves … it is expected the system to catch and ride these big moves").

Why the system missed them (replays 2026-12-12, docs/ORCHESTRATOR.md §16): every entry needed the Strategies agent to
name a level-based setup, and it refused all 20 on 8 Dec because the TAPE AT A LEVEL was two-sided (absorption at R1,
negative OFI for a minute) while PRICE kept making higher highs and higher lows above VWAP for two hours (26,034 →
26,300). A trend is a property of the price path, not of one level's order book, so it is measured here from the path
itself — deterministic formulas on CLOSED 1-minute bars (no look-ahead), no model call:

* **Kaufman efficiency ratio** ER = |Cₜ − Cₜ₋ₙ| / Σ|Cᵢ − Cᵢ₋₁| over n = 30 bars: 1 = a straight line, ~0 = noise.
* **Trend t-statistic**: OLS slope of the last n closes on time divided by its standard error (serial correlation
  inflates it, so the bar is set high: |t| ≥ 6 for the full part).
* **VWAP persistence**: the share of the last n closes on the trade's side of the session VWAP, and the distance in
  VWAP σ (volume-weighted standard deviation of price) — institutions benchmark to VWAP; a market that holds one side
  of it all morning is being accumulated / distributed.
* **Structure**: confirmed swing lows rising and no lower low (uptrend), mirror for downtrends (engine/strat/dtme.py
  ``confirmed_swings``: 3 closed bars each side).
* **Order-flow agreement**: the last n bars' net aggressor delta as a share of their volume (CVD direction).

Score S = 0.25·ER part + 0.25·t part + 0.20·VWAP persistence + 0.15·structure + 0.15·delta, each in [−1, 1] and signed
by the move; TREND_UP when S ≥ 0.55 with ER ≥ 0.30 and price on the right side of VWAP (mirror for TREND_DOWN). This is
time-series momentum on the intraday scale (Moskowitz, Ooi & Pedersen 2012; Gao, Han, Li & Zhou 2018 on intraday
momentum; Kaufman 1995 for ER): in a trend regime the next move is more likely WITH the path than against it.

The entry (plan ``trend_day_momentum``, archetype TREND_DAY) only in a trend regime, on a closed-bar trigger:
* **pullback resumption** — in the last 6 bars price came back to the 9-bar EMA (within 0.5 ATR) without closing
  through the 20-bar EMA / VWAP, and the last bar closed above the previous bar's high and above the 9-bar EMA
  (mirror for shorts);
* **continuation breakout** — the last bar closed beyond the previous 20 bars' extreme with delta in its direction;
* never chasing: not more than 1.5 ATR beyond the 9-bar EMA. Stop on the index below the latest confirmed swing low /
  the pullback low − 0.5 ATR (at least 1.5 ATR, at most 5 ATR away); T1 = 1.5 R (partial), T2 = 4 R — the trade-
  management engine keeps the runner beyond T2 while continuation holds. At most 3 trend entries a day, 15 min apart.

All thresholds are research defaults (OPEN_VALUES), chosen BEFORE looking at the replay outcome only in the sense of
standard published values (ER 0.3, 30-bar window, 20-bar EMA); they were then checked on 7 / 8 Dec (in-sample) and
3 / 4 Dec (control). Calibrate on out-of-sample PAPER sessions.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

from agents.facts import near_atm_quotes
from agents.plans import MIN_STOP_FRAC, _pick_strike
from engine.strat.dtme import confirmed_swings

__all__ = ["STRATEGY_ID", "trend_plan", "trend_signal", "trend_state"]

STRATEGY_ID = "trend_day_momentum"
WINDOW = 30
MIN_BARS = 20
REGIME_MIN = 0.55
ER_MIN = 0.30
T_FULL = 6.0
EMA_FAST, EMA_SLOW = 9, 20
PULLBACK_ATR = 0.5
CHASE_MAX_ATR = 1.5  # beyond the 9-bar EMA (the 20-bar EMA lags a steady trend by ~2–3 ATR by itself)
BREAKOUT_BARS = 20
STOP_BUFFER_ATR = 0.5
STOP_MIN_ATR, STOP_MAX_ATR = 1.5, 5.0
T1_R, T2_R = 1.5, 4.0
MAX_TREND_ENTRIES = 3
COOLDOWN_MIN = 15.0
DELTA_BAND = (0.45, 0.65)
LAST_ENTRY = dt.time(14, 45)
FIRST_ENTRY = dt.time(9, 30)
TIME_STOP_MIN = 45.0  # not paid by then (bid < entry + Δ × 0.5 R): out — a trend that stalls is not a trend


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _closed(view: Mapping[str, Any]) -> list[dict[str, float]]:
    out = []
    for b in view.get("bars") or []:
        if b.get("forming"):
            continue
        vals = [_f(b.get(k)) for k in ("o", "h", "l", "c")]
        if None in vals:
            continue
        o, h, lo, c = vals
        out.append({"t": b.get("t"), "o": o, "h": h, "l": lo, "c": c, "v": _f(b.get("v")) or 0.0,
                    "d": _f(b.get("delta")) or 0.0})  # fmt: skip
    return out


def _ema(xs: Sequence[float], n: int) -> float:
    a = 2.0 / (n + 1)
    e = xs[0]
    for x in xs[1:]:
        e = a * x + (1 - a) * e
    return e


def _tstat(ys: Sequence[float]) -> float:
    n = len(ys)
    xm, ym = (n - 1) / 2, sum(ys) / n
    sxx = sum((i - xm) ** 2 for i in range(n))
    b = sum((i - xm) * (y - ym) for i, y in enumerate(ys)) / sxx
    resid = [y - (ym + b * (i - xm)) for i, y in enumerate(ys)]
    s2 = sum(r * r for r in resid) / max(n - 2, 1)
    se = math.sqrt(s2 / sxx) if s2 > 0 else 0.0
    return b / se if se > 0 else (math.copysign(99.0, b) if b else 0.0)


def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


def trend_state(
    view: Mapping[str, Any], atr: float | None = None, regime_min: float = REGIME_MIN, er_min: float = ER_MIN
) -> dict[str, Any]:
    """The session's trend regime from the price path (see the module docstring for every formula)."""
    cb = _closed(view)
    if len(cb) < MIN_BARS:
        return {"regime": "NONE", "score": None, "why": f"{len(cb)} closed bars (< {MIN_BARS})"}
    n = min(WINDOW, len(cb) - 1)
    c = [b["c"] for b in cb]
    move = c[-1] - c[-1 - n]
    path = sum(abs(c[i] - c[i - 1]) for i in range(len(c) - n, len(c))) or 1e-9
    er = abs(move) / path
    t = _tstat(c[-n - 1 :])
    sgn = 1.0 if move > 0 else -1.0 if move < 0 else 0.0
    ind = view.get("indicators") or {}
    vw = _f(ind.get("vwap")) or _f(((view.get("ind_live") or {}).get("vwap") or {}).get("value"))
    sig = _f(((view.get("ind_live") or {}).get("vwap") or {}).get("stddev"))
    if vw is None:  # no session VWAP published yet: volume-weighted mean of the bars' typical price
        tv = sum(b["v"] for b in cb) or 1.0
        vw = sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in cb) / tv
    above = sum(1 for x in c[-n:] if x > vw) / n
    persist = 2 * above - 1  # +1 all above, −1 all below
    _, lows = confirmed_swings(view.get("bars") or [], 3)
    highs, _ = confirmed_swings(view.get("bars") or [], 3)
    struct = 0.0
    if len(lows) >= 2 and len(highs) >= 2:
        hl = lows[-1][1] > lows[-2][1]
        hh = highs[-1][1] > highs[-2][1]
        if hl and hh:
            struct = 1.0
        elif not hl and not hh:
            struct = -1.0
        else:
            struct = 0.5 if hl else -0.5
    vol = sum(b["v"] for b in cb[-n:]) or 1.0
    dshare = sum(b["d"] for b in cb[-n:]) / vol
    er_part, t_part, d_part = round(sgn * min(1.0, max(0.0, (er - 0.2) / 0.3)), 2), round(_clip(t / T_FULL), 2), round(
        _clip(dshare / 0.15), 2)  # fmt: skip
    parts: dict[str, Any] = {
        "er": round(er, 2), "er_part": round(sgn * min(1.0, max(0.0, (er - 0.2) / 0.3)), 2), "t": round(t, 1),
        "t_part": round(_clip(t / T_FULL), 2), "vwap": round(vw, 1), "above_vwap": round(above, 2),
        "vwap_part": round(persist, 2), "vwap_z": None if not sig else round((c[-1] - vw) / sig, 2),
        "structure_part": struct, "delta_share": round(dshare, 3), "delta_part": round(_clip(dshare / 0.15), 2),
    }  # fmt: skip
    has_delta = any(b["d"] for b in cb[-n:])
    if has_delta:
        s = 0.25 * er_part + 0.25 * t_part + 0.20 * persist + 0.15 * struct + 0.15 * d_part
    else:  # no aggressor delta (history without prints): left out and the rest renormalised — missing ≠ neutral
        s = (0.25 * er_part + 0.25 * t_part + 0.20 * persist + 0.15 * struct) / 0.85
        parts["delta_part"] = None
    regime = "NONE"
    if s >= regime_min and er >= er_min and c[-1] > vw:
        regime = "TREND_UP"
    elif s <= -regime_min and er >= er_min and c[-1] < vw:
        regime = "TREND_DOWN"
    return {"regime": regime, "score": round(s, 3), "parts": parts, "bars": len(cb),
            "strength": "STRONG" if abs(s) >= 0.7 else "MODERATE" if abs(s) >= REGIME_MIN else "WEAK"}  # fmt: skip


def trend_plan(
    view: Mapping[str, Any],
    cfg: Any,
    now: dt.datetime,
    state: Mapping[str, Any] | None = None,
    entries_today: Sequence[dt.datetime] = (),
) -> dict[str, Any] | None:
    """The trend-following plan of this moment, or None when there is no trend regime. A plan with ``blocked`` says
    why it cannot be taken now (shown on the dashboard)."""
    ob = view.get("orderbook") or {}
    atr = _f(ob.get("atr_1m"))
    st = dict(state or trend_state(view, atr))
    if st.get("regime") not in ("TREND_UP", "TREND_DOWN"):
        return None
    cb = _closed(view)
    side = "CE" if st["regime"] == "TREND_UP" else "PE"
    up = 1.0 if side == "CE" else -1.0
    fut = _f(ob.get("last_price")) or _f((view.get("live") or {}).get("price"))
    last = cb[-1]
    plan: dict[str, Any] = {
        "strategy": STRATEGY_ID, "name": "Trend-day momentum (code)", "side": side, "archetype": "TREND_DAY",
        "signal_ts": str(last["t"]), "nifty_fut": fut, "trend": st, "time_stop_min": TIME_STOP_MIN,
        "delta_band": list(DELTA_BAND), "why": [f"{st['regime']} score {st['score']} ({st.get('strength')})"],
    }  # fmt: skip
    if fut is None or not atr or atr <= 0:
        plan["blocked"] = "NO_PRICE_OR_ATR"
        return plan
    if not (FIRST_ENTRY <= now.time() <= LAST_ENTRY):
        plan["blocked"] = "OUTSIDE_TREND_ENTRY_WINDOW"
        return plan
    if len(entries_today) >= MAX_TREND_ENTRIES:
        plan["blocked"] = "MAX_TREND_ENTRIES_DAY"
        return plan
    if entries_today and (now - max(entries_today)).total_seconds() < COOLDOWN_MIN * 60:
        plan["blocked"] = "TREND_COOLDOWN"
        return plan
    sig = trend_signal(view.get("bars") or [], cb, float(st["parts"]["vwap"]), atr, side)
    plan.update({k: v for k, v in sig.items() if k not in ("blocked",)})
    if sig.get("blocked"):
        plan["blocked"] = sig["blocked"]
        return plan
    trigger, stop_fut, stop_pts, ref = sig["trigger"], sig["stop_fut"], sig["stop_pts"], sig["ref"]
    leg = _pick_strike([q for q in near_atm_quotes(view, 4, now) if q.get("type") == side], DELTA_BAND)
    if leg is None:
        plan["blocked"] = "NO_LIQUID_STRIKE"
        return plan
    ask, bid, d = float(leg["ask"]), float(leg["bid"]), abs(float(leg["delta"]))
    risk_unit = max(d * stop_pts + (ask - bid), MIN_STOP_FRAC * ask)
    stop = ask - risk_unit
    t1_pts = max(T1_R * stop_pts, float(cfg.risk.MIN_RR) * risk_unit / d if d > 0 else 0.0)
    target = ask + d * t1_pts
    max_stop = float(cfg.opt.PREMIUM_STOP_PCT)
    plan.update({
        "strike": leg["strike"], "symbol": leg.get("symbol"), "expiry": leg.get("expiry"), "delta": round(d, 3),
        "bid": bid, "ask": ask, "spread_pct": round(100 * (ask - bid) / ask, 2), "entry_premium": round(ask, 2),
        "stop_premium": round(stop, 2), "target_premium": round(target, 2),
        "paid_premium": round(ask + d * 0.5 * stop_pts, 2),
        "reward_risk": round((target - ask) / (ask - stop), 2) if ask > stop else None,
        "invalidation": round(stop_fut, 2), "points_to_invalidation": round(stop_pts, 1),
        "points_to_target": round(t1_pts, 1), "level_price": round(ref, 2),
        "at_level": f"{trigger.lower().replace('_', ' ')} in a {st['regime'].lower().replace('_', ' ')} "
                    f"(score {st['score']}, ER {st['parts']['er']}, {round(100 * st['parts']['above_vwap'])} % "
                    f"of bars {'above' if up > 0 else 'below'} VWAP)",
        "management": {
            "stop_fut": round(stop_fut, 2), "risk_pts": round(stop_pts, 2), "t1_pts": round(t1_pts, 2),
            "t2_pts": round(T2_R * stop_pts, 2), "breakeven_at_r": 1.0,
            "partial_at_t1": "half (2+ lots); the runner stays while continuation holds",
            "trail": "structural: last confirmed higher low − 0.5 ATR (trade-management engine)",
            "backstop_premium": round(ask * (1 - max_stop), 2), "time_stop_min": TIME_STOP_MIN,
            "full_exit": ["index stop", "structural invalidation", "T2 without continuation", "time stop unpaid",
                          "hard flat", "daily loss limit"],
        },
    })  # fmt: skip
    if risk_unit > max_stop * ask:
        plan["blocked"] = "STOP_TOO_WIDE_FOR_PREMIUM"
    elif (ask - bid) / ask > float(cfg.opt.SPREAD_HARD_MAX):
        plan["blocked"] = "SPREAD_TOO_WIDE"
    return plan


def trend_signal(
    raw_bars: Sequence[Mapping[str, Any]], cb: list[dict[str, float]], vw: float, atr: float, side: str
) -> dict[str, Any]:
    """The entry trigger and the index stop on closed bars ``cb`` (shared by live plans and the backtest,
    tools/trend_backtest.py): pullback resumption or continuation breakout, the chase guard, the structural stop."""
    up = 1.0 if side == "CE" else -1.0
    last = cb[-1]
    c = [b["c"] for b in cb]
    ema_f, ema_s = _ema(c[-60:], EMA_FAST), _ema(c[-60:], EMA_SLOW)
    ext = (last["c"] - ema_f) * up / atr
    out: dict[str, Any] = {"ema9": round(ema_f, 1), "ema20": round(ema_s, 1), "extension_atr": round(ext, 2),
                           "extension_ema20_atr": round((last["c"] - ema_s) * up / atr, 2)}  # fmt: skip
    recent = cb[-6:]
    floor = min(ema_s, vw) if up > 0 else max(ema_s, vw)
    if up > 0:
        pulled = min(b["l"] for b in recent) <= ema_f + PULLBACK_ATR * atr and \
                 min(b["c"] for b in recent) >= floor - PULLBACK_ATR * atr  # fmt: skip
        resumed = last["c"] > cb[-2]["h"] and last["c"] > ema_f
    else:
        pulled = max(b["h"] for b in recent) >= ema_f - PULLBACK_ATR * atr and \
                 max(b["c"] for b in recent) <= floor + PULLBACK_ATR * atr  # fmt: skip
        resumed = last["c"] < cb[-2]["l"] and last["c"] < ema_f
    prior = cb[-1 - BREAKOUT_BARS : -1]
    edge = max(b["h"] for b in prior) if up > 0 else min(b["l"] for b in prior)
    broke = (last["c"] - edge) * up > 0 and (last["d"] * up > 0 or not any(b["d"] for b in cb[-30:]))
    trigger = "PULLBACK_RESUMPTION" if pulled and resumed else "CONTINUATION_BREAKOUT" if broke else None
    out["trigger"] = trigger
    if trigger is None:
        out["blocked"] = "WAITING_FOR_PULLBACK_OR_BREAKOUT"
        return out
    if ext > CHASE_MAX_ATR:
        out["blocked"] = "EXTENDED_FROM_EMA9"
        return out
    highs, lows = confirmed_swings(raw_bars, 3)
    sw = (lows[-1][1] if lows else None) if up > 0 else (highs[-1][1] if highs else None)
    pull_x = min(b["l"] for b in recent) if up > 0 else max(b["h"] for b in recent)
    ref = pull_x if sw is None else (min(sw, pull_x) if up > 0 else max(sw, pull_x))
    stop_fut = ref - up * STOP_BUFFER_ATR * atr
    stop_pts = (last["c"] - stop_fut) * up
    if stop_pts < STOP_MIN_ATR * atr:
        stop_pts = STOP_MIN_ATR * atr
        stop_fut = last["c"] - up * stop_pts
    out.update(stop_fut=round(stop_fut, 2), stop_pts=round(stop_pts, 2), ref=round(ref, 2))
    if stop_pts > STOP_MAX_ATR * atr:
        out.update(invalidation=round(stop_fut, 2), points_to_invalidation=round(stop_pts, 1))
        out["blocked"] = "STOP_TOO_FAR_FROM_PRICE"
    return out
