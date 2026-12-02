"""The engine's latest-value buffer on disk (SYSTEM_ARCHITECTURE §3.C): one JSON file, replaced atomically.

The engine (Phase 10) calls ``write_latest`` at each publish; the gateway, the dashboard WebSocket and the
Telegram bot only ever read the newest one (P3 consumers never slow a decision). A missing or stale file is
read as "engine not running", never as a quiet market.

Keys the readers use (all optional; a reader shows what is present):
``ts`` (ISO), ``rung`` (BOOT…TRADING), ``mode``, ``effective_mode``, ``arm_state``, ``blocking``,
``price``, ``auction_state``, ``iv_atm``, ``ivp``, ``positions`` [{group_id, symbol, lots, entry, mark,
open_r, stop_underlying, stop_premium, entered_ts, strategy_id, mode}], ``pnl_today`` {LIVE: {...},
PAPER: {...}}, ``ready`` {eligible: [...], ineligible_summary: [...]}, ``opportunities`` [{id, ts,
strategy_id, direction, relation, signal_price, level_id, level_price, status, reasons}].
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

from engine.plumbing.paths import state_dir

__all__ = ["latest_path", "read_latest", "write_latest"]


def latest_path() -> Path:
    p = state_dir() / "engine"
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p / "latest.json"


def write_latest(snapshot: dict[str, Any], path: Path | None = None) -> None:
    path = path or latest_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(snapshot, default=str))
    os.replace(tmp, path)


def read_latest(max_age_sec: float, now: dt.datetime, path: Path | None = None) -> dict[str, Any] | None:
    """The newest snapshot, or None when absent, unreadable or older than ``max_age_sec``."""
    path = path or latest_path()
    try:
        snap = json.loads(path.read_text())
        ts = dt.datetime.fromisoformat(str(snap["ts"]))
    except (OSError, ValueError, KeyError):
        return None
    if (now - ts).total_seconds() > max_age_sec:
        return None
    return dict(snap)
