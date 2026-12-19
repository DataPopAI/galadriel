"""Recompute the expected-range calibration (engine/ind/expected_range.py) from the archive — read-only on market data.

    python -m tools.expected_range_calib

Every archived session with ≥ 300 one-minute Nifty futures bars: the open, India VIX at the open (candles_daily VIX)
and the previous close's ATM IV (iv_history_atm), and the session's 1-minute highs / lows by minute after 09:15.
Writes ``<state>/expected_range_calib.json`` (run after every session by ops/postsession.sh).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.ind.expected_range import calibrate_rows, sigma_of
from engine.plumbing.paths import state_dir

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

Q_BARS = """SELECT session_date, ts, open, high, low FROM galadriel.candles_1m WHERE instrument = 'FUT'
ORDER BY session_date, ts"""
Q_VIX = "SELECT trade_date, open FROM galadriel.candles_daily WHERE instrument = 'VIX'"
Q_IV = "SELECT trade_date, atm_iv FROM galadriel.iv_history_atm ORDER BY trade_date"


def main() -> int:
    import psycopg  # noqa: PLC0415

    with psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True, connect_timeout=10) as conn:
        bars = conn.execute(Q_BARS).fetchall()
        vix = {d: float(v) for d, v in conn.execute(Q_VIX).fetchall() if v}
        ivs = [(d, float(v)) for d, v in conn.execute(Q_IV).fetchall() if v]
    by: dict[dt.date, list[tuple[dt.datetime, float, float, float]]] = {}
    for d, ts, o, h, lo in bars:
        by.setdefault(d, []).append((ts, float(o), float(h), float(lo)))
    sessions = []
    for d, rows in sorted(by.items()):
        if len(rows) < 300:
            continue
        t0 = rows[0][0].astimezone(IST).replace(hour=9, minute=15, second=0, microsecond=0)
        prev_iv = next((v for dd, v in reversed(ivs) if dd < d), None)
        s_vix, _ = sigma_of(vix.get(d), None)
        s_iv, _ = sigma_of(None, prev_iv)
        sessions.append({"day": d.isoformat(), "o": rows[0][1], "sig_vix": s_vix, "sig_iv": s_iv,
                         "bars": [(int((ts.astimezone(IST) - t0).total_seconds() // 60), h, lo)
                                  for ts, _, h, lo in rows]})  # fmt: skip
    out = calibrate_rows(sessions)
    out["from"], out["to"] = sessions[0]["day"], sessions[-1]["day"]
    out["written"] = dt.datetime.now(IST).isoformat(timespec="seconds")
    p = state_dir() / "expected_range_calib.json"
    p.write_text(json.dumps(out))
    print(json.dumps({"sessions": len(sessions), "vix": out.get("vix"), "iv": out.get("iv"),
                      "conditional_cells": len(out.get("conditional") or {}), "file": str(p)}, indent=1))  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
