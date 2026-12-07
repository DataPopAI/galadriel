"""Key support / resistance for the chart and the agents (owner 2026-12-06): one list, institutional method.

Every piece of evidence is a weighted vote at a price; votes within ``MERGE_PTS`` are one level whose score is
the sum — agreement between independent methods is what makes a level important. Evidence is found by anchor
and by state (``engine/ind/anchors.py``), never by counting back a fixed number of sessions:

  previous day        high 3, low 3, close 2, POC 3, VAH 2, VAL 2, high-volume node 1.5
  weekly composite    POC 3, VAH 2, VAL 2, HVN 1.5   (previous calendar week's Monday → yesterday)
  calendar anchors    previous week high / low 3, previous month high / low 3, this week's open 2
  multi-month         52-week high / low 3, 6-month high / low 2.5, previous quarter high / low 2.5 (index daily
                      history + live basis; owner 2026-12-07, FYERS Prime deep history)
  Initial Balance     high 2.5, low 2.5   (first 60 min, once complete)
  today               high 2, low 2, POC 2, VAH 1.5, VAL 1.5, HVN 1
  liquidity pools     untouched daily swing high / low 2.5   (kept until price trades through)
  anchored VWAP       week open, last major swing high / low, scheduled events: 2 each
  swing S/R           respected 5-minute pivot zone: 1 + 0.5 · (touches − 2) ≤ 3, × 0.8 per session since
  order blocks        unbroken 5-minute order block 1 (least evidence of all; low weight until measured)
  option-OI walls     call wall / put wall of the trade expiry (+ basis) 2.5

merge: candidates sorted by price; one joins the current level while within ``MERGE_PTS`` of its first price;
price = weight-averaged, band = the members' extent (≥ ± ``MIN_HALF_WIDTH``), score = Σ weights.

select: role by the last price (below = SUPPORT, above = RESISTANCE); within ``RANGE_MULT`` × the mean daily
range of the last 5 sessions (≥ ``MIN_RANGE_PTS``); score ≥ ``MIN_SCORE``; strongest first, a level within
``MIN_SEP_PTS`` of a stronger one joins it; ≤ ``MAX_PER_SIDE`` a side. Low-volume nodes are returned apart
(``fast_zones``): price moves through them; they are gaps, not support or resistance.

Display and context only: levels never generate or size a trade; the opportunity gate uses them only to refuse
a signal whose minimum target lies beyond an opposing level. Every constant is provisional (OPEN_VALUES); the
weights are to be refit from each source's measured reaction rate after the PAPER month.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["MAX_PER_SIDE", "MERGE_PTS", "candidates", "fast_zones", "key_levels", "merge", "trade_levels"]

MERGE_PTS = 10.0
MIN_HALF_WIDTH = 2.5
MIN_SCORE = 2.0
MAX_PER_SIDE = 3
MIN_SEP_PTS = 20.0  # two shown levels closer than this are one area to a trader: the weaker joins the stronger
RANGE_MULT = 1.0
MIN_RANGE_PTS = 60.0
RECENCY = 0.8
W_PREV = {"poc": 3.0, "high": 3.0, "low": 3.0, "vah": 2.0, "val": 2.0, "close": 2.0, "hvn": 1.5}
W_WEEK = {"poc": 3.0, "vah": 2.0, "val": 2.0, "hvn": 1.5}
W_TODAY = {"high": 2.0, "low": 2.0, "poc": 2.0, "vah": 1.5, "val": 1.5, "hvn": 1.0}
W_CAL = {"pwh": 3.0, "pwl": 3.0, "pmh": 3.0, "pml": 3.0, "week_open": 2.0}
W_LONG = {"pqh": 2.5, "pql": 2.5, "h6m": 2.5, "l6m": 2.5, "w52h": 3.0, "w52l": 3.0}
LONG_LABEL = {"pqh": "prev-quarter high", "pql": "prev-quarter low", "h6m": "6-month high", "l6m": "6-month low",
              "w52h": "52-week high", "w52l": "52-week low"}  # fmt: skip
W_IB = 2.5
W_POOL = 2.5
W_AVWAP = 2.0
W_OB = 1.0
W_WALL = 2.5
LABEL = {"poc": "POC", "high": "high", "low": "low", "vah": "VAH", "val": "VAL", "close": "close", "hvn": "HVN"}
CAL_LABEL = {"pwh": "prev-week high", "pwl": "prev-week low", "pmh": "prev-month high", "pml": "prev-month low",
             "week_open": "week open"}  # fmt: skip
MAX_FAST_PER_SIDE = 2


def _f(x: Any) -> float | None:
    try:
        v = None if x is None else float(x)
    except (TypeError, ValueError):
        return None
    return None if v is None or math.isnan(v) else v


def _sessions_ago(last_touch: Any, today: dt.date | None, dates: Sequence[dt.date]) -> int:
    try:
        d = dt.datetime.fromisoformat(str(last_touch)).date()
    except ValueError:
        return 0
    if today is None or d >= today:
        return 0
    return 1 + sum(1 for x in dates if d < x < today)


def _buckets(rows: Any) -> list[tuple[float, float]]:
    out = []
    for r in rows or []:
        if isinstance(r, Mapping):
            v = sum(float(r.get(k) or 0) for k in ("buy", "sell", "uncl", "vol"))
            out.append((float(r["price"]), v))
        else:
            out.append((float(r[0]), float(r[1])))
    return out


def candidates(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every vote: {price, low, high, weight, source}."""
    from engine.ind import anchors as an  # noqa: PLC0415

    out: list[dict[str, Any]] = []

    def add(p: float | None, w: float, src: str, lo: float | None = None, hi: float | None = None) -> None:
        if p is not None and w > 0:
            out.append({"price": p, "low": p if lo is None else lo, "high": p if hi is None else hi,
                        "weight": round(w, 3), "source": src})  # fmt: skip

    ctx = body.get("level_context") or {}
    prev = list(body.get("previous") or [])
    bars = list(body.get("bars") or [])
    session = body.get("session") or {}
    try:
        today = dt.date.fromisoformat(str(session.get("date")))
    except ValueError:
        today = None
    # previous day: its profile levels (archived indicators) and its OHLC
    if prev:
        for k in ("poc", "vah", "val", "high", "low", "close"):
            add(_f(prev[0].get(k)), W_PREV[k], f"prev-day {LABEL[k]}")
    pst = an.profile_stats(_buckets(body.get("profile_prev")))
    for h in pst.get("hvn", []):
        add(h, W_PREV["hvn"], "prev-day HVN")
    # weekly composite profile
    wst = an.profile_stats(_buckets(ctx.get("week_profile")))
    for k in ("poc", "vah", "val"):
        add(_f(wst.get(k)), W_WEEK[k], f"week {LABEL[k]}")
    for h in wst.get("hvn", []):
        add(h, W_WEEK["hvn"], "week HVN")
    # calendar anchors
    if today is not None and ctx.get("daily"):
        cal = an.calendar_anchors(ctx["daily"], today, float(bars[0]["o"]) if bars else None)
        for k, w in W_CAL.items():
            add(_f(cal.get(k)), w, CAL_LABEL[k])
    # multi-month extremes (index daily history, Prime): traded on futures at the live basis (fut − spot)
    basis = _f(((body.get("options") or {}).get("desk") or {}).get("basis"))
    if today is not None and basis is not None and ctx.get("index_daily"):
        for k, v in an.multi_month_anchors(ctx["index_daily"], today).items():
            add(v + basis, W_LONG[k], LONG_LABEL[k])
    # today
    ind = body.get("indicators") or {}
    hi_t = max(float(b["h"]) for b in bars) if bars else None
    lo_t = min(float(b["l"]) for b in bars) if bars else None
    add(hi_t, W_TODAY["high"], "today high")
    add(lo_t, W_TODAY["low"], "today low")
    for k in ("poc", "vah", "val"):
        add(_f(ind.get(k)), W_TODAY[k], f"today {LABEL[k]}")
    tst = an.profile_stats(_buckets(body.get("profile")))
    for h in tst.get("hvn", []):
        add(h, W_TODAY["hvn"], "today HVN")
    ib = an.initial_balance(bars)
    if ib is not None:
        add(ib[0], W_IB, "IB high")
        add(ib[1], W_IB, "IB low")
    # liquidity pools: untouched daily swing extremes
    for lp in an.liquidity_pools(ctx.get("daily") or [], hi_t, lo_t):
        add(float(lp["price"]), W_POOL, f"untouched {lp['kind'].lower()} {lp['date'][5:]}")
    # anchored VWAPs
    for name, v in an.avwaps(ctx.get("avwap_base") or {}, bars, ctx.get("events_today") or {}).items():
        add(v, W_AVWAP, name)
    # respected intraday swing zones
    dates = sorted({dt.date.fromisoformat(str(r["session_date"])[:10]) for r in prev if r.get("session_date")})
    for z in body.get("sr") or []:
        t = int(z.get("touches") or 0)
        w = min(3.0, 1.0 + 0.5 * max(0, t - 2)) * RECENCY ** _sessions_ago(z.get("last_touch"), today, dates)
        add(_f(z.get("price")), w, f"swing S/R ×{t}", _f(z.get("low")), _f(z.get("high")))
    # order blocks on 5-minute bars (history + today)
    hist = [b for b in body.get("history") or [] if b.get("o") is not None]
    for ob in an.order_blocks(an.five_min([*hist, *bars])):
        mid = (ob["low"] + ob["high"]) / 2
        add(mid, W_OB, f"{ob['kind'].lower()} order block", ob["low"], ob["high"])
    out.extend(_walls(body))
    return out


def fast_zones(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Low-volume nodes (previous day, week composite, today) near price: ≤ 2 a side, nearest first."""
    from engine.ind import anchors as an  # noqa: PLC0415

    bars = list(body.get("bars") or [])
    if not bars:
        return []
    last = float(bars[-1]["c"])
    reach = _day_range(body)
    zs: list[tuple[float, float, str]] = []
    for src, rows in (("prev-day", body.get("profile_prev")), ("week", (body.get("level_context") or {}).get(
            "week_profile")), ("today", body.get("profile"))):  # fmt: skip
        for lo, hi in an.profile_stats(_buckets(rows)).get("lvn", []):
            zs.append((lo, hi, src))
    zs.sort()
    merged: list[dict[str, Any]] = []
    for lo, hi, src in zs:
        if merged and lo <= merged[-1]["high"]:
            merged[-1]["high"] = max(merged[-1]["high"], hi)
            merged[-1]["sources"].append(src)
        else:
            merged.append({"low": lo, "high": hi, "sources": [src]})
    near = [z for z in merged if abs((z["low"] + z["high"]) / 2 - last) <= reach]
    above = sorted((z for z in near if z["low"] > last), key=lambda z: z["low"])[:MAX_FAST_PER_SIDE]
    below = sorted((z for z in near if z["high"] < last), key=lambda z: -z["high"])[:MAX_FAST_PER_SIDE]
    return sorted(above + below, key=lambda z: z["low"])


def _walls(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    opts = body.get("options") or {}
    basis = _f((opts.get("desk") or {}).get("basis"))
    rows = [r for r in opts.get("rows") or [] if _f(r.get("oi")) and _f(r.get("strike"))]
    bars = list(body.get("bars") or [])
    if basis is None or not rows or not bars:
        return []
    expiries = sorted({str(r.get("expiry")) for r in rows if r.get("expiry")})
    if expiries:
        rows = [r for r in rows if str(r.get("expiry")) == expiries[0]]
    spot = float(bars[-1]["c"]) - basis
    out = []
    ce = [r for r in rows if r.get("type") == "CE" and float(r["strike"]) > spot]
    pe = [r for r in rows if r.get("type") == "PE" and float(r["strike"]) < spot]
    if ce:
        k = float(max(ce, key=lambda r: float(r["oi"]))["strike"])
        out.append({"price": k + basis, "low": k + basis, "high": k + basis, "weight": W_WALL,
                    "source": f"call OI wall {k:.0f}"})  # fmt: skip
    if pe:
        k = float(max(pe, key=lambda r: float(r["oi"]))["strike"])
        out.append({"price": k + basis, "low": k + basis, "high": k + basis, "weight": W_WALL,
                    "source": f"put OI wall {k:.0f}"})  # fmt: skip
    return out


def merge(cands: Sequence[Mapping[str, Any]], merge_pts: float = MERGE_PTS) -> list[dict[str, Any]]:
    levels: list[dict[str, Any]] = []
    group: list[Mapping[str, Any]] = []

    def close() -> None:
        if not group:
            return
        w = sum(float(c["weight"]) for c in group)
        p = sum(float(c["price"]) * float(c["weight"]) for c in group) / w
        lo = min(min(float(c["low"]), float(c["price"])) for c in group)
        hi = max(max(float(c["high"]), float(c["price"])) for c in group)
        lo, hi = min(lo, p - MIN_HALF_WIDTH), max(hi, p + MIN_HALF_WIDTH)
        srcs = sorted(group, key=lambda c: -float(c["weight"]))
        levels.append({"price": round(p, 2), "low": round(lo, 2), "high": round(hi, 2), "score": round(w, 2),
                       "sources": [str(c["source"]) for c in srcs]})  # fmt: skip

    for c in sorted(cands, key=lambda c: float(c["price"])):
        if group and float(c["price"]) - float(group[0]["price"]) > merge_pts:
            close()
            group = []
        group.append(c)
    close()
    return levels


def _day_range(body: Mapping[str, Any]) -> float:
    rs = [float(r["high"]) - float(r["low"]) for r in (body.get("previous") or [])[:5]
          if _f(r.get("high")) is not None and _f(r.get("low")) is not None]  # fmt: skip
    return max(MIN_RANGE_PTS, RANGE_MULT * (sum(rs) / len(rs))) if rs else 2 * MIN_RANGE_PTS


def trade_levels(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every scored level near price (score ≥ ``MIN_SCORE``, within the day's range) with its role: what the
    trade plans test location against — the chart draws only the strongest ``MAX_PER_SIDE`` a side."""
    bars = list(body.get("bars") or [])
    if not bars:
        return []
    last = float(bars[-1]["c"])
    reach = _day_range(body)
    near = [lv for lv in merge(candidates(body)) if abs(lv["price"] - last) <= reach and lv["score"] >= MIN_SCORE]
    return [{**lv, "role": "SUPPORT" if lv["price"] < last else "RESISTANCE"} for lv in near]


def key_levels(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The few levels worth drawing: ≤ MAX_PER_SIDE supports below and resistances above the last price."""
    bars = list(body.get("bars") or [])
    if not bars:
        return []
    last = float(bars[-1]["c"])
    reach = _day_range(body)
    near = [lv for lv in merge(candidates(body)) if abs(lv["price"] - last) <= reach and lv["score"] >= MIN_SCORE]
    out: list[dict[str, Any]] = []
    for role, side in (("SUPPORT", [lv for lv in near if lv["price"] < last]),
                       ("RESISTANCE", [lv for lv in near if lv["price"] >= last])):  # fmt: skip
        chosen: list[dict[str, Any]] = []
        for lv in sorted(side, key=lambda lv: -lv["score"]):
            host = next((c for c in chosen if abs(c["price"] - lv["price"]) < MIN_SEP_PTS), None)
            if host is not None:
                # the drawn band stays the stronger level's own; the whole area is reported alongside
                host.update(area_low=min(host["area_low"], lv["low"]), area_high=max(host["area_high"], lv["high"]),
                            score=round(host["score"] + lv["score"], 2),
                            sources=host["sources"] + lv["sources"])  # fmt: skip
            elif len(chosen) < MAX_PER_SIDE:
                chosen.append({**lv, "area_low": lv["low"], "area_high": lv["high"]})
        for rank, lv in enumerate(sorted(chosen, key=lambda lv: -lv["score"]), 1):
            out.append({**lv, "role": role, "rank": rank})
    return sorted(out, key=lambda lv: lv["price"])
