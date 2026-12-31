"""Replay a stored session through the VWAP Confluence signal (engine/strat/vwap_signal.py; owner 2027-01-01 01:14).

    tools/vwap_signal_backtest.py --name HDFCBANK --day 2026-12-31 [--json]

Read-only (the connection is opened read-only; nothing is written anywhere). Inputs, each as of its own minute:

* the chart line's stored 1-minute candles of the day (cash; NIFTYFUT: its current-month future), built into the
  signal's 15-minute candles as live (``--tf 1``: the minute research mode);
* the future's stored classified flow per minute and footprint (swing_flow_1m: TBT for the TBT list);
* the levels the engine plotted after the previous session (swing_level_ledger) with the ATR it used;
* GEX and the CE / PE premium bias from the latest stored chain snapshot (5-minute) at or before the minute, nearest
  expiry; each level's GEX from that snapshot.

Limits, stated in the output: the session VWAP is computed from the candles (the live engine uses the exchange's
average traded price), the intraday levels are the previous evening's (live levels refresh every minute), and stage 1
(the forming minute) cannot be replayed from candles — only stages 2–3. Option P&L is not computed (no stored
intraday option prices at 1-minute resolution); outcomes are in underlying points and R.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psycopg

from engine.plumbing.clock import IST
from engine.strat.vwap_signal import Ctx, VwapSignal, candles, grade


def load(conn: Any, name: str, day: dt.date) -> dict[str, Any]:
    from engine.plumbing.watchlist import is_index  # noqa: PLC0415

    t0 = dt.datetime.combine(day, dt.time(0, 0), IST)
    t1 = t0 + dt.timedelta(days=1)
    kind = "FUT" if is_index(name) else "EQ"
    bars = conn.execute(
        "SELECT ts, open, high, low, close, volume FROM galadriel.swing_candles WHERE underlying = %s AND kind = %s "
        "AND tf = '1m' AND ts >= %s AND ts < %s ORDER BY ts",
        (name, kind, t0, t1),
    ).fetchall()
    flow = conn.execute(
        "SELECT ts, buy_vol, sell_vol, cells FROM galadriel.swing_flow_1m WHERE underlying = %s AND ts >= %s "
        "AND ts < %s ORDER BY ts",
        (name, t0, t1),
    ).fetchall()
    led = conn.execute(
        "SELECT session_date, atr, levels FROM galadriel.swing_level_ledger WHERE underlying = %s "
        "AND session_date < %s ORDER BY session_date DESC LIMIT 1",
        (name, day),
    ).fetchone()
    snaps = conn.execute(
        "SELECT ts, expiry, spot, strikes FROM galadriel.swing_chain WHERE underlying = %s AND session_date = %s "
        "ORDER BY ts",
        (name, day),
    ).fetchall()
    return {"bars": bars, "flow": flow, "ledger": led, "snaps": snaps, "kind": kind}


def chain_ctx(snaps: list[Any], day: dt.date) -> list[tuple[dt.datetime, dict[str, Any] | None, str | None]]:
    """Per snapshot time: the nearest expiry's GEX (with per-strike values) and the premium bias."""
    from engine.opt.premium_bias import premium_bias  # noqa: PLC0415
    from engine.plumbing.swing_store import fill_greeks  # noqa: PLC0415
    from engine.plumbing.swing_view import chain_gex  # noqa: PLC0415

    by_ts: dict[dt.datetime, list[dict[str, Any]]] = {}
    for ts, exp, spot, strikes in snaps:  # one poll round per 5-minute window (the expiries come ~0.2 s apart)
        win = ts.replace(minute=ts.minute - ts.minute % 5, second=0, microsecond=0)
        by_ts.setdefault(win, []).append({"expiry": exp, "spot": float(spot) if spot is not None else None,
                                         "strikes": list(strikes or [])})  # fmt: skip
    out = []
    for ts in sorted(by_ts):
        ts_avail = ts + dt.timedelta(minutes=5)  # a window's snapshot counts once the window has passed
        group = sorted((s for s in by_ts[ts] if s["expiry"] and s["expiry"] >= day), key=lambda s: s["expiry"])
        if not group:
            continue
        near = group[0]
        fill_greeks(near["strikes"], near["spot"], near["expiry"], ts)
        g = chain_gex(near["strikes"], near["spot"], near["expiry"], ts)
        b = premium_bias(group, day)
        out.append((ts_avail, g, (b or {}).get("strong")))
    return out


def day_summary(mins: list[dict[str, Any]], cands: list[dict[str, Any]], atr: float | None) -> dict[str, Any]:
    """What the day did, from price and VWAP alone (owner 2027-01-01 01:52: judge the day from the market, never from
    whether a signal fired): open / high / low / close, the move in % and daily ATRs, the share of candle closes
    below / above VWAP after the opening range, and a plain day type."""
    if not mins:
        return {}
    o, c = mins[0]["o"], mins[-1]["c"]
    hi, lo = max(m["h"] for m in mins), min(m["l"] for m in mins)
    after = [x for x in cands if x["t"].time() >= dt.time(9, 30)]
    below = sum(1 for x in after if x["c"] < x["vwap"]) / len(after) if after else 0.0
    move_atr = (c - o) / atr if atr else None
    kind = "MIXED / RANGE"
    if move_atr is not None and move_atr <= -0.6 and below >= 0.7:
        kind = "DOWNTREND"
    elif move_atr is not None and move_atr >= 0.6 and below <= 0.3:
        kind = "UPTREND"
    return {"open": o, "high": hi, "low": lo, "close": c, "move_pct": round((c / o - 1) * 100, 2),
            "move_atr": None if move_atr is None else round(move_atr, 2), "closes_below_vwap": round(below, 2),
            "type": kind}  # fmt: skip


def run(conn: Any, name: str, day: dt.date, tf: int = 15) -> dict[str, Any]:
    from engine.plumbing.swing_view import level_gex  # noqa: PLC0415

    d = load(conn, name, day)
    if not d["bars"]:
        return {"name": name, "day": day.isoformat(), "error": "no stored 1-minute candles for that session"}
    led = d["ledger"]
    atr = float(led[1]) if led and led[1] else None
    base_levels = [dict(z) for z in (led[2] if led else [])]
    flow = {r[0]: r for r in d["flow"]}
    cctx = chain_ctx(d["snaps"], day)
    mins = []
    for ts, o, h, lo, c, v in d["bars"]:
        f = flow.get(ts)
        mins.append({"t": ts.astimezone(IST), "o": float(o), "h": float(h), "l": float(lo), "c": float(c),
                     "v": float(v or 0), "buy": f[1] if f else None, "sell": f[2] if f else None,
                     "cells": (f[3] or []) if f else []})  # fmt: skip
    eng = VwapSignal(name, tf)
    bars_out = candles(mins, tf) if tf > 1 else mins
    trace = []
    k = -1
    for bar in bars_out:
        close_t = bar["t"] + dt.timedelta(minutes=tf)
        while k + 1 < len(cctx) and cctx[k + 1][0] <= close_t:
            k += 1
        gex, bias = (cctx[k][1], cctx[k][2]) if k >= 0 else (None, None)
        levels = [dict(z) for z in base_levels]
        level_gex(levels, gex)
        gsum = None if not gex else {x: gex.get(x) for x in ("regime", "net_cr", "flip", "call_wall", "put_wall")}
        ctx = Ctx(atr=atr, levels=levels, bias=bias, gex=gsum)
        eng.feed(bar, bar.get("buy"), bar.get("sell"), bar.get("cells") or None, ctx)
        b = eng.bars[-1]
        trace.append({"t": b["t"].isoformat()[11:16], "c": b["c"], "vwap": round(b["vwap"], 2),
                      "sigma": round(b["sigma"], 2), "slope": round(b["slope"], 3), "crosses": eng._crosses,
                      "regime": b["regime"], "delta": b["delta"], "gex": (gsum or {}).get("regime"),
                      "bias": bias})  # fmt: skip
    trades = grade(eng.events, bars_out, atr)
    day_px = day_summary(mins, eng.bars, atr)
    done = [t for t in trades if t.get("exit") and t["exit"] != "CANCELLED"]
    return {
        "name": name, "day": day.isoformat(), "bars": len(d["bars"]), "flow_minutes": len(d["flow"]),
        "chain_snapshots": len(cctx), "levels_from": led[0].isoformat() if led else None, "atr": atr,
        "price": day_px, "tf": tf, "events": eng.events, "trades": trades, "trace": trace,
        "summary": {"signals": len(trades), "cancelled": sum(1 for t in trades if t.get("exit") == "CANCELLED"),
                    "closed": len(done), "wins": sum(1 for t in done if (t.get("pts") or 0) > 0),
                    "total_pts": round(sum(t.get("pts") or 0 for t in done), 2)},
        "limits": ["VWAP from candles (live: the exchange's average traded price)",
                   "levels from the previous evening (live: refreshed every minute)",
                   "stage 1 (forming minute) not replayable from candles",
                   "outcomes in underlying points and R, not option P&L"],
    }  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--day", type=dt.date.fromisoformat, required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--tf", type=int, default=15, help="candle minutes (15 as live; 1 = minute research mode)")
    ap.add_argument("--trace", action="store_true", help="print each candle's VWAP, slope, crosses and regime")
    a = ap.parse_args()
    with psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True, connect_timeout=10) as conn:
        conn.execute("SET default_transaction_read_only = on")
        rep = run(conn, a.name.upper(), a.day, a.tf)
    if a.json:
        print(json.dumps(rep, default=str))
        return 0
    if rep.get("error"):
        print(rep["error"])
        return 1
    print(f"{rep['name']} {rep['day']}: {rep['bars']} minutes, {rep['flow_minutes']} flow minutes, "
          f"{rep['chain_snapshots']} chain snapshots, levels from {rep['levels_from']}, ATR {rep['atr']}")  # fmt: skip
    px = rep.get("price") or {}
    if px:
        print(f"price: {px['type']} — open {px['open']:.2f} high {px['high']:.2f} low {px['low']:.2f} close "
              f"{px['close']:.2f} ({px['move_pct']:+.2f} %, {px['move_atr']} ATR); closes below VWAP "
              f"{px['closes_below_vwap'] * 100:.0f} %")  # fmt: skip
    if a.trace:
        for x in rep["trace"]:
            print(f"{x['t']} c {x['c']:.2f} vwap {x['vwap']:.2f} σ {x['sigma']} slope {x['slope']:+.3f} "
                  f"x{x['crosses']} {x['regime']:<10} Δ {x['delta']} gex {x['gex']} bias {x['bias']}")  # fmt: skip
    for e in rep["events"]:
        extra = f" {e.get('exit')} {e.get('pts')} pts" if e["kind"] == "EXIT" else ""
        print(f"{e['t'][11:16]} {e['kind']:<7} {e['side']} ({e['option']}) {e.get('playbook')} @ {e['price']} "
              f"stop {e.get('stop')} tgt {e.get('target')}{extra} | {'; '.join(e['reasons'])[:160]}")  # fmt: skip
    print("summary", json.dumps(rep["summary"]))
    print("limits:", "; ".join(rep["limits"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
