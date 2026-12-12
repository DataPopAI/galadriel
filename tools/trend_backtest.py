"""Backtest of the trend-day entry WITH its exits on archived 1-minute Nifty futures bars (owner 2026-12-12 11:02:
"catch and ride these big moves"). The regime alone does not predict the next 30–60 minutes (tools/trend_study.py:
out-of-sample hit ≈ 50 %, mean ≈ 0 ATR); a trend-following edge, if any, comes from the PATH of the trade — small
losses cut at the structural stop, winners kept by the runner. That is what this measures.

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python -m tools.trend_backtest 2024-06-01 2025-05-31 2025-06-01 2026-12-11'

Rules = agents/trend.py (trend_state + trend_signal, the same functions the live plan uses) on closed bars, entry at
the NEXT bar's open + 0.5 pt slippage; exits as the trade-management engine (engine/strat/dtme.py) manages them:
the structural stop; breakeven (+ costs) at +1R; half booked at +1.5R; the runner trails the latest confirmed swing
− 0.5 ATR (only tightening), no ceiling; unpaid after 45 min (best < +0.5R) → out at the close; hard flat 15:15;
at most 3 trend entries a day, 15 min apart, 09:30–14:45. Results in index points and R (R = entry → initial stop);
costs 2 index points a round trip (≈ the option spread + fees at Δ 0.5). No option-premium effects (IV, theta) —
an optimistic simplification for a long-option book; the premium backstop is not modelled. The regime's delta part
is absent in history (renormalised).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
from collections import defaultdict
from typing import Any

from agents import trend as tr
from engine.strat.dtme import confirmed_swings

VARIANT: dict[str, Any] = {}  # set by --variant: triggers, regime_min, session_er_min, last_entry, chandelier_atr
COST_PTS = 2.0
SLIP_PTS = 0.5
HARD_FLAT = dt.time(15, 15)
IST = dt.timedelta(hours=5, minutes=30)


def _ist(ts: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(ts)
    return (t + IST).replace(tzinfo=None) if t.utcoffset() == dt.timedelta(0) else t.replace(tzinfo=None)


def _atr(bars: list[dict[str, Any]], n: int = 14) -> float | None:
    if len(bars) < n + 1:
        return None
    s = 0.0
    for p, b in zip(bars[-n - 1 : -1], bars[-n:], strict=True):
        s += max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"]))
    return s / n


def load(dsn: str, d0: str, d1: str) -> dict[str, list[dict[str, Any]]]:
    import psycopg  # noqa: PLC0415

    days: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with psycopg.connect(dsn, autocommit=True) as conn:
        for sd, ts, o, h, lo, c, v in conn.execute(
            "SELECT session_date, ts, open, high, low, close, coalesce(volume, 0) FROM galadriel.candles_1m "
            "WHERE instrument = 'FUT' AND session_date BETWEEN %s AND %s ORDER BY session_date, ts",
            (d0, d1),
        ):
            days[sd.isoformat()].append({"t": ts.isoformat(), "o": float(o), "h": float(h), "l": float(lo),
                                         "c": float(c), "v": float(v), "delta": 0.0, "d": 0.0})  # fmt: skip
    return {d: b for d, b in days.items() if len(b) >= 300}


def manage(bars: list[dict[str, Any]], i: int, side: str, stop: float, atr: float) -> dict[str, Any]:
    """Follow one trade from bar i (entry at bars[i] open) to its exit; returns points and R (half / runner)."""
    up = 1.0 if side == "CE" else -1.0
    entry = bars[i]["o"] + up * SLIP_PTS
    r = abs(entry - stop)
    t_in = _ist(bars[i]["t"])
    best = entry
    half_done = False
    booked = 0.0  # points booked by the half
    cur = stop
    for j in range(i, len(bars)):
        b = bars[j]
        t = _ist(b["t"])
        lo, hi = (b["l"], b["h"]) if up > 0 else (-b["h"], -b["l"])
        e, s_ = entry * up, cur * up
        if lo <= s_:  # stopped (gap through: at the open)
            px = min(s_, b["o"] * up) * up
            return _close(entry, px, up, r, half_done, booked, j, i, "TRAIL" if half_done else "STOP", t)
        best = max(best * up, hi) * up
        if not half_done and hi >= e + 1.5 * r:
            half_done, booked = True, 1.5 * r
            cur = (max(cur * up, e + COST_PTS)) * up
        if (best - entry) * up >= r:
            cur = (max(cur * up, e + COST_PTS)) * up
        if VARIANT.get("chandelier_atr") and (half_done or (best - entry) * up >= r):
            cur = max(cur * up, best * up - float(VARIANT["chandelier_atr"]) * atr) * up
        elif half_done or (best - entry) * up >= r:
            hs, ls = confirmed_swings(bars[: j + 1], 3)
            sw = [x for x in (ls if up > 0 else hs) if _ist(x[0]) > t_in]
            if sw:
                trail = (sw[-1][1] - up * 0.5 * atr) * up
                cur = max(cur * up, trail) * up
        if t.time() >= HARD_FLAT:
            return _close(entry, b["c"], up, r, half_done, booked, j, i, "HARD_FLAT", t)
        if not half_done and (t - t_in).total_seconds() >= 45 * 60 and (best - entry) * up < 0.5 * r:
            return _close(entry, b["c"], up, r, half_done, booked, j, i, "TIME_STOP", t)
    return _close(entry, bars[-1]["c"], up, r, half_done, booked, len(bars) - 1, i, "SESSION_END", None)


def _close(entry: float, px: float, up: float, r: float, half: bool, booked: float, j: int, i: int, why: str,  # noqa: PLR0917
           t: dt.datetime | None) -> dict[str, Any]:  # fmt: skip
    runner = (px - entry) * up
    pts = (0.5 * booked + 0.5 * runner) if half else runner
    pts -= COST_PTS
    return {"pts": round(pts, 2), "R": round(pts / r, 3) if r else 0.0, "exit": why, "bars": j - i,
            "half": half, "risk_pts": round(r, 1)}  # fmt: skip


def run_day(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    trades: list[dict[str, Any]] = []
    entries: list[dt.datetime] = []
    busy_until = -1
    pv = vol = 0.0
    for i in range(len(bars) - 1):
        b = bars[i]
        pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
        vol += b["v"]
        if i <= busy_until or i < tr.MIN_BARS:
            continue
        t = _ist(b["t"])
        if not (tr.FIRST_ENTRY <= t.time() <= tr.LAST_ENTRY):
            continue
        if len(entries) >= tr.MAX_TREND_ENTRIES or (
            entries and (t - entries[-1]).total_seconds() < tr.COOLDOWN_MIN * 60
        ):
            continue
        atr = _atr(bars[: i + 1])
        if not atr:
            continue
        vw = pv / vol if vol else b["c"]
        win = bars[max(0, i - 119) : i + 1]
        st = tr.trend_state({"bars": win, "indicators": {"vwap": vw}}, atr,
                            regime_min=float(VARIANT.get("regime_min", tr.REGIME_MIN)))  # fmt: skip
        if st["regime"] not in ("TREND_UP", "TREND_DOWN"):
            continue
        if VARIANT.get("last_entry") and t.time() > dt.time.fromisoformat(VARIANT["last_entry"]):
            continue
        if VARIANT.get("session_er_min"):  # a trend DAY: the session's own path efficiency since the open
            sc = [x["c"] for x in bars[: i + 1]]
            ser = abs(sc[-1] - bars[0]["o"]) / (sum(abs(sc[k] - sc[k - 1]) for k in range(1, len(sc))) or 1e-9)
            if ser < float(VARIANT["session_er_min"]):
                continue
        side = "CE" if st["regime"] == "TREND_UP" else "PE"
        cb = [{"t": x["t"], "o": x["o"], "h": x["h"], "l": x["l"], "c": x["c"], "v": x["v"], "d": 0.0} for x in win]
        sig = tr.trend_signal(win, cb, vw, atr, side)
        if sig.get("blocked"):
            continue
        if VARIANT.get("triggers") and sig["trigger"] not in VARIANT["triggers"]:
            continue
        res = manage(bars, i + 1, side, float(sig["stop_fut"]), atr)
        res.update(t=t.strftime("%Y-%m-%d %H:%M"), side=side, trigger=sig["trigger"], score=st["score"])
        trades.append(res)
        entries.append(t)
        busy_until = i + 1 + int(res["bars"])
    return trades


def stats(trades: list[dict[str, Any]], days: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    if not trades:
        return {"trades": 0}
    r = [x["R"] for x in trades]
    p = [x["pts"] for x in trades]
    wins, losses = [x for x in p if x > 0], [x for x in p if x <= 0]
    eq, peak, dd = 0.0, 0.0, 0.0
    for x in r:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    by_day: dict[str, float] = defaultdict(float)
    for x in trades:
        by_day[x["t"][:10]] += x["pts"]
    dm = list(by_day.values()) + [0.0] * (len(days) - len(by_day))
    mean_d = sum(dm) / len(dm)
    sd_d = math.sqrt(sum((v - mean_d) ** 2 for v in dm) / max(len(dm) - 1, 1)) or 1e-9
    # the big-move days: |close − open| ≥ 1 % — share of the day's move captured
    big = []
    for d, bs in days.items():
        mv = bs[-1]["c"] - bs[0]["o"]
        if abs(mv) >= 0.01 * bs[0]["o"]:
            big.append((d, mv, by_day.get(d, 0.0)))
    return {
        "trades": len(trades), "days": len(days), "win_rate": round(len(wins) / len(trades), 3),
        "avg_R": round(sum(r) / len(r), 3), "total_R": round(sum(r), 1), "avg_pts": round(sum(p) / len(p), 2),
        "total_pts": round(sum(p), 1), "profit_factor": round(sum(wins) / -sum(losses), 2) if losses else None,
        "max_dd_R": round(dd, 1), "t_daily_pts": round(mean_d / (sd_d / math.sqrt(len(dm))), 2),
        "exits": dict(sorted(defaultdict(int, {e: sum(1 for x in trades if x["exit"] == e)
                                                for e in {x["exit"] for x in trades}}).items())),
        "big_move_days": len(big),
        "big_move_capture_pts": round(sum(c for _, _, c in big), 1),
        "big_move_day_pts_sum": round(sum(abs(mv) for _, mv, _ in big), 1),
    }  # fmt: skip


# declared BEFORE any variant was run (2026-12-12 11:25 IST); each is judged on TRAIN only
VARIANTS: dict[str, dict[str, Any]] = {
    "V0_baseline": {},
    "V1_strong_regime_0.70": {"regime_min": 0.70},
    "V2_breakout_only": {"triggers": ["CONTINUATION_BREAKOUT"]},
    "V3_pullback_only": {"triggers": ["PULLBACK_RESUMPTION"]},
    "V4_trend_day_session_er_0.35": {"session_er_min": 0.35},
    "V5_morning_only_12:00": {"last_entry": "12:00"},
    "V6_wide_stop_3atr_chandelier_3atr": {"stop_min_atr": 3.0, "chandelier_atr": 3.0},
}


def sweep(dsn: str, d0: str, d1: str) -> dict[str, Any]:
    """Every declared variant on one period (the train period)."""
    days = load(dsn, d0, d1)
    out = {}
    stop0 = tr.STOP_MIN_ATR
    for name, v in VARIANTS.items():
        VARIANT.clear()
        VARIANT.update(v)
        tr.STOP_MIN_ATR = float(v.get("stop_min_atr", stop0))
        trades = [x for d in sorted(days) for x in run_day(days[d])]
        out[name] = stats(trades, days)
    tr.STOP_MIN_ATR = stop0
    VARIANT.clear()
    return out


def main() -> int:
    dsn = os.environ["ENGINE_DSN"]
    if sys.argv[1] == "--sweep":  # --sweep <train from> <train to>
        print(json.dumps(sweep(dsn, sys.argv[2], sys.argv[3]), indent=1, default=str))
        return 0
    if sys.argv[1] == "--variant":  # --variant <name> <test from> <test to> [days…]
        VARIANT.update(VARIANTS[sys.argv[2]])
        tr.STOP_MIN_ATR = float(VARIANT.get("stop_min_atr", tr.STOP_MIN_ATR))
        days = load(dsn, sys.argv[3], sys.argv[4])
        trades = [x for d in sorted(days) for x in run_day(days[d])]
        res: dict[str, Any] = {"variant": sys.argv[2], "test": stats(trades, days)}
        if len(sys.argv) > 5:
            nd = load(dsn, min(sys.argv[5:]), max(sys.argv[5:]))
            res["days"] = {d: run_day(nd[d]) for d in sys.argv[5:] if d in nd}
        print(json.dumps(res, indent=1, default=str))
        return 0
    out: dict[str, Any] = {}
    for name, (d0, d1) in {"train": sys.argv[1:3], "test": sys.argv[3:5]}.items():
        days = load(dsn, d0, d1)
        trades = [x for d in sorted(days) for x in run_day(days[d])]
        out[name] = {"period": [d0, d1], **stats(trades, days)}
        out[f"{name}_last_trades"] = trades[-12:]
    if len(sys.argv) > 5:  # named days, e.g. 2026-12-07 2026-12-08
        days = load(dsn, min(sys.argv[5:]), max(sys.argv[5:]))
        out["days"] = {d: run_day(days[d]) for d in sys.argv[5:] if d in days}
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
