"""Swing support & resistance for the watchlist stocks (owner 2026-12-21 13:55): the S/R engine's own method — the
same vote families, family weights, saturation caps, source classification, pivot formula and clustering
(engine/ind/sr_zones.py, engine/ind/anchors.py), untouched — fed with swing inputs, and the top 3 a side.

What changes for swing trading, and why (the engine's core logic does not):

* **Time frame one step up.** Intraday "previous day / today / IB / intraday swing S/R" become previous week, month
  and quarter, 6-month and 52-week extremes, this week's range, and daily swing pivots (a zig-zag on daily candles
  at 1.5 × the daily ATR(14)) weighted by their touches and recency. Pivots are weekly and monthly floor pivots.
* **Volume profile over sessions.** A 20-session composite profile and the previous week's (from the stored
  1-minute candles; bucket ~0.25 % of price): POC (half weight, as in the engine), VAH, VAL, HVNs; VWAPs anchored
  at the 52-week high and low and at the last swing extremes.
* **Options and greeks — the intraday engine's own options map** (engine/opt/option_levels.py ``OptionLevels``, its
  logic unchanged) on the stock's **three monthly expiries combined** (owner 2026-12-21 19:42; current, next, the
  month after — swing_store.combine_chains): OI summed per strike with each expiry weighted by how much of the
  3-week horizon it is alive for (min(1, days to expiry ÷ 21), at least 0.2), gamma exposure summed across expiries
  as GEX is aggregated across expirations. Put walls PW1 / PW2 and call walls CW1 / CW2 by OI × closeness, and the
  gamma flip where the smoothed net dealer gamma changes sign. The swing settings, by the same proportions as
  intraday: the wall band is the horizon's p90 move (1.645 × the 3-week 1σ from the horizon IV, interpolated in
  total variance between the expiries), capped at 15 % (intraday: the day's p90, capped at 3 %); the closeness decay
  is 0.7 × the band (intraday 0.8 % against a ~1.1-1.2 % day band). Added for swing: the IV-implied 3-week ±1σ move.
  Confirmation reads the combined OI build-up at the level: put writing at a support, call writing at a resistance.
* **Distances in daily ATR.** Votes cluster within 0.25 × ATR(14, daily) (between 0.3 % and 1.5 % of price, the
  engine's 8–25 Nifty points scaled to a stock); levels are kept within 4 × ATR of the last close (the engine keeps
  one mean daily range).
* **Order-flow confirmation from the stored sessions** (the engine's 30 % family): absorption events at the zone over
  the last 20 sessions (``swing_ob_daily``), failed breaks on daily candles (pierced, closed back), exhaustion (a
  heavy-volume narrow day at the zone) and the order-flow winner of the last daily touch (candle_winner on the day's
  summed delta). Two daily closes through a zone mark it BROKEN, as in the engine.
* **Top 3 a side by score** — the most important levels, as the intraday engine draws (owner 2026-12-21 20:57; was 5);
  Strong / Medium / Weak at the engine's thresholds.
"""

from __future__ import annotations

import datetime as dt
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

from engine.ind import anchors as an
from engine.ind.candle_winner import judge as judge_candle
from engine.ind.sr_zones import CAP, FAMILY_WEIGHTS, MEDIUM, POC_FACTOR, STRONG, _cluster, pivots
from engine.ind.sr_zones import classify as engine_classify
from engine.opt.option_levels import OptionLevels

PER_SIDE = 3  # the intraday engine draws its top 3 a side by score (sr_zones.PER_SIDE; owner 2026-12-21 20:57)
ATR_N = 14
SWING_ATR_MULT = 1.5
CLUSTER_ATR = 0.25
CLUSTER_MIN_FRAC, CLUSTER_MAX_FRAC = 0.003, 0.015
REACH_ATR = 4.0
PROFILE_SESSIONS = 20
PROFILE_BUCKET_FRAC = 0.0025
RECENCY = 0.97  # per session since a swing pivot's last touch
W_LONG = {"pqh": 2.5, "pql": 2.5, "h6m": 2.5, "l6m": 2.5, "w52h": 3.0, "w52l": 3.0}
LONG_LABEL = {"pqh": "prev-quarter high", "pql": "prev-quarter low", "h6m": "6-month high", "l6m": "6-month low",
              "w52h": "52-week high", "w52l": "52-week low"}  # fmt: skip
W_CAL = {"pwh": 3.0, "pwl": 3.0, "pmh": 3.0, "pml": 3.0, "week_open": 2.0}
CAL_LABEL = {"pwh": "prev-week high", "pwl": "prev-week low", "pmh": "prev-month high", "pml": "prev-month low",
             "week_open": "week open"}  # fmt: skip
W_PROFILE = {"poc": 3.0, "vah": 2.0, "val": 2.0, "hvn": 1.5}
W_WALL = 2.5
W_FLIP = 2.0
W_IV_MOVE = 1.5
HORIZON_SESSIONS = 15  # the swing horizon: three weeks (owner 2026-12-21 14:47 / 19:42)
P90_Z = 1.645  # the wall band is the horizon's p90 move, as the intraday band is the day's p90 move
PROX_OF_BAND = 0.7  # wall closeness decay ÷ band: the intraday 0.8 % decay against its ~1.1-1.2 % p90 day band
SWING_WALL_RANGE = 0.15  # the cap on the swing wall band (intraday 3 %): a 3-week p90 move at IV 30 % is ~12 %
FLIP_MOVE_ATR = (
    0.25  # the gamma flip moves only by ≥ a quarter of the daily ATR (intraday: 50 index points, ~0.2 ATR5×)
)
ATR_TO_SD = 1.0 / 1.25  # daily ATR ≈ 1.25 daily σ (true range of a normal walk) when no IV is known
W_AVWAP = 2.0


def classify(source: str) -> str:
    """The engine's families; the gamma flip and the IV-implied move are options evidence."""
    s = str(source)
    if s.startswith(("gamma flip", "IV 3-week")):
        return "options"
    if s.startswith(("20-session ", "prev-week profile ")):
        return "volume_profile"
    return engine_classify(s)


def session_date(daily: Sequence[Mapping[str, Any]], today: dt.date | None) -> dt.date:
    """The session the levels are for: ``today`` while it has no stored daily candle yet (a live session, Monday
    included), else the next weekday after the last stored candle (evenings, weekends, holidays)."""
    last = an._d(daily[-1]["date"])
    if today is not None and today > last:
        return today
    nxt = last + dt.timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += dt.timedelta(days=1)
    return nxt


def live_price(ctx: Mapping[str, Any], daily: Sequence[Mapping[str, Any]]) -> float:
    """The live price when the caller has one (``ctx["last"]``: the stock's spot from the live option chain), else
    the last stored daily close — so supports and resistances are split at where the stock trades now."""
    p = ctx.get("last")
    if isinstance(p, int | float) and p > 0:
        return float(p)
    return float(daily[-1]["c"])


def horizon_band(chain: Mapping[str, Any], spot: float, scale: float | None) -> tuple[float | None, float | None]:
    """(1σ move, p90 band) over the swing horizon (HORIZON_SESSIONS): from the horizon IV of the three expiries
    (spot · IV · √(sessions / 252)); without IV, from the daily ATR (ATR · √sessions, the square-root-of-time rule)."""
    iv = chain.get("horizon_iv") or (chain.get("summary") or {}).get("atm_iv")
    if isinstance(iv, int | float) and iv > 0:
        sd = spot * float(iv) / 100.0 * (HORIZON_SESSIONS / 252) ** 0.5
    elif scale:
        sd = scale * HORIZON_SESSIONS**0.5 * ATR_TO_SD
    else:
        return None, None
    return sd, P90_Z * sd


def option_votes(chain: Mapping[str, Any], scale: float | None, m: OptionLevels | None = None) -> list[dict[str, Any]]:
    """The intraday options map (``OptionLevels``, its logic unchanged) on the three expiries combined for the swing
    horizon (``chain``: engine/plumbing/swing_store.combine_chains), plus the IV-implied 3-week ±1σ move."""
    strikes = list(chain.get("strikes") or [])
    spot = chain.get("spot")
    if not strikes or not isinstance(spot, int | float) or not spot:
        return []
    sd, band = horizon_band(chain, float(spot), scale)
    rows = []
    for k in strikes:
        for side in ("ce", "pe"):
            if k.get(f"{side}_oi"):
                rows.append({"strike": k["strike"], "option_type": side.upper(), "oi": k.get(f"{side}_oi"),
                             "gamma": k.get(f"{side}_gamma")})  # fmt: skip
    prox = PROX_OF_BAND * band / float(spot) if band else None
    if m is None:  # one snapshot; the live view keeps one map per stock so the engine's hold / replace rules apply
        m = OptionLevels(wall_range=SWING_WALL_RANGE, prox_scale=prox or 0.008,
                         flip_move=FLIP_MOVE_ATR * (scale or 0.0))  # fmt: skip
    else:
        m.prox_scale = prox or m.prox_scale
        m.flip_move = FLIP_MOVE_ATR * (scale or 0.0) or m.flip_move
    if band:
        m.band_pts = band
    m.update(dt.datetime.now(dt.UTC), {"rows": rows, "spot": float(spot)}, None)
    out: list[dict[str, Any]] = []
    top = m.max_oi or 1.0
    for slot, v in m.slots.items():
        k = float(v["strike"])
        if slot == "FLIP":
            out.append({"price": k, "low": k, "high": k, "weight": W_FLIP, "source": f"gamma flip ≈ {k:g}"})
        else:
            side = "put" if slot.startswith("PW") else "call"
            w = W_WALL * (0.5 + 0.5 * float(v.get("oi") or 0.0) / top)
            out.append({"price": k, "low": k, "high": k, "weight": round(w, 3),
                        "source": f"{side} OI wall {k:g} ({slot}, 3 expiries)"})  # fmt: skip
    iv = chain.get("horizon_iv")
    if sd and isinstance(iv, int | float) and iv > 0:  # an options level only when the IV is known (not ATR-derived)
        for p, lab in ((float(spot) + sd, "high"), (float(spot) - sd, "low")):
            out.append({"price": round(p, 2), "low": round(p, 2), "high": round(p, 2), "weight": W_IV_MOVE,
                        "source": f"IV 3-week move {lab} (±1σ, IV {iv:g} %)"})  # fmt: skip
    return out


def daily_range_scale(daily: Sequence[Mapping[str, Any]], n: int = ATR_N) -> float | None:
    """Wilder ATR(n) of daily candles (``o``, ``h``, ``l``, ``c``; oldest first)."""
    from engine.opt.atr import WilderAtr  # noqa: PLC0415

    w = WilderAtr(n)
    for r in daily:
        w.update(float(r["h"]), float(r["l"]), float(r["c"]))
    return w.value


def swing_pivots(daily: Sequence[Mapping[str, Any]], threshold: float) -> list[dict[str, Any]]:
    """Confirmed daily swing highs / lows of a zig-zag that reverses on ``threshold`` (price units)."""
    out: list[dict[str, Any]] = []
    if not daily or threshold <= 0:
        return out
    direction, hi_i, lo_i = 0, 0, 0
    for i, r in enumerate(daily):
        h, lo = float(r["h"]), float(r["l"])
        if h >= float(daily[hi_i]["h"]):
            hi_i = i
        if lo <= float(daily[lo_i]["l"]):
            lo_i = i
        if direction >= 0 and float(daily[hi_i]["h"]) - lo >= threshold and hi_i < i:
            out.append({"kind": "HIGH", "price": float(daily[hi_i]["h"]), "date": daily[hi_i]["date"]})
            direction, lo_i = -1, i
        elif direction <= 0 and h - float(daily[lo_i]["l"]) >= threshold and lo_i < i:
            out.append({"kind": "LOW", "price": float(daily[lo_i]["l"]), "date": daily[lo_i]["date"]})
            direction, hi_i = 1, i
    return out


def composite_profile(minutes: Sequence[tuple[float, float, float, float]], bucket: float) -> list[tuple[float, float]]:
    """(price low, volume) buckets from 1-minute candles (h, l, c, volume): each minute's volume spread evenly over
    the buckets its range covers (the engine's CANDLE-tier profile)."""
    acc: dict[int, float] = {}
    for h, lo, _c, v in minutes:
        if v <= 0:
            continue
        a, b = int(lo // bucket), int(h // bucket)
        share = v / (b - a + 1)
        for k in range(a, b + 1):
            acc[k] = acc.get(k, 0.0) + share
    return [(k * bucket, v) for k, v in sorted(acc.items())]


def anchored_vwap(
    minutes: Sequence[tuple[dt.datetime, float, float, float, float]], since: dt.datetime
) -> float | None:
    pv = vol = 0.0
    for t, h, lo, c, v in minutes:
        if t >= since and v > 0:
            pv += (h + lo + c) / 3 * v
            vol += v
    return pv / vol if vol else None


def _touches(daily: Sequence[Mapping[str, Any]], price: float, tol: float) -> tuple[int, int | None]:
    """Daily candles whose range came within ``tol`` of ``price``; sessions since the last one."""
    n, last = 0, None
    for i, r in enumerate(daily):
        if float(r["l"]) - tol <= price <= float(r["h"]) + tol:
            n += 1
            last = i
    return n, None if last is None else len(daily) - 1 - last


def candidates(ctx: Mapping[str, Any]) -> tuple[list[dict[str, Any]], float | None]:
    """Every swing vote {price, low, high, weight, source} and the daily ATR."""
    daily = [r for r in ctx.get("daily") or [] if r.get("h") is not None]
    if not daily:
        return [], None
    today = session_date(daily, ctx.get("today"))
    a = daily_range_scale(daily)
    out: list[dict[str, Any]] = []

    def add(p: float | None, w: float, src: str, lo: float | None = None, hi: float | None = None) -> None:
        if p is not None and w > 0:
            out.append({"price": float(p), "low": float(p if lo is None else lo),
                        "high": float(p if hi is None else hi), "weight": round(w, 3), "source": src})  # fmt: skip

    cal = an.calendar_anchors(daily, today, None)
    for k, w in W_CAL.items():
        add(cal.get(k), w, CAL_LABEL[k])
    for k, v in an.multi_month_anchors(daily, today).items():
        add(v, W_LONG[k], LONG_LABEL[k])
    monday = today - dt.timedelta(days=today.weekday())
    week = [r for r in daily if monday <= an._d(r["date"]) < today]
    if week:
        add(max(float(r["h"]) for r in week), 2.0, "this-week high")
        add(min(float(r["l"]) for r in week), 2.0, "this-week low")
    # daily swing pivots, weighted by touches and recency
    if a:
        tol = 0.15 * a
        dates = [str(r["date"])[:10] for r in daily]
        for sp in swing_pivots(daily, SWING_ATR_MULT * a)[-24:]:
            k0 = dates.index(str(sp["date"])[:10]) if str(sp["date"])[:10] in dates else 0
            t, ago = _touches(daily[k0:], sp["price"], tol)  # the pivot and its later tests
            w = min(3.0, 1.0 + 0.5 * max(0, t - 2)) * RECENCY ** (ago or 0)
            add(sp["price"], w, f"swing S/R ×{t} ({'high' if sp['kind'] == 'HIGH' else 'low'} {str(sp['date'])[5:10]})")
    # composite volume profiles
    last = float(daily[-1]["c"])
    bucket = max(float(ctx.get("tick") or 0.05), round(last * PROFILE_BUCKET_FRAC, 2))
    mins = list(ctx.get("minutes") or [])
    if mins:
        sessions = sorted({t.date() for t, *_ in mins})
        keep = set(sessions[-PROFILE_SESSIONS:])
        prof = an.profile_stats(composite_profile([(h, lo, c, v) for t, _o, h, lo, c, v in mins if t.date() in keep],
                                                  bucket), bucket)  # fmt: skip
        for k in ("poc", "vah", "val"):
            add(prof.get(k), W_PROFILE[k], f"20-session {'POC' if k == 'poc' else k.upper()}")
        for h in prof.get("hvn", []):
            add(h, W_PROFILE["hvn"], "20-session HVN")
        pw = [d for d in sessions if monday - dt.timedelta(days=7) <= d < monday]
        if pw:
            pws = set(pw)
            pp = an.profile_stats(composite_profile([(h, lo, c, v) for t, _o, h, lo, c, v in mins if t.date() in pws],
                                                    bucket), bucket)  # fmt: skip
            for k in ("poc", "vah", "val"):
                add(pp.get(k), W_PROFILE[k] * 0.8, f"prev-week profile {'POC' if k == 'poc' else k.upper()}")
        # VWAPs anchored at the last swing extremes
        if a:
            sw = swing_pivots(daily, SWING_ATR_MULT * a)
            for kind in ("HIGH", "LOW"):
                last_sw = next((s for s in reversed(sw) if s["kind"] == kind), None)
                if last_sw is None:
                    continue
                since = dt.datetime.combine(an._d(last_sw["date"]), dt.time(0, 0), mins[0][0].tzinfo)
                # only when the stored minutes reach back to the pivot: a VWAP from a later start is mislabelled
                if min(t for t, *_ in mins).date() <= since.date():
                    av = anchored_vwap([(t, h, lo, c, vv) for t, _o, h, lo, c, vv in mins], since)
                    add(av, W_AVWAP, f"VWAP from swing {kind.lower()} {str(last_sw['date'])[5:10]}")
    # options and greeks: the intraday engine's options map on the stock's chain
    out.extend(option_votes(ctx.get("chain") or {}, a, ctx.get("option_map")))
    # weekly and monthly floor pivots (supporting evidence only, as in the engine)
    pw_rows = [r for r in daily if monday - dt.timedelta(days=7) <= an._d(r["date"]) < monday]
    if pw_rows:
        for p in pivots({"high": max(float(r["h"]) for r in pw_rows), "low": min(float(r["l"]) for r in pw_rows),
                         "close": float(pw_rows[-1]["c"])}):  # fmt: skip
            add(p["price"], p["weight"], f"{p['source']} (week)")
    return out, a


def _confirm(z: Mapping[str, Any], role: str, ctx: Mapping[str, Any], a: float) -> tuple[float, list[str], str, Any]:
    """The order-flow family (0..1), its events, the zone state and the last daily touch's winner."""
    daily = [r for r in ctx.get("daily") or [] if r.get("h") is not None][-60:]
    lo, hi, mid = float(z["low"]), float(z["high"]), float(z["price"])
    ev: list[str] = []
    score = 0.0
    tol = 0.1 * a
    # absorption events at the zone in the stored sessions
    n_abs = 0
    for day in ctx.get("ob_days") or []:
        for e in (day.get("summary") or {}).get("absorption") or []:
            p = e.get("price")
            if (
                isinstance(p, int | float)
                and lo - tol <= float(p) <= hi + tol
                and e.get("side") in (None, "", "BID" if role == "SUPPORT" else "ASK")  # the defending side only
            ):
                n_abs += 1
    if n_abs:
        score += min(0.5, 0.15 * n_abs)
        ev.append(f"absorption ×{n_abs}")
    # failed breaks and exhaustion on daily candles; two closes through → BROKEN
    vols = [float(r.get("v") or 0) for r in daily]
    vmed = statistics.median(vols) if vols else 0.0
    fake = exh = 0
    closes_through = 0
    for r in daily:
        h, low, c, v = float(r["h"]), float(r["l"]), float(r["c"]), float(r.get("v") or 0)
        if role == "SUPPORT":
            if low < lo and c >= lo:
                fake += 1
            closes_through = closes_through + 1 if c < lo else 0
        else:
            if h > hi and c <= hi:
                fake += 1
            closes_through = closes_through + 1 if c > hi else 0
        if low <= hi and h >= lo and vmed and v >= 1.5 * vmed and (h - low) <= 0.7 * a:
            exh += 1
    if fake:
        score += min(0.4, 0.2 * fake)
        ev.append(f"failed break ×{fake}")
    if exh:
        score += min(0.3, 0.15 * exh)
        ev.append(f"exhaustion ×{exh}")
    # the stored order books at the level (last 10 sessions): big resting orders, icebergs, absorbed rows on the
    # defending side, and order-book trap zones overlapping it
    def_side = "BID" if role == "SUPPORT" else "ASK"
    big = ice = trap = absorbed = 0
    for day in list(ctx.get("ob_days") or [])[:10]:
        summ = day.get("summary") or {}
        for r in summ.get("rows") or []:
            p = r.get("price")
            if not isinstance(p, int | float) or not lo - tol <= float(p) <= hi + tol:
                continue
            if r.get("side") not in (None, "", def_side):
                continue
            big += 1 if r.get("big") else 0
            ice += 1 if float(r.get("iceberg") or 0) >= 0.5 else 0
            absorbed += 1 if r.get("absorbed") else 0
        for tz in summ.get("trap_zones") or []:
            tl, th = tz.get("low"), tz.get("high")
            if isinstance(tl, int | float) and isinstance(th, int | float) and tl <= hi + tol and th >= lo - tol:
                trap += 1
    if big:
        score += min(0.2, 0.05 * big)
        ev.append(f"big {'bids' if def_side == 'BID' else 'offers'} ×{big}")
    if ice:
        score += min(0.2, 0.1 * ice)
        ev.append(f"iceberg ×{ice}")
    if trap:
        score += min(0.2, 0.1 * trap)
        ev.append(f"trap zone ×{trap}")
    if absorbed and not n_abs:
        score += min(0.2, 0.1 * absorbed)
        ev.append(f"absorbed {'bids' if def_side == 'BID' else 'offers'} ×{absorbed}")
    # role reversal: a resistance taken out by two daily closes and now held as support (or the reverse)
    recent = daily[-20:]
    for i in range(len(recent) - 2):
        a1, a2 = float(recent[i]["c"]), float(recent[i + 1]["c"])
        flipped = (a1 > hi and a2 > hi) if role == "SUPPORT" else (a1 < lo and a2 < lo)
        before = recent[max(0, i - 10) : i]
        was = any((float(r["c"]) < lo) if role == "SUPPORT" else (float(r["c"]) > hi) for r in before)
        if flipped and was:
            score += 0.15
            ev.append(f"role reversal ({'old resistance' if role == 'SUPPORT' else 'old support'}, "
                      f"broken {str(recent[i]['date'])[5:10]})")  # fmt: skip
            break
    # option writers adding at the level: since the previous session and in the last hour (real-time tracking)
    side = "pe" if role == "SUPPORT" else "ce"
    at = [
        k for k in (ctx.get("chain") or {}).get("strikes") or [] if lo - tol <= float(k.get("strike") or 0) <= hi + tol
    ]
    add_oi = sum(float(k.get(f"{side}_oich") or 0) for k in at)
    add_60 = sum(float(k.get(f"{side}_60m") or 0) for k in at)
    name = "put" if side == "pe" else "call"
    if add_oi > 0:
        score += 0.15
        ev.append(f"{name} writing +{add_oi:,.0f} OI")
    if add_60 > 0:
        score += 0.1
        ev.append(f"{name} writing +{add_60:,.0f} OI in the last hour")
    elif add_60 < 0 and add_oi <= 0:
        score -= 0.1
        ev.append(f"{name} OI unwinding {add_60:,.0f} in the last hour")
    # who won the last daily touch on order flow
    winner = None
    deltas = ctx.get("day_delta") or {}
    for r in reversed(daily):
        if float(r["l"]) - tol <= mid <= float(r["h"]) + tol:
            dd = deltas.get(str(r["date"])[:10])
            cdl = {"t": dt.datetime.combine(an._d(r["date"]), dt.time(9, 15)), "o": r["o"], "h": r["h"], "l": r["l"],
                   "c": r["c"], "v": dd["volume"] if dd else r.get("v"), "delta": dd["delta"] if dd else None,
                   "cells": [], "last_delta": None}  # fmt: skip
            w = judge_candle(cdl, [])
            winner = {"date": str(r["date"])[:10], "winner": w["winner"], "why": w["why"], "flow": w["flow"]}
            if w["flow"] and w["winner"] == ("BUYERS" if role == "SUPPORT" else "SELLERS"):
                score += 0.2
                ev.append(f"{w['winner'].lower()} won the last touch")
            break
    score = max(0.0, score)
    state = "BROKEN" if closes_through >= 2 else "CONFIRMED" if score >= 0.4 else "TESTED" if ev else "UNTESTED"
    if state == "BROKEN":
        score = 0.0
    return min(1.0, score), ev, state, winner


def swing_levels(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """{"levels": up to 3 supports and 3 resistances, "atr", "note"} for one stock. ``ctx``: ``daily`` (date, o, h,
    l, c, v; oldest first), ``minutes`` ((ts, o, h, l, c, v)), ``chain`` (latest option snapshot), ``ob_days``
    (stored order-book summaries), ``day_delta`` (date → {volume, delta}), ``tick``, and when known ``last`` (the
    live price) and ``today`` (the session date)."""
    cands, a = candidates(ctx)
    daily = [r for r in ctx.get("daily") or [] if r.get("h") is not None]
    if not cands or not a or not daily:
        return {"levels": [], "atr": a, "note": "not enough daily history for swing levels yet"}
    last = live_price(ctx, daily)
    dist = min(CLUSTER_MAX_FRAC * last, max(CLUSTER_MIN_FRAC * last, CLUSTER_ATR * a))
    clusters: list[dict[str, Any]] = []
    for g in _cluster(cands, dist):
        fam: dict[str, float] = {}
        for c in g:
            f = classify(str(c["source"]))
            w = float(c["weight"]) * (POC_FACTOR if "POC" in str(c["source"]) else 1.0)
            fam[f] = fam.get(f, 0.0) + w
        if not set(fam) - {"pivots"}:
            continue  # a pivot alone is not a zone (as in the engine)
        wsum = sum(float(c["weight"]) for c in g)
        # weights are rounded to 3 decimals, so a cluster of tiny ones can sum to 0: then a plain average (found by
        # the walk-forward backtest, 2026-12-23 — it raised ZeroDivisionError)
        price = (sum(float(c["price"]) * float(c["weight"]) for c in g) / wsum if wsum > 0
                 else sum(float(c["price"]) for c in g) / len(g))  # fmt: skip
        lo = max(min(min(float(c["low"]), float(c["price"])) for c in g), price - dist)
        hi = min(max(max(float(c["high"]), float(c["price"])) for c in g), price + dist)
        lo, hi = min(lo, price - 0.1 * a), max(hi, price + 0.1 * a)
        strengths = {f: min(1.0, v / CAP[f]) for f, v in fam.items()}
        clusters.append({
            "price": round(price, 2), "low": round(lo, 2), "high": round(hi, 2),
            "structural": round(sum(FAMILY_WEIGHTS[f] * s for f, s in strengths.items()), 3),
            "families": {k: round(v, 2) for k, v in strengths.items()},
            "sources": [str(c["source"]) for c in sorted(g, key=lambda c: -float(c["weight"]))],
        })  # fmt: skip
    _sd, band = horizon_band(ctx.get("chain") or {}, last, a)
    reach = max(REACH_ATR * a, band or 0.0)  # levels within the 3-week p90 move (at least 4 daily ATRs)
    near = [c for c in clusters if abs(c["price"] - last) <= reach]
    out: list[dict[str, Any]] = []
    for role in ("SUPPORT", "RESISTANCE"):
        side = [dict(c) for c in near if (c["price"] < last) == (role == "SUPPORT")]
        for c in side:
            of, ev, state, winner = _confirm(c, role, ctx, a)
            c["confirmation"] = {"orderflow": round(of, 2), "events": ev, "state": state, "last_touch": winner}
            c["score"] = round(float(c["structural"]) + FAMILY_WEIGHTS["orderflow"] * of, 3)
            c["role"] = role
        side.sort(key=lambda c: (-c["score"], abs(c["price"] - last)))
        for rank, c in enumerate(side[:PER_SIDE], 1):
            c["rank"] = rank
            c["label"] = f"{'S' if role == 'SUPPORT' else 'R'}{rank}"
            c["strength"] = "Strong" if c["score"] >= STRONG else "Medium" if c["score"] >= MEDIUM else "Weak"
            c["dist"] = round(c["price"] - last, 2)
            c["dist_atr"] = round((c["price"] - last) / a, 2)
            c["id"] = f"{c['label']}@{c['price']:g}"
            out.append(c)
    return {"levels": sorted(out, key=lambda c: c["price"]), "atr": round(a, 2), "last": last,
            "note": None if out else "no swing level within the 3-week move", "reach": round(reach, 2)}  # fmt: skip
