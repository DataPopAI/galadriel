"""Owner 2026-12-17 08:30: with Settings.paper_trading False, START does not arm entries (data runs as before)."""

from __future__ import annotations

import datetime as dt
import threading
from types import SimpleNamespace
from typing import Any

from agents.runner import AgentRuntime
from agents.settings import Settings


def _rt(paper: bool) -> Any:
    alerts: list[tuple[str, str]] = []
    rt = SimpleNamespace(s=SimpleNamespace(paper_trading=paper), armed=False, unread_disarmed=False, alerts=alerts,
                         alert=lambda now, kind, msg: alerts.append((kind, msg)),
                         orch=SimpleNamespace(supervisor=SimpleNamespace(lock=threading.Lock())),
                         book=SimpleNamespace(position=None), view=None)  # fmt: skip
    return rt


def test_default_is_off() -> None:
    assert Settings().paper_trading is False


def test_start_does_not_arm_when_paper_trading_is_off() -> None:
    now = dt.datetime(2026, 12, 17, 9, 20)
    rt = _rt(False)
    AgentRuntime.set_armed(rt, True, now)
    AgentRuntime.set_armed(rt, True, now)
    assert rt.armed is False
    assert [k for k, _ in rt.alerts] == ["PAPER_TRADING_OFF"]  # said once


def test_start_arms_when_paper_trading_is_on() -> None:
    rt = _rt(True)
    AgentRuntime.set_armed(rt, True, dt.datetime(2026, 12, 17, 9, 20))
    assert rt.armed is True
