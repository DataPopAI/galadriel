"""TELEGRAM_SPEC §9 tests 1, 2, 4, 7 (pacing), 11, plus the owner's 2026-12-02 additions:
plain-word commands, the event alert, unprompted updates and opportunity messages."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from gateway.telegram import commands as cm
from gateway.telegram import render
from gateway.telegram.api import Pacer
from gateway.telegram.service import Scheduler
from shared.config import startup

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
OWNER, CHAT = 111, 111


class Clock:
    def __init__(self) -> None:
        self.t = dt.datetime(2026, 12, 4, 9, 30, tzinfo=IST)

    def __call__(self) -> dt.datetime:
        return self.t


def _router(clock: Clock) -> tuple[cm.Router, list[tuple[str, str]], list[tuple[Any, ...]]]:
    queued: list[tuple[str, str]] = []
    logs: list[tuple[Any, ...]] = []

    def enqueue(c: str, s: str) -> int:
        queued.append((c, s))
        return len(queued)

    views = {k: (lambda k=k: f"<{k}>") for k in ("status", "update", "position", "pnl", "help", "stop_confirm")}
    return cm.Router(OWNER, CHAT, 30, enqueue, views, clock, lambda *a: logs.append(a)), queued, logs


def _msg(text: str, uid: int = OWNER, cid: int = CHAT, kind: str = "private") -> dict[str, Any]:
    return {"from": {"id": uid}, "chat": {"id": cid, "type": kind}, "text": text}


def test_plain_words_and_slash_commands_parse() -> None:
    for t, c in (("Start", "start"), ("/stop", "stop"), (" UPDATE ", "update"), ("/pnl@galadriel_bot", "pnl"),
                 ("positions", "position"), ("buy now", None), ("", None)):  # fmt: skip
        assert cm.parse_command(t) == c


def test_stranger_gets_no_reply_and_one_log_row_per_minute() -> None:
    clock = Clock()
    r, queued, logs = _router(clock)
    assert r.on_message(_msg("Start", uid=999)) is None
    assert r.on_message(_msg("Stop", uid=999)) is None
    assert r.on_message(_msg("Start", kind="group")) is None
    assert queued == []
    assert sum(1 for x in logs if "TG_UNAUTHORISED" in x[2] and x[0] == 999) == 1


def test_stop_needs_the_button_within_30_s() -> None:
    clock = Clock()
    r, queued, _ = _router(clock)
    rep = r.on_message(_msg("stop"))
    assert rep is not None
    assert rep.confirm_token
    assert queued == []  # the word alone flattens nothing
    clock.t += dt.timedelta(seconds=31)
    late = r.on_callback({"from": {"id": OWNER}, "message": {"chat": {"id": CHAT, "type": "private"}},
                          "data": f"stop:{rep.confirm_token}"})  # fmt: skip
    assert late is not None
    assert "expired" in late.text
    assert queued == []
    rep = r.on_message(_msg("Stop"))
    assert rep is not None
    clock.t += dt.timedelta(seconds=10)
    ok = r.on_callback({"from": {"id": OWNER}, "message": {"chat": {"id": CHAT, "type": "private"}},
                        "data": f"stop:{rep.confirm_token}"})  # fmt: skip
    assert ok is not None
    assert queued == [("STOP", "TELEGRAM")]


def test_start_queues_and_update_is_read_only() -> None:
    r, queued, _ = _router(Clock())
    rep = r.on_message(_msg("Start"))
    assert rep is not None
    assert "dashboard" in rep.text
    assert queued == [("START", "TELEGRAM")]
    rep = r.on_message(_msg("update"))
    assert rep is not None
    assert rep.text == "<update>"
    assert len(queued) == 1


def test_no_risk_increasing_handler_exists() -> None:
    """Test 4: the closed handler list."""
    assert cm.HANDLERS == ("start", "stop", "update", "status", "position", "pnl", "help", "approvals", "reject",
                           "revoke")  # fmt: skip


def test_paper_label_and_html_escaping() -> None:
    assert render.mode_tag("PAPER") == "📝 PAPER — no order placed"
    o = {"id": "1", "ts": "2026-12-04T11:02:03+05:30", "strategy_id": "vp_lvn<x>", "direction": "CE",
         "relation": "WITH", "signal_price": 25010.5, "status": "REFUSED: ECS"}  # fmt: skip
    txt = render.opportunity(o, "PAPER")
    assert txt.startswith("📝 PAPER — no order placed")
    assert "vp_lvn&lt;x&gt;" in txt


def test_pacer_spaces_messages_and_honours_retry_after() -> None:
    t = [0.0]
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        t[0] += s

    p = Pacer(1.1, sleep=sleep, clock=lambda: t[0])
    for _ in range(3):
        p.wait()
    assert slept == pytest.approx([1.1, 1.1])
    p.hold(5.0)
    p.wait()
    assert slept[-1] == pytest.approx(5.0)


def test_event_alert_explains_the_rbi_day() -> None:
    cal = dict(startup().opt.EVENT_CALENDAR)
    ev = render.todays_events(cal, dt.date(2026, 12, 4))
    txt = render.event_alert(dt.date(2026, 12, 4), ev, None, 40, 60, "09:35")
    assert txt is not None
    assert "RBI Monetary Policy decision — 10:00–12:30" in txt
    assert "IV_CRUSH_RISK" in txt
    assert "from about 09:35 until 12:30" in txt  # 10:00 − 40 min = 09:20, but the open blackout ends 09:35
    assert (
        render.event_alert(dt.date(2026, 12, 3), render.todays_events(cal, dt.date(2026, 12, 3)), None, 40, 60, "09:35")
        is None
    )


def test_long_messages_split_at_lines() -> None:
    parts = render.split_message("\n".join(["x" * 100] * 100), 1000)
    assert all(len(p) <= 1000 for p in parts)
    assert "\n".join(parts).count("x") == 10000


def _sched(snap: dict[str, Any] | None, token: bool = True) -> Scheduler:
    return Scheduler(startup(), lambda now: snap, lambda now: {"token_today": token, "active": True})


def test_scheduler_event_auth_update_and_opportunity_dedup() -> None:
    t = dt.datetime(2026, 12, 4, 8, 40, tzinfo=IST)
    s = _sched(None, token=False)
    cats = [c for c, _, _ in s.tick(t)]
    assert cats == ["EVENT"]
    assert [c for c, _, _ in s.tick(t + dt.timedelta(minutes=5))] == ["AUTH"]
    assert s.tick(t + dt.timedelta(minutes=6)) == []  # once a day each
    opp = {"id": "a", "ts": "2026-12-04T11:00:00+05:30", "strategy_id": "vp_ib_extension", "direction": "CE",
           "signal_price": 25100.0, "status": "CANDIDATE"}  # fmt: skip
    snap: dict[str, Any] = {"ts": "x", "mode": "PAPER", "opportunities": [opp]}
    s2 = _sched(snap)
    t2 = dt.datetime(2026, 12, 3, 11, 0, tzinfo=IST)
    s2.sent_event_day = s2.sent_auth_day = t2.date()
    assert [c for c, _, _ in s2.tick(t2)] == ["UPDATE", "OPPORTUNITY"]
    snap["opportunities"] = [opp, {**opp, "id": "b"}]  # same strategy and direction 1 min later: deduplicated
    assert [c for c, _, _ in s2.tick(t2 + dt.timedelta(minutes=1))] == []
    snap["opportunities"] = [{**opp, "id": "c"}]
    out = s2.tick(t2 + dt.timedelta(minutes=30))
    assert [c for c, _, _ in out] == ["UPDATE", "OPPORTUNITY"]


def test_proposals_can_be_rejected_on_telegram_but_never_approved() -> None:
    """Owner 2026-12-07: Telegram announces weekend-review proposals; approving stays on the dashboard."""
    clock = Clock()
    seen: list[tuple[int, str]] = []
    views = {k: (lambda k=k: f"<{k}>") for k in ("status", "update", "position", "pnl", "help", "stop_confirm",
                                                 "approvals")}  # fmt: skip
    r = cm.Router(OWNER, CHAT, 30, lambda c, s: 1, views, clock, lambda *a: None,
                  lambda pid, d: (seen.append((pid, d)), f"#{pid} {d}")[1])  # fmt: skip
    assert r.on_message(_msg("reject 3")).text == "#3 REJECT"
    assert r.on_message(_msg("/revoke #4")).text == "#4 REVOKE"
    assert r.on_message(_msg("approve 3")).text.startswith("I understand")  # no such command
    assert r.on_message(_msg("Approvals")).text == "<approvals>"
    assert seen == [(3, "REJECT"), (4, "REVOKE")]


class FakeConn:
    """Enough of a connection for the outbox: rows are (category, text, created_ts)."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dt.datetime]] = []
        self._last: Any = None

    def execute(self, q: str, p: Any = ()) -> FakeConn:
        if q.startswith("SELECT 1"):
            if "category = 'UPDATE'" in q:
                hit = any(c == "UPDATE" and t > p[0] for c, _x, t in self.rows)
            elif "text = %s" in q:
                hit = any(c == p[0] and x == p[1] and t >= p[2] for c, x, t in self.rows)
            else:
                hit = any(c == p[0] and t >= p[1] for c, _x, t in self.rows)
            self._last = (1,) if hit else None
        elif q.startswith("INSERT"):
            self.rows.append((p[0], p[3], self.now))
            self._last = (len(self.rows),)
        else:
            self._last = None
        return self

    def fetchone(self) -> Any:
        return self._last


def test_a_gateway_restart_cannot_repeat_the_days_messages() -> None:
    """Owner 2026-12-07: the same message arrived several times a day — each deploy restarted the gateway and the
    scheduler's in-memory 'already sent' state with it. The outbox is now the memory."""
    from gateway.telegram.outbox import Outbox

    c = FakeConn()
    ob = Outbox(c, 300.0, 28 * 60)
    t = dt.datetime(2026, 12, 7, 8, 40, tzinfo=IST)
    for i in range(3):  # three restarts in one morning
        c.now = t + dt.timedelta(minutes=i * 7)
        ob.enqueue("EVENT", f"alert {i}", None, c.now)
        ob.enqueue("AUTH", "login needed", None, c.now)
        ob.enqueue("OPPORTUNITY", "sweep CE 25600", None, c.now)
        ob.enqueue("UPDATE", f"update {i}", None, c.now)
    assert [r[0] for r in c.rows] == ["EVENT", "AUTH", "OPPORTUNITY", "UPDATE"]
    c.now = t + dt.timedelta(minutes=30)
    ob.enqueue("UPDATE", "update later", None, c.now)  # the cadence still runs
    c.now = t + dt.timedelta(days=1)
    ob.enqueue("EVENT", "tomorrow's alert", None, c.now)  # a new day
    assert [r[1] for r in c.rows][-2:] == ["update later", "tomorrow's alert"]


def test_a_retried_long_message_resumes_after_the_parts_already_sent() -> None:
    from gateway.telegram.api import TelegramError
    from gateway.telegram.outbox import Sender

    sent: list[str] = []
    calls = {"n": 0}

    def send(text: str, silent: bool) -> int:
        calls["n"] += 1
        if calls["n"] == 2:
            raise TelegramError("429", retry_after=1)
        sent.append(text[:5])
        return calls["n"]

    class OB:
        done = False

        def next_unsent(self, m: int) -> Any:
            return None if self.done else (7, "UPDATE", "A" * 4000 + "\n" + "B" * 4000, Clock()(), 0)

        def mark_sent(self, *a: Any) -> None:
            self.done = True

        def mark_failed_attempt(self, *a: Any) -> None: ...

    snd = Sender(OB(), send, Pacer(0.0, lambda s: None), Clock(), lambda s: None, 20, 1e9, frozenset(), lambda s: None)  # type: ignore[arg-type]
    snd.step()  # part 1 sent, part 2 hits a 429
    snd.step()  # resumes with part 2 only
    assert sent == ["AAAAA", "BBBBB"]
