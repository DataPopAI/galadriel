"""guards.book_exclusions: the negative-registry and book rules that never ran live (audit 2026-12-06)."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

from engine.strat.guards import Candidate, book_exclusions
from engine.strat.registry import load_registry

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
CFG = SimpleNamespace(exe=SimpleNamespace(EXPIRY_CUTOFF_TIME="14:00"), strat=SimpleNamespace(EXPIRY_PIN_TOL_PTS=25))
REG = load_registry(15, 15)


def _c(sid: str, d: str = "CE", px: float = 25700.0) -> Candidate:
    return Candidate(sid, d, "AGAINST", "AGAINST", px, "2026-12-08T10:00:00+05:30")


def _x(**kw: object) -> dict[str, object]:
    base = {"now_ist": dt.datetime(2026, 12, 8, 11, 0, tzinfo=IST), "expiry_day": False, "profile_shape": "P",
            "adx": 20.0, "session_minutes_remaining": 200.0, "max_pain": 25500.0, "basis": 80.0}  # fmt: skip
    return {**base, **kw}


def test_clear_day_passes() -> None:
    assert book_exclusions(_c("sweep_reversal"), _x(), REG, CFG) == []


def test_expiry_day_after_cutoff_and_pinned() -> None:
    late = _x(expiry_day=True, now_ist=dt.datetime(2026, 12, 8, 14, 5, tzinfo=IST))
    assert any("after EXPIRY_CUTOFF_TIME" in b for b in book_exclusions(_c("sweep_reversal"), late, REG, CFG))
    pin = _x(expiry_day=True)
    assert any("pinned" in b for b in book_exclusions(_c("sweep_reversal", px=25590.0), pin, REG, CFG))  # spot 25,510
    assert book_exclusions(_c("sweep_reversal", px=25700.0), pin, REG, CFG) == []


def test_d_day_blocks_long_premium_except_a_break_clearing_the_prior_value_area() -> None:
    d = _x(profile_shape="D", prior_vah=25650.0, prior_val=25550.0)
    assert book_exclusions(_c("vp_ib_extension"), d, REG, CFG)
    assert book_exclusions(_c("sweep_reversal"), d, REG, CFG) == []  # reversals rotate a balanced day
    assert book_exclusions(_c("vp_value_area_acceptance", px=25660.0), d, REG, CFG) == []


def test_divergence_in_a_strong_trend_and_late_absorption() -> None:
    assert book_exclusions(_c("divergence_reversal"), _x(adx=31.0), REG, CFG)
    assert book_exclusions(_c("divergence_reversal"), _x(adx=29.0), REG, CFG) == []
    assert book_exclusions(_c("absorption_breakout"), _x(session_minutes_remaining=14.0), REG, CFG)


def test_unknown_inputs_fail_closed() -> None:
    assert book_exclusions(_c("sweep_reversal"), _x(expiry_day=None), REG, CFG)
    assert book_exclusions(_c("vp_ib_extension"), _x(profile_shape=None), REG, CFG)
