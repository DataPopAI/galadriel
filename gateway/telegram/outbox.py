"""The durable outbox (TELEGRAM_SPEC §5): every notification is a ``telegram_outbox`` row before it is sent.

Priority ERROR › EXIT › ENTRY › SCALE_OUT › OPPORTUNITY › SESSION › EVENT › AUTH › UPDATE › DAILY. One chat,
so the sender paces ≤ 1 message per ``TG_MIN_INTERVAL_MS``; a 429 waits ``retry_after`` exactly; other
failures back off 2, 4, 8 … 60 s and after ``TG_MAX_ATTEMPTS`` the row is marked FAILED and
``TELEGRAM_DOWN`` raised. A message sent more than ``TG_LATE_SEC`` after its event carries a delayed header.
Identical ERRORs inside ``TG_ERROR_DEDUP_SEC`` coalesce into one row with a count.

Repeat guard (owner 2026-12-07: "telegram is re-sending same message for a day multiple times"). The
scheduler's memory (event alert sent today, sign-in reminder sent today, last update, opportunities seen) lives
in the gateway process, and every deploy restarts the gateway — so each restart re-sent the day's alerts. The
outbox itself is now the memory, so a restart cannot repeat anything:

* EVENT, AUTH and DAILY: at most one per category per IST day;
* UPDATE: none within ``update_gap_sec`` of the previous one (the configured cadence, so a restart does not
  send an extra update);
* every other category: the same text at most once per IST day.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from gateway.telegram.api import Pacer, TelegramError
from gateway.telegram.render import split_message

__all__ = ["PRIORITY", "Outbox", "Sender"]

PRIORITY = {
    "ERROR": 0,
    "EXIT": 1,
    "ENTRY": 2,
    "SCALE_OUT": 3,
    "OPPORTUNITY": 4,
    "APPROVAL": 5,  # a weekend-review rule proposal awaiting the owner (engine/mem/approvals.py)
    "SESSION": 5,
    "EVENT": 6,
    "AUTH": 7,
    "UPDATE": 8,
    "DAILY": 9,
}


class Conn(Protocol):
    def execute(self, query: Any, params: Any = ...) -> Any: ...


ONCE_PER_DAY = frozenset({"EVENT", "AUTH", "DAILY"})
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


@dataclass
class Outbox:
    conn: Conn
    dedup_sec: float
    update_gap_sec: float = 0.0

    def _seen(self, query: str, params: tuple[Any, ...]) -> bool:
        return self.conn.execute(query, params).fetchone() is not None

    def repeat(self, category: str, text: str, now: dt.datetime) -> bool:
        """True when this message would repeat one already in the outbox (see the module docstring)."""
        day0 = dt.datetime.combine(now.astimezone(IST).date(), dt.time(0), IST)
        if category in ONCE_PER_DAY:
            return self._seen("SELECT 1 FROM galadriel.telegram_outbox WHERE category = %s AND created_ts >= %s "
                              "LIMIT 1", (category, day0))  # fmt: skip
        if category == "UPDATE":
            return self.update_gap_sec > 0 and self._seen(
                "SELECT 1 FROM galadriel.telegram_outbox WHERE category = 'UPDATE' AND created_ts > %s LIMIT 1",
                (now - dt.timedelta(seconds=self.update_gap_sec),),
            )
        if category == "ERROR":
            return False  # ERRORs have their own coalescing window below
        return self._seen("SELECT 1 FROM galadriel.telegram_outbox WHERE category = %s AND text = %s "
                          "AND created_ts >= %s LIMIT 1", (category, text, day0))  # fmt: skip

    def enqueue(self, category: str, text: str, mode: str | None = None, now: dt.datetime | None = None) -> int | None:
        """Insert a row; a repeat (``repeat``) or an identical unsent ERROR inside the dedup window is skipped
        (None)."""
        if now is not None and self.repeat(category, text, now):
            return None
        if category == "ERROR" and now is not None:
            dup = self.conn.execute(
                "SELECT id FROM galadriel.telegram_outbox WHERE category = 'ERROR' AND text = %s AND sent_ts IS NULL "
                "AND created_ts > %s LIMIT 1",
                (text, now - dt.timedelta(seconds=self.dedup_sec)),
            ).fetchone()
            if dup is not None:
                return None
        row = self.conn.execute(
            "INSERT INTO galadriel.telegram_outbox (category, priority, mode, text) VALUES (%s,%s,%s,%s) RETURNING id",
            (category, PRIORITY[category], mode, text),
        ).fetchone()
        return int(row[0])

    def next_unsent(self, max_attempts: int) -> tuple[int, str, str, dt.datetime, int] | None:
        r = self.conn.execute(
            "SELECT id, category, text, created_ts, attempts FROM galadriel.telegram_outbox "
            "WHERE sent_ts IS NULL AND attempts < %s ORDER BY priority, created_ts LIMIT 1",
            (max_attempts,),
        ).fetchone()
        return None if r is None else (int(r[0]), str(r[1]), str(r[2]), r[3], int(r[4]))

    def mark_sent(self, oid: int, msg_id: int, now: dt.datetime) -> None:
        self.conn.execute(
            "UPDATE galadriel.telegram_outbox SET sent_ts = %s, telegram_message_id = %s, attempts = attempts + 1 "
            "WHERE id = %s",
            (now, msg_id, oid),
        )

    def mark_failed_attempt(self, oid: int, err: str, failed: bool) -> None:
        self.conn.execute(
            "UPDATE galadriel.telegram_outbox SET attempts = attempts + 1, last_error = %s WHERE id = %s",
            (("FAILED: " if failed else "") + err[:500], oid),
        )


@dataclass
class Sender:
    outbox: Outbox
    send: Callable[[str, bool], int]  # (text, silent) -> message id
    pacer: Pacer
    clock: Callable[[], dt.datetime]
    sleep: Callable[[float], None]
    max_attempts: int
    late_sec: float
    silent: frozenset[str]
    on_down: Callable[[str], None]
    # parts of a long (split) message already delivered: a retry resumes after them instead of re-sending
    # the first parts (a 429 on part 2 used to repeat part 1)
    progress: dict[int, int] = field(default_factory=dict)

    def step(self) -> bool:
        """Send at most one row. Returns False when the outbox is empty."""
        row = self.outbox.next_unsent(self.max_attempts)
        if row is None:
            return False
        oid, cat, text, created, attempts = row
        now = self.clock()
        if (now - created).total_seconds() > self.late_sec:
            text = f"⏱ delayed — event at {created.astimezone(now.tzinfo):%H:%M:%S}\n{text}"
        try:
            mid = 0
            parts = split_message(text)
            for i in range(self.progress.get(oid, 0), len(parts)):
                self.pacer.wait()
                mid = self.send(parts[i], cat in self.silent)
                self.progress[oid] = i + 1
            self.outbox.mark_sent(oid, mid, self.clock())
            self.progress.pop(oid, None)
        except TelegramError as exc:
            if exc.retry_after is not None:
                self.pacer.hold(float(exc.retry_after))
                return True  # not an attempt: Telegram asked us to wait, exactly
            failed = attempts + 1 >= self.max_attempts
            self.outbox.mark_failed_attempt(oid, str(exc), failed)
            if failed:
                self.on_down(f"TELEGRAM_DOWN: outbox row {oid} failed {self.max_attempts} times: {exc}")
            self.sleep(min(60.0, 2.0 ** (attempts + 1)))
        return True
