"""End-of-day view for the dashboard when the engine is not running (owner request 2026-12-02).

Everything here is READ from the archive the post-session job wrote — nothing is computed for display
that the desks did not already compute and store, and nothing is simulated (M11). One session at a
time: the newest archived session by default, or ``?date=YYYY-MM-DD``.

Sections:
  session      date, type, lot size
  bars         1-minute futures OHLCV + per-bar footprint delta and unclassified share
  indicators   the session_indicators row (VWAP, POC, VAH, VAL, high/low/close, shape, tier) and the
               previous five sessions
  profile      per-bucket buy/sell volume (profile_buckets)
  naked_pocs   still-naked POCs from earlier sessions
  options      the newest stored option-chain snapshot of that day, per strike (option_chain_snapshots)
  journal      paper/live trade events of that day (none until Phase 10 trades)
  research     the newest retrospective test verdicts and the registry tiers
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import psycopg

FUT = "FUT"


def _f(v: Any) -> Any:
    """numeric → float; leave everything else (None stays None)."""
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def latest_session(conn: psycopg.Connection[Any]) -> dt.date | None:
    row = conn.execute(
        "SELECT max(session_date) FROM galadriel.candles_1m WHERE instrument = %s AND source = 'LIVE_FEED'", (FUT,)
    ).fetchone()
    if row and row[0]:
        return row[0]  # type: ignore[no-any-return]
    row = conn.execute("SELECT max(session_date) FROM galadriel.candles_1m WHERE instrument = %s", (FUT,)).fetchone()
    return None if not row else row[0]


def eod(conn: psycopg.Connection[Any], day: dt.date | None = None) -> dict[str, Any]:
    day = day or latest_session(conn)
    if day is None:
        return {"session": None, "reason": "no archived session yet"}
    bars = conn.execute(
        """SELECT c.ts, c.open, c.high, c.low, c.close, c.volume, c.session_type, c.lot_size, c.source,
                  f.buy, f.sell, f.uncl
           FROM galadriel.candles_1m c
           LEFT JOIN (SELECT bar_ts, sum(buy_vol) buy, sum(sell_vol) sell, sum(unclassified_vol) uncl
                      FROM galadriel.footprint_1m WHERE session_date = %s GROUP BY bar_ts) f ON f.bar_ts = c.ts
           WHERE c.instrument = %s AND c.session_date = %s
           ORDER BY c.ts""",
        (day, FUT, day),
    ).fetchall()
    out_bars = []
    for ts, o, h, lo, c, v, _st, _lot, src, buy, sell, uncl in bars:
        tot = None if buy is None else float(buy) + float(sell) + float(uncl)
        out_bars.append(
            {
                "t": ts.isoformat(),
                "o": _f(o),
                "h": _f(h),
                "l": _f(lo),
                "c": _f(c),
                "v": _f(v),
                "delta": None if buy is None else float(buy) - float(sell),
                "uncl": None if not tot else round(float(uncl) / tot, 4),
                "src": src,
            }
        )
    cols = ["session_date", "session_type", "vwap", "vwap_stddev", "poc", "poc_strength", "vah", "val", "shape",
            "high", "low", "close", "total_volume", "tier", "lot_size"]  # fmt: skip
    rows = conn.execute(
        f"SELECT {', '.join(cols)} FROM galadriel.session_indicators "  # noqa: S608 - fixed column list
        "WHERE session_date <= %s ORDER BY session_date DESC LIMIT 6",
        (day,),
    ).fetchall()
    ind = [
        {
            k: (_f(v) if k not in ("session_date", "session_type", "shape", "tier") else v)
            for k, v in zip(cols, r, strict=True)
        }
        for r in rows
    ]
    today_ind = ind[0] if ind and ind[0]["session_date"] == day else None
    prof = conn.execute(
        "SELECT price_low, buy_vol, sell_vol, uncl_vol FROM galadriel.profile_buckets WHERE session_date = %s "
        "ORDER BY price_low",
        (day,),
    ).fetchall()
    npocs = conn.execute(
        "SELECT origin_date, price FROM galadriel.naked_pocs WHERE status = 'NAKED' ORDER BY origin_date DESC LIMIT 10"
    ).fetchall()
    snap = conn.execute(
        "SELECT max(snapshot_ts) FROM galadriel.option_chain_snapshots WHERE snapshot_ts::date = %s", (day,)
    ).fetchone()
    chain: list[dict[str, Any]] = []
    if snap and snap[0]:
        for r in conn.execute(
            """SELECT expiry, strike, option_type, ltp, bid, ask, volume, oi, oi_change, iv, delta, gamma, theta, vega
               FROM galadriel.option_chain_snapshots WHERE snapshot_ts = %s ORDER BY expiry, strike, option_type""",
            (snap[0],),
        ).fetchall():
            keys = (
                "expiry",
                "strike",
                "type",
                "ltp",
                "bid",
                "ask",
                "volume",
                "oi",
                "oi_change",
                "iv",
                "delta",
                "gamma",
                "theta",
                "vega",
            )
            chain.append({k: (_f(v) if k not in ("expiry", "type") else str(v)) for k, v in zip(keys, r, strict=True)})
    events = conn.execute(
        "SELECT trade_id, mode, seq, event, ts, price, lots, stop, target, description FROM galadriel.trade_events "
        "WHERE ts::date = %s ORDER BY ts",
        (day,),
    ).fetchall()
    research = conn.execute(
        """SELECT DISTINCT ON (test_id) test_id, run_at, sessions, verdict, window_from, window_to
           FROM galadriel.retrospective_results ORDER BY test_id, run_at DESC"""
    ).fetchall()
    return {
        "session": {
            "date": day.isoformat(),
            "type": bars[0][6] if bars else None,
            "lot_size": bars[0][7] if bars else None,
        },
        "bars": out_bars,
        "indicators": today_ind and {k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in today_ind.items()},
        "previous": [{k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in r.items()} for r in ind[1:]],
        "profile": [{"price": _f(p), "buy": _f(b), "sell": _f(s), "uncl": _f(u)} for p, b, s, u in prof],
        "naked_pocs": [{"origin": o.isoformat(), "price": _f(p)} for o, p in npocs],
        "options": {"snapshot_ts": snap[0].isoformat() if snap and snap[0] else None, "rows": chain},
        "journal": [
            {
                "trade_id": t,
                "mode": m,
                "seq": q,
                "event": e,
                "ts": ts.isoformat(),
                "price": _f(p),
                "lots": lots,
                "stop": _f(st),
                "target": _f(tg),
                "description": d,
            }
            for t, m, q, e, ts, p, lots, st, tg, d in events
        ],
        "research": [
            {
                "test": t,
                "run_at": r.isoformat(),
                "sessions": n,
                "verdict": v,
                "window": [a.isoformat() if a else None, b.isoformat() if b else None],
            }
            for t, r, n, v, a, b in research
        ],
    }
