"""The evidence layer (owner 2026-12-21 01:30): cleaned option chain and the build-up score's overlap controls."""

from __future__ import annotations

import datetime as dt
import random

from engine.ind.buildup import CORR_MIN_N, BuildUp
from engine.opt.chain_clean import ChainCleaner, hampel_ok, robust_z

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
T0 = dt.datetime(2026, 12, 22, 9, 30, tzinfo=IST)


def _rows(ce_oi: float, ce_mid: float, iv_atm: float = 12.0) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for k in range(25400, 25801, 50):
        m = (k - 25600) / 25600
        iv = iv_atm + 300 * m * m - 20 * m  # a smile with a put skew
        ce = ce_oi if k == 25650 else 1e6
        mid = ce_mid if k == 25650 else 50.0
        out += [{"strike": k, "type": "CE", "oi": ce, "bid": mid - 0.5, "ask": mid + 0.5, "iv": iv},
                {"strike": k, "type": "PE", "oi": 1e6, "bid": 49.5, "ask": 50.5, "iv": iv}]  # fmt: skip
    return out


def test_oi_counts_only_exchange_updates_and_covering_is_recognised() -> None:
    cc = ChainCleaner()
    t = T0
    oi, mid = 5_000_000.0, 60.0
    rnd = random.Random(1)
    for i in range(40):  # a quiet baseline: small updates every ~3 minutes, polled every 3 seconds
        if i % 4 == 0:
            oi += rnd.choice((-1, 1)) * rnd.uniform(5_000, 15_000)
        for _ in range(3):
            cc.update(t, _rows(oi, mid), 25600.0)
            t += dt.timedelta(seconds=60)
    assert cc.cadence_sec is not None
    assert cc.cadence_sec > 60  # repeated polls of the same OI are not updates
    for _ in range(5):  # call writers covering at 25650: OI down in steps while the premium rises
        oi -= 150_000
        mid += 2.0
        cc.update(t, _rows(oi, mid), 25600.0)
        t += dt.timedelta(seconds=60)
    fl = cc.strike_flow(25650.0, "CE", t)
    assert fl["oi_chg"] < 0
    assert fl["counts"]
    assert fl["who"] == "COVERING"
    s = cc.summary()
    assert s["atm_iv"] is not None
    assert 8 < s["atm_iv"] < 16  # the fitted smile's ATM, not one strike's reading


def test_spikes_and_robust_z() -> None:
    hist = [10.0, 12.0, 9.0, 11.0, 10.5, 9.5, 10.0]
    assert hampel_ok(11.0, hist)
    assert not hampel_ok(60.0, hist)
    z = robust_z(20.0, hist)
    assert z is not None
    assert z > 5


def test_buildup_discounts_features_that_repeat_each_other() -> None:
    bu = BuildUp()
    rnd = random.Random(7)
    for _ in range(CORR_MIN_N + 10):  # delta_z and cvd_slope move together; book_imb is independent
        x = rnd.uniform(-1, 1)
        bu.score({"delta_z": x, "cvd_slope": x * 0.9 + rnd.uniform(-0.05, 0.05), "book_imb": rnd.uniform(-1, 1)})
    out = bu.score({"delta_z": 0.8, "cvd_slope": 0.8, "tests": 0.6, "book_imb": 0.5, "pulled": 0.4,
                    "wall_writers": 1.0}, record=False)  # fmt: skip
    w = out["families"]["flow"]["weights"]
    assert w["delta_z"] < 0.7  # the two overlapping flow readings share their weight
    assert w["cvd_slope"] < 0.7
    assert out["overlap_measured"]
    assert out["eligible"]  # flow, price, liquidity and options agree
    assert out["score"] > 70


def test_buildup_needs_breadth_not_one_loud_family() -> None:
    out = BuildUp().score({"delta_z": 1.0, "cvd_slope": 1.0, "stacked": 1.0}, record=False)
    assert out["agree"] == ["flow"]
    assert not out["eligible"]
