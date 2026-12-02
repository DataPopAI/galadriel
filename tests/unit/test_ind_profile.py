"""Indicators §5 volume profile — acceptance tests 8–13 and the shape classifier."""

from __future__ import annotations

import datetime as dt

import pytest

from engine.ind.naked import NakedPocs
from engine.ind.profile import (
    Profile,
    candle_profile,
    hvn_lvn_zones,
    maturity,
    poc,
    profile_vs_prior,
    shape,
    va_overlap,
    value_area,
)

T = 5.0


def prof(vols: dict[float, float]) -> Profile:
    """{bucket_low_price: volume}, all as buys, so a footprint source."""
    p = Profile(T)
    for px, v in vols.items():
        p.add(px, v, "BUY")
    return p


#         25000 25005 25010 25015 25020 25025 25030
PROFILE = [10, 20, 40, 100, 50, 50, 30]


def test_8_value_area_by_hand_single_and_two_bucket() -> None:
    p = prof({25000 + 5 * i: v for i, v in enumerate(PROFILE)})  # total 300, target 210
    pc = poc(p, 25010.0, 1.8)
    assert pc is not None
    assert pc.price == 25017.5
    # single step from 25015 (100): up 50 vs dn 40 → up (150); up 50 vs dn 40 → up (200); up 30 vs dn 40 → dn (240)
    va = value_area(p, pc.key, 0.70, 1, "ABOVE")
    assert va is not None
    assert (va.val, va.vah, va.volume) == (25010.0, 25030.0, 240)
    # two-bucket: up 50+50=100 vs dn 40+20=60 → up (200); up 30 vs dn 40+20=60 → dn adds 25010, 25005 (260)
    va2 = value_area(p, pc.key, 0.70, 2, "ABOVE")
    assert va2 is not None
    assert (va2.val, va2.vah, va2.volume) == (25005.0, 25030.0, 260)


def test_8_tie_prefers_above() -> None:
    p = prof({25000: 30, 25005: 100, 25010: 30})
    pc = poc(p, None, 1.8)
    assert pc is not None
    va = value_area(p, pc.key, 0.70, 1, "ABOVE")
    assert va is not None
    assert (va.val, va.vah) == (25005.0, 25015.0)
    va_b = value_area(p, pc.key, 0.70, 1, "BELOW")
    assert va_b is not None
    assert (va_b.val, va_b.vah) == (25000.0, 25010.0)


def test_9_value_area_reaches_70_pct_and_not_one_bucket_less() -> None:
    p = prof({25000 + 5 * i: v for i, v in enumerate(PROFILE)})
    pc = poc(p, None, 1.8)
    assert pc is not None
    va = value_area(p, pc.key, 0.70, 1, "ABOVE")
    assert va is not None
    assert va.volume >= 0.70 * p.total()
    assert va.volume - p.vol(va.lo_key) < 0.70 * p.total()  # the last-added bucket was the low one


def test_10_poc_tie_resolves_to_nearest_price() -> None:
    p = prof({25000: 50, 25005: 10, 25010: 50})
    pc = poc(p, 25012.0, 1.8)
    assert pc is not None
    assert (pc.price, pc.tie) == (25012.5, True)
    pc2 = poc(p, 25001.0, 1.8)
    assert pc2 is not None
    assert pc2.price == 25002.5


def test_poc_strength_and_weak() -> None:
    p = prof({25000: 10, 25005: 12, 25010: 11})
    pc = poc(p, None, 1.8)
    assert pc is not None
    assert pc.strength == pytest.approx(12 / 11)
    assert pc.weak


def test_11_candle_fallback_has_no_delta_and_conserves_volume() -> None:
    for m in ("TYPICAL", "UNIFORM", "TRIANGULAR"):
        p = candle_profile(T, [(25030.0, 25000.0, 25020.0, 1000.0), (25012.0, 25012.0, 25012.0, 65.0)], m)
        assert p.source == f"CANDLE_{m}"
        assert p.total() == pytest.approx(1065.0)
        assert all(b["delta"] is None and b["buy"] is None for b in p.buckets())
        assert p.unclassified_pct() is None


def test_hvn_lvn_zones_merge_and_lvn_must_sit_between_hvns() -> None:
    #  idx:  0   1   2   3   4   5   6   7
    vols = [2, 60, 70, 5, 4, 80, 10, 1]  # mean 29; HVN >= 43.5; LVN <= 11.6
    p = prof({25000 + 5 * i: v for i, v in enumerate(vols)})
    hvn, lvn = hvn_lvn_zones(p, 1.5, 0.4)
    assert [(z.low, z.high) for z in hvn] == [(25005, 25015), (25025, 25030)]
    assert [(z.low, z.high) for z in lvn] == [(25015, 25025)]  # 2 and 7 are outside the HVN span; 6 is not between


def test_shape_classifier_order_and_signs() -> None:
    def classify(vols: list[float]) -> str | None:
        p = prof({25000 + 5 * i: v for i, v in enumerate(vols)})
        pc = poc(p, None, 1.8)
        hvn, lvn = hvn_lvn_zones(p, 1.5, 0.4)
        return shape(p, pc.volume if pc else None, hvn, lvn, 1.0, 0.25, 0.06, 0.5).shape

    assert classify([5, 20, 60, 100, 60, 20, 5]) == "D"
    assert classify([2, 60, 70, 5, 4, 80, 10, 1]) == "B"
    assert classify([5] * 40) == "TREND"  # every bucket 0.025 of the total
    assert classify([2, 3, 4, 6, 10, 30, 80, 100, 90]) == "P"  # heavy top, thin tail below: negative skew
    assert classify([90, 100, 80, 30, 10, 6, 4, 3, 2]) == "b"
    p = prof({25000: 10})
    assert shape(p, 10, [], [], 0.1, 0.25, 0.06, 0.5).shape is None  # immature → null


def test_maturity_overlap_and_prior_comparison() -> None:
    assert maturity(50, [100, 300, 200]) == pytest.approx(0.25)
    assert maturity(50, []) is None
    assert va_overlap(10, 20, 15, 35) == pytest.approx(0.25)
    assert va_overlap(10, 20, 15, 15) is None
    assert profile_vs_prior(25012.5, 25000, 25030, 25012.5, 24990, 25040, T, 0.2) == "BALANCE"
    assert profile_vs_prior(25032.5, 25020, 25050, 25012.5, 24990, 25040, T, 0.2) == "MIGRATING_HIGHER"
    assert profile_vs_prior(25082.5, 25070, 25100, 25012.5, 24990, 25040, T, 0.2) == "SEPARATE_HIGHER"
    assert profile_vs_prior(25022.5, 25000, 25030, 25012.5, 24990, 25040, T, 0.2) == "INSIDE_DAY"


def test_12_naked_poc_consumed_on_trade_through_with_date() -> None:
    n = NakedPocs(60, 5)
    d1, d2, today = dt.date(2026, 11, 27), dt.date(2026, 11, 30), dt.date(2026, 12, 1)
    n.add(d1, 25100.0)
    n.add(d2, 24900.0)
    n.start_session(today, [d1, d2, today])
    assert [x["price"] for x in n.published(25000.0)] == [25100.0, 24900.0]  # tie on distance: older first
    assert n.on_price(25050.0, today) == []
    gone = n.on_price(25101.0, today)
    assert [(x.price, x.consumed_date) for x in gone] == [(25100.0, today)]
    assert [x["price"] for x in n.published(25000.0)] == [24900.0]
    n.start_session(dt.date(2026, 12, 2), [d2, today])  # d1 now outside the lookback
    assert all(x.origin_date != d1 for x in n.items)
