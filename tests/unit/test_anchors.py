"""Anchored level evidence (owner 2026-12-06): by anchor and by state, never a fixed session count."""

from __future__ import annotations

import datetime as dt
from typing import Any

from agents.plans import _room
from engine.ind import anchors as an
from engine.ind.key_levels import candidates, fast_zones


def day(d: str, o: float, h: float, lo: float, c: float) -> dict[str, Any]:
    return {"date": d, "o": o, "h": h, "l": lo, "c": c, "v": 1e6}


DAILY = [  # Thursday 2026-12-03 is "yesterday"; the previous week is 23-27 Nov; November is the previous month
    day("2026-11-20", 100, 140, 90, 120), day("2026-11-23", 120, 160, 110, 150), day("2026-11-24", 150, 170, 140, 160),
    day("2026-11-25", 160, 165, 120, 125), day("2026-11-26", 125, 130, 95, 100), day("2026-11-27", 100, 135, 98, 130),
    day("2026-12-01", 130, 150, 128, 145), day("2026-12-02", 145, 155, 135, 140), day("2026-12-03", 140, 148, 132, 146),
]  # fmt: skip


def test_calendar_anchors() -> None:
    a = an.calendar_anchors(DAILY, dt.date(2026, 12, 4), 147.0)
    assert (a["pdh"], a["pdl"], a["pdc"]) == (148, 132, 146)
    assert a["week_open"] == 130  # Monday 2026-12-01's open (no Monday-only session count)
    assert (a["pwh"], a["pwl"]) == (170, 95)
    assert (a["pmh"], a["pml"]) == (170, 90)
    monday = an.calendar_anchors(DAILY, dt.date(2026, 12, 7), 150.0)
    assert monday["week_open"] == 150  # first session of the week: today's own open
    assert (monday["pwh"], monday["pwl"]) == (155, 128)


def test_liquidity_pools_stay_until_taken() -> None:
    pools = an.liquidity_pools(DAILY, today_high=149.0, today_low=133.0)
    prices = {(p["kind"], p["price"]) for p in pools}
    assert ("HIGH", 170) in prices  # 24 Nov high, never traded through since
    assert ("LOW", 95) in prices
    taken = an.liquidity_pools(DAILY, today_high=171.0, today_low=133.0)
    assert ("HIGH", 170) not in {(p["kind"], p["price"]) for p in taken}


def bars(start: str, n: int, base: float = 100.0) -> list[dict[str, Any]]:
    t0 = dt.datetime.fromisoformat(start)
    return [{"t": (t0 + dt.timedelta(minutes=i)).isoformat(), "o": base, "h": base + 1 + (i % 7),
             "l": base - 1 - (i % 5), "c": base, "v": 100.0} for i in range(n)]  # fmt: skip


def test_initial_balance_only_once_complete() -> None:
    assert an.initial_balance(bars("2026-12-04T09:15:00+05:30", 50)) is None
    ib = an.initial_balance(bars("2026-12-04T09:15:00+05:30", 70))
    assert ib == (107.0, 95.0)


def test_profile_stats_poc_value_area_and_nodes() -> None:
    prof = [(p, v) for p, v in zip(range(100, 200, 5), [1, 2, 4, 8, 12, 8, 4, 2, 1, 1, 1, 2, 5, 9, 14, 9, 5, 2, 1, 1],
                                   strict=True)]  # fmt: skip
    st = an.profile_stats(prof)
    assert st["poc"] == 172.5
    assert st["val"] <= 125
    assert st["vah"] >= 180
    assert {122.5, 172.5} <= set(st["hvn"])
    assert any(lo >= 135 and hi <= 160 for lo, hi in st["lvn"])  # the gap between the two nodes


def test_anchored_vwap_adds_today_to_the_base() -> None:
    today = bars("2026-12-04T09:15:00+05:30", 2, 200.0)
    v = an.avwaps({"AVWAP week open": {"pv": 100.0 * 1000, "v": 1000}}, today, {})
    tp = sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in today)
    assert abs(v["AVWAP week open"] - (100_000 + tp) / 1200) < 1e-9
    ev = an.avwaps({}, today, {"AVWAP RBI": "2026-12-04T09:16:00+05:30"})
    assert ev["AVWAP RBI"] == (today[1]["h"] + today[1]["l"] + today[1]["c"]) / 3


def test_order_block_before_an_impulse_until_broken() -> None:
    b5 = [{"t": f"t{i}", "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.5, "v": 100.0} for i in range(20)]
    b5.append({"t": "ob", "o": 100.5, "h": 101.0, "l": 98.0, "c": 98.5, "v": 100.0})  # last down candle
    b5.append({"t": "imp", "o": 98.5, "h": 110.0, "l": 98.4, "c": 109.5, "v": 400.0})  # impulse up on volume
    b5.append({"t": "after", "o": 109.5, "h": 110.0, "l": 104.0, "c": 105.0, "v": 100.0})
    obs = an.order_blocks(b5)
    assert obs == [{"low": 98.0, "high": 101.0, "kind": "DEMAND", "t": "ob"}]
    b5.append({"t": "break", "o": 105.0, "h": 105.0, "l": 96.0, "c": 97.0, "v": 100.0})
    assert an.order_blocks(b5) == []


def test_every_source_votes_and_lvns_are_fast_zones_not_levels() -> None:
    body = {
        "session": {"date": "2026-12-04"},
        "bars": bars("2026-12-04T09:15:00+05:30", 70, 140.0),
        "previous": [{"session_date": "2026-12-03", "poc": 141.0, "vah": 146.0, "val": 135.0, "high": 148.0,
                      "low": 132.0, "close": 146.0}],
        "level_context": {"daily": DAILY, "avwap_base": {"AVWAP week open": {"pv": 140.0 * 10, "v": 10}},
                          "week_profile": [[p, v] for p, v in zip(range(100, 200, 5),
                                                                  [1, 2, 4, 8, 12, 8, 4, 2, 1, 1, 1, 2, 5, 9, 14, 9,
                                                                   5, 2, 1, 1], strict=True)]},
    }  # fmt: skip
    srcs = {c["source"] for c in candidates(body)}
    for s in ("prev-day close", "prev-week high", "prev-month low", "week open", "IB high", "IB low",
              "week POC", "AVWAP week open"):  # fmt: skip
        assert s in srcs, s
    assert any(s.startswith("untouched high") for s in srcs)
    assert not any("LVN" in s for s in srcs)
    assert fast_zones({**body, "bars": [{**body["bars"][-1], "c": 175.0}]})


def test_room_to_the_nearest_opposing_level() -> None:
    kl = [{"price": 25860, "low": 25855, "high": 25865, "role": "RESISTANCE", "score": 6, "sources": ["PDH"]},
          {"price": 25900, "low": 25895, "high": 25905, "role": "RESISTANCE", "score": 3, "sources": ["x"]},
          {"price": 25760, "low": 25755, "high": 25765, "role": "SUPPORT", "score": 4, "sources": ["y"]}]  # fmt: skip
    p: dict[str, Any] = {}
    _room(p, {"key_levels": kl}, 25840.0, 1.0, 20.0)
    assert p["room_pts"] == 15.0
    assert p["next_level"]["sources"] == ["PDH"]
    _room(p, {"key_levels": kl}, 25840.0, -1.0, 20.0)
    assert p["room_pts"] == 75.0


def test_entries_only_at_a_key_level_of_the_right_role() -> None:
    from agents.plans import at_key_level

    kl = [{"price": 25582, "low": 25578, "high": 25586, "role": "SUPPORT",
           "sources": ["prev-day low", "IB low"]},
          {"price": 25900, "low": 25896, "high": 25904, "role": "RESISTANCE",
           "sources": ["prev-week high"]}]  # fmt: skip
    v = {"key_levels": kl}
    assert at_key_level(v, 25590.0, "CE") == "at key support 25582 (prev-day low + IB low)"
    assert at_key_level(v, 25750.0, "CE") is None  # mid-range: a random price, no entry (2026-12-04 11:31)
    assert at_key_level(v, 25590.0, "PE") is None  # a PE needs a resistance
    assert at_key_level(v, 25893.0, "PE") is not None


def test_a_reversal_stands_at_the_level_it_defends() -> None:
    """2026-12-04 10:07: the sweep of 25,582 reclaimed, BUY 25600 CE entered ~25 pts above the swept level."""
    from agents.plans import at_key_level

    v = {"key_levels": [{"price": 25582, "low": 25579, "high": 25585, "role": "SUPPORT",
                         "sources": ["today low", "untouched low 11-27"]}]}  # fmt: skip
    got = at_key_level(v, 25607.0, "CE", defended=25582.0, max_dist=40.0)
    assert got is not None
    assert got.startswith("defends key support 25582")
    assert at_key_level(v, 25607.0, "CE") is None  # price alone is 22 pts away
    assert at_key_level(v, 25640.0, "CE", defended=25582.0, max_dist=40.0) is None  # beyond the stop allowance
    assert at_key_level(v, 25607.0, "CE", defended=25700.0, max_dist=40.0) is None  # defends a non-level


def test_level_tolerance_scales_with_volatility() -> None:
    """Owner 2026-12-06 03:47: a fixed 8 pts misses sweep reversals. A sweep's stop pool sits past the drawn
    level by an amount that scales with the 1-minute ATR, so the zone is ± max(5, 1 × ATR), capped at 25."""
    from agents.plans import at_key_level

    v = {"key_levels": [{"price": 25582, "low": 25579, "high": 25585, "role": "SUPPORT", "sources": ["pdl"]}]}
    assert at_key_level(v, 25599.0, "CE", tol=8.0) is None  # 14 pts above the band: missed at 8
    assert at_key_level(v, 25599.0, "CE", tol=15.0) is not None  # a 15-pt ATR day: inside the zone
    assert at_key_level(v, 25640.0, "CE", defended=25582.0, max_dist=60.0, tol=15.0) is not None  # 3 × ATR


def test_location_uses_every_scored_level_not_only_the_drawn_three() -> None:
    from agents.plans import at_key_level

    shown = [{"price": 25900, "low": 25896, "high": 25904, "role": "RESISTANCE", "sources": ["pwh"]}]
    extra = [*shown, {"price": 25700, "low": 25697, "high": 25703, "role": "SUPPORT", "sources": ["ib low"]}]
    assert at_key_level({"key_levels": shown}, 25702.0, "CE") is None
    assert at_key_level({"key_levels": shown, "trade_levels": extra}, 25702.0, "CE") is not None


def test_a_wide_band_does_not_stretch_the_location() -> None:
    """rp6 2026-12-04 12:14: a sweep of 25,806 matched a 25,705 level whose merged band ran up to ~25,790."""
    from agents.plans import at_key_level

    v = {"key_levels": [{"price": 25705, "low": 25690, "high": 25792, "role": "SUPPORT", "sources": ["swing S/R ×7"]}]}
    assert at_key_level(v, 25835.7, "CE", defended=25806.0, max_dist=40.0, tol=10.0) is None
    assert at_key_level(v, 25740.0, "CE", defended=25712.0, max_dist=40.0, tol=10.0) is not None
    assert at_key_level(v, 25760.0, "CE", tol=10.0) is None  # inside the raw band, 55 pts off the level


def test_multi_month_anchors_and_basis() -> None:
    """Prime deep history (owner 2026-12-07): previous-quarter, 6-month and 52-week extremes from the index's
    daily bars, voted on futures at the live basis."""
    import datetime as dt

    from engine.ind.anchors import multi_month_anchors
    from engine.ind.key_levels import candidates

    today = dt.date(2026, 12, 7)
    days = []
    d = today - dt.timedelta(days=420)
    i = 0
    while d < today:
        if d.weekday() < 5:
            base = 25000.0 + (i % 50)
            days.append({"date": d.isoformat(), "o": base, "h": base + 10, "l": base - 10, "c": base})
            i += 1
        d += dt.timedelta(days=1)
    days[-200]["h"] = 26500.0  # inside 52 weeks, outside 6 months
    days[-100]["l"] = 24000.0  # inside 6 months, in Q3 2026 (the previous quarter)
    a = multi_month_anchors(days, today)
    assert a["w52h"] == 26500.0
    assert a["h6m"] < 26500.0
    assert a["l6m"] == a["w52l"] == 24000.0
    q3 = [r for r in days if "2026-07-01" <= r["date"] < "2026-10-01"]
    assert a["pqh"] == max(r["h"] for r in q3)
    assert a["pql"] == 24000.0
    body = {"session": {"date": today.isoformat()}, "options": {"desk": {"basis": 60.0}},
            "level_context": {"index_daily": days}}  # fmt: skip
    votes = {c["source"]: c["price"] for c in candidates(body)}
    assert votes["52-week high"] == 26560.0  # index level + basis
    body["options"] = {"desk": {"basis": None}}  # no basis: index levels are never voted in futures terms
    assert "52-week high" not in {c["source"] for c in candidates(body)}
