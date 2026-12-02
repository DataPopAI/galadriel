"""Orderbook Desk acceptance tests (Orderbook §16) and the stored-grid detectors (§6.3–§6.8).

Numbers are the spec's own worked values (bucketing, CVD 10/4/6, cancel 1000→700, iceberg five
refills, the §6.5.3b signed-delta table). Replays of recorded sessions are in tests/replay.
"""

from __future__ import annotations

import ast
import datetime as dt
import math
from collections.abc import Sequence
from pathlib import Path

import pytest

from engine.exe.swing import ZigZag
from engine.ob.book import Book, bucket_ask, bucket_bid, ofi_event
from engine.ob.bubbles import ClusterBook, bubble_radius, select_bubbles
from engine.ob.desk import OrderbookDesk, ProfileInput, SnapshotNaNError, assert_no_nan
from engine.ob.flow import Classifier, CvdState, Print, Quality, RawPrint, Side, TradeDeriver, cq_joint
from engine.ob.footprint import Bar, Cell, FootprintEngine, FootprintParams, diagonal_imbalances, rollup, stacked_runs
from engine.ob.levels import (
    Development,
    MagnetCandidate,
    MagnetSelector,
    TrapBook,
    magnet_score,
    magnet_weights,
    trapped_trader,
)
from engine.ob.pctile import Dist, PctileSource
from engine.ob.rows import (
    BigTagger,
    IcebergTracker,
    LevelDiff,
    RowFlow,
    cancelled_estimate,
    iceberg_score,
    slice_detect,
    sweep_detect,
)
from engine.ob.terminal import Terminal
from engine.opt.atr import WilderAtr
from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate
from shared.config import startup

ROOT = Path(__file__).resolve().parents[2]
S = 1_000_000_000
MIN = 60 * S


def _ticks(price: float, tick: float = 0.05) -> int:
    return round(price / tick)


# -- §16 test 1: bucketing -------------------------------------------------------------------------------


def test_1_bucketing_floor_bids_ceil_asks() -> None:
    bt = _ticks(5.0)
    assert bucket_bid(_ticks(25451.00), bt) == _ticks(25450)
    assert bucket_bid(_ticks(25454.95), bt) == _ticks(25450)
    assert bucket_bid(_ticks(25455.00), bt) == _ticks(25455)
    assert bucket_ask(_ticks(25450.05), bt) == _ticks(25455)
    assert bucket_ask(_ticks(25455.00), bt) == _ticks(25455)
    assert bucket_ask(_ticks(25455.05), bt) == _ticks(25460)


def _book(
    bids: list[tuple[float, int, int]], asks: list[tuple[float, int, int]], tick: float = 0.1, ts: int = 1
) -> Book:
    b = Book("NSE:NIFTY26DECFUT", tick)
    lv = [LevelUpdate("BID", i, round(p * 100), q, n) for i, (p, q, n) in enumerate(bids)]
    lv += [LevelUpdate("ASK", i, round(p * 100), q, n) for i, (p, q, n) in enumerate(asks)]
    b.apply(DepthUpdate(b.ticker, True, 100, 0, None, None, tuple(lv)), ts)
    return b


# The recorded 2026-12-02 snapshot's top levels (prices in paise in the feed): asks 26070.0/26072.0/26074.0.
REAL_ASKS = [(26070.0, 65, 1), (26072.0, 1560, 2), (26074.0, 3705, 9)]
REAL_BIDS = [(26066.0, 65, 1), (26065.2, 65, 1)]


def test_1_no_row_holds_both_sides_and_2_conservation() -> None:
    b = _book(REAL_BIDS, REAL_ASKS)
    rows = b.rows(5.0)
    assert {r.bucket for r in rows if r.side == "BID"}.isdisjoint({r.bucket for r in rows if r.side == "ASK"})
    assert sum(r.sum_qty for r in rows) == sum(q for _, q, _ in REAL_BIDS + REAL_ASKS)
    assert [(r.bucket, r.side, r.sum_qty) for r in rows] == [
        (260650, "BID", 130),
        (260700, "ASK", 65),
        (260750, "ASK", 5265),
    ]
    assert not b.crossed()
    assert b.depth_coverage() == (26065.2, 26074.0)


def test_positional_diff_and_sequence_gap() -> None:
    b = _book(REAL_BIDS, REAL_ASKS)
    # a diff that changes only slot 0's quantity on the ask side
    b.apply(DepthUpdate(b.ticker, False, 101, 0, None, None, (LevelUpdate("ASK", 0, None, 130, None),)), 2)
    assert b.asks[0].price == 260700
    assert b.asks[0].qty == 130
    assert not b.resync_pending
    flag = b.apply(DepthUpdate(b.ticker, False, 103, 0, None, None, ()), 3)
    assert flag == "SEQUENCE_GAP"
    assert b.resync_pending
    b.apply(DepthUpdate(b.ticker, True, 200, 0, None, None, (LevelUpdate("BID", 0, 2606600, 65, 1),)), 4)
    assert not b.resync_pending


def test_crossed_book_and_imbalance_microprice() -> None:
    b = _book([(26070.0, 100, 1)], [(26070.0, 50, 1)])
    assert b.crossed()
    b = _book([(100.0, 300, 1), (99.9, 100, 1)], [(100.1, 100, 1), (100.2, 100, 1)])
    assert b.imbalance(1) == pytest.approx(0.5)
    assert b.imbalance(5) == pytest.approx(0.333333333)
    assert b.microprice() == pytest.approx((100.0 * 100 + 100.1 * 300) / 400)


def test_ofi_event_cont_kukanov_stoikov() -> None:
    # bid price up: +bidQ_n; ask unchanged with qty falling: +askQ_(n-1) − askQ_n
    assert ofi_event((1000, 50, 1001, 40), (1001, 30, 1002, 70)) == 30 + 40
    assert ofi_event((1000, 50, 1001, 40), (1000, 20, 1001, 40)) == 20 - 50
    b = _book([(100.0, 50, 1)], [(100.1, 40, 1)])
    b.apply(DepthUpdate(b.ticker, False, 101, 0, None, None, (LevelUpdate("BID", 0, None, 80, None),)), 5 * S)
    assert b.ofi_window(5 * S, 10, 1) is None  # depth 1 needs all three levels populated for the OFI record
    assert b.ofi_window(5 * S, None, 1) is None  # OFI_WINDOW_SEC is a SPEC_GAP: null


# -- §16 test 3: classification ---------------------------------------------------------------------------


def test_3_classification_quote_rule_tick_rule_and_stale() -> None:
    c = Classifier()
    bid, ask = _ticks(100.0, 0.1), _ticks(100.2, 0.1)
    p = c.classify(RawPrint(1, 1, ask, 65), bid, ask, 10, 500)
    assert (p.side, p.quality) == (Side.BUY, Quality.HIGH)
    p = c.classify(RawPrint(2, 2, bid, 65), bid, ask, 10, 500)
    assert (p.side, p.quality) == (Side.SELL, Quality.HIGH)
    p = c.classify(RawPrint(3, 3, bid + 1, 65), bid, ask, 10, 500)  # inside: up-tick
    assert (p.side, p.quality) == (Side.BUY, Quality.MEDIUM)
    p = c.classify(RawPrint(4, 4, ask + 5, 65), bid, ask, 900, 500)  # stale quote: tick rule alone
    assert (p.side, p.quality) == (Side.BUY, Quality.LOW)
    p = c.classify(RawPrint(5, 5, ask, 65), None, None, None, 500)
    assert p.side is None
    fresh = Classifier()
    p = fresh.classify(RawPrint(6, 6, bid + 1, 65), bid, ask, 10, 500)  # first print inside the spread
    assert p.side is None


def test_trade_size_derived_from_cumulative_volume() -> None:
    d = TradeDeriver(0.1)
    msg = {"ltp": 26070.0, "vol_traded_today": 5_000_000}
    assert d.on_quote(msg, 1, 1) is None  # baseline
    assert d.on_quote({**msg, "vol_traded_today": 5_000_130}, 2, 2) == RawPrint(2, 2, 260700, 130)
    assert d.on_quote({**msg, "vol_traded_today": 5_000_130}, 3, 3) is None  # quote-only push


# -- §16 test 4: CVD ---------------------------------------------------------------------------------------


def _pr(ts: int, side: Side | None, q: int, quality: Quality | None = Quality.HIGH, price: int = 1000) -> Print:
    return Print(ts, ts, price, q, side, quality if side else None)


def test_4_cvd_session_and_rolling() -> None:
    c = CvdState(300, 60, 0.10)
    for ts, side, q in ((1 * S, Side.BUY, 10), (2 * S, Side.SELL, 4), (3 * S, Side.BUY, 6)):
        c.on_print(_pr(ts, side, q))
    c.advance(3 * S)
    assert c.session_cvd == 12
    assert c.rolling_cvd() == 12
    c.advance(302 * S)  # the first buy (t=1s) leaves the 300 s window
    assert c.rolling_cvd() == 2


def test_cvd_quality_and_cq_joint() -> None:
    c = CvdState(300, 60, 0.10)
    c.on_print(_pr(1, Side.BUY, 50, Quality.HIGH))
    c.on_print(_pr(2, Side.SELL, 30, Quality.MEDIUM))
    c.on_print(_pr(3, Side.BUY, 20, Quality.LOW))
    assert c.cq_joint(0.70, 0.35) == pytest.approx((50 + 0.7 * 30 + 0.35 * 20) / 100)
    c.on_print(_pr(4, None, 12))
    assert c.unclassified_pct() == pytest.approx(12 / 112)
    assert c.rolling_cvd() is None  # > 10% unclassified: CVD invalid
    assert cq_joint(0, 0, 0, 0.7, 0.35) is None
    assert c.flow_imbalance(None) is None  # FLOW_MIN_VOL SPEC_GAP


# -- footprint, §6.3 and §6.5 ------------------------------------------------------------------------------


def _params(**kw: float) -> FootprintParams:
    base = {
        "tick": 0.1,
        "footprint_tick_pts": 5.0,
        "imbalance_ratio": 3.0,
        "imbalance_min_vol_pctile": 60,
        "stack_min_rows": 3,
        "unfinished_min_both_pctile": 40,
        "unfinished_clear_ticks": 3,
        "unfinished_extreme_ticks": 2,
        "bar_div_min_prior": 0,
        "bar_div_ratio": 0.6,
        "flip_lookback_min": 20,
        "flip_min_delta_pctile": 60,
        "poc_mig_bars": 10,
        "poc_mig_min_mono": 0.7,
        "max_unclassified_pct": 0.10,
        "pctile_min_samples": 1,
    }
    base.update(kw)
    return FootprintParams(**base)  # type: ignore[arg-type]


def test_diagonal_and_stacked_imbalance() -> None:
    bt = 50
    cells = {0: Cell(10, 40), 50: Cell(5, 60), 100: Cell(2, 50), 150: Cell(30, 30)}
    ok: dict[int, bool | None] = dict.fromkeys(cells, True)
    imb = diagonal_imbalances(cells, bt, 3.0, ok)
    assert imb == {0: "BUY", 50: "BUY", 100: "BUY"}  # askVol(P) >= 3·bidVol(P−B)
    assert stacked_runs(imb, bt, 3) == [("BUY", 0, 100)]
    ok[50] = None  # minimum-volume test unknown: not an imbalance, and the run breaks
    assert stacked_runs(diagonal_imbalances(cells, bt, 3.0, ok), bt, 3) == []


def test_13_rollup_matches_aggregate_of_1m_bars() -> None:
    bars = []
    for i, (o, h, lo, c, d) in enumerate(
        [(10, 14, 9, 12, 5), (12, 15, 11, 11, -3), (11, 13, 8, 9, 2), (9, 10, 7, 10, 1), (10, 16, 10, 15, 4)]
    ):
        b = Bar(i * MIN, o, h, lo, c, volume=10 + i, delta=d)
        b.cells[0] = Cell(i, 2 * i, 1)
        bars.append(b)
    five = rollup(bars, 5)
    assert len(five) == 1
    f = five[0]
    assert (f.open, f.high, f.low, f.close) == (10, 16, 7, 15)
    assert f.volume == sum(b.volume for b in bars)
    assert f.delta == sum(b.delta for b in bars)
    assert (f.cells[0].bid_vol, f.cells[0].ask_vol) == (10, 20)


def _feed_bar(fp: FootprintEngine, bar_ts: int, prints: Sequence[tuple[int, Side | None, int]]) -> Bar | None:
    closed = None
    for i, (price, side, q) in enumerate(prints):
        closed = (
            fp.on_print(Print(bar_ts + i, bar_ts + i, price, q, side, Quality.HIGH if side else None), bar_ts) or closed
        )
    return closed


def test_unfinished_auction_on_native_extreme_ticks() -> None:
    fp = FootprintEngine(_params())
    _feed_bar(fp, 0, [(1000, Side.BUY, 50), (1005, Side.SELL, 40), (1005, Side.BUY, 45), (998, Side.SELL, 5)])
    b = fp.close_bar()
    assert b is not None
    det = fp.detect(b, None, None)
    assert det.unfinished_high is True  # both sides traded at the exact high tick 1005
    assert det.unfinished_low is False  # only sellers at the low tick
    assert [(u.which, u.price_ticks) for u in fp.open_unfinished()] == [("HIGH", 1005)]
    _feed_bar(fp, MIN, [(1008, Side.BUY, 10)])  # 3 ticks beyond: finished
    assert fp.open_unfinished() == []


@pytest.mark.parametrize(
    ("prior", "bar_delta", "expected"),
    [
        (1000, 500, "BEARISH"),
        (1000, 700, "NONE"),
        (300, 100, "BEARISH"),
        (0, 100, None),
        (-300, 100, None),
        (-1000, 100, None),
    ],
)
def test_bar_delta_divergence_signed_safe(prior: int, bar_delta: int, expected: str | None) -> None:
    """§6.5.3b table: with prior ≤ 0 the comparison is undefined (null), never a silent 'no divergence'."""
    fp = FootprintEngine(_params())
    fp.bars.append(Bar(0, 100, 120, 90, 110, delta=prior))
    b = Bar(MIN, 110, 125, 105, 112, delta=bar_delta)
    assert fp._bar_divergence(b, (120, 0), None) == expected


def test_poc_migration_slope_and_monotonicity() -> None:
    fp = FootprintEngine(_params())
    for i in range(10):
        b = Bar(i * MIN, 0, 0, 0, 0)
        b.cells[i * 50] = Cell(1, 10)
        fp.bars.append(b)
    assert fp._poc_migration() == "UP"
    fp.bars[5].cells = {0: Cell(1, 10)}  # one outlier step down
    assert fp._poc_migration() == "UP"  # 7 of 9 steps still agree (≥ 0.7)


def test_footprint_quality_low_nulls_all_four_detectors() -> None:
    fp = FootprintEngine(_params())
    _feed_bar(fp, 0, [(1000, Side.BUY, 50), (1001, None, 20)])
    b = fp.close_bar()
    assert b is not None
    det = fp.detect(b, None, None)
    assert det.quality_low
    assert (det.unfinished_high, det.unfinished_low, det.bar_delta_divergence, det.poc_migration) == (
        None,
        None,
        None,
        None,
    )


def test_delta_flip_retest() -> None:
    fp = FootprintEngine(_params(flip_lookback_min=20))
    flips = []
    for i in range(30):
        if i == 0:
            prints = [(1000, Side.BUY, 100), (1000, Side.SELL, 10)]
        elif i == 25:
            prints = [(1000, Side.SELL, 120), (1000, Side.BUY, 5)]
        else:
            prints = [(2000, Side.BUY, 1)]
        _feed_bar(fp, i * MIN, prints)
        b = fp.close_bar()
        assert b is not None
        flips += fp.detect(b, None, None).delta_flips
    assert flips == [(1000, "BEARISH")]


# -- §6.6 bubbles and clusters -----------------------------------------------------------------------------


def test_bubble_radius_is_sqrt_of_volume() -> None:
    assert bubble_radius(0, 0, 100, 3, 14) == 3
    assert bubble_radius(100, 0, 100, 3, 14) == 14
    assert bubble_radius(25, 0, 100, 3, 14) == pytest.approx(3 + 11 * 0.5)
    assert bubble_radius(10**6, 0, 100, 3, 14) == 14
    assert bubble_radius(5, 5, 5, 3, 14) is None


def test_bubbles_at_traded_price_and_clusters_form() -> None:
    d = Dist("cells", 1, today=[1.0] * 90 + [100.0] * 10)
    book = ClusterBook(4, 150, 10, 80)
    idx = {}
    formed = []
    for i in range(4):
        b = Bar(i * MIN, 1000, 1100, 900, 1050)
        b.cells = {1000 + 50 * (i % 2): Cell(10, 200)}
        idx[b.bar_ts] = i
        bubbles = select_bubbles(b, d, 90, 50, True)
        assert bubbles[0].label == "VOLUME_BURST"
        assert bubbles[0].side == "BUY"
        formed += book.add_bar(b, bubbles, idx)
    assert len(formed) == 1
    assert (formed[0].lo, formed[0].hi, formed[0].primitive) == (1000, 1050, "order_block:bullish")


# -- §6.8 development, §6.7.8 traps --------------------------------------------------------------------------


def test_development_states_are_band_keyed_and_need_min_bars() -> None:
    dev = Development(100, 10, {"absorption": 2, "unfinished_auction": 1})
    assert dev.on_bar(0, [("absorption", 254200)]) == [("absorption", 254200, "FIRED")]
    assert dev.on_bar(1, [("absorption", 254800)]) == [("absorption", 254800, "FIRED")]  # another band
    assert dev.on_bar(3, [("absorption", 254250)]) == [("absorption", 254200, "CONFIRMED")]  # gap allowed
    assert [t.concept for t in dev.confirmed()] == ["absorption"]
    assert ("absorption", 254800, "STALE") in dev.on_bar(12, [])
    assert dev.on_bar(13, [("unfinished_auction", 1)]) == [("unfinished_auction", 0, "CONFIRMED")]
    with pytest.raises(KeyError):
        dev.on_bar(14, [("made_up", 1)])


def test_trap_zone_confirms_only_when_not_reclaimed_and_releases_on_close_beyond() -> None:
    b = Bar(0, 1050, 1100, 1000, 1010)  # closed down
    zs = trapped_trader(b, {1050: "BUY"}, 50, atr=20.0, dist_atr=0.08, floor_pts=2.5, tick=0.1)
    assert [(z.side, z.low, z.high) for z in zs] == [("TRAPPED_BUYERS", 1050, 1100)]
    assert trapped_trader(b, {1050: "BUY"}, 50, None, 0.08, 2.5, 0.1) == []  # no ATR: no trap
    tb = TrapBook(5 * MIN, 4)
    tb.on_bar(b, zs)
    tb.on_bar(Bar(MIN, 1010, 1020, 990, 1000, delta=-5), [])  # next bar stays below: CONFIRMED
    assert [z.state for z in tb.visible(1000)] == ["ACTIVE"]
    tb.on_bar(Bar(2 * MIN, 1000, 1120, 1000, 1110, delta=+40), [])
    assert [z.state for z in tb.visible(1000)] == ["RELEASED"]


# -- §8 magnets, §16 tests 6 and 14 --------------------------------------------------------------------------


def test_14_degraded_weights_and_score() -> None:
    cfg = startup()
    w = magnet_weights(cfg.ob.MAGNET_WEIGHTS, False, cfg.ob.MAGNET_WEIGHTS_DEGRADED)
    assert (w["w1"], w["w2"], w["w3"], w["w4"]) == (0.64, 0.0, 0.0, 0.36)
    cands = [MagnetCandidate(1, 100, None, None, 0.5, "BID_LIQ"), MagnetCandidate(2, 50, None, None, 1.0, "BID_LIQ")]
    assert magnet_score(cands[0], cands, w) == pytest.approx(0.64 * 1.0 + 0.36 * 0.5)
    full = magnet_weights(cfg.ob.MAGNET_WEIGHTS, True, cfg.ob.MAGNET_WEIGHTS_DEGRADED)
    assert magnet_score(cands[0], cands, full) is None  # profile terms null while available-weighted: refuse


def test_6_magnet_hysteresis_and_hold() -> None:
    sel = MagnetSelector("BUY", 0.15, 10 * S)
    a, b = MagnetCandidate(900, 1, None, None, None, "BID_LIQ"), MagnetCandidate(950, 1, None, None, None, "BID_LIQ")
    assert sel.select([(a, 0.70), (b, 0.60)], 1000, 50, 0.5, 0) == (900, 0.70)
    assert sel.select([(a, 0.70), (b, 0.80)], 1000, 50, 0.5, 1 * S) == (900, 0.70)  # beats by < 0.15
    assert sel.select([(a, 0.60), (b, 0.80)], 1000, 50, 0.5, 2 * S) == (900, 0.60)  # beats by 0.20, hold starts
    assert sel.select([(a, 0.60), (b, 0.80)], 1000, 50, 0.5, 11 * S) == (900, 0.60)  # 9 s < hold
    assert sel.select([(a, 0.60), (b, 0.80)], 1000, 50, 0.5, 12 * S) == (950, 0.80)
    assert MagnetSelector("BUY", 0.15, None).select([(a, 0.9)], 1000, 50, 0.5, 0) is None  # MAGNET_HOLD_SEC gap


# -- §9, §16 tests 7 and 8 -----------------------------------------------------------------------------------


def test_7_cancel_estimator() -> None:
    assert cancelled_estimate(1000, 700, 300) == 0
    assert cancelled_estimate(1000, 700, 0) == 300
    rf = RowFlow()
    rf.on_book(1, [(100, 1000, 10)], [(101, 500, 5)])
    rf.on_print(100, 300, "SELL")
    diffs = rf.on_book(2, [(100, 700, 8)], [(101, 500, 5)])
    assert [(d.price, d.executed, d.cancelled, d.pulled_orders) for d in diffs] == [(100, 300, 0, 0)]
    diffs = rf.on_book(3, [(100, 400, 5)], [(101, 500, 5)])
    assert [(d.cancelled, d.pulled_orders) for d in diffs] == [(300, 3)]


def test_8_iceberg_refills_trigger_and_static_order_does_not() -> None:
    it = IcebergTracker(0.8, 2 * S)
    ts = 0
    for _ in range(5):  # five refills of ~50 lots at one price
        ts += S // 10
        it.on_diff(LevelDiff(ts, "BID", 100, 0, 50, 0, 0), 0, 50)
        ts += S // 10
        it.on_diff(LevelDiff(ts, "BID", 100, 50, 0, 0, 0), 50, 0)
    score = it.score("BID", 100, 0.5, 3, 3.0)
    assert score is not None
    assert score >= 0.6
    static = IcebergTracker(0.8, 2 * S)
    static.on_diff(LevelDiff(1, "BID", 200, 0, 10, 0, 0), 990, 1000)
    assert static.score("BID", 200, 0.5, 3, 3.0) is None
    assert iceberg_score(2, 100, 50, [50, 50], 0.5) is None  # fewer than 3 refills


def test_big_tag_slice_sweep() -> None:
    bt = BigTagger(30 * MIN, 3.5, 0.12, 1500 * 1_000_000)
    for t in range(60):
        bt.sample(t * S, [100 + (t % 7), 95 + (t % 5), 105], [50, 60])
    tags = bt.evaluate(61 * S, [("BID", 1, 5000, 60)], {"BID": 6000})
    assert tags == {("BID", 1): False}  # condition met, persistence not yet
    tags = bt.evaluate(63 * S, [("BID", 1, 5000, 60)], {"BID": 6000})
    assert tags == {("BID", 1): True}
    assert slice_detect([(i * S, 65) for i in range(5)], 5, 0.25) is True  # equal sizes at equal intervals
    assert slice_detect([(0, 65), (S, 650), (5 * S, 65), (6 * S, 900), (20 * S, 65)], 5, 0.25) is False
    assert slice_detect([(0, 65)], 5, 0.25) is False
    assert slice_detect([(i * S, 65 + i) for i in range(5)], 5, 0.25) is True
    assert sweep_detect([(1, 100, "BUY"), (2, 101, "BUY"), (3, 102, "BUY")], None, None) is None
    assert sweep_detect([(1, 100, "BUY"), (2, 101, "BUY"), (3, 102, "BUY")], 3, 10) == "SWEEP_BUY"


# -- §6.10, §6.9, terminal, ATR, swings ----------------------------------------------------------------------


def test_pctile_source_today_prior_none() -> None:
    d = Dist("x", 3)
    assert d.source() is PctileSource.NONE
    assert d.rank(5) is None
    d.prior = [1, 2, 3, 4]
    assert d.source() is PctileSource.PRIOR_SESSION
    assert d.rank(3.5) == 75.0
    for v in (10, 20, 30):
        d.add(v)
    assert d.source() is PctileSource.TODAY
    assert d.value_at(60) == 30


def test_assert_no_nan_is_a_halt() -> None:
    assert_no_nan({"a": [1.0, None, {"b": 2}]})
    with pytest.raises(SnapshotNaNError, match=r"snapshot.cvd.slope"):
        assert_no_nan({"cvd": {"slope": math.nan}})
    with pytest.raises(SnapshotNaNError):
        assert_no_nan({"x": [math.inf]})


def test_terminal_dedupe_cap_and_never_suppressed() -> None:
    t = Terminal(60 * S, 2)
    assert t.emit(0, "LEVELS", "level", "A") is not None
    assert t.emit(S, "LEVELS", "level", "A").count == 2  # type: ignore[union-attr]
    assert t.emit(2 * S, "LEVELS", "level", "B") is not None
    assert t.emit(3 * S, "LEVELS", "level", "C") is None  # capped at 2 per minute
    assert t.emit(4 * S, "ERROR", "error", "D") is not None  # never suppressed
    with pytest.raises(ValueError, match="catalogue"):
        t.emit(5 * S, "CHATTER", "info", "x")


def test_wilder_atr_and_zigzag() -> None:
    a = WilderAtr(3)
    assert a.update(10, 8, 9) is None
    assert a.update(11, 9, 10) is None
    assert a.update(12, 10, 11) == pytest.approx(2.0)
    assert a.update(14, 11, 13) == pytest.approx((2.0 * 2 + 3) / 3)
    z = ZigZag(1.0)
    assert z.update(0, 100, 99, 5.0) is None
    lo = z.update(1, 104, 101, 5.0)  # 99 → 104 rallies ≥ 5: the low is confirmed
    assert lo is not None
    assert (lo.kind, lo.price, lo.bar_ts) == ("LOW", 99, 0)
    hi = z.update(2, 103, 98, 5.0)  # 104 → 98 retraces ≥ 5: the high is confirmed
    assert hi is not None
    assert (hi.kind, hi.price, hi.bar_ts) == ("HIGH", 104, 1)
    assert z.update(3, 100, 99, None) is None  # no ATR: no threshold, no swing


# -- the desk: §16 tests 5, 10, 12, 14, 15 ----------------------------------------------------------------------


def _desk() -> OrderbookDesk:
    return OrderbookDesk(startup(), "NSE:NIFTY26DECFUT", 0.1, 65, dt.date(2026, 12, 2), dt.time(9, 15), dt.time(15, 40))


T0 = int(dt.datetime(2026, 12, 2, 9, 30, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30))).timestamp()) * S


def test_10_stale_or_crossed_book_forces_no_trade() -> None:
    d = _desk()
    lv = (LevelUpdate("BID", 0, 2606600, 65, 1), LevelUpdate("ASK", 0, 2607000, 65, 1))
    d.on_depth(DepthUpdate(d.ticker, True, 1, T0, None, None, lv), T0)
    snap = d.publish_snapshot(T0 + 3 * S)  # > STALE_MS since the last depth update
    assert "BOOK_STALE" in snap["data_quality_flags"]
    assert snap["data_state"] == "NO_TRADE"
    crossed = (LevelUpdate("BID", 0, 2607000, 65, 1), LevelUpdate("ASK", 0, 2607000, 65, 1))
    d.on_depth(DepthUpdate(d.ticker, True, 2, T0, None, None, crossed), T0 + 4 * S)
    snap = d.publish_snapshot(T0 + 4 * S)
    assert "BOOK_CROSSED" in snap["data_quality_flags"]
    assert snap["data_state"] == "NO_TRADE"


def test_14_15_profile_unavailable_and_stale_profile_not_drawn() -> None:
    d = _desk()
    snap = d.publish_snapshot(T0)
    assert snap["profile_passthrough"]["available"] is False
    assert "PROFILE_UNAVAILABLE" in snap["data_quality_flags"]
    d.profile = ProfileInput(T0, 26050.0, 26080.0, 26020.0, "D")
    assert d.publish_snapshot(T0 + 10 * S)["profile_passthrough"]["source"] == "INDICATORS_DESK"
    assert d.publish_snapshot(T0 + 10 * S)["profile_passthrough"]["available"] is True
    assert d.publish_snapshot(T0 + 31 * S)["profile_passthrough"]["available"] is False  # > INDICATORS_STALE_SEC


def test_5_profile_is_consumed_not_computed() -> None:
    """No value-area or POC implementation in the Orderbook Desk (§7, §16 test 5)."""
    for f in (ROOT / "engine" / "ob").glob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        names = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
        assert not names & {"value_area", "profile_poc", "profile_accumulate", "hvn_lvn_zones"}, f.name


def test_12_no_order_path_even_with_every_detector_firing() -> None:
    """§16 test 12: drive the detectors; only features and flags come out."""
    d = _desk()
    lv = (LevelUpdate("BID", 0, 2606600, 6500, 10), LevelUpdate("ASK", 0, 2606700, 6500, 10))
    d.on_depth(DepthUpdate(d.ticker, True, 1, T0, None, None, lv), T0)
    vol = 1_000_000
    d.on_quote({"symbol": d.ticker, "ltp": 26067.0, "vol_traded_today": vol, "last_traded_time": T0 // S}, T0, T0)
    for i in range(1, 400):
        t = T0 + i * S
        vol += 650
        px = 26067.0 + (i % 7) * 0.1 if i % 2 else 26066.0
        d.on_depth(
            DepthUpdate(d.ticker, False, 1 + i, t, None, None, (LevelUpdate("ASK", 0, None, 6500 + i, None),)), t
        )
        d.on_quote({"symbol": d.ticker, "ltp": px, "vol_traded_today": vol, "last_traded_time": t // S}, t, t)
    snap = d.publish_snapshot(T0 + 400 * S)
    keys = set(_all_keys(snap))
    # per_row "orders" is the §12.1 resting-order COUNT at a row, not an order of the fund's
    assert not keys & {
        "order",
        "order_id",
        "intent",
        "order_intent",
        "mode",
        "action",
        "side_to_trade",
        "proposal",
        "qty_to_trade",
    }
    assert snap["cvd"]["session"] is not None
    assert d.fp.bars  # bars closed and detectors ran
    public = {n for n in dir(d) if not n.startswith("_")}
    assert not {n for n in public if "order" in n.lower() and n != "orderbook"}


def _all_keys(obj: object) -> list[str]:
    out: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.append(str(k))
            out += _all_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            out += _all_keys(v)
    return out


def test_footprint_tick_must_equal_profile_tick() -> None:
    with pytest.raises(RuntimeError, match="FOOTPRINT_TICK"):
        OrderbookDesk(startup(), "X", 0.1, 65, dt.date(2026, 12, 2), dt.time(9, 15), dt.time(15, 40), profile_tick=2.5)


def test_wilder_atr_converges_to_ta_lib() -> None:
    """Independent oracle: TA-Lib's ATR (the reference implementation fyers-skills wraps).

    TA-Lib seeds from bar 1 (it has no true range for bar 0); ours seeds from bar 0 with H−L.
    Wilder smoothing forgets the seed geometrically, so after 300 bars the two must agree.
    The series is a fixed arithmetic sequence — an implementation cross-check, not market data.
    """
    talib = pytest.importorskip("talib")
    np = pytest.importorskip("numpy")
    closes = [26000.0 + 40.0 * math.sin(i / 7.0) + 0.5 * i for i in range(320)]
    highs = [c + 6.0 + 3.0 * abs(math.cos(i / 3.0)) for i, c in enumerate(closes)]
    lows = [c - 5.0 - 2.0 * abs(math.sin(i / 5.0)) for i, c in enumerate(closes)]
    ours = WilderAtr(14)
    for h, lo, c in zip(highs, lows, closes, strict=True):
        ours.update(h, lo, c)
    ref = talib.ATR(np.array(highs), np.array(lows), np.array(closes), timeperiod=14)
    assert ours.value == pytest.approx(float(ref[-1]), rel=1e-9)


def test_replay_uses_the_last_meta_of_a_resumed_recording(tmp_path: Path) -> None:
    from engine.plumbing.recorder import Recorder
    from tools.ob_replay import _meta

    for commit in ("old", "new"):  # two recorder runs append to one session directory
        r = Recorder(tmp_path, "2026-12-02")
        r.meta("data", 0, {"commit": commit, "future": {"ticker": "X"}})
        r.close()
    assert _meta(tmp_path / "2026-12-02")["commit"] == "new"


def test_preopen_auction_volume_enters_as_one_unclassified_opening_print() -> None:
    """2026-12-02 recording: pre-open quotes carry the prior session's ltp/ltt while cumulative volume
    grows; without the opening block the session VWAP drifted from the feed ATP all day (Phase 7)."""
    from engine.ind.desk import IndicatorsDesk

    day = dt.date(2026, 12, 2)
    ob = OrderbookDesk(startup(), "F", 0.1, 65, day, dt.time(9, 15), dt.time(15, 30))
    ind = IndicatorsDesk(startup(), "F", 0.1, day, dt.time(9, 15), dt.time(15, 30))
    ind.attach(ob)
    seen: list[tuple[int, int, object]] = []
    ob.print_sinks.append(lambda p, _t: seen.append((p.price_ticks, p.qty, p.side)))
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    s = 1_000_000_000

    def at(h: int, m: int) -> int:
        return int(dt.datetime(2026, 12, 2, h, m, tzinfo=ist).timestamp()) * s

    stale_ltt = at(9, 0) // s - 86_400
    ob.on_quote({"symbol": "F", "ltp": 26066.0, "vol_traded_today": 0, "last_traded_time": stale_ltt}, at(8, 50), 0)
    for v in (780, 2145, 16510):  # pre-open: volume grows, ltp/ltt stay stale → no in-session print
        ob.on_quote({"symbol": "F", "ltp": 26066.0, "vol_traded_today": v, "last_traded_time": stale_ltt}, at(9, 5), 0)
    assert seen == []
    t = at(9, 15)
    ob.on_quote(
        {
            "symbol": "F",
            "ltp": 25900.0,
            "vol_traded_today": 16575,
            "last_traded_time": t // s,
            "avg_trade_price": 25901.2,
        },
        t,
        t,
    )
    assert seen[0] == (259012, 16510, None)  # the auction block at the feed ATP, no aggressor
    assert seen[1][:2] == (259000, 65)
    vw = ind.session.value()
    assert vw is not None
    assert abs(vw - (16510 * 25901.2 + 65 * 25900.0) / 16575) < 0.05
    # the block is volume at a price, never "unclassified" and never CVD
    assert ob.cvd.session_uncl == 65  # only the in-session print (no book in this test) is unclassified
    assert ob.fp.session_uncl == 65
    assert ob.fp.session_vol == 16575
    assert ind.profile.total() == 16575
    assert ind.profile.auction_vol == 16510
    u = ind.profile.unclassified_pct()
    assert u is not None
    assert u <= 65 / 16575 + 1e-9


def test_sequence_gap_heals_once_every_field_is_rewritten() -> None:
    from engine.ob.book import N_LEVELS, Book
    from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate

    b = Book("F", 0.1)

    def full(seq: int, snap: bool, qty: int) -> DepthUpdate:
        lv = tuple(
            LevelUpdate(sd, k, (260000 + (k + 1) * (1 if sd == "ASK" else -1)) * 10, qty, 3)
            for sd in ("BID", "ASK")
            for k in range(N_LEVELS)
        )
        return DepthUpdate("F", snap, seq, 1, None, None, lv)

    b.apply(full(1, True, 65), 0)
    assert not b.resync_pending
    assert b.apply(full(3, False, 130), 10) == "SEQUENCE_GAP"  # seq 2 missed
    assert b.resync_pending
    # a partial diff (qty only on bids) does not heal
    part = tuple(LevelUpdate("BID", k, None, 195, None) for k in range(N_LEVELS))
    b.apply(DepthUpdate("F", False, 4, 1, None, None, part), 20)
    assert b.resync_pending is False  # the gap frame itself rewrote every field: next clean frame heals
    assert b.heals == 1
    # a gap followed only by partial diffs stays pending
    b.apply(DepthUpdate("F", False, 6, 1, None, None, part), 30)
    b.apply(DepthUpdate("F", False, 7, 1, None, None, part), 40)
    assert b.resync_pending
    b.apply(full(8, False, 260), 50)  # an in-sequence frame that rewrites every field heals at once
    assert not b.resync_pending
    assert b.heals == 2
    assert b.heal_ms[-1] == (50 - 30) / 1e6


def test_top_of_book_is_valid_for_classification_once_level0_prices_are_rewritten() -> None:
    from engine.ob.book import N_LEVELS, Book
    from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate

    b = Book("F", 0.1)
    assert not b.top_valid()  # no snapshot yet
    lv = tuple(
        LevelUpdate(sd, k, (260000 + (k + 1) * (1 if sd == "ASK" else -1)) * 10, 65, 3)
        for sd in ("BID", "ASK")
        for k in range(N_LEVELS)
    )
    b.apply(DepthUpdate("F", True, 1, 1, None, None, lv), 0)
    assert b.top_valid()
    qty_only = (LevelUpdate("BID", 0, None, 130, None), LevelUpdate("ASK", 0, None, 130, None))
    b.apply(DepthUpdate("F", False, 3, 1, None, None, qty_only), 10)  # gap, prices not rewritten
    assert b.resync_pending
    assert not b.top_valid()
    top = (LevelUpdate("BID", 0, 2599990, None, None), LevelUpdate("ASK", 0, 2600010, None, None))
    b.apply(DepthUpdate("F", False, 4, 1, None, None, top), 20)
    assert b.resync_pending  # deeper fields still unhealed
    assert b.top_valid()


def test_sequence_gap_flag_clears_when_the_book_heals() -> None:
    from engine.ob.book import N_LEVELS
    from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate

    d = _desk()
    lv = tuple(
        LevelUpdate(sd, k, (260000 + (k + 1) * (1 if sd == "ASK" else -1)) * 10, 65, 3)
        for sd in ("BID", "ASK")
        for k in range(N_LEVELS)
    )
    d.on_depth(DepthUpdate(d.ticker, True, 1, 1, None, None, lv), 1)
    d.on_depth(DepthUpdate(d.ticker, False, 3, 1, None, None, lv), 2)  # seq 2 missed
    assert "SEQUENCE_GAP" in d.flags_latched
    d.on_depth(DepthUpdate(d.ticker, False, 4, 1, None, None, lv), 3)  # every field rewritten: healed
    assert not d.book.resync_pending
    assert "SEQUENCE_GAP" not in d.flags_latched


def test_clock_skew_is_the_frames_own_skew_not_time_since_the_last_frame() -> None:
    from engine.ob.book import N_LEVELS
    from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate

    d = _desk()
    lv = tuple(
        LevelUpdate(sd, k, (260000 + (k + 1) * (1 if sd == "ASK" else -1)) * 10, 65, 3)
        for sd in ("BID", "ASK")
        for k in range(N_LEVELS)
    )
    t = 1_800_000_000_000_000_000
    d.on_depth(DepthUpdate(d.ticker, True, 1, t - 200_000_000, None, None, lv), t)  # 200 ms in flight
    assert d.last_frame_skew_ms == 200.0
    # a quiet 20 s later: the book may be stale, but the clock is not skewed
    assert "CLOCK_SKEW" not in d.hard_dq_flags(t + 20_000_000_000)
    # coverage is measured from the mid: 50 levels of 0.1 = 5.0 pts each side < MIN_COVERAGE_PTS 8.8
    assert "COVERAGE_INSUFFICIENT" in d.hard_dq_flags(t + 1_000_000)
