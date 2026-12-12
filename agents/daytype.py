"""Day-type routing and the 5-minute direction filter (owner 2026-12-12 15:22: "Build and Use day-type routing with a
5-minute direction filter, tested the same way before it trades"; "For analysis use all timeframes of available data
but use 5 mins bars to enter into trades/entry timings").

Why (research, docs/ORCHESTRATOR.md §17): the system's conflicts came from asking every strategy at once and letting a
vote or a veto settle it. Regime-first routing answers a different question first — WHAT KIND OF DAY IS THIS — and only
then lets the strategies that suit that day type speak; a reversal setup on a trend day is switched off, not outvoted.
The higher timeframe sets the direction, the lower one only times the entry (Elder's triple screen). Everything here is
a deterministic formula on CLOSED bars (no look-ahead), shared by the live plans and tools/router_backtest.py.

Timeframes: 1-minute bars are aggregated into 5-minute bars by clock bucket (09:15–09:19 … ); a 5-minute bar is
closed only when its last minute has closed. Daily context (ATR, the previous close, the previous session's last
5-minute closes for the EMA warm-up, the time-of-day volume baseline) comes from the archive (``context_from_db``).

Formulas
* Opening range (OR) = the first 5-minute bar, 09:15–09:20 (high, low, width W).
* Session efficiency ER₅ = |C − O_open| / Σ|ΔC| over today's closed 5-minute closes (Kaufman).
* VWAP side share = share of today's closed 5-minute closes above (below) the session VWAP as it stood at that bar
  (running VWAP from the 5-minute bars' typical price × volume).
* Direction filter (5-minute): +1 when close > VWAP and EMA9₅ > EMA21₅; −1 when close < VWAP and EMA9₅ < EMA21₅;
  else 0. EMAs run over the previous session's last 5-minute closes + today's (warm-up, no gap reset).
* Day type at each closed 5-minute bar:
  - TREND_UP: close > OR high, ER₅ ≥ 0.35, ≥ 70 % of closes above VWAP, at least 3 closed bars after the OR;
    TREND_DOWN mirrored.
  - RANGE: both OR sides traded through; or a 5-minute close beyond one side was followed by a close back inside;
    or after 10:15 ER₅ < 0.20.
  - EARLY before 10:15 otherwise, NEUTRAL after.
* Opening prior (Crabel's narrow-range logic): OR width / daily ATR(14) > 0.5 → WIDE_OPEN (the first five minutes
  already spent half a day's range: breakouts from it are exhaustion-prone, ORB not allowed).

Routing (``route``): which strategy families may trade in each day type.
* ORB (agents/orb.py): EARLY or TREND in its own direction; never RANGE / WIDE_OPEN; side = the 5-minute direction.
* TREND_DAY (agents/trend.py): only TREND in its own direction with the 5-minute direction agreeing.
* Level / reversal strategies (agents/plans.py): untested against the router — the router's verdict is attached and
  logged (``router_shadow``), nothing is blocked, until their history is measured.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["ROUTER_RULES", "bars5", "context_from_db", "day_type", "direction_5m", "ema", "route"]

ER_TREND = 0.35
ER_RANGE = 0.20
VWAP_SHARE = 0.70
MIN_BARS_AFTER_OR = 3
DECIDE_BY = dt.time(10, 15)
WIDE_OPEN_ATR = 0.5
EMA_FAST, EMA_SLOW = 9, 21
OPEN = dt.time(9, 15)

ROUTER_RULES = {
    "ORB": "EARLY or TREND in its direction; never RANGE or WIDE_OPEN; side = 5-minute direction",
    "TREND_DAY": "TREND in its direction and the 5-minute direction agreeing",
    "LEVEL": "shadow only: verdict logged, not enforced (untested)",
}


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _ts(t: Any) -> dt.datetime | None:
    if isinstance(t, dt.datetime):
        return t.replace(tzinfo=None) if t.tzinfo is None else (t.astimezone(dt.timezone(dt.timedelta(hours=5.5)))
                                                                 .replace(tzinfo=None))  # fmt: skip
    try:
        return _ts(dt.datetime.fromisoformat(str(t)))
    except ValueError:
        return None


def ema(xs: Sequence[float], n: int) -> float | None:
    if not xs:
        return None
    a = 2.0 / (n + 1)
    e = xs[0]
    for x in xs[1:]:
        e = a * x + (1 - a) * e
    return e


def bars5(bars: Sequence[Mapping[str, Any]], now: dt.datetime | None = None) -> list[dict[str, Any]]:
    """Closed 5-minute bars from 1-minute bars (forming 1-minute bars ignored). A bucket is closed when its 5th minute
    is closed, or a later minute exists, or ``now`` is past the bucket's end."""
    out: dict[dt.datetime, dict[str, Any]] = {}
    last_t: dt.datetime | None = None
    for b in bars:
        if b.get("forming"):
            continue
        t = _ts(b.get("t"))
        vals = [_f(b.get(k)) for k in ("o", "h", "l", "c")]
        if t is None or None in vals:
            continue
        o, h, lo, c = (float(x) for x in vals)  # type: ignore[arg-type]
        k = t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0)
        v = _f(b.get("v")) or 0.0
        d = _f(b.get("delta", b.get("d"))) or 0.0
        bvc = _f(b.get("bvc_buy"))
        x = out.get(k)
        if x is None:
            out[k] = {"t": k, "o": o, "h": h, "l": lo, "c": c, "v": v, "d": d, "n": 1,
                      "bvc_buy": bvc if bvc is not None else None}  # fmt: skip
        else:
            x["h"], x["l"], x["c"], x["v"], x["d"], x["n"] = max(x["h"], h), min(x["l"], lo), c, x["v"] + v, \
                x["d"] + d, x["n"] + 1  # fmt: skip
            if bvc is not None:
                x["bvc_buy"] = (x["bvc_buy"] or 0.0) + bvc
        last_t = t if last_t is None or t > last_t else last_t
    now = _ts(now) if now is not None else None
    res = []
    for k in sorted(out):
        end = k + dt.timedelta(minutes=5)
        closed = (last_t is not None and last_t >= end - dt.timedelta(minutes=1)) or (now is not None and now >= end)
        if closed:
            res.append(out[k])
    return res


def direction_5m(
    b5: Sequence[Mapping[str, Any]], vwap: float | None, prior_closes: Sequence[float] = ()
) -> dict[str, Any]:
    """+1 / 0 / −1 from the last closed 5-minute bar: side of VWAP and EMA9 vs EMA21 (warm-up from the previous
    session's closes)."""
    if not b5:
        return {"dir": 0, "why": "no closed 5-minute bar"}
    closes = [*prior_closes, *(float(b["c"]) for b in b5)]
    e9, e21 = ema(closes[-80:], EMA_FAST), ema(closes[-80:], EMA_SLOW)
    c = float(b5[-1]["c"])
    d = 0
    if vwap is not None and e9 is not None and e21 is not None:
        if c > vwap and e9 > e21:
            d = 1
        elif c < vwap and e9 < e21:
            d = -1
    return {"dir": d, "close": round(c, 2), "vwap": None if vwap is None else round(vwap, 2),
            "ema9": None if e9 is None else round(e9, 2), "ema21": None if e21 is None else round(e21, 2),
            "warmup_bars": len(prior_closes)}  # fmt: skip


def session_vwap(bars: Sequence[Mapping[str, Any]]) -> float | None:
    pv = vol = 0.0
    for b in bars:
        if b.get("forming"):
            continue
        h, lo, c, v = (_f(b.get(k)) for k in ("h", "l", "c", "v"))
        if h is None or lo is None or c is None or not v:
            continue
        pv += (h + lo + c) / 3 * v
        vol += v
    return pv / vol if vol else None


def day_type(b5: Sequence[Mapping[str, Any]], vwap: float | None, atr_d: float | None) -> dict[str, Any]:
    """The day type at the last closed 5-minute bar (module docstring)."""
    if not b5:
        return {"type": "NO_DATA"}
    orb = b5[0]
    if orb["t"].time() != OPEN:
        return {"type": "NO_OPENING_RANGE", "why": f"first closed 5-minute bar at {orb['t']:%H:%M}"}
    hi, lo = float(orb["h"]), float(orb["l"])
    w = hi - lo
    out: dict[str, Any] = {"or_high": round(hi, 2), "or_low": round(lo, 2), "or_width": round(w, 2)}
    out["or_width_atr"] = None if not atr_d else round(w / atr_d, 3)
    wide = atr_d is not None and atr_d > 0 and w / atr_d > WIDE_OPEN_ATR
    out["prior"] = "WIDE_OPEN" if wide else "NORMAL"
    after = list(b5[1:])
    c = [float(b["c"]) for b in b5]
    path = sum(abs(c[i] - c[i - 1]) for i in range(1, len(c))) + abs(c[0] - float(orb["o"]))
    er = abs(c[-1] - float(orb["o"])) / path if path > 0 else 0.0
    # the share of closes above the VWAP AS IT STOOD AT EACH BAR (running, from the 5-minute bars' typical price ×
    # volume); against today's final VWAP a steady trend would show only ~50 % (VWAP lags to the middle)
    pv = vv = 0.0
    hits = 0
    for b in b5:
        pv += (float(b["h"]) + float(b["l"]) + float(b["c"])) / 3 * float(b["v"])
        vv += float(b["v"])
        ref = pv / vv if vv else vwap
        hits += ref is not None and float(b["c"]) > ref
    above = hits / len(c) if (vv or vwap is not None) else None
    out.update(er5=round(er, 3), above_vwap=None if above is None else round(above, 2), bars=len(b5))
    now_t = b5[-1]["t"].time()
    up_through = any(float(b["h"]) > hi for b in after)
    dn_through = any(float(b["l"]) < lo for b in after)
    failed = False
    seen_up = seen_dn = False
    for b in after:
        cc = float(b["c"])
        if (seen_up and cc <= hi) or (seen_dn and cc >= lo):
            failed = True
        seen_up = seen_up or cc > hi
        seen_dn = seen_dn or cc < lo
    last = c[-1]
    typ = "EARLY" if now_t < DECIDE_BY else "NEUTRAL"
    if (up_through and dn_through) or failed or (now_t >= DECIDE_BY and er < ER_RANGE):
        typ = "RANGE"
        out["range_why"] = "both sides traded" if up_through and dn_through else "failed breakout" if failed else \
            f"ER₅ {er:.2f} < {ER_RANGE} after {DECIDE_BY:%H:%M}"  # fmt: skip
    elif len(after) >= MIN_BARS_AFTER_OR and above is not None and er >= ER_TREND:
        if last > hi and above >= VWAP_SHARE:
            typ = "TREND_UP"
        elif last < lo and (1 - above) >= VWAP_SHARE:
            typ = "TREND_DOWN"
    out["type"] = typ
    return out


def route(family: str, side: str, dtype: Mapping[str, Any], dir5: Mapping[str, Any]) -> tuple[bool, str]:
    """May a plan of this family and side trade in this day type? (allowed, reason)."""
    up = side == "CE"
    t = str(dtype.get("type"))
    d = int(dir5.get("dir") or 0)
    if family == "ORB":
        if dtype.get("prior") == "WIDE_OPEN":
            return False, f"WIDE_OPEN (opening range {dtype.get('or_width_atr')} × daily ATR)"
        if t == "RANGE":
            return False, f"RANGE day ({dtype.get('range_why')})"
        if t in ("TREND_UP", "TREND_DOWN") and (t == "TREND_UP") != up:
            return False, f"{t} against the {side} side"
        if t not in ("EARLY", "TREND_UP", "TREND_DOWN"):
            return False, f"day type {t}"
        if d != (1 if up else -1):
            return False, f"5-minute direction {d:+d} not {'up' if up else 'down'}"
        return True, f"{t}, 5-minute direction {d:+d}"
    if family == "TREND_DAY":
        if t != ("TREND_UP" if up else "TREND_DOWN"):
            return False, f"day type {t}, not a trend {'up' if up else 'down'}"
        if d != (1 if up else -1):
            return False, f"5-minute direction {d:+d} against"
        return True, f"{t}, 5-minute direction {d:+d}"
    # level / reversal strategies: the verdict a router would give (shadow)
    if t in ("TREND_UP", "TREND_DOWN") and (t == "TREND_UP") != up:
        return False, f"against a {t} day"
    if d and d != (1 if up else -1):
        return False, f"against the 5-minute direction {d:+d}"
    return True, t


def context_from_db(dsn: str | None, day: dt.date, n: int = 14) -> dict[str, Any]:
    """Daily context from galadriel.candles_1m (FUT): daily ATR(n) as the mean high–low range of the previous n
    sessions, the previous close, the previous session's last 40 five-minute closes (EMA warm-up) and the mean volume
    of each 5-minute clock slot over the previous n sessions (time-of-day relative volume). Empty when unavailable."""
    if not dsn:
        return {}
    try:
        import psycopg  # noqa: PLC0415

        with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as conn:
            rows = conn.execute(
                "SELECT session_date, ts, open, high, low, close, coalesce(volume, 0) FROM galadriel.candles_1m "
                "WHERE instrument = 'FUT' AND session_date < %s AND session_date >= %s::date - 40 "
                "ORDER BY session_date, ts",
                (day, day),
            ).fetchall()
    except Exception as e:
        return {"error": str(e)[:200]}
    by: dict[str, list[dict[str, Any]]] = {}
    for sd, ts, o, h, lo, c, v in rows:
        by.setdefault(sd.isoformat(), []).append({"t": ts, "o": float(o), "h": float(h), "l": float(lo),
                                                  "c": float(c), "v": float(v)})  # fmt: skip
    return context_from_days([by[k] for k in sorted(by) if len(by[k]) >= 300][-n:])


def context_from_days(days: Sequence[Sequence[Mapping[str, Any]]]) -> dict[str, Any]:
    """``context_from_db`` on in-memory sessions (oldest first) — the backtest uses this directly."""
    if not days:
        return {}
    atr = sum(max(float(b["h"]) for b in d) - min(float(b["l"]) for b in d) for d in days) / len(days)
    slots: dict[str, list[float]] = {}
    for d in days:
        for b in bars5(d):
            slots.setdefault(b["t"].strftime("%H:%M"), []).append(float(b["v"]))
    last5 = bars5(days[-1])
    sig = _sigma_1m(days[-1])
    return {"atr_d": round(atr, 2), "prev_close": float(days[-1][-1]["c"]), "sessions": len(days),
            "prior_closes": [round(float(b["c"]), 2) for b in last5[-40:]],
            "slot_vol": {k: sum(v) / len(v) for k, v in slots.items()}, "sigma_1m": sig}  # fmt: skip


def _sigma_1m(bars: Sequence[Mapping[str, Any]]) -> float | None:
    c = [float(b["c"]) for b in bars]
    dc = [c[i] - c[i - 1] for i in range(1, len(c))]
    if len(dc) < 30:
        return None
    m = sum(dc) / len(dc)
    return math.sqrt(sum((x - m) ** 2 for x in dc) / (len(dc) - 1)) or None


def bvc_buy_share(o: float, c: float, sigma: float | None) -> float | None:
    """Bulk volume classification (Easley, López de Prado & O'Hara 2012): the buyer-initiated share of a bar's volume
    ≈ Φ(ΔP / σ_ΔP). Used where true aggressor delta is absent (history); live bars carry the exchange's delta."""
    if not sigma:
        return None
    return 0.5 * (1 + math.erf((c - o) / (sigma * math.sqrt(2))))
