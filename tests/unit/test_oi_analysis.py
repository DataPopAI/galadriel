"""OI / change-in-OI analysis (engine/opt/oi_analysis.py): formulas, the eight CE/PE classes, edge cases, and the
additive guarantee that the existing Options Desk snapshot is unchanged."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

import pytest

from engine.opt.chain import IST, Chain, Leg
from engine.opt.oi_analysis import OiAnalysis, OiParams, compact

EXP = dt.date(2026, 12, 15)
T0 = dt.datetime(2026, 12, 14, 10, 0, tzinfo=IST).timestamp()
P = OiParams(lot_size=65, oi_unit="UNITS")


def leg(k: float, kind: str, oi: float | None, ltp: float | None, *, vol: float | None = 1000.0,
        iv: float | None = 0.12, greeks: bool = True, prev_oi: float | None = 100_000.0) -> Leg:  # fmt: skip
    g = (0.5 if kind == "CE" else -0.5, 0.001, -5.0, 10.0) if greeks else (None, None, None, None)
    return Leg(k, kind, f"NSE:NIFTY{int(k)}{kind}", ltp, None if ltp is None else ltp - 0.5,
               None if ltp is None else ltp + 0.5, oi, None, prev_oi, vol, g[0], g[1], g[2], g[3], iv)  # fmt: skip


def chain(legs: list[Leg], spot: float = 26000.0, expiry: dt.date = EXP) -> Chain:
    return Chain(0, expiry, "W", spot, spot + 40, 13.0, None, None, legs)


def contract(rep: dict[str, Any], k: float, kind: str) -> dict[str, Any]:
    return next(c for c in rep["contracts"] if c["strike"] == k and c["type"] == kind)


@pytest.mark.parametrize(("kind", "dp", "doi", "cls"), [
    ("CE", 10.0, 20_000.0, "LONG_BUILDUP"), ("CE", -10.0, 20_000.0, "SHORT_BUILDUP"),
    ("CE", 10.0, -20_000.0, "SHORT_COVERING"), ("CE", -10.0, -20_000.0, "LONG_UNWINDING"),
    ("PE", 10.0, 20_000.0, "LONG_BUILDUP"), ("PE", -10.0, 20_000.0, "SHORT_BUILDUP"),
    ("PE", 10.0, -20_000.0, "SHORT_COVERING"), ("PE", -10.0, -20_000.0, "LONG_UNWINDING")])  # fmt: skip
def test_the_eight_premium_x_oi_classes(kind: str, dp: float, doi: float, cls: str) -> None:
    a = OiAnalysis(P)
    a.update(chain([leg(26000, kind, 100_000, 100.0)]), 26000.0, 26040.0, T0)
    a.update(chain([leg(26000, kind, 100_000 + doi, 100.0 + dp)]), 26000.0, 26040.0, T0 + 16 * 60)
    c = contract(a.report(EXP, T0 + 16 * 60), 26000, kind)
    assert c["class"] == cls
    assert c["d_oi_15m"] == doi
    assert c["d_oi_pct_15m"] == pytest.approx(100 * doi / 100_000)
    assert c["d_premium_15m"] == dp
    assert c["confidence"] in ("LOW", "MEDIUM", "HIGH")
    assert "possible" in c["reading"] or "probable" in c["reading"] or "likely" in c["reading"]


def test_insignificant_changes_stay_neutral() -> None:
    a = OiAnalysis(P)
    a.update(chain([leg(26000, "CE", 100_000, 100.0)]), 26000.0, 26040.0, T0)
    a.update(chain([leg(26000, "CE", 101_000, 100.05)]), 26000.0, 26040.0, T0 + 16 * 60)  # 1 % OI, one tick
    assert contract(a.report(EXP, T0 + 16 * 60), 26000, "CE")["class"] == "NEUTRAL"


def test_zero_previous_oi_premium_and_volume_are_never_fabricated() -> None:
    a = OiAnalysis(P)
    a.update(chain([leg(26000, "CE", 0, 0.0, vol=0.0, prev_oi=0.0)]), 26000.0, None, T0)
    a.update(chain([leg(26000, "CE", 5000, 3.0, vol=0.0, prev_oi=0.0)]), 26000.0, None, T0 + 60)
    c = contract(a.report(EXP, T0 + 60), 26000, "CE")
    assert c["d_oi_last"] == 5000
    assert c["d_oi_pct_last"] is None  # previous OI zero → undefined, not infinite
    assert c["d_premium_pct_last"] is None  # previous premium zero
    assert c["new_positioning"] is True
    assert c["rvol_session"] is None
    assert c["abs_d_oi_volume_ratio"] is None  # zero interval volume


def test_missing_greeks_and_invalid_iv_are_flagged_and_exposures_null() -> None:
    a = OiAnalysis(P)
    a.update(chain([leg(26000, "CE", 100_000, 100.0, iv=0.0, greeks=False)]), 26000.0, None, T0)
    a.update(chain([leg(26000, "CE", 120_000, 90.0, iv=0.0, greeks=False)]), 26000.0, None, T0 + 16 * 60)
    rep = a.report(EXP, T0 + 16 * 60)
    c = contract(rep, 26000, "CE")
    assert c["iv"] is None
    assert c["delta_exposure_change"] is None
    assert {"GREEKS_MISSING", "IV_INVALID_OR_MISSING"} <= set(rep["data_quality"]["flags"])


def test_greek_exposure_proxies_and_units() -> None:
    a = OiAnalysis(P)
    a.update(chain([leg(26000, "CE", 100_000, 100.0)]), 26000.0, None, T0)
    a.update(chain([leg(26000, "CE", 110_000, 110.0)]), 26000.0, None, T0 + 16 * 60)
    c = contract(a.report(EXP, T0 + 16 * 60), 26000, "CE")
    assert c["delta_exposure_change"] == pytest.approx(10_000 * 1.0 * 0.5)  # OI_UNIT UNITS → multiplier 1
    assert c["gamma_exposure_change"] == pytest.approx(10_000 * 0.001)
    assert c["vega_exposure_change"] == pytest.approx(10_000 * 10.0)
    assert c["delta_oi_proxy_change"] == pytest.approx(110_000 * 0.5 - 100_000 * 0.5)
    assert c["theta_oi_proxy"] == pytest.approx(110_000 * -5.0)
    contracts_unit = OiAnalysis(OiParams(lot_size=65, oi_unit="CONTRACTS"))
    contracts_unit.update(chain([leg(26000, "CE", 100, 100.0)]), 26000.0, None, T0)
    contracts_unit.update(chain([leg(26000, "CE", 110, 110.0)]), 26000.0, None, T0 + 16 * 60)
    assert contract(contracts_unit.report(EXP, T0 + 16 * 60), 26000, "CE")["delta_exposure_change"] == pytest.approx(
        10 * 65 * 0.5
    )
    unverified = OiAnalysis(OiParams(lot_size=65, oi_unit=None))
    unverified.update(chain([leg(26000, "CE", 100, 100.0)]), 26000.0, None, T0)
    assert "OI_UNIT_UNVERIFIED_EXPOSURES_NULL" in unverified.report(EXP, T0)["data_quality"]["flags"]


def test_duplicate_stale_and_irregular_snapshots() -> None:
    a = OiAnalysis(P)
    assert a.update(chain([leg(26000, "CE", 100_000, 100.0)]), 26000.0, None, T0)
    assert not a.update(chain([leg(26000, "CE", 100_000, 101.0)]), 26000.0, None, T0 + 3)  # premium-only refresh
    a.update(chain([leg(26000, "CE", 100_100, 101.0)]), 26000.0, None, T0 + 60)
    a.update(chain([leg(26000, "CE", 100_200, 101.0)]), 26000.0, None, T0 + 120)
    a.update(chain([leg(26000, "CE", 100_300, 101.0)]), 26000.0, None, T0 + 120 + 900)  # a 15-minute hole
    rep = a.report(EXP, T0 + 120 + 900 + 600)  # 10 minutes after the last OI change
    q = rep["data_quality"]
    assert q["duplicate_oi_snapshots_skipped"] == 1
    assert "IRREGULAR_SNAPSHOT_INTERVALS" in q["flags"]
    assert "OI_SNAPSHOT_STALE" in q["flags"]
    assert rep["status"] == "STALE"
    assert rep["assessment"]["overall"] == "INSUFFICIENT_DATA"


def test_acceleration_deceleration_reversal_and_persistence() -> None:
    a = OiAnalysis(P)
    ois = [100_000, 100_100, 100_400, 100_900, 101_000, 100_800]  # +100, +300, +500, +100, -200 per minute
    for i, oi in enumerate(ois):
        a.update(chain([leg(26000, "PE", oi, 50.0)]), 26000.0, None, T0 + 60 * i)
    c = contract(a.report(EXP, T0 + 300), 26000, "PE")
    assert c["oi_rate_per_min"] == -200
    assert c["oi_accel_per_min"] == -300  # -200 − (+100): a sudden reduction after a build
    assert c["direction_changes"] == 1
    assert c["persistence"] == pytest.approx(0.2)  # one of five changes in the latest direction
    b = OiAnalysis(P)
    for i, oi in enumerate([100_000, 100_100, 100_300, 100_600]):
        b.update(chain([leg(26000, "PE", oi, 50.0)]), 26000.0, None, T0 + 60 * i)
    cb = contract(b.report(EXP, T0 + 180), 26000, "PE")
    assert cb["oi_accel_per_min"] == 100
    assert cb["persistence"] == 1.0
    assert cb["persistence_run"] == 3


def test_irregular_intervals_are_normalised_per_minute() -> None:
    a = OiAnalysis(P)
    for t, oi in ((0, 100_000), (60, 100_100), (240, 100_400)):  # +100 in 1 min, then +300 in 3 min
        a.update(chain([leg(26000, "CE", oi, 50.0)]), 26000.0, None, T0 + t)
    c = contract(a.report(EXP, T0 + 240), 26000, "CE")
    assert c["oi_rate_per_min"] == 100
    assert c["oi_accel_per_min"] == 0  # same rate: no false acceleration


def _two(a: OiAnalysis, before: list[Leg], after: list[Leg], *, fut0: float = 26040.0, fut1: float = 26040.0,
         spot: float = 26000.0) -> dict[str, Any]:  # fmt: skip
    for i in range(3):  # three snapshots before the window so the report is fresh and the window exists
        last = before[-1]
        a.update(chain([*before[:-1], leg(last.strike, last.kind, (last.oi or 0) + i, last.ltp)], spot), spot, fut0,
                 T0 + 60 * i)  # fmt: skip
    a.update(chain(after, spot), spot, fut1, T0 + 120 + 16 * 60)
    return a.report(EXP, T0 + 120 + 16 * 60)


def test_pcr_and_pcr_change_attribution_and_ratio_guard() -> None:
    before = [leg(26000, "CE", 200_000, 100.0), leg(26000, "PE", 100_000, 100.0)]
    after = [leg(26000, "CE", 180_000, 120.0), leg(26000, "PE", 130_000, 80.0)]
    rep = _two(OiAnalysis(P), before, after)
    ch = rep["chain"]
    assert ch["pcr_oi"] == pytest.approx(130_000 / 180_000, abs=1e-3)
    assert set(ch["pcr_change_attribution"]) == {"put OI increased", "call OI decreased"}
    assert ch["pcr_d_oi_window"] is None
    assert "both positive" in ch["pcr_d_oi_note"]  # CE ΔOI negative
    both = _two(OiAnalysis(P), before, [leg(26000, "CE", 220_000, 90.0), leg(26000, "PE", 130_000, 80.0)])
    assert both["chain"]["pcr_d_oi_window"] == pytest.approx(30_000 / (220_000 - 200_002), abs=0.01)


def test_concentration_weakening_and_migration() -> None:
    before = [leg(k, "CE", oi, 50.0) for k, oi in ((26100, 100_000), (26200, 400_000), (26300, 100_000))]
    after = [leg(26100, "CE", 160_000, 60.0), leg(26200, "CE", 300_000, 40.0), leg(26300, "CE", 100_000, 50.0)]
    rep = _two(OiAnalysis(P), before, after)
    top = rep["chain"]["concentration"]["CE"][0]
    assert top["strike"] == 26200
    assert top["state"] == "WEAKENING"
    assert math.isclose(sum(r["share"] for r in rep["chain"]["concentration"]["CE"]), 1.0, abs_tol=1e-3)
    assert rep["chain"]["migration"]["CE"]["shift_15m_pts"] < 0  # OI moved down toward the 26100 strike
    assert any(e["event"] == "CALL_CONCENTRATION_WEAKENING" for e in rep["events"])


def test_call_short_covering_with_futures_up_and_divergence_1() -> None:
    before = [leg(26000, "CE", 200_000, 100.0), leg(26050, "CE", 300_000, 80.0)]
    after = [leg(26000, "CE", 170_000, 130.0), leg(26050, "CE", 250_000, 105.0)]
    rep = _two(OiAnalysis(P), before, after, fut0=26040.0, fut1=26080.0)
    ev = {e["event"]: e for e in rep["events"]}
    assert ev["CALL_SHORT_COVERING"]["futures_confirms"] is True
    assert ev["CALL_SHORT_COVERING"]["stage"] != "INSUFFICIENT_EVIDENCE"
    assert 1 in {d["id"] for d in rep["divergences"]}
    assert rep["assessment"]["overall"] == "BULLISH_POSITIONING_EVIDENCE"
    assert rep["assessment"]["relation_to_futures"] == "SUPPORTS_FUTURES_MOVE"
    # the same OI drop with futures FALLING is not called covering evidence
    rep2 = _two(OiAnalysis(P), before, after, fut0=26040.0, fut1=26000.0)
    assert {e["event"]: e for e in rep2["events"]}["CALL_SHORT_COVERING"]["stage"] == "INSUFFICIENT_EVIDENCE"


def test_simultaneous_buildup_and_unwinding_both_sides() -> None:
    before = [leg(26000, "CE", 200_000, 100.0), leg(26000, "PE", 200_000, 100.0)]
    up = _two(OiAnalysis(P), before, [leg(26000, "CE", 240_000, 90.0), leg(26000, "PE", 240_000, 90.0)])
    assert 5 in {d["id"] for d in up["divergences"]}
    dn = _two(OiAnalysis(P), before, [leg(26000, "CE", 160_000, 90.0), leg(26000, "PE", 160_000, 90.0)])
    assert 6 in {d["id"] for d in dn["divergences"]}


def test_put_writing_below_spot_reads_as_support_building() -> None:
    before = [leg(25900, "PE", 200_000, 60.0), leg(26000, "CE", 100_000, 100.0)]
    rep = _two(OiAnalysis(P), before, [leg(25900, "PE", 260_000, 45.0), leg(26000, "CE", 100_000, 100.0)])
    ev = {e["event"]: e for e in rep["events"]}
    assert ev["POSSIBLE_PUT_WRITING"]["beyond_spot"] == [25900]
    assert "support" in ev["POSSIBLE_PUT_WRITING"]["reading"]


def test_cross_expiry_rollover_is_not_summed() -> None:
    a = OiAnalysis(P)
    nxt = dt.date(2026, 12, 22)
    a.update(chain([leg(26000, "CE", 300_000, 100.0)]), 26000.0, None, T0)
    a.update(chain([leg(26000, "CE", 100_000, 150.0)], expiry=nxt), 26000.0, None, T0 + 30)
    a.update(chain([leg(26000, "CE", 200_000, 100.0)]), 26000.0, None, T0 + 60)
    a.update(chain([leg(26000, "CE", 190_000, 150.0)], expiry=nxt), 26000.0, None, T0 + 90)
    cx = a.report(EXP, T0 + 90)["cross_expiry"]
    assert cx["aggregation"] == "never summed across expiries"
    assert set(cx["expiries"]) == {EXP.isoformat(), nxt.isoformat()}
    roll = cx["possible_rollover"][0]
    assert roll["near_d_oi"] == -100_000
    assert roll["next_d_oi"] == 90_000


def test_expiry_day_and_expired_contracts() -> None:
    a = OiAnalysis(P)
    a.update(chain([leg(26000, "CE", 100, 10.0)], expiry=dt.date(2026, 12, 14)), 26000.0, None, T0)
    assert "EXPIRED_CONTRACTS" not in a.report(dt.date(2026, 12, 14), T0)["data_quality"]["flags"]
    a.update(chain([leg(26000, "CE", 100, 10.0)], expiry=dt.date(2026, 12, 11)), 26000.0, None, T0)
    assert "EXPIRED_CONTRACTS" in a.report(dt.date(2026, 12, 11), T0)["data_quality"]["flags"]


def test_compact_digest_and_unknowns_are_published() -> None:
    before = [leg(26000, "CE", 200_000, 100.0)]
    rep = _two(OiAnalysis(P), before, [leg(26000, "CE", 240_000, 120.0)])
    d = compact(rep)
    assert d["advisory"] is True
    assert d["assessment"]["use"].startswith("advisory")
    assert d["significant_contracts"][0]["class"] == "LONG_BUILDUP"
    assert any("opened or closed" in u for u in d["unknown"])
    assert compact({"status": "NO_DATA"})["status"] == "NO_DATA"


def test_existing_desk_snapshot_is_unchanged_by_the_addition(tmp_path: Any, monkeypatch: Any) -> None:
    """Regression: every existing snapshot field is identical whether the OI module works or raises."""
    from tests.unit.test_opt_desk import make_session
    from tools import opt_replay

    s = make_session(tmp_path)
    good = opt_replay.run(s)

    def boom(*_a: Any, **_k: Any) -> bool:
        raise RuntimeError("forced")

    monkeypatch.setattr(OiAnalysis, "update", boom)
    bad = opt_replay.run(s)
    for k in ("chains", "fp_identity", "iv_atm_min_med_max", "last_levels", "last_filter"):
        assert good[k] == bad[k], k


def test_cached_report_refreshes_age_and_goes_stale_without_recomputing() -> None:
    a = OiAnalysis(P)
    for i in range(3):
        a.update(chain([leg(26000, "CE", 100_000 + i, 100.0)]), 26000.0, None, T0 + 60 * i)
    first = a.report_cached(EXP, T0 + 120, stored=True)
    assert first["status"] == "OK"
    same = a.report_cached(EXP, T0 + 150, stored=False)
    assert same["data_quality"]["snapshot_age_min"] == 0.5
    assert same["contracts"] is first["contracts"]  # reused, not recomputed
    late = a.report_cached(EXP, T0 + 120 + 300, stored=False)
    assert late["status"] == "STALE"
    assert late["assessment"]["overall"] == "INSUFFICIENT_DATA"


def test_cross_expiry_divergence_needs_opposite_pcr_changes_not_different_levels() -> None:
    a = OiAnalysis(P)
    nxt = dt.date(2026, 12, 22)
    near0 = [leg(26000, "CE", 100_000, 100.0), leg(26000, "PE", 100_000, 100.0)]
    far0 = [leg(26000, "CE", 100_000, 150.0), leg(26000, "PE", 200_000, 150.0)]  # PCR 2.0 vs 1.0: levels differ
    a.update(chain(near0), 26000.0, None, T0)
    a.update(chain(far0, expiry=nxt), 26000.0, None, T0 + 30)
    a.update(chain([leg(26000, "CE", 100_001, 100.0), *near0[1:]]), 26000.0, None, T0 + 60)
    assert "divergence" not in a.report(EXP, T0 + 60)["cross_expiry"]
    a.update(chain([leg(26000, "CE", 100_000, 100.0), leg(26000, "PE", 130_000, 100.0)]), 26000.0, None, T0 + 90)
    a.update(chain([far0[0], leg(26000, "PE", 160_000, 150.0)], expiry=nxt), 26000.0, None, T0 + 120)
    div = a.report(EXP, T0 + 120)["cross_expiry"]["divergence"]
    assert div["near_pcr_change"] > 0
    assert div["next_pcr_change"] < 0
