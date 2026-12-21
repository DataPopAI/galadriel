"""Who won each 5-minute candle on order flow (owner 2026-12-21 12:38)."""

from __future__ import annotations

import datetime as dt

from engine.ind.candle_winner import aggregate, judge, winners

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
T0 = dt.datetime(2026, 12, 21, 9, 15, tzinfo=IST)


def _c(o, h, lo, c, v, d, cells=(), last=None):  # noqa: PLR0917
    return {"t": T0, "o": o, "h": h, "l": lo, "c": c, "v": v, "delta": d, "cells": list(cells), "last_delta": last}


def test_green_candle_with_buyers_absorbed_was_won_by_sellers() -> None:
    w = judge(_c(100, 110, 99, 102, 1000, 300), [])  # green, +30 % delta, closed at 27 % of the range
    assert w["color"] == "GREEN"
    assert w["winner"] == "SELLERS"
    assert "buyers absorbed" in w["why"]


def test_red_candle_with_sellers_absorbed_was_won_by_buyers() -> None:
    w = judge(_c(105, 106, 95, 104, 1000, -250), [])  # red, −25 % delta, closed at 82 % of the range
    assert w["color"] == "RED"
    assert w["winner"] == "BUYERS"


def test_effort_and_result_agree() -> None:
    assert judge(_c(100, 108, 99, 107, 1000, 200), [])["winner"] == "BUYERS"
    assert judge(_c(107, 108, 99, 100, 1000, -200), [])["winner"] == "SELLERS"


def test_heavy_buying_that_went_nowhere_is_absorbed() -> None:
    w = judge(_c(100, 104, 96, 100.5, 1000, 400), [])  # +40 %, closed mid-range
    assert w["winner"] == "SELLERS"
    assert "absorbed" in w["why"]


def test_buying_absorbed_at_the_high_from_the_footprint() -> None:
    cells = [[109.0, 10, 400, 0], [105.0, 50, 100, 0], [101.0, 60, 40, 0]]  # most buying in the top 20 %
    w = judge(_c(100, 110, 99, 106, 1000, 80, cells, last=-40), [])  # green, closed at 64 %, below the top zone
    assert w["winner"] == "SELLERS"
    assert w["absorbed"] == "BUYERS"


def test_no_order_flow_is_price_only() -> None:
    w = judge(_c(100, 110, 99, 109, 1000, None), [])
    assert w["winner"] == "BUYERS"
    assert w["flow"] is False


def test_only_completed_candles_are_judged() -> None:
    rows = [{"t": (T0 + dt.timedelta(minutes=i)).isoformat(), "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.5,
             "v": 100.0, "delta": 20.0, "cells": [], "forming": i == 7} for i in range(8)]  # fmt: skip
    assert len(aggregate(rows)) == 1
    out = winners(rows)
    assert len(out) == 1
    assert out[0]["t"] == T0.isoformat()
