"""Data watchdog (owner 2026-12-04): confirm all session that market data is received and displayed live
across the system, and when it is not, start fetching again automatically — no button needed.

Runs as root every 15 s from ``galadriel-watchdog.timer`` (``--once``), and once per dashboard Refresh from
``galadriel-refresh.path`` (``--refresh``: the same checks, without the debounce). Each run:

* services — on a weekday, inside each window, a service that should be running and is not is started:
  recorder 08:50-15:30, live view 08:55-15:45, AI agents 08:56-15:45;
* live view — running but its status file older than ``LIVE_DEAD_SEC`` (hung, crash loop) → restarted, at
  most once per ``LIVE_RESTART_COOLDOWN_SEC``; a view that is only catching up after a restart is left to
  finish (it shows DATA UPDATE FAILED meanwhile);
* feeds — in market hours, when the view reports STALLED (the recorder stopped writing) or the Orderbook,
  Indicators or Options desk's own input check failed on ``FEED_FAIL_CHECKS`` consecutive checks, a refresh
  request is written: the recorder then reconnects silent sockets, restarts a dead chain / candle poller and
  re-fetches what was missed (``recorder_service._refresh``). At most once per ``AUTO_REFRESH_COOLDOWN_SEC``.

What it did is written to ``refresh_watchdog.json`` (IT desk). It never touches trading state, orders or
secrets; it only starts / restarts the Galadriel data services and writes the refresh request file.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from engine.plumbing.clock import IST
from engine.plumbing.paths import refresh_path, state_dir

__all__ = ["decide", "main"]

CHECK_SEC = 15
LIVE_DEAD_SEC = 45.0  # status file this old while the service runs: hung or crash-looping
LIVE_RESTART_COOLDOWN_SEC = 120.0  # a restarted view needs time to load the archive and start catching up
FEED_FAIL_CHECKS = 2  # consecutive failed checks (≈30 s) before the feeds are refreshed (no flicker)
AUTO_REFRESH_COOLDOWN_SEC = 60.0
FEED_DESKS = ("orderbook", "indicators", "options")
MARKET = (dt.time(9, 15), dt.time(15, 30))
WINDOWS = {  # service → (start, end) in which it should be running on a weekday
    "galadriel-recorder": (dt.time(8, 50), dt.time(15, 45)),  # records until 15:45 (owner 2026-12-21 03:52)
    "galadriel-live": (dt.time(8, 55), dt.time(15, 45)),
    "galadriel-agents": (dt.time(8, 56), dt.time(15, 45)),
}


def _in(t: dt.time, w: tuple[dt.time, dt.time]) -> bool:
    return w[0] <= t < w[1]


def _age(now: dt.datetime, ts: Any) -> float | None:
    try:
        return (now - dt.datetime.fromisoformat(str(ts))).total_seconds()
    except (TypeError, ValueError):
        return None


def decide(
    now: dt.datetime,
    status: Mapping[str, Any] | None,
    active: Mapping[str, bool],
    mem: Mapping[str, Any],
    forced: bool = False,
) -> tuple[list[tuple[str, str, str]], dict[str, Any]]:
    """Pure: what to do now. ``status`` is the live view's status file (None: absent / unreadable),
    ``active`` each service's systemd state, ``mem`` the previous run's memory. Returns the actions
    ``(kind, target, why)`` — kind START | RESTART | REFRESH — and the new memory."""
    out: list[tuple[str, str, str]] = []
    m = dict(mem)
    t = now.time()
    if now.weekday() >= 5:
        m["fails"] = 0
        return out, m
    for svc, w in WINDOWS.items():
        if _in(t, w) and not active.get(svc, False):
            out.append(("START", svc, "not running in its window"))
    live_on = active.get("galadriel-live", False)
    if _in(t, WINDOWS["galadriel-live"]) and live_on:
        age = None if status is None else _age(now, status.get("ts"))
        since = _age(now, m.get("live_restart_ts"))
        if (age is None or age > LIVE_DEAD_SEC) and (since is None or since > LIVE_RESTART_COOLDOWN_SEC):
            out.append(("RESTART", "galadriel-live",
                        "no status file" if age is None else f"status file {age:.0f} s old"))  # fmt: skip
            m["live_restart_ts"] = now.isoformat(timespec="seconds")
    if _in(t, MARKET) and status is not None and (_age(now, status.get("ts")) or 0.0) <= LIVE_DEAD_SEC:
        st = str(status.get("status"))
        desks = status.get("desks") or {}
        bad = [d for d in FEED_DESKS if not (desks.get(d) or {}).get("ok", True)]
        feed_bad = st == "STALLED" or (st == "LIVE" and bool(bad))
        m["fails"] = int(m.get("fails", 0)) + 1 if feed_bad else 0
        since = _age(now, m.get("refresh_ts"))
        if (
            feed_bad
            and (forced or m["fails"] >= FEED_FAIL_CHECKS)
            and (forced or since is None or since > AUTO_REFRESH_COOLDOWN_SEC)
        ):
            why = "recording stalled" if st == "STALLED" else "input failed: " + ", ".join(bad)
            out.append(("REFRESH", "feeds", why))
            m["refresh_ts"] = now.isoformat(timespec="seconds")
    else:
        m["fails"] = 0
    return out, m


def _read(p: Path) -> dict[str, Any] | None:
    try:
        v = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def _write(p: Path, obj: Any) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, default=str))
    os.chmod(tmp, 0o644)
    try:
        import pwd  # noqa: PLC0415

        u = pwd.getpwnam("galadriel")
        os.chown(tmp, u.pw_uid, u.pw_gid)
    except (KeyError, PermissionError, ImportError):
        pass
    os.replace(tmp, p)


def _systemctl(*args: str) -> bool:
    return subprocess.run(["systemctl", *args], check=False, capture_output=True).returncode == 0  # noqa: S603, S607


def run(forced: bool, now: dt.datetime | None = None, ctl: Callable[..., bool] = _systemctl) -> dict[str, Any]:
    now = now or dt.datetime.now(IST)
    eng = state_dir() / "engine"
    mem_p = eng / "watchdog_mem.json"
    status = _read(eng / "live_status.json")
    active = {s: ctl("is-active", "--quiet", f"{s}.service") for s in WINDOWS}
    actions, mem = decide(now, status, active, _read(mem_p) or {}, forced)
    done = []
    for kind, target, why in actions:
        if kind == "START":
            ok = ctl("start", "--no-block", f"{target}.service")
        elif kind == "RESTART":
            ok = ctl("restart", "--no-block", f"{target}.service")
        else:  # REFRESH: the recorder reconnects / revives / re-fetches (it watches this file)
            if not forced:
                _write(refresh_path("request"), {"id": None, "ts": now.isoformat(timespec="seconds"),
                                                 "source": "WATCHDOG", "why": why})  # fmt: skip
            ok = True
        done.append(f"{kind.lower()} {target}: {why}{'' if ok else ' (FAILED)'}")
    _write(mem_p, mem)
    rep = {"ts": now.isoformat(timespec="seconds"), "forced": forced, "status": (status or {}).get("status"),
           "actions": done or ["all data live: nothing to do"]}  # fmt: skip
    if done or forced:
        _write(refresh_path("services" if forced else "watchdog_last_action"), rep)
    _write(refresh_path("watchdog"), rep)
    return rep


def main() -> int:
    forced = "--refresh" in sys.argv[1:]
    rep = run(forced)
    print(json.dumps(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
