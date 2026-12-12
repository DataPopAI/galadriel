"""Opening-range breakout on Nifty futures, 5-minute bars (owner 2026-12-12 13:03: "8th Dec was a simple ORB strategy on
5 mins chart"). Out-of-sample test before anything is traded.

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python -m tools.orb_backtest 2024-06-01 2025-05-31 2025-06-01 2026-12-11 2026-12-07 2026-12-08'

Variants declared before running (2026-12-12 13:10 IST), judged on TRAIN, the best run once on TEST:
* O1 — Zarattini, Barbon & Aziz (2024) adapted: direction from the first 5-minute bar (green → long only, red → short
  only), entry when price breaks that bar's high / low, stop 10 % of the 14-day daily ATR, exit at 15:15.
* O2 — O1 on "in play" days only: the first 5 minutes' volume ≥ 1.5 × its 14-day average (their Stocks-in-Play filter
  is relative volume; one instrument can only use the threshold form).
* O3 — 5-minute range, either direction, entry on a 5-minute CLOSE beyond it, stop at the other side, exit 15:15.
* O4 — O3 with the relative-volume filter.
* O5 — 15-minute range, close beyond, stop at the other side, exit 15:15.
* O6 — 30-minute range (the half initial balance), close beyond, stop at the other side, exit 15:15.
One trade a day, entries until 11:00, entry fill at the next 5-minute bar's open + 0.5 pt, costs 2 pts a round trip.
Points on the futures (options would add theta / IV effects: an index-points test is the optimistic case).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
from collections import defaultdict
from typing import Any

COST, SLIP = 2.0, 0.5
FLAT = dt.time(15, 15)
LAST_ENTRY = dt.time(11, 0)
IST = dt.timedelta(hours=5, minutes=30)

VARIANTS: dict[str, dict[str, Any]] = {
    "O1_zarattini_5m_dir_10pct_atr": {"or_min": 5, "dir_from_bar": True, "stop": "atr10", "touch": True},
    "O2_O1_relvol_1.5": {"or_min": 5, "dir_from_bar": True, "stop": "atr10", "touch": True, "rv": 1.5},
    "O3_5m_close_other_side": {"or_min": 5, "stop": "other"},
    "O4_O3_relvol_1.5": {"or_min": 5, "stop": "other", "rv": 1.5},
    "O5_15m_close_other_side": {"or_min": 15, "stop": "other"},
    "O6_30m_close_other_side": {"or_min": 30, "stop": "other"},
}


def _t(ts: Any) -> dt.datetime:
    t: dt.datetime = ts
    return (t + IST).replace(tzinfo=None) if t.utcoffset() == dt.timedelta(0) else t.replace(tzinfo=None)


def load(dsn: str, d0: str, d1: str) -> dict[str, list[dict[str, Any]]]:
    """1-minute futures bars by session (from 30 sessions before d0, for the ATR / volume baselines)."""
    import psycopg  # noqa: PLC0415

    start = (dt.date.fromisoformat(d0) - dt.timedelta(days=45)).isoformat()
    days: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with psycopg.connect(dsn, autocommit=True) as conn:
        for sd, ts, o, h, lo, c, v in conn.execute(
            "SELECT session_date, ts, open, high, low, close, coalesce(volume, 0) FROM galadriel.candles_1m "
            "WHERE instrument = 'FUT' AND session_date BETWEEN %s AND %s ORDER BY session_date, ts",
            (start, d1),
        ):
            days[sd.isoformat()].append({"t": _t(ts), "o": float(o), "h": float(h), "l": float(lo), "c": float(c),
                                         "v": float(v)})  # fmt: skip
    return {d: b for d, b in days.items() if len(b) >= 300}


def five(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: dict[dt.datetime, dict[str, Any]] = {}
    for b in bars:
        k = b["t"].replace(minute=b["t"].minute - b["t"].minute % 5, second=0)
        x = out.get(k)
        if x is None:
            out[k] = {"t": k, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]}
        else:
            x["h"], x["l"], x["c"], x["v"] = max(x["h"], b["h"]), min(x["l"], b["l"]), b["c"], x["v"] + b["v"]
    return [out[k] for k in sorted(out)]


def run(days: dict[str, list[dict[str, Any]]], d0: str, d1: str, v: dict[str, Any]) -> list[dict[str, Any]]:
    keys = sorted(days)
    trades = []
    for n, d in enumerate(keys):
        if not (d0 <= d <= d1) or n < 14:
            continue
        prev = keys[n - 14 : n]
        atr = sum(max(b["h"] for b in days[p]) - min(b["l"] for b in days[p]) for p in prev) / 14  # daily range ATR
        b5 = five(days[d])
        if len(b5) < 20:
            continue
        k = v["or_min"] // 5
        orb = b5[:k]
        hi, lo = max(b["h"] for b in orb), min(b["l"] for b in orb)
        if v.get("rv"):
            base = [sum(b["v"] for b in five(days[p])[:1]) for p in prev]
            avg = sum(base) / len(base) if base else 0
            if not avg or orb[0]["v"] < v["rv"] * avg:
                continue
        allow = {1, -1}
        if v.get("dir_from_bar"):
            if orb[0]["c"] == orb[0]["o"]:
                continue
            allow = {1 if orb[0]["c"] > orb[0]["o"] else -1}
        entry = side = stop = None
        i0 = None
        for i in range(k, len(b5) - 1):
            b = b5[i]
            if b["t"].time() > LAST_ENTRY:
                break
            if v.get("touch"):  # a stop order at the range edge: filled on the touch
                if 1 in allow and b["h"] > hi:
                    side, entry, i0 = 1, max(hi, b["o"]) + SLIP, i
                elif -1 in allow and b["l"] < lo:
                    side, entry, i0 = -1, min(lo, b["o"]) - SLIP, i
            elif 1 in allow and b["c"] > hi:  # a 5-minute close beyond, filled at the next bar's open
                side, entry, i0 = 1, b5[i + 1]["o"] + SLIP, i + 1
            elif -1 in allow and b["c"] < lo:
                side, entry, i0 = -1, b5[i + 1]["o"] - SLIP, i + 1
            if side:
                break
        if not side or entry is None or i0 is None:
            continue
        stop = entry - side * 0.10 * atr if v["stop"] == "atr10" else (lo if side > 0 else hi)
        risk = abs(entry - stop)
        exit_px, why = None, "FLAT"
        for b in b5[i0:]:
            if (side > 0 and b["l"] <= stop) or (side < 0 and b["h"] >= stop):
                exit_px, why = (min(stop, b["o"]) if side > 0 else max(stop, b["o"])), "STOP"
                break
            if b["t"].time() >= FLAT:
                exit_px = b["c"]
                break
        if exit_px is None:
            exit_px = b5[-1]["c"]
        pts = (exit_px - entry) * side - COST
        trades.append({"day": d, "t": b5[i0]["t"].strftime("%H:%M"), "side": "LONG" if side > 0 else "SHORT",
                       "entry": round(entry, 1), "stop": round(stop, 1), "exit": round(exit_px, 1), "why": why,
                       "pts": round(pts, 1), "R": round(pts / risk, 2) if risk else 0.0})  # fmt: skip
    return trades


def stats(tr: list[dict[str, Any]], ndays: int) -> dict[str, Any]:
    if not tr:
        return {"trades": 0}
    p = [x["pts"] for x in tr]
    w, lo = [x for x in p if x > 0], [x for x in p if x <= 0]
    eq = peak = dd = 0.0
    for x in p:
        eq += x
        peak, dd = max(peak, eq), max(dd, peak - eq)
    m = sum(p) / len(p)
    sd = math.sqrt(sum((x - m) ** 2 for x in p) / max(len(p) - 1, 1)) or 1e-9
    return {"trades": len(tr), "days": ndays, "win_rate": round(len(w) / len(tr), 3), "avg_pts": round(m, 2),
            "total_pts": round(sum(p), 1), "profit_factor": round(sum(w) / -sum(lo), 2) if lo and sum(lo) < 0 else None,
            "avg_R": round(sum(x["R"] for x in tr) / len(tr), 3), "max_dd_pts": round(dd, 1),
            "t_stat": round(m / (sd / math.sqrt(len(p))), 2)}  # fmt: skip


def main() -> int:
    dsn = os.environ["ENGINE_DSN"]
    tr0, tr1, te0, te1, *named = sys.argv[1:]
    days = load(dsn, tr0, te1)
    ntr = sum(1 for d in days if tr0 <= d <= tr1)
    nte = sum(1 for d in days if te0 <= d <= te1)
    out: dict[str, Any] = {"train": {}, "test": {}}
    for name, v in VARIANTS.items():
        out["train"][name] = stats(run(days, tr0, tr1, v), ntr)
    ok = {k: s for k, s in out["train"].items() if (s.get("profit_factor") or 0) > 1 and s["trades"] >= 30}
    best = max(ok, key=lambda k: ok[k]["t_stat"]) if ok else None
    out["chosen_on_train"] = best
    # every variant's test figures are shown for transparency; only the chosen one counts as the out-of-sample test
    for name, v in VARIANTS.items():
        out["test"][name] = stats(run(days, te0, te1, v), nte)
    out["named_days"] = {d: {name: run(days, d, d, v) for name, v in VARIANTS.items()} for d in named}
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
