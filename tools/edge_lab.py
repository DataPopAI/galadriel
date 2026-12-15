"""Edge lab: the option-cost-aware history test of every price-testable strategy (owner 2026-12-15 07:46: "build the
edge lab with above suggested features … Run the tests between 16:00 and 08:30 IST, at low priority, one strategy at
a time everyday").

Read-only research. It reads galadriel.candles_1m (FUT, 1-minute, from 2018-11-27), galadriel.iv_history_atm and
India VIX daily closes, and writes ONLY its own results table galadriel.edge_lab_runs. It never touches a trading table,
the live view, the paper book or any order path. It refuses to start 09:00–15:45 IST on a weekday unless --force.

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        nice -n 19 .venv/bin/python -m tools.edge_lab nightly'          # every strategy, one at a time, until 08:30
    ... -m tools.edge_lab run day_extreme_breakout                       # one strategy, JSON to stdout, no DB write

METHOD (declared 2026-12-15 before any run; the rules are the registry's / the live code's — nothing is tuned here):
* Signals on CLOSED bars (5-minute for the ORB family, 1-minute for the registry triggers), entry at the NEXT bar's
  open; exits on 1-minute bars in time order: index stop, index target, then the 15:15 hard flat (a bar that touches
  both stop and target counts as the stop). A gap through the stop fills at the bar's open.
* Every futures signal becomes the option the system would buy: the strike nearest the futures price (50-point
  grid), the trade expiry the IV history used that day (nearest with ≥ 1 day to expiry), Black-76 on the futures price
  with the PREVIOUS session's ATM IV held constant through the trade (no look-ahead; no IV expansion credited), time to
  expiry in minutes to 15:30 on the expiry date. Exit premium repriced the same way at the exit minute (theta included).
* Costs per lot (65 units): the Options cost schedule (brokerage, STT on the sale, exchange, clearing, SEBI, IPFT, GST,
  stamp duty) + SPREAD_RT_PTS premium points for the bid-ask spread and slippage over the round trip.
* Periods (strategy_rating.PERIODS): DESIGN 2019–2022, CONFIRM 2023–2024, FINAL 2025–today, every one reported; the
  rules were fixed before the test, so all three are out of sample for the rule itself.
* Luck adjustment: deflated Sharpe ratio with N_TRIALS hypotheses (the registry's trial count + the new candidates).
  Robustness: each provisional numeric parameter at 0.8× and 1.2× — stability = share of those variants still net
  positive; PBO (CSCV, agents/perf.pbo) over the variants' daily P&L.
Approximations stated on every result: bar delta and CVD slope from bulk volume classification (history has no true
aggressor side); IV flat through a trade (breakouts often lift IV, expiry-day IV collapses); one IV per day.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import functools
import json
import math
import os
import sys
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from agents.strategy_rating import LAB_STRATEGIES, PERIODS

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
LOT = 65
STRIKE_STEP = 50.0
SPREAD_RT_PTS = 1.0  # premium points lost to the spread + slippage over one round trip (entry ask, exit bid)
STOP_BUFFER_PTS = 5.0  # agents/plans.py: beyond the level the thesis is wrong
FLAT = dt.time(15, 15)
START = "2019-01-01"
MIN_IV_POINTS = 5.0
N_TRIALS_EXTRA = 5  # the new candidates on top of the registry's own trial count
DEADLINE = dt.time(8, 30)
VARIANT_MULTS = (0.8, 1.2)
BAR_MIN_N = 20  # session percentiles need this many earlier bars (else no signal)


# -- data -------
def _dsn() -> str:
    return os.environ["ENGINE_DSN"]


def load_iv(dsn: str) -> dict[dt.date, dict[str, Any]]:
    import psycopg  # noqa: PLC0415

    from engine.opt.vol_history import pct_points  # noqa: PLC0415

    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT trade_date, expiry, atm_iv FROM galadriel.iv_history_atm ORDER BY trade_date"
        ).fetchall()
    return {r[0]: {"expiry": r[1], "iv": pct_points(float(r[2]))} for r in rows if r[2] is not None}


def load_vix(dsn: str) -> dict[dt.date, float]:
    import psycopg  # noqa: PLC0415

    with psycopg.connect(dsn) as conn:
        rows = conn.execute("SELECT trade_date, close FROM galadriel.candles_daily WHERE instrument = 'VIX' "
                            "ORDER BY trade_date").fetchall()  # fmt: skip
    return {r[0]: float(r[1]) for r in rows if r[1] is not None}


def sessions(dsn: str, d0: str, d1: str) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    from tools.router_backtest import sessions as rb_sessions  # noqa: PLC0415

    return rb_sessions(dsn, d0, d1)


# -- option pricing and costs -------
_COSTS: Any = None


def costs() -> Any:
    global _COSTS  # noqa: PLW0603
    if _COSTS is None:
        from engine.opt.economics import CostSchedule  # noqa: PLC0415
        from shared.config import startup  # noqa: PLC0415

        o = startup().opt
        _COSTS = CostSchedule(*(float(getattr(o, k)) for k in (
            "COST_BROKERAGE_PER_ORDER", "COST_STT_SELL_FRAC", "COST_EXCH_TXN_FRAC", "COST_CLEARING_FRAC",
            "COST_SEBI_FRAC", "COST_IPFT_FRAC", "COST_GST_FRAC", "COST_STAMP_BUY_FRAC")))  # fmt: skip
    return _COSTS


def t_years(t: dt.datetime, expiry: dt.date) -> float:
    end = dt.datetime.combine(expiry, dt.time(15, 30))
    return max((end - t).total_seconds() / 60.0, 1.0) / 525600.0


def premium(  # noqa: PLR0917
    kind: str, f: float, k: float, t: dt.datetime, expiry: dt.date, iv_pts: float
) -> float | None:
    from engine.core.black76 import black76_price  # noqa: PLC0415

    return black76_price(kind, f, k, t_years(t, expiry), iv_pts / 100.0, 0.0)  # type: ignore[arg-type]


def option_trade(tr: Mapping[str, Any], expiry: dt.date, iv_pts: float) -> dict[str, Any] | None:
    """Price one futures trade as the option(s) it buys; net ₹ per lot after every cost."""
    from engine.opt.economics import round_trip_cost  # noqa: PLC0415

    f0, f1 = float(tr["f0"]), float(tr["f1"])
    k = round(f0 / STRIKE_STEP) * STRIKE_STEP
    kinds = ("CE", "PE") if tr["side"] == "BOTH" else (tr["side"],)
    p0 = p1 = 0.0
    for kind in kinds:
        a = premium(kind, f0, k, tr["t0"], expiry, iv_pts)
        b = premium(kind, f1, k, tr["t1"], expiry, iv_pts)
        if a is None or b is None:
            return None
        p0, p1 = p0 + a, p1 + b
    if p0 <= 0.5:
        return None
    gross = (p1 - p0 - SPREAD_RT_PTS * len(kinds)) * LOT
    fees = sum(round_trip_cost(p0 / len(kinds), max(p1, 0.0) / len(kinds), LOT, 0.0, costs()) for _ in kinds)
    net = gross - fees
    return {
        "day": tr["t0"].date().isoformat(), "t0": tr["t0"].strftime("%Y-%m-%d %H:%M"), "t1": tr["t1"].strftime("%H:%M"),
        "side": tr["side"], "strike": k, "expiry": expiry.isoformat(), "iv": round(iv_pts, 2),
        "f0": round(f0, 1), "f1": round(f1, 1), "pts": round((f1 - f0) * (1 if tr["side"] != "PE" else -1), 1),
        "p0": round(p0, 2), "p1": round(p1, 2), "fees": round(fees, 2), "pnl": round(net, 2), "exit": tr["exit"],
        "held_min": round((tr["t1"] - tr["t0"]).total_seconds() / 60, 1), **(tr.get("tags") or {}),
    }  # fmt: skip


# -- the common exit engine -------
def follow(  # noqa: PLR0917
    bars: Sequence[Mapping[str, Any]], i: int, side: str, stop: float | None, target: float | None,
           flat: dt.time = FLAT) -> tuple[int, float, str]:  # fmt: skip
    """From entry at bars[i] open: (exit index, exit futures price, reason)."""
    up = 1.0 if side == "CE" else -1.0
    for j in range(i, len(bars)):
        b = bars[j]
        if b["t"].time() >= flat:
            return j, float(b["o"]), "HARD_FLAT"
        if side in ("CE", "PE") and stop is not None:
            lo_side = b["l"] if up > 0 else b["h"]
            if (lo_side - stop) * up <= 0:
                px = min(stop, b["o"]) if up > 0 else max(stop, b["o"])
                return j, float(px), "STOP"
        if side in ("CE", "PE") and target is not None:
            hi_side = b["h"] if up > 0 else b["l"]
            if (hi_side - target) * up >= 0:
                return j, float(max(target, b["o"]) if up > 0 else min(target, b["o"])), "TARGET"
    return len(bars) - 1, float(bars[-1]["c"]), "SESSION_END"


def _trade(  # noqa: PLR0917
    bars: Sequence[Mapping[str, Any]], i: int, side: str, stop: float | None, target: float | None,
           flat: dt.time = FLAT, **tags: Any) -> tuple[dict[str, Any], int]:  # fmt: skip
    j, px, why = follow(bars, i, side, stop, target, flat)
    return {"t0": bars[i]["t"], "t1": bars[j]["t"], "f0": float(bars[i]["o"]), "f1": px, "side": side, "exit": why,
            "tags": tags}, j  # fmt: skip


def _two_r(entry: float, stop: float, side: str, min_pts: float) -> float:
    up = 1.0 if side == "CE" else -1.0
    return entry + up * max(min_pts, 2.0 * abs(entry - stop))


# -- per-session features for the registry triggers --------
def _rank(x: float, xs: Sequence[float]) -> float | None:
    if len(xs) < BAR_MIN_N:
        return None
    return 100.0 * sum(1 for v in xs if v < x) / len(xs)


def _ols(ys: Sequence[float]) -> float | None:
    n = len(ys)
    if n < 2:
        return None
    mx = (n - 1) / 2
    my = sum(ys) / n
    den = sum((i - mx) ** 2 for i in range(n))
    return sum((i - mx) * (y - my) for i, y in enumerate(ys)) / den if den else None


def features(bars: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any]) -> Iterator[tuple[int, dict[str, Any]]]:
    """(bar index, registry inputs) on every closed 1-minute bar — the fields the price triggers read."""
    from agents.daytype import bvc_buy_share  # noqa: PLC0415

    sig = ctx.get("sigma_1m")
    vols: list[float] = []
    slopes: list[float] = []
    cvd = 0.0
    cvds: deque[float] = deque(maxlen=3)
    hi = lo = None
    atr = None
    prev_c = None
    ib_h = ib_l = None
    t_open = bars[0]["t"]
    for i, b in enumerate(bars):
        o, h, low, c, v = float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]), float(b["v"])
        share = bvc_buy_share(o, c, sig)
        delta = 0.0 if share is None else (2 * share - 1) * v
        cvd += delta
        cvds.append(cvd)
        tr_ = h - low if prev_c is None else max(h - low, abs(h - prev_c), abs(low - prev_c))
        atr = tr_ if atr is None else (atr * 13 + tr_) / 14  # Wilder ATR(14)
        prev_c = c
        mins = (b["t"] - t_open).total_seconds() / 60 + 1
        if mins <= 60:
            ib_h = h if ib_h is None else max(ib_h, h)
            ib_l = low if ib_l is None else min(ib_l, low)
        slope = _ols(list(cvds))
        x = {
            "price": c, "bar_closed": True, "bar_open": o, "bar_high": h, "bar_low": low, "bar_close": c,
            "bar_delta": delta, "bar_volume": v, "bar_volume_pctile": _rank(v, vols), "atr": atr,
            "prior_session_high": hi, "prior_session_low": lo, "cvd_slope": slope,
            "cvd_slope_abs_pctile": None if slope is None else _rank(abs(slope), slopes),
            "ib_high": ib_h if mins >= 60 else None, "ib_low": ib_l if mins >= 60 else None,
            "minutes_since_open": mins,
        }  # fmt: skip
        yield i, x
        vols.append(v)
        if slope is not None:
            slopes.append(abs(slope))
        hi = h if hi is None else max(hi, h)
        lo = low if lo is None else min(lo, low)


# -- strategies -------
@dataclasses.dataclass
class Day:
    d: dt.date
    bars: list[dict[str, Any]]
    ctx: dict[str, Any]
    hist: list[list[dict[str, Any]]]  # earlier sessions (oldest first)
    expiry: dt.date | None
    is_expiry: bool
    iv_prev: float | None
    rv_hist: list[float]  # earlier sessions' Garman-Klass RV, vol points
    r1_hist: list[tuple[float, float]]  # earlier sessions' (r1, volume to 09:45)
    vrp_hist: list[float]
    vix_hist: list[float]
    iv_hist: list[float]
    vix_prev: float | None


Signals = Callable[[Day, Mapping[str, float]], list[dict[str, Any]]]


@functools.lru_cache(maxsize=1)
def _registry() -> Any:
    from engine.strat.registry import load_registry  # noqa: PLC0415
    from shared.config import startup  # noqa: PLC0415

    cfg = startup()
    return load_registry(float(cfg.exe.MIN_TIME_STOP_MIN), float(cfg.exe.MIN_TARGET_PTS))


def _entry(sid: str, over: Mapping[str, float]) -> Any:
    e = _registry().get(sid)
    if not over:
        return e
    params = {k: ({**v, "value": over[k]} if isinstance(v, Mapping) else over[k]) if k in over else v
              for k, v in e.params.items()}  # fmt: skip
    return dataclasses.replace(e, params=params)


def registry_trigger(sid: str, min_session_min: float, block_expiry: bool) -> Signals:
    from engine.strat.triggers import run_trigger  # noqa: PLC0415

    cache: dict[tuple[tuple[str, float], ...], Any] = {}

    def run(day: Day, over: Mapping[str, float]) -> list[dict[str, Any]]:
        if block_expiry and day.is_expiry:
            return []
        key = tuple(sorted(over.items()))
        if key not in cache:
            cache[key] = _entry(sid, over)
        e = cache[key]
        out: list[dict[str, Any]] = []
        busy = -1
        for i, x in features(day.bars, day.ctx):
            if i <= busy or i + 1 >= len(day.bars) or x["minutes_since_open"] < min_session_min:
                continue
            if day.bars[i]["t"].time() >= dt.time(15, 5):  # LAST_ENTRY_TIME
                break
            r = run_trigger(e, x)
            if not r.fired:
                continue
            side = str(r.direction)
            up = 1.0 if side == "CE" else -1.0
            lvl = r.level_price if r.level_price is not None else x["bar_low" if up > 0 else "bar_high"]
            stop = float(lvl) - up * STOP_BUFFER_PTS
            entry = float(day.bars[i + 1]["o"])
            if (entry - stop) * up <= 0:
                continue
            tgt = (
                float(r.target_price)
                if r.target_price is not None
                else _two_r(entry, stop, side, float(e.min_target_pts or 20.0))
            )
            tr, j = _trade(day.bars, i + 1, side, stop, tgt)
            out.append(tr)
            busy = j
        return out

    return run


def ib_extension() -> Signals:
    base = registry_trigger("vp_ib_extension", 60.0, True)

    def run(day: Day, over: Mapping[str, float]) -> list[dict[str, Any]]:
        return base(day, over)

    return run


def seas_intraday(day: Day, over: Mapping[str, float]) -> list[dict[str, Any]]:
    """Registry seas_intraday_momentum: |r1 / σ| ≥ R1_MIN_SIGMA and volume to 09:45 ≥ R1_VOL_PCTILE at 15:00."""
    from engine.strat.triggers import run_trigger  # noqa: PLC0415

    if day.is_expiry or len(day.r1_hist) < 60:
        return []
    r1, v945 = _r1(day)
    if r1 is None:
        return []
    hist = day.r1_hist[-60:]
    m = sum(x for x, _ in hist) / len(hist)
    sd = math.sqrt(sum((x - m) ** 2 for x, _ in hist) / (len(hist) - 1))
    vp = 100.0 * sum(1 for _, v in hist if v < v945) / len(hist)
    i = _at(day.bars, dt.time(15, 0))
    if i is None or i + 1 >= len(day.bars):
        return []
    e = _entry("seas_intraday_momentum", over)
    r = run_trigger(e, {"price": day.bars[i]["c"], "at_seas_entry_window": True, "r1_return": r1, "r1_sigma": sd,
                        "volume_0945_pctile": vp})  # fmt: skip
    if not r.fired:
        return []
    tr, _ = _trade(day.bars, i + 1, str(r.direction), None, None)
    return [tr]


def _at(bars: Sequence[Mapping[str, Any]], t: dt.time) -> int | None:
    return next((i for i, b in enumerate(bars) if b["t"].time() >= t), None)


def _r1(day: Day) -> tuple[float | None, float]:
    i = _at(day.bars, dt.time(9, 45))
    prev = day.ctx.get("prev_close")
    if i is None or not prev:
        return None, 0.0
    return float(day.bars[i]["o"]) / float(prev) - 1.0, sum(float(b["v"]) for b in day.bars[:i])


def last_half_hour(day: Day, over: Mapping[str, float]) -> list[dict[str, Any]]:
    """NEW (declared 2026-12-15): the first half-hour's sign (previous close → 09:45), entered 14:45, out 15:15."""
    r1, _ = _r1(day)
    mn = float(over.get("MIN_ABS_R1", 0.0))
    if r1 is None or r1 == 0 or abs(r1) < mn:
        return []
    i = _at(day.bars, dt.time(14, 45))
    if i is None:
        return []
    tr, _ = _trade(day.bars, i, "CE" if r1 > 0 else "PE", None, None)
    return [tr]


def _or15(day: Day) -> tuple[int, float, float] | None:
    i = _at(day.bars, dt.time(9, 30))
    if i is None or i < 10 or day.bars[0]["t"].time() != dt.time(9, 15):
        return None
    return i, max(float(b["h"]) for b in day.bars[:i]), min(float(b["l"]) for b in day.bars[:i])


def gap_continuation(day: Day, over: Mapping[str, float]) -> list[dict[str, Any]]:
    """NEW: |gap| ≥ GAP_MIN_ATR × daily ATR and the first 15 minutes close beyond the open in the gap's direction →
    enter at 09:30 with the gap; stop the other side of the 15-minute range; hold to 15:15."""
    o = _or15(day)
    prev, atr = day.ctx.get("prev_close"), day.ctx.get("atr_d")
    if o is None or not prev or not atr:
        return []
    i, h, lo = o
    gap = float(day.bars[0]["o"]) - float(prev)
    if abs(gap) < float(over.get("GAP_MIN_ATR", 0.5)) * float(atr):
        return []
    s = 1.0 if gap > 0 else -1.0
    if (float(day.bars[i - 1]["c"]) - float(day.bars[0]["o"])) * s <= 0:
        return []
    side = "CE" if s > 0 else "PE"
    tr, _ = _trade(day.bars, i, side, lo if s > 0 else h, None)
    return [tr]


def gap_fill(day: Day, over: Mapping[str, float]) -> list[dict[str, Any]]:
    """NEW: GAP_MIN_ATR ≤ |gap| ≤ GAP_MAX_ATR × daily ATR and the first 15 minutes move back toward the previous close
    → enter at 09:30 toward it; target the previous close; stop the 15-minute range's gap-side extreme + 5 pts."""
    o = _or15(day)
    prev, atr = day.ctx.get("prev_close"), day.ctx.get("atr_d")
    if o is None or not prev or not atr:
        return []
    i, h, lo = o
    gap = float(day.bars[0]["o"]) - float(prev)
    g = abs(gap) / float(atr)
    if not float(over.get("GAP_MIN_ATR", 0.25)) <= g <= float(over.get("GAP_MAX_ATR", 1.0)):
        return []
    s = 1.0 if gap > 0 else -1.0
    if (float(day.bars[i - 1]["c"]) - float(day.bars[0]["o"])) * s >= 0:
        return []
    side = "PE" if s > 0 else "CE"
    stop = h + STOP_BUFFER_PTS if s > 0 else lo - STOP_BUFFER_PTS
    entry = float(day.bars[i]["o"])
    if (float(prev) - entry) * (-s) <= 0:
        return []
    tr, _ = _trade(day.bars, i, side, stop, float(prev))
    return [tr]


def expiry_orb(day: Day, over: Mapping[str, float]) -> list[dict[str, Any]]:
    """NEW: on expiry days only, the plain 15-minute ORB (first 5-minute close beyond 09:15–09:30, 09:30–11:30), stop
    the other side of the range, hold to 15:15, on the next expiry's option (the fund never buys the expiring one)."""
    from agents.daytype import bars5  # noqa: PLC0415

    if not day.is_expiry:
        return []
    b5 = bars5(day.bars)
    if len(b5) < 6 or b5[0]["t"].time() != dt.time(9, 15):
        return []
    h = max(float(b["h"]) for b in b5[:3])
    lo = min(float(b["l"]) for b in b5[:3])
    buf = float(over.get("BREAK_PTS", 0.0))
    for k in range(3, len(b5)):
        if b5[k]["t"].time() >= dt.time(11, 30):
            return []
        c = float(b5[k]["c"])
        side = "CE" if c > h + buf else "PE" if c < lo - buf else None
        if side is None:
            continue
        end = b5[k]["t"] + dt.timedelta(minutes=5)
        i = next((n for n, b in enumerate(day.bars) if b["t"] >= end), None)
        if i is None:
            return []
        tr, _ = _trade(day.bars, i, side, lo if side == "CE" else h, None, next_expiry=True)
        return [tr]
    return []


def vol_timing_straddle(day: Day, over: Mapping[str, float]) -> list[dict[str, Any]]:
    """NEW: buy the ATM straddle at 09:30 when the last 5 sessions' realised vol (Garman–Klass) exceeds the previous
    session's ATM IV by ≥ RV_EDGE_PTS vol points; out at 15:15. Not on expiry day."""
    if day.is_expiry or day.iv_prev is None or len(day.rv_hist) < 5:
        return []
    rv5 = sum(day.rv_hist[-5:]) / 5
    if rv5 - day.iv_prev < float(over.get("RV_EDGE_PTS", 2.0)):
        return []
    i = _at(day.bars, dt.time(9, 30))
    if i is None:
        return []
    tr, _ = _trade(day.bars, i, "BOTH", None, None, rv5=round(rv5, 2))
    return [tr]


def orb(day: Day, over: Mapping[str, float]) -> list[dict[str, Any]]:
    """The live ORB (agents/orb.py, variant F2 as tested), held to its stop or 15:15 (HOLD_TO_CLOSE)."""
    from tools.router_backtest import VARIANTS, orb_day  # noqa: PLC0415

    res = orb_day(day.bars, day.ctx, VARIANTS["F2_F1_direction"])
    out = []
    idx = {b["t"].strftime("%Y-%m-%d %H:%M"): n for n, b in enumerate(day.bars)}
    for r in res:
        i = idx.get(r["t"])
        if i is None:
            continue
        up = 1.0 if r["side"] == "CE" else -1.0
        stop = float(day.bars[i]["o"]) + up * 0.5 - up * float(r["risk_pts"])
        tr, _ = _trade(day.bars, i, r["side"], stop, None)
        out.append(tr)
    return out


def trend(day: Day, over: Mapping[str, float]) -> list[dict[str, Any]]:
    """The live trend engine (agents/trend.py) on closed 1-minute bars; stop as signalled, target 2R, 15:15."""
    from agents import trend as tr_  # noqa: PLC0415
    from tools.trend_backtest import _atr  # noqa: PLC0415

    bars = day.bars
    out: list[dict[str, Any]] = []
    entries: list[dt.datetime] = []
    busy = -1
    pv = vol = 0.0
    mb = [{**b, "t": b["t"].isoformat(), "delta": 0.0, "d": 0.0} for b in bars]
    for i in range(len(bars) - 1):
        b = bars[i]
        pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
        vol += b["v"]
        t = b["t"]
        if i <= busy or i < tr_.MIN_BARS or not (tr_.FIRST_ENTRY <= t.time() <= tr_.LAST_ENTRY):
            continue
        if len(entries) >= tr_.MAX_TREND_ENTRIES or (entries and (t - entries[-1]).total_seconds() < 900):
            continue
        atr = _atr(mb[: i + 1])
        if not atr:
            continue
        vw = pv / vol if vol else b["c"]
        win = mb[max(0, i - 119) : i + 1]
        st = tr_.trend_state({"bars": win, "indicators": {"vwap": vw}}, atr)
        if st["regime"] not in ("TREND_UP", "TREND_DOWN"):
            continue
        side = "CE" if st["regime"] == "TREND_UP" else "PE"
        cb = [{"t": x["t"], "o": x["o"], "h": x["h"], "l": x["l"], "c": x["c"], "v": x["v"], "d": 0.0} for x in win]
        sig = tr_.trend_signal(win, cb, vw, atr, side)
        if sig.get("blocked"):
            continue
        stop = float(sig["stop_fut"])
        entry = float(bars[i + 1]["o"])
        if (entry - stop) * (1 if side == "CE" else -1) <= 0:
            continue
        trd, j = _trade(bars, i + 1, side, stop, _two_r(entry, stop, side, 20.0))
        out.append(trd)
        entries.append(t)
        busy = j
    return out


def _vrp_pctile(day: Day) -> float | None:
    if day.iv_prev is None or not day.rv_hist or len(day.vrp_hist) < 60:
        return None
    vrp = day.iv_prev - day.rv_hist[-1]
    return 100.0 * sum(1 for v in day.vrp_hist[-252:] if v < vrp) / len(day.vrp_hist[-252:])


def _ivp(day: Day) -> float | None:
    if day.iv_prev is None or len(day.iv_hist) < 60:
        return None
    own = 100.0 * sum(1 for v in day.iv_hist[-252:] if v < day.iv_prev) / len(day.iv_hist[-252:])
    if day.vix_prev is not None and len(day.vix_hist) >= 60:
        vx = 100.0 * sum(1 for v in day.vix_hist[-252:] if v < day.vix_prev) / len(day.vix_hist[-252:])
        if abs(own - vx) > 25:
            return vx
    return own


def filter_on(kind: str) -> Signals:
    """The ORB + trend trades, each tagged with the filter's reading; the summary splits allowed vs blocked."""

    def run(day: Day, over: Mapping[str, float]) -> list[dict[str, Any]]:
        if kind == "vrp":
            p, lim = _vrp_pctile(day), float(over.get("VRP_BLOCK_PCTILE", 75))
        else:
            p, lim = _ivp(day), float(over.get("IVP_BLOCK", 80))
        trs = [*orb(day, {}), *trend(day, {})]
        for t in trs:
            t["tags"] = {**t.get("tags", {}), "filter_value": None if p is None else round(p, 1),
                         "allowed": p is None or p < lim}  # fmt: skip
        return trs

    return run


# strategy id → (signal function, perturbable parameters with their base values)
def strategies() -> dict[str, tuple[Signals, dict[str, float]]]:
    reg = _registry()

    def prov(sid: str) -> dict[str, float]:
        e = reg.get(sid)
        return {k: float(v["value"]) for k, v in e.params.items()
                if isinstance(v, Mapping) and isinstance(v.get("value"), (int, float))
                and not isinstance(v.get("value"), bool)}  # fmt: skip

    return {
        "orb_15m_confirmed": (orb, {}),
        "trend_day_momentum": (trend, {}),
        "day_extreme_breakout": (registry_trigger("day_extreme_breakout", 30.0, True), prov("day_extreme_breakout")),
        "flow_surge_momentum": (registry_trigger("flow_surge_momentum", 30.0, True), prov("flow_surge_momentum")),
        "vp_ib_extension": (ib_extension(), {k: v for k, v in prov("vp_ib_extension").items()
                                             if k != "IB_WINDOW_MIN"}),
        "seas_intraday_momentum": (seas_intraday, {k: v for k, v in prov("seas_intraday_momentum").items()
                                                   if k.startswith("R1_") and "WINDOW" not in k}),
        "opt_vrp_timing": (filter_on("vrp"), {}),
        "opt_iv_percentile_entry": (filter_on("ivp"), {}),
        "new_gap_continuation": (gap_continuation, {"GAP_MIN_ATR": 0.5}),
        "new_gap_fill": (gap_fill, {"GAP_MIN_ATR": 0.25, "GAP_MAX_ATR": 1.0}),
        "new_last_half_hour_momentum": (last_half_hour, {}),
        "new_expiry_day_orb": (expiry_orb, {}),
        "new_vol_timing_straddle": (vol_timing_straddle, {"RV_EDGE_PTS": 2.0}),
    }  # fmt: skip


# -- statistics -------
def _moments(xs: Sequence[float]) -> tuple[float, float, float, float]:
    n = len(xs)
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / max(n - 1, 1)
    sd = math.sqrt(var) or 1e-9
    skew = sum(((x - m) / sd) ** 3 for x in xs) / n
    kurt = sum(((x - m) / sd) ** 4 for x in xs) / n
    return m, sd, skew, kurt


def _block(xs: Sequence[float]) -> dict[str, Any]:
    if not xs:
        return {"n": 0}
    w = [x for x in xs if x > 0]
    lo = -sum(x for x in xs if x <= 0)
    return {"n": len(xs), "wins": len(w), "losses": len(xs) - len(w), "win_rate": round(len(w) / len(xs), 3),
            "loss_rate": round(1 - len(w) / len(xs), 3), "avg": round(sum(xs) / len(xs), 2),
            "net": round(sum(xs), 2), "pf": round(sum(w) / lo, 3) if lo > 0 else (99.0 if w else None)}  # fmt: skip


def summarize(trades: Sequence[Mapping[str, Any]], n_trials: int) -> dict[str, Any]:
    from engine.core.stats import deflated_sharpe  # noqa: PLC0415

    pnl = [float(t["pnl"]) for t in trades]
    out: dict[str, Any] = {**_block(pnl)}
    if not pnl:
        return out
    out["periods"] = {p: _block([float(t["pnl"]) for t in trades if a <= t["day"] <= b])
                      for p, (a, b) in PERIODS.items()}  # fmt: skip
    years: dict[str, float] = defaultdict(float)
    for t in trades:
        years[t["day"][:4]] += float(t["pnl"])
    out["by_year"] = {y: round(v, 2) for y, v in sorted(years.items())}
    tot = sum(pnl)
    out["max_year_share"] = round(max(years.values()) / tot, 3) if tot > 0 else None
    m, sd, skew, kurt = _moments(pnl)
    sr = m / sd
    out.update(t=round(sr * math.sqrt(len(pnl)), 3), sharpe_per_trade=round(sr, 4), skew=round(skew, 3),
               kurtosis=round(kurt, 3))  # fmt: skip
    dsr = deflated_sharpe(sr, n_trials, len(pnl), skew, kurt) if len(pnl) >= 10 else None
    out["dsr"] = None if dsr is None else round(dsr, 4)
    eq = peak = dd = 0.0
    for x in pnl:
        eq += x
        peak, dd = max(peak, eq), max(dd, peak - eq)
    out["max_dd"] = round(dd, 2)
    out["exits"] = {e: sum(1 for t in trades if t["exit"] == e) for e in sorted({t["exit"] for t in trades})}
    out["avg_premium"] = round(sum(float(t["p0"]) for t in trades) / len(trades), 2)
    out["avg_hold_min"] = round(sum(float(t["held_min"]) for t in trades) / len(trades), 1)
    out["avg_pts"] = round(sum(float(t["pts"]) for t in trades) / len(trades), 2)
    return out


# -- the run -------
def run_strategy(sid: str, d0: str = START, d1: str | None = None, dsn: str | None = None,
                 deadline: dt.datetime | None = None) -> dict[str, Any]:  # fmt: skip
    """One strategy over the whole history, base rules + every ±20 % parameter variant in the same pass."""
    from agents.daytype import context_from_days  # noqa: PLC0415
    from agents.perf import pbo  # noqa: PLC0415
    from engine.opt.vol import garman_klass_rv  # noqa: PLC0415
    from engine.opt.vol_history import BARS_PER_YEAR  # noqa: PLC0415

    dsn = dsn or _dsn()
    d1 = d1 or dt.date.today().isoformat()
    fn, base = strategies()[sid]
    variants: dict[str, dict[str, float]] = {"base": {}}
    for k, v in base.items():
        for mlt in VARIANT_MULTS:
            variants[f"{k}x{mlt}"] = {k: round(v * mlt, 6)}
    iv = load_iv(dsn)
    vix = load_vix(dsn)
    iv_days = sorted(iv)
    vix_days = sorted(vix)
    expiries = {r["expiry"] for r in iv.values()}
    n_trials = _registry().n_trials + N_TRIALS_EXTRA
    trades: dict[str, list[dict[str, Any]]] = {k: [] for k in variants}
    daily: dict[str, dict[str, float]] = {k: {} for k in variants}
    hist: deque[list[dict[str, Any]]] = deque(maxlen=30)
    rv_hist: list[float] = []
    r1_hist: list[tuple[float, float]] = []
    vrp_hist: list[float] = []
    skipped: defaultdict[str, int] = defaultdict(int)
    days = 0
    last_day = None
    for ds, bars in sessions(dsn, d0, d1):
        d = dt.date.fromisoformat(ds)
        if deadline is not None and dt.datetime.now(IST) >= deadline:
            raise TimeoutError("deadline reached")
        k_iv = _bisect(iv_days, d)
        iv_prev = iv[iv_days[k_iv - 1]]["iv"] if k_iv > 0 else None
        if ds >= d0 and len(hist) >= 21:
            ctx = context_from_days(list(hist))
            row = iv.get(d)
            expiry = row["expiry"] if row else None
            k_vx = _bisect(vix_days, d)
            day = Day(d, bars, ctx, list(hist), expiry, d in expiries, iv_prev, rv_hist[-260:], r1_hist[-60:],
                      vrp_hist[-260:], [vix[x] for x in vix_days[max(0, k_vx - 260) : k_vx]],
                      [iv[x]["iv"] for x in iv_days[max(0, k_iv - 260) : k_iv]],
                      vix[vix_days[k_vx - 1]] if k_vx > 0 else None)  # fmt: skip
            days += 1
            last_day = ds
            for name, over in variants.items():
                for tr in fn(day, over):
                    exp = expiry
                    if (tr.get("tags") or {}).get("next_expiry") or (exp is not None and exp <= d):
                        exp = min((e for e in expiries if e > d), default=None)
                    if exp is None or iv_prev is None or iv_prev < MIN_IV_POINTS:
                        skipped["no_expiry_or_iv"] += 1
                        continue
                    t = option_trade(tr, exp, iv_prev)
                    if t is None:
                        skipped["unpriceable"] += 1
                        continue
                    trades[name].append(t)
                    daily[name][ds] = daily[name].get(ds, 0.0) + float(t["pnl"])
        # the day's own readings join the history only after it is used (no look-ahead)
        gk = garman_klass_rv([(b["o"], b["h"], b["l"], b["c"]) for b in bars], BARS_PER_YEAR)
        if gk is not None:
            rv_hist.append(gk * 100.0)
            if iv_prev is not None and len(rv_hist) >= 2:
                vrp_hist.append(iv_prev - rv_hist[-2])
        if hist:
            pc = float(hist[-1][-1]["c"])
            i945 = _at(bars, dt.time(9, 45))
            if i945 is not None and pc:
                r1_hist.append((float(bars[i945]["o"]) / pc - 1.0, sum(float(b["v"]) for b in bars[:i945])))
        hist.append(bars)
    main = trades["base"]
    tagged = main
    summary = summarize(main, n_trials)
    if sid in ("opt_vrp_timing", "opt_iv_percentile_entry"):
        allowed = [t for t in main if t.get("allowed")]
        blocked = [t for t in main if not t.get("allowed")]
        summary = summarize(allowed, n_trials)
        summary["filter"] = {"baseline": _block([float(t["pnl"]) for t in main]),
                             "allowed": _block([float(t["pnl"]) for t in allowed]),
                             "blocked": _block([float(t["pnl"]) for t in blocked])}  # fmt: skip
        b_avg, a_avg = summary["filter"]["baseline"].get("avg"), summary["filter"]["allowed"].get("avg")
        summary["filter"]["improves"] = None if b_avg is None or a_avg is None else a_avg > b_avg
        tagged = allowed
    perturbed = [k for k in variants if k != "base"]
    if perturbed:
        pos = [k for k in perturbed if sum(float(t["pnl"]) for t in trades[k]) > 0]
        summary["stability"] = round(len(pos) / len(perturbed), 3)
        summary["variants"] = {k: _block([float(t["pnl"]) for t in trades[k]]) for k in variants}
        all_days = sorted({d for v in daily.values() for d in v})
        series = [[daily[k].get(d, 0.0) for d in all_days] for k in variants]
        p = pbo(series, list(variants)) if len(all_days) >= 20 else {"pbo": None}
        summary["pbo"] = p.get("pbo")
    else:
        summary["stability"], summary["pbo"] = None, None
    summary.update(strategy=sid, method=LAB_STRATEGIES.get(sid), sessions=days, data_to=last_day,
                   n_trials=n_trials, skipped=dict(skipped), last_trades=tagged[-15:],
                   assumptions={"lot": LOT, "spread_rt_pts": SPREAD_RT_PTS, "iv": "previous session ATM IV, flat",
                                "delta": "bulk volume classification where the rule reads delta / CVD"})  # fmt: skip
    return summary


def _bisect(xs: Sequence[dt.date], d: dt.date) -> int:
    import bisect  # noqa: PLC0415

    return bisect.bisect_left(xs, d)


def _save(dsn: str, run_id: str, sid: str, res: Mapping[str, Any] | None, status: str, err: str | None) -> None:  # noqa: PLR0917
    import psycopg  # noqa: PLC0415

    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO galadriel.edge_lab_runs (run_key, run_id, ts, strategy, data_from, data_to, status, n_trades, "
            "summary, error) VALUES (%s,%s,now(),%s,%s,%s,%s,%s,%s::jsonb,%s) ON CONFLICT (run_key) DO NOTHING",
            (f"{run_id}:{sid}", run_id, sid, START, (res or {}).get("data_to"), status, (res or {}).get("n"),
             json.dumps(res or {}, default=str), err),
        )  # fmt: skip


def _last_done(dsn: str) -> dict[str, str]:
    import psycopg  # noqa: PLC0415

    with psycopg.connect(dsn) as conn:
        rows = conn.execute("SELECT DISTINCT ON (strategy) strategy, data_to FROM galadriel.edge_lab_runs "
                            "WHERE status IN ('OK', 'NO_TRADES') ORDER BY strategy, ts DESC").fetchall()  # fmt: skip
    return {str(r[0]): r[1].isoformat() for r in rows if r[1] is not None}


def _latest_data(dsn: str) -> str | None:
    import psycopg  # noqa: PLC0415

    with psycopg.connect(dsn) as conn:
        r = conn.execute("SELECT max(session_date) FROM galadriel.candles_1m WHERE instrument = 'FUT'").fetchone()
    return None if not r or r[0] is None else r[0].isoformat()


def market_hours(now: dt.datetime) -> bool:
    return now.weekday() < 5 and dt.time(9, 0) <= now.time() < dt.time(15, 45)


def nightly(only: Sequence[str] | None = None, force: bool = False) -> int:
    now = dt.datetime.now(IST)
    if market_hours(now) and not force:
        print(json.dumps({"refused": "market hours 09:00-15:45 IST: the lab runs after the close"}))
        return 2
    dsn = _dsn()
    dl_day = now.date() + dt.timedelta(days=1) if now.time() >= DEADLINE else now.date()
    deadline = dt.datetime.combine(dl_day, DEADLINE, IST)
    run_id = now.strftime("%Y%m%dT%H%M") + "-" + uuid.uuid4().hex[:6]
    latest = _latest_data(dsn)
    done = _last_done(dsn)
    report: dict[str, Any] = {"run_id": run_id, "latest_data": latest, "deadline": deadline.isoformat(), "runs": {}}
    for sid in only or list(LAB_STRATEGIES):
        if dt.datetime.now(IST) >= deadline:
            report["runs"][sid] = "deadline"
            break
        if not force and latest is not None and done.get(sid) == latest:
            report["runs"][sid] = "up to date"
            continue
        t0 = time.time()
        try:
            res = run_strategy(sid, dsn=dsn, deadline=deadline)
            _save(dsn, run_id, sid, res, "OK" if res.get("n") else "NO_TRADES", None)
            report["runs"][sid] = {"n": res.get("n"), "pf": res.get("pf"), "sec": round(time.time() - t0)}
        except TimeoutError:
            report["runs"][sid] = "deadline"
            break
        except Exception as exc:  # one strategy's failure never stops the others
            _save(dsn, run_id, sid, None, "ERROR", f"{type(exc).__name__}: {exc}"[:500])
            report["runs"][sid] = f"ERROR {type(exc).__name__}: {exc}"[:200]
        print(json.dumps({sid: report["runs"][sid]}), flush=True)
    print(json.dumps(report, default=str))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("nightly")
    n.add_argument("--only", nargs="*")
    n.add_argument("--force", action="store_true")
    r = sub.add_parser("run")
    r.add_argument("strategy", choices=list(LAB_STRATEGIES))
    r.add_argument("--from", dest="d0", default=START)
    r.add_argument("--to", dest="d1", default=None)
    a = ap.parse_args()
    if a.cmd == "nightly":
        return nightly(a.only, a.force)
    if market_hours(dt.datetime.now(IST)):
        print(json.dumps({"refused": "market hours 09:00-15:45 IST"}))
        return 2
    print(json.dumps(run_strategy(a.strategy, a.d0, a.d1), indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
