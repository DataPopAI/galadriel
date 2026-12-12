"""Check every trade drawn on the chart against the recorded option prices (owner 2026-12-12 23:59: "the entry and
exit prices and times in the bubble window do not match the Fyers charts — check entry, exit, stop and other prices").

    python -m tools.verify_trades 2026-12-08 [2026-12-07 ...]   (reads <state>/signals/<day>.json + recordings)

For each trade (agents' REPLAY / TAKEN trades and the code simulation's SIM trades): the option symbol and its expiry,
then at the entry time and the exit time the recorded data-socket quote of THAT symbol — last traded price (what a
Fyers candle chart plots), bid and ask (what a buy / sell actually pays) — and the 1-minute LTP candle of that minute.
Flags:
* ENTRY_NOT_AT_ASK / EXIT_NOT_AT_BID — the booked price differs from the quote by more than 0.5 % (fills are at the
  ask / bid by design; a Fyers LTP candle can sit between the two, so a gap to the LTP is expected, not an error);
* OUTSIDE_MINUTE_RANGE — the booked price lies outside that minute's [low − spread, high + spread];
* STOP_SKIPPED — the option's bid went below the stop premium between entry and exit while the trade was not stopped
  (only meaningful for premium-stopped trades; index-stopped trades stop on the futures);
* NO_QUOTE — no recorded quote for the symbol within 60 s of the time.
Read-only.
"""

from __future__ import annotations

import bisect
import datetime as dt
import json
import sys
from collections import defaultdict
from typing import Any

from engine.plumbing.clock import IST
from engine.plumbing.paths import state_dir
from engine.plumbing.recorder import Kind, read_stream

TOL = 0.005


def load_quotes(day: str, symbols: set[str]) -> dict[str, list[tuple[float, float | None, float | None, float | None]]]:
    """symbol → [(epoch s, ltp, bid, ask)] from the data socket stream, carrying the last known value forward."""
    out: dict[str, list[tuple[float, float | None, float | None, float | None]]] = defaultdict(list)
    last: dict[str, list[float | None]] = defaultdict(lambda: [None, None, None])
    for p in sorted((state_dir() / "recordings" / day).glob("data*.galrec")):
        for r in read_stream(p):
            if r.kind != Kind.JSON:
                continue
            try:
                msgs = r.json()
            except ValueError:
                continue
            for m in msgs if isinstance(msgs, list) else [msgs]:
                if not isinstance(m, dict) or m.get("symbol") not in symbols:
                    continue
                cur = last[m["symbol"]]
                for i, k in enumerate(("ltp", "bid_price", "ask_price")):
                    if m.get(k) is not None:
                        cur[i] = float(m[k])
                t = (r.exch_ns or r.local_ns) / 1e9
                out[m["symbol"]].append((t, cur[0], cur[1], cur[2]))
    return out


def at(series: list[tuple[float, Any, Any, Any]], t: float) -> tuple[float, Any, Any, Any] | None:
    i = bisect.bisect_right([x[0] for x in series], t) - 1
    return series[i] if i >= 0 and t - series[i][0] <= 60 else None


def near(series: list[tuple[float, Any, Any, Any]], t: float, idx: int, win: float = 2.0) -> list[float]:
    """Every value of column ``idx`` (2 bid, 3 ask) in force within ±``win`` s of ``t``: Fyers stamps exchange time in
    whole seconds and the booking second can sit either side of the quote's stamp."""
    xs = [x[0] for x in series]
    lo, hi = bisect.bisect_right(xs, t - win) - 1, bisect.bisect_right(xs, t + win)
    return [float(x[idx]) for x in series[max(lo, 0) : hi] if x[idx] is not None]


def minute(series: list[tuple[float, Any, Any, Any]], t: float) -> dict[str, float] | None:
    m0 = t - t % 60
    px = [x[1] for x in series if m0 <= x[0] < m0 + 60 and x[1] is not None]
    if not px:
        return None
    return {"open": px[0], "high": max(px), "low": min(px), "close": px[-1]}


def ts_epoch(s: str | None) -> float | None:
    if not s:
        return None
    t = dt.datetime.fromisoformat(str(s))
    return (t if t.tzinfo else t.replace(tzinfo=IST)).timestamp()


def check(day: str) -> dict[str, Any]:
    items = [o for o in json.loads((state_dir() / "signals" / f"{day}.json").read_text()) if isinstance(o, dict)]
    trades = [o for o in items if o.get("symbol") and o.get("entry_premium") is not None]
    q = load_quotes(day, {str(o["symbol"]) for o in trades})
    rep = []
    for o in trades:
        s = q.get(str(o["symbol"]), [])
        flags = []
        row: dict[str, Any] = {k: o.get(k) for k in ("source", "strategy", "symbol", "expiry", "side", "strike", "lots",
                                                     "ts", "entry_ts", "exit_ts", "entry_premium", "exit_premium",
                                                     "stop_premium", "target_premium", "status")}  # fmt: skip
        te = ts_epoch(o.get("entry_ts") or o.get("ts"))
        tx = ts_epoch(o.get("exit_ts"))
        legs = [lg for lg in o.get("legs") or [] if lg.get("ts") and lg.get("exit_premium") is not None]
        checks = [("entry", te, o.get("entry_premium"), "ask")]
        if len(legs) > 1:  # the booked exit is the lot-weighted average: check every leg at its own time
            checks += [(f"exit_leg{i + 1}", ts_epoch(lg["ts"]), lg["exit_premium"], "bid") for i, lg in enumerate(legs)]
        else:
            checks.append(("exit", tx, o.get("exit_premium"), "bid"))
        row["max_abs_delta"] = 0.0
        for name, t, px, side in checks:
            if t is None or px is None:
                continue
            qq, mm = at(s, t), minute(s, t)
            row[name + "_quote"] = None if qq is None else {"ltp": qq[1], "bid": qq[2], "ask": qq[3]}
            row[name + "_minute"] = mm
            if qq is None:
                flags.append(f"NO_QUOTE_{name.upper()}")
                continue
            ref = qq[3] if side == "ask" else qq[2]
            window = near(s, t, 3 if side == "ask" else 2)
            best = min(window, key=lambda v: abs(float(px) - v), default=ref)
            if best is not None:
                row["max_abs_delta"] = max(row["max_abs_delta"], round(abs(float(px) - best), 2))
            if ref and best is not None and abs(float(px) - best) > TOL * best:
                flags.append(f"{name.upper()}_NOT_AT_{side.upper()} (booked {px}, {side} {ref}, ltp {qq[1]})")
            spread = (qq[3] or 0) - (qq[2] or 0)
            if mm and not (mm["low"] - spread - 0.05 <= float(px) <= mm["high"] + spread + 0.05):
                flags.append(f"{name.upper()}_OUTSIDE_MINUTE_RANGE ({px} vs {mm['low']}–{mm['high']})")
        if te and tx and o.get("stop_premium") and o.get("status") not in ("STOP",):
            low = min((x[2] for x in s if te < x[0] < tx and x[2] is not None), default=None)
            if low is not None and low < float(o["stop_premium"]):
                row["min_bid_in_trade"] = low
                flags.append(f"BID_BELOW_STOP_PREMIUM_WITHOUT_STOP (bid {low} < stop {o['stop_premium']})")
        row["flags"] = flags
        rep.append(row)
    return {"day": day, "trades": len(rep), "flagged": sum(1 for r in rep if r["flags"]), "detail": rep}


def main() -> int:
    days = [a for a in sys.argv[1:] if not a.startswith("--")]
    rep = [check(d) for d in days]
    if "--brief" not in sys.argv:
        print(json.dumps(rep, indent=1, default=str))
        return 0
    for d in rep:
        print(
            d["day"],
            "trades",
            d["trades"],
            "flagged",
            d["flagged"],
            "max |booked - quote| ₹",
            max((r["max_abs_delta"] for r in d["detail"]), default=0),
        )
        for r in d["detail"]:
            if "--flagged" in sys.argv:
                if r["flags"]:
                    print(f"{r['source']} {str(r['strategy'])[:12]} {str(r['symbol'])[-9:]} {r['status']}: "
                          + "; ".join(r["flags"]))  # fmt: skip
                continue
            e, x = r.get("entry_quote") or {}, r.get("exit_quote") or {}
            print(
                f"{r['source']} {str(r['strategy'])[:14]} {r['symbol']} exp {r['expiry']} "
                f"{str(r.get('entry_ts') or r['ts'])[11:19]}->{str(r['exit_ts'])[11:19]} "
                f"in {r['entry_premium']} (ltp {e.get('ltp')} b {e.get('bid')} a {e.get('ask')}) "
                f"out {r['exit_premium']} (ltp {x.get('ltp')} b {x.get('bid')} a {x.get('ask')}) "
                f"stop {r['stop_premium']} {r['status']} {r['flags']}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
