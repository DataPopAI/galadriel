"""Options §2–5 core: chain parsing, per-expiry reference, filters, aggregates, volatility, ADX."""

from __future__ import annotations

import datetime as dt
import random

import numpy as np
import pytest
import talib

from engine.core import black76_price
from engine.opt.adx import WilderAdx
from engine.opt.chain import IST, Leg, parse_chain, strike_step, t_years
from engine.opt.filters import (
    IvEwma,
    LiquidityParams,
    OiWindow,
    SpreadSampler,
    StaleQuotes,
    arbitrage_reason,
    filter_chain,
    nearest_liquid_expiry,
)
from engine.opt.reference import BasisMonitor, fp_identity, underlying_ref
from engine.opt.vol import (
    atm,
    expected_move,
    garman_klass_rv,
    iv_crush,
    ivp_ivr,
    max_pain,
    parity_atm,
    pcr,
    straddle_em,
    vrp,
)

LP = LiquidityParams(0.025, 500, 50_000, 8.0, 1.0)


def row(k: float, kind: str, **kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "strike_price": k, "option_type": kind, "symbol": f"NSE:NIFTY26D08{int(k)}{kind}", "ltp": 100.0,
        "bid": 99.5, "ask": 100.5, "oi": 100_000, "oich": 0, "prev_oi": 100_000, "volume": 10_000,
        "greeks": {"delta": 0.5 if kind == "CE" else -0.5, "gamma": 0.001, "theta": -10.0, "vega": 12.0, "iv": 13.5},
    }  # fmt: skip
    base.update(kw)
    return base


def resp(rows: list[dict[str, object]], spot: float = 26000.0, fp: float = 26040.0) -> dict[str, object]:
    return {
        "s": "ok",
        "data": {
            "callOi": 1, "putOi": 2, "indiavixData": {"ltp": 14.2},
            "expiryData": [{"date": "08-12-2026", "expiry": "1765187400", "expiry_flag": "W"},
                           {"date": "29-12-2026", "expiry": "1766997000", "expiry_flag": "M"}],
            "optionsChain": [{"option_type": "", "strike_price": -1, "ltp": spot, "fp": fp}, *rows],
        },
    }  # fmt: skip


def test_parse_chain_spot_row_units_and_nulls() -> None:
    c = parse_chain(resp([row(26000, "CE"), row(26000, "PE", bid=None)]), 1)
    assert (c.spot, c.fp, c.vix, c.expiry, c.expiry_flag) == (26000.0, 26040.0, 14.2, dt.date(2026, 12, 8), "W")
    assert c.legs[0].iv == pytest.approx(0.135)  # percent → decimal, once
    assert c.legs[1].bid is None
    assert c.legs[1].mid is None  # never a half-mid
    assert strike_step([25950, 26000, 26050, 26100, 26200]) == 50


def test_1_iv_unit_mis_scaling_is_caught() -> None:
    bad = parse_chain(resp([row(26000, "CE", greeks={"iv": 1350.0, "delta": 0.5, "gamma": 0.001, "vega": 1})]), 1)
    assert "IV_UNIT_SUSPECT" in bad.flags
    assert bad.legs[0].iv is None
    dec = parse_chain(resp([row(26000, "CE", greeks={"iv": 0.135, "delta": 0.5, "gamma": 0.001, "vega": 1})]), 1)
    assert "IV_UNIT_SUSPECT" in dec.flags


def test_2_atm_and_offset() -> None:
    k, off = atm(25512.4, [25400, 25450, 25500, 25550, 25600])
    assert k == 25500
    assert off == pytest.approx(12.4)


def test_underlying_ref_per_expiry_and_the_expiry_day_cases() -> None:
    weekly, monthly = dt.date(2026, 12, 8), dt.date(2026, 12, 29)
    two_hours = 120 / 525_600
    assert underlying_ref("NEAR_MONTH_FUTURE", weekly, monthly, 26000, 26040, None, two_hours, 0.06, 1)[0] == 26000
    assert underlying_ref("NEAR_MONTH_FUTURE", monthly, monthly, 26000, 26040, None, 0.06, 0.06, 1) == (26040, "FUTURE")
    ref, branch = underlying_ref("NEAR_MONTH_FUTURE", weekly, monthly, 26000, 26040, None, 0.02, 0.06, 1)
    assert branch == "INTERP"
    assert ref == pytest.approx(26000 + 40 * 0.02 / 0.06)
    assert underlying_ref("PENDING", weekly, monthly, 26000, 26040, None, 0.02, 0.06, 1) == (None, "PENDING")
    assert underlying_ref("UNKNOWN", monthly, monthly, 26000, 26040, 26038, 0.06, 0.06, 1)[0] == 26038  # explicit feed
    assert underlying_ref("NEAR_MONTH_FUTURE", weekly, monthly, None, 26040, None, 0.02, 0.06, 1)[0] is None
    # ATM by spot, not fp, two hours before a weekly expiry (§2.3A.1 case 1)
    assert atm(26000.0, [25950, 26000, 26050, 26100])[0] == 26000
    # the correctly priced ATM call is NOT an arbitrage violation against the per-expiry reference (case 2)
    fair = black76_price("CE", 26000, 26000, two_hours, 0.12) or 0.0
    leg = Leg(26000, "CE", "X", fair, None, None, None, None, None, None, None, None, None, None, None)
    assert arbitrage_reason(leg, 26000.0, 1.0) is None
    assert arbitrage_reason(leg, 26030.0, 1.0) == "BELOW_INTRINSIC"  # what using fp did


def test_fp_identity_and_basis_monitor() -> None:
    assert fp_identity(26040, 26041, 26000, 2, live=False) == "PENDING"
    assert fp_identity(26040, 26041, 26000, 2, live=True) == "NEAR_MONTH_FUTURE"
    assert fp_identity(26000.5, 26041, 26000, 2, live=True) == "SPOT_LIKE"
    assert fp_identity(26020, 26041, 26000, 2, live=True) == "FORWARD"
    assert fp_identity(None, 26041, 26000, 2, live=True) == "UNKNOWN"
    bm = BasisMonitor(25, 5, 300)
    bm.on_spot(0)
    bm.on_fut(0)
    assert bm.update(40, 1, dt.date(2026, 12, 2), [])[1] == []
    assert "BASIS_ANOMALY" in bm.update(80, 2, dt.date(2026, 12, 2), [])[1]
    assert "BASIS_SCHEDULED_MOVE" in bm.update(0, 3, dt.date(2026, 12, 29), [dt.date(2026, 12, 29)])[1]
    assert "BASIS_STALE" in bm.update(40, 30, dt.date(2026, 12, 2), [])[1]


def test_4_liquidity_filter_removes_zero_bid_with_reason() -> None:
    c = parse_chain(resp([row(26000, "CE"), row(26050, "CE", bid=0), row(26100, "CE", ltp=5.0, bid=4.98, ask=5.02)]), 1)
    sp = SpreadSampler(10, 5)
    for x in c.legs:
        for i in range(5):
            sp.add(x.symbol, x.bid, x.ask, i)
    res = filter_chain(c, 26000.0, LP, sp, StaleQuotes(3, 10), 5)
    assert [x.strike for x in res.kept] == [26000]
    reasons = {(r["strike"], r["reason"]) for r in res.removed}
    assert (26050, "ZERO_BID") in reasons
    assert (26100, "LOW_PREMIUM") in reasons
    assert (res.requested, res.after_liquidity, res.after_sanity) == (3, 1, 1)


def test_spread_median_needs_samples_and_stale_quotes_need_a_moving_reference() -> None:
    sp = SpreadSampler(10, 5)
    for i in range(4):
        sp.add("A", 100, 101, i)
    assert sp.median("A", 4) is None  # below SPREAD_MIN_SAMPLES: ineligible
    sp.add("A", 100, 103, 4)
    assert sp.median("A", 4) == pytest.approx(1 / 100.5)
    st = StaleQuotes(3, 10)
    assert [st.update("A", 50.0, r) for r in (26000, 26005, 26015)] == [False, False, True]
    st2 = StaleQuotes(3, 10)
    assert [st2.update("B", 50.0, r) for r in (26000, 26002, 26004)] == [False, False, False]


def test_oi_window_and_iv_ewma() -> None:
    w = OiWindow(900)
    w.add("A", 1000, 0)
    w.add("A", 1000, 300)
    assert w.change("A", 600) == (None, None)
    w.add("A", 1100, 800)
    w.add("A", 1300, 1000)
    assert w.change("A", 1000) == (300, 1000)  # from the last value at or before now − 15 min
    e = IvEwma(20)
    assert e.update("A", 0.12, 0) == 0.12
    assert e.update("A", 0.14, 20) == pytest.approx(0.13)  # one half-life halfway
    assert e.update("A", None, 25) == pytest.approx(0.13)


def test_nearest_liquid_expiry_skips_an_illiquid_front_week() -> None:
    thin = parse_chain(resp([row(26000 + 50 * i, t, volume=100) for i in range(-2, 3) for t in ("CE", "PE")]), 1)
    thin.expiry = dt.date(2026, 12, 8)
    ok = parse_chain(resp([row(26000 + 50 * i, t) for i in range(-2, 3) for t in ("CE", "PE")]), 1)
    ok.expiry = dt.date(2026, 12, 15)
    got = nearest_liquid_expiry([thin, ok], {thin.expiry: 26000.0, ok.expiry: 26000.0}, 500, 50_000)
    assert got is ok


def test_5_22_max_pain_by_hand_and_flat_bottom_is_weak() -> None:
    def legs(calls: dict[float, float], puts: dict[float, float]) -> list[Leg]:
        out = []
        for d, kind in ((calls, "CE"), (puts, "PE")):
            for k, oi in d.items():
                out.append(Leg(k, kind, "", None, None, None, oi, None, None, None, None, None, None, None, None))
        return out

    mp = max_pain(legs({100: 10, 110: 30, 120: 10}, {90: 10, 100: 30, 110: 5}), 0.01)
    # losses: S=90 → put 0 + calls 0 = 0? puts at 100,110 are ITM at 90: 30·10 + 5·20 = 400; calls 0
    # S=100: calls 0, puts 5·10 = 50; S=110: calls 10·10 = 100, puts 0; S=120: calls 10·20+30·10 = 500
    assert mp is not None
    assert mp.price == 100
    assert not mp.flat
    assert mp.label == "CONTEXT_ONLY"
    flat = max_pain(legs({100: 1, 110: 1, 120: 1}, {100: 1, 110: 1, 120: 1}), 0.01)
    assert flat is not None
    assert flat.price == 110
    sym = max_pain(legs({100: 1000, 110: 1, 120: 1000}, {100: 1000, 110: 1, 120: 1000}), 0.5)
    assert sym is not None
    assert sym.flat is True  # well depth below the provisional threshold: weak signal


def test_pcr_em_straddle_and_parity_atm() -> None:
    c = parse_chain(resp([row(26000, "CE", oi=100, volume=10), row(26000, "PE", oi=150, volume=30)]), 1)
    assert pcr(c.legs) == (1.5, 3.0)
    t = 6 / 365
    f = 26020.0
    legs = []
    for k in (25950, 26000, 26050, 26100):
        for kind in ("CE", "PE"):
            px = black76_price(kind, f, k, t, 0.13) or 0.0
            legs.append(Leg(k, kind, "", px, px - 0.5, px + 0.5, 1e5, 0, 1e5, 1e4, None, None, None, None, None))
    piv = parity_atm(legs, 0.0, t)
    assert piv is not None
    assert piv.forward == pytest.approx(f, abs=0.01)
    assert piv.atm_iv == pytest.approx(0.13, abs=1e-4)
    em_exp, em_hold = expected_move(26020.0, 0.13, t, 30, 385)
    assert em_exp == pytest.approx(26020 * 0.13 * (t**0.5))
    assert em_hold == pytest.approx(26020 * 0.13 * ((30 / 385 / 252) ** 0.5))
    s = straddle_em(legs, 26000)
    assert s is not None
    assert s > 0
    assert vrp(0.13, 0.10) == pytest.approx(3.0)


def test_8_ivp_unavailable_fails_and_vix_disagreement_defers() -> None:
    short = ivp_ivr(0.14, [0.12] * 9, None, [], 20, 25)
    assert short.used is None
    assert "IVP_UNAVAILABLE" in short.flags
    own = [0.10 + 0.0005 * i for i in range(100)]  # 0.10 .. 0.1495
    vix = [10 + 0.1 * i for i in range(252)]
    res = ivp_ivr(0.145, own, 12.0, vix, 20, 25)
    assert res.ivp_own == pytest.approx(90.0)
    assert res.ivp_vix == pytest.approx(100 * 20 / 252)
    assert res.used == res.ivp_vix
    assert "IVP_WINDOW_UNREPRESENTATIVE" in res.flags


def test_iv_crush_rules() -> None:
    assert iv_crush(50, 0.0, 0.15, False, False, False) == (False, [])
    risk, flags = iv_crush(75, 0.0, 0.15, None, False, False)
    assert risk is None
    assert "EVENT_CALENDAR_MISSING" in flags
    assert iv_crush(65, 0.0, 0.15, True, False, False)[0] is True
    assert iv_crush(30, 0.2, 0.15, False, False, False)[0] is True  # buying the spike
    assert iv_crush(30, 0.0, 0.15, False, None, True)[0] is None  # EXPIRY_IV_DECAY_TIME unset on expiry day


def test_adx_matches_ta_lib_and_is_null_until_defined() -> None:
    rng = random.Random(2)
    c = 26000.0
    h, lo, cl = [], [], []
    for _ in range(200):
        o = c
        c += rng.gauss(0, 4)
        h.append(max(o, c) + rng.random() * 2)
        lo.append(min(o, c) - rng.random() * 2)
        cl.append(c)
    a = WilderAdx(14)
    vals = [a.update(x, y, z) for x, y, z in zip(h, lo, cl, strict=True)]
    ref = talib.ADX(np.array(h), np.array(lo), np.array(cl), timeperiod=14)
    first = next(i for i, v in enumerate(vals) if v is not None)
    assert first == 27  # 2·14 − 1: defined at ~09:43 on 1-minute bars
    for i in range(first, 200):
        assert vals[i] == pytest.approx(ref[i], abs=1e-6)


def test_gk_rv_and_t_years() -> None:
    bars = [(100.0, 101.0, 99.0, 100.5)] * 30
    v = garman_klass_rv(bars, 385 * 252)
    assert v is not None
    assert v > 0
    now = dt.datetime(2026, 12, 8, 15, 0, tzinfo=IST)
    assert t_years(now, dt.date(2026, 12, 8)) == pytest.approx(30 / 525_600)
    assert t_years(now + dt.timedelta(hours=1), dt.date(2026, 12, 8)) == 0.0
