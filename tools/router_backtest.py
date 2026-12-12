"""Out-of-sample test of the day-type router, the 5-minute direction filter and the confirmed 5-minute ORB (owner
2026-12-12 15:22: "Build and Use day-type routing with a 5-minute direction filter, tested the same way before it
trades"). The SAME functions the live plans use (agents/daytype.py, agents/orb.py, agents/trend.py) on archived
1-minute Nifty futures bars (galadriel.candles_1m, FUT, from 2018-11-27).

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python -m tools.router_backtest 2019-01-01 2022-12-31 > /tmp/router_train.json'   # all variants
    ... -m tools.router_backtest --variant R5 2023-01-01 2026-12-08 2026-12-07 2026-12-08           # the chosen one

Periods, declared 2026-12-12 16:00 IST before any run: TRAIN 2019-01-01 … 2022-12-31 (never used by any earlier
test); TEST 2023-01-01 … 2026-12-08, reported whole and split into 2023-01-01 … 2024-05-31 (never used before) and
2024-06-01 … 2026-12-08 (the period the earlier ORB / trend tests used).
Selection: on TRAIN only, among variants with ≥ 60 trades and profit factor > 1, the highest per-trade t-statistic;
that one variant is then run once on TEST. Go-live bar (OPEN_VALUES, unchanged): TEST profit factor > 1 and average
R > 0 — otherwise SHADOW.

Variants (declared before running):
* R0 — the plain 5-minute ORB: first 5-minute close beyond the 09:15–09:20 range, either side, until 11:00; stop the
  other side; out at 15:15 (= O3 of tools/orb_backtest.py).
* R1 — R0 + fakeout checks: close location ≥ 0.6, time-of-day relative volume ≥ 1.2, aggressor share ≥ 0.55 (bulk
  volume classification in history), risk ≤ 0.6 × daily ATR.
* R2 — R1 + the 5-minute direction filter.
* R3 — R2 + the day-type router (EARLY / TREND this way; not RANGE, not WIDE_OPEN).
* R4 — R2 with the trade-management exits (breakeven at +1 R, half at +1.5 R, structural trail, 45-min time stop,
  15:15 flat — tools/trend_backtest.manage, the live engine's rules on 1-minute bars).
* R5 — R3 with the trade-management exits.
* R6 — R5 + a two-bar hold: the next 5-minute bar must also close beyond the level; entry after it.
* T0 / T1 — the trend-day engine (agents/trend.py) alone / gated by the router (TREND day in its direction and the
  5-minute direction agreeing) — its own family, judged against T0.
Costs 2 index points a round trip + 0.5 pt slippage on entry; index points (no option premium effects). The live-only
desk checks (option writers' OI, real delta, absorption) have no history and are NOT in this test.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
from collections import defaultdict, deque
from collections.abc import Iterator
from typing import Any

from agents import trend as tr
from agents.daytype import bars5, bvc_buy_share, context_from_days, day_type, direction_5m, route
from agents.direction import direction
from agents.orb import orb_signal
from tools.trend_backtest import _atr, manage

COST, SLIP = 2.0, 0.5
FLAT = dt.time(15, 15)
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

ALL = ("clv", "relvol", "flow", "risk")
VARIANTS: dict[str, dict[str, Any]] = {
    "R0_plain_orb": {"checks": (), "exit": "flat"},
    "R1_fakeout_checks": {"checks": ALL, "exit": "flat"},
    "R2_R1_dir5": {"checks": (*ALL, "dir5"), "exit": "flat"},
    "R3_R2_daytype": {"checks": (*ALL, "dir5", "daytype"), "exit": "flat"},
    "R4_R2_managed": {"checks": (*ALL, "dir5"), "exit": "managed"},
    "R5_R3_managed": {"checks": (*ALL, "dir5", "daytype"), "exit": "managed"},
    "R6_R5_hold2": {"checks": (*ALL, "dir5", "daytype"), "exit": "managed", "hold2": True},
}
# 15-minute opening range (owner 2026-12-12 16:13: "use 15 minutes candle to mark opening range"; direction from
# the previous sessions + today; fakeouts; support / resistance around the breakout). Declared 16:45 IST before running.
F15 = {"or_bars": 3, "last_entry": "11:30"}
VARIANTS.update(
    {
        "F0_15m_plain": {**F15, "checks": (), "exit": "flat"},
        "F1_15m_fakeout": {**F15, "checks": ALL, "exit": "flat"},
        "F2_F1_direction": {**F15, "checks": (*ALL, "dir"), "exit": "flat"},
        "F3_F2_room": {**F15, "checks": (*ALL, "dir", "room"), "exit": "flat"},
        "F4_F3_rebreak": {**F15, "checks": (*ALL, "dir", "room"), "exit": "flat", "rebreak": True},
        "F5_F2_rebreak": {**F15, "checks": (*ALL, "dir"), "exit": "flat", "rebreak": True},
        "F6_F3_mid_stop_rebreak": {
            **F15,
            "checks": (*ALL, "dir", "room"),
            "exit": "flat",
            "rebreak": True,
            "stop": "mid",
        },
    }
)
TREND_VARIANTS = {"T0_trend_alone": False, "T1_trend_routed": True}


def sessions(dsn: str, d0: str, d1: str) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """Sessions in order (from 45 days before d0, for the context), 1-minute bars with naive IST times."""
    import psycopg  # noqa: PLC0415

    start = (dt.date.fromisoformat(d0) - dt.timedelta(days=45)).isoformat()
    cur_d: str | None = None
    cur: list[dict[str, Any]] = []
    with psycopg.connect(dsn) as conn, conn.cursor(name="rb") as c:  # a server-side cursor needs a transaction
        c.itersize = 20000
        c.execute("SELECT session_date, ts, open, high, low, close, coalesce(volume, 0) FROM galadriel.candles_1m "
                  "WHERE instrument = 'FUT' AND session_date BETWEEN %s AND %s ORDER BY session_date, ts",
                  (start, d1))  # fmt: skip
        for sd, ts, o, h, lo, cl, v in c:
            d = sd.isoformat()
            if d != cur_d:
                if cur_d is not None and len(cur) >= 300:
                    yield cur_d, cur
                cur_d, cur = d, []
            t = ts.astimezone(IST).replace(tzinfo=None) if ts.tzinfo else ts
            cur.append({"t": t, "o": float(o), "h": float(h), "l": float(lo), "c": float(cl), "v": float(v)})
        if cur_d is not None and len(cur) >= 300:
            yield cur_d, cur


def _flat(bars: list[dict[str, Any]], i: int, up: float, stop: float) -> dict[str, Any]:
    entry = bars[i]["o"] + up * SLIP
    r = abs(entry - stop) or 1e-9
    for j in range(i, len(bars)):
        b = bars[j]
        if (up > 0 and b["l"] <= stop) or (up < 0 and b["h"] >= stop):
            px = min(stop, b["o"]) if up > 0 else max(stop, b["o"])
            pts = (px - entry) * up - COST
            return {"pts": round(pts, 2), "R": round(pts / r, 3), "exit": "STOP", "risk_pts": round(r, 1), "j": j}
        if b["t"].time() >= FLAT:
            pts = (b["c"] - entry) * up - COST
            return {"pts": round(pts, 2), "R": round(pts / r, 3), "exit": "FLAT", "risk_pts": round(r, 1), "j": j}
    pts = (bars[-1]["c"] - entry) * up - COST
    return {"pts": round(pts, 2), "R": round(pts / r, 3), "exit": "END", "risk_pts": round(r, 1)}


def orb_day(bars: list[dict[str, Any]], ctx: dict[str, Any], v: dict[str, Any]) -> list[dict[str, Any]]:
    sig_ = ctx.get("sigma_1m")
    b1 = [{**b, "bvc_buy": (bvc_buy_share(b["o"], b["c"], sig_) or 0.5) * b["v"]} for b in bars]
    full = bars5(b1)
    k_or = int(v.get("or_bars", 1))
    if len(full) < k_or + 3 or full[0]["t"].time() != dt.time(9, 15):
        return []
    last_entry = dt.time.fromisoformat(v.get("last_entry", "11:00"))
    rebreak = bool(v.get("rebreak"))
    idx_at = {b["t"]: i for i, b in enumerate(bars)}
    out: list[dict[str, Any]] = []
    pv = vol = 0.0
    j = 0
    busy_until: dt.datetime | None = None
    for k in range(k_or, len(full)):
        end = full[k]["t"] + dt.timedelta(minutes=5)
        while j < len(bars) and bars[j]["t"] < end:
            b = bars[j]
            pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
            vol += b["v"]
            j += 1
        if busy_until is not None and full[k]["t"] < busy_until:
            continue
        vw = pv / vol if vol else None
        cx = ctx
        if "dir" in v["checks"]:
            dr = direction(ctx, full[: k + 1], vw, end, {"or_bars": k_or}, day_open=bars[0]["o"])
            cx = {**ctx, "dir_score": dr["score"]}
        s = orb_signal(full[: k + 1], cx, vw, checks=v["checks"], or_bars=k_or, last_entry=last_entry,
                       rebreak=rebreak)  # fmt: skip
        if s.get("trigger") is None:
            if s.get("why") == "after the ORB entry window":
                break
            continue
        if not s.get("passed"):
            continue
        up = 1.0 if s["side"] == "CE" else -1.0
        n = k + 1
        if v.get("hold2"):
            if n >= len(full) or (float(full[n]["c"]) - float(s["level"])) * up <= 0:
                continue
            n += 1
        if n >= len(full):
            break
        i = idx_at.get(full[n]["t"])
        if i is None:
            break
        stop = float(s["stop_fut"])
        if v.get("stop") == "mid":
            stop = (float(s["or_high"]) + float(s["or_low"])) / 2
        if v["exit"] == "flat":
            res = _flat(bars, i, up, stop)
        else:
            atr = _atr(bars[: i + 1]) or 1.0
            mb = [{**b, "t": b["t"].isoformat()} for b in bars]
            res = manage(mb, i, s["side"], stop, atr)
            res["j"] = i + int(res.get("bars") or 0)
        res.update(t=full[n]["t"].strftime("%Y-%m-%d %H:%M"), side=s["side"], level=s["level"],
                   attempt=s.get("attempt"), day_type=(s.get("day_type") or {}).get("type"),
                   dir5=(s.get("dir5") or {}).get("dir"))  # fmt: skip
        out.append(res)
        if not rebreak or len(out) >= 2 or res["exit"] != "STOP":
            break
        busy_until = bars[min(int(res["j"]), len(bars) - 1)]["t"]
    return out


def trend_day(bars: list[dict[str, Any]], ctx: dict[str, Any], routed: bool) -> list[dict[str, Any]]:
    """agents/trend.py on closed 1-minute bars (as tools/trend_backtest.run_day), optionally routed."""
    trades: list[dict[str, Any]] = []
    entries: list[dt.datetime] = []
    busy = -1
    pv = vol = 0.0
    mb = [{**b, "t": b["t"].isoformat(), "delta": 0.0, "d": 0.0} for b in bars]
    for i in range(len(bars) - 1):
        b = bars[i]
        pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
        vol += b["v"]
        t = b["t"]
        if i <= busy or i < tr.MIN_BARS or not (tr.FIRST_ENTRY <= t.time() <= tr.LAST_ENTRY):
            continue
        if len(entries) >= tr.MAX_TREND_ENTRIES or (entries and (t - entries[-1]).total_seconds() < 900):
            continue
        atr = _atr(mb[: i + 1])
        if not atr:
            continue
        vw = pv / vol if vol else b["c"]
        win = mb[max(0, i - 119) : i + 1]
        st = tr.trend_state({"bars": win, "indicators": {"vwap": vw}}, atr)
        if st["regime"] not in ("TREND_UP", "TREND_DOWN"):
            continue
        side = "CE" if st["regime"] == "TREND_UP" else "PE"
        if routed:
            b5 = bars5(bars[: i + 1])
            ok, _ = route("TREND_DAY", side, day_type(b5, vw, ctx.get("atr_d")),
                          direction_5m(b5, vw, ctx.get("prior_closes") or ()))  # fmt: skip
            if not ok:
                continue
        cb = [{"t": x["t"], "o": x["o"], "h": x["h"], "l": x["l"], "c": x["c"], "v": x["v"], "d": 0.0} for x in win]
        sig = tr.trend_signal(win, cb, vw, atr, side)
        if sig.get("blocked"):
            continue
        res = manage(mb, i + 1, side, float(sig["stop_fut"]), atr)
        res.update(t=t.strftime("%Y-%m-%d %H:%M"), side=side, trigger=sig["trigger"])
        trades.append(res)
        entries.append(t)
        busy = i + 1 + int(res["bars"])
    return trades


def stats(tr_: list[dict[str, Any]], ndays: int) -> dict[str, Any]:
    if not tr_:
        return {"trades": 0, "days": ndays}
    p = [x["pts"] for x in tr_]
    w, lo = [x for x in p if x > 0], [x for x in p if x <= 0]
    eq = peak = dd = 0.0
    for x in p:
        eq += x
        peak, dd = max(peak, eq), max(dd, peak - eq)
    m = sum(p) / len(p)
    sd = math.sqrt(sum((x - m) ** 2 for x in p) / max(len(p) - 1, 1)) or 1e-9
    years: dict[str, list[float]] = defaultdict(list)
    for x in tr_:
        years[x["t"][:4]].append(x["pts"])
    return {"trades": len(tr_), "days": ndays, "win_rate": round(len(w) / len(tr_), 3), "avg_pts": round(m, 2),
            "total_pts": round(sum(p), 1), "profit_factor": round(sum(w) / -sum(lo), 2) if lo and sum(lo) < 0 else None,
            "avg_R": round(sum(x["R"] for x in tr_) / len(tr_), 3), "max_dd_pts": round(dd, 1),
            "t_stat": round(m / (sd / math.sqrt(len(p))), 2),
            "by_year_pts": {y: round(sum(v), 1) for y, v in sorted(years.items())},
            "exits": {e: sum(1 for x in tr_ if x["exit"] == e) for e in sorted({x["exit"] for x in tr_})}}  # fmt: skip


def run(dsn: str, d0: str, d1: str, names: list[str], keep: set[str] = frozenset()) -> dict[str, Any]:  # type: ignore[assignment]
    hist: deque[list[dict[str, Any]]] = deque(maxlen=25)
    trades: dict[str, list[dict[str, Any]]] = {n: [] for n in names}
    kept: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(dict)
    nd = 0
    days_seen: list[str] = []
    for d, bars in sessions(dsn, d0, d1):
        if d0 <= d <= d1 and len(hist) >= 21:
            nd += 1
            days_seen.append(d)
            ctx = context_from_days(list(hist))
            for n in names:
                t = trend_day(bars, ctx, TREND_VARIANTS[n]) if n in TREND_VARIANTS else orb_day(bars, ctx, VARIANTS[n])
                trades[n].extend(t)
                if d in keep:
                    kept[d][n] = t
        hist.append(bars)
    by_day: dict[str, dict[str, float]] = {n: defaultdict(float) for n in names}
    for n in names:
        for x in trades[n]:
            by_day[n][x["t"][:10]] += x["pts"]
    daily = {n: [by_day[n].get(d, 0.0) for d in days_seen] for n in names}
    return {
        "period": [d0, d1],
        "stats": {n: stats(trades[n], nd) for n in names},
        "named_days": kept,
        "trades": trades,
        "daily": daily,
    }


WHY_VARIANT = "F2_F1_direction"


def pbo_of(daily: dict[str, list[float]]) -> dict[str, Any] | None:
    """Probability of backtest overfitting (agents/perf.py, CSCV) over the variants' daily P&L."""
    from agents.perf import pbo  # noqa: PLC0415

    names = [n for n, v in daily.items() if any(v)]
    if len(names) < 2:
        return None
    return pbo([daily[n] for n in names], names)


def main() -> int:
    dsn = os.environ["ENGINE_DSN"]
    a = sys.argv[1:]
    if a[0] == "--why":  # WHY_VARIANT env (default F2): every check's reading, direction and room included
        global WHY_VARIANT  # noqa: PLW0603
        WHY_VARIANT = os.environ.get(
            "WHY_VARIANT", "F2_F1_direction"
        )  # --why <day>…: every 5-minute breakout close of the day with each check's reading
        res: dict[str, Any] = {}
        hist: deque[list[dict[str, Any]]] = deque(maxlen=14)
        for d, bars in sessions(dsn, min(a[1:]), max(a[1:])):
            if d in a[1:] and len(hist) >= 10:
                ctx = context_from_days(list(hist))
                b1 = [{**b, "bvc_buy": (bvc_buy_share(b["o"], b["c"], ctx.get("sigma_1m")) or 0.5) * b["v"]}
                      for b in bars]  # fmt: skip
                full = bars5(b1)
                rows = []
                for k in range(1, len(full)):
                    sub = bars[: (k + 1) * 5]
                    vw = sum((x["h"] + x["l"] + x["c"]) / 3 * x["v"] for x in sub) / (sum(x["v"] for x in sub) or 1)
                    vv = VARIANTS[WHY_VARIANT]
                    kk = int(vv.get("or_bars", 1))
                    dr = direction(ctx, full[: k + 1], vw, full[k]["t"] + dt.timedelta(minutes=5), {"or_bars": kk},
                                   day_open=bars[0]["o"])  # fmt: skip
                    sg = orb_signal(full[: k + 1], {**ctx, "dir_score": dr["score"]}, vw,
                                    checks=(*vv["checks"], "dir", "room"), or_bars=kk,
                                    last_entry=dt.time.fromisoformat(vv.get("last_entry", "11:00")))  # fmt: skip
                    if sg.get("trigger"):
                        rows.append({k2: sg.get(k2) for k2 in ("bar_t", "side", "level", "close", "passed", "checks")})
                res[d] = {"or": [full[0]["l"], full[0]["h"]], "atr_d": ctx.get("atr_d"), "breakouts": rows}
            hist.append(bars)
        print(json.dumps(res, indent=1, default=str))
        return 0
    if a[0] == "--variant":  # --variant <name> <from> <to> [named days…]
        name, d0, d1, *named = a[1:]
        names = [n for n in [*VARIANTS, *TREND_VARIANTS] if n.startswith(name)]
        out = run(dsn, d0, d1, names, set(named))
        split: dict[str, Any] = {}
        for n in names:
            tt = out["trades"][n]
            for lab, (x0, x1) in {"untouched_2023-01_2024-05": ("2023-01-01", "2024-05-31"),
                                   "seen_2024-06_2026-12": ("2024-06-01", "2026-12-31")}.items():  # fmt: skip
                sub = [x for x in tt if x0 <= x["t"][:10] <= x1]
                split.setdefault(n, {})[lab] = stats(sub, 0)
        out["split"] = split
        out["last_trades"] = {n: out["trades"][n][-10:] for n in names}
        del out["trades"]
        out.pop("daily", None)
        print(json.dumps(out, indent=1, default=str))
        return 0
    d0, d1 = a[0], a[1]
    prefix = a[2] if len(a) > 2 else ""  # e.g. F: only the 15-minute variants
    names = [n for n in [*VARIANTS, *TREND_VARIANTS] if n.startswith(prefix)]
    out = run(dsn, d0, d1, names)
    out["pbo"] = pbo_of(out.pop("daily", {}))
    del out["trades"]
    st = out["stats"]
    ok = {k: s for k, s in st.items() if k in VARIANTS and (s.get("profit_factor") or 0) > 1 and s["trades"] >= 60}
    out["chosen_orb_on_train"] = max(ok, key=lambda k: ok[k]["t_stat"]) if ok else None
    tok = {k: st[k] for k in TREND_VARIANTS
           if k in st and (st[k].get("profit_factor") or 0) > 1 and st[k]["trades"] >= 60}  # fmt: skip
    out["chosen_trend_on_train"] = max(tok, key=lambda k: tok[k]["t_stat"]) if tok else None
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
