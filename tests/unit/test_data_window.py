"""Every input is fetched and stored until 15:45 (owner 2026-12-21 03:52)."""

from __future__ import annotations

import datetime as dt

from engine.plumbing.recorder_service import chain_window, data_end
from engine.plumbing.watchdog import WINDOWS
from shared.config import startup


def test_data_is_fetched_and_stored_until_1545() -> None:
    cfg = startup()
    assert data_end(cfg) == dt.time(15, 45)
    assert chain_window(cfg) == (dt.time(9, 15), dt.time(15, 45))
    assert WINDOWS["galadriel-recorder"][1] == dt.time(15, 45)
    # the F&O session the analysis and charts follow is unchanged
    assert tuple(cfg.opt.CHAIN_POLL_WINDOW) == ("09:15", "15:30")
