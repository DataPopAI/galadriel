"""Data for the Trading Journal and Risk & Settings pages (UI_SPEC §3, §6). Read-only except for the owner
actions, which enter the engine through the one command queue (SYSTEM_ARCHITECTURE §3.C.3; migration 0018).

Nothing here computes a desk value: the journal reads trade_log / trade_events / decision_log, and the risk
view reports the configured limits as the Risk desk derives them (``engine.risk``), never a re-implementation.
PAPER and LIVE are never summed (M28).
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
import statistics
from collections.abc import Mapping
from typing import Any

import psycopg

MODES = ("LIVE", "PAPER")
ACK_KEYS = ("LIVE_TRADING_ENABLED", "LIVE_UNCALIBRATED_ACK", "RISK_OVERRIDE_ACK", "AGENT_VETO_MODE")
HALT_KINDS = ("DAILY_LOSS", "GIVEBACK", "WEEKLY_LOSS", "CONSECUTIVE_LOSS", "ADVERSE_REGIME", "SCALPING_CHURN",
              "MONTHLY_LOSS", "MAX_DRAWDOWN", "NEGATIVE_EXPECTANCY", "RECONCILIATION_FAILED", "STOP_DIVERGENCE",
              "HARD_FLAT_BREACH", "CAPITAL_UNKNOWN")  # fmt: skip
Z95 = 1.959963984540054


class OwnerActionError(ValueError):
    """A refused owner action, with the reason shown on the page."""


def _f(v: Any) -> float | None:
    return None if v is None else float(v)


# --- journal (UI_SPEC §3, Memory §4.5A) -----------------------------------------------------------


def journal(conn: psycopg.Connection[Any], q: Mapping[str, str]) -> dict[str, Any]:
    """Trades with their event timelines, filtered; per-mode summary cards; refusals; the goal line."""
    where = ["true"]
    args: list[Any] = []
    mode = (q.get("mode") or "ALL").upper()
    if mode in MODES:
        where.append("t.mode = %s")
        args.append(mode)
    for key, col in (("from", "t.session_date >="), ("to", "t.session_date <=")):
        if q.get(key):
            where.append(f"{col} %s")
            args.append(dt.date.fromisoformat(q[key]))
    for key, col in (("strategy", "t.strategy_id"), ("type", "t.option_type::text"), ("trigger", "t.exit_trigger"),
                     ("session_type", "t.session_type"), ("fill_model", "t.fill_model")):  # fmt: skip
        if q.get(key):
            where.append(f"{col} = %s")
            args.append(q[key])
    if q.get("outcome") in {"WIN", "LOSS", "OPEN"}:
        where.append({"WIN": "t.net_pnl > 0", "LOSS": "t.net_pnl <= 0", "OPEN": "t.exit_ts IS NULL"}[q["outcome"]])
    if q.get("late_start") in {"true", "false"}:
        where.append("t.late_start = %s")
        args.append(q["late_start"] == "true")
    # the WHERE holds only fixed fragments; every value is a bound parameter
    sql = (
        "SELECT t.trade_id, t.mode, t.session_date, t.session_type, t.strategy_id, t.option_type::text, t.strike, "  # noqa: S608
        "t.expiry, t.lots, t.entry_ts, t.entry_price, t.exit_ts, t.exit_price, t.exit_trigger, t.net_pnl, "
        "t.r_multiple, t.fill_model, t.late_start, d.switch_position::text, r.entry_reason, r.scores_entry, "
        "COALESCE(d.scores->>'market_direction', d.scores->>'market_bias') "
        "FROM galadriel.trade_log t "
        "LEFT JOIN galadriel.decision_log d ON d.decision_id = t.decision_id "
        "LEFT JOIN galadriel.trade_reasons r ON r.trade_id = t.trade_id AND r.mode = t.mode "
        f"WHERE {' AND '.join(where)} ORDER BY t.entry_ts DESC LIMIT 500"
    )
    rows = conn.execute(sql, args).fetchall()
    ids = [(r[0], r[1]) for r in rows]
    ev: dict[tuple[str, str], list[dict[str, Any]]] = {}
    if ids:
        for tid, m, seq, event, ts, price, lots, stop, target, desc in conn.execute(
            "SELECT trade_id, mode::text, seq, event, ts, price, lots, stop, target, description "
            "FROM galadriel.trade_events "
            "WHERE (trade_id, mode::text) IN (SELECT * FROM unnest(%s::text[], %s::text[])) "
            "ORDER BY trade_id, seq",
            ([i[0] for i in ids], [str(i[1]) for i in ids]),
        ).fetchall():
            ev.setdefault((tid, m), []).append({"seq": seq, "event": event, "ts": ts.isoformat(), "price": _f(price),
                                                "lots": lots, "stop": _f(stop), "target": _f(target),
                                                "description": desc})  # fmt: skip
    trades = [
        {"trade_id": r[0], "mode": str(r[1]), "session_date": r[2].isoformat(), "session_type": r[3],
         "strategy_id": r[4], "type": r[5], "strike": _f(r[6]), "expiry": r[7].isoformat(), "lots": r[8],
         "entry_ts": r[9].isoformat(), "entry_price": _f(r[10]), "exit_ts": r[11] and r[11].isoformat(),
         "exit_price": _f(r[12]), "exit_trigger": r[13], "net_pnl": _f(r[14]), "r": _f(r[15]), "fill_model": r[16],
         "late_start": r[17], "switch_position": r[18], "entry_reason": r[19], "scores": r[20],
         "market_direction": r[21], "events": ev.get((r[0], str(r[1])), []), **_stops(ev.get((r[0], str(r[1])), []))}
        for r in rows
    ]  # fmt: skip
    return {"trades": trades, "summary": {m: summary(conn, m, q) for m in MODES}, "goal": goal_line(conn),
            "totals": {m: totals(conn, m, q) for m in MODES}}  # fmt: skip


def _stops(events: list[dict[str, Any]]) -> dict[str, Any]:
    """The stop at entry and, when it moved, where it ended (trailing / protective moves) — from the event timeline."""
    st = [e["stop"] for e in events if e.get("stop") is not None]
    if not st:
        return {"stop_initial": None, "stop_trailed": None, "stop_moves": 0}
    moves = sum(1 for a, b in itertools.pairwise(st) if abs(float(b) - float(a)) > 1e-9)
    return {"stop_initial": st[0], "stop_trailed": st[-1] if moves else None, "stop_moves": moves}


def totals(conn: psycopg.Connection[Any], mode: str, q: Mapping[str, str]) -> dict[str, Any]:
    """Owner 2026-12-14 10:55: net P&L and winning / losing trade counts for the selected month and overall (since the
    first journalled trade of the mode — paper trading's start). Closed trades only; never summed across modes."""

    def agg(lo: dt.date | None, hi: dt.date | None) -> dict[str, Any]:
        r = conn.execute(
            "SELECT count(*) FILTER (WHERE exit_ts IS NOT NULL), coalesce(sum(net_pnl) FILTER (WHERE exit_ts IS NOT "
            "NULL), 0), count(*) FILTER (WHERE exit_ts IS NOT NULL AND net_pnl > 0), count(*) FILTER (WHERE exit_ts "
            "IS NOT NULL AND net_pnl <= 0), count(*) FILTER (WHERE exit_ts IS NULL), min(session_date) "
            "FROM galadriel.trade_log WHERE mode = %s AND session_date BETWEEN %s AND %s",
            (mode, lo or dt.date(2000, 1, 1), hi or dt.date(2100, 1, 1)),
        ).fetchone()
        n, net, w, lo_, open_, first = r if r else (0, 0, 0, 0, 0, None)
        return {"closed": int(n), "net_pnl": float(net), "wins": int(w), "losses": int(lo_), "open": int(open_),
                "since": first.isoformat() if first else None}  # fmt: skip

    lo = dt.date.fromisoformat(q["from"]) if q.get("from") else None
    hi = dt.date.fromisoformat(q["to"]) if q.get("to") else None
    return {"period": agg(lo, hi), "overall": agg(None, None)}


def summary(conn: psycopg.Connection[Any], mode: str, q: Mapping[str, str]) -> dict[str, Any]:
    """One mode's card: closed trades, win rate, expectancy in R with its 95% interval, net P&L, max drawdown
    of the cumulative net P&L, refusals. Never summed across modes."""
    lo = dt.date.fromisoformat(q["from"]) if q.get("from") else dt.date(2000, 1, 1)
    hi = dt.date.fromisoformat(q["to"]) if q.get("to") else dt.date(2100, 1, 1)
    rs = conn.execute(
        "SELECT net_pnl, r_multiple FROM galadriel.trade_log WHERE mode = %s AND exit_ts IS NOT NULL "
        "AND session_date BETWEEN %s AND %s ORDER BY exit_ts",
        (mode, lo, hi),
    ).fetchall()
    refusals = conn.execute(
        "SELECT count(*) FROM galadriel.decision_log WHERE effective_mode = %s AND action = 'REFUSE' "
        "AND session_date BETWEEN %s AND %s",
        (mode, lo, hi),
    ).fetchone()
    pnl = [float(p) for p, _ in rs if p is not None]
    rr = [float(r) for _, r in rs if r is not None]
    peak = cum = mdd = 0.0
    for p in pnl:
        cum += p
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
    ci = None
    if len(rr) >= 2:
        m, s = statistics.fmean(rr), statistics.stdev(rr)
        ci = [m - Z95 * s / math.sqrt(len(rr)), m + Z95 * s / math.sqrt(len(rr))]
    return {
        "trades": len(rs),
        "win_rate": (sum(1 for p in pnl if p > 0) / len(pnl)) if pnl else None,
        "expectancy_r": statistics.fmean(rr) if rr else None,
        "expectancy_r_ci95": ci,
        "net_pnl": sum(pnl) if pnl else 0.0,
        "max_drawdown": mdd,
        "refusals": int(refusals[0]) if refusals else 0,
    }


def goal_line(conn: psycopg.Connection[Any], today: dt.date | None = None) -> dict[str, Any] | None:
    """Risk §6.3 on the LIVE tab: realised LIVE P&L this month against the newest SET_GOAL for the month."""
    today = today or dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
    month = today.strftime("%Y-%m")
    g = conn.execute(
        "SELECT payload FROM galadriel.engine_commands WHERE command = 'SET_GOAL' AND payload->>'month' = %s "
        "ORDER BY id DESC LIMIT 1",
        (month,),
    ).fetchone()
    if not g:
        return None
    target = float(g[0].get("target_rupees") or 0)
    real = conn.execute(
        "SELECT coalesce(sum(net_pnl), 0) FROM galadriel.trade_log WHERE mode = 'LIVE' AND exit_ts IS NOT NULL "
        "AND to_char(session_date, 'YYYY-MM') = %s",
        (month,),
    ).fetchone()
    realised = float(real[0]) if real else 0.0
    return {"month": month, "label": g[0].get("label"), "target": target, "realised": realised,
            "progress": realised / target if target > 0 else None}  # fmt: skip


# --- risk & settings (UI_SPEC §6) ----------------------------------------------------------------


def risk_view(conn: psycopg.Connection[Any], cfg: Any, tg: Mapping[str, Any] | None) -> dict[str, Any]:
    """Limits as the Risk desk derives them for the PAPER ledger (live capital is read from the broker at
    START), the owner acknowledgements and goal, pending commands, Telegram and the full configuration."""
    from engine.risk.ledger import ledger_capital  # noqa: PLC0415
    from engine.risk.limits import loss_limits  # noqa: PLC0415

    r = cfg.risk
    cap = ledger_capital("PAPER", None, None, None, r).capital
    lim = None if cap is None else loss_limits(cap, cap, cap, r)
    acks: dict[str, Any] = {k: getattr(cfg.exe, k, getattr(r, k, None)) for k in ACK_KEYS}
    for key, val, ts in conn.execute(
        "SELECT DISTINCT ON (payload->>'key') payload->>'key', payload->'value', ts FROM galadriel.engine_commands "
        "WHERE command = 'ACK' ORDER BY payload->>'key', id DESC"
    ).fetchall():
        acks[str(key)] = {"value": val, "requested": ts.isoformat()}
    pending = [
        {"id": i, "ts": ts.isoformat(), "command": c, "source": s, "payload": p, "consumed": ct and ct.isoformat(),
         "result": res}
        for i, ts, c, s, p, ct, res in conn.execute(
            "SELECT id, ts, command, source, payload, consumed_ts, result FROM galadriel.engine_commands "
            "ORDER BY id DESC LIMIT 20"
        ).fetchall()
    ]  # fmt: skip
    ob = conn.execute(
        "SELECT count(*) FILTER (WHERE sent_ts IS NULL), max(sent_ts) FROM galadriel.telegram_outbox"
    ).fetchone()
    fails = [
        {"id": i, "category": c, "attempts": a, "error": e}
        for i, c, a, e in conn.execute(
            "SELECT id, category, attempts, last_error FROM galadriel.telegram_outbox WHERE last_error IS NOT NULL "
            "ORDER BY id DESC LIMIT 5"
        ).fetchall()
    ]
    groups: dict[str, list[dict[str, Any]]] = {}
    for desk in ("risk", "exe", "opt", "ob", "ind", "strat", "tg", "ui", "system"):
        sec = getattr(cfg, desk, None)
        if sec is None:
            continue
        groups[desk] = [{"key": k, "value": v} for k, v in sorted(sec.model_dump().items())]
    return {
        "capital": {"paper": cap, "live": "read from the broker at START (Risk §2.3)"},
        "sizing": {
            "policy": str(r.SIZING_POLICY),
            "max_trade_risk_pct": float(r.MAX_TRADE_RISK_PCT),
            "cash_reserve_pct": float(r.CASH_BUFFER_PCT),
        },
        "limits": None
        if lim is None
        else {
            "daily": lim.daily,
            "weekly": lim.weekly,
            "monthly": lim.monthly,
            "pcts": dict(lim.pcts),
            "max_drawdown_pct": float(r.MAX_TOLERABLE_DD),
            "flags": list(lim.flags),
        },
        "kill_switch": bool(r.KILL_SWITCH),
        "halts": "published by the trading engine while it runs",
        "acks": acks,
        "goal": goal_line(conn),
        "commands": pending,
        "telegram": {
            **(tg or {"running": False}),
            "backlog": int(ob[0]) if ob else 0,
            "last_sent": ob[1].isoformat() if ob and ob[1] else None,
            "failures": fails,
            "notify_paper": bool(cfg.tg.TG_NOTIFY_PAPER),
            "notify_stop_moves": bool(cfg.tg.TG_NOTIFY_STOP_MOVES),
        },
        "config": {"hash": cfg.config_hash, "groups": groups},
    }


def owner_action(conn: psycopg.Connection[Any], body: Mapping[str, Any]) -> int:
    """Validate and queue one owner action (UI_SPEC §6). Confirmation is required for every action."""
    action = str(body.get("action", "")).upper()
    if body.get("confirm") is not True:
        raise OwnerActionError("every owner action needs confirm: true")
    payload: dict[str, Any]
    reason: str | None = None
    if action == "CLEAR_KILL_SWITCH":
        payload = {}
    elif action == "CLEAR_HALT":
        kind = str(body.get("kind", "")).upper()
        reason = str(body.get("reason") or "").strip()
        if kind not in HALT_KINDS:
            raise OwnerActionError(f"unknown halt {kind!r}")
        if len(reason) < 5:
            raise OwnerActionError("clearing a halt needs a reason (it is logged)")
        payload = {"kind": kind, "reason": reason}
    elif action == "SET_GOAL":
        month = str(body.get("month", ""))
        try:
            dt.date.fromisoformat(f"{month}-01")
            target = float(body.get("target_rupees") or 0)
        except (ValueError, TypeError) as exc:
            raise OwnerActionError("goal needs month YYYY-MM and target_rupees") from exc
        if target <= 0:
            raise OwnerActionError("target must be positive")
        payload = {"month": month, "target_rupees": target, "label": str(body.get("label") or "")[:80]}
    elif action == "ACK":
        key = str(body.get("key", ""))
        if key not in ACK_KEYS:
            raise OwnerActionError(f"unknown acknowledgement {key!r}")
        value = body.get("value")
        if key == "AGENT_VETO_MODE":
            if value not in {"SHADOW", "ACTIVE", "OFF"}:
                raise OwnerActionError("AGENT_VETO_MODE is SHADOW, ACTIVE or OFF")
        elif not isinstance(value, bool):
            raise OwnerActionError(f"{key} is true or false")
        if key == "LIVE_TRADING_ENABLED" and value is True:
            raise OwnerActionError("refused: this build is PAPER only until the Phase 13.3 go-live checklist")
        payload = {"key": key, "value": value}
    else:
        raise OwnerActionError(f"unknown action {action!r}")
    from psycopg.types.json import Jsonb  # noqa: PLC0415

    row = conn.execute(
        "INSERT INTO galadriel.engine_commands (command, source, reason, payload) VALUES (%s, 'DASHBOARD', %s, %s) "
        "RETURNING id",
        (action, reason, Jsonb(payload)),
    ).fetchone()
    return int(row[0]) if row else 0


def telegram_test(conn: psycopg.Connection[Any], now: dt.datetime) -> int | None:
    """Risk & Settings 'Send test message' — through the outbox like every other message (TG §5)."""
    from gateway.telegram.outbox import Outbox  # noqa: PLC0415

    return Outbox(conn, 0.0).enqueue(
        "UPDATE", f"Test message from Galadriel at {now:%H:%M:%S} IST — Telegram is working."
    )


# --- IT Desk (UI_SPEC §5) -------------------------------------------------------------------------


def it_desk(conn: psycopg.Connection[Any] | None, now: dt.datetime) -> dict[str, Any]:
    """Feeds from the recorder's own per-minute health record, the live view's status, data maturity
    (read, not recounted) and the error log. Nothing simulated: a missing source is reported missing."""
    from engine.plumbing.live_view import read_live_view  # noqa: PLC0415
    from engine.plumbing.paths import recordings_dir  # noqa: PLC0415
    from engine.plumbing.recorder import Kind, read_stream  # noqa: PLC0415

    health = None
    hp = recordings_dir() / now.date().isoformat() / "health.galrec"
    if hp.exists():
        last = None
        for r in read_stream(hp):
            if r.kind is Kind.JSON:
                last = r
        if last is not None:
            health = {"age_sec": round(now.timestamp() - last.local_ns / 1e9, 1), **last.json()}
    lv = read_live_view(now, max_age_sec=None)  # any age today: a frozen view shows how far behind it is
    out: dict[str, Any] = {
        "recorder_health": health,
        "live_view": None if lv is None else lv.get("live"),
        "maturity": [],
        "errors": [],
    }
    if conn is not None:
        out["maturity"] = [
            {"feature": f, "min": m, "have": h, "status": st, "blocks": b}
            for f, m, h, st, b in conn.execute(
                "SELECT feature, min_sessions, have_sessions, status, blocks FROM galadriel.data_maturity "
                "ORDER BY (status = 'READY'), feature"
            ).fetchall()
        ]
        out["errors"] = [
            {"ts": ts.isoformat(), "mode": str(m), "category": c, "severity": sv, "message": msg}
            for ts, m, c, sv, msg in conn.execute(
                "SELECT ts, mode, category, severity, message FROM galadriel.terminal_log "
                "WHERE severity IN ('RED', 'ERROR', 'CRITICAL') ORDER BY ts DESC LIMIT 50"
            ).fetchall()
        ]
    return out
