"""The S/R battle engine (engine/ind/sr_battle.py) on controlled sessions: touch verdicts, level dominance across
touches, breakout / fakeout classification, the setup gates, deduplication, lifecycle and persistence."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from engine.ind.sr_battle import SrBattle
from engine.ind.touch_analysis import TouchAnalyzer
from tests.unit.sr_battle_fixtures import RES, SUP, T0, background, candle

S2 = {**SUP, "id": "S-25930", "price": 25930.0, "low": 25927.5, "high": 25932.5, "score": 8.0}
R2 = {**RES, "id": "R-26050", "price": 26050.0, "low": 26047.5, "high": 26052.5, "score": 8.0}  # a valid target


def _run(bars: list[dict[str, Any]], levels: list[dict[str, Any]], minutes: int, sb: SrBattle | None = None,
         lag: float = 1.0) -> tuple[dict[str, Any], SrBattle]:  # fmt: skip
    ta, sb = TouchAnalyzer(), sb or SrBattle()
    now = T0 + dt.timedelta(minutes=minutes)
    out = ta.update(now, bars, levels, None, None, None)
    res = sb.update(now, list(ta.final.values()), out["live"], bars, levels, None, None, None, None, [], lag)
    return res, sb


def _support_story() -> tuple[list[dict[str, Any]], int]:
    """The owner's example: buyers win twice at 25900, sellers win the third test, the fourth breaks it and a second
    close below accepts the break."""
    bars = background(12, 25950)
    k = 12
    bars += candle(k, 25925, 25927, 25899, 25922, 3000, 7000, (300, 1500))  # 1: buyers
    k += 1
    bars += candle(k, 25922, 25936, 25920, 25934, 1500)
    k += 1
    bars += candle(k, 25934, 25936, 25915, 25918, -1500)
    k += 1
    bars += candle(k, 25918, 25921, 25899.5, 25919, 2500, 7000, (400, 1400))  # 2: buyers
    k += 1
    bars += candle(k, 25919, 25930, 25917, 25926, 1000)
    k += 1
    bars += candle(k, 25926, 25928, 25910, 25912, -1000)
    k += 1
    bars += candle(k, 25912, 25913, 25897, 25899, -6000, 9000, (1800, 300))  # 3: sellers, weak recovery
    k += 1
    bars += candle(k, 25899, 25900, 25880, 25884, -7000, 9000, (2000, 300))  # 4: breaks with displacement
    k += 1
    bars += candle(k, 25884, 25888, 25875, 25878, -3000)  # accepted below
    k += 1
    bars += candle(k, 25878, 25880, 25870, 25875, -500, forming=True)
    return bars, k


def _uptrend_retest(clean: bool = True) -> tuple[list[dict[str, Any]], int]:
    """A rising session crosses 25930 (with strong buying and volume when ``clean``; on thin, mixed flow otherwise),
    pulls back and retests it from above with buying in the band."""
    bars: list[dict[str, Any]] = []
    for k in range(12):
        o = 25850 + 10 * k
        brk = k in (8, 9)  # the two candles that close above the 25930 band
        d = (6000 if clean else 300) if brk else (2500 if k % 3 else -1500)
        bars += candle(k, o, o + 11, o - 3, o + 8, d, 9000 if brk and clean else 5000)
    k = 12
    bars += candle(k, 25968, 25972, 25950, 25952, -1500)
    k += 1
    bars += candle(k, 25952, 25955, 25940, 25942, -1000)
    k += 1
    bars += candle(k, 25942, 25948, 25929, 25945, 3500, 8000, (300, 1600))  # the retest
    k += 1
    return bars, k


def test_touch_verdicts_and_dominance_follow_the_whole_battle() -> None:
    bars, k = _support_story()
    res, _ = _run(bars, [SUP, RES], 5 * k + 1)
    at = [t for t in res["touches"] if t["level_id"] == SUP["id"]]
    assert [t["verdict"]["side"] for t in at] == ["BUYERS", "BUYERS", "SELLERS", "SELLERS"]
    row = next(r for r in res["levels"] if r["id"] == SUP["id"])
    kinds = [e["kind"] for e in row["events"]]
    assert "BREAKDOWN_CONFIRMED" in kinds
    assert "FLIP" in kinds
    assert row["role"] == "RESISTANCE"
    assert row["flipped"] is True
    assert row["dominance"]["side"] == "SELLERS"  # not still buyers because the first two touches held
    assert row["dominance"]["buyer_wins"] == 2
    assert row["dominance"]["seller_wins"] == 2
    # buyer dominance is not a BUY: the first two touches fight a falling market (countertrend gate)
    first = at[0]["decision"]
    assert first["family"] == "A_SUPPORT_REJECTION_BUY"
    assert first["status"] == "NO TRADE — REJECTION SETUPS ARE OFF"  # owner 2026-12-18: confirmed breakouts only
    assert not res["signals"]


def test_breakout_retest_buy_waits_for_the_confirmation_candle_then_fires_once() -> None:
    bars, k = _uptrend_retest()
    res, sb = _run([*bars, *candle(k, 25945, 25950, 25943, 25948, 0, forming=True)], [S2, R2], 5 * k + 1)
    assert not res["signals"]  # the retest closed, but its confirmation candle has not
    assert res["touches"][-1]["decision"]["status"] == "SETUP DETECTED — WAITING FOR THE CONFIRMATION CANDLE"
    bars += candle(k, 25945, 25960, 25943, 25958, 2500)  # closes above the band: accepted
    res, sb = _run([*bars, *candle(k + 1, 25958, 25960, 25955, 25957, 0, forming=True)], [S2, R2], 5 * k + 6, sb)
    sig = res["signals"]
    assert len(sig) == 1
    s = sig[0]
    assert (s["family"], s["direction"], s["state"]) == ("C_BREAKOUT_RETEST_BUY", "BUY", "BUY_CONFIRMED")
    assert s["entry"] == 25958.0  # the confirmation candle's close
    assert s["invalidation"] < 25927.5
    assert s["target"] == 26047.5
    assert s["rr"] >= 1.5
    t = next(x for x in res["touches"] if x.get("decision", {}).get("signal_id") == s["id"])
    assert all(g["pass"] for g in t["decision"]["gates"])
    assert t["decision"]["breakout"]["clean"] is True
    # the same publish again (and again) issues no second signal
    res2, _ = _run([*bars, *candle(k + 1, 25958, 25960, 25955, 25957, 0, forming=True)], [S2, R2], 5 * k + 7, sb)
    assert len(res2["signals"]) == 1


def test_fake_breakout_and_unconfirmed_retest_issue_no_signal() -> None:
    """A break on thin flow and volume is a trap sign; a retest whose next candle falls back is not confirmed."""
    bars, k = _uptrend_retest(clean=False)
    bars += candle(k, 25945, 25960, 25943, 25958, 2500)
    res, _ = _run([*bars, *candle(k + 1, 25958, 25960, 25955, 25957, 0, forming=True)], [S2, R2], 5 * k + 6)
    assert not res["signals"]
    d = res["touches"][-1]["decision"]
    assert d["status"] == "NO TRADE — POSSIBLE TRAP / FAKE BREAKOUT"
    assert any("no aggressive flow" in x or "low participation" in x for x in d["breakout"]["trap_signs"])
    bars, k = _uptrend_retest()
    bars += candle(k, 25945, 25947, 25926, 25929, -2500)  # back into the band: the retest is not accepted
    res, _ = _run([*bars, *candle(k + 1, 25929, 25931, 25925, 25928, 0, forming=True)], [S2, R2], 5 * k + 6)
    assert not res["signals"]
    retest = next(x for x in res["touches"] if x["decision"].get("family") == "C_BREAKOUT_RETEST_BUY")
    assert any(g["gate"] == "Confirmation candle" and not g["pass"] for g in retest["decision"]["gates"])


def test_signal_invalidated_by_a_close_beyond_its_invalidation() -> None:
    bars, k = _uptrend_retest()
    bars += candle(k, 25945, 25960, 25943, 25958, 2500)  # confirmation
    bars += candle(k + 1, 25958, 25959, 25915, 25918, -4000)  # closes below the invalidation
    res, _ = _run([*bars, *candle(k + 2, 25918, 25920, 25915, 25916, 0, forming=True)], [S2, R2], 5 * k + 11)
    s = next(x for x in res["signals"] if x["family"] == "C_BREAKOUT_RETEST_BUY")
    assert s["state"] == "SIGNAL_INVALIDATED"
    assert [h["state"] for h in s["history"]] == ["BUY_CONFIRMED", "SIGNAL_INVALIDATED"]


def test_inconclusive_when_the_evidence_is_thin_and_missing_data_is_not_evidence() -> None:
    bars = background(12, 25950)
    bars += candle(12, 25906, 25908, 25899, 25904, 0.0)  # a doji on the level: no aggression, no footprint
    bars += candle(13, 25904, 25910, 25903, 25908, 0.0, forming=True)
    res, _ = _run(bars, [SUP, RES], 5 * 13 + 1)
    t = res["touches"][-1]
    assert t["verdict"]["side"] == "INCONCLUSIVE"
    assert "footprint" not in t["groups"]
    assert "footprint cells in the band" in t["missing"]
    assert t["coverage"] < 1.0


def test_failed_breakout_and_sweep_are_classified() -> None:
    bars = background(12, 25970)
    bars += candle(12, 25975, 25990, 25972, 25988, 1500)
    bars += candle(13, 25988, 26010, 25986, 26008, 3000)  # closes above the resistance band: an attempt
    bars += candle(14, 26008, 26009, 25990, 25992, -3500)  # back below the level price: failed breakout
    bars += candle(15, 25992, 25995, 25975, 25985, -500)
    bars += candle(16, 25985, 25987, 25980, 25982, 0, forming=True)
    res, _ = _run(bars, [SUP, RES], 5 * 16 + 1)
    row = next(r for r in res["levels"] if r["id"] == RES["id"])
    kinds = [e["kind"] for e in row["events"]]
    assert kinds[:2] == ["BREAKOUT_ATTEMPT", "FAILED_BREAKOUT"]
    assert row["fakeouts"] == 1
    assert row["fakeout_last"] == "FAILED_BREAKOUT"
    # a wick through the band that closes back below the level in the same candle: a liquidity sweep
    bars = background(12, 25975)
    bars += candle(12, 25985, 26015, 25983, 25986, 2500)  # spikes 12 points through, closes in the lower third
    bars += candle(13, 25986, 25988, 25980, 25982, 0, forming=True)
    res, _ = _run(bars, [SUP, RES], 5 * 13 + 1)
    row = next(r for r in res["levels"] if r["id"] == RES["id"])
    assert [e["kind"] for e in row["events"]] == ["SWEEP_ABOVE"]


def test_verdicts_are_not_repainted_and_survive_a_restart(tmp_path: Path) -> None:
    bars, k = _support_story()
    path = tmp_path / "sr_battle.json"
    res, _ = _run(bars, [SUP, RES], 5 * k + 1, SrBattle(path))
    before = {f"{t['level_id']}@{t['start']}": (t["verdict"]["side"], t["D"]) for t in res["touches"]}
    assert path.exists()
    # a restarted engine reloads the day's finalised touches instead of recomputing them
    res2, sb2 = _run(bars, [SUP, RES], 5 * k + 1, SrBattle(path))
    after = {f"{t['level_id']}@{t['start']}": (t["verdict"]["side"], t["D"]) for t in res2["touches"]}
    assert after == before
    assert all(r.get("restored") for r in sb2.records.values())
    # a touch first finalised during a catch-up (the live view far behind) never yields a signal
    bars_u, ku = _uptrend_retest()
    bars_u += candle(ku, 25945, 25960, 25943, 25958, 2500)
    res3, _ = _run([*bars_u, *candle(ku + 1, 25958, 25960, 25955, 25957, 0, forming=True)], [S2, R2], 5 * ku + 6,
                   lag=900.0)  # fmt: skip
    assert not res3["signals"]
    t3 = next(x for x in res3["touches"] if x["decision"].get("family") == "C_BREAKOUT_RETEST_BUY")
    assert any(g["gate"] == "Data quality" and not g["pass"] for g in t3["decision"]["gates"])


def test_only_the_drawn_levels_are_analysed_and_listed() -> None:
    """Owner 2026-12-18 00:41: a level the map does not draw gets no touches, no row and is no target."""
    bars, k = _support_story()
    ta, sb = TouchAnalyzer(), SrBattle()
    now = T0 + dt.timedelta(minutes=5 * k + 1)
    out = ta.update(now, bars, [RES], None, None, None)  # SUP is active in the map but not drawn
    res = sb.update(now, list(ta.final.values()), out["live"], bars, [RES], None, None, None, None, [], 1.0,
                    [SUP, RES])  # fmt: skip
    assert [r["id"] for r in res["levels"]] == [RES["id"]]
    assert all(t["level_id"] == RES["id"] for t in res["touches"])


def test_open_factors_feed_the_groups() -> None:
    """Owner 2026-12-18 01:01: icebergs / cancels / big orders / sweeps in the band, GEX / PCR / skew over the candle,
    trend regime / day type / noise area / ADX / jump in the context."""
    bars, k = _uptrend_retest()
    forming = candle(k - 1, 25942, 25948, 25929, 25945, 3500, 8000, (300, 1600))  # the retest candle, still forming
    bars = bars[:-5] + forming[:4] + [{**forming[4], "forming": True}]
    sb = SrBattle()
    ob = {"imbalance": {"I5": 0.3, "I10": 0.25, "I20": 0.2, "ofi_depth3": 40.0},
          "per_row": [{"price": 25930.0, "side": "BID", "iceberg_score": 0.8, "cancelled_lots": 1.0, "big_tag": True,
                       "executed": 5.0},
                      {"price": 25935.0, "side": "ASK", "iceberg_score": 0.0, "cancelled_lots": 9.0, "big_tag": False,
                       "executed": 1.0}],
          "trap_zones": [{"source": "liquidity_sweep", "side": "TRAPPED_SELLERS", "low": 25926.0,
                          "high": 25929.0}]}  # fmt: skip
    desk0 = {"gamma": {"convention": "C", "net_gex": {"C": 5e9}, "flip_level": {"C": 25900.0}}, "pcr_oi": 0.90,
             "writers": {"rr25": -3.0}}  # fmt: skip
    desk1 = {**desk0, "pcr_oi": 0.95, "writers": {"rr25": -2.0}}
    ta = TouchAnalyzer()
    now = T0 + dt.timedelta(minutes=5 * (k - 1) + 3)
    out = ta.update(now, bars, [S2, R2], None, None, None)
    sb.update(now, list(ta.final.values()), out["live"], bars, [S2, R2], ob, {"desk": desk0}, None, None, [], 1.0)
    res = sb.update(now, list(ta.final.values()), out["live"], bars, [S2, R2], ob, {"desk": desk1}, None, None, [],
                    1.0)  # fmt: skip
    lv = res["live"][0]
    dep = lv["groups"]["depth"]["detail"]
    assert dep["iceberg_bid"] == 0.8 and dep["sweeps"] == ["TRAPPED_SELLERS"]  # noqa: PT018
    assert lv["groups"]["depth"]["e"] > 0
    opt = lv["groups"]["options"]["detail"]
    assert opt["net_gex"] == 5e9 and opt["pcr_change_in_candle"] == 0.05 and opt["rr25_change_in_candle"] == 1.0  # noqa: PT018
    assert lv["groups"]["options"]["e"] > 0  # long gamma at a support from above, put OI building, skew to calls
    ctx = lv["groups"]["context"]["detail"]
    assert ctx["adx"] is not None and ctx["trend_regime"] is not None and ctx["day_type"] is not None  # noqa: PT018


def test_verdicts_and_signals_are_graded() -> None:
    bars, k = _uptrend_retest()
    for j in range(4):  # the rally resumes after the retest: the BUY reaches its target or times out in profit
        bars += candle(k + j, 25945 + 20 * j, 25970 + 20 * j, 25944 + 20 * j, 25965 + 20 * j, 2000)
    bars += candle(k + 4, 26025, 26060, 26020, 26055, 2000)
    bars += candle(k + 5, 26055, 26057, 26050, 26052, 0, forming=True)
    res, _ = _run(bars, [S2, R2], 5 * (k + 5) + 1)
    g = res["grading"]["today"]
    assert g["verdicts_graded"] >= 1 and g["right"] >= 1  # noqa: PT018
    s = next(x for x in res["signals"] if x["family"] == "C_BREAKOUT_RETEST_BUY")
    assert s["result"] == "TARGET_REACHED" and s["r_multiple"] == s["rr"]  # noqa: PT018
    assert g["by_family"]["C_BREAKOUT_RETEST_BUY"]["target"] == 1
