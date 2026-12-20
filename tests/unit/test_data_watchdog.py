"""Data watchdog (owner 2026-12-04): confirm all session that data is received and displayed live; when it is
not, start fetching again automatically."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from engine.plumbing import watchdog
from engine.plumbing.clock import IST
from engine.plumbing.watchdog import decide

ALL_ON = {"galadriel-recorder": True, "galadriel-live": True, "galadriel-agents": True}
FRI = dt.datetime(2026, 12, 4, 11, 0, 0, tzinfo=IST)


def st(now: dt.datetime, status: str = "LIVE", bad: tuple[str, ...] = ()) -> dict[str, Any]:
    desks = {d: {"ok": d not in bad, "age_sec": 1.0, "reason": "" if d not in bad else "x"} for d in
             ("orderbook", "indicators", "options", "strategies", "memory")}  # fmt: skip
    return {"ts": now.isoformat(timespec="seconds"), "status": status, "desks": desks}


def test_all_live_does_nothing() -> None:
    acts, mem = decide(FRI, st(FRI), ALL_ON, {})
    assert acts == []
    assert mem["fails"] == 0


def test_services_not_running_in_their_window_are_started() -> None:
    acts, _ = decide(FRI, st(FRI), {**ALL_ON, "galadriel-recorder": False, "galadriel-agents": False}, {})
    assert ("START", "galadriel-recorder", "not running in its window") in acts
    assert ("START", "galadriel-agents", "not running in its window") in acts
    late = FRI.replace(hour=15, minute=40)  # the recorder stores data until 15:45 (owner 2026-12-21 03:52)
    acts, _ = decide(late, st(late), {**ALL_ON, "galadriel-recorder": False}, {})
    assert ("START", "galadriel-recorder", "not running in its window") in acts
    later = FRI.replace(hour=15, minute=50)
    acts, _ = decide(later, st(later), {**ALL_ON, "galadriel-recorder": False}, {})
    assert acts == []  # after 15:45 the recorder is not restarted
    sat = FRI + dt.timedelta(days=1)
    assert decide(sat, None, {}, {})[0] == []  # weekends: nothing


def test_hung_live_view_is_restarted_with_a_cooldown() -> None:
    old = st(FRI - dt.timedelta(seconds=90))
    acts, mem = decide(FRI, old, ALL_ON, {})
    assert acts == [("RESTART", "galadriel-live", "status file 90 s old")]
    acts, mem = decide(FRI + dt.timedelta(seconds=30), old, ALL_ON, mem)
    assert acts == []  # cooling down: the restarted view is loading
    acts, _ = decide(FRI + dt.timedelta(seconds=200), old, ALL_ON, mem)
    assert acts
    assert acts[0][0] == "RESTART"


def test_catching_up_is_left_to_finish() -> None:
    acts, mem = decide(FRI, st(FRI, "CATCHING_UP", ("orderbook", "indicators", "options")), ALL_ON, {})
    acts2, _ = decide(FRI + dt.timedelta(seconds=15), st(FRI, "CATCHING_UP"), ALL_ON, mem)
    assert acts == []
    assert acts2 == []


def test_failed_feed_is_refreshed_after_two_checks_then_cools_down() -> None:
    bad = st(FRI, bad=("options",))
    acts, mem = decide(FRI, bad, ALL_ON, {})
    assert acts == []  # one failed check: could be a blip
    t2 = FRI + dt.timedelta(seconds=15)
    acts, mem = decide(t2, st(t2, bad=("options",)), ALL_ON, mem)
    assert acts == [("REFRESH", "feeds", "input failed: options")]
    t3 = t2 + dt.timedelta(seconds=15)
    acts, mem = decide(t3, st(t3, bad=("options",)), ALL_ON, mem)
    assert acts == []  # cooldown
    t4 = t2 + dt.timedelta(seconds=75)
    acts, _ = decide(t4, st(t4, bad=("options",)), ALL_ON, mem)
    assert acts == [("REFRESH", "feeds", "input failed: options")]


def test_stalled_recording_is_refreshed_and_a_manual_refresh_skips_the_debounce() -> None:
    acts, _ = decide(FRI, st(FRI, "STALLED"), ALL_ON, {}, forced=True)
    assert acts == [("REFRESH", "feeds", "recording stalled")]


def test_run_writes_the_request_the_recorder_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    eng = tmp_path / "engine"
    eng.mkdir()
    calls: list[tuple[str, ...]] = []

    def ctl(*a: str) -> bool:
        calls.append(a)
        return a[0] != "is-active" or "agents" not in a[-1]

    (eng / "watchdog_mem.json").write_text(json.dumps({"fails": 1}))
    (eng / "live_status.json").write_text(json.dumps(st(FRI, bad=("orderbook",))))
    rep = watchdog.run(False, FRI, ctl)
    assert ("start", "--no-block", "galadriel-agents.service") in calls
    req = json.loads((eng / "refresh_request.json").read_text())
    assert req["source"] == "WATCHDOG"
    assert "orderbook" in req["why"]
    assert any(a.startswith("refresh feeds") for a in rep["actions"])
    assert json.loads((eng / "refresh_watchdog.json").read_text())["actions"] == rep["actions"]
