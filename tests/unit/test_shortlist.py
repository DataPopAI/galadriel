"""The watchlist's day-trade shortlist ✓ (engine/opt/shortlist.py, owner 2026-12-30)."""

from __future__ import annotations

import datetime as dt

from engine.opt.shortlist import pick
from engine.plumbing.clock import IST

NOW = dt.datetime(2026, 12, 30, 9, 45, tzinfo=IST)  # 30 minutes in
LV = [{"price": 3400.0}, {"price": 3200.0}]


def _eq(**kw: float) -> dict[str, float]:
    base = {"ltp": 3352.7, "open": 3270.0, "high": 3356.0, "low": 3262.0, "vol": 900_000}
    return base | kw


def _pick(**kw: object) -> dict:  # type: ignore[type-arg]
    args = {"atr": 85.0, "avg_vol": 3_000_000.0, "grade": "MEDIUM", "bias": "CE", "levels": LV, "now": NOW}
    args.update(kw)
    out = pick(_eq(), **args)  # type: ignore[arg-type]
    assert out is not None
    return out


def test_a_strong_liquid_aligned_mover_with_room_is_selected() -> None:
    p = _pick()
    assert p["selected"] is True
    assert p["side"] == "CE"
    assert p["checks"]["vwap"] is None  # no VWAP in the quote yet: skipped, not failed
    assert "check skipped" in p["why"]


def test_each_failed_check_unselects() -> None:
    assert _pick(grade="LOW")["selected"] is False
    assert _pick(bias="PE")["selected"] is False
    assert _pick(levels=[{"price": 3360.0}])["selected"] is False  # 0.09 ATR to resistance
    assert _pick(avg_vol=30_000_000.0)["selected"] is False  # quiet volume
    assert _pick(now=dt.datetime(2026, 12, 30, 9, 25, tzinfo=IST))["selected"] is False  # the first candle
    assert "not selected" in _pick(grade="LOW")["why"]


def test_vwap_side_counts_when_the_quote_has_it() -> None:
    above = pick(_eq(atp=3320.0), atr=85.0, avg_vol=3e6, grade="HIGH", bias="CE", levels=LV, now=NOW)
    below = pick(_eq(atp=3360.0), atr=85.0, avg_vol=3e6, grade="HIGH", bias="CE", levels=LV, now=NOW)
    assert above is not None
    assert above["selected"] is True
    assert below is not None
    assert below["selected"] is False


def test_open_air_counts_as_room() -> None:
    assert _pick(levels=[{"price": 3200.0}])["room_atr"] is None
    assert _pick(levels=[{"price": 3200.0}])["selected"] is True
