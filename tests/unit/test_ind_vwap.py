"""Indicators §4 VWAP — acceptance tests 1, 2, 3, 6 (flags), 7 (tiers) and the derived features."""

from __future__ import annotations

import math
import random

import pytest

from engine.ind.vwap import (
    MinuteVwap,
    RollingVwap,
    VwapAcc,
    band_state,
    candle_price,
    position,
    reconcile_atp,
    vwap_crosses,
    vwap_slope,
)

M = 60_000_000_000


def test_1_ten_hand_computed_prints() -> None:
    prints = [(25000.0, 65), (25001.5, 130), (24999.0, 65), (25002.0, 195), (25000.5, 65),
              (24998.5, 260), (25003.0, 65), (25001.0, 130), (25000.0, 325), (24999.5, 65)]  # fmt: skip
    a = VwapAcc()
    for i, (p, v) in enumerate(prints):
        a.add(p, v, i)
    pv = sum(p * v for p, v in prints)
    s0 = sum(v for _, v in prints)
    assert a.value() == pytest.approx(pv / s0, abs=1e-6)
    assert round(a.value() or 0, 6) == round(pv / s0, 6)
    var = sum(v * (p - pv / s0) ** 2 for p, v in prints) / s0
    assert a.std() == pytest.approx(math.sqrt(var), abs=1e-9)
    assert a.last_ts == 9


def test_2_centred_form_is_stable_and_the_naive_form_is_not() -> None:
    rng = random.Random(7)
    true_sd = 15.0
    xs = [(25000.0 + rng.gauss(0, true_sd), float(rng.choice((65, 130, 195)))) for _ in range(100_000)]
    acc = VwapAcc()
    for i, (p, v) in enumerate(xs):
        acc.add(p, v, i)
    s0 = math.fsum(v for _, v in xs)
    mean = math.fsum(p * v for p, v in xs) / s0
    ref = math.sqrt(math.fsum(v * (p - mean) ** 2 for p, v in xs) / s0)  # double-precision two-pass reference
    assert abs((acc.std() or 0) - ref) < 0.01
    assert abs(ref - true_sd) < 0.2
    # the naive single-precision-style accumulation the spec forbids: S2/S0 − VWAP² in float32 arithmetic
    import numpy as np

    px = np.array([x for x, _ in xs], dtype=np.float32)
    wt = np.array([v for _, v in xs], dtype=np.float32)
    s0n, s1n, s2n = (float(np.float32(x)) for x in (wt.sum(), (wt * px).sum(), (wt * px * px).sum()))
    naive_var = s2n / s0n - (s1n / s0n) ** 2
    naive_sd = math.sqrt(naive_var) if naive_var > 0 else float("nan")
    assert not abs(naive_sd - ref) < 0.01  # naive fails; centred passes


def test_3_nothing_before_the_first_print() -> None:
    a = VwapAcc()
    assert (a.value(), a.std(), a.bands([1, 2, 3]), a.z(25000.0), a.tier()) == (None, None, None, None, None)


def test_merge_equals_sequential_accumulation_and_anchors_rebuild_from_any_minute() -> None:
    rng = random.Random(1)
    mv, seq = MinuteVwap(), VwapAcc()
    for i in range(600):
        minute = (i // 60) * M
        p, v = 25000 + rng.uniform(-30, 30), rng.choice((65, 130))
        mv.add(minute, p, v, i)
        if minute >= 4 * M:
            seq.add(p, v, i)
    got = mv.since(4 * M)
    assert got.value() == pytest.approx(seq.value(), abs=1e-9)
    assert got.std() == pytest.approx(seq.std(), abs=1e-9)


def test_7_tiers_and_candle_prices() -> None:
    a = VwapAcc()
    a.add(candle_price("TYPICAL", 1, 3, 0, 2), 100, 0, candle=True)
    assert a.tier() == "CANDLE"
    assert candle_price("TYPICAL", 1, 3, 0, 2) == pytest.approx(5 / 3)
    a.add(2.0, 300, 1)
    assert a.tier() == "MIXED"
    assert a.tick_volume_pct() == pytest.approx(0.75)
    assert a.candle_bars == 1
    with pytest.raises(ValueError, match="CANDLE_VWAP_PRICE"):
        candle_price("MEDIAN", 1, 1, 1, 1)


def test_rolling_window_drops_old_minutes() -> None:
    r = RollingVwap(30)
    for m in range(40):
        g = VwapAcc()
        g.add(100.0 + m, 10, m)
        r.add_minute(m * M, g)
    v = r.value(39 * M).value()
    assert v == pytest.approx(sum(100.0 + m for m in range(10, 40)) / 30)


def test_derived_features() -> None:
    assert position(25003.0, 25000.0, 3.0) == "AT"
    assert position(25003.5, 25000.0, 3.0) == "ABOVE"
    assert position(None, 25000.0, 3.0) is None
    assert band_state(0.4, [1, 2, 3]) == "INSIDE_1"
    assert band_state(-1.5, [1, 2, 3]) == "-1_2"
    assert band_state(3.2, [1, 2, 3]) == "+BEYOND_3"
    assert vwap_crosses([1, 2, 0, -1, -2, 3, 0, 4, -1]) == 3
    s, sn = vwap_slope([1.0, 2.0, 3.0, 4.0], 2.0)
    assert s == pytest.approx(1.0)
    assert sn == pytest.approx(0.5)


def test_6_drift_flags_publish_both_values() -> None:
    assert reconcile_atp(25000.4, 25000.0, 1000, 1000, 0.5, 2.0).flag is None
    r = reconcile_atp(25001.0, 25000.0, 950, 1000, 0.5, 2.0)
    assert r.flag == "VWAP_DRIFT"
    assert r.drift == pytest.approx(1.0)
    assert r.volume_diff_pct == pytest.approx(0.05)
    assert reconcile_atp(25003.0, 25000.0, 750, 1000, 0.5, 2.0).flag == "VWAP_UNRELIABLE"
    assert reconcile_atp(None, 25000.0, 0, 1000, 0.5, 2.0).flag is None
