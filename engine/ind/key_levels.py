"""Key support / resistance for the chart (owner 2026-12-06): one list instead of "zones" + "S/R".

The old chart drew two layers that answer the same question — where has the market shown it cares about a
price? — from different evidence: *zones* merged volume-profile levels, naked POCs, unfinished auctions and
magnets; *S/R* clustered swing pivots of 5-minute bars. Here every piece of evidence is a weighted vote at a
price, votes within ``MERGE_PTS`` are one level, and only the strongest levels near price are kept:

candidates (weight)
  * previous session (volume profile of the previous day only): POC 3, high 3, low 3, VAH 2, VAL 2
  * today: high 2, low 2 (once the session has a range), developing POC 2, VAH 1.5, VAL 1.5
  * swing S/R zone (5-minute pivots, ``ind.SR_*``): 1 + 0.5 · (touches − 2), at most 3, × 0.8^(sessions since
    its last touch)
  * option-OI walls (trade expiry, futures terms = strike + basis): call wall (most CE OI above price) 2.5,
    put wall (most PE OI below) 2.5

merge: candidates sorted by price; a candidate joins the current level while within ``MERGE_PTS`` of the
level's first price; the level's price is the weight-averaged price, its band the members' extent (at least
± ``MIN_HALF_WIDTH``), its score the sum of the weights — agreement between independent methods is what
makes a level important.

select: role by the last price (below = SUPPORT, above = RESISTANCE); only levels within ``RANGE_MULT`` ×
the mean daily range of the last 5 sessions (at least ``MIN_RANGE_PTS``); score ≥ ``MIN_SCORE``; strongest
first, a level within ``MIN_SEP_PTS`` of a stronger one joins it (band widened, score and sources added);
the ``MAX_PER_SIDE`` strongest per side. Display only: levels never generate, size or veto a trade. Every
constant is provisional (OPEN_VALUES).
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["MAX_PER_SIDE", "MERGE_PTS", "candidates", "key_levels", "merge"]

MERGE_PTS = 10.0
MIN_HALF_WIDTH = 2.5
MIN_SCORE = 2.0
MAX_PER_SIDE = 3
MIN_SEP_PTS = 20.0  # two shown levels closer than this are one area to a trader: the weaker joins the stronger
RANGE_MULT = 1.0
MIN_RANGE_PTS = 60.0
RECENCY = 0.8
W_PREV = {"poc": 3.0, "high": 3.0, "low": 3.0, "vah": 2.0, "val": 2.0}
W_TODAY = {"high": 2.0, "low": 2.0, "poc": 2.0, "vah": 1.5, "val": 1.5}
W_WALL = 2.5
LABEL = {"poc": "POC", "high": "high", "low": "low", "vah": "VAH", "val": "VAL"}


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


def candidates(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every vote: {price, low, high, weight, source}."""
    out: list[dict[str, Any]] = []

    def add(p: float | None, w: float, src: str, lo: float | None = None, hi: float | None = None) -> None:
        if p is not None and w > 0:
            out.append({"price": p, "low": p if lo is None else lo, "high": p if hi is None else hi,
                        "weight": round(w, 3), "source": src})  # fmt: skip

    prev = list(body.get("previous") or [])
    if prev:
        for k, w in W_PREV.items():
            add(_f(prev[0].get(k)), w, f"prev-day {LABEL[k]}")
    bars = list(body.get("bars") or [])
    ind = body.get("indicators") or {}
    if bars:
        add(max(float(b["h"]) for b in bars), W_TODAY["high"], "today high")
        add(min(float(b["l"]) for b in bars), W_TODAY["low"], "today low")
    for k in ("poc", "vah", "val"):
        add(_f(ind.get(k)), W_TODAY[k], f"today {LABEL[k]}")
    session = body.get("session") or {}
    try:
        today = dt.date.fromisoformat(str(session.get("date")))
    except ValueError:
        today = None
    dates = sorted({dt.date.fromisoformat(str(r["session_date"])[:10]) for r in prev if r.get("session_date")})
    for z in body.get("sr") or []:
        t = int(z.get("touches") or 0)
        w = min(3.0, 1.0 + 0.5 * max(0, t - 2)) * RECENCY ** _sessions_ago(z.get("last_touch"), today, dates)
        add(_f(z.get("price")), w, f"swing S/R ×{t}", _f(z.get("low")), _f(z.get("high")))
    out.extend(_walls(body))
    return out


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
