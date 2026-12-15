"""The Strategy tester page's data (owner 2026-12-15 07:46): every strategy with its history test (edge lab), its live
per-strategy paper ledger, its main-book use, the 0–10 rating meter and the keep / eliminate verdict
(agents/strategy_rating.py), plus the options view's scored direction calls. Read-only."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any

import psycopg

from agents.options_score import summarize as options_summary
from agents.strategy_rating import (
    EVALUATION_END,
    PERIODS,
    catalogue,
    live_stats,
    rate,
)

__all__ = ["strategy_tester"]

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
LAB_KEEP = ("n", "wins", "losses", "win_rate", "loss_rate", "avg", "net", "pf", "t", "dsr", "max_dd", "periods",
            "by_year", "max_year_share", "stability", "pbo", "exits", "avg_premium", "avg_hold_min", "avg_pts",
            "sessions", "data_to", "method", "filter", "skipped", "assumptions", "last_trades")  # fmt: skip


def _rows(conn: psycopg.Connection[Any], sql: str, args: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    try:
        return list(conn.execute(sql, args).fetchall())
    except psycopg.errors.UndefinedTable:  # before migration 0029
        if not conn.autocommit:
            conn.rollback()
        return []


def strategy_tester(conn: psycopg.Connection[Any], today: dt.date | None = None) -> dict[str, Any]:
    today = today or dt.datetime.now(IST).date()
    lab: dict[str, dict[str, Any]] = {}
    for sid, ts, status, summary, err in _rows(
        conn,
        "SELECT DISTINCT ON (strategy) strategy, ts, status, summary, error FROM galadriel.edge_lab_runs "
        "WHERE status <> 'SKIPPED' ORDER BY strategy, ts DESC",
    ):
        s = dict(summary or {})
        lab[str(sid)] = {"ts": ts, "status": status, "error": err, **{k: s.get(k) for k in LAB_KEEP}}
    closed: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sid, ts, pnl, agreed, gates, reason in _rows(
        conn,
        "SELECT strategy, ts, net_pnl, options_agreed, gates, exit_reason FROM galadriel.strategy_ledger_trades "
        "WHERE kind = 'CLOSE' ORDER BY ts",
    ):
        closed[str(sid)].append({"ts": ts, "pnl": None if pnl is None else float(pnl), "options_agreed": agreed,
                                 "gates": list(gates or []), "exit": reason})  # fmt: skip
    open_pos: dict[str, dict[str, Any]] = {}
    for sid, ts, side, entry in _rows(
        conn,
        "SELECT o.strategy, o.ts, o.side, o.entry_premium FROM galadriel.strategy_ledger_trades o "
        "WHERE o.kind = 'OPEN' AND NOT EXISTS (SELECT 1 FROM galadriel.strategy_ledger_trades c "
        "WHERE c.kind = 'CLOSE' AND c.trade_id = o.trade_id) AND o.session_date = %s",
        (today,),
    ):
        open_pos[str(sid)] = {"ts": ts, "side": side, "entry_premium": None if entry is None else float(entry)}
    main: dict[str, dict[str, Any]] = {}
    for sid, n, wins, net in _rows(
        conn,
        "SELECT strategy_id, count(*), count(*) FILTER (WHERE net_pnl > 0), sum(net_pnl) FROM galadriel.trade_log "
        "WHERE mode = 'PAPER' AND exit_ts IS NOT NULL GROUP BY strategy_id",
    ):
        main[str(sid)] = {"n": int(n), "wins": int(wins), "net": None if net is None else round(float(net), 2)}
    rows = []
    for c in catalogue():
        sid = c["id"]
        trades = closed.get(sid, [])
        ls = live_stats(trades)
        gated = [t for t in trades if t["gates"]]
        ls["with_gate"] = live_stats(gated) if gated else {"n": 0}
        ls["without_gate"] = live_stats([t for t in trades if not t["gates"]]) if gated else None
        h = lab.get(sid)
        r = rate(c["kind"], h if h and h.get("status") == "OK" else None, ls, today)
        rows.append({**c, "lab": h, "live": ls, "open": open_pos.get(sid), "main_book": main.get(sid, {"n": 0}),
                     "used": ls.get("n", 0) + int((main.get(sid) or {}).get("n") or 0), **r})  # fmt: skip
    opt_rows = [
        {
            "session_date": d,
            "signed": None if s is None else float(s),
            "hit_15": h15,
            "hit_30": h30,
            "ret_15_pts": None if r15 is None else float(r15),
            "ret_30_pts": None if r30 is None else float(r30),
            "features": f,
        }
        for d, s, h15, h30, r15, r30, f in _rows(
            conn,
            "SELECT session_date, signed, hit_15, hit_30, ret_15_pts, ret_30_pts, features "
            "FROM galadriel.options_call_scores WHERE session_date >= %s ORDER BY ts",
            (today - dt.timedelta(days=180),),
        )
    ]
    counts: dict[str, int] = defaultdict(int)
    for x in rows:
        counts[x["verdict"]] += 1
    return {
        "today": today, "evaluation_end": EVALUATION_END, "days_left": (EVALUATION_END - today).days,
        "periods": PERIODS, "strategies": rows, "verdicts": dict(counts), "options_view": options_summary(opt_rows),
        "lab_last_run": max((v["ts"] for v in lab.values() if v.get("ts")), default=None),
    }  # fmt: skip
