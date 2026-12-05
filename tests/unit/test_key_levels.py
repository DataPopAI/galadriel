"""One key-levels list for the chart (owner 2026-12-06): votes merged, scored by agreement, few kept."""

from __future__ import annotations

import itertools
from typing import Any

from engine.ind.key_levels import MAX_PER_SIDE, key_levels, merge


def body(**kw: Any) -> dict[str, Any]:
    b: dict[str, Any] = {
        "session": {"date": "2026-12-04"},
        "bars": [{"t": "2026-12-04T09:15:00+05:30", "o": 25790, "h": 25810, "l": 25760, "c": 25780}],
        "indicators": {"poc": 25785.0, "vah": 25800.0, "val": 25765.0},
        "previous": [{"session_date": "2026-12-03", "poc": 25740.0, "vah": 25762.0, "val": 25700.0,
                      "high": 25850.0, "low": 25690.0}],
        "sr": [{"price": 25848.0, "low": 25845.0, "high": 25852.0, "touches": 4, "last_touch": "2026-12-03T14:00:00"},
               {"price": 25600.0, "low": 25598.0, "high": 25602.0, "touches": 2, "last_touch": "2026-11-27T10:00:00"}],
        "options": {"desk": {"basis": 55.0}, "rows": [
            {"expiry": "2026-12-08", "strike": 25800, "type": "CE", "oi": 9e6},
            {"expiry": "2026-12-08", "strike": 25900, "type": "CE", "oi": 4e6},
            {"expiry": "2026-12-08", "strike": 25600, "type": "PE", "oi": 8e6},
            {"expiry": "2026-12-15", "strike": 26000, "type": "CE", "oi": 9e9}]},
    }  # fmt: skip
    b.update(kw)
    return b


def test_agreeing_evidence_makes_one_strong_level() -> None:
    lv = key_levels(body())
    top = next(x for x in lv if x["role"] == "RESISTANCE" and x["rank"] == 1)
    # prev-day high 25850 + swing ×4 at 25848 + call wall 25800 + 55 basis = 25855: one resistance
    assert 25848 <= top["price"] <= 25855
    assert top["score"] == max(x["score"] for x in lv)
    assert {"prev-day high", "call OI wall 25800"} <= set(top["sources"])
    assert any(s.startswith("swing S/R") for s in top["sources"])


def test_at_most_three_per_side_and_only_near_price() -> None:
    lv = key_levels(body())
    assert sum(x["role"] == "SUPPORT" for x in lv) <= MAX_PER_SIDE
    assert sum(x["role"] == "RESISTANCE" for x in lv) <= MAX_PER_SIDE
    assert all(abs(x["price"] - 25780) <= 160 for x in lv)  # the mean daily range of the last sessions
    assert all(x["price"] < 25780 for x in lv if x["role"] == "SUPPORT")
    assert lv == sorted(lv, key=lambda x: x["price"])
    # the stale 2-touch swing at 25600 (weight 1 × 0.8^n) alone never makes the cut
    assert not any(x["sources"] == ["swing S/R ×2"] for x in lv)


def test_merge_is_anchored_so_levels_never_chain() -> None:
    c = [{"price": p, "low": p, "high": p, "weight": 1.0, "source": str(p)} for p in (100, 106, 112, 118)]
    m = merge(c, 10.0)
    assert [len(x["sources"]) for x in m] == [2, 2]


def test_no_bars_no_levels_and_no_basis_no_walls() -> None:
    assert key_levels(body(bars=[])) == []
    lv = key_levels(body(options={"rows": []}))
    assert not any("OI wall" in s for x in lv for s in x["sources"])


def test_levels_closer_than_min_sep_become_one_area() -> None:
    lv = key_levels(body())
    sides = {r: sorted(x["price"] for x in lv if x["role"] == r) for r in ("SUPPORT", "RESISTANCE")}
    for ps in sides.values():
        assert all(b - a >= 20 for a, b in itertools.pairwise(ps))
