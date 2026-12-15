"""Step 1 → 2: the code's numbers for each desk agent, cut from the live view (``engine.plumbing.live_view``).

Compact on purpose (fewer tokens = faster, cheaper): floats rounded, lists capped, nulls dropped, only the
rows near the price. Nothing here interprets; every value is a number the desks' code already computed.
The brief carries these facts verbatim, so a model never retypes a price.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

from engine.opt.buildup import chain_buildup
from engine.opt.oi_analysis import compact as oi_compact

__all__ = ["DESKS", "PRICE_MAX_AGE_SEC", "compact", "desk_facts", "five_min_bars", "leg_quote", "near_atm_quotes"]

DESKS = ("orderbook", "indicators", "options", "strategies", "memory")
PRICE_MAX_AGE_SEC = 10.0  # an option price older than this is never shown to an agent (= Settings.quote_max_age_sec)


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


def _age(ts: Any, now: dt.datetime) -> float | None:
    try:
        return (now - dt.datetime.fromisoformat(str(ts))).total_seconds()
    except (TypeError, ValueError):
        return None


def leg_quote(view: Mapping[str, Any], row: Mapping[str, Any], now: dt.datetime) -> dict[str, Any]:
    """The freshest price of one option leg, with its source and true age (owner 2026-12-07: no agent and no
    check may use stale data). Sources: the option's own TBT book (``opt_depth``, only when exact), the data
    socket's quote, the chain row. Each age is measured to ``now``; the book's age is its age at the view's
    data time plus the view's own age. The first fresh source in that order wins. ``fresh`` is False
    when none is within PRICE_MAX_AGE_SEC: callers then show no price (facts) or refuse (risk)."""
    sym = str(row.get("symbol") or "")
    cands: list[tuple[str, float, Any, Any, Any, Mapping[str, Any] | None]] = []
    dp = (view.get("opt_depth") or {}).get(sym)
    live = view.get("live") or {}
    view_age = _age(live.get("data_ts") or live.get("ts"), now)
    ok = bool(dp and dp.get("valid") and dp.get("bid") and dp.get("ask") and dp.get("age_sec") is not None)
    if dp and ok and view_age is not None:
        cands.append(("depth", float(dp["age_sec"]) + max(view_age, 0.0), dp["bid"], dp["ask"], None, dp))
    q = (view.get("quotes") or {}).get(sym) or {}
    qa = _age(q.get("ts"), now) if q.get("ts") else (now.timestamp() - int(q["ns"]) / 1e9 if q.get("ns") else None)
    if qa is not None:
        cands.append(("quote", qa, q.get("bid"), q.get("ask"), q.get("ltp"), None))
    ca = _age((view.get("options") or {}).get("snapshot_ts"), now)
    if ca is not None:
        cands.append(("chain", ca, row.get("bid"), row.get("ask"), row.get("ltp"), None))
    priced = [c for c in cands if c[2] is not None and c[3] is not None]
    # the option's own depth book is used only while it AGREES with a fresh socket / chain quote of the same symbol
    # (trade-price audit 2026-12-13: after the recorder re-centred the ATM depth subscription, books carried another
    # strike's / a frozen price with age 0 — 8 Dec 10:30 "26100 CE" book 270.15 / 271.00 vs socket and chain
    # 245.65 / 246.30 — and PAPER fills were booked on them). Tolerance: half the reference spread + 0.5 % of its mid,
    # at least 2 ticks.
    depth_check = None
    if priced and priced[0][0] == "depth":
        refs = [c for c in priced[1:] if c[1] <= PRICE_MAX_AGE_SEC]
        d = priced[0]
        if not refs:
            depth_check = "UNVERIFIED_NO_FRESH_REFERENCE"
        else:
            r = refs[0]
            dm, rm = (float(d[2]) + float(d[3])) / 2, (float(r[2]) + float(r[3])) / 2
            tol = max(0.10, 0.5 * (float(r[3]) - float(r[2])) + 0.005 * rm)
            depth_check = "AGREES" if abs(dm - rm) <= tol else f"DISAGREES ({dm:.2f} vs {r[0]} {rm:.2f})"
        if depth_check != "AGREES":
            priced = priced[1:]
    if not priced:
        return {
            "src": None,
            "age_sec": None,
            "bid": None,
            "ask": None,
            "ltp": None,
            "fresh": False,
            "book": None,
            "depth_check": depth_check,
        }
    # priority, not newest stamp: the book and the socket push only on change, so a quiet but current price
    # carries an older stamp than the chain's 3-s poll; each is used only while within PRICE_MAX_AGE_SEC
    fresh = [c for c in priced if c[1] <= PRICE_MAX_AGE_SEC]
    best = fresh[0] if fresh else min(priced, key=lambda c: c[1])
    ltp = best[4] if best[4] is not None else next((c[4] for c in priced if c[4] is not None), None)
    return {"src": best[0], "age_sec": round(max(best[1], 0.0), 1), "bid": float(best[2]), "ask": float(best[3]),
            "ltp": ltp, "fresh": best[1] <= PRICE_MAX_AGE_SEC, "book": best[5],
            "depth_check": depth_check}  # fmt: skip


def near_atm_quotes(view: Mapping[str, Any], width: int = 3, now: dt.datetime | None = None) -> list[dict[str, Any]]:
    """Trade-expiry CE/PE rows within ``width`` strikes of ATM: chain fields + the leg's freshest price
    (``leg_quote``). A price older than PRICE_MAX_AGE_SEC is not shown (bid / ask / ltp null, ``stale``);
    a book is shown only when it is the option's own live book, exact and fresh."""
    opt = view.get("options") or {}
    rows = opt.get("rows") or []
    if now is None:
        try:
            now = dt.datetime.fromisoformat(str((view.get("live") or {}).get("ts")))
        except ValueError:
            return []
    atm = _f((opt.get("desk") or {}).get("atm_strike"))
    strikes = sorted({float(r["strike"]) for r in rows if r.get("strike") is not None})
    if not strikes:
        return []
    if atm is None:
        spot = _f(opt.get("spot")) or strikes[len(strikes) // 2]
        atm = min(strikes, key=lambda s: abs(s - spot))
    i = min(range(len(strikes)), key=lambda j: abs(strikes[j] - atm))
    keep = set(strikes[max(0, i - width) : i + width + 1])
    depth = view.get("opt_depth") or {}
    out = []
    for r in rows:
        if float(r.get("strike") or 0) not in keep:
            continue
        sym = r.get("symbol")
        lq = leg_quote(view, r, now)
        fresh = bool(lq["fresh"])
        dp = depth.get(sym) if sym else None
        book = None
        dp_age = _f((dp or {}).get("age_sec"))
        if fresh and dp and dp.get("valid") and dp_age is not None and dp_age <= PRICE_MAX_AGE_SEC:
            # the option's own order book (Prime TBT depth), only while it is itself live
            book = {k: dp.get(k) for k in ("bid", "ask", "spread_pct", "bid_lots5", "ask_lots5", "imbalance5")}
        out.append({"book": book, "strike": r["strike"], "type": r.get("type"), "symbol": sym,
                    "ltp": lq["ltp"] if fresh else None, "bid": lq["bid"] if fresh else None,
                    "ask": lq["ask"] if fresh else None, "price_src": lq["src"], "price_age_sec": lq["age_sec"],
                    "stale": not fresh, "oi": r.get("oi"), "oi_change": r.get("oi_change"),
                    "iv": r.get("iv"), "delta": r.get("delta"), "theta": r.get("theta"),
                    "expiry": r.get("expiry")})  # fmt: skip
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
    # one key support / resistance list: the session's frozen level map (engine/ind/level_map.py, 2026-12-15) —
    # ≤ 3 a side, each with an id, a state (UNTESTED / TESTED / HELD / BREAKING / FLIPPED), its tests and holds;
    # the role changes only on acceptance. Low-volume nodes are where price moves fast, not levels.
    kl = [{"price": z.get("price"), "low": z.get("low"), "high": z.get("high"), "role": z.get("role"),
           "rank": z.get("rank"), "score": z.get("score"), "sources": list(z.get("sources") or [])[:5],
           "id": z.get("id"), "state": z.get("state"), "tests": z.get("tests"), "holds": z.get("holds"),
           "flips": z.get("flips"), "wall": z.get("wall"),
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


def oi_context(v: Mapping[str, Any]) -> dict[str, Any] | None:
    """Additive (owner 2026-12-14): the Options Desk's OI findings as CONTEXT for the Orderbook and Indicators
    agents — the strikes involved (with their futures equivalents = strike + basis, for execution / absorption
    confirmation and level checks), events, top concentrations and divergences. Advisory; never a vote."""
    d = (v.get("options") or {}).get("desk") or {}
    oa = d.get("oi_analysis") or {}
    if oa.get("status") in (None, "NO_DATA", "ERROR"):
        return None
    basis = _f(d.get("basis"))

    def fut(k: Any) -> float | None:
        kk = _f(k)
        return None if kk is None or basis is None else round(kk + basis, 1)

    conc = oa.get("concentration") or {}
    return {
        "note": "options positioning context (advisory): confirm or contradict with YOUR data",
        "overall": (oa.get("assessment") or {}).get("overall"), "status": oa.get("status"),
        "events": [{"event": e.get("event"), "stage": e.get("stage"),
                    "strikes": e.get("strikes") or ([e["strike"]] if e.get("strike") is not None else None),
                    "futures_equiv": [fut(k) for k in (e.get("strikes") or ([e.get("strike")] if e.get("strike")
                                                                             is not None else []))][:4]}
                   for e in (oa.get("events") or [])[:6]],
        "call_concentrations": [{"strike": r.get("strike"), "futures_equiv": fut(r.get("strike")),
                                 "state": r.get("state")} for r in (conc.get("CE") or [])[:2]],
        "put_concentrations": [{"strike": r.get("strike"), "futures_equiv": fut(r.get("strike")),
                                "state": r.get("state")} for r in (conc.get("PE") or [])[:2]],
        "divergences": [d_.get("scenario") for d_ in oa.get("divergences") or []][:4],
    }  # fmt: skip


def _options(v: Mapping[str, Any], now: dt.datetime | None = None) -> dict[str, Any]:
    o = v.get("options") or {}
    d = o.get("desk") or {}
    return {
        "snapshot_ts": o.get("snapshot_ts"), "spot": o.get("spot"), "vix": o.get("vix"), "expiry": o.get("expiry"),
        "iv_atm": d.get("iv_atm"), "atm_strike": d.get("atm_strike"), "basis": d.get("basis"),
        "pcr_oi": d.get("pcr_oi"), "pcr_vol": d.get("pcr_vol"), "pcr_change": d.get("pcr_change"),
        "max_pain": d.get("max_pain"), "gamma": d.get("gamma"), "oi_walls": d.get("oi_walls"),
        "iv_walls": d.get("iv_walls"), "straddle_em": d.get("straddle_em"), "writers": d.get("writers"),
        "quality_flags": d.get("quality_flags"), "near_atm": near_atm_quotes(v, 2, now),
        # IVP (block >= 80 unless jump-driven) and VRP percentile (size x0.5 >= 75), owner approval 2026-12-07
        "vol_gate": v.get("vol_gate"),
        # price × OI buildup (engine/opt/buildup.py; owner 2026-12-07 19:26): futures over 15 / 60 min and the
        # day, and near-ATM option legs on the day — inferred positioning, observed price and OI changes
        "futures_buildup": v.get("fut_buildup"),
        "chain_buildup": chain_buildup(o.get("rows") or [], _f(d.get("atm_strike"))),
        # additive (owner 2026-12-14 04:24): OI snapshot analysis — ΔOI windows, acceleration, persistence,
        # concentration / migration, PCR(ΔOI) and attribution, covering / unwinding / squeeze stages, divergences,
        # cross-expiry rollover; ADVISORY evidence (engine/opt/oi_analysis.py), observed vs inferred labelled
        "oi_analysis": oi_compact(d.get("oi_analysis") or {}),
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
        f = {**_orderbook(view), "options_oi_context": oi_context(view)}
    elif desk == "indicators":
        f = {**_indicators(view), "options_oi_context": oi_context(view)}
    elif desk == "options":
        f = _options(view, now)
    elif desk == "strategies":
        f = _strategies(view, now)
    elif desk == "memory":
        f = dict(memory or {})
    else:
        raise ValueError(desk)
    out: dict[str, Any] = compact(f)
    return out
