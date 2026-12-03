"""2026-12-04 audit: inputs that were computed or configured but never reached the strategies."""

from __future__ import annotations

import datetime as dt

from engine.plumbing.clock import IST
from engine.strat.inputs import NOT_BUILT_FIELDS, InputAssembler, _event_near

EV = {"RBI": {"date": "2026-12-04", "start": "10:00", "end": "12:30"}}


def test_event_window_is_15_min_either_side() -> None:
    day = dt.datetime(2026, 12, 4, tzinfo=IST)
    assert _event_near(EV, day.replace(hour=9, minute=44)) is False
    assert _event_near(EV, day.replace(hour=9, minute=45)) is True
    assert _event_near(EV, day.replace(hour=12, minute=45)) is True
    assert _event_near(EV, day.replace(hour=12, minute=46)) is False
    assert _event_near(EV, dt.datetime(2026, 12, 5, 10, 0, tzinfo=IST)) is False
    assert _event_near(None, day) is None


def test_adx_smile_profile_and_event_now_published() -> None:
    for k in ("adx", "smile_unfit", "macro_event_within_15min", "profile_quality_low"):
        assert k not in NOT_BUILT_FIELDS
    asm = InputAssembler(1, dt.time(9, 15), dt.time(15, 30), events=EV, adx_period=3)
    for i in range(12):  # a steady climb: ADX defined after ~2 × period bars
        asm.on_bar({"open": 100 + i, "high": 101 + i, "low": 99.5 + i, "close": 100.8 + i, "delta": 1, "volume": 10},
                   None, None)  # fmt: skip
    now = dt.datetime(2026, 12, 4, 11, 0, tzinfo=IST)
    ind = {"profile": {"session": {"poc": 1.0}}, "quality": {"flags": ["PROFILE_QUALITY_LOW"]}}
    x = asm.assemble(now, {}, ind, {"smile_unfit": True})
    assert x["adx"] is not None
    assert x["adx"] > 50
    assert x["smile_unfit"] is True
    assert x["macro_event_within_15min"] is True
    assert x["profile_quality_low"] is True
