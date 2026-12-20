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
    # owner 2026-12-20: rejections are analysed again; this one fights a falling market and lacks confirmation
    assert first["status"].startswith("NO TRADE")
    assert any(g["gate"] == "Rejection held, no trap" for g in first["gates"])
    assert not [x for x in res["signals"] if x["family"].startswith("A_")]


def test_breakout_retest_buy_waits_for_the_confirmation_candle_then_fires_once() -> None:
    bars, k = _uptrend_retest()
    res, sb = _run([*bars, *candle(k, 25945, 25950, 25943, 25948, 0, forming=True)], [S2, R2], 5 * k + 1)
    assert not [x for x in res["signals"] if x["family"].startswith("C")]  # the retest closed, its confirmation not
    assert res["touches"][-1]["decision"]["status"] == "SETUP DETECTED — WAITING FOR THE CONFIRMATION CANDLE"
    bars += candle(k, 25945, 25960, 25943, 25958, 2500)  # closes above the band: accepted
    res, sb = _run([*bars, *candle(k + 1, 25958, 25960, 25955, 25957, 0, forming=True)], [S2, R2], 5 * k + 6, sb)
    sig = [x for x in res["signals"] if x["family"].startswith("C")]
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
    assert len([x for x in res2["signals"] if x["family"].startswith("C")]) == 1


def test_fake_breakout_and_unconfirmed_retest_issue_no_signal() -> None:
    """A break on thin flow and volume is a trap sign; a retest whose next candle falls back is not confirmed."""
    bars, k = _uptrend_retest(clean=False)
    bars += candle(k, 25945, 25949, 25940, 25947, 60)  # the retest's next candle: thin flow, no acceptance
    res, _ = _run([*bars, *candle(k + 1, 25947, 25949, 25945, 25946, 0, forming=True)], [S2, R2], 5 * k + 6)
    assert not [x for x in res["signals"] if x["family"].startswith("C")]
    d = next(x for x in res["touches"] if x["decision"].get("family") == "C_BREAKOUT_RETEST_BUY")["decision"]
    # owner 2026-12-19 21:25: the retest still holds, so up to 3 candles after it may yet clear the flag
    assert d["status"] == "TRAP FLAG — WAITING TO SEE IF THE RETEST HOLDS"
    more = [*candle(k + 1, 25947, 25949, 25944, 25946, 50), *candle(k + 2, 25946, 25948, 25943, 25945, 40)]
    res, _ = _run([*bars, *more, *candle(k + 3, 25945, 25947, 25944, 25946, 0, forming=True)], [S2, R2], 5 * k + 16)
    assert not [x for x in res["signals"] if x["family"].startswith("C")]
    d = next(x for x in res["touches"] if x["decision"].get("family") == "C_BREAKOUT_RETEST_BUY")["decision"]
    assert d["status"] == "NO TRADE — POSSIBLE TRAP / FAKE BREAKOUT"
    assert any("no aggressive flow" in x or "low participation" in x for x in d["breakout"]["trap_signs"])
    # a thin first candle after the retest, then a strong second one: the second clears the flag and confirms
    bars, k = _uptrend_retest(clean=False)
    bars += [*candle(k, 25945, 25949, 25940, 25947, 60), *candle(k + 1, 25947, 25962, 25946, 25960, 2500)]
    res, _ = _run([*bars, *candle(k + 2, 25960, 25961, 25957, 25959, 0, forming=True)], [S2, R2], 5 * k + 11)
    sig = [x for x in res["signals"] if x["family"].startswith("C")]
    assert len(sig) == 1
    assert sig[0]["entry"] == 25960.0
    # owner 2026-12-19: the same flagged break, but the retest HOLDS and the next candle drives on with flow —
    # the retest and that candle pass the anti-trap test, which clears the flag
    bars, k = _uptrend_retest(clean=False)
    bars += candle(k, 25945, 25960, 25943, 25958, 2500)
    res, _ = _run([*bars, *candle(k + 1, 25958, 25960, 25955, 25957, 0, forming=True)], [S2, R2], 5 * k + 6)
    sig = [x for x in res["signals"] if x["family"].startswith("C")]
    assert len(sig) == 1
    d2 = next(x for x in res["touches"] if x["decision"].get("family") == "C_BREAKOUT_RETEST_BUY")["decision"]
    g11 = next(g for g in d2["gates"] if g["n"] == 11)
    assert g11["pass"]
    assert g11["why"].startswith("trap flag cleared by a held retest")
    bars, k = _uptrend_retest()
    bars += candle(k, 25945, 25947, 25926, 25929, -2500)  # back into the band: the retest is not accepted
    res, _ = _run([*bars, *candle(k + 1, 25929, 25931, 25925, 25928, 0, forming=True)], [S2, R2], 5 * k + 6)
    assert not [x for x in res["signals"] if x["family"].startswith("C")]
    retest = next(x for x in res["touches"] if x["decision"].get("family") == "C_BREAKOUT_RETEST_BUY")
    assert any(g["gate"] == "Confirmation candle" and not g["pass"] for g in retest["decision"]["gates"])


def test_signal_invalidated_by_a_close_beyond_its_invalidation() -> None:
    bars, k = _uptrend_retest()
    bars += candle(k, 25945, 25960, 25943, 25958, 2500)  # confirmation
    bars += candle(k + 1, 25958, 25959, 25915, 25918, -4000)  # closes below the invalidation
    res, _ = _run([*bars, *candle(k + 2, 25918, 25920, 25915, 25916, 0, forming=True)], [S2, R2], 5 * k + 11)
    s = next(x for x in res["signals"] if x["family"] == "C_BREAKOUT_RETEST_BUY")
    # owner 2026-12-18 12:27: the 1-minute exit check closes it inside the collapsing candle, before its 5-minute
    # close beyond the invalidation
    assert s["state"] == "SIGNAL_CLOSED"
    assert s["result"] in ("EXIT_1MIN", "EXIT_PRESSURE")
    assert 25915.0 <= s["exit"]["price"] <= 25958.0  # inside the collapsing candle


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


def _m(k: int, o: float, h: float, lo: float, c: float, d: float, v: float = 1500.0) -> dict[str, Any]:  # noqa: PLR0917
    """One 1-minute bar, minute k after 09:15."""
    return {"t": (T0 + dt.timedelta(minutes=k)).isoformat(), "o": o, "h": h, "l": lo, "c": c, "v": v, "delta": d,
            "cells": [], "forming": False}  # fmt: skip


def _runaway(pullback_low: float, trigger_close: float) -> list[dict[str, Any]]:
    """Quiet below 25930, a clean breakout (10:15 attempt, 10:20 confirmation) that runs to 25960 without a 5-minute
    retest, then a 1-minute pullback to ``pullback_low`` and a resumption bar closing at ``trigger_close``."""
    bars = background(12, 25900)  # 09:15–10:14
    for j, (o, c) in enumerate([(25905, 25915), (25915, 25925), (25925, 25935), (25935, 25942), (25942, 25945)]):
        bars.append(_m(60 + j, o, c + 1, o - 1, c, 2400, 3000))  # 10:15 attempt: +40 pts, heavy buying
    for j, (o, c) in enumerate([(25945, 25950), (25950, 25955), (25955, 25960), (25960, 25957), (25957, 25956)]):
        bars.append(_m(65 + j, o, max(o, c) + 1, min(o, c) - 1, c, 1500, 2500))  # 10:20 confirmation, high 25961
    bars.append(_m(70, 25956, 25957, max(pullback_low, 25953.0), max(pullback_low + 1, 25954.0), -300, 900))  # 10:25
    bars.append(_m(71, 25951, 25952, pullback_low, pullback_low + 1, -400, 900))
    bars.append(_m(72, pullback_low + 1, max(trigger_close, pullback_low + 2) + 1, pullback_low + 0.5, trigger_close,
                   700, 1200))  # fmt: skip
    bars.append({**_m(73, trigger_close, trigger_close + 1, trigger_close - 1, trigger_close, 0), "forming": True})
    return bars


def test_clean_breakout_without_retest_enters_on_the_1_minute_pullback() -> None:
    """Owner 2026-12-18 07:43: a break that runs gets its entry from a 38–62 % 1-minute pullback and resumption."""
    lv_r = {**R2, "id": "R-25930", "price": 25930.0, "low": 25927.5, "high": 25932.5, "role": "RESISTANCE",
            "score": 8.0}  # fmt: skip
    # phase 2 (owner 2026-12-21): the impulse runs from the breakout's own start (25904) → 25961 (57 pts), not from
    # the band's edge; a pullback to 25938 = 40 %
    bars = _runaway(25938.0, 25955.0)
    res, _ = _run(bars, [lv_r, R2], 74)
    sig = [x for x in res["signals"] if x["family"] == "E_BREAKOUT_PULLBACK_BUY"]
    assert len(sig) == 1
    s = sig[0]
    assert s["t"][11:16] == "10:27"  # the 1-minute resumption bar
    assert s["entry"] == 25955.0  # its close
    assert s["invalidation"] < 25938.0
    assert s["target"] == 26047.5
    # too deep (> 61.8 %): the break is failing, no signal
    res, _ = _run(_runaway(25924.0, 25934.0), [lv_r, R2], 74)
    assert not [x for x in res["signals"] if x["family"].startswith("E")]
    row = next(r for r in res["levels"] if r["id"] == "R-25930")
    assert row["pullback"]["status"] in ("NO TRADE — PULLBACK TOO DEEP", "NO TRADE — CLOSED BACK INSIDE THE LEVEL")
    # no pullback into the zone yet (25 %): still watching, no chase
    res, _ = _run(_runaway(25954.0, 25958.0), [lv_r, R2], 74)
    assert not [x for x in res["signals"] if x["family"].startswith("E")]


def test_rvol_and_confirmation_delta_rules() -> None:
    """Owner 2026-12-18 08:48: time-of-day RVol ≥ 1.1 and the confirmation candle's delta ≥ +5 % of its volume."""
    from engine.ind.sr_battle import rvol_of, vol_slots

    hist = [{"t": f"2026-12-1{d}T10:0{m}:00+05:30", "v": 100.0, "session": f"2026-12-1{d}"} for d in (1, 2)
            for m in range(5)]  # fmt: skip
    slots = vol_slots(hist)
    assert slots == {"10:00": 500.0}
    assert rvol_of([{"t": "2026-12-17T10:00:00+05:30", "v": 750.0}], slots) == 1.5
    assert rvol_of([{"t": "2026-12-17T11:00:00+05:30", "v": 750.0}], slots) is None  # no history for the slot

    def c5(t: str, o: float, h: float, lo: float, c: float, d: float, v: float) -> dict[str, Any]:  # noqa: PLR0917
        return {"t": f"2026-12-17T{t}:00+05:30", "o": o, "h": h, "l": lo, "c": c, "v": v, "delta": d,
                "delta_known": True}  # fmt: skip

    base = [c5(f"09:{15 + 5 * i:02d}", 100, 104, 96, 100, (-1) ** i * 300, 1000) for i in range(9)]
    att = c5("10:00", 100, 112, 100, 111, 900, 1500)
    good = c5("10:05", 111, 116, 110, 115, 300, 1500)  # +20 % of volume
    bad = c5("10:05", 111, 116, 110, 115, -150, 1500)  # −10 %: sellers on the confirmation
    sl = {"10:00": 1000.0, "10:05": 1000.0}
    ok = SrBattle._trap_check([*base, att, good], 9, 10, True, 98.0, 102.0, sl)
    assert ok["rvol"] == 1.5
    assert not any("relative volume" in x or "confirmation candle delta" in x for x in ok["trap_signs"])
    nb = SrBattle._trap_check([*base, att, bad], 9, 10, True, 98.0, 102.0, sl)
    assert any("confirmation candle delta" in x for x in nb["trap_signs"])
    low = SrBattle._trap_check([*base, att, good], 9, 10, True, 98.0, 102.0, {"10:00": 2000.0, "10:05": 2000.0})
    assert any("low relative volume" in x for x in low["trap_signs"])  # 0.75× the usual for that time


def test_exit_warning_on_rejection_at_target() -> None:
    """Owner 2026-12-18 08:43: a signal whose move fails at the target zone gets a CLOSE / TAKE PROFIT warning."""
    sb = SrBattle()
    s: dict[str, Any] = {"id": "x", "direction": "BUY", "entry": 25685.0, "invalidation": 25670.0, "target": 25740.5,
         "band": [25658.3, 25670.0], "state": "BUY_CONFIRMED", "history": []}  # fmt: skip
    after = [
        {"t": "2026-12-17T12:05:00+05:30", "o": 25709, "h": 25737, "l": 25709, "c": 25735, "v": 55120,
         "delta": 37180, "delta_known": True},
        {"t": "2026-12-17T12:10:00+05:30", "o": 25734, "h": 25734, "l": 25700, "c": 25704, "v": 23140,
         "delta": -10920, "delta_known": True},
    ]  # fmt: skip
    sb._warn(s, after, 27.55)
    w = s["warning"]
    assert w["t"][11:16] == "12:10"
    assert w["open_gain_pts"] == 19.0
    assert any("momentum flipped" in x or "target zone" in x for x in w["why"])


def test_signal_option_contract_is_ce_for_buy_pe_for_sell() -> None:
    """Owner 2026-12-18 08:57: each signal names the option to BUY (CE for BUY, PE for SELL), frozen when it fires."""
    sb = SrBattle(lot=65)
    rows = [
        {"type": "CE", "symbol": "NIFTY25700CE", "strike": 25700, "bid": 120.0, "ask": 121.0, "delta": 0.52,
         "gamma": 0.001},
        {"type": "CE", "symbol": "NIFTY25800CE", "strike": 25800, "bid": 70.0, "ask": 72.0, "delta": 0.30},
        {"type": "PE", "symbol": "NIFTY25700PE", "strike": 25700, "bid": 110.0, "ask": 111.0, "delta": -0.48},
    ]  # fmt: skip
    ce = sb._contract(rows, "BUY", 25685.0, 25670.0, 25740.0)
    assert ce is not None
    assert (ce["type"], ce["strike"], ce["buy_at"], ce["cost_per_lot"]) == ("CE", 25700, 121.0, 7865.0)
    assert ce["est_at_target"] > ce["buy_at"] > ce["est_at_stop"]
    pe = sb._contract(rows, "SELL", 25685.0, 25700.0, 25640.0)
    assert pe is not None
    assert (pe["type"], pe["strike"]) == ("PE", 25700)
    assert pe["est_at_target"] > pe["buy_at"] > pe["est_at_stop"]
    assert sb._contract(rows[1:2], "BUY", 25685.0, 25670.0, 25740.0) is None  # no contract in the delta band


def _k(i: int, o: float, h: float, lo: float, c: float, d: float, v: float) -> dict[str, Any]:  # noqa: PLR0917
    t = (T0 + dt.timedelta(minutes=5 * i)).isoformat()
    return {"t": t, "start": 555 + 5 * i, "o": o, "h": h, "l": lo, "c": c, "v": v, "delta": d, "delta_known": True,
            "minutes": 5, "forming": False}  # fmt: skip


def test_failed_breakdown_reversal_buy_with_unloosened_filters() -> None:
    """Owner 2026-12-18 10:13: a failed breakdown that closes back through the band's top is a reversal BUY — with
    the same RVol ≥ 1.1 and confirmation-delta ≥ +5 % limits as a breakout."""
    lv = {"id": "S100", "price": 100.0, "low": 98.0, "high": 102.0, "state": "ACTIVE"}
    tgt = [lv, {"id": "R135", "price": 135.0, "low": 134.0, "high": 136.0}]
    closed = [_k(i, 105, 107, 103, 105 + (i % 2), (-1) ** i * 300, 1000) for i in range(12)]
    closed += [_k(12, 104, 104.5, 94, 95, -900, 1500),  # breakdown attempt
               _k(13, 95, 101.5, 94.5, 101, 1500, 1500),  # back above the level: failed breakdown
               _k(14, 101, 106.5, 100.8, 106, 1200, 4000)]  # fmt: skip  # closes above the band, buyers +30 %
    sb = SrBattle()
    sb.vol_slots = {str(x["t"])[11:16]: 1000.0 for x in closed}
    ev = SrBattle._breaks(lv, closed, sb.vol_slots)
    assert [e["kind"] for e in ev][-2:] == ["BREAKDOWN_ATTEMPT", "FAILED_BREAKDOWN"]
    out = sb._reversal("S100", lv, ev, closed, {}, tgt, [], {"score": 100.0}, True)
    assert out is not None
    assert out["status"] == "BUY CONFIRMED"
    s = sb.signals[out["signal_id"]]
    assert (s["family"], s["entry"], s["target"]) == ("G_FAILED_BREAKDOWN_BUY", 106.0, 134.0)
    assert s["invalidation"] < 94.0
    # the same reversal on light volume (RVol < 1.1) is refused — the limits are not loosened for reversals
    sb2 = SrBattle()
    sb2.vol_slots = {str(x["t"])[11:16]: 5000.0 for x in closed}
    out2 = sb2._reversal("S100", lv, SrBattle._breaks(lv, closed, sb2.vol_slots), closed, {}, tgt, [],
                         {"score": 100.0}, True)  # fmt: skip
    assert out2 is not None
    assert out2["status"] == "NO TRADE — REVERSAL NOT CONFIRMED"
    assert any("relative volume" in w for w in out2["why"])
    assert not sb2.signals


def test_near_allowance_scales_with_volatility() -> None:
    """Owner 2026-12-18 10:13: a candle a few points short of a level counts as a NEAR test (max(2, 0.15 × ATR5))."""
    from engine.ind.touch_analysis import NEAR_ATR_FRAC, NEAR_PTS

    assert NEAR_PTS == 2.0
    assert NEAR_ATR_FRAC == 0.15


def test_rvol_takes_the_stronger_candle() -> None:
    """Owner 2026-12-18 10:56: a quiet attempt candle does not hide a heavy confirmation candle (18 Dec 10:35/10:40)."""
    base = [_k(i, 100, 104, 96, 100, (-1) ** i * 300, 1000) for i in range(9)]
    att = _k(9, 100, 112, 100, 111, 900, 400)  # quiet attempt
    cf = _k(10, 111, 116, 110, 115, 600, 1400)  # heavy confirmation, +43 % delta
    slots = {str(x["t"])[11:16]: 1000.0 for x in [*base, att, cf]}
    out = SrBattle._trap_check([*base, att, cf], 9, 10, True, 98.0, 102.0, slots)
    assert out["rvol"] == 1.4  # not the 0.9 average
    assert not any("relative volume" in x for x in out["trap_signs"])


def test_rvol_limit_is_1_1() -> None:
    """Owner 2026-12-18 11:07: the RVol limit is 1.1 (18 Dec 10:40 at 25697 was 1.13)."""
    from engine.ind.sr_battle import TRAP_MIN_RVOL

    assert TRAP_MIN_RVOL == 1.1


def test_signal_tracked_until_15_15_or_exit_warning() -> None:
    """Owner 2026-12-18 11:32: no 30-minute expiry — target, stop, exit warning, or 15:15."""
    sb = SrBattle()
    base = {"direction": "BUY", "entry": 100.0, "invalidation": 90.0, "target": 200.0, "rr": 10.0,
            "state": "BUY_CONFIRMED"}  # fmt: skip
    closed = [_k(i, 101, 102, 100, 101, 0, 1000) for i in range(80)]
    sb.signals = {"a": {**base, "id": "a", "t": closed[10]["t"], "history": []}}
    sb._lifecycle(closed[:30], [])  # 19 candles later (95 minutes): still open
    assert sb.signals["a"]["state"] == "BUY_CONFIRMED"
    sb._lifecycle(closed, [])
    s = sb.signals["a"]
    assert (s["result"], s["history"][-1]["t"][11:16]) == ("CLOSED_AT_15_15", "15:10")
    # an exit warning closes it at the warning candle
    warn = [*closed[:12], _k(12, 101, 101, 99, 99, -300, 1000)]  # closes back inside the broken level
    sb.signals = {"b": {**base, "id": "b", "t": closed[10]["t"], "band": [99.5, 100.5], "history": []}}
    sb._lifecycle(warn, [])
    assert sb.signals["b"]["result"] == "EXIT_WARNING"
    assert sb.signals["b"]["state"] == "SIGNAL_CLOSED"


def test_fast_entry_on_a_clean_breakout_candle() -> None:
    """Owner 2026-12-18 11:40: enter at the close of the breakout candle itself when it alone shows a clean break."""
    lv = {"id": "R100", "price": 100.0, "low": 98.0, "high": 102.0, "state": "ACTIVE"}
    tgt = [lv, {"id": "R130", "price": 130.0, "low": 129.0, "high": 131.0}]
    base = [_k(i, 95, 97, 93, 95 + (i % 2), (-1) ** i * 300, 1000) for i in range(12)]
    strong = _k(12, 97, 106.5, 96.8, 106, 1500, 3000)
    sb = SrBattle()
    sb.vol_slots = {str(x["t"])[11:16]: 1000.0 for x in [*base, strong]}
    closed = [*base, strong]
    ev = SrBattle._breaks(lv, closed, sb.vol_slots)
    out = sb._fast("R100", lv, ev, closed, {}, tgt, [], {"score": 100.0}, True)
    assert out is not None
    assert out["status"] == "BUY CONFIRMED"
    s = sb.signals[out["signal_id"]]
    assert (s["family"], s["trigger"], s["entry"], s["target"]) == ("I_FAST_BREAKOUT_BUY", "BREAKOUT CANDLE", 106.0,
                                                                   129.0)  # fmt: skip
    assert s["invalidation"] < 98.0
    assert sb._fast_for("R100", strong["t"])  # the retest / pullback entries stand aside for this break
    # a weak breakout candle (thin delta, closing mid-range) is no fast entry
    weak = _k(12, 97, 106.5, 96.8, 102.5, 100, 3000)
    sb2 = SrBattle()
    sb2.vol_slots = sb.vol_slots
    out2 = sb2._fast("R100", lv, SrBattle._breaks(lv, [*base, weak], sb2.vol_slots), [*base, weak], {}, tgt, [],
                     {"score": 100.0}, True)  # fmt: skip
    assert out2 is not None
    assert out2["status"] == "NO FAST ENTRY ON THE BREAKOUT CANDLE"
    assert not sb2.signals


def _m1(k: int, c: float, d: float, v: float = 1000.0) -> dict[str, Any]:
    return {"t": (T0 + dt.timedelta(minutes=k)).isoformat(), "o": c, "h": c + 1, "l": c - 1, "c": c, "v": v,
            "delta": d, "forming": False}  # fmt: skip


def test_1_minute_exit_with_order_flow_pressure() -> None:
    """Owner 2026-12-18 12:27 / 12:49: a dip with absorption and supportive bids stands; a moderate strike waits for
    the next 1-minute close (a retracement is withdrawn); heavy selling beyond the entry exits at once."""
    sig = {"id": "s", "family": "I_FAST_BREAKOUT_BUY", "direction": "BUY", "level": 100.0, "entry": 106.0,
           "invalidation": 97.0, "target": 140.0, "rr": 3.8, "band": [98.0, 102.0], "state": "BUY_CONFIRMED",
           "t": T0.isoformat(), "history": []}  # fmt: skip
    quiet = [_m1(k, 106 + (k % 2), 100) for k in range(5, 20)]
    absorbing = [[98.5, 900, 50, 0], [99.0, 600, 50, 0], [99.5, 100, 100, 0], [100.0, 100, 100, 0]]
    dip = {**_m1(20, 99.5, -500, 2000), "cells": absorbing}  # 25 % selling, but sells absorbed at the low
    # 1) moderate pressure: a strike; the next close back above the level withdraws it (a retracement)
    sb = SrBattle()
    sb.signals = {"s": {**sig, "history": []}}
    sb._lifecycle([], [*quiet, dip, _m1(21, 101.0, 300)])
    s = sb.signals["s"]
    assert s["state"] == "BUY_CONFIRMED"
    assert s["withdrawn_1m"] == [dip["t"]]
    # 2) the same dip with bids stacked in the book: pressure ≤ 0.2 — an absorbed dip, not even a strike
    sb2 = SrBattle()
    sb2.signals = {"s": {**sig, "history": []}}
    sb2.min_samples = {"09:35": {"first": {"I5": 0.6}, "last": {"I5": 0.6}}}
    sb2._lifecycle([], [*quiet, dip])
    assert sb2.signals["s"]["absorbed_1m"] == [dip["t"]]
    assert sb2.signals["s"]["warning_1m"] is None
    # 3) heavy selling: stacked sell imbalances, 40 % selling, below the entry — exit on that close
    heavy = {**_m1(20, 99.5, -800, 2000), "cells": [[99.0, 600, 50, 0], [99.5, 600, 50, 0], [100.0, 600, 50, 0]]}
    five = [_k(i, 106, 107, 105, 106, 0, 3000) for i in range(1, 5)]
    sb3 = SrBattle()
    sb3.signals = {"s": {**sig, "history": []}}
    sb3._lifecycle(five, [*quiet, heavy])
    s3 = sb3.signals["s"]
    assert (s3["result"], s3["exit"]["price"], s3["exit"]["t"]) == ("EXIT_PRESSURE", 99.5, heavy["t"])


def test_range5_series_matches_range5_on_every_prefix() -> None:
    """The replay speed-up keeps the same ATR values as before."""
    from engine.ind.sr_battle import range5, range5_series

    b5 = [_k(i, 100 + i % 7, 104 + i % 5, 96 - i % 3, 100 + i % 4, 0, 1000) for i in range(40)]
    assert range5_series(b5) == [range5(b5[: i + 1]) for i in range(len(b5))]


def test_entry_pressure_gate_and_pressure_warning() -> None:
    """Owner 2026-12-18 13:04: entries need 1-minute pressure in their favour; two minutes of building pressure while
    in profit raise a 'consider taking profit' warning."""
    sb = SrBattle()
    quiet = [_m1(k, 100 + (k % 2), 100) for k in range(0, 20)]
    selling = {**_m1(20, 100.5, -700, 2000), "cells": [[100.0, 600, 50, 0], [100.5, 600, 50, 0], [101.0, 600, 50, 0]]}
    buying = {**_m1(20, 101.5, 700, 2000), "cells": [[101.0, 50, 600, 0], [101.5, 50, 600, 0]]}
    g_bad = sb._entry_pressure_gate("BUY", None, [*quiet, selling], selling["t"])
    g_ok = sb._entry_pressure_gate("BUY", None, [*quiet, buying], buying["t"])
    assert (g_bad["n"], g_bad["pass"], g_ok["pass"]) == (18, False, True)
    # the warning: in profit (entry 95), two minutes of heavy selling pressure
    sig = {"id": "w", "family": "I_FAST_BREAKOUT_BUY", "direction": "BUY", "level": 90.0, "entry": 95.0,
           "invalidation": 88.0, "target": 140.0, "rr": 6.0, "state": "BUY_CONFIRMED", "t": T0.isoformat(),
           "history": []}  # fmt: skip
    two = [*quiet, selling, {**selling, "t": _m1(21, 0, 0)["t"], "c": 100.2, "l": 99.2, "h": 101.2}]
    sb.signals = {"w": sig}
    sb._lifecycle([], two)
    w = sb.signals["w"]["warning_pressure"]
    assert w is not None
    assert "consider taking profit" in w["why"]
    assert sb.signals["w"]["state"] == "BUY_CONFIRMED"  # a warning, not an exit (still above the entry)


def _base_above(n: int = 12) -> list[dict[str, Any]]:
    return [_k(i, 105, 107, 103, 105 + (i % 2), (-1) ** i * 300, 1000) for i in range(n)]


def test_trapped_sellers_and_absorbed_selling_give_a_buy() -> None:
    """Owner 2026-12-19: a candle that pierces the level and is rejected with delta against the push (trapped
    sellers) — or with it, absorbed — on RVol ≥ 1.1, then a close above the band with flow: BUY (family K)."""
    lv = {"id": "S100", "price": 100.0, "low": 98.0, "high": 102.0, "state": "ACTIVE"}
    tgt = [lv, {"id": "R130", "price": 130.0, "low": 129.0, "high": 131.0}]
    for d, pattern in ((600, "TRAPPED SELLERS"), (-600, "SELLING ABSORBED")):
        base = _base_above()
        trap = _k(12, 103, 104, 95, 101, d, 1500)  # pierced to 95, closed back, 67 % lower wick
        conf = _k(13, 101, 104.5, 100.8, 104, 300, 1000)  # closes above the band, +30 % delta
        sb = SrBattle()
        sb.vol_slots = {str(x["t"])[11:16]: 1000.0 for x in [*base, trap, conf]}
        wait = sb._trapped("S100", lv, [*base, trap], {}, tgt, [], {"score": 100.0}, True)
        assert wait is not None
        assert "WAITING" in wait["status"] or wait["status"].startswith("NO TRADE")
        out = sb._trapped("S100", lv, [*base, trap, conf], {}, tgt, [], {"score": 100.0}, True)
        assert out is not None
        assert out["status"] == "BUY CONFIRMED"
        s = sb.signals[out["signal_id"]]
        assert (s["family"], s["pattern"], s["entry"]) == ("K_TRAPPED_SELLERS_BUY", pattern, 104.0)
        assert s["invalidation"] < 95.0
    # the same shape on thin volume (RVol < 1.1) is refused
    sb = SrBattle()
    sb.vol_slots = {str(x["t"])[11:16]: 5000.0 for x in [*base, trap, conf]}
    out = sb._trapped("S100", lv, [*base, trap, conf], {}, tgt, [], {"score": 100.0}, True)
    assert out is None  # not shown as a pattern at all
    assert not sb.signals
    # a candle wholly below the band (never came into it) is not a trap at the level
    sb = SrBattle()
    sb.vol_slots = {str(x["t"])[11:16]: 1000.0 for x in [*base, trap, conf]}
    away = _k(12, 96, 97, 90, 95.5, 600, 1500)
    assert sb._trapped("S100", lv, [*base, away], {}, tgt, [], {"score": 100.0}, True) is None


def test_a_flagged_confirmed_breakdown_that_reverses_is_a_reversal() -> None:
    """Owner 2026-12-19: a confirmed breakdown flagged as a trap, then a close back above the band — family G."""
    lv = {"id": "S100", "price": 100.0, "low": 98.0, "high": 102.0, "state": "ACTIVE"}
    tgt = [lv, {"id": "R135", "price": 135.0, "low": 134.0, "high": 136.0}]
    closed = [*_base_above(), _k(12, 103, 103.5, 95.5, 96, -400, 1000), _k(13, 96, 96.5, 94.8, 95, 200, 1000),
              _k(14, 96, 106.5, 95.8, 106, 1200, 4000)]  # fmt: skip
    ev = [{"t": closed[13]["t"], "kind": "BREAKDOWN_CONFIRMED", "attempt_t": closed[12]["t"], "clean": False,
           "trap_signs": ["low relative volume"]}]  # fmt: skip
    sb = SrBattle()
    sb.vol_slots = {str(x["t"])[11:16]: 1000.0 for x in closed}
    out = sb._reversal("S100", lv, ev, closed, {}, tgt, [], {"score": 100.0}, True)
    assert out is not None
    assert out["status"] == "BUY CONFIRMED"
    assert sb.signals[out["signal_id"]]["family"] == "G_FAILED_BREAKDOWN_BUY"


def test_auction_marks() -> None:
    """Excess = a single-print tail at the extreme; poor = several bars flat at it; refs for failed auctions."""
    from engine.ind.auction_marks import auction_refs, extremes

    mins = [_m1(k, 100 + (k % 3), 0) for k in range(40)]
    mins[10] = {**mins[10], "l": 90.0}  # one bar alone down at 90: an excess low (tail 9.0)
    ex = extremes(mins, 20.0)
    assert ex["excess_low"]
    assert ex["tail_low"] == 9.0
    assert ex["poor_high"]  # many bars share the high, no tail
    refs = auction_refs(mins, 110.0, 95.0, 20.0)
    assert [r["id"] for r in refs] == ["AUC_PDH", "AUC_PDL", "AUC_ORH", "AUC_ORL"]


def test_option_levels_map_is_stable_and_drawn_on_futures() -> None:
    """Owner 2026-12-19: put / call walls and the gamma flip, at strike + basis, changing only on a clear OI shift."""
    import datetime as _dt

    from engine.ind.touch_analysis import IST
    from engine.opt.option_levels import OptionLevels

    def rows(pe500: float) -> list[dict[str, Any]]:
        out = []
        for k, ce, pe in ((25000, 0.5e6, 15.0e6), (25500, 2.7e6, pe500), (25600, 5.7e6, 6.86e6), (25650, 3.7e6, 3.1e6),
                          (25700, 9.3e6, 5.5e6), (25800, 13.1e6, 3.7e6), (26000, 14.8e6, 2.7e6)):  # fmt: skip
            out += [{"expiry": "2026-12-22", "strike": k, "type": "CE", "oi": ce, "gamma": 0.0008},
                    {"expiry": "2026-12-22", "strike": k, "type": "PE", "oi": pe, "gamma": 0.0008}]  # fmt: skip
        return out

    t0 = _dt.datetime(2026, 12, 18, 9, 17, tzinfo=IST)
    ol = OptionLevels()
    ol.update(t0, {"rows": rows(8.7e6), "spot": 25652.0}, 25648.0)
    z = {x["slot"]: x for x in ol.zones(25648.0)}
    # owner 2026-12-19 21:25: ranked by OI and closeness — far 25000 (the most put OI) is not a wall; 25600 is PW1
    assert (z["PW1"]["strike"], z["PW2"]["strike"], z["CW1"]["strike"], z["CW2"]["strike"]) == (25600, 25500, 25700,
                                                                                             25800)  # fmt: skip
    assert z["PW1"]["price"] == 25596.0  # 25600 strike − 4 pts basis: 18 Dec's low area
    assert z["PW1"]["role"] == "SUPPORT"
    assert z["CW1"]["role"] == "RESISTANCE"
    # 25500 puts overtake 25600 only after the hold and by ≥ 20 % on the distance-weighted score
    ol.update(t0 + _dt.timedelta(minutes=5), {"rows": rows(14.0e6), "spot": 25652.0}, 25648.0)
    assert ol.slots["PW1"]["strike"] == 25600  # inside the 15-minute hold
    ol.update(t0 + _dt.timedelta(minutes=20), {"rows": rows(14.0e6), "spot": 25652.0}, 25648.0)
    assert ol.slots["PW1"]["strike"] == 25500
    assert ol.slots["PW2"]["strike"] == 25600  # the two put walls swap ranks
    assert ol.changes[-1]["slot"] == "PW1"


def test_fixed_option_map_does_not_follow_the_price() -> None:
    """Owner 2026-12-19 22:37: walls ranked from the session's anchor within the expected range; a move of the price
    inside the band changes nothing; leaving the band re-anchors."""
    import datetime as _dt

    from engine.ind.touch_analysis import IST
    from engine.opt.option_levels import OptionLevels

    def rows() -> list[dict[str, Any]]:
        out = []
        for k, ce, pe in ((25000, 0.5e6, 15.0e6), (25500, 2.7e6, 8.7e6), (25600, 5.7e6, 6.86e6), (25650, 3.7e6, 3.1e6),
                          (25700, 9.3e6, 5.5e6), (25800, 13.1e6, 3.7e6), (25900, 8.0e6, 1.0e6),
                          (26000, 14.8e6, 2.7e6)):  # fmt: skip
            out += [{"expiry": "2026-12-22", "strike": k, "type": "CE", "oi": ce, "gamma": 0.0008},
                    {"expiry": "2026-12-22", "strike": k, "type": "PE", "oi": pe, "gamma": 0.0008}]  # fmt: skip
        return out

    t0 = _dt.datetime(2026, 12, 18, 9, 17, tzinfo=IST)
    ol = OptionLevels()
    ol.band_pts = 250.0
    ol.update(t0, {"rows": rows(), "spot": 25652.0}, 25660.0)
    walls = {k: v["strike"] for k, v in ol.slots.items() if k != "FLIP"}
    assert walls == {"PW1": 25600, "PW2": 25500, "CW1": 25700, "CW2": 25800}
    for m, px in ((30, 25760.0), (60, 25850.0)):  # the price runs up 200 pts: walls stay; 25700 becomes support
        ol.update(t0 + _dt.timedelta(minutes=m), {"rows": rows(), "spot": px}, px + 8)
        assert {k: v["strike"] for k, v in ol.slots.items() if k != "FLIP"} == walls
    z = {x["slot"]: x for x in ol.zones(25858.0)}
    assert z["CW1"]["role"] == "SUPPORT"
    ol.update(t0 + _dt.timedelta(minutes=90), {"rows": rows(), "spot": 25910.0}, 25918.0)  # beyond the band
    assert ol.anchor == 25910.0
    assert ol.changes[-1]["slot"] == "ANCHOR" or any(c["slot"] == "ANCHOR" for c in ol.changes)


def test_option_map_near_the_open_strike_goes_to_its_bigger_side_and_ids_follow_strikes() -> None:
    """Owner 2026-12-20 00:44: a strike within one step of the anchor goes to the side with the bigger score and is
    never two walls; zone ids are per strike (a rank swap is the same level); a flip on a wall is folded into it."""
    import datetime as _dt

    from engine.ind.touch_analysis import IST
    from engine.opt.option_levels import OptionLevels

    def rows(pe700: float = 5.5e6) -> list[dict[str, Any]]:
        out = []
        # 18 Dec at the open (anchor 25595): 25600 has 6.86 M puts vs 5.7 M calls -> a put wall, not a call wall
        for k, ce, pe in ((25500, 2.7e6, 8.7e6), (25550, 0.7e6, 5.3e6), (25600, 5.7e6, 6.86e6),
                          (25650, 3.7e6, 3.1e6), (25700, 9.3e6, pe700), (25800, 13.1e6, 3.7e6)):  # fmt: skip
            g = 0.0008
            out += [{"expiry": "2026-12-22", "strike": k, "type": "CE", "oi": ce, "gamma": g},
                    {"expiry": "2026-12-22", "strike": k, "type": "PE", "oi": pe, "gamma": g}]  # fmt: skip
        return out

    t0 = _dt.datetime(2026, 12, 18, 9, 17, tzinfo=IST)
    ol = OptionLevels()
    ol.band_pts = 250.0
    ol.update(t0, {"rows": rows(), "spot": 25595.0}, 25635.0)
    walls = {k: v["strike"] for k, v in ol.slots.items() if k != "FLIP"}
    assert walls["PW1"] == 25600
    assert 25600 not in (walls.get("CW1"), walls.get("CW2"))
    strikes = [v for k, v in walls.items()]
    assert len(strikes) == len(set(strikes))  # no strike holds two walls
    z = ol.zones(25635.0)
    assert all(x["id"] == f"OW_{x['strike']:g}" for x in z if x["slot"] != "FLIP")
    ids = [x["id"] for x in z]
    assert len(ids) == len(set(ids))
    # a gamma flip on a wall is part of that wall, not a separate level
    ol.slots["FLIP"] = {"strike": 25605.0, "oi": 0.0, "since": t0}
    z2 = ol.zones(25635.0)
    assert not any(x["slot"] == "FLIP" for x in z2)
    assert any("gamma flip" in s for x in z2 for s in x["sources"])


def test_rejection_check_uses_the_breakout_limits_and_target_falls_back() -> None:
    """Owner 2026-12-20 23:48: a held rejection needs a wick into the band ≥ 40 %, defending delta z ≥ 0.5 and RVol ≥
    1.1 (not loosened); with no opposing level the target is the projected p80 extreme, else 2 ATR5."""
    base = _base_above()
    for i, b in enumerate(base):
        b["start"] = i * 5
    touch = {**_k(12, 104, 105, 97, 103.5, 900, 1600), "start": 60}  # 86 % lower wick, buying, volume 1.6x
    conf = {**_k(13, 103.5, 106, 103, 105.5, 400, 1200), "start": 65}
    sb = SrBattle()
    sb.vol_slots = {str(x["t"])[11:16]: 1000.0 for x in [*base, touch, conf]}
    closed = [*base, touch, conf]
    ok = sb._rejection_check(closed, {"start": 60}, 1, 98.0, 102.0)
    assert ok["held"]
    assert ok["conf_start"] == 65
    assert ok["candles_after_touch"] == 1
    # waiting while the next candle has not closed
    assert sb._rejection_check([*base, touch], {"start": 60}, 1, 98.0, 102.0)["waiting"]
    # a quiet candle after the touch, then the strong one: confirmed on the second (the window keeps looking)
    quiet = {**_k(13, 103.5, 104, 102.5, 103.0, 20, 600), "start": 65}
    strong = {**_k(14, 103.0, 107, 102.8, 106.5, 500, 1300), "start": 70}
    sb.vol_slots[str(strong["t"])[11:16]] = 1000.0
    two = sb._rejection_check([*base, touch, quiet, strong], {"start": 60}, 1, 98.0, 102.0)
    assert two["held"]
    assert two["candles_after_touch"] == 2
    # thin and flat for the whole window: refused on flow and volume
    weak = {**touch, "v": 700, "delta": 50.0}
    w = [*base, weak, *[{**_k(13 + j, 103, 103.5, 102.5, 103.2, 5, 500), "start": 65 + 5 * j} for j in range(3)]]
    for b2 in w:
        sb.vol_slots.setdefault(str(b2["t"])[11:16], 1000.0)
    r = sb._rejection_check(
        [*w, {**_k(16, 103, 103.5, 102.5, 103, 0, 500), "start": 80}], {"start": 60}, 1, 98.0, 102.0
    )
    assert not r["held"]
    assert any("relative volume" in x for x in r["signs"])
    nowick = {**touch, "o": 99.0, "l": 98.5, "c": 104.5}
    assert any("wick" in x for x in sb._rejection_check([*base, nowick, conf], {"start": 60}, 1, 98.0, 102.0)["signs"])
    # targets: a level first; none -> the expected range's p80 projection; none ahead -> 2 ATR5
    assert sb._target_for(105.5, True, [120.0], 4.0) == 120.0
    sb.expected = {"proj_high_p80": 118.0, "proj_low_p80": 90.0}
    assert sb._target_for(105.5, True, [], 4.0) == 118.0
    assert sb._target_for(117.0, True, [], 4.0) == 125.0  # the projection is too close: 2 ATR5


def test_held_retest_flow_adds_up_every_candle_from_the_retest() -> None:
    """Owner 2026-12-21 00:36: the held-retest check sums delta over the retest … candidate run (z = Σ/(σ·√n)), so a
    selling candle in between is not skipped."""
    base = _base_above(24)
    retest = _k(24, 104, 105, 102.5, 104.5, 300, 1200)
    sell = _k(25, 104.5, 105, 103, 103.5, -900, 1200)  # heavy selling in between
    cand = _k(26, 103.5, 107, 103.4, 106.8, 400, 1200)
    closed = [*base, retest, sell, cand]
    pair = SrBattle._trap_check(closed, 24, 26, True, 98.0, 102.0)
    run = SrBattle._trap_check(closed, 24, 26, True, 98.0, 102.0, run=True)
    assert pair["delta_z"] > 0  # the pair alone looks like buying
    assert run["delta_z"] < pair["delta_z"]  # the whole run shows the selling in between
    assert any("aggressive flow" in x for x in run["trap_signs"])


def test_early_one_minute_entry_after_a_sound_breakout_candle() -> None:
    """Owner 2026-12-21 00:59 (families M / N): the breakout candle judged alone arms an entry on the next five
    1-minute bars — a retracement into band … body-middle that closes back up (better price), or a directional
    close beyond the breakout high (no chase); a weak breakout candle never arms it."""
    lv = {"id": "R109", "price": 109.0, "low": 108.0, "high": 110.0, "state": "ACTIVE"}
    tgt = [lv, {"id": "R125", "price": 125.0, "low": 124.0, "high": 126.0}]
    base = [_k(i, 105, 107, 103, 105 + (i % 2), (-1) ** i * 300, 1000) for i in range(24)]
    brk = _k(24, 109, 113.5, 108.5, 113, 600, 1500)  # 0.75 ATR beyond, +40 % delta, RVol 1.5, 10 % wick back
    closed = [*base, brk]
    ev = [{"kind": "BREAKOUT_ATTEMPT", "t": brk["t"]}]

    def m1(k: int, o: float, h: float, lo: float, c: float, d: float) -> dict[str, Any]:  # noqa: PLR0917
        t = (T0 + dt.timedelta(minutes=5 * 25 + k)).isoformat()
        return {"t": t, "o": o, "h": h, "l": lo, "c": c, "v": 300.0, "delta": d, "forming": False}

    sb = SrBattle()
    sb.vol_slots = {str(x["t"])[11:16]: 1000.0 for x in closed}
    args = (ev, closed, {}, tgt, [], {"score": 100.0}, True)
    armed = sb._early("R109", lv, *args, [])
    assert armed is not None
    assert armed["status"].startswith("EARLY ENTRY ARMED")
    # minute 1 runs on, minute 2 dips to 110.5 (inside band … body middle 111) and closes back up with buying
    bars = [m1(0, 113, 113.8, 112.6, 113.4, 40), m1(1, 113.4, 113.5, 110.5, 112.8, 30)]
    out = sb._early("R109", lv, *args, bars)
    assert out is not None
    assert out["status"] == "BUY CONFIRMED"
    s = sb.signals[out["signal_id"]]
    assert (s["family"], s["trigger"], s["entry"]) == ("M_EARLY_BREAKOUT_BUY", "RETRACEMENT", 112.8)
    assert s["entry"] < brk["c"]  # a better price than the breakout close
    # the learning engine's record of the setup: its numbers, entry / stop / target and that every gate passed
    cand = next(c for c in sb.cands.values() if c["family"] == "M_EARLY_BREAKOUT_BUY")
    assert cand["passed"]
    assert cand["untuned"] == []
    assert cand["entry"] == 112.8
    assert {"disp", "rr", "atr", "stop_buf"} <= set(cand["m"])
    assert s["invalidation"] < 110.5
    # one entry per break: the fast / pullback entries stand aside
    assert sb._fast_for("R109", brk["t"])
    # a weak breakout candle (thin, flat delta) never arms
    sb2 = SrBattle()
    sb2.vol_slots = sb.vol_slots
    weak = _k(24, 109, 111, 108.5, 110.8, 20, 600)
    out2 = sb2._early("R109", lv, [{"kind": "BREAKOUT_ATTEMPT", "t": weak["t"]}], [*base, weak], {}, tgt, [],
                      {"score": 100.0}, True, bars)  # fmt: skip
    assert out2 is not None
    assert out2["status"].startswith("NO EARLY ENTRY")


def test_contested_break_resolved_later_is_a_buy() -> None:
    """Owner 2026-12-21 02:23 (families O / P): a refused attempt (selling right after) opens a contest; buyers keep
    building; a later candle resolves it on volume ≥ 1.1× with flow — a BUY at that close (18 Dec 10:05 → 10:40)."""
    lv = {"id": "R109", "price": 109.0, "low": 108.0, "high": 110.0, "state": "ACTIVE"}
    tgt = [lv, {"id": "R130", "price": 130.0, "low": 129.0, "high": 131.0}]
    base = [_k(i, 105, 107, 103, 105 + (i % 2), (-1) ** i * 300, 1000) for i in range(24)]
    att = _k(24, 108, 111, 107.5, 110.8, 400, 500)  # thin attempt
    fail = _k(25, 110.8, 111, 107.5, 108.2, -600, 900)  # selling right after: back below the level
    build = [_k(26, 108.2, 109.5, 107.6, 109.2, 300, 900), _k(27, 109.2, 109.8, 108.0, 109.5, 350, 900),
             _k(28, 109.5, 109.9, 108.4, 109.7, 400, 900)]  # higher lows, buyers building  # fmt: skip
    res = _k(29, 109.7, 112.6, 109.5, 112.4, 600, 1500)  # resolves: +40 % delta, RVol 1.5
    ev = [{"kind": "BREAKOUT_ATTEMPT", "t": att["t"]},
          {"kind": "FAILED_BREAKOUT", "t": fail["t"], "attempt_t": att["t"]},
          {"kind": "BREAKOUT_ATTEMPT", "t": res["t"]}]  # fmt: skip
    sb = SrBattle()
    closed = [*base, att, fail, *build, res]
    sb.vol_slots = {str(x["t"])[11:16]: 1000.0 for x in closed}
    out = sb._rebreak("R109", lv, ev, closed, {}, tgt, [], {"score": 100.0}, True, [])
    assert out is not None
    assert out["status"] == "BUY CONFIRMED"
    s = sb.signals[out["signal_id"]]
    assert (s["family"], s["entry"]) == ("O_REBREAK_BUY", 112.4)
    assert s["invalidation"] < 107.6
    # the same resolution on thin volume (RVol < 1.1) is not taken
    sb2 = SrBattle()
    sb2.vol_slots = {**sb.vol_slots, str(res["t"])[11:16]: 2000.0}
    out2 = sb2._rebreak("R109", lv, ev, closed, {}, tgt, [], {"score": 100.0}, True, [])
    assert out2 is not None
    assert "NOT RESOLVED" in out2["status"]
    assert any("relative volume" in w for w in out2["why"])


def test_contest_displacement_tiers_follow_the_evidence() -> None:
    """Owner 2026-12-21 02:57: the resolving candle needs 0.15 ATR5 beyond the band with STRONG contest evidence
    (flow, RVol ≥ 1.5, rising lows, order book or options agreeing), 0.20 with MODERATE, 0.30 with WEAK."""
    lv = {"id": "R109", "price": 109.0, "low": 108.0, "high": 110.0, "state": "ACTIVE"}
    tgt = [lv, {"id": "R130", "price": 130.0, "low": 129.0, "high": 131.0}]
    base = [_k(i, 105, 107, 103, 105 + (i % 2), (-1) ** i * 300, 1000) for i in range(24)]
    att = _k(24, 108, 111, 107.5, 110.4, 400, 500)
    fail = _k(25, 110.4, 111, 107.5, 108.2, -600, 900)
    build = [_k(26, 108.2, 109.5, 107.6, 109.2, 300, 900), _k(27, 109.2, 109.8, 108.0, 109.5, 350, 900),
             _k(28, 109.5, 109.9, 108.4, 109.7, 400, 900)]  # fmt: skip
    res = _k(29, 109.7, 110.75, 109.5, 110.55, 600, 1500)  # only ~0.17 ATR5 beyond the band
    ev = [{"kind": "BREAKOUT_ATTEMPT", "t": att["t"]},
          {"kind": "FAILED_BREAKOUT", "t": fail["t"], "attempt_t": att["t"]},
          {"kind": "BREAKOUT_ATTEMPT", "t": res["t"]}]  # fmt: skip
    closed = [*base, att, fail, *build, res]
    slots = {str(x["t"])[11:16]: 1000.0 for x in closed}
    sb = SrBattle()
    sb.vol_slots = slots
    out = sb._rebreak("R109", lv, ev, closed, {}, tgt, [], {"score": 100.0}, True, [])
    assert out is not None
    assert "NOT RESOLVED" in out["status"]  # moderate evidence: 0.20 needed
    assert any("min 0.2 for moderate" in w for w in out["why"])
    sb2 = SrBattle()
    sb2.vol_slots = slots
    sb2.buildup["R109"] = {"direction": "BUY", "families": {"liquidity": {"score": 0.5}}}  # the book agrees
    out2 = sb2._rebreak("R109", lv, ev, closed, {}, tgt, [], {"score": 100.0}, True, [])
    assert out2 is not None
    assert out2["status"] == "BUY CONFIRMED"  # strong evidence: 0.15 is enough


def test_breakout_displacement_tiers() -> None:
    """Owner 2026-12-21 03:19 (live): a break ~0.24 ATR5 beyond the band passes with STRONG flow (z ≥ 2× the bar,
    RVol ≥ 1.5, top-quarter close, no CVD divergence: min 0.20) and is refused with normal evidence (min 0.30)."""
    base = [_k(i, 105, 107, 103, 105 + (i % 2), (-1) ** i * 300, 1000) for i in range(24)]
    a = _k(24, 109.5, 111.0, 109.4, 110.9, 900, 1600)
    cf = _k(25, 110.75, 111.0, 110.7, 110.95, 800, 1600)
    closed = [*base, a, cf]
    strong = SrBattle._trap_check(closed, 24, 25, True, 108.0, 110.0, {str(x["t"])[11:16]: 1000.0 for x in closed})
    assert strong["tier"] == "STRONG"
    assert strong["disp_min"] == 0.2
    assert not any("displacement" in x for x in strong["trap_signs"])
    normal = SrBattle._trap_check(closed, 24, 25, True, 108.0, 110.0, {str(x["t"])[11:16]: 1400.0 for x in closed})
    assert normal["tier"] == "NORMAL"
    assert any("weak displacement" in x for x in normal["trap_signs"])
    very = SrBattle._trap_check(closed, 24, 25, True, 108.0, 110.0, {str(x["t"])[11:16]: 1000.0 for x in closed},
                                confirm=True)  # fmt: skip
    assert very["disp_min"] == 0.15


def test_stop_goes_beyond_the_previous_candle_with_the_wider_buffer() -> None:
    """Owner 2026-12-21 03:19: stop beyond the setup's extreme and the previous candle's low, buffer 0.2 ATR5."""
    assert SrBattle._stop(100.0, True, [{"l": 99.0, "h": 103.0}], 5.0) == 98.0
    assert SrBattle._stop(100.0, True, [{"l": 101.0, "h": 103.0}], 5.0) == 99.0
    assert SrBattle._stop(110.0, False, [{"l": 105.0, "h": 111.5}], 5.0) == 112.5
