"""Confluence support & resistance zones (owner brief 2026-12-12, "Support & Resistance calculation module"):
three supports and three resistances, not hundreds of lines.

Structure first, confirmation second (the brief: "calculate structural levels separately from live
confirmation"):

1. Candidates (engine/ind/key_levels.py ``candidates``, every vote with its source) are grouped into families:
   price action — previous-day high / low / close, previous week / month / quarter, 6-month and 52-week
   extremes, IB high / low, untouched swing extremes, today's high / low, respected swing S/R, order blocks;
   volume profile — previous-day / week / today VAH, VAL, HVN and anchored VWAPs; the POC counts at half
   weight (a high-volume ACCEPTANCE area, not automatically support or resistance); low-volume nodes are not
   zones (price moves through them; they stay ``fast_zones``); options — call / put OI walls (positioning, not
   guaranteed reversals); pivots — classic floor pivots of the previous day (P, S1, S2, R1, R2).
2. Clustered within a volatility-adjusted distance (``CLUSTER_FRAC`` × the mean daily range of the last 5
   sessions, clamped to ``CLUSTER_MIN`` … ``CLUSTER_MAX`` points); a cluster's price is the weight-averaged
   price of its votes and never moves with order flow.
3. Score = Σ family weight × family strength (each strength 0..1, saturating at ``CAP``):
   price action 25 %, volume profile 25 %, live order flow 30 %, options 15 %, pivots 5 % — the brief's initial
   research weights, NOT proven optimal; refit from measured reactions out of sample after the PAPER month.
4. Live order flow (30 %) only CONFIRMS a structural zone: absorption events at the zone (the orderbook desk's
   ABSORBED_AT — executed volume held at a price, so cancellations alone never count), iceberg / replenishing
   rows with executed volume, a failed break (fakeout: pierced and closed back), exhaustion (heavy volume, small
   range at the zone). Two closes through a zone mark it BROKEN and drop its order-flow strength to zero.
5. Role by the last price (below = SUPPORT, above = RESISTANCE), within one mean daily range; the 3 strongest a
   side; Strong ≥ ``STRONG`` / Medium ≥ ``MEDIUM`` / Weak.
"""

from __future__ import annotations

import datetime as dt
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

from engine.ind.key_levels import _day_range, candidates

__all__ = ["CAP", "FAMILY_WEIGHTS", "classify", "pivots", "sr_zones"]

FAMILY_WEIGHTS = {"price_action": 0.25, "volume_profile": 0.25, "orderflow": 0.30, "options": 0.15, "pivots": 0.05}
CAP = {"price_action": 6.0, "volume_profile": 5.0, "options": 2.5, "pivots": 1.0}
POC_FACTOR = 0.5
CLUSTER_FRAC = 0.06
CLUSTER_MIN = 8.0
CLUSTER_MAX = 25.0
STRONG = 0.55
MEDIUM = 0.35
PER_SIDE = 3
ABS_WINDOW_SEC = 1200.0
FAKEOUT_BARS = 30
W_PIVOT = {"P": 1.0, "R1": 0.8, "S1": 0.8, "R2": 0.6, "S2": 0.6}

PRICE_ACTION = (
    "prev-day high",
    "prev-day low",
    "prev-day close",
    "prev-week",
    "prev-month",
    "prev-quarter",
    "6-month",
    "52-week",
    "IB high",
    "IB low",
    "untouched",
    "today high",
    "today low",
    "swing S/R",
    "bullish order block",
    "bearish order block",
    "week open",
)
VOLUME = (
    "prev-day POC",
    "prev-day VAH",
    "prev-day VAL",
    "prev-day HVN",
    "week POC",
    "week VAH",
    "week VAL",
    "week HVN",
    "today POC",
    "today VAH",
    "today VAL",
    "today HVN",
    "AVWAP",
    "avwap",
    "VWAP",
)


def classify(source: str) -> str:
    s = str(source)
    if "OI wall" in s:
        return "options"
    if s.startswith("pivot "):
        return "pivots"
    if s.startswith(VOLUME) or "VWAP" in s:
        return "volume_profile"
    if s.startswith(PRICE_ACTION) or "order block" in s:
        return "price_action"
    return "price_action"


def pivots(prev: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Classic floor pivots of the previous session (supporting evidence only, 5 %)."""
    try:
        h, lo, c = float(prev["high"]), float(prev["low"]), float(prev["close"])  # type: ignore[index]
    except (TypeError, KeyError, ValueError):
        return []
    p = (h + lo + c) / 3
    vals = {"P": p, "R1": 2 * p - lo, "S1": 2 * p - h, "R2": p + (h - lo), "S2": p - (h - lo)}
    return [
        {"price": round(v, 2), "low": round(v, 2), "high": round(v, 2), "weight": W_PIVOT[k], "source": f"pivot {k}"}
        for k, v in vals.items()
    ]


def _cluster(cands: Sequence[Mapping[str, Any]], dist: float) -> list[list[Mapping[str, Any]]]:
    groups: list[list[Mapping[str, Any]]] = []
    for c in sorted(cands, key=lambda c: float(c["price"])):
        if groups and float(c["price"]) - float(groups[-1][0]["price"]) <= dist:
            groups[-1].append(c)
        else:
            groups.append([c])
    return groups


def _orderflow(  # noqa: PLR0917
    z: Mapping[str, Any],
    role: str,
    ob: Mapping[str, Any],
    bars: Sequence[Mapping[str, Any]],
    now_ns: int | None,
    atr: float,
) -> tuple[float, list[str], str]:
    """(strength 0..1, events, state) — live confirmation of one structural zone; never moves its price."""
    lo, hi = float(z["low"]), float(z["high"])
    tol = max(2.5, 0.25 * atr)
    want = "BID" if role == "SUPPORT" else "ASK"
    s = 0.0
    ev: list[str] = []
    n_abs = 0
    for a in ob.get("absorption") or []:
        try:
            p, ts = float(a.get("price")), int(a.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if (
            a.get("side") == want
            and lo - tol <= p <= hi + tol
            and (now_ns is None or now_ns - ts <= ABS_WINDOW_SEC * 1e9)
        ):
            n_abs += 1
    if n_abs:
        s += min(1.0, 0.6 * n_abs)
        ev.append(f"absorption ×{n_abs} ({'bids' if want == 'BID' else 'offers'} held on executed volume)")
    for r in ob.get("per_row") or []:
        try:
            p = float(r.get("price"))
        except (TypeError, ValueError):
            continue
        if (
            r.get("side") == want
            and lo - tol <= p <= hi + tol
            and float(r.get("executed") or 0) >= 5
            and float(r.get("iceberg_score") or 0) >= 0.5
        ):
            s += 0.4
            ev.append(f"replenishing {'bids' if want == 'BID' else 'offers'} at {p:g} (iceberg, executed)")
            break
    closed = [b for b in bars if not b.get("forming") and b.get("c") is not None][-FAKEOUT_BARS:]
    up = role == "SUPPORT"
    if len(closed) >= 2:
        last2 = closed[-2:]
        if all((float(b["c"]) < lo - tol) if up else (float(b["c"]) > hi + tol) for b in last2):
            return 0.0, [*ev, "two closes through the zone"], "BROKEN"
        for i, b in enumerate(closed[:-1]):
            pierced = float(b["l"]) < lo - max(tol, 0.2 * atr) if up else float(b["h"]) > hi + max(tol, 0.2 * atr)
            if pierced and any(
                lo - tol <= float(x["c"]) if up else float(x["c"]) <= hi + tol for x in closed[i : i + 4]
            ):
                s += 0.4
                ev.append(f"failed {'breakdown' if up else 'breakout'} at {str(b.get('t'))[11:16]} (fakeout)")
                break
        vols = [float(b.get("v") or 0) for b in closed]
        med = statistics.median(vols) if vols else 0.0
        for b in closed[-10:]:
            inside = float(b["l"]) <= hi + tol and float(b["h"]) >= lo - tol
            if (
                inside
                and med > 0
                and float(b.get("v") or 0) >= 1.5 * med
                and atr > 0
                and float(b["h"]) - float(b["l"]) < 0.5 * atr
            ):
                s += 0.3
                ev.append(f"exhaustion at {str(b.get('t'))[11:16]} (heavy volume, small range)")
                break
    state = "DEFENDED" if s >= 0.4 else "UNTESTED"
    last = float(closed[-1]["c"]) if closed else None
    if last is not None and lo - tol <= last <= hi + tol:
        state = "TESTING" if s < 0.4 else "DEFENDED"
    return min(1.0, s), ev, state


def sr_zones(
    body: Mapping[str, Any],
    ob: Mapping[str, Any] | None = None,
    now_ns: int | None = None,
    structural: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """{"zones": 3 supports + 3 resistances, "structural": every scored cluster (cache it per closed bar and
    pass it back as ``structural`` so order-flow updates never re-cluster)}."""
    bars = list(body.get("bars") or [])
    if not bars:
        return {"zones": [], "structural": []}
    last = float(bars[-1]["c"])
    ob = ob or {}
    atr = float(ob.get("atr_1m") or 0.0)
    if structural is None:
        rng = _day_range(body)
        dist = min(CLUSTER_MAX, max(CLUSTER_MIN, CLUSTER_FRAC * rng))
        cands = [dict(c) for c in candidates(body)]
        cands += pivots((body.get("previous") or [None])[0])
        clusters: list[dict[str, Any]] = []
        for g in _cluster(cands, dist):
            fam: dict[str, float] = {}
            for c in g:
                f = classify(str(c["source"]))
                w = float(c["weight"]) * (POC_FACTOR if "POC" in str(c["source"]) else 1.0)
                fam[f] = fam.get(f, 0.0) + w
            if not set(fam) - {"pivots"}:
                continue  # a pivot alone is not a zone (supporting evidence only)
            wsum = sum(float(c["weight"]) for c in g)
            price = sum(float(c["price"]) * float(c["weight"]) for c in g) / wsum
            lo = min(min(float(c["low"]), float(c["price"])) for c in g)
            hi = max(max(float(c["high"]), float(c["price"])) for c in g)
            lo, hi = min(lo, price - 2.5), max(hi, price + 2.5)
            lo, hi = max(lo, price - dist), min(hi, price + dist)  # a zone is never wider than the cluster distance
            strengths = {f: min(1.0, v / CAP[f]) for f, v in fam.items()}
            score = sum(FAMILY_WEIGHTS[f] * s for f, s in strengths.items())
            srcs = [str(c["source"]) for c in sorted(g, key=lambda c: -float(c["weight"]))]
            clusters.append(
                {
                    "price": round(price, 2),
                    "low": round(lo, 2),
                    "high": round(hi, 2),
                    "structural": round(score, 3),
                    "families": {k: round(v, 2) for k, v in strengths.items()},
                    "sources": srcs,
                }
            )
        structural = [c for c in clusters if abs(float(c["price"]) - last) <= rng]
    out: list[dict[str, Any]] = []
    for role in ("SUPPORT", "RESISTANCE"):
        side = [dict(c) for c in structural if (c["price"] < last) == (role == "SUPPORT")]
        for c in side:
            of, ev, state = _orderflow(c, role, ob, bars, now_ns, atr)
            c["confirmation"] = {"orderflow": round(of, 2), "events": ev, "state": state}
            c["score"] = round(float(c["structural"]) + FAMILY_WEIGHTS["orderflow"] * of, 3)
            c["role"] = role
        side.sort(key=lambda c: (-c["score"], abs(c["price"] - last)))
        for rank, c in enumerate(side[:PER_SIDE], 1):
            c["rank"] = rank
            c["label"] = f"{'S' if role == 'SUPPORT' else 'R'}{rank}"
            c["strength"] = "Strong" if c["score"] >= STRONG else "Medium" if c["score"] >= MEDIUM else "Weak"
            c["dist"] = round(c["price"] - last, 1)
            out.append(c)
    return {
        "zones": sorted(out, key=lambda c: c["price"]),
        "structural": list(structural),
        "computed": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
    }
