"""Options §4 levels — tests 17–21, the aggressor arrow, writers, NWB, GEX conventions, smile and IV walls."""

from __future__ import annotations

import math

import pytest

from engine.core import black76_greeks
from engine.opt.chain import Leg
from engine.opt.gex import Strike, gex_reading, net_gex
from engine.opt.levels import ExternalLevel, LevelTracker, StrikeInfo, level_candidates, publish, strength_weights
from engine.opt.smile import SmileTracker, fit_smile
from engine.opt.writers import Flow, WriterBook, classify, iv_sig, net_writer_bias

W = {"v1": 0.25, "v2": 0.25, "v3": 0.2, "v4": 0.15, "v5": 0.15}
STALE = {"volume": 25, "oi": 75}


def si(k: float, kind: str, oi: float, d: float = 0.0, vol: float = 1e5, buildup: str = "NEUTRAL") -> StrikeInfo:  # noqa: PLR0917
    return StrikeInfo(k, kind, oi, d, vol, buildup, None, None)


def test_17_concentration_decides_whether_a_strike_is_a_level() -> None:
    calls = [
        si(26100, "CE", 140),
        si(26150, "CE", 3),
        si(26200, "CE", 400),
        si(26250, "CE", 457),
    ]  # shares .14 .003 .4 .457
    calls[0] = si(26100, "CE", 140, d=60, vol=4e5, buildup="CALL_WRITING")
    cands = level_candidates(calls, [], 26050.0, 5, 0.05, 1.5, 0.05, STALE)
    assert 26150 not in [c.strike for c in cands]  # 0.3%: background, never a level
    c = next(c for c in cands if c.strike == 26100)
    assert c.concentration == pytest.approx(0.14)
    assert c.credibility == "CREDIBLE"
    ext = [ExternalLevel(26098, "PROFILE", "ORDERBOOK_VAH_26098"), ExternalLevel(26104, "MAGNET", "SELL_MAGNET_26104"),
           ExternalLevel(26101, "FOOTPRINT", "UNFINISHED_HIGH_26101")]  # fmt: skip
    pub, _ = publish([c], ext, 26050.0, W, False, 120, 3, 10, 0.45, 0.70, 6, {})
    assert pub[0].klass == "MAJOR"  # 14% with the other terms agreeing


def test_20_merging_three_sources_into_one_zone() -> None:
    c = level_candidates([si(25500, "CE", 1000, d=100)], [], 25450.0, 3, 0.05, 1.5, 0.05, STALE)
    ext = [ExternalLevel(25500, "GEX_WALL", "GEX_CALL_WALL_25500"), ExternalLevel(25494, "MAGNET", "SELL_MAGNET_25494")]
    _, zones = publish(c, ext, 25450.0, W, True, 120, 3, 10, 0.0, 0.70, 6, {})
    assert len(zones) == 1
    assert set(zones[0].sources) == {"CALL_OI_WALL_25500", "GEX_CALL_WALL_25500", "SELL_MAGNET_25494"}
    assert (zones[0].zone_low, zones[0].zone_high) == (25494, 25500)


def test_21_gamma_guard_zeroes_v3_and_excludes_gex_walls() -> None:
    ww = strength_weights(W, gamma_validated=False)
    assert ww["v3"] == 0.0
    assert sum(ww.values()) == pytest.approx(1.0)
    assert ww["v1"] == pytest.approx(0.25 / 0.8)
    c = level_candidates([si(25500, "CE", 1000)], [], 25450.0, 3, 0.05, 1.5, 0.05, STALE)
    _, zones = publish(c, [ExternalLevel(25500, "GEX_WALL", "GEX_CALL_WALL_25500")], 25450.0, W, False, 120, 3, 10,
                       0.0, 0.7, 6, {})  # fmt: skip
    assert "GEX_WALL" not in zones[0].families
    strikes = [Strike(25500, "CE", 1000, 0.13, None)]
    g = gex_reading(strikes, 25450.0, 5 / 365, None, 50, 300, "DEALER_LONG_CALLS_SHORT_PUTS", False, 10, 300)
    assert "UNVALIDATED_CONVENTION" in g.flags
    assert "OI_UNIT_UNVERIFIED" in g.flags
    assert all(v is None for v in g.net.values())  # never a guessed unit (§4.4.9)


def test_18_break_versus_pierce() -> None:
    def run(oi_after: float) -> str:
        t = LevelTracker(10, 15, 90, 0.15, 600, 0.05, 3600)
        t.update(25500, "RESISTANCE", 25480, 1000, 0)
        state = ""
        for s in range(0, 121, 10):
            state = t.update(25500, "RESISTANCE", 25520, oi_after if s >= 60 else 1000, 100 + s)
        return state

    assert run(800) == "BROKEN"  # OI unwound 20%
    assert run(1100) == "PIERCED_NOT_BROKEN"  # writers adding into strength


def test_19_broken_resistance_flips_to_support_and_expires() -> None:
    t = LevelTracker(10, 15, 90, 0.15, 600, 0.05, 3600)
    t.update(25500, "RESISTANCE", 25480, 1000, 0)
    for s in range(0, 121, 10):
        t.update(25500, "RESISTANCE", 25520, 800, 100 + s)
    assert (25500, "SUPPORT") in t.flipped(300)
    assert (25500, "SUPPORT") not in t.flipped(220 + 3601)


def test_lifecycle_tested_and_holding() -> None:
    t = LevelTracker(10, 15, 90, 0.15, 600, 0.05, 3600)
    seq = [25470, 25495, 25470, 25496, 25470]  # two approaches within 10 pts, each reversed
    states = [t.update(25500, "RESISTANCE", p, 1000, i) for i, p in enumerate(seq)]
    assert states[2] == "TESTED"
    assert states[-1] == "HOLDING"


def test_aggressor_arrow_and_the_one_tick_flicker() -> None:
    f = classify("CE", 6000, 100_000, 0.05, -1.2, 0.5, None, 100.0, 0.05)
    assert (f.writer, f.buildup, f.confidence) == ("WRITING", "CALL_WRITING", "HIGH")
    f2 = classify("PE", -6000, 100_000, 0.05, 1.0, 0.5, None, 100.0, 0.05)
    assert (f2.writer, f2.buildup) == ("COVERING", "PUT_SHORT_COVERING")
    flicker = classify("CE", 6000, 100_000, 0.05, None, 0.5, 0.05, 100.0, 0.05)  # one tick on a ₹100 mid
    assert flicker.writer == "NEUTRAL"
    fallback = classify("CE", 6000, 100_000, 0.05, 0.1, 0.5, -1.5, 100.0, 0.05)  # IV inside IV_SIG → premium arrow
    assert (fallback.writer, fallback.confidence) == ("WRITING", "LOW")
    assert classify("CE", 100, 100_000, 0.05, -2.0, 0.5, None, 100.0, 0.05).writer == "NEUTRAL"  # OI insignificant
    assert iv_sig([0.1, -0.1, 0.2], 0.25) == 0.25


def test_writer_book_seed_average_cost_stress_and_squeeze() -> None:
    b = WriterBook(0.5, 900)
    b.seed("A", 10_000, 100.0, 0)
    assert b.q("A") == 5000
    b.apply("A", Flow("WRITING", "CALL_WRITING", "HIGH", 5000, -1.0), 80.0, 10)
    assert b.q("A") == 10_000
    assert b.s["A"].c == pytest.approx(90.0)
    b.apply("A", Flow("COVERING", "CALL_SHORT_COVERING", "HIGH", -1000, 1.5), 130.0, 20)
    assert b.s["A"].c == pytest.approx(90.0)  # average cost unchanged on covering
    assert b.stress("A", 130.0) == pytest.approx(40 / 90)
    assert b.cover_rate("A", 20) == pytest.approx(1000 / 5000)
    assert b.state("A", 130.0, 20, 0.30, 0.05) == "WRITERS_SQUEEZED"
    assert b.mtm("A", 130.0, None) is None  # OI unit unverified: no rupee figure
    assert b.mtm("A", 130.0, 65) == pytest.approx((90 - 130) * 9000 * 65)


def test_nwb_sign_and_null_until_fitted() -> None:
    put_writing = Flow("WRITING", "PUT_WRITING", "HIGH", 1000, -1.0)
    call_writing = Flow("WRITING", "CALL_WRITING", "HIGH", 1000, -1.0)
    prox = {25950.0: 1.0, 26050.0: 1.0}
    flows = [(25950, "PE", put_writing, 100.0), (26050, "CE", call_writing, 50.0)]
    nwb, den = net_writer_bias(flows, 26000, 50, 200, prox, 0.0)
    assert nwb == pytest.approx((100_000 - 50_000) / 150_000)  # more put writing below: bullish
    assert den == 150_000
    assert net_writer_bias(flows, 26000, 50, 200, prox, None)[0] is None


def test_gex_conventions_and_flip() -> None:
    t = 5 / 365
    strikes = [
        Strike(k, kind, 1000.0 if (kind == "CE") == (k >= 26000) else 200.0, 0.13, None)
        for k in range(25700, 26350, 50)
        for kind in ("CE", "PE")
    ]  # puts heavy below, calls heavy above: the US-convention profile crosses zero near spot
    g = gex_reading(strikes, 26000.0, t, 65, 50, 300, "DEALER_LONG_CALLS_SHORT_PUTS", False, 10, 300)
    assert g.net["DEALER_SHORT_BOTH"] is not None
    assert g.net["DEALER_SHORT_BOTH"] < 0  # negative everywhere
    assert g.flip["DEALER_SHORT_BOTH"] is None  # a profile negative at every price never crosses zero (§4.4.6)
    assert g.flip["DEALER_LONG_CALLS_SHORT_PUTS"] is not None
    gm = black76_greeks("CE", 26000.0, 26000, t, 0.13)
    assert gm is not None
    one = net_gex([Strike(26000, "CE", 1000, 0.13, None)], 26000.0, t, 65, "DEALER_LONG_CALLS_SHORT_PUTS")
    assert one == pytest.approx(gm.gamma * 1000 * 65 * 26000**2 * 0.01)
    w = net_gex([Strike(26000, "CE", 1000, 0.13, "WRITING")], 26000.0, t, 65, "OI_CHANGE_INFERRED")
    assert w == pytest.approx(one)  # customer writing → dealer long gamma


def _leg(k: float, kind: str, iv: float) -> Leg:
    return Leg(k, kind, f"S{k}{kind}", 10, 9.9, 10.1, 1e5, 0, 1e5, 1e4, 0.5, 0.001, -1, 10.0, iv)


def test_smile_fit_recovers_a_quadratic_and_flags_a_wall_and_parity_break() -> None:
    f = 26000.0
    legs = []
    for k in range(25600, 26450, 50):
        x = math.log(k / f)
        iv = 0.13 - 0.2 * x + 3.0 * x * x + (0.02 if k == 26200 else 0.0)  # a 2-vol-point bump at 26200
        legs += [_leg(k, "CE", iv), _leg(k, "PE", iv + (0.01 if k == 25800 else 0.0))]
    fit, flags = fit_smile(legs, f, 7, 1.5, 0.5)
    assert flags == []
    assert fit is not None
    assert fit.a == pytest.approx(0.13, abs=2e-3)
    assert 25800 in fit.parity_break  # CE/PE disagree by a vol point
    z26200 = fit.z[26200.0]
    assert z26200 is not None
    assert z26200 > 3
    tr = SmileTracker(300, 600, 0.7)
    for s in range(0, 660, 6):
        tr.update(fit.z, s)
    walls = tr.walls(fit, {26200.0: 0.1}, {26200.0: 1.0}, {26200.0: 1.0}, 2.0, 0.05, 660)
    assert [(w.strike, w.kind) for w in walls] == [(26200.0, "IV_DEMAND_WALL")]
    tr2 = SmileTracker(300, 600, 0.7)
    tr2.update(fit.z, 0)
    assert tr2.walls(fit, {26200.0: 0.1}, {26200.0: 1.0}, {26200.0: 1.0}, 2.0, 0.05, 1) == []  # not persistent yet
    few, flags2 = fit_smile(legs[:6], f, 7, 1.5, 0.5)
    assert few is None
    assert flags2 == ["SMILE_UNFIT"]
