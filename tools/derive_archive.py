"""Archive derivations and the free retrospective tests (BUILD_PLAN 5.3, 5.5). Zero Fyers requests.

    ENGINE_DSN=... uv run python tools/derive_archive.py [--tables] [--tests] [--json out.json]

Reads the stored 1-minute futures candles (the near-month contract per session), computes the 5.3 tables
and the M3 tests the archive alone can answer, writes each to ``calibration_tables`` /
``retrospective_results`` and prints a summary. Default: both. Runs post-session (tables refresh daily).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.plumbing import derive as dv
from engine.plumbing.ind_archive import candle_bars
from engine.strat.registry import load_registry
from shared.config import startup

CALC_VERSION = 1
LR_EDGES = (0.0, 0.2, 0.35, 0.5, 0.65, 0.8, 1.0)


def _sessions(conn: psycopg.Connection[Any], open_t: dt.time) -> list[tuple[dt.date, list[dv.Bar1]]]:
    days = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT session_date FROM galadriel.candles_1m WHERE instrument = 'FUT' ORDER BY session_date"
        ).fetchall()
    ]
    out = []
    for d in days:
        _, _, _, bars = candle_bars(conn, d)
        if not bars:
            continue
        t0 = dt.datetime.combine(d, open_t, bars[0][0].tzinfo)
        b1 = [(int((b[0] - t0).total_seconds() // 60), b[1], b[2], b[3], b[4], b[5]) for b in bars]
        out.append((d, [b for b in b1 if b[0] >= 0]))
    return out


def _write_table(conn: psycopg.Connection[Any], name: str, days: Sequence[dt.date], payload: Any) -> None:
    conn.execute(
        "INSERT INTO galadriel.calibration_tables (name, calc_version, window_from, window_to, sessions, payload) "
        "VALUES (%s,%s,%s,%s,%s,%s)",
        (name, CALC_VERSION, min(days) if days else None, max(days) if days else None, len(days),
         json.dumps(payload, default=str)),
    )  # fmt: skip


def _write_result(conn: psycopg.Connection[Any], test: str, days: Sequence[dt.date], res: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO galadriel.retrospective_results (test_id, calc_version, window_from, window_to, sessions, "
        "verdict, result) VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (test, CALC_VERSION, min(days) if days else None, max(days) if days else None, len(days), res["verdict"],
         json.dumps(res, default=str)),
    )  # fmt: skip


def run(conn: psycopg.Connection[Any], tables: bool, tests: bool) -> dict[str, Any]:
    cfg = startup()
    exe, ind, opt = cfg.exe, cfg.ind, cfg.opt
    open_t = dt.time(9, 15)
    sess = _sessions(conn, open_t)
    days = [d for d, _ in sess]
    out: dict[str, Any] = {"sessions": len(sess), "from": days[0] if days else None, "to": days[-1] if days else None}
    if not sess:
        out["error"] = "no stored futures candles"
        return out
    atr_p = int(opt.ATR_PERIOD)
    legs = [dv.swings(b, float(exe.SWING_ATR_MULT), int(exe.SWING_ATR_WIN), int(exe.SWING_ATR_TF_MIN)) for _, b in sess]
    lr = dv.pullback_lr(legs, LR_EDGES)
    eps = [e for (_, b), lg in zip(sess, legs, strict=True) for e in dv.trend_episodes(lg, b[-1][0] if b else 0)]
    hz = dv.trend_hazard(eps)
    if tables:
        calib = sess[-int(exe.CALIB_SESSIONS) :]
        er = dv.er_tod_table([b for _, b in calib], int(exe.ER_WINDOW), atr_p, float(ind.ER_PATH_ATR_MULT),
                             float(ind.ER_NET_ATR_MULT))  # fmt: skip
        _write_table(conn, "er_tod", [d for d, _ in calib], {str(k): v for k, v in sorted(er.items())})
        atr = {str(d): dv.session_atr(b, atr_p) for d, b in sess[-int(exe.CALIB_SESSIONS) :]}
        _write_table(conn, "atr_1min_close", [d for d, _ in calib], atr)
        mv_days = sess[-int(exe.MOVE_LOOKBACK_SESSIONS) :]
        moves = dv.move_population(legs[-int(exe.MOVE_LOOKBACK_SESSIONS) :])
        u9 = {"moves": moves, "min_moves": int(exe.U9_MIN_MOVES), "mature": len(moves) >= int(exe.U9_MIN_MOVES)}
        _write_table(conn, "u9_moves", [d for d, _ in mv_days], u9)
        _write_table(conn, "trend_lr", days, lr)
        _write_table(conn, "trend_hazard", days, hz)
        out["tables"] = {
            "er_tod_minutes": len(er),
            "er_tod_samples_median": sorted(len(v) for v in er.values())[len(er) // 2] if er else 0,
            "u9_moves": len(moves),
            "trend_lr": {k: lr[k] for k in ("pullbacks", "continued", "reversed", "chi2", "p", "verdict", "w_depth")},
            "trend_lr_bins": [(r["lo"], r["hi"], r["n_cont"], r["n_rev"], round(r["lr"], 3)) for r in lr["bins"]],
            "trend_hazard": {k: hz.get(k) for k in ("episodes", "ended", "rho", "verdict", "w_maturity")},
        }
    if tests:
        reg = load_registry(float(exe.MIN_TIME_STOP_MIN), float(exe.MIN_TARGET_PTS))
        e = reg.get("seas_intraday_momentum")
        hard = dt.datetime.combine(dt.date.today(), dt.time.fromisoformat(str(exe.HARD_FLAT_TIME)))
        flat = (hard - dt.timedelta(minutes=float(exe.FLAT_START_MIN))).time()

        def idx(t: dt.time) -> int:  # the bar closing at t
            return (t.hour * 60 + t.minute) - (open_t.hour * 60 + open_t.minute) - 1

        seas = dv.seas_momentum_test(
            sess,
            idx(dt.time(9, 45)),
            idx(dt.time.fromisoformat(str(e.param("ENTRY_WINDOW")))),
            idx(flat),
            float(e.param("R1_MIN_SIGMA")),
            float(e.param("R1_VOL_PCTILE")),
            60,
            0.55,
            150.0 / 65.0,  # ~₹150 round trip per lot (V9 schedule, one lot) in premium points
        )
        _write_result(conn, "seas_intraday_momentum", days, seas)
        trend = {
            "verdict": f"DEPTH_{lr['verdict']}/HAZARD_{hz['verdict']}",
            "w_depth": lr["w_depth"],
            "w_maturity": hz["w_maturity"],
            "depth_lr": {k: lr[k] for k in ("pullbacks", "continued", "reversed", "chi2", "p")},
            "hazard": {k: hz.get(k) for k in ("episodes", "ended", "rho")},
        }
        _write_result(conn, "exit_trend_continuation", days, trend)
        out["tests"] = {
            "seas_intraday_momentum": {k: v for k, v in seas.items() if k != "trades"},
            "exit_trend_continuation": trend,
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tables", action="store_true")
    ap.add_argument("--tests", action="store_true")
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    both = not (a.tables or a.tests)
    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        print("derive_archive: ENGINE_DSN missing", file=sys.stderr)
        return 2
    with psycopg.connect(dsn, autocommit=True) as conn:
        out = run(conn, a.tables or both, a.tests or both)
    text = json.dumps(out, indent=2, default=str)
    if a.json:
        a.json.write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
