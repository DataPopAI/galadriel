"""Where the engine keeps state on disk. One root, from GALADRIEL_STATE_DIR (default /var/lib/galadriel)."""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["cache_dir", "recordings_dir", "refresh_path", "sdk_log_dir", "state_dir", "token_path", "wal_dir"]


def state_dir() -> Path:
    return Path(os.environ.get("GALADRIEL_STATE_DIR", "/var/lib/galadriel"))


def _sub(name: str) -> Path:
    p = state_dir() / name
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


def sdk_log_dir() -> Path:
    """The Fyers SDK insists on writing log files; they go here, never into the working directory."""
    return _sub("sdk-logs")


def token_path() -> Path:
    return _sub("auth") / "fyers_token.enc"


def recordings_dir() -> Path:
    return _sub("recordings")


def wal_dir() -> Path:
    return _sub("wal")


def cache_dir() -> Path:
    """Immutable API results (expired contracts never change), so an interrupted backfill resumes free."""
    return _sub("cache")


def refresh_path(name: str = "request") -> Path:
    """The dashboard's Refresh (owner 2026-12-04): ``request`` (written by the gateway), ``recorder`` and
    ``services`` (what each of them did about it)."""
    return _sub("engine") / f"refresh_{name}.json"
