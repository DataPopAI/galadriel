"""The Telegram bot inside the UI gateway process (TELEGRAM_SPEC §2, §5; owner rule 2026-12-02).

Three daemon threads, none of which the engine ever waits on:

* **poller** — ``getUpdates`` long poll; owner check first; commands as ``/word`` or the plain word;
* **sender** — drains the durable outbox at ≤ 1 message/s;
* **scheduler** — once a minute: the morning **event alert** for today's calendar events, the 08:45
  Fyers sign-in reminder, an **UPDATE** every ``TG_UPDATE_EVERY_MIN`` while the engine is running, and each
  newly identified **OPPORTUNITY** from the engine's latest-value buffer (deduplicated per strategy and
  direction for ``TG_OPPORTUNITY_DEDUP_MIN``).

Startup: ``getMe``, ``deleteWebhook``, ``setMyCommands``. Any failure raises ``TELEGRAM_DOWN``; trading is
unaffected.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg

from engine.plumbing.latest import read_latest
from engine.plumbing.paths import recordings_dir, token_path
from gateway.telegram import render
from gateway.telegram.api import BotApi, Pacer, TelegramError
from gateway.telegram.commands import Router
from gateway.telegram.outbox import Outbox, Sender

__all__ = ["Scheduler", "TelegramService", "recorder_status"]

log = logging.getLogger("galadriel.telegram")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
LATEST_MAX_AGE_SEC = 30.0


def recorder_status(now: dt.datetime, rec_root: Path | None = None, tok: Path | None = None) -> dict[str, Any]:
    """Is today's recording growing, and is there a Fyers token issued today."""
    root = (rec_root or recordings_dir()) / now.date().isoformat()
    last = None
    if root.is_dir():
        mt = [p.stat().st_mtime for p in root.glob("*.galrec")]
        last = max(mt) if mt else None
    tp = tok or token_path()
    token_today = tp.exists() and dt.datetime.fromtimestamp(tp.stat().st_mtime, IST).date() == now.date()
    return {
        "active": last is not None and now.timestamp() - last < 120,
        "last_write": None if last is None else dt.datetime.fromtimestamp(last, IST).strftime("%H:%M:%S"),
        "token_today": token_today,
    }


@dataclass
class Scheduler:
    """Decides what to send, once a minute. Pure apart from the injected readers."""

    cfg: Any
    latest: Callable[[dt.datetime], Mapping[str, Any] | None]
    recorder: Callable[[dt.datetime], Mapping[str, Any]]
    sent_event_day: dt.date | None = None
    sent_auth_day: dt.date | None = None
    last_update: dt.datetime | None = None
    seen_opps: set[str] = field(default_factory=set)
    opp_last: dict[tuple[str, str], dt.datetime] = field(default_factory=dict)

    def _t(self, s: str) -> dt.time:
        return dt.time.fromisoformat(str(s))

    def tick(self, now: dt.datetime) -> list[tuple[str, str, str | None]]:  # (category, text, mode)
        tg, opt, exe = self.cfg.tg, self.cfg.opt, self.cfg.exe
        out: list[tuple[str, str, str | None]] = []
        day = now.date()
        events = render.todays_events(dict(opt.EVENT_CALENDAR or {}), day)
        snap = self.latest(now)
        if self.sent_event_day != day and now.time() >= self._t(tg.TG_EVENT_ALERT_TIME):
            self.sent_event_day = day
            txt = render.event_alert(
                day,
                events,
                None if snap is None or snap.get("ivp") is None else float(snap["ivp"]),
                40.0,
                60.0,
                (
                    dt.datetime.combine(day, dt.time(9, 15)) + dt.timedelta(minutes=float(exe.OPEN_BLACKOUT_MIN))
                ).strftime("%H:%M"),
            )
            if txt:
                out.append(("EVENT", txt, None))
        if (
            self.sent_auth_day != day
            and day.weekday() < 5
            and now.time() >= self._t(tg.TG_AUTH_REMINDER_TIME)
            and now.time() < dt.time(15, 30)
        ):
            self.sent_auth_day = day
            if not self.recorder(now).get("token_today"):
                base = os.environ.get("APP_BASE_URL", "https://trade.blemai.app")
                out.append(("AUTH", f"🔑 Fyers login needed before START — {base}/fyers/login", None))
        if snap is not None:
            every = float(tg.TG_UPDATE_EVERY_MIN)
            if self.last_update is None or (now - self.last_update).total_seconds() >= every * 60:
                self.last_update = now
                out.append(("UPDATE", render.update_text(snap, self.recorder(now), events, now), snap.get("mode")))
            if tg.TG_NOTIFY_OPPORTUNITIES:
                dedup = dt.timedelta(minutes=float(tg.TG_OPPORTUNITY_DEDUP_MIN))
                for o in snap.get("opportunities") or []:
                    oid = str(o.get("id"))
                    if oid in self.seen_opps:
                        continue
                    self.seen_opps.add(oid)
                    key = (str(o.get("strategy_id")), str(o.get("direction")))
                    last = self.opp_last.get(key)
                    if last is not None and now - last < dedup:
                        continue
                    self.opp_last[key] = now
                    out.append(("OPPORTUNITY", render.opportunity(o, snap.get("mode")), snap.get("mode")))
        return out


@dataclass
class TelegramService:
    cfg: Any
    dsn: str
    token: str
    owner_user_id: int
    owner_chat_id: int
    stop: threading.Event = field(default_factory=threading.Event)

    def _conn(self) -> psycopg.Connection[Any]:
        return psycopg.connect(self.dsn, autocommit=True)

    def start(self) -> None:
        sysc = self.cfg.tg
        self.api = BotApi(self.token, timeout=float(sysc.TG_POLL_TIMEOUT_SEC) + 10)
        self.pacer = Pacer(float(sysc.TG_MIN_INTERVAL_MS) / 1000.0)
        try:
            self.api.get_me()
            self.api.delete_webhook()
            self.api.set_commands(
                [("start", "Prepare today's session"), ("stop", "Stop: flatten everything (confirm)"),
                 ("update", "Session update and opportunities"), ("status", "Readiness and mode"),
                 ("position", "Open positions"), ("pnl", "Today's P&L per mode"),
                 ("approvals", "Rule proposals from the weekend review"), ("help", "Commands")]
            )  # fmt: skip
        except (TelegramError, OSError) as exc:
            log.error("TELEGRAM_DOWN at startup: %s", exc)
            return
        for fn in (self._poll_loop, self._send_loop, self._schedule_loop):
            threading.Thread(target=fn, daemon=True, name=f"tg-{fn.__name__}").start()

    def _now(self) -> dt.datetime:
        return dt.datetime.now(IST)

    def _latest(self, now: dt.datetime) -> Mapping[str, Any] | None:
        return read_latest(LATEST_MAX_AGE_SEC, now)

    def _router(self, conn: psycopg.Connection[Any]) -> Router:
        sysc, opt = self.cfg.tg, self.cfg.opt

        def enqueue(command: str, source: str) -> int:
            row = conn.execute(
                "INSERT INTO galadriel.engine_commands (command, source, reason) VALUES (%s, %s, %s) RETURNING id",
                (command, source, "MANUAL" if command == "STOP" else None),
            ).fetchone()
            return int(row[0]) if row else 0

        def logrow(fid: int, cid: int, cmd: str, ok: bool, res: str) -> None:
            conn.execute(
                "INSERT INTO galadriel.telegram_command_log (from_id, chat_id, command, accepted, result) "
                "VALUES (%s,%s,%s,%s,%s)",
                (fid, cid, cmd, ok, res),
            )

        def decide(pid: int, decision: str) -> str:
            from engine.mem.approvals import decide as _decide  # noqa: PLC0415

            try:
                r = _decide(pid, decision, "TELEGRAM", self._now())
            except ValueError as exc:
                return f"Not done: {exc}"
            return f"Proposal #{pid} {r['status']} — {r['change']}."

        def view(kind: str) -> Callable[[], str]:
            def f() -> str:
                now = self._now()
                snap, rec = self._latest(now), recorder_status(now)
                events = render.todays_events(dict(opt.EVENT_CALENDAR or {}), now.date())
                if kind == "status":
                    return render.status_text(snap, rec, now)
                if kind == "update":
                    return render.update_text(snap, rec, events, now)
                if kind == "position":
                    return "\n".join(render._positions(snap)) if snap else "Engine not running — no positions."
                if kind == "pnl":
                    p = (snap or {}).get("pnl_today") or {}
                    return "\n".join(
                        [render._pnl_line("LIVE", p.get("LIVE")), render._pnl_line("PAPER", p.get("PAPER"))]
                    )
                if kind == "approvals":
                    from engine.mem.approvals import load  # noqa: PLC0415

                    return render.approvals_text(load())
                if kind == "stop_confirm":
                    return render.stop_confirm_text(now, int(sysc.TG_STOP_CONFIRM_SEC))
                return render.HELP

            return f

        return Router(
            self.owner_user_id,
            self.owner_chat_id,
            int(sysc.TG_STOP_CONFIRM_SEC),
            enqueue,
            {k: view(k) for k in ("status", "update", "position", "pnl", "help", "stop_confirm", "approvals")},
            self._now,
            logrow,
            decide,
        )

    def _reply(self, text: str, token: str | None = None) -> None:
        for part in render.split_message(text):
            self.pacer.wait()
            self.api.send_message(self.owner_chat_id, part, confirm_token=token)
            token = None

    def _poll_loop(self) -> None:
        offset: int | None = None
        with self._conn() as conn:
            router = self._router(conn)
            while not self.stop.is_set():
                try:
                    ups = self.api.get_updates(offset, int(self.cfg.tg.TG_POLL_TIMEOUT_SEC))
                except (TelegramError, OSError) as exc:
                    log.warning("getUpdates: %s", exc)
                    time.sleep(5)
                    continue
                for u in ups:
                    offset = int(u["update_id"]) + 1
                    try:
                        if "message" in u:
                            r = router.on_message(u["message"])
                        elif "callback_query" in u:
                            cb = u["callback_query"]
                            r = router.on_callback(cb)
                            if r is not None:
                                self.api.answer_callback(str(cb["id"]), r.text)
                        else:
                            r = None
                        if r is not None:
                            self._reply(r.text, r.confirm_token)
                    except (TelegramError, OSError, psycopg.Error) as exc:
                        log.error("telegram update %s: %s", u.get("update_id"), exc)

    def _send_loop(self) -> None:
        sysc = self.cfg.tg
        with self._conn() as conn:
            sender = Sender(
                Outbox(conn, float(sysc.TG_ERROR_DEDUP_SEC)),
                lambda text, silent: self.api.send_message(self.owner_chat_id, text, silent=silent),
                self.pacer,
                self._now,
                time.sleep,
                int(sysc.TG_MAX_ATTEMPTS),
                float(sysc.TG_LATE_SEC),
                frozenset(str(x) for x in sysc.TG_SILENT_CATEGORIES),
                log.error,
            )
            while not self.stop.is_set():
                try:
                    if not sender.step():
                        time.sleep(1.0)
                except psycopg.Error as exc:
                    log.error("outbox: %s", exc)
                    time.sleep(5)

    def _schedule_loop(self) -> None:
        with self._conn() as conn:
            gap = max(0.0, float(self.cfg.tg.TG_UPDATE_EVERY_MIN) * 60 - 90)  # the cadence, less a minute's jitter
            ob = Outbox(conn, float(self.cfg.tg.TG_ERROR_DEDUP_SEC), gap)
            sch = Scheduler(self.cfg, self._latest, recorder_status)
            while not self.stop.is_set():
                now = self._now()
                try:
                    for cat, text, mode in sch.tick(now):
                        ob.enqueue(cat, text, mode, now)
                except psycopg.Error as exc:
                    log.error("scheduler: %s", exc)
                self.stop.wait(60 - now.second)


def from_env(cfg: Any) -> TelegramService | None:
    """Build the service when Telegram is enabled and its secrets exist; otherwise None (logged)."""
    if not cfg.tg.TELEGRAM_ENABLED:
        return None
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    uid, cid = os.environ.get("TELEGRAM_OWNER_USER_ID", ""), os.environ.get("TELEGRAM_OWNER_CHAT_ID", "")
    dsn = os.environ.get("GATEWAY_DSN") or os.environ.get("ENGINE_DSN", "")
    if not tok or not dsn:
        log.warning("Telegram off: TELEGRAM_BOT_TOKEN or a database DSN is missing from /etc/galadriel/env")
        return None
    if not uid or not cid:
        log.warning("Telegram setup: owner ids missing — run tools/tg_setup.py after messaging the bot once")
        return None
    return TelegramService(cfg, dsn, tok, int(uid), int(cid))
