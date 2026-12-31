"""Post-session store for the swing watchlist (owner 2026-12-21 13:55; engine/plumbing/swing_store.py).

    tools/swing_archive.py [--day YYYY-MM-DD] [--no-replay] [--no-history]

Run by ops/postsession.sh every trading day. Steps, each independent (one failing never stops the others):

1. replay the day's recording: per stock future its order flow per minute and its order-book day summary;
2. the recorded stock option-chain polls → one snapshot per 5 minutes per stock (every poll stays in the recording);
3. candles from the history API (futures and cash, 1-minute and daily; a first run backfills 90 days of minutes
   and 400 days of daily bars; later runs fetch only what is missing) — refused 08:45–15:45 on weekdays;
4. each stock's liquidity grade for the day;
5. each stock's levels for the next session (swing_level_ledger), graded later by tools/swing_level_grade.py.

Uses ENGINE_DSN and the dashboard's Fyers token. Idempotent: a re-run rewrites the day's summaries and adds nothing
twice."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psycopg

from engine.plumbing import swing_store as ss
from engine.plumbing.clock import ist_now
from engine.plumbing.paths import recordings_dir
from engine.plumbing.recorder import Kind, read_stream
from engine.plumbing.watchlist import is_index
from shared.config import startup

MIN_BACKFILL_DAYS, DAILY_BACKFILL_DAYS = 90, 400

INDEX_VOLUME_SQL = (
    "UPDATE galadriel.swing_candles e SET volume = f.volume FROM galadriel.swing_candles f "
    "WHERE e.underlying = %s AND e.kind = 'EQ' AND f.underlying = e.underlying AND f.kind = 'FUT' "
    "AND f.tf = e.tf AND f.ts = e.ts AND coalesce(e.volume, 0) = 0 AND coalesce(f.volume, 0) > 0"
)


def stored_symbol(conn: Any, name: str, tf: str) -> str | None:
    """The contract of an index entry's latest stored future bar (NIFTYFUT: the current month's, owner 2027-01-01)."""
    r = conn.execute(
        "SELECT symbol FROM galadriel.swing_candles WHERE underlying = %s AND kind = 'FUT' AND tf = %s "
        "ORDER BY ts DESC LIMIT 1",
        (name, tf),
    ).fetchone()
    return str(r[0]) if r else None


def index_volume(conn: Any, name: str) -> int:
    """An index's stored candles get the future's volume at the same minute / day (rows updated)."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(INDEX_VOLUME_SQL, (name,))
        return int(cur.rowcount or 0)


def _watch(session: Path | None, cfg: Any) -> list[dict[str, Any]]:
    """The watchlist as the recorder resolved it (session META), else the config names (cash lines only)."""
    if session is not None and (session / "data.galrec").exists():
        last = None
        for rec in read_stream(session / "data.galrec"):
            if rec.kind is Kind.META:
                m = rec.json()
                if "watchlist" in m:
                    last = m
        if last is not None:
            got = [dict(w) for w in last["watchlist"]]
            names = {str(w["name"]) for w in got}
            missing = [n for n in _names(cfg) if n not in names]
            if not missing:
                return got  # a recording made before WATCHLIST_EXTRA lists Tier A only: the rest come from the master
    try:  # no recording with the watchlist yet: read the symbol master as the recorder would
        import requests  # noqa: PLC0415

        from engine.plumbing.symbols import CM_URL, FO_URL, SymbolMaster, parse_master  # noqa: PLC0415
        from engine.plumbing.watchlist import resolve  # noqa: PLC0415

        insts = []
        for url in (FO_URL, CM_URL):
            r = requests.get(url, timeout=60)
            r.raise_for_status()
            insts += parse_master(r.text)
        a_names = {str(n).upper() for n in cfg.system.WATCHLIST}
        return [{**i.meta(), "tier": "A" if i.name in a_names else "B"}
                for i in resolve(SymbolMaster(insts), _names(cfg), ist_now().date())]  # fmt: skip
    except Exception:  # offline: cash lines only
        from engine.plumbing.watchlist import cash_symbol  # noqa: PLC0415

        return [{"name": n, "fut": None, "eq": cash_symbol(n)} for n in _names(cfg)]


def _names(cfg: Any) -> list[str]:
    """Tier A (WATCHLIST) then Tier B (WATCHLIST_EXTRA), each name once."""
    out = [str(n).upper() for n in cfg.system.WATCHLIST]
    return out + [n for n in (str(x).upper() for x in getattr(cfg.system, "WATCHLIST_EXTRA", []) or []) if n not in out]


def _hours(session: Path) -> tuple[dt.time, dt.time]:
    from tools.ob_replay import _hours as h  # noqa: PLC0415
    from tools.ob_replay import _meta  # noqa: PLC0415

    return h(_meta(session), None)


def replay(conn: Any, cfg: Any, session: Path, watch: list[dict[str, Any]], day: dt.date) -> dict[str, Any]:
    t_open, t_close = _hours(session)
    tier_a = [w for w in watch if w.get("fut") and w.get("tier", "A") == "A"]
    tier_b = [w for w in watch if w.get("fut") and w.get("tier") == "B"]
    res = ss.replay_watchlist(session, tier_a, cfg, t_open, t_close)
    # Tier B (no TBT): order flow from the data socket's prints and best bid / ask
    res_b = ss.replay_l1(session, tier_b, t_open, t_close) if tier_b else {}
    out = {}
    for name, r in [*res.items(), *res_b.items()]:
        rows = ss.flow_rows_l1(name, r, day) if name in res_b else ss.flow_rows(name, r, day)
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany(ss.FLOW_SQL, rows)
            cur.execute(ss.OB_SQL, (name, day, r["symbol"], json.dumps(r["summary"], default=str),
                                    json.dumps(r["quality"], default=str)))  # fmt: skip
        out[name] = {"minutes": len(rows), "samples": r["summary"]["samples"]}
    return out


def chains(conn: Any, session: Path, day: dt.date) -> dict[str, int]:
    p = session / "chain_sw.galrec"
    if not p.exists():
        return {}
    objs = ((r.local_ns, r.json()) for r in read_stream(p) if r.kind is Kind.JSON)
    rows = ss.chain_rows(objs, day)
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(ss.CHAIN_SQL, rows)
    per: dict[str, int] = {}
    for r in rows:
        per[r[0]] = per.get(r[0], 0) + 1
    return per


PACE_MIN = 1.0  # a paced in-session backfill: at most one history request a second


def history(conn: Any, cfg: Any, watch: list[dict[str, Any]], day: dt.date, pace: float = 0.0) -> dict[str, Any]:
    """``pace`` > 0 (seconds per request, ≥ PACE_MIN): allowed in the market window — the recorder already uses
    most of Prime's 500/min, so a paced backfill adds at most 60 requests a minute (owner 2026-12-23 11:59)."""
    from engine.plumbing.backfill_jobs import _market_window  # noqa: PLC0415

    if pace <= 0 and (why := _market_window()) is not None:
        return {"skipped": why}
    pace = max(pace, PACE_MIN) if pace > 0 else 0.0
    client = ss.history_client(cfg, paced=pace > 0)
    out: dict[str, Any] = {}
    for w in watch:
        name, got = str(w["name"]), dict[str, Any]()
        for kind, sym in (("FUT", w.get("fut")), ("EQ", w.get("eq"))):
            if not sym:
                continue
            for tf, res, back in (("1m", "1", MIN_BACKFILL_DAYS), ("1d", "D", DAILY_BACKFILL_DAYS)):
                last = ss.last_candle(conn, name, kind, tf)
                start = day - dt.timedelta(days=back) if last is None else last.date()
                if kind == "FUT" and is_index(name) and stored_symbol(conn, name, tf) not in (None, str(sym)):
                    start = day - dt.timedelta(days=back)  # the month rolled: the new contract's whole history
                if kind == "FUT" and tf == "1m" and w.get("expiry"):
                    start = max(start, day - dt.timedelta(days=MIN_BACKFILL_DAYS))
                n0 = client.requests
                try:
                    cs = client.candles(str(sym), res, start, day, f"swing {name} {kind} {tf}", oi=kind == "FUT")
                except Exception as exc:  # one stock's failure is reported, the rest continue
                    time.sleep(pace * max(1, client.requests - n0))
                    got[f"{kind}_{tf}"] = f"error: {exc!r}"[:200]
                    continue
                time.sleep(pace * max(1, client.requests - n0))
                rows = ss.candle_rows(name, kind, tf, str(sym), cs)
                with conn.transaction(), conn.cursor() as cur:
                    cur.executemany(ss.CANDLE_SQL, rows)
                got[f"{kind}_{tf}"] = len(rows)
        if is_index(name):  # an index trades no volume: its candles take its future's (VWAP, profiles, RVOL)
            got["index_volume"] = index_volume(conn, name)
        out[name] = got
    out["requests"] = client.requests
    return out


def grades(conn: Any, day: dt.date, watch: list[dict[str, Any]]) -> dict[str, str]:
    out = {}
    for w in watch:
        name = str(w["name"])
        r = conn.execute("SELECT summary FROM galadriel.swing_ob_daily WHERE underlying = %s AND session_date = %s",
                         (name, day)).fetchone()  # fmt: skip
        s = (r[0] if r else None) or {}
        turnover = ss.day_turnover(conn, name, day)
        if turnover is None and not s:
            continue
        px = conn.execute(
            "SELECT close FROM galadriel.swing_candles WHERE underlying = %s AND kind = 'FUT' AND tf = '1m' "
            "ORDER BY ts DESC LIMIT 1",
            (name,),
        ).fetchone()
        g, m = ss.liquidity(turnover, s.get("spread_ticks_median"), s.get("depth5_value_median"), w.get("tick"),
                            float(px[0]) if px else None)  # fmt: skip
        conn.execute(ss.LIQ_SQL, (name, day, g, json.dumps(m, default=str)))
        out[name] = g
    return out


LEDGER_SQL = (
    "INSERT INTO galadriel.swing_level_ledger (underlying, session_date, tier, data_tier, last, atr, levels) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (underlying, session_date) DO UPDATE SET tier = EXCLUDED.tier, "
    "data_tier = EXCLUDED.data_tier, last = EXCLUDED.last, atr = EXCLUDED.atr, levels = EXCLUDED.levels, "
    "created_at = now()"
)


def ledger(conn: Any, day: dt.date, watch: list[dict[str, Any]]) -> dict[str, Any]:
    """Every stock's levels for the next session as the engine plots them, kept for grading (owner 2026-12-23)."""
    from engine.plumbing.paths import state_dir  # noqa: PLC0415
    from engine.plumbing.swing_view import levels  # noqa: PLC0415

    out: dict[str, Any] = {}
    for w in watch:
        name = str(w["name"])
        try:
            lv = levels(conn, state_dir(), name)
        except Exception as exc:  # one stock's failure is reported, the rest continue
            out[name] = f"error: {exc!r}"[:120]
            continue
        if not lv.get("levels"):
            continue
        conn.execute(LEDGER_SQL, (name, day, w.get("tier", "A"), lv.get("data_tier"), lv.get("last"), lv.get("atr"),
                                  json.dumps(lv["levels"], default=str)))  # fmt: skip
        out[name] = len(lv["levels"])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", type=dt.date.fromisoformat, default=ist_now().date())
    ap.add_argument("--no-replay", action="store_true")
    ap.add_argument("--no-history", action="store_true")
    ap.add_argument("--names", default="", help="comma-separated stocks only (default: the whole watchlist)")
    ap.add_argument(
        "--pace",
        type=float,
        default=0.0,
        help=f"history: seconds per request (≥ {PACE_MIN}); allows a backfill in the market window",
    )
    a = ap.parse_args()
    cfg = startup()
    session: Path | None = recordings_dir() / a.day.isoformat()
    if session is not None and not session.exists():
        session = None
    watch = _watch(session, cfg)
    if a.names:
        only = {n.strip().upper() for n in a.names.split(",") if n.strip()}
        watch = [w for w in watch if str(w["name"]).upper() in only]
    report: dict[str, Any] = {"day": a.day.isoformat(), "stocks": [w["name"] for w in watch]}
    with psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True, connect_timeout=10) as conn:
        steps: list[tuple[str, Any]] = []
        if session is not None and not a.no_replay:
            steps.append(("replay", lambda: replay(conn, cfg, session, watch, a.day)))
        if session is not None:
            steps.append(("chains", lambda: chains(conn, session, a.day)))
        if not a.no_history:
            steps.append(("history", lambda: history(conn, cfg, watch, a.day, a.pace)))
        steps.append(("liquidity", lambda: grades(conn, a.day, watch)))
        steps.append(("ledger", lambda: ledger(conn, a.day, watch)))
        for name, fn in steps:
            t0 = time.monotonic()
            try:
                report[name] = fn()
            except Exception as exc:  # each step is independent
                report[name] = {"error": repr(exc)[:300]}
            report[f"{name}_sec"] = round(time.monotonic() - t0, 1)
    print(json.dumps(report, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
