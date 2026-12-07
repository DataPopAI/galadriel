"""Step 1 → 2: the code's numbers for each desk agent, cut from the live view (``engine.plumbing.live_view``).

Compact on purpose (fewer tokens = faster, cheaper): floats rounded, lists capped, nulls dropped, only the
rows near the price. Nothing here interprets; every value is a number the desks' code already computed.
The brief carries these facts verbatim, so a model never retypes a price.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

__all__ = ["DESKS", "compact", "desk_facts", "five_min_bars", "near_atm_quotes"]

DESKS = ("orderbook", "indicators", "options", "strategies", "memory")


def compact(x: Any, nd: int = 2, max_list: int = 12) -> Any:
    if isinstance(x, float):
        return round(x, nd)
    if isinstance(x, Mapping):
        return {str(k): compact(v, nd, max_list) for k, v in x.items() if v is not None and v not in ([], {})}
    if isinstance(x, (list, tuple)):
        return [compact(v, nd, max_list) for v in list(x)[:max_list]]
    return x


def _f(x: Any) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def five_min_bars(bars: list[Mapping[str, Any]], n: int = 6) -> list[dict[str, Any]]:
    """Closed 1-minute bars folded into 5-minute context bars (owner rule: only 1 m and 5 m anywhere)."""
    out: dict[str, dict[str, Any]] = {}
    for b in bars:
        if b.get("forming") or b.get("o") is None:
            continue
        t = dt.datetime.fromisoformat(str(b["t"]))
        k = t.replace(minute=t.minute - t.minute % 5, second=0).strftime("%H:%M")
        o = out.get(k)
        if o is None:
            out[k] = {"t": k, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b.get("v") or 0.0,
                      "delta": b.get("delta") or 0.0}  # fmt: skip
        else:
            o["h"], o["l"], o["c"] = max(o["h"], b["h"]), min(o["l"], b["l"]), b["c"]
            o["v"] += b.get("v") or 0.0
            o["delta"] += b.get("delta") or 0.0
    return list(out.values())[-n:]


def _one_min(bars: list[Mapping[str, Any]], n: int = 8) -> list[dict[str, Any]]:
    out = []
    for b in bars[-n:]:
        if b.get("o") is None:
            continue
        out.append({"t": str(b["t"])[11:16], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b.get("v"),
                    "delta": b.get("delta"), "forming": bool(b.get("forming"))})  # fmt: skip
    return out


def near_atm_quotes(view: Mapping[str, Any], width: int = 3) -> list[dict[str, Any]]:
    """Trade-expiry CE/PE rows within ``width`` strikes of ATM, chain fields + the data socket's live quote."""
    opt = view.get("options") or {}
    rows = opt.get("rows") or []
    atm = _f((opt.get("desk") or {}).get("atm_strike"))
    strikes = sorted({float(r["strike"]) for r in rows if r.get("strike") is not None})
    if not strikes:
        return []
    if atm is None:
        spot = _f(opt.get("spot")) or strikes[len(strikes) // 2]
        atm = min(strikes, key=lambda s: abs(s - spot))
    i = min(range(len(strikes)), key=lambda j: abs(strikes[j] - atm))
    keep = set(strikes[max(0, i - width) : i + width + 1])
    quotes = view.get("quotes") or {}
    depth = view.get("opt_depth") or {}
    out = []
    for r in rows:
        if float(r.get("strike") or 0) not in keep:
            continue
        sym = r.get("symbol")
        q = quotes.get(sym) if sym else None
        dp = depth.get(sym) if sym else None
        book = None
        if dp:  # the option's own order book (Prime TBT depth): spread and size an entry would meet
            book = {k: dp.get(k) for k in ("bid", "ask", "spread_pct", "bid_lots5", "ask_lots5", "imbalance5",
                                           "valid", "age_sec")}  # fmt: skip
        out.append({"book": book,"strike": r["strike"], "type": r.get("type"), "symbol": sym,
                    "ltp": (q or {}).get("ltp", r.get("ltp")), "bid": (q or {}).get("bid", r.get("bid")),
                    "ask": (q or {}).get("ask", r.get("ask")), "oi": r.get("oi"), "oi_change": r.get("oi_change"),
                    "iv": r.get("iv"), "delta": r.get("delta"), "theta": r.get("theta")})  # fmt: skip
    return out


def _orderbook(v: Mapping[str, Any]) -> dict[str, Any]:
    ob = v.get("orderbook") or {}
    last = _f(ob.get("last_price")) or _f((v.get("live") or {}).get("price"))
    rows = [r for r in ob.get("per_row") or [] if last is None or abs(float(r.get("price") or 0) - last) <= 40]
    rows.sort(
        key=lambda r: -(float(r.get("executed") or 0) + float(r.get("pulled_est") or 0) + float(r.get("added") or 0))
    )
    return {
        "last": last, "bid": ob.get("best_bid"), "ask": ob.get("best_ask"), "spread": ob.get("spread"),
        "microprice": ob.get("microprice"), "imbalance": ob.get("imbalance"),
        "cvd": {k: (ob.get("cvd") or {}).get(k) for k in ("session", "rolling", "slope", "quality")},
        "footprint": {k: (ob.get("footprint") or {}).get(k) for k in (
            "delta_poc", "unfinished_high", "unfinished_low", "bar_delta_divergence", "poc_migration",
            "open_unfinished")},
        "rows_near_price": [{k: r.get(k) for k in ("price", "side", "resting_lots", "added", "executed",
                                                   "cancelled_lots", "pulled_est", "iceberg_score", "absorbed",
                                                   "stacking", "big_tag")} for r in rows[:8]],
        "absorption_recent": [{"side": a.get("side"), "price": a.get("price")}
                              for a in (ob.get("absorption") or [])[-4:]],
        "signals": ob.get("signals"), "fired": ob.get("fired"), "confirmed": ob.get("confirmed"),
        "trap_zones": [{k: z.get(k) for k in ("side", "low", "high", "state")} for z in ob.get("trap_zones") or []],
        "data_state": ob.get("data_state"), "flags": ob.get("data_quality_flags"),
    }  # fmt: skip


def _indicators(v: Mapping[str, Any]) -> dict[str, Any]:
    il = v.get("ind_live") or {}
    bars = list(v.get("bars") or [])
    last = _f((v.get("live") or {}).get("price"))
    # one key support / resistance list (engine/ind/key_levels.py): previous-day / weekly-composite / today's
    # profile, PDH/PDL/PDC, previous week / month, IB, untouched swing extremes, anchored VWAPs, order blocks,
    # OI walls — merged and scored; ≤ 3 a side. Low-volume nodes are where price moves fast, not levels.
    kl = [{"price": z.get("price"), "low": z.get("low"), "high": z.get("high"), "role": z.get("role"),
           "rank": z.get("rank"), "score": z.get("score"), "sources": list(z.get("sources") or [])[:5],
           "dist": None if last is None else round(float(z["price"]) - last, 1)}
          for z in v.get("key_levels") or []]  # fmt: skip
    return {
        "last": last, "today": v.get("indicators"), "vwap": il.get("vwap"), "auction": il.get("auction"),
        "profile_vs_prior": il.get("profile_vs_prior"), "registry": il.get("registry"),
        "bars_1m": _one_min(bars, 6), "bars_5m": five_min_bars(bars),
        "key_levels": kl,
        "fast_zones": [{"low": z.get("low"), "high": z.get("high")} for z in v.get("fast_zones") or []],
        "previous": [{k: p.get(k) for k in ("session_date", "high", "low", "close", "poc", "vah", "val")}
                     for p in (v.get("previous") or [])[:2]],
    }  # fmt: skip


def _options(v: Mapping[str, Any]) -> dict[str, Any]:
    o = v.get("options") or {}
    d = o.get("desk") or {}
    return {
        "snapshot_ts": o.get("snapshot_ts"), "spot": o.get("spot"), "vix": o.get("vix"), "expiry": o.get("expiry"),
        "iv_atm": d.get("iv_atm"), "atm_strike": d.get("atm_strike"), "basis": d.get("basis"),
        "pcr_oi": d.get("pcr_oi"), "pcr_vol": d.get("pcr_vol"), "pcr_change": d.get("pcr_change"),
        "max_pain": d.get("max_pain"), "gamma": d.get("gamma"), "oi_walls": d.get("oi_walls"),
        "iv_walls": d.get("iv_walls"), "straddle_em": d.get("straddle_em"), "writers": d.get("writers"),
        "quality_flags": d.get("quality_flags"), "near_atm": near_atm_quotes(v, 2),
    }  # fmt: skip


def _strategies(v: Mapping[str, Any], now: dt.datetime) -> dict[str, Any]:
    st = v.get("strategies") or {}
    recent = []
    for c in st.get("candidates") or []:
        try:
            age = (now - dt.datetime.fromisoformat(str(c["ts"]))).total_seconds()
        except (KeyError, ValueError):
            continue
        if age <= 600:
            recent.append({**{k: c.get(k) for k in ("ts", "strategy", "dir", "relation", "price", "level_price",
                                                     "target", "agreeing", "why")}, "age_sec": int(age)})  # fmt: skip
    inel: dict[str, int] = {}
    for why in (st.get("ineligible") or {}).values():
        inel[str(why)] = inel.get(str(why), 0) + 1
    return {"eval_ts": st.get("eval_ts"), "eligible": st.get("eligible"), "candidates_10m": recent[-10:],
            "ineligible_reasons": inel, "conflicts": (st.get("conflicts") or [])[-3:]}  # fmt: skip


def desk_facts(
    desk: str, view: Mapping[str, Any], now: dt.datetime, memory: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    if desk == "orderbook":
        f = _orderbook(view)
    elif desk == "indicators":
        f = _indicators(view)
    elif desk == "options":
        f = _options(view)
    elif desk == "strategies":
        f = _strategies(view, now)
    elif desk == "memory":
        f = dict(memory or {})
    else:
        raise ValueError(desk)
    out: dict[str, Any] = compact(f)
    return out
