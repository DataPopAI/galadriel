"""Anchored level evidence for the key support / resistance (owner 2026-12-06, institutional method).

Levels are found by anchor and by state, not by counting back a fixed number of sessions:

* calendar anchors — previous day high / low / close (PDH, PDL, PDC); this week's open; previous calendar week's
  high / low (PWH, PWL); previous calendar month's high / low (PMH, PML);
* Initial Balance — high / low of the first ``IB_MIN`` minutes, once that hour is complete;
* liquidity pools — daily swing highs / lows (``SWING_N`` sessions each side) that no later session has traded
  through: a level stays until price takes it, however old (searched over ``POOL_MAX_SESSIONS``);
* volume profile — POC / VAH / VAL and high-volume nodes of the previous day, today and the weekly composite
  (sessions from the start of the previous calendar week to yesterday); low-volume nodes are "fast" gaps,
  reported separately (price moves through them, they are not support / resistance);
* anchored VWAP — from this week's open, from the highest high and lowest low of the last
  ``AVWAP_SWING_SESSIONS`` sessions, and from each scheduled event (opt.EVENT_CALENDAR) in that window;
* order blocks — on 5-minute bars, the last opposite-coloured candle before an impulsive candle (body ≥
  ``OB_BODY_ATR`` × ATR(14) and volume ≥ ``OB_VOL_MULT`` × the 20-bar mean); valid until a 5-minute close
  through its far side.

Pure functions over plain dicts; the database loader is ``gateway.eod.level_context``. Every constant is
provisional (OPEN_VALUES); weights live in ``engine.ind.key_levels``.
"""

from __future__ import annotations

import datetime as dt
import itertools
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "avwaps",
    "calendar_anchors",
    "five_min",
    "initial_balance",
    "liquidity_pools",
    "order_blocks",
    "profile_stats",
]

IB_MIN = 60
SWING_N = 2
POOL_MAX_SESSIONS = 60
AVWAP_SWING_SESSIONS = 20
OB_BODY_ATR = 1.5
OB_VOL_MULT = 1.5
OB_LOOKBACK_BARS = 5 * 75  # five sessions of 5-minute bars
HVN_PCTILE = 0.70
LVN_PCTILE = 0.30
VALUE_AREA = 0.70


def _d(x: Any) -> dt.date:
    return x if isinstance(x, dt.date) else dt.date.fromisoformat(str(x)[:10])


def calendar_anchors(daily: Sequence[Mapping[str, Any]], today: dt.date, today_open: float | None) -> dict[str, float]:
    """PDH / PDL / PDC, week open, PWH / PWL, PMH / PML from daily OHLC of sessions before ``today``."""
    days = sorted(daily, key=lambda r: _d(r["date"]))
    out: dict[str, float] = {}
    if days:
        p = days[-1]
        out.update(pdh=float(p["h"]), pdl=float(p["l"]), pdc=float(p["c"]))
    monday = today - dt.timedelta(days=today.weekday())
    this_week = [r for r in days if monday <= _d(r["date"]) < today]
    if this_week:
        out["week_open"] = float(this_week[0]["o"])
    elif today_open is not None:
        out["week_open"] = float(today_open)  # today is the week's first session
    prev_week = [r for r in days if monday - dt.timedelta(days=7) <= _d(r["date"]) < monday]
    if prev_week:
        out.update(pwh=max(float(r["h"]) for r in prev_week), pwl=min(float(r["l"]) for r in prev_week))
    first = today.replace(day=1)
    pm_first = (first - dt.timedelta(days=1)).replace(day=1)
    prev_month = [r for r in days if pm_first <= _d(r["date"]) < first]
    if prev_month:
        out.update(pmh=max(float(r["h"]) for r in prev_month), pml=min(float(r["l"]) for r in prev_month))
    return out


LONG_WINDOWS = {"h6m": 126, "w52": 252}  # sessions: six months, 52 weeks


def multi_month_anchors(index_daily: Sequence[Mapping[str, Any]], today: dt.date) -> dict[str, float]:
    """Multi-month extremes of the NIFTY 50 index (FYERS Prime deep daily history, owner 2026-12-07):
    previous calendar quarter high / low, 6-month (126 sessions) and 52-week (252 sessions) high / low,
    from sessions before ``today``. Index terms: the caller adds the live basis to trade them on futures."""
    days = sorted((r for r in index_daily if _d(r["date"]) < today), key=lambda r: _d(r["date"]))
    out: dict[str, float] = {}
    if not days:
        return out
    q0 = dt.date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
    pq0 = dt.date(q0.year - 1, 10, 1) if q0.month == 1 else dt.date(q0.year, q0.month - 3, 1)
    pq = [r for r in days if pq0 <= _d(r["date"]) < q0]
    if pq:
        out.update(pqh=max(float(r["h"]) for r in pq), pql=min(float(r["l"]) for r in pq))
    for key, n in LONG_WINDOWS.items():
        win = days[-n:]
        if len(win) >= n:  # a window shorter than its name is not that extreme
            hk, lk = ("h6m", "l6m") if key == "h6m" else ("w52h", "w52l")
            out.update({hk: max(float(r["h"]) for r in win), lk: min(float(r["l"]) for r in win)})
    return out


def initial_balance(bars: Sequence[Mapping[str, Any]], t_open: dt.time = dt.time(9, 15)) -> tuple[float, float] | None:
    """(IB high, IB low) once the first ``IB_MIN`` minutes are complete; None before."""
    if not bars:
        return None
    first = dt.datetime.fromisoformat(str(bars[0]["t"]))
    end = first.replace(hour=t_open.hour, minute=t_open.minute, second=0) + dt.timedelta(minutes=IB_MIN)
    ib = [b for b in bars if dt.datetime.fromisoformat(str(b["t"])) < end]
    if not ib or dt.datetime.fromisoformat(str(bars[-1]["t"])) < end:
        return None
    return max(float(b["h"]) for b in ib), min(float(b["l"]) for b in ib)


def liquidity_pools(
    daily: Sequence[Mapping[str, Any]], today_high: float | None, today_low: float | None
) -> list[dict[str, Any]]:
    """Daily swing extremes nobody has traded through since (today included): resting stops sit beyond them."""
    days = sorted(daily, key=lambda r: _d(r["date"]))[-POOL_MAX_SESSIONS:]
    out = []
    n = SWING_N
    for i in range(n, len(days) - n):
        win = days[i - n : i + n + 1]
        h, lo = float(days[i]["h"]), float(days[i]["l"])
        later = days[i + 1 :]
        if h >= max(float(r["h"]) for r in win):
            taken = any(float(r["h"]) > h for r in later) or (today_high is not None and today_high > h)
            if not taken:
                out.append({"price": h, "kind": "HIGH", "date": str(_d(days[i]["date"]))})
        if lo <= min(float(r["l"]) for r in win):
            taken = any(float(r["l"]) < lo for r in later) or (today_low is not None and today_low < lo)
            if not taken:
                out.append({"price": lo, "kind": "LOW", "date": str(_d(days[i]["date"]))})
    return out


def profile_stats(buckets: Sequence[tuple[float, float]], bucket: float = 5.0) -> dict[str, Any]:
    """POC, value area (70 %), high-volume nodes and low-volume nodes of a volume profile.
    ``buckets``: (price low, volume). Nodes from a 3-bucket smoothed profile: a local maximum at or above the
    ``HVN_PCTILE`` volume is an HVN; a local minimum at or below ``LVN_PCTILE`` between two HVNs is an LVN."""
    rows = sorted((float(p), float(v)) for p, v in buckets if float(v) > 0)
    if len(rows) < 3:
        return {}
    prices = [p for p, _ in rows]
    vols = [v for _, v in rows]
    total = sum(vols)
    i_poc = max(range(len(vols)), key=lambda i: vols[i])
    lo = hi = i_poc
    acc = vols[i_poc]
    while acc < VALUE_AREA * total and (lo > 0 or hi < len(vols) - 1):
        up = vols[hi + 1] if hi < len(vols) - 1 else -1.0
        dn = vols[lo - 1] if lo > 0 else -1.0
        if up >= dn:
            hi += 1
            acc += up
        else:
            lo -= 1
            acc += dn
    sm = [sum(vols[max(0, i - 1) : i + 2]) / len(vols[max(0, i - 1) : i + 2]) for i in range(len(vols))]
    srt = sorted(sm)
    hv_cut = srt[int(HVN_PCTILE * (len(srt) - 1))]
    lv_cut = srt[int(LVN_PCTILE * (len(srt) - 1))]
    hvn = [i for i in range(1, len(sm) - 1) if sm[i] >= sm[i - 1] and sm[i] >= sm[i + 1] and sm[i] >= hv_cut]
    lvn = []
    for a, b in itertools.pairwise(hvn):
        j = min(range(a + 1, b), key=lambda k: sm[k], default=None)
        if j is not None and sm[j] <= lv_cut:
            lvn.append(j)
    half = bucket / 2
    return {
        "poc": prices[i_poc] + half, "vah": prices[hi] + bucket, "val": prices[lo],
        "hvn": [prices[i] + half for i in hvn], "lvn": [(prices[j], prices[j] + bucket) for j in lvn],
    }  # fmt: skip


def avwaps(
    base: Mapping[str, Mapping[str, Any]], today_bars: Sequence[Mapping[str, Any]], events_today: Mapping[str, str]
) -> dict[str, float]:
    """Each anchored VWAP now: the sums up to yesterday's close (``base``: name → {ts, pv, v}) plus today's
    bars (typical price × volume); ``events_today``: name → ISO start of an event during today's session."""

    def tp_sum(bars: Sequence[Mapping[str, Any]]) -> tuple[float, float]:
        pv = sum((float(b["h"]) + float(b["l"]) + float(b["c"])) / 3 * float(b.get("v") or 0) for b in bars)
        return pv, sum(float(b.get("v") or 0) for b in bars)

    pv_t, v_t = tp_sum(today_bars)
    out: dict[str, float] = {}
    for name, s in base.items():
        pv, v = float(s.get("pv") or 0) + pv_t, float(s.get("v") or 0) + v_t
        if v > 0:
            out[name] = pv / v
    for name, ts in events_today.items():
        start = dt.datetime.fromisoformat(ts)
        pv, v = tp_sum([b for b in today_bars if dt.datetime.fromisoformat(str(b["t"])) >= start])
        if v > 0:
            out[name] = pv / v
    return out


def five_min(bars: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """1-minute bars → 5-minute bars aligned to the clock (by session day)."""
    out: list[dict[str, Any]] = []
    key = None
    for b in bars:
        t = dt.datetime.fromisoformat(str(b["t"]))
        k = (t.date(), t.hour * 60 + t.minute - (t.hour * 60 + t.minute) % 5)
        if k != key:
            key = k
            t5 = t.replace(minute=k[1] % 60, hour=k[1] // 60, second=0).isoformat()
            out.append({"t": t5, "o": float(b["o"]), "h": float(b["h"]), "l": float(b["l"]), "c": float(b["c"]),
                        "v": float(b.get("v") or 0)})  # fmt: skip
        else:
            p = out[-1]
            p.update(h=max(p["h"], float(b["h"])), l=min(p["l"], float(b["l"])), c=float(b["c"]),
                     v=p["v"] + float(b.get("v") or 0))  # fmt: skip
    return out


def order_blocks(bars5: Sequence[Mapping[str, Any]], atr_n: int = 14) -> list[dict[str, Any]]:
    """Order blocks still valid: the last opposite candle before an impulsive candle (big body on big volume).
    Bullish (demand, support): the last down candle before an up impulse; bearish (supply, resistance) the
    mirror. Invalid once a later 5-minute close goes through the block's far side."""
    b = list(bars5)[-OB_LOOKBACK_BARS:]
    if len(b) < atr_n + 2:
        return []
    trs = [max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"])) for p, x in itertools.pairwise(b)]
    out = []
    for i in range(atr_n + 1, len(b)):
        atr = sum(trs[i - 1 - atr_n : i - 1]) / atr_n
        vols = [x["v"] for x in b[max(0, i - 20) : i]]
        mean_v = sum(vols) / len(vols) if vols else 0.0
        body = b[i]["c"] - b[i]["o"]
        if atr <= 0 or abs(body) < OB_BODY_ATR * atr or b[i]["v"] < OB_VOL_MULT * mean_v:
            continue
        up = body > 0
        j = next((k for k in range(i - 1, max(-1, i - 4), -1) if (b[k]["c"] < b[k]["o"]) == up), None)
        if j is None:
            continue
        lo, hi = b[j]["l"], b[j]["h"]
        later = b[i + 1 :]
        broken = any(x["c"] < lo for x in later) if up else any(x["c"] > hi for x in later)
        if not broken:
            out.append({"low": lo, "high": hi, "kind": "DEMAND" if up else "SUPPLY", "t": b[j]["t"]})
    return out
