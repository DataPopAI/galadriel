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
    assert p["ready"] is True
    assert p["side"] == "CE"
    assert p["checks"]["vwap"] is None  # no VWAP in the quote yet: skipped, not failed
    assert "check skipped" in p["why"]


def test_each_failed_in_play_check_unselects() -> None:
    assert _pick(grade="LOW")["selected"] is False
    assert _pick(bias="PE")["selected"] is False
    assert _pick(avg_vol=30_000_000.0)["selected"] is False  # quiet volume
    assert _pick(now=dt.datetime(2026, 12, 30, 9, 25, tzinfo=IST))["selected"] is False  # the first candle
    assert "not shortlisted" in _pick(grade="LOW")["why"]


def test_under_resistance_is_shortlisted_but_waits() -> None:
    p = _pick(levels=[{"price": 3360.0}])  # 0.09 ATR to resistance
    assert p["selected"] is True
    assert p["ready"] is False
    assert p["waits"] == ["room"]
    assert "WAIT" in p["why"]


def test_vwap_side_counts_when_the_quote_has_it() -> None:
    above = pick(_eq(atp=3320.0), atr=85.0, avg_vol=3e6, grade="HIGH", bias="CE", levels=LV, now=NOW)
    below = pick(_eq(atp=3360.0), atr=85.0, avg_vol=3e6, grade="HIGH", bias="CE", levels=LV, now=NOW)
    assert above is not None
    assert above["selected"] is True
    assert below is not None
    assert below["selected"] is False  # the wrong side of VWAP: not in play


def test_open_air_counts_as_room() -> None:
    assert _pick(levels=[{"price": 3200.0}])["room_atr"] is None
    assert _pick(levels=[{"price": 3200.0}])["ready"] is True


def test_an_extended_mover_is_marked_extended_not_selected() -> None:
    p = pick(_eq(high=3380.0, low=3240.0, ltp=3375.0), atr=85.0, avg_vol=3e6, grade="HIGH", bias="CE",
             levels=[{"price": 3460.0}], now=NOW)  # fmt: skip  # 140 pts = 1.65 ATR, room 1 ATR
    assert p is not None
    assert p["selected"] is True
    assert p["ready"] is False
    assert p["extended"] is True
    assert "extended" in p["why"]


def test_relative_strength_against_the_market() -> None:
    ahead = pick(_eq(prev_close=3264.0), atr=85.0, avg_vol=3e6, grade="HIGH", bias="CE", levels=LV, now=NOW,
                 market_chg=0.4)  # fmt: skip  # +2.72 % vs +0.4 %
    lagging = pick(_eq(prev_close=3264.0), atr=85.0, avg_vol=3e6, grade="HIGH", bias="CE", levels=LV, now=NOW,
                   market_chg=2.6)  # fmt: skip
    assert ahead is not None
    assert ahead["selected"] is True
    assert ahead["rs_pp"] > 2
    assert lagging is not None
    assert lagging["selected"] is False


def test_entry_hint_from_the_opening_range() -> None:
    inside = pick(_eq(), atr=85.0, avg_vol=3e6, grade="HIGH", bias="CE", levels=LV, now=NOW, or_hi=3360.0, or_lo=3262.0)
    past = pick(_eq(), atr=85.0, avg_vol=3e6, grade="HIGH", bias="CE", levels=LV, now=NOW, or_hi=3330.0, or_lo=3262.0)
    assert inside is not None
    assert "break above the first-15-min high 3,360.00" in inside["entry"]
    assert past is not None
    assert "pullback" in past["entry"]
    assert "Entry:" in past["why"]


def test_sticky_tick_colours() -> None:
    from engine.plumbing.swing_view import _tick

    st = {"day": "2026-12-30", "side": "CE", "since": "2026-12-30T09:39:00+05:30"}
    ready = _pick()
    _tick(ready, st, {"ltp": 3352.7, "atp": 3320.0}, (NOW.date(), 3340.0, 3262.0))
    assert ready["tick"] == "green"
    faded = _pick(bias="PE")  # no longer in play for CE
    _tick(faded, st, {"ltp": 3352.7, "atp": 3320.0}, (NOW.date(), 3340.0, 3262.0))
    assert faded["tick"] == "red"
    assert "MOMENTUM FADED" in faded["why"]
    gone = _pick()
    _tick(gone, st, {"ltp": 3300.0, "atp": 3320.0}, (NOW.date(), 3340.0, 3262.0))  # below VWAP
    assert gone["tick"] == "gray"
    assert "below VWAP" in gone["why"]
    fresh = _pick()
    _tick(fresh, None, {"ltp": 3352.7}, None)  # not sticky: plain green / amber
    assert fresh["tick"] == "green"
