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
    assert cm.HANDLERS == ("start", "stop", "update", "status", "position", "pnl", "help")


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
