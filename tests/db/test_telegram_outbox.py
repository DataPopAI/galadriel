"""TELEGRAM_SPEC §9 tests 6 and 7 against the real outbox table: priority order, delayed header, 429."""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Iterator

import psycopg
import pytest

from gateway.telegram.api import Pacer, TelegramError
from gateway.telegram.outbox import Outbox, Sender
from tests.db.test_migrations import _wipe
from tools import migrate

DSN = os.environ.get("GALADRIEL_TEST_DSN")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="GALADRIEL_TEST_DSN not set")]
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


@pytest.fixture
def db() -> Iterator[psycopg.Connection]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        _wipe(conn)
        migrate.run(DSN, apply_pending=True, out=[])
        yield conn


def test_priority_late_header_and_retry_after(db: psycopg.Connection) -> None:
    now = dt.datetime.now(IST)
    ob = Outbox(db, 300)
    ob.enqueue("DAILY", "daily", "PAPER", now)
    ob.enqueue("ENTRY", "entry", "PAPER", now)
    ob.enqueue("ERROR", "boom", None, now)
    assert ob.enqueue("ERROR", "boom", None, now) is None  # identical ERROR coalesced
    sent: list[str] = []
    fail = [True]

    def send(text: str, silent: bool) -> int:
        if fail[0]:
            fail[0] = False
            raise TelegramError("429 Too Many Requests", retry_after=5)
        sent.append(text)
        return len(sent)

    t = [0.0]
    pacer = Pacer(1.1, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
    later = now + dt.timedelta(minutes=5)  # the gateway was down: every message is late
    s = Sender(ob, send, pacer, lambda: later, lambda _: None, 20, 60, frozenset({"DAILY"}), lambda _: None)
    while s.step():
        pass
    assert [x.split("\n", 1)[1] for x in sent] == ["boom", "entry", "daily"]  # ERROR › ENTRY › DAILY
    assert all(x.startswith("⏱ delayed — event at") for x in sent)
    assert t[0] >= 5.0  # the 429 held the queue for retry_after
    rows = db.execute("SELECT count(*) FROM galadriel.telegram_outbox WHERE sent_ts IS NOT NULL").fetchone()
    assert rows is not None
    assert rows[0] == 3


def test_engine_commands_are_append_only(db: psycopg.Connection) -> None:
    db.execute("INSERT INTO galadriel.engine_commands (command, source) VALUES ('START', 'TELEGRAM')")
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE galadriel.engine_commands SET command = 'STOP'")
    db.execute("UPDATE galadriel.engine_commands SET consumed_ts = now(), result = 'ok'")
