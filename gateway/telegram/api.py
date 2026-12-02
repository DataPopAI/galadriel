"""Thin Telegram Bot API client and the one-message-per-second pacer (TELEGRAM_SPEC §2, §5)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import requests

__all__ = ["BotApi", "Pacer", "TelegramError"]


class TelegramError(RuntimeError):
    def __init__(self, msg: str, retry_after: float | None = None) -> None:
        super().__init__(msg)
        self.retry_after = retry_after


@dataclass
class Pacer:
    """≤ 1 message per ``min_interval`` across every sender (one chat), and 429 ``retry_after`` honoured."""

    min_interval: float
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    _last: float = -1e18
    _hold_until: float = -1e18
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def wait(self) -> None:
        with self._lock:
            now = self.clock()
            due = max(self._last + self.min_interval, self._hold_until)
            if due > now:
                self.sleep(due - now)
            self._last = self.clock()

    def hold(self, seconds: float) -> None:
        with self._lock:
            self._hold_until = max(self._hold_until, self.clock() + seconds)


@dataclass
class BotApi:
    token: str
    timeout: float = 40.0
    session: requests.Session = field(default_factory=requests.Session)

    def _call(self, method: str, **params: Any) -> Any:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        r = self.session.post(url, json=params, timeout=self.timeout)
        try:
            body = r.json()
        except ValueError as exc:
            raise TelegramError(f"{method}: HTTP {r.status_code}") from exc
        if not body.get("ok"):
            ra = (body.get("parameters") or {}).get("retry_after")
            raise TelegramError(f"{method}: {body.get('error_code')} {body.get('description')}", ra)
        return body.get("result")

    def get_me(self) -> Any:
        return self._call("getMe")

    def delete_webhook(self) -> Any:
        return self._call("deleteWebhook", drop_pending_updates=False)

    def set_commands(self, commands: list[tuple[str, str]]) -> Any:
        return self._call("setMyCommands", commands=[{"command": c, "description": d} for c, d in commands])

    def get_updates(self, offset: int | None, timeout: int) -> list[dict[str, Any]]:
        res = self._call("getUpdates", offset=offset, timeout=timeout, allowed_updates=["message", "callback_query"])
        return list(res or [])

    def send_message(self, chat_id: int, text: str, silent: bool = False, confirm_token: str | None = None) -> int:
        params: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_notification": silent,
            "disable_web_page_preview": True,
        }
        if confirm_token:
            params["reply_markup"] = json.loads(
                json.dumps(
                    {
                        "inline_keyboard": [
                            [{"text": "Confirm STOP — flatten all", "callback_data": f"stop:{confirm_token}"}]
                        ]
                    }
                )
            )
        return int(self._call("sendMessage", **params)["message_id"])

    def answer_callback(self, callback_id: str, text: str = "") -> Any:
        return self._call("answerCallbackQuery", callback_query_id=callback_id, text=text[:190])
