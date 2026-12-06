"""Owner authorisation and command routing (TELEGRAM_SPEC §3; owner rule 2026-12-02).

Commands arrive as ``/start`` or as the plain word (``Start``, ``stop``, ``UPDATE`` …), case-insensitive.
Authorisation runs first on every update: user id, chat id and a private chat must match the owner, or the
update is dropped with no reply and a rate-limited ``TG_UNAUTHORISED`` row.

**No handler can increase risk** (§1, test 4): START prepares a session (entries still need the dashboard
heartbeat), STOP only reduces risk and needs the inline confirmation within ``TG_STOP_CONFIRM_SEC``, the
rest are read-only. ``HANDLERS`` is the closed list the acceptance test enumerates.
"""

from __future__ import annotations

import datetime as dt
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = ["HANDLERS", "Reply", "Router", "parse_command"]

HANDLERS = ("start", "stop", "update", "status", "position", "pnl", "help", "approvals", "reject", "revoke")
ALIASES = {"positions": "position", "p&l": "pnl", "pl": "pnl", "updates": "update", "menu": "help"}


def parse_command(text: str | None) -> str | None:
    """'/stop', 'Stop', ' STOP ', '/stop@galadriel_bot' → 'stop'; anything else → None."""
    if not text:
        return None
    w = text.strip().split()[0].lower() if text.strip() else ""
    w = w.lstrip("/").split("@")[0]
    w = ALIASES.get(w, w)
    return w if w in HANDLERS else None


@dataclass(frozen=True)
class Reply:
    text: str
    confirm_token: str | None = None  # an inline "Confirm STOP" button carrying this token


@dataclass
class Router:
    """Routes one authorised message or button press. All side effects go through the injected callables."""

    owner_user_id: int
    owner_chat_id: int
    stop_confirm_sec: int
    enqueue_command: Callable[[str, str], int]  # (command, reason) -> engine_commands id
    render: Mapping[str, Callable[[], str]]  # read-only views: status, update, position, pnl, help
    clock: Callable[[], dt.datetime]
    log: Callable[[int, int, str, bool, str], None]  # (from_id, chat_id, command, accepted, result)
    # weekend-review proposals: (proposal id, "REJECT" | "REVOKE") -> reply. Both reduce risk; there is no
    # approve here by design (engine/mem/approvals.py)
    decide: Callable[[int, str], str] | None = None
    pending_stop: dict[str, dt.datetime] = field(default_factory=dict)
    _unauth_last: dict[int, dt.datetime] = field(default_factory=dict)

    def authorised(self, from_id: int | None, chat_id: int | None, chat_type: str | None) -> bool:
        return from_id == self.owner_user_id and chat_id == self.owner_chat_id and chat_type == "private"

    def _unauthorised(self, from_id: int, chat_id: int, text: str) -> None:
        now = self.clock()
        last = self._unauth_last.get(from_id)
        if last is None or (now - last).total_seconds() >= 60:
            self._unauth_last[from_id] = now
            self.log(from_id, chat_id, f"TG_UNAUTHORISED {text[:64]}", False, "dropped")

    def on_message(self, msg: Mapping[str, Any]) -> Reply | None:
        frm, chat = msg.get("from") or {}, msg.get("chat") or {}
        fid, cid, text = int(frm.get("id", 0)), int(chat.get("id", 0)), str(msg.get("text") or "")
        if not self.authorised(fid, cid, chat.get("type")):
            self._unauthorised(fid, cid, text)
            return None  # a reply would confirm the bot is live
        cmd = parse_command(text)
        if cmd is None:
            self.log(fid, cid, text[:64], True, "unknown")
            return Reply(
                "I understand: Start, Stop, Update, Status, Position, PnL, Approvals, Reject N, Revoke N, Help."
            )
        if cmd == "start":
            cid_ = self.enqueue_command("START", "TELEGRAM")
            self.log(fid, cid, "start", True, f"queued #{cid_}")
            return Reply(
                f"START received {self.clock():%H:%M:%S} — queued #{cid_}. The session prepares; entries need the "
                "dashboard open."
            )
        if cmd == "stop":
            token = secrets.token_hex(8)
            self.pending_stop = {token: self.clock()}  # only the newest request can be confirmed
            self.log(fid, cid, "stop", True, "confirm requested")
            return Reply(self.render["stop_confirm"](), confirm_token=token)
        if cmd in ("reject", "revoke"):
            parts = text.strip().split()
            if self.decide is None or len(parts) < 2 or not parts[1].lstrip("#").isdigit():
                return Reply(f"Usage: {cmd.capitalize()} N (the proposal number from Approvals).")
            res = self.decide(int(parts[1].lstrip("#")), cmd.upper())
            self.log(fid, cid, f"{cmd} {parts[1]}", True, res[:64])
            return Reply(res)
        self.log(fid, cid, cmd, True, "shown")
        return Reply(self.render[cmd]())

    def on_callback(self, cb: Mapping[str, Any]) -> Reply | None:
        frm = cb.get("from") or {}
        chat = (cb.get("message") or {}).get("chat") or {}
        fid, cid = int(frm.get("id", 0)), int(chat.get("id", 0))
        if not self.authorised(fid, cid, chat.get("type")):
            self._unauthorised(fid, cid, f"callback {cb.get('data', '')}")
            return None
        data = str(cb.get("data") or "")
        if not data.startswith("stop:"):
            return None
        token = data.split(":", 1)[1]
        asked = self.pending_stop.pop(token, None)
        now = self.clock()
        if asked is None or (now - asked).total_seconds() > self.stop_confirm_sec:
            self.log(fid, cid, "stop-confirm", False, "expired")
            return Reply("STOP confirmation expired — nothing was done. Send Stop again if you still want it.")
        cmd_id = self.enqueue_command("STOP", "TELEGRAM")
        self.log(fid, cid, "stop-confirm", True, f"queued #{cmd_id}")
        return Reply(f"STOP received {now:%H:%M:%S} — flattening (command #{cmd_id}).")
