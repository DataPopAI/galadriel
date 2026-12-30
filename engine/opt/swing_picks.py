"""Swing option picks for a watchlist stock (owner 2026-12-22 12:44): which call or put to buy, from the swing levels,
the option chain and its greeks together. The fund only buys options (CE / PE), so a pick is always a long option.

1. **Direction from the levels.** The trade is planned between the nearest swing support and resistance:
   a call targets the resistance (its lower edge) with the support's lower edge, less a quarter of the daily ATR, as
   the underlying stop; a put the reverse. A side qualifies when the underlying reward is at least
   ``MIN_REWARD_ATR`` daily ATRs and at least ``MIN_RR`` times the risk. Otherwise the stock is WAIT: price sits
   mid-range, and the card says where a call (at the support) or a put (at the resistance) would set up.
2. **Expiry from the horizon.** The first monthly expiry with at least ``MIN_DTE`` days left, so the 3-week hold is
   not spent in the last weeks' time decay.
3. **Strike from the greeks.** Candidates have |Δ| in ``DELTA_BAND``, a two-sided quote with a spread of at most
   ``MAX_SPREAD`` of the mid, and open interest. Each is repriced with Black-76 at its own IV (Fyers' IV; the
   in-house one when the chain has none): at the target after the expected holding days, and at the stop after half
   of them. Bought at the ask, that gives the option's own reward / risk, and theta and the IV are inside it. An IV
   more than ``RICH_IV`` above the expiry's ATM IV is marked down (a rich premium).
   Expected holding days: the target's distance in daily ATRs × ``DAYS_PER_ATR``, between 3 and ``MAX_HOLD``.

Analysis for paper trading only; no order is placed from here.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from engine.core.black76 import black76_price
from engine.plumbing.clock import IST

MIN_DTE = 21
DELTA_BAND = (0.35, 0.70)
MAX_SPREAD = 0.06
MIN_RR = 1.5
MIN_REWARD_ATR = 1.0
STOP_PAD_ATR = 0.25
DAYS_PER_ATR = 2.0
MAX_HOLD = 10
RICH_IV = 1.2
PICKS_PER_SIDE = 2
EXPIRY_CLOSE = dt.time(15, 30)


def _f(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _forward(strikes: Sequence[Mapping[str, Any]], spot: float) -> float:
    both = [k for k in strikes if (_f(k.get("ce_ltp")) or 0) > 0 and (_f(k.get("pe_ltp")) or 0) > 0]
    if not both:
        return spot
    ref = min(both, key=lambda k: abs(float(k["strike"]) - spot))
    f = float(ref["strike"]) + float(ref["ce_ltp"]) - float(ref["pe_ltp"])
    return f if 0.8 * spot <= f <= 1.2 * spot else spot


def _years(expiry: dt.date, at: dt.datetime, minus_days: float = 0.0) -> float:
    t = (dt.datetime.combine(expiry, EXPIRY_CLOSE, IST) - at.astimezone(IST)).total_seconds() / (365.0 * 86400)
    return max(t - minus_days / 365.0, 1e-6)


def plan(spot: float, atr: float, levels: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The underlying plan for each side: target, stop, reward, risk, R:R and whether it qualifies."""
    sup = [z for z in levels if z.get("role") == "SUPPORT" and float(z["price"]) < spot]
    res = [z for z in levels if z.get("role") == "RESISTANCE" and float(z["price"]) > spot]
    s = max(sup, key=lambda z: float(z["price"])) if sup else None
    r = min(res, key=lambda z: float(z["price"])) if res else None
    out: dict[str, Any] = {"support": s, "resistance": r, "sides": {}}
    pad = STOP_PAD_ATR * atr
    if s is not None and r is not None:
        for side in ("CE", "PE"):
            if side == "CE":
                target, stop = float(r["low"]), float(s["low"]) - pad
                reward, risk = target - spot, spot - stop
            else:
                target, stop = float(s["high"]), float(r["high"]) + pad
                reward, risk = spot - target, stop - spot
            rr = reward / risk if risk > 0 else 0.0
            ok = reward >= MIN_REWARD_ATR * atr and rr >= MIN_RR
            hold = int(min(MAX_HOLD, max(3, math.ceil(reward / atr * DAYS_PER_ATR)))) if atr > 0 else MAX_HOLD
            out["sides"][side] = {"target": round(target, 2), "stop": round(stop, 2), "reward": round(reward, 2),
                                  "risk": round(risk, 2), "rr": round(rr, 2), "ok": ok, "hold_days": hold}  # fmt: skip
    return out


def pick_strikes(
    side: str, snap: Mapping[str, Any], spot: float, p: Mapping[str, Any], at: dt.datetime,
) -> list[dict[str, Any]]:  # fmt: skip
    """The best long options of one side in one expiry for the plan ``p`` (target, stop, hold_days)."""
    strikes = snap.get("strikes") or []
    exp = snap["expiry"]
    exp_d = exp if isinstance(exp, dt.date) else dt.date.fromisoformat(str(exp)[:10])
    f = _forward(strikes, spot)
    basis = f / spot if spot else 1.0
    atm_iv = _f((snap.get("summary") or {}).get("atm_iv"))
    pre = side.lower()
    oi_all = sorted(_f(k.get(f"{pre}_oi")) or 0.0 for k in strikes)
    oi_floor = oi_all[len(oi_all) // 4] if oi_all else 0.0
    t0 = _years(exp_d, at)
    hold = float(p["hold_days"])
    out: list[dict[str, Any]] = []
    for k in strikes:
        kk = float(k["strike"])
        delta, iv = _f(k.get(f"{pre}_delta")), _f(k.get(f"{pre}_iv"))
        bid, ask, ltp = _f(k.get(f"{pre}_bid")), _f(k.get(f"{pre}_ask")), _f(k.get(f"{pre}_ltp"))
        oi, vol = _f(k.get(f"{pre}_oi")) or 0.0, _f(k.get(f"{pre}_vol")) or 0.0
        gamma, theta, vega = _f(k.get(f"{pre}_gamma")), _f(k.get(f"{pre}_theta")), _f(k.get(f"{pre}_vega"))
        if iv is None or iv <= 0 or not ltp:
            continue
        sigma = iv / 100.0
        if delta is None:  # no vendor delta: N(d1) at the leg's IV
            d1 = (math.log(f / kk) + 0.5 * sigma * sigma * t0) / (sigma * math.sqrt(t0))
            nd = 0.5 * (1 + math.erf(d1 / math.sqrt(2)))
            delta = nd if side == "CE" else nd - 1
        if not DELTA_BAND[0] <= abs(delta) <= DELTA_BAND[1]:
            continue
        if bid and ask and ask >= bid > 0:
            mid = (bid + ask) / 2
            spread = (ask - bid) / mid
            entry = ask
        else:
            spread, entry, mid = None, ltp, ltp
        if spread is not None and spread > MAX_SPREAD:
            continue
        if oi <= 0 or oi < oi_floor:
            continue
        kind: Literal["CE", "PE"] = "CE" if side == "CE" else "PE"
        v_tgt = black76_price(kind, float(p["target"]) * basis, kk, _years(exp_d, at, hold), sigma)
        v_stp = black76_price(kind, float(p["stop"]) * basis, kk, _years(exp_d, at, hold / 2), sigma)
        if v_tgt is None or v_stp is None:
            continue
        reward, risk = v_tgt - entry, entry - v_stp
        if reward <= 0 or risk <= 0:
            continue
        rr = reward / risk
        rich = atm_iv is not None and atm_iv > 0 and iv > RICH_IV * atm_iv
        score = rr * (1.0 - (spread or 0.03)) * (0.8 if rich else 1.0)
        out.append({
            "side": side, "expiry": exp_d.isoformat(), "dte": (exp_d - at.astimezone(IST).date()).days,
            "strike": kk, "ltp": ltp, "bid": bid, "ask": ask, "entry": round(entry, 2),
            "spread_pct": None if spread is None else round(spread * 100, 2),
            "iv": iv, "atm_iv": atm_iv, "iv_rich": rich, "delta": round(delta, 3), "gamma": gamma, "theta": theta,
            "vega": vega, "oi": oi, "vol": vol, "value_at_target": round(v_tgt, 2), "value_at_stop": round(v_stp, 2),
            "reward": round(reward, 2), "risk": round(risk, 2), "rr": round(rr, 2),
            "return_pct": round(reward / entry * 100, 1),
            "breakeven": round(kk + entry if side == "CE" else kk - entry, 2),
            "theta_hold": None if theta is None else round(theta * hold, 2), "score": round(score, 3),
        })  # fmt: skip
    out.sort(key=lambda x: -float(x["score"]))
    return out[:PICKS_PER_SIDE]


def chain_rows(snap: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A stored stock chain's strikes as one row per leg (the scorer's input)."""
    out = []
    for k in snap.get("strikes") or []:
        for s in ("ce", "pe"):
            out.append({"type": s.upper(), "strike": k.get("strike"), "expiry": str(snap.get("expiry"))[:10],
                        "ltp": k.get(f"{s}_ltp"), "bid": k.get(f"{s}_bid"), "ask": k.get(f"{s}_ask"),
                        "delta": k.get(f"{s}_delta"), "gamma": k.get(f"{s}_gamma"), "theta": k.get(f"{s}_theta"),
                        "vega": k.get(f"{s}_vega"), "iv": k.get(f"{s}_iv"), "oi": k.get(f"{s}_oi"),
                        "oi_change": k.get(f"{s}_oich"), "volume": k.get(f"{s}_vol"),
                        "ltp_ch": k.get(f"{s}_ltpch")})  # fmt: skip
    return out


FAST_MIN_DTE = 2  # the nearest expiry until 2 days before it, then the next month
FAST_HOLD_DAYS = 1.0
RELAXED_DELTA_BAND = (0.35, 0.92)  # the second pass when no contract passes the fast rank's filters
RELAXED_MAX_SPREAD = 0.15


def favourable(snaps: Sequence[Mapping[str, Any]], spot: float, at: dt.datetime) -> dict[str, Any]:
    """The best call and the best put for the active S/R setup (owner 2026-12-25 12:52: liquid contracts that move
        quickly either way — the LT 29-Dec 4300 PE of 24 Dec, not a cheap January strike): the nearest expiry with at
        least FAST_MIN_DTE days left, ranked by the fast rank of engine/opt/option_score.py (effective delta over a
        one-day 1σ move with gamma, the premium's % move, heavy volume, time decay, spread, IV) on |Δ| 0.45–0.85 with
    at least 10 % of the side's top volume (owner 2026-12-30 20:37)."""
    from engine.opt.option_score import atm_iv, score_options  # noqa: PLC0415

    today = at.astimezone(IST).date()
    snap = next((sn for sn in sorted(snaps, key=lambda s: str(s.get("expiry")))
                 if sn.get("expiry") and (_date(sn["expiry"]) - today).days >= FAST_MIN_DTE), None)  # fmt: skip
    if snap is None:
        return {}
    rows = chain_rows(snap)
    atm = atm_iv(rows, spot)
    if not atm:
        return {}
    move = spot * atm / 100 * math.sqrt(1 / 252)
    out: dict[str, Any] = {}
    for side in ("CE", "PE"):
        ranked = score_options(rows, side, spot, move, FAST_HOLD_DAYS, atm=atm, rank="fast")
        relaxed = False
        if not ranked:  # e.g. after the close the stock-option quotes widen: a looser pass, said in the reason
            ranked = score_options(rows, side, spot, move, FAST_HOLD_DAYS, atm=atm, rank="fast",
                                   delta_band=RELAXED_DELTA_BAND, max_spread=RELAXED_MAX_SPREAD,
                                   min_vol_frac=0.0)  # fmt: skip
            relaxed = bool(ranked)
        if relaxed:
            ranked[0]["reason"] = (f"relaxed filters (no {side} with |Δ| 0.45–0.85, spread ≤ 8 % and heavy volume): "
                                   + ranked[0]["reason"])  # fmt: skip
        if ranked:
            out[side] = {
                **ranked[0], "basis": "fast", "relaxed": relaxed, "expiry": str(snap["expiry"])[:10],
                "dte": (_date(snap["expiry"]) - today).days,
                "alternatives": [{k: x[k] for k in ("strike", "ask", "delta", "volume", "score")} for x in ranked[1:3]],
            }  # fmt: skip
    return out


def _date(v: Any) -> dt.date:
    return v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v)[:10])


def swing_picks(
    spot: float | None, atr: float | None, levels: Sequence[Mapping[str, Any]],
    snaps: Sequence[Mapping[str, Any]], *, at: dt.datetime, lot: int | None = None,
) -> dict[str, Any]:  # fmt: skip
    """{"bias": CE / PE / WAIT, "why", "plan", "expiry", "picks": {CE: [...], PE: [...]}, "lot"}."""
    base: dict[str, Any] = {
        "bias": "WAIT", "why": [], "plan": None, "expiry": None, "picks": {}, "lot": lot, "spot": spot,
        "note": "analysis for paper trading; long options only; no order placed",
    }  # fmt: skip
    if not spot or not atr or not levels:
        base["why"].append("no swing levels or price yet")
        return base
    today = at.astimezone(IST).date()
    snap = None
    for sn in sorted(snaps, key=lambda s: str(s.get("expiry"))):
        exp = sn.get("expiry")
        exp_d = exp if isinstance(exp, dt.date) else dt.date.fromisoformat(str(exp)[:10]) if exp else None
        if exp_d is not None and (exp_d - today).days >= MIN_DTE:
            snap = sn
            break
    if snap is None:
        base["why"].append(f"no expiry with at least {MIN_DTE} days left")
        return base
    p = plan(spot, atr, levels)
    base["plan"] = p
    if not p["sides"]:
        base["why"].append("needs a support below and a resistance above the price")
        base["expiry"] = str(snap["expiry"])[:10]
        base["favourable"] = favourable(snaps, spot, at)
        return base
    base["expiry"] = str(snap["expiry"])[:10]
    for side in ("CE", "PE"):
        base["picks"][side] = pick_strikes(side, snap, spot, p["sides"][side], at)
    base["favourable"] = favourable(snaps, spot, at)
    ok = [s for s in ("CE", "PE") if p["sides"][s]["ok"] and base["picks"][s]]
    if ok:
        base["bias"] = max(ok, key=lambda s: p["sides"][s]["rr"])
        sd = p["sides"][base["bias"]]
        lvl = p["resistance"] if base["bias"] == "CE" else p["support"]
        base["why"].append(
            f"{'up' if base['bias'] == 'CE' else 'down'} to {lvl['label']} {sd['target']:g}: reward {sd['reward']:g} "
            f"vs risk {sd['risk']:g} to the stop {sd['stop']:g} (R:R {sd['rr']:g}, {sd['reward'] / atr:.1f} ATR)"
        )
    else:
        s, r = p["support"], p["resistance"]
        base["why"].append(
            f"mid-range between {s['label']} {float(s['price']):g} and {r['label']} {float(r['price']):g}: "
            f"neither side pays {MIN_RR:g}× its risk — a call sets up near {float(s['high']):g}, "
            f"a put near {float(r['low']):g}"
        )
    return base
