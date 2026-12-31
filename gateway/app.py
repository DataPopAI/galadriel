"""UI gateway (BUILD_PLAN 4.1, 11.1; SYSTEM_ARCHITECTURE §3.C; TELEGRAM_SPEC §5).

    uv run uvicorn gateway.app:app --host 127.0.0.1 --port 8000      (Caddy terminates TLS in front)

A separate, lower-priority process from the engine. It reads the engine's latest-value buffer and never
writes to anything the engine waits on. Routes:

* ``/login`` (server page), ``/api/login``, ``/api/logout`` — single owner, password + TOTP, signed cookie;
* ``/api/state`` and the ``/ws`` stream — the newest coalesced frame every ``UI_PUBLISH_MS``;
* ``/api/heartbeat`` — the app shell's Web Worker beat (Execution §6.2B.6), a file touch the engine reads;
* ``/api/command`` — START / STOP (STOP needs ``confirm: true``) into ``engine_commands``;
* ``/fyers/login`` (behind the login once it is configured) and ``/fyers/callback`` (state-checked);
* ``/health``; the built web app (``web/dist``) at ``/``.

The Telegram bot runs in this process (off when its secrets are absent).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
import html
import json
import logging
import os
import re
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psycopg
from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from engine.plumbing.fyers_auth import AuthError, LoginState, TokenStore, exchange_auth_code, login_url
from engine.plumbing.latest import read_latest
from engine.plumbing.paths import refresh_path, state_dir, token_path
from gateway import auth

log = logging.getLogger("galadriel.gateway")

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
WEB_DIST = Path(__file__).resolve().parents[1] / "web" / "dist"
LATEST_MAX_AGE_SEC = 30.0
_guard = auth.LoginGuard()
_tg_state: dict[str, Any] = {"running": False}


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Telegram runs in this process (TELEGRAM_SPEC §5); off when its secrets are absent (logged)."""
    svc = None
    if os.environ.get("GALADRIEL_TELEGRAM_OFF") != "1":
        from gateway.telegram.service import from_env  # noqa: PLC0415 - only the deployed gateway needs it
        from shared.config import startup  # noqa: PLC0415

        svc = from_env(startup())
        if svc is not None:
            svc.start()
    _tg_state["running"] = svc is not None
    if os.environ.get("GALADRIEL_SWING_REFRESH_OFF") != "1":
        _swing_refresher()
    yield
    _swing_stop.set()
    if svc is not None:
        svc.stop.set()


app = FastAPI(title="Galadriel gateway", docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)
_states = LoginState()


def _env(name: str) -> str:
    v = os.environ.get(name, "")
    if not v:
        raise AuthError(f"{name} missing from the environment")
    return v


def _login_configured() -> bool:
    return bool(os.environ.get("DASHBOARD_PASSWORD_HASH") and os.environ.get("DASHBOARD_TOTP_SECRET"))


def _authed(request: Request | WebSocket) -> bool:
    if not _login_configured():
        return False
    return auth.verify_session(os.environ.get("DASHBOARD_LOGIN_SECRET", ""), request.cookies.get(auth.COOKIE))


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        f"<title>{html.escape(title)}</title>"
        "<body style='font-family:system-ui;max-width:36rem;margin:3rem auto;padding:0 1rem'>"
        f"<h2>{html.escape(title)}</h2><p>{html.escape(body)}</p></body>"
    )
    return HTMLResponse(doc, status_code=status, headers={"Cache-Control": "no-store"})


def _unauth() -> JSONResponse:
    return JSONResponse({"error": "login required"}, status_code=401, headers={"Cache-Control": "no-store"})


def _token_today(now: dt.datetime) -> dict[str, Any]:
    rec = TokenStore(token_path(), os.environ.get("DASHBOARD_LOGIN_SECRET", "x" * 32)).load()
    if rec is None:
        return {"connected": False}
    issued = dt.datetime.fromtimestamp(rec.issued_at_ns / 1e9, IST)
    flat = dt.datetime.combine(now.date(), dt.time(15, 45), IST)
    return {
        "connected": now < rec.expires_at,
        "issued": str(rec.issued_date_ist),
        "issued_at": issued.isoformat(timespec="seconds"),
        "valid_until": rec.expires_at.isoformat(),
        "app": rec.app_id[:4] + "…" + rec.app_id[-3:] if len(rec.app_id) > 8 else "…",  # masked
        "profile": rec.profile,
        # Execution §6.2B.1.1 step 1: START needs a token valid through 15:45 today
        "start_ok": now < rec.expires_at and rec.expires_at > flat,
        "minutes_left": max(0, int((rec.expires_at - now).total_seconds() // 60)),
        # automatic daily renewal (fyers_auth.refresh_access): the 15-day refresh token and whether the
        # owner has put FYERS_PIN in /etc/galadriel/env (its presence only; the value never leaves the env)
        "refresh_valid_until": None if rec.refresh_expires_at is None else rec.refresh_expires_at.isoformat(),
        "refresh_days_left": None
        if rec.refresh_expires_at is None
        else round((rec.refresh_expires_at - now).total_seconds() / 86400, 1),
        "auto_renew": bool(rec.refresh_token) and bool(os.environ.get("FYERS_PIN")),
        "pin_configured": bool(os.environ.get("FYERS_PIN")),
    }


def frame(now: dt.datetime) -> dict[str, Any]:
    """One coalesced display frame: the engine snapshot (or null), recorder and Fyers status, the clock."""
    from gateway.telegram.service import recorder_status  # noqa: PLC0415

    return {
        "ts": now.isoformat(timespec="seconds"),
        "engine": read_latest(LATEST_MAX_AGE_SEC, now),
        "recorder": recorder_status(now),
        "fyers": _token_today(now),
        "agents": agents_status(now),
        "data": data_status(now),
    }


@functools.lru_cache(maxsize=1)
def _market_hours() -> tuple[dt.time, dt.time]:
    """09:15-15:30: the F&O session the charts follow (CHAIN_POLL_WINDOW)."""
    from shared.config import startup  # noqa: PLC0415

    a, b = startup().opt.CHAIN_POLL_WINDOW
    return dt.time.fromisoformat(str(a)), dt.time.fromisoformat(str(b))


def _trading_day(d: dt.date) -> bool:
    return d.weekday() < 5


def data_status(now: dt.datetime) -> dict[str, Any]:
    """Market-data health for the top bar, the IT desk and every desk panel (owner 2026-12-04): the live
    view's status file when it is running; when it is not, in market hours, every desk is DATA UPDATE FAILED.
    ``lagging`` is the IT desk's data-lag error. ``refresh`` is the newest Refresh request and its result."""
    from engine.plumbing.live_view import DESKS, failed_desks, market_phase, read_live_status  # noqa: PLC0415

    t_open, t_close = _market_hours()
    phase = market_phase(now.time(), t_open, t_close) if _trading_day(now.date()) else "CLOSED"
    st = read_live_status(now)
    if st is not None:
        out: dict[str, Any] = {k: st.get(k) for k in ("status", "phase", "lag_sec", "backlog_sec",
                                                      "recording_age_sec", "data_ts", "desks")}  # fmt: skip
    elif phase == "OPEN":
        out = {"status": "STALLED", "phase": phase, "lag_sec": None, "backlog_sec": None, "recording_age_sec": None,
               "data_ts": None, "desks": failed_desks("live market view is not running")}  # fmt: skip
    else:
        why = "market closed" if phase == "CLOSED" else f"pre-open: market opens {t_open:%H:%M}"
        out = {"status": phase, "phase": phase, "lag_sec": None, "backlog_sec": None, "recording_age_sec": None,
               "data_ts": None, "desks": {d: {"ok": True, "age_sec": None, "reason": why} for d in DESKS}}  # fmt: skip
    out["lagging"] = out.get("phase") == "OPEN" and out.get("status") != "LIVE"
    out["failed"] = sorted(d for d, v in (out.get("desks") or {}).items() if not v.get("ok", True))
    out["refresh"] = {k: _read_json(refresh_path(k)) for k in ("request", "recorder", "services", "watchdog")}
    return out


def _read_json(p: Path) -> dict[str, Any] | None:
    try:
        v = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def _archived(conn: psycopg.Connection[Any], day: dt.date) -> bool:
    from gateway.eod import latest_session  # noqa: PLC0415

    try:
        return latest_session(conn) == day
    except psycopg.Error:
        return False


def live_body(now: dt.datetime) -> tuple[dict[str, Any] | None, str]:
    """Today's live view for /api/eod and its status. A view that stopped updating in market hours (the
    live service restarting / catching up, or not running) is served FROZEN and marked, never swapped for
    yesterday's archive and never replayed as live (owner 2026-12-04). After the close today's final view
    stays until the post-session archive of today exists (the caller decides). None: nothing today."""
    from engine.plumbing.live_view import failed_desks, read_live_view  # noqa: PLC0415

    v = read_live_view(now, max_age_sec=None)
    if v is None:
        return None, "NONE"
    ds = data_status(now)
    status = str(ds.get("status") or "STALLED")
    live = dict(v.get("live") or {})
    age = (now - dt.datetime.fromisoformat(str(live["ts"]))).total_seconds()
    if status in {"CATCHING_UP", "STALLED"} or (age > 30 and ds.get("phase") == "OPEN"):
        if status == "LIVE":
            status = "STALLED"
        live.update(status=status, desks=ds.get("desks") or failed_desks("live market view is not updating"),
                    frozen_since=live.get("ts"))  # fmt: skip
        opts = dict(v.get("options") or {})
        opts["stalled"] = True
        opts["stalled_reason"] = ((ds.get("desks") or {}).get("options") or {}).get("reason") or status
        v["options"] = opts
    v["live"] = live
    return v, status


def agents_status(now: dt.datetime) -> dict[str, Any] | None:
    """The trading engine is the AI agent service (galadriel-agents): its newest state, null when it has not
    written for 30 s (not running)."""
    try:
        v = json.loads((state_dir() / "agents" / "agents_view.json").read_text())
        age = (now - dt.datetime.fromisoformat(str(v["ts"]))).total_seconds()
    except (OSError, ValueError, KeyError):
        return None
    if age > 30:
        return None
    d = v.get("decision") or {}
    p = v.get("position")
    return {
        "ts": v["ts"], "rung": v.get("rung") or ("ARMED" if v.get("armed") else "STOPPED"),
        "armed": bool(v.get("armed")), "mode": v.get("mode", "PAPER"), "configured": v.get("configured"),
        "view_ok": v.get("view_ok"), "last_error": v.get("last_error"), "models": v.get("models"),
        "decision": d.get("action"), "decision_ts": d.get("ts"),
        "position": None if not p else f"{p['lots']}×{int(p['strike'])}{p['side']} @ {p['entry']}",
        "trades_today": v.get("trades_entered", len(v.get("trades_today") or [])),
        "exec_calls_today": v.get("exec_calls_today"), "market_bias": (v.get("orchestrator") or {}).get("market_bias"),
    }  # fmt: skip


@app.get("/health")
def health() -> JSONResponse:
    now = dt.datetime.now(IST)
    return JSONResponse({"status": "ok", "fyers_token_today": _token_today(now)["connected"]})


# --- login -------------------------------------------------------------------------------------

_LOGIN_HTML = """<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>
<title>Galadriel — sign in</title>
<body style="font-family:system-ui;background:#0b1220;color:#e5e7eb;display:grid;place-items:center;
height:100vh;margin:0">
<form id=f style="background:#111a2e;padding:2rem;border-radius:12px;width:18rem;display:grid;gap:.8rem">
<h3 style="margin:0">Galadriel</h3>
<input name=password type=password autocomplete=current-password placeholder=Password required
 style="padding:.6rem;border-radius:6px;border:1px solid #334155;background:#0b1220;color:inherit">
<input name=totp inputmode=numeric autocomplete=one-time-code pattern="[0-9]{6}"
 placeholder="6-digit code" required
 style="padding:.6rem;border-radius:6px;border:1px solid #334155;background:#0b1220;color:inherit">
<button style="padding:.6rem;border-radius:6px;border:0;background:#38bdf8;color:#0b1220;font-weight:600">
Sign in</button>
<div id=m style="color:#f87171;min-height:1.2em"></div></form>
<script>
document.getElementById('f').onsubmit=async e=>{e.preventDefault();const d=new FormData(e.target);
const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({password:d.get('password'),totp:d.get('totp')})});
if(r.ok){const n=new URLSearchParams(location.search).get('next')||'/';
location.href=(n.startsWith('/')&&!n.startsWith('//'))?n:'/'}
else{document.getElementById('m').textContent=(await r.json()).error||'Sign-in failed'}};
</script>"""


@app.get("/login")
def login_page() -> HTMLResponse:
    if not _login_configured():
        return _page("Login not configured", "Run tools/dashboard_setup.py on the server, then restart the gateway.")
    return HTMLResponse(_LOGIN_HTML, headers={"Cache-Control": "no-store"})


@app.post("/api/login")
async def api_login(request: Request) -> Response:
    if not _login_configured():
        return JSONResponse({"error": "login not configured"}, status_code=503)
    now = time.time()
    if _guard.locked(now):
        return JSONResponse({"error": "locked for 15 minutes after repeated failures"}, status_code=429)
    try:
        body = await request.json()
        pw, code = str(body.get("password", "")), str(body.get("totp", ""))
    except (ValueError, AttributeError):
        return JSONResponse({"error": "bad request"}, status_code=400)
    ok = auth.verify_password(pw, os.environ["DASHBOARD_PASSWORD_HASH"]) and auth.verify_totp(
        os.environ["DASHBOARD_TOTP_SECRET"], code, _guard, now
    )
    if not ok:
        _guard.fail(now)
        return JSONResponse({"error": "wrong password or code"}, status_code=401)
    _guard.ok()
    r = JSONResponse({"ok": True})
    r.set_cookie(
        auth.COOKIE,
        auth.make_session(_env("DASHBOARD_LOGIN_SECRET"), now),
        max_age=auth.SESSION_HOURS * 3600,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/",
    )
    return r


@app.post("/api/logout")
def api_logout() -> Response:
    r = JSONResponse({"ok": True})
    r.delete_cookie(auth.COOKIE, path="/")
    return r


# --- state, heartbeat, commands ------------------------------------------------------------------


@app.get("/api/state")
def api_state(request: Request) -> Response:
    if not _authed(request):
        return _unauth()
    return JSONResponse(frame(dt.datetime.now(IST)), headers={"Cache-Control": "no-store"})


def heartbeat_path() -> Path:
    p = state_dir() / "engine"
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p / "dashboard_heartbeat"


@app.post("/api/heartbeat")
def api_heartbeat(request: Request) -> Response:
    """The app shell's Web Worker beat. The engine reads the file's mtime (Execution §6.2B.6)."""
    if not _authed(request):
        return _unauth()
    heartbeat_path().touch()
    return Response(status_code=204)


def _dsn() -> str:
    return os.environ.get("GATEWAY_DSN") or _env("ENGINE_DSN")


@app.get("/api/eod")
def api_eod(request: Request, date: str = Query(default="")) -> Response:
    """In session: the live view (written by galadriel-live, no START needed). Otherwise, or with ``?date=``,
    the newest archived session."""
    if not _authed(request):
        return _unauth()
    from gateway.eod import eod  # noqa: PLC0415

    try:
        day = dt.date.fromisoformat(date) if date else None
    except ValueError:
        return JSONResponse({"error": "date must be YYYY-MM-DD"}, status_code=400)
    from shared.config import startup  # noqa: PLC0415

    now = dt.datetime.now(IST)
    cfg = startup()
    live, _status = (None, "NONE") if day else live_body(now)
    with psycopg.connect(_dsn(), autocommit=True) as conn:
        if live is not None and live["live"].get("status") in {"CLOSED", None} and _archived(conn, now.date()):
            live = None  # after the close, once today's archive exists, the archive is the record
        if live is not None:
            # in session: the live view (automatic, no START needed) + today's journal and research from the DB
            side = eod(conn, now.date(), None)
            body = {**live, "journal": side.get("journal") or [], "research": side.get("research") or []}
        else:
            body = eod(conn, day, cfg)
    body["settings"] = settings_view(cfg)
    finish_body(body)
    return JSONResponse(json.loads(json.dumps(body, default=str)), headers={"Cache-Control": "no-store"})


def fill_vwap_curve(body: dict[str, Any]) -> None:
    """Every minute of today gets a VWAP point (owner 2026-12-07): a minute without the print-based value
    (before the recorder started, or a bar the view did not stamp) takes the session VWAP of the exchange's
    1-minute candles — cumulative typical price × volume from the open."""
    acc: dict[str, list[float]] = {}  # history sessions: each its own VWAP (a live view started before this
    for hb in body.get("history") or []:  # code carries history bars without one)
        if hb.get("vwap") is not None:
            continue
        pv_ = acc.setdefault(str(hb.get("session")), [0.0, 0.0])
        if hb.get("h") is not None and hb.get("l") is not None and hb.get("c") is not None and hb.get("v"):
            pv_[0] += (float(hb["h"]) + float(hb["l"]) + float(hb["c"])) / 3 * float(hb["v"])
            pv_[1] += float(hb["v"])
        hb["vwap"] = round(pv_[0] / pv_[1], 2) if pv_[1] > 0 else None
    vc = body.get("vwap_curve")
    bars = body.get("bars") or []
    if not isinstance(vc, dict) or not bars:
        return
    vals = list(vc.get("values") or [])
    if len(vals) != len(bars) or all(v is not None for v in vals):
        return
    pv = vol = 0.0
    for i, b in enumerate(bars):
        h, lo, c, v = b.get("h"), b.get("l"), b.get("c"), b.get("v")
        if h is not None and lo is not None and c is not None and v:
            pv += (float(h) + float(lo) + float(c)) / 3 * float(v)
            vol += float(v)
        if vals[i] is None and vol > 0:
            vals[i] = round(pv / vol, 2)
    vc["values"] = vals


def finish_body(body: dict[str, Any]) -> None:
    """What the chart shows on top of either view (owner 2026-12-06): the few key support / resistance levels
    (one list replacing zones + S/R), and the session's trade opportunities (live: from the live view; an
    archived session: the file the live view or a replay wrote)."""
    from engine.ind.key_levels import fast_zones, key_levels  # noqa: PLC0415
    from engine.plumbing.opportunities import read_signals, taken_trades, trade_tags  # noqa: PLC0415

    if "key_levels" not in body:  # the live view computes its own; an archived session here
        try:
            body["key_levels"] = key_levels(body)
            body["fast_zones"] = fast_zones(body)
        except Exception:
            log.exception("key levels failed")
            body["key_levels"], body["fast_zones"] = [], []
    if "sr_zones" not in body:  # an archived session: the levels the live system traded on, when kept
        try:
            from engine.plumbing.live_view import live_view_path  # noqa: PLC0415

            day_s = str((body.get("session") or {}).get("date") or "")[:10]
            kept = live_view_path().with_name(f"levels_{day_s}.json")
            if day_s and kept.exists():
                saved = json.loads(kept.read_text())
                if saved.get("date") == day_s and saved.get("sr_zones"):
                    body["sr_zones"] = saved["sr_zones"]
                    body["key_levels"] = saved.get("key_levels") or saved["sr_zones"]
                    body["level_map"] = saved.get("level_map")
        except Exception:
            log.exception("kept level map unreadable")
    if "sr_zones" not in body:  # otherwise: its level map rebuilt bar by bar (engine/ind/level_map.py)
        try:
            from engine.ind.level_map import replay_map  # noqa: PLC0415

            lm = replay_map(body)
            if lm.built:
                body["sr_zones"] = lm.zones()
                body["key_levels"] = list(body["sr_zones"])
                body["level_map"] = lm.summary()
            else:
                body["sr_zones"] = []
        except Exception:
            log.exception("level map failed")
            body["sr_zones"] = []
    ctx = body.pop("level_context", None) or {}
    body.setdefault("profile_week", ctx.get("week_profile") or [])
    fill_vwap_curve(body)
    day = (body.get("session") or {}).get("date")
    if "signals" in body:  # live: the live view's simulation is analysis only; tags = trades actually taken
        body["signals_sim"] = body.pop("signals")
        taken = trade_tags(taken_trades(str(day)) if day else [])
        # no trade taken yet today: the live simulation's trades, marked sim (owner 2026-12-07 18:07)
        body["signals"] = taken  # paper / live trades only: simulation is never drawn (owner 2026-12-14 10:29)
        body["signals_sim"] = []
    else:
        body["signals"] = trade_tags(read_signals(str(day)) if day else [])
    for sg in body["signals"]:
        sg["session"] = str(day)
    if "battle" not in body and day:  # an archived session: its S/R battle signals and expected range, kept for good
        try:
            from engine.plumbing.live_view import _battle_past, _expected_days  # noqa: PLC0415

            d1 = dt.date.fromisoformat(str(day)[:10]) + dt.timedelta(days=1)
            with psycopg.connect(_dsn(), autocommit=True) as conn:
                body["archived_signals"] = _battle_past(conn, d1)
                body.setdefault("expected_range", {"today": None, "days": _expected_days(conn, d1)})
        except Exception:
            log.exception("archived battle signals / expected range unavailable")
    # the history sessions drawn left of today carry their own entry / exit tags (owner 2026-12-06 03:47):
    # a replay's trades where one was run, else the trades the agents took that day
    for d in sorted({str(b.get("session")) for b in body.get("history") or [] if b.get("session")}):
        try:
            tags = trade_tags(read_signals(d)) or trade_tags(taken_trades(d))
        except Exception:
            log.exception("history trade tags failed for %s", d)
            continue
        body["signals"].extend({**sg, "session": d} for sg in tags)


SETTINGS_KEYS = {
    "Mode and session": [("exe", "AUTO_STOP_TIME"), ("exe", "HARD_FLAT_TIME"), ("exe", "OPEN_BLACKOUT_MIN"),
                         ("exe", "MIN_TIME_STOP_MIN"), ("exe", "TRADE_SESSION_TYPES")],
    "Entry gates": [("exe", "ECS_MIN"), ("exe", "ECS_MIN_HARD_CEILING"), ("exe", "VETO_SUP"), ("exe", "EV_MIN_R"),
                    ("exe", "D_MAX"), ("exe", "P_MAX"), ("strat", "ECS_CALIBRATED")],
    "Risk limits": [("risk", "DAILY_LOSS_PCT"), ("risk", "MONTHLY_LOSS_PCT"), ("risk", "HARD_RISK_CAP_PCT"),
                    ("risk", "KELLY_FRACTION"), ("risk", "MAX_TOLERABLE_DD"), ("risk", "CONSECUTIVE_LOSS_HALT"),
                    ("risk", "MIN_RR"), ("risk", "KILL_SWITCH")],
}  # fmt: skip


def settings_view(cfg: Any) -> dict[str, list[dict[str, Any]]]:
    """Read-only: the configured values the owner most often asks about. Edited only in config, never here."""
    out: dict[str, list[dict[str, Any]]] = {}
    for group, keys in SETTINGS_KEYS.items():
        out[group] = [{"key": f"{d}.{k}", "value": getattr(getattr(cfg, d), k, None)} for d, k in keys]
    return out


@app.post("/api/command")
async def api_command(request: Request) -> Response:
    """START / STOP into the engine's command queue — the same queue Telegram uses (SYSTEM_ARCHITECTURE §3.C.3)."""
    if not _authed(request):
        return _unauth()
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "bad request"}, status_code=400)
    cmd = str(body.get("command", "")).upper()
    if cmd not in ("START", "STOP"):
        return JSONResponse({"error": "only START and STOP"}, status_code=400)
    if cmd == "STOP" and body.get("confirm") is not True:
        return JSONResponse({"error": "STOP needs confirm: true"}, status_code=400)
    with psycopg.connect(_dsn(), autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO galadriel.engine_commands (command, source, reason) VALUES (%s, 'DASHBOARD', %s) RETURNING id",
            (cmd, "MANUAL" if cmd == "STOP" else None),
        ).fetchone()
    return JSONResponse({"ok": True, "id": int(row[0]) if row else None})


@app.post("/api/refresh")
async def api_refresh(request: Request) -> Response:
    """The dashboard's Refresh (owner 2026-12-04): continue data fetching and fetch what was missed. Logged
    in the command queue; the request file wakes the recorder (reconnects silent sockets, restarts a dead
    chain or candle poller, polls the chain now, re-fetches today's 1-minute futures candles and the option
    legs' 1-minute OI history from the open) and the root refresh unit (restarts the live view when it is not
    updating, starts the recorder / agents when they should be running and are not)."""
    if not _authed(request):
        return _unauth()
    now = dt.datetime.now(IST)
    prev = _read_json(refresh_path()) or {}
    try:
        if (now - dt.datetime.fromisoformat(str(prev["ts"]))).total_seconds() < 20:
            return JSONResponse({"ok": True, "id": prev.get("id"), "note": "a refresh is already running"})
    except (KeyError, ValueError, TypeError):
        pass
    with psycopg.connect(_dsn(), autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO galadriel.engine_commands (command, source, reason) VALUES ('REFRESH', 'DASHBOARD', %s) "
            "RETURNING id",
            ("data refresh",),
        ).fetchone()
    rid = int(row[0]) if row else None
    p = refresh_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"id": rid, "ts": now.isoformat(timespec="seconds")}))
    os.chmod(tmp, 0o644)
    os.replace(tmp, p)
    return JSONResponse({"ok": True, "id": rid})


@app.get("/api/review")
def api_review(request: Request) -> Response:
    """The latest weekend review (tools/weekend_review.py): this week's graded trades, refused setups and their
    simulated outcomes, gate statistics over all reviews, the lessons the agents read. Null before the first."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.paths import state_dir  # noqa: PLC0415

    files = sorted((state_dir() / "reviews").glob("????-??-??.json")) if (state_dir() / "reviews").is_dir() else []
    body = None
    if files:
        try:
            body = json.loads(files[-1].read_text())
        except (OSError, ValueError):
            body = None
    return JSONResponse({"review": body}, headers={"Cache-Control": "no-store"})


@app.get("/api/proposals")
def api_proposals(request: Request) -> Response:
    """Weekend-review rule proposals and their state (engine/mem/approvals.py)."""
    if not _authed(request):
        return _unauth()
    from engine.mem.approvals import load  # noqa: PLC0415

    return JSONResponse({"proposals": load()}, headers={"Cache-Control": "no-store"})


@app.post("/api/proposals/{pid}")
async def api_proposal_decide(pid: int, request: Request) -> Response:
    """Approve / reject a pending proposal or revoke an approved one (dashboard login; needs confirm: true)."""
    if not _authed(request):
        return _unauth()
    from engine.mem.approvals import decide  # noqa: PLC0415

    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "bad request"}, status_code=400)
    if not isinstance(body, dict) or body.get("confirm") is not True:
        return JSONResponse({"error": "confirm: true required"}, status_code=400)
    try:
        r = decide(pid, str(body.get("decision", "")), "DASHBOARD", dt.datetime.now(IST))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "proposal": r, "note": f"#{pid} {r['status']} — in force from the next plan"})


_DAY_JSON = re.compile(r"\d{4}-\d{2}-\d{2}\.json")


@app.get("/api/replays")
def api_replays(request: Request) -> Response:
    """The newest whole-system replays of recorded sessions (tools/agents_replay.py summaries in
    ``replays/``): the agents' trades and decisions per day, beside the code-only simulation."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.paths import state_dir  # noqa: PLC0415

    out: list[Any] = []
    # only the day summaries (<YYYY-MM-DD>.json): the replay folder also holds signals, views and other files
    days = sorted((p for p in (state_dir() / "replays").glob("20*.json") if _DAY_JSON.fullmatch(p.name)),
                  reverse=True)  # fmt: skip
    for p in days:
        if len(out) == 4:
            break
        try:
            out.append(json.loads(p.read_text()))
        except (OSError, ValueError):
            continue
    return JSONResponse({"replays": out}, headers={"Cache-Control": "no-store"})


@app.get("/api/options/contracts")
def api_option_contracts(request: Request, date: str = Query(default="")) -> Response:
    """The option contracts the trading system used on ``date`` (default today): PAPER / LIVE trades, replay and
    simulation trades, evaluated candidates — with entry / exit / stop / target markers
    (engine/plumbing/option_chart.py)."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.option_chart import contracts  # noqa: PLC0415

    day = date or dt.datetime.now(IST).date().isoformat()
    try:
        dt.date.fromisoformat(day)
    except ValueError:
        return JSONResponse({"error": "date must be YYYY-MM-DD"}, status_code=400)
    return JSONResponse(json.loads(json.dumps({"date": day, "contracts": contracts(day)}, default=str)),
                        headers={"Cache-Control": "no-store"})  # fmt: skip


@app.get("/api/options/candles")
def api_option_candles(request: Request, symbol: str = Query(...), date: str = Query(default="")) -> Response:
    """One option's 1-minute candles from the Fyers history API (the same candles Fyers' chart draws), cached; the
    recorded ticks only when Fyers has none (labelled)."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.candle_poller import day_candles  # noqa: PLC0415
    from engine.plumbing.option_chart import candles  # noqa: PLC0415
    from engine.plumbing.paths import sdk_log_dir  # noqa: PLC0415

    now = dt.datetime.now(IST)
    day = date or now.date().isoformat()
    try:
        dt.date.fromisoformat(day)
    except ValueError:
        return JSONResponse({"error": "date must be YYYY-MM-DD"}, status_code=400)
    rec = TokenStore(token_path(), os.environ.get("DASHBOARD_LOGIN_SECRET", "x" * 32)).load()
    fetch = None
    if rec is not None and now < rec.expires_at:

        def fetch(sym: str, d: dt.date) -> Any:
            return day_candles(rec.app_id, rec.access_token, sym, d, str(sdk_log_dir()))

    return JSONResponse(json.loads(json.dumps(candles(symbol, day, fetch, now), default=str)),
                        headers={"Cache-Control": "no-store"})  # fmt: skip


_swing_stop = threading.Event()


def _swing_refresher() -> None:
    """The swing levels follow the options in real time (owner 2026-12-21 20:57): recomputed every minute in the
    session for every watchlist stock (engine/plumbing/swing_view.refresh_loop)."""
    from engine.plumbing.paths import state_dir  # noqa: PLC0415
    from engine.plumbing.swing_view import refresh_loop  # noqa: PLC0415

    names = _swing_names()

    def connect() -> Any:
        return psycopg.connect(_dsn(), autocommit=True)

    threading.Thread(target=refresh_loop, args=(connect, state_dir(), names, _swing_stop),
                     kwargs={"fetch_factory": _swing_fetch}, name="swing-levels", daemon=True).start()  # fmt: skip
    from engine.plumbing.swing_view import sr_loop  # noqa: PLC0415

    threading.Thread(target=sr_loop, args=(state_dir(), names, _swing_stop), name="swing-sr-letters",
                     daemon=True).start()  # fmt: skip
    from engine.plumbing import swing_view as _sv  # noqa: PLC0415
    from engine.plumbing.swing_signals import signal_loop  # noqa: PLC0415

    def levels_of(n: str) -> Any:  # the minute refresh's levels (with their GEX), never recomputed here
        hit = _sv._levels_cache.get(n)
        return hit[1] if hit else None

    tier_a = [n for n in names if _swing_tier(n) == "A"]  # the VWAP signal: the TBT list (owner 2027-01-01)
    threading.Thread(target=signal_loop, args=(state_dir(), tier_a, _swing_stop, levels_of), name="swing-signals",
                     daemon=True).start()  # fmt: skip


def _swing_names() -> list[str]:
    """Tier A (WATCHLIST, TBT depth) then Tier B (WATCHLIST_EXTRA, owner 2026-12-23), each name once."""
    from shared.config import startup  # noqa: PLC0415

    sysc = startup().system
    a = [str(x).upper() for x in sysc.WATCHLIST]
    return a + [n for n in (str(x).upper() for x in getattr(sysc, "WATCHLIST_EXTRA", []) or []) if n not in a]


def _swing_tier(name: str) -> str:
    from shared.config import startup  # noqa: PLC0415

    return "A" if name in {str(x).upper() for x in startup().system.WATCHLIST} else "B"


def _swing_name(u: str) -> str | None:
    """A watchlist stock's name, or None (only configured names are served)."""
    n = u.strip().upper()
    return n if n in set(_swing_names()) else None


def _swing_fetch(now: dt.datetime) -> Any:
    from engine.plumbing.candle_poller import day_candles  # noqa: PLC0415
    from engine.plumbing.paths import sdk_log_dir  # noqa: PLC0415

    rec = TokenStore(token_path(), os.environ.get("DASHBOARD_LOGIN_SECRET", "x" * 32)).load()
    if rec is None or now >= rec.expires_at:
        return None

    def fetch(sym: str, d: dt.date) -> Any:
        return day_candles(rec.app_id, rec.access_token, sym, d, str(sdk_log_dir()))

    return fetch


def _jr(obj: Any) -> Response:
    return JSONResponse(json.loads(json.dumps(obj, default=str)), headers={"Cache-Control": "no-store"})


@app.get("/api/swing/watchlist")
def api_swing_watchlist(request: Request) -> Response:
    """The swing watchlist (owner 2026-12-21 13:55): each stock's liquidity grade and last daily close."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.paths import state_dir  # noqa: PLC0415
    from engine.plumbing.swing_view import watchlist  # noqa: PLC0415

    # one build every WATCHLIST_CACHE_SEC for every tab (owner 2026-12-28: ~100 queries a call, polled every 10 s by
    # each open dashboard, was part of the pile-up that stopped every chart loading); concurrent callers wait for the
    # build in progress instead of starting their own
    with _wl_lock:
        hit = _wl_cache.get("body")
        if hit is None or time.monotonic() - hit[0] > WATCHLIST_CACHE_SEC:
            names = _swing_names()
            with psycopg.connect(_dsn(), autocommit=True) as conn:
                rows = watchlist(conn, names, state_dir())
            hit = (time.monotonic(), {"stocks": [{**r, "tier": _swing_tier(r["name"])} for r in rows]})
            _wl_cache["body"] = hit
    return _jr(hit[1])


WATCHLIST_CACHE_SEC = 5.0
_wl_lock = threading.Lock()
_wl_cache: dict[str, tuple[float, dict[str, Any]]] = {}


@app.get("/api/swing/chart")
def api_swing_chart(request: Request, u: str = Query(...), tf: str = Query(default="1d")) -> Response:
    """One stock's chart: 30m, 1h, 4h (from 1-minute candles, aligned on 09:15), 1d or 1w; today's minutes live."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.paths import state_dir  # noqa: PLC0415
    from engine.plumbing.swing_view import TFS, chart_with_levels  # noqa: PLC0415

    name = _swing_name(u)
    if name is None or tf not in TFS:
        return JSONResponse({"error": "unknown stock or timeframe"}, status_code=400)
    now = dt.datetime.now(IST)
    with psycopg.connect(_dsn(), autocommit=True) as conn:
        return _jr(chart_with_levels(conn, state_dir(), name, tf, fetch=_swing_fetch(now), now=now))


@app.get("/api/swing/signals")
def api_swing_signals(request: Request, u: str = Query(...), day: str | None = Query(default=None)) -> Response:
    """One TBT stock's VWAP Confluence events for a session (today by default; engine/plumbing/swing_signals.py),
    from the background thread's saved file — nothing is computed per request."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.paths import state_dir  # noqa: PLC0415
    from engine.plumbing.swing_signals import read_signals  # noqa: PLC0415

    name = _swing_name(u)
    if name is None:
        return JSONResponse({"error": "unknown stock"}, status_code=400)
    try:
        d = dt.date.fromisoformat(day) if day else dt.datetime.now(IST).date()
    except ValueError:
        return JSONResponse({"error": "bad day"}, status_code=400)
    got = read_signals(state_dir(), d).get(name) or {}
    return _jr({"underlying": name, "day": d.isoformat(), "tier": _swing_tier(name), "events": got.get("events") or [],
                "state": got.get("state"), "early": got.get("early")})  # fmt: skip


@app.get("/api/swing/quote")
def api_swing_quote(request: Request, u: str = Query(...)) -> Response:
    """One stock's live price from the recorder's data socket (the chart's last candle in real time)."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.paths import state_dir  # noqa: PLC0415
    from engine.plumbing.swing_view import quote  # noqa: PLC0415

    name = _swing_name(u)
    if name is None:
        return JSONResponse({"error": "unknown stock"}, status_code=400)
    return _jr(quote(state_dir(), name))


@app.get("/api/swing/picks")
def api_swing_picks(request: Request, u: str = Query(...)) -> Response:
    """Which call or put to buy for the swing: levels, chain and greeks together (paper analysis, no order)."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.paths import state_dir  # noqa: PLC0415
    from engine.plumbing.swing_view import picks  # noqa: PLC0415

    name = _swing_name(u)
    if name is None:
        return JSONResponse({"error": "unknown stock"}, status_code=400)
    with psycopg.connect(_dsn(), autocommit=True) as conn:
        return _jr(picks(conn, state_dir(), name))


@app.get("/api/swing/options")
def api_swing_options(request: Request, u: str = Query(...)) -> Response:
    """One stock's option chain: the recorder's latest poll when fresh, else the latest stored snapshot."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.paths import state_dir  # noqa: PLC0415
    from engine.plumbing.swing_view import options  # noqa: PLC0415

    name = _swing_name(u)
    if name is None:
        return JSONResponse({"error": "unknown stock"}, status_code=400)
    with psycopg.connect(_dsn(), autocommit=True) as conn:
        return _jr(options(conn, state_dir(), name))


@app.get("/api/swing/orderbook")
def api_swing_orderbook(request: Request, u: str = Query(...)) -> Response:
    """One stock's latest session order-book picture and order flow (tools/swing_archive.py)."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.swing_view import orderbook  # noqa: PLC0415

    name = _swing_name(u)
    if name is None:
        return JSONResponse({"error": "unknown stock"}, status_code=400)
    with psycopg.connect(_dsn(), autocommit=True) as conn:
        return _jr(orderbook(conn, name))


@app.get("/api/agents")
def api_agents(request: Request) -> Response:
    """The AI agent layer's view (``agents.runner``): five desk briefs, the Execution decision, the risk
    verdict, the PAPER position and today's trades, AI spend. Null when the service has not written today."""
    if not _authed(request):
        return _unauth()
    from engine.plumbing.paths import state_dir  # noqa: PLC0415

    try:
        body = json.loads((state_dir() / "agents" / "agents_view.json").read_text())
        stale = (dt.datetime.now(IST) - dt.datetime.fromisoformat(str(body["ts"]))).total_seconds() > 30
    except (OSError, ValueError, KeyError):
        body, stale = None, True
    return JSONResponse({"agents": body, "stale": stale}, headers={"Cache-Control": "no-store"})


PAPER_TRIAL_START = dt.date(2026, 12, 4)  # owner 2026-12-04 00:24: paper trade for 1 month first
PAPER_TRIAL_SESSIONS = 22  # ≈ one month of NSE sessions


def _paper_progress() -> dict[str, Any]:
    """PAPER sessions the agents have run (days with a decision or a fill in their journal)."""
    from agents.live_broker import paper_progress  # noqa: PLC0415
    from engine.plumbing.paths import state_dir  # noqa: PLC0415

    sessions, trades = paper_progress(state_dir() / "agents" / "agents_journal.jsonl")
    return {"since": PAPER_TRIAL_START.isoformat(), "sessions": sessions, "target_sessions": PAPER_TRIAL_SESSIONS,
            "closed_trades": trades,
            "earliest_live": (PAPER_TRIAL_START + dt.timedelta(days=31)).isoformat()}  # fmt: skip


def _live_blockers(cfg: Any, prog: dict[str, Any]) -> list[str]:
    """The runner's own gates (agents/live_broker.live_blockers): the Fyers order path is built; LIVE runs only when
    the PAPER trial is done, LIVE_TRADING_ENABLED is true, the profile is PROD and the owner's dated authorisation
    file exists — and only from the next start of the agents service."""
    from agents.live_broker import live_blockers  # noqa: PLC0415
    from engine.plumbing.clock import IST  # noqa: PLC0415

    return live_blockers(cfg, dt.datetime.now(IST).date(), int(prog["sessions"]))


@app.get("/api/mode")
def api_mode(request: Request) -> Response:
    """The dashboard's PAPER / LIVE switch: the mode in force, and why LIVE is locked."""
    if not _authed(request):
        return _unauth()
    from shared.config import startup  # noqa: PLC0415

    prog = _paper_progress()
    blockers = _live_blockers(startup(), prog)
    return JSONResponse({"mode": "PAPER", "live_locked": bool(blockers), "blockers": blockers, "paper": prog},
                        headers={"Cache-Control": "no-store"})  # fmt: skip


@app.post("/api/mode")
async def api_mode_set(request: Request) -> Response:
    """PAPER is always allowed. LIVE is refused while any blocker stands (in this build: always)."""
    if not _authed(request):
        return _unauth()
    from shared.config import startup  # noqa: PLC0415

    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "bad request"}, status_code=400)
    want = str((body or {}).get("mode", "")).upper()
    if want == "PAPER":
        return JSONResponse({"ok": True, "mode": "PAPER"})
    if want != "LIVE":
        return JSONResponse({"error": "mode must be PAPER or LIVE"}, status_code=400)
    blockers = _live_blockers(startup(), _paper_progress())
    return JSONResponse({"error": "LIVE is locked", "blockers": blockers, "mode": "PAPER"}, status_code=403)


@app.get("/api/journal")
def api_journal(request: Request) -> Response:
    """UI_SPEC §3: trades with event timelines, filters, per-mode cards (never summed), the goal line."""
    if not _authed(request):
        return _unauth()
    from gateway.pages import journal  # noqa: PLC0415

    try:
        with psycopg.connect(_dsn(), autocommit=True) as conn:
            body = journal(conn, dict(request.query_params))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(json.loads(json.dumps(body, default=str)), headers={"Cache-Control": "no-store"})


@app.get("/api/risk")
def api_risk(request: Request) -> Response:
    """UI_SPEC §6: limits, acknowledgements, goal, commands, Telegram, the full configuration and its hash."""
    if not _authed(request):
        return _unauth()
    from gateway.pages import risk_view  # noqa: PLC0415
    from shared.config import startup  # noqa: PLC0415

    with psycopg.connect(_dsn(), autocommit=True) as conn:
        body = risk_view(conn, startup(), _tg_state)
    return JSONResponse(json.loads(json.dumps(body, default=str)), headers={"Cache-Control": "no-store"})


@app.post("/api/owner")
async def api_owner(request: Request) -> Response:
    """Owner actions (clear kill switch, clear a halt with a reason, set the goal, acknowledgements) into the
    engine's one command queue; each needs ``confirm: true``. LIVE_TRADING_ENABLED=true is refused (PAPER only)."""
    if not _authed(request):
        return _unauth()
    from gateway.pages import OwnerActionError, owner_action  # noqa: PLC0415

    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "bad request"}, status_code=400)
    try:
        with psycopg.connect(_dsn(), autocommit=True) as conn:
            cid = owner_action(conn, body if isinstance(body, dict) else {})
    except OwnerActionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "id": cid, "note": "queued — applied by the engine at its next START"})


@app.get("/api/it")
def api_it(request: Request) -> Response:
    """UI_SPEC §5: feeds (recorder health), the live view, data maturity and the error log."""
    if not _authed(request):
        return _unauth()
    from gateway.pages import it_desk  # noqa: PLC0415

    with psycopg.connect(_dsn(), autocommit=True) as conn:
        body = it_desk(conn, dt.datetime.now(IST))
    return JSONResponse(json.loads(json.dumps(body, default=str)), headers={"Cache-Control": "no-store"})


@app.post("/api/telegram/test")
def api_telegram_test(request: Request) -> Response:
    if not _authed(request):
        return _unauth()
    from gateway.pages import telegram_test  # noqa: PLC0415

    with psycopg.connect(_dsn(), autocommit=True) as conn:
        oid = telegram_test(conn, dt.datetime.now(IST))
    return JSONResponse({"ok": True, "outbox_id": oid, "running": _tg_state["running"]})


@app.websocket("/ws")
async def ws(sock: WebSocket) -> None:
    """Newest frame every UI_PUBLISH_MS; frames are never queued (a slow client just skips frames)."""
    if not _authed(sock):
        await sock.close(code=4401)
        return
    from shared.config import startup  # noqa: PLC0415

    every = float(startup().ui.UI_PUBLISH_MS) / 1000.0
    await sock.accept()
    try:
        while True:
            await sock.send_text(json.dumps(frame(dt.datetime.now(IST)), default=str))
            await asyncio.sleep(every)
    except (WebSocketDisconnect, RuntimeError):
        return


# --- Fyers sign-in -------------------------------------------------------------------------------


@app.get("/fyers/login", response_model=None)
def fyers_login(request: Request) -> RedirectResponse:
    if _login_configured() and not _authed(request):
        return RedirectResponse("/login?next=/fyers/login", status_code=302, headers={"Cache-Control": "no-store"})
    url = login_url(_env("FYERS_APP_ID"), _env("FYERS_REDIRECT_URL"), _states.issue())
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


@app.get("/fyers/callback", response_model=None)
def fyers_callback(
    auth_code: str = Query(default=""), state: str = Query(default=""), s: str = Query(default="")
) -> Response:
    """Fyers sends the browser here after the PIN. Success goes straight back to the dashboard (owner
    2026-12-12: the plain confirmation page read as a blank page); the dashboard shows the outcome. A forged or
    expired state is still refused here (400), never redirected."""
    if not _states.consume(state):
        return _page(
            "Sign-in refused", "This sign-in link was not started here or has expired. Open /fyers/login again.", 400
        )
    if s != "ok" or not auth_code:
        return _to_dashboard("no_code")
    try:
        rec = exchange_auth_code(
            _env("FYERS_APP_ID"),
            _env("FYERS_SECRET_ID"),
            _env("FYERS_REDIRECT_URL"),
            auth_code,
            os.environ.get("FYERS_APP_PROFILE", "PROD"),
        )
        TokenStore(token_path(), _env("DASHBOARD_LOGIN_SECRET")).save(rec)
    except AuthError as exc:
        log.warning("Fyers sign-in failed: %s", exc)
        return _to_dashboard("exchange_failed")
    return _to_dashboard("signed_in")


def _to_dashboard(outcome: str) -> RedirectResponse:
    """303 to the dashboard with a short outcome code (never a token or a message from Fyers in the URL)."""
    return RedirectResponse(f"/?fyers={outcome}", status_code=303, headers={"Cache-Control": "no-store"})


# --- the web app ---------------------------------------------------------------------------------


@app.get("/{path:path}", response_model=None)
def web(path: str, request: Request) -> Response:
    """The built dashboard (``web/dist``). Behind the login; any unknown path is the SPA entry."""
    if _login_configured() and not _authed(request):
        target = f"/{path}" + (f"?{request.url.query}" if request.url.query else "")  # keeps ?fyers=… after login
        return RedirectResponse(f"/login?next={quote(target, safe='/')}", status_code=302,
                                headers={"Cache-Control": "no-store"})  # fmt: skip
    if not WEB_DIST.is_dir():
        return _page("Galadriel", "The web app is not built yet (npm run build in web/).", 503)
    f = (WEB_DIST / path).resolve()
    if path and f.is_file() and WEB_DIST.resolve() in f.parents:
        return FileResponse(f)
    return FileResponse(WEB_DIST / "index.html", headers={"Cache-Control": "no-store"})
