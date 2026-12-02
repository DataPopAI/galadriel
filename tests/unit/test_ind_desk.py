"""Indicators Desk live wiring: tests 6, 13, 16, 17, the footprint identity, and ob ↔ ind integration."""

from __future__ import annotations

import ast
import datetime as dt
import json
import random
import re
from pathlib import Path

from engine.ind.desk import IndicatorsDesk, PriorContext
from engine.ob.desk import OrderbookDesk
from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate
from shared.config import startup

ROOT = Path(__file__).resolve().parents[2]
S = 1_000_000_000
MIN = 60 * S
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAY = dt.date(2026, 12, 2)
OPEN = int(dt.datetime(2026, 12, 2, 9, 15, tzinfo=IST).timestamp()) * S


def _ind(prior: PriorContext | None = None) -> IndicatorsDesk:
    return IndicatorsDesk(startup(), "NSE:NIFTY26DECFUT", 0.1, DAY, dt.time(9, 15), dt.time(15, 40), prior=prior)


def test_16_degraded_publication_with_nothing() -> None:
    d = _ind()
    snap = d.snapshot(OPEN + 5 * S)
    assert snap["vwap"]["session"]["value"] is None
    assert snap["vwap"]["session"]["bands"] is None
    assert snap["profile"]["session"]["poc"] is None
    assert snap["auction"]["auction_state"] == "UNDEFINED"
    assert {"PRINTS_UNAVAILABLE", "HISTORY_UNAVAILABLE"} <= set(snap["quality"]["flags"])
    assert snap["quality"]["degraded"] is True
    assert snap["ts_input"] is None
    json.dumps(snap)  # serialisable, no NaN


def test_13_and_17_developing_flag_and_input_timestamps() -> None:
    d = _ind(PriorContext(trailing_full_vols=[1_000_000.0] * 20))
    t = OPEN + 10 * MIN
    for i in range(50):
        d.on_print(260000 + (i % 9) * 10, 65, "BUY" if i % 2 else "SELL", t + i * S)
    snap = d.snapshot(t + 100 * S)
    assert "PROFILE_DEVELOPING" in snap["quality"]["flags"]
    assert snap["ts_input"].startswith("2026-12-02T09:25:49")  # last print, not the publication time
    assert snap["vwap"]["session"]["value"] is not None
    assert snap["vwap"]["session"]["tier"] == "TICK"


def test_6_drift_escalates_when_prints_are_dropped() -> None:
    rng = random.Random(5)
    prints = [(260000 + rng.randint(-300, 300), rng.choice((65, 130)), OPEN + i * S) for i in range(4000)]
    full = _ind()
    for px, q, ts in prints:
        full.on_print(px, q, "BUY", ts)
    atp = full.session.value()
    assert atp is not None
    full.on_feed(atp, full.session.w, prints[-1][2])
    assert full.snapshot(prints[-1][2])["vwap"]["drift"] < 1e-6

    def dropped(frac: float, side_hi: bool) -> list[str]:
        d = _ind()
        for px, q, ts in prints:
            # drop the top (or bottom) frac of prices: a biased loss, which is what moves the VWAP
            if (px > 260000 + 300 * (1 - 2 * frac)) if side_hi else False:
                continue
            d.on_print(px, q, "BUY", ts)
        d.on_feed(atp, full.session.w, prints[-1][2])
        return list(d.snapshot(prints[-1][2])["quality"]["flags"])

    assert "VWAP_DRIFT" in dropped(0.05, True)
    assert "VWAP_UNRELIABLE" in dropped(0.25, True)


def test_profile_equals_the_footprint_summed_over_bars() -> None:
    """§5.1: one store of record — the live profile and the footprint grid agree bucket for bucket."""
    ob = OrderbookDesk(startup(), "NSE:NIFTY26DECFUT", 0.1, 65, DAY, dt.time(9, 15), dt.time(15, 40))
    ind = _ind()
    ind.attach(ob)
    t0 = OPEN + 15 * MIN
    lv = (LevelUpdate("BID", 0, 2606600, 6500, 10), LevelUpdate("ASK", 0, 2606700, 6500, 10))
    ob.on_depth(DepthUpdate(ob.ticker, True, 1, t0, None, None, lv), t0)
    vol = 1_000_000
    ob.on_quote({"symbol": ob.ticker, "ltp": 26067.0, "vol_traded_today": vol, "last_traded_time": t0 // S}, t0, t0)
    rng = random.Random(9)
    for i in range(1, 300):
        t = t0 + i * S
        vol += 65 * rng.randint(1, 5)
        px = 26067.0 + rng.randint(-120, 120) * 0.1
        ob.on_quote({"symbol": ob.ticker, "ltp": px, "vol_traded_today": vol, "last_traded_time": t // S}, t, t)
    ob.publish_snapshot(t0 + 400 * S)  # closes the last bar
    grid: dict[int, float] = {}
    for b in ob.fp.bars:
        for k, c in b.cells.items():
            grid[k // ind.bucket_ticks] = grid.get(k // ind.bucket_ticks, 0.0) + c.bid_vol + c.ask_vol + c.uncl
    prof = {k: ind.profile.vol(k) for k in ind.profile.keys() if ind.profile.vol(k)}  # noqa: SIM118
    assert prof == grid
    assert len(ind.bars) == len(ob.fp.bars)  # every completed bar reached the Indicators Desk
    pi = ind.profile_input(t0 + 400 * S)
    ob.profile = pi
    snap = ob.publish_snapshot(t0 + 401 * S)
    assert snap["profile_passthrough"]["available"] is True
    assert snap["profile_passthrough"]["poc"] == ind.snapshot(t0 + 401 * S)["profile"]["session"]["poc"]


def test_29_scope_boundary_no_adx_atr_or_rv_here() -> None:
    for f in (ROOT / "engine" / "ind").glob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        names = {n.name.lower() for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
        assert not {n for n in names if n.startswith(("adx", "atr", "wilder", "realized_vol", "rv_"))}, f.name


def _drive(
    d: IndicatorsDesk,
    prints: list[tuple[int, int, str | None, int]],
    bars: list[tuple[int, float, float, float, float]],
) -> None:
    bi = 0
    for px, q, side, ts in prints:
        while bi < len(bars) and bars[bi][0] + MIN <= ts:
            d.on_bar_close(*bars[bi])
            bi += 1
        d.on_print(px, q, side, ts)


def test_26_restart_from_a_snapshot_matches_an_uninterrupted_run() -> None:
    rng = random.Random(11)
    prints = []
    for i in range(3000):
        prints.append((260000 + rng.randint(-200, 200), 65 * rng.randint(1, 3), rng.choice(("BUY", "SELL", None)),
                       OPEN + i * S // 2))  # fmt: skip
    bars = []
    for m in range(25):
        ps = [p[0] * 0.1 for p in prints if OPEN + m * MIN <= p[3] < OPEN + (m + 1) * MIN]
        bars.append((OPEN + m * MIN, ps[0], max(ps), min(ps), ps[-1]))
    prior = PriorContext(trailing_full_vols=[5_000_000.0] * 20, close=26010.0, poc=26000.0, vah=26020.0, val=25980.0)
    a = _ind(prior)
    _drive(a, prints, bars)
    b = _ind(prior)
    half = len(prints) // 2
    cut = prints[half][3]
    _drive(b, prints[:half], [x for x in bars if x[0] + MIN <= cut])
    state = json.loads(json.dumps(b.to_state()))  # what live_state stores
    c = _ind(prior)
    c.restore(state)
    _drive(c, prints[half:], [x for x in bars if x[0] + MIN > cut])
    now = prints[-1][3] + S
    sa, sc = a.snapshot(now), c.snapshot(now)
    sa.pop("ts_published")
    sc.pop("ts_published")
    assert json.dumps(sa, sort_keys=True, default=str) == json.dumps(sc, sort_keys=True, default=str)


def test_7_late_start_is_mixed_with_accurate_tick_share_and_no_profile() -> None:
    d = _ind()
    candles = [(OPEN + m * MIN, 26000.0, 26004.0, 25996.0, 26001.0, 6500.0) for m in range(30)]
    d.seed_from_candles(candles)
    t = OPEN + 30 * MIN
    for i in range(100):
        d.on_print(260010, 650, "BUY", t + i * S)
    snap = d.snapshot(t + 101 * S)
    vw = snap["vwap"]["session"]
    assert vw["tier"] == "MIXED"
    assert vw["tick_volume_pct"] == 65000 / (65000 + 30 * 6500)
    assert snap["profile"]["session"]["poc"] is None
    assert "PROFILE_QUALITY_LOW" in snap["quality"]["flags"]
    assert "CANDLE_TIER" in snap["quality"]["flags"]
    assert len(d.bars) == 30


def test_27_profile_tick_is_decoupled_from_the_ladder_bucket() -> None:
    """No code path reads the Orderbook ladder BUCKET to set PROFILE_TICK, or the reverse (§5.1.1)."""
    for f in (ROOT / "engine" / "ind").glob("*.py"):
        src = f.read_text(encoding="utf-8")
        assert not re.search(r"\bob\.BUCKET\b|\.ob\.BUCKET\b", src), f.name
    cfg = startup()
    d = IndicatorsDesk(cfg, "X", 0.1, DAY, dt.time(9, 15), dt.time(15, 40))
    assert d.ptick == float(cfg.ind.PROFILE_TICK)
    assert "PROFILE_TICK" not in (ROOT / "engine" / "ob" / "rows.py").read_text(encoding="utf-8")


def test_profile_is_gated_on_volume_coverage_not_on_classification() -> None:
    """IND §5.8 as amended 2026-12-02: POC/VAH/VAL need volume at each price, not aggressor sides."""
    from engine.ind.desk import IndicatorsDesk

    cfg = startup()
    d = IndicatorsDesk(cfg, "F", 0.1, DAY, dt.time(9, 15), dt.time(15, 30))
    t0 = int(dt.datetime.combine(DAY, dt.time(9, 15), dt.timezone(dt.timedelta(hours=5, minutes=30))).timestamp())
    vol = 0
    for i in range(600):  # every print unclassified: 100 % unclassified share
        px = 259000 + (i % 41) - 20
        q = 65 * (1 + i % 3)
        d.on_print(px, q, None, (t0 + i) * 1_000_000_000)
        vol += q
    assert d.profile.unclassified_pct() == 1.0
    before = d.profile_levels(25900.0)  # no feed volume yet: coverage unknown → withheld
    assert before["volume_coverage"] is None
    assert "PROFILE_QUALITY_LOW" in before["flags"]
    assert before["poc"] is None
    d.on_feed(25900.0, vol, (t0 + 600) * 1_000_000_000)  # the exchange saw exactly what we saw
    lv = d.profile_levels(25900.0)
    assert lv["volume_coverage"] == 1.0
    assert "PROFILE_QUALITY_LOW" not in lv["flags"]
    assert lv["poc"] is not None
    assert lv["vah"] is not None
    assert lv["val"] is not None
    d.on_feed(25900.0, vol * 2, (t0 + 601) * 1_000_000_000)  # half the day's volume missing
    lv = d.profile_levels(25900.0)
    assert lv["volume_coverage"] == 0.5
    assert "PROFILE_QUALITY_LOW" in lv["flags"]
    assert lv["poc"] is None
