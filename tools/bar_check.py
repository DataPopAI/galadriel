"""Compare the dashboard's 1-minute bars with Fyers' own 1-minute candles (owner report 2026-12-03).

Read-only: reads live_view.json (today's live bars) and the candles_1m archive, asks the Fyers history
API for the same contract (and the NIFTY 50 index, to expose an index-vs-future comparison), and prints
per-field differences. Writes nothing; logs the SDK to /tmp. 3 history requests.

    cd /home/galadriel/galadriel && set -a && . /etc/galadriel/env && set +a && .venv/bin/python -m tools.bar_check
"""

from __future__ import annotations

import datetime as dt
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

from fyers_apiv3 import fyersModel

from engine.plumbing.clock import IST
from engine.plumbing.fyers_auth import TokenStore
from engine.plumbing.history import Candle, parse_candles
from engine.plumbing.paths import state_dir, token_path

# self-contained on purpose: runs against older deployed code (no live_view / Tail imports)
MON = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


def _hist(m: fyersModel.FyersModel, sym: str, day: dt.date) -> dict[int, Candle]:
    resp = m.history({"symbol": sym, "resolution": "1", "date_format": "1",
                      "range_from": day.isoformat(), "range_to": day.isoformat()})  # fmt: skip
    try:
        return {c.ts: c for c in parse_candles(resp)}
    except Exception as exc:
        print(f"  history {sym}: {exc} {str(resp)[:200]}")
        return {}


def _cmp(name: str, ours: dict[int, tuple[float, float, float, float, float]], theirs: dict[int, Candle]) -> None:
    common = sorted(set(ours) & set(theirs))
    print(f"\n== {name}: ours {len(ours)} bars, Fyers {len(theirs)}, common {len(common)}")
    if not common:
        if ours and theirs:
            print(f"  ours {_t(min(ours))}–{_t(max(ours))}, Fyers {_t(min(theirs))}–{_t(max(theirs))}")
        return
    for i, f in enumerate(("open", "high", "low", "close")):
        d = [ours[t][i] - getattr(theirs[t], f) for t in common]
        bad = sum(1 for x in d if abs(x) > 0.051)
        print(
            f"  {f:5s} diff: median {statistics.median(d):+.2f}  max|d| {max(abs(x) for x in d):.2f}"
            f"  bars ≠ {bad}/{len(d)}"
        )
    vd = [ours[t][4] / v for t in common if (v := theirs[t].volume)]
    if vd:
        print(f"  volume ratio ours/Fyers: median {statistics.median(vd):.3f}")
    # the same check shifted ±1 minute (a timestamp-alignment error shows as a better match when shifted)
    for sh in (-60, 60):
        cc = [t for t in common if t + sh in theirs]
        if cc:
            err = statistics.median(abs(ours[t][3] - theirs[t + sh].close) for t in cc)
            print(f"  close vs Fyers shifted {sh:+d}s: median |d| {err:.2f}")
    print("  time   ours O/H/L/C                         Fyers O/H/L/C")
    for t in common[:3] + common[len(common) // 2 : len(common) // 2 + 2] + common[-3:]:
        o, c = ours[t], theirs[t]
        print(f"  {_t(t)}  {o[0]:9.2f} {o[1]:9.2f} {o[2]:9.2f} {o[3]:9.2f}   "
              f"{c.open:9.2f} {c.high:9.2f} {c.low:9.2f} {c.close:9.2f}")  # fmt: skip


def _t(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, tz=IST).strftime("%H:%M")


def main() -> int:
    day = dt.datetime.now(IST).date()
    fut = sys.argv[1] if len(sys.argv) > 1 else f"NSE:NIFTY{day:%y}{MON[day.month - 1]}FUT"
    print(f"today {day}  future {fut}")
    rec = TokenStore(token_path(), os.environ["DASHBOARD_LOGIN_SECRET"]).load()
    if rec is None:
        print("no Fyers token")
        return 1
    m = fyersModel.FyersModel(client_id=rec.app_id, token=rec.access_token, is_async=False, log_path="/tmp")  # noqa: S108 — SDK log of a read-only diagnostic

    # the archive the dashboard shows when no live view runs: candles_1m of the last archived sessions
    dsn = os.environ.get("GATEWAY_DSN") or os.environ.get("ENGINE_DSN")
    if dsn:
        import psycopg  # noqa: PLC0415

        with psycopg.connect(dsn) as conn:
            days = [r[0] for r in conn.execute(
                "SELECT DISTINCT session_date FROM galadriel.candles_1m WHERE instrument = 'FUT' "
                "ORDER BY session_date DESC LIMIT 2").fetchall()]  # fmt: skip
            for d in days:
                rows = conn.execute(
                    "SELECT ts, open, high, low, close, volume, source FROM galadriel.candles_1m "
                    "WHERE instrument = 'FUT' AND session_date = %s ORDER BY ts", (d,)).fetchall()  # fmt: skip
                srcs = sorted({str(r[6]) for r in rows})
                arch = {int(r[0].timestamp()): (float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5] or 0))
                        for r in rows}  # fmt: skip
                time.sleep(0.3)
                _cmp(f"archived candles_1m {d} (source {srcs}) vs Fyers {fut}", arch, _hist(m, fut, d))
    p = state_dir() / "engine" / "live_view.json"
    if not p.exists():
        print("\nno live_view.json: the live view is not running (the dashboard shows the archive)")
        return 0
    lv: dict[str, Any] = json.loads(p.read_text())
    ours: dict[int, tuple[float, float, float, float, float]] = {}
    for b in lv.get("bars") or []:
        if b.get("forming"):
            continue
        ts = int(dt.datetime.fromisoformat(b["t"]).timestamp())
        ours[ts] = (float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]), float(b.get("v") or 0))
    print(f"live_view.json session {lv.get('session', {}).get('date')}, written {lv.get('live', {}).get('ts')}")
    _cmp(f"dashboard bars vs Fyers {fut}", ours, _hist(m, fut, day))
    time.sleep(0.3)
    _cmp(
        "dashboard bars vs Fyers NSE:NIFTY50-INDEX (the index, not the future)",
        ours,
        _hist(m, "NSE:NIFTY50-INDEX", day),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
