"""engine/strat/derived.py — the inputs built 2026-12-07 for the nine strategies that could not fire."""

from __future__ import annotations

from dataclasses import dataclass, field

from engine.exe.swing import Swing
from engine.ob.footprint import Bar, Cell
from engine.strat.derived import DerivedInputs
from engine.strat.registry import load_registry
from engine.strat.triggers import run_trigger

TICK = 0.05
NS = 1_000_000_000
T0 = 1_765_000_000 * NS


def tk(p: float) -> int:
    return round(p / TICK)


@dataclass
class Det:
    bar_ts: int
    imbalances: dict[int, str]
    stacked: list[tuple[str, int, int]] = field(default_factory=list)
    quality_low: bool = False


def bar(i: int, o: float, h: float, lo: float, c: float, v: int = 100, d: int = 0) -> Bar:  # noqa: PLR0917
    b = Bar(T0 + i * 60 * NS, tk(o), tk(h), tk(lo), tk(c), volume=v, delta=d)
    b.cells = {tk(c): Cell(bid_vol=v // 2, ask_vol=v // 2)}
    b.native = {tk(h): Cell(bid_vol=60, ask_vol=40), tk(h) - 1: Cell(bid_vol=10, ask_vol=10),
                tk(lo): Cell(bid_vol=5, ask_vol=5), tk(lo) + 1: Cell(bid_vol=20, ask_vol=20)}  # fmt: skip
    return b


def feed(  # noqa: PLR0917
    d: DerivedInputs,
    bars: list[Bar],
    dets: dict[int, Det] | None = None,
    levels: list[float] | None = None,
    vah: float | None = None,
    val: float | None = None,
) -> None:
    for i, b in enumerate(bars):
        d.on_bar(b, (dets or {}).get(i), lambda v: 80.0 if v >= 50 else 10.0, 10.0, vah, val, levels or [], 100)


def test_footprint_bar_fields_and_imbalance_at_extreme_fires() -> None:
    d = DerivedInputs(TICK)
    flat = [bar(i, 100, 101, 99, 100) for i in range(10)]
    hi = bar(10, 104, 110, 103, 104, v=200, d=-40)  # new swing high, closed down
    feed(d, [*flat, hi], {10: Det(hi.bar_ts, {(tk(110) // 100) * 100: "BUY"})})
    x = d.inputs(hi.bar_ts + 60 * NS, {"last_price": 104.0}, {}, [], [], 10.0)
    assert x["bar_is_swing_high"] is True
    assert x["buy_imbalance_at_high"] is True
    assert x["bar_delta_ratio"] == -0.2
    reg = load_registry(15.0, 15.0)
    inp = {**x, "price": 104.0, "bar_closed": True, "bar_close": 104.0, "bar_open": 104.5}
    r = run_trigger(reg.get("imbalance_at_extreme"), inp)
    assert (r.status, r.direction) == ("FIRED", "PE")


def test_absorption_release_and_initiative() -> None:
    d = DerivedInputs(TICK)
    feed(d, [bar(i, 100, 101, 99, 100) for i in range(5)])
    d.on_absorption([{"side": "ASK", "price": 101.0, "ts": T0 + 4 * 60 * NS}])
    up = bar(5, 100.5, 103, 100.5, 102.5, v=300, d=90)
    feed(d, [up], {0: Det(up.bar_ts, {tk(102.5): "BUY"})}, vah=101.5, val=98.0)
    x = d.inputs(up.bar_ts + 61 * NS, {"last_price": 102.5}, {}, [], [], 10.0)
    assert x["absorption_ended"] is True
    assert x["absorption"]["aggressor"] == "BUY"  # buyers' aggression was absorbed at the offer
    assert x["initiative_side"] == "BUY"  # outside value with delta ratio 0.3 ≥ 0.15
    reg = load_registry(15.0, 15.0)
    r = run_trigger(reg.get("absorption_breakout"), {**x, "price": 102.5, "bar_close": 102.5, "bar_open": 100.5})
    assert (r.status, r.direction) == ("FIRED", "CE")


def test_retest_confirms_after_break_and_two_holding_bars() -> None:
    d = DerivedInputs(TICK)
    lv = 100.0
    bars = [bar(i, 99, 99.5, 98.5, 99, v=100) for i in range(5)]
    bars.append(bar(5, 99, 104, 99, 103, v=400, d=80))  # break: close 3 pts above (≥ 0.2 ATR and 2 pts)
    bars.append(bar(6, 103, 103.5, 101.5, 102, v=50, d=-5))  # back toward the level, low within 0.2 ATR
    bars.append(bar(7, 102, 103, 101.8, 102.8, v=50, d=5))
    bars.append(bar(8, 102.8, 104, 102.5, 103.8, v=60, d=10))
    feed(d, bars, levels=[lv])
    x = d.inputs(bars[-1].bar_ts + 61 * NS, {"last_price": 103.8}, {}, [], [lv], 10.0)
    rt = x["level_retest"]
    assert rt["direction"] == "UP"
    assert rt["retest_confirmed"] is True
    assert rt["failed"] is False


def test_trend_state_and_pullback() -> None:
    d = DerivedInputs(TICK)
    bars = [bar(i, 100 + i, 101 + i, 99 + i, 100.5 + i, v=200, d=30) for i in range(10)]  # impulse up
    bars += [bar(10 + i, 109 - i, 109.5 - i, 107.5 - i, 108 - i, v=80, d=-5) for i in range(3)]  # light pullback
    bars.append(bar(13, 106.5, 110, 106.4, 109.8, v=150, d=40))  # resumes, closes above the first lower high
    feed(d, bars)
    sw = [
        Swing("LOW", 90.0, T0 - 600 * NS, T0),
        Swing("HIGH", 98.0, T0 - 300 * NS, T0),
        Swing("LOW", 99.0, bars[0].bar_ts, bars[1].bar_ts),
        Swing("HIGH", 110.0, bars[9].bar_ts, bars[10].bar_ts),
    ]
    ind = {"vwap": {"session": {"value": 104.0, "stddev": 3.0}}}
    x = d.inputs(bars[-1].bar_ts + 61 * NS, {"last_price": 109.8}, ind, sw, [], 10.0)
    assert x["trend_state"] == "UPTREND"
    assert x["trend_engine_flags"] == []
    assert x["pullback_effort_ratio"] is not None
    assert x["pullback_effort_ratio"] < 0.6
    assert x["pullback_reclaim"] is True


def test_trap_confluence_and_mr_fields() -> None:
    d = DerivedInputs(TICK)
    feed(d, [bar(i, 100, 101, 99, 100) for i in range(5)])
    trap = {"source": "trapped_trader", "state": "ACTIVE", "side": "TRAPPED_BUYERS", "low": 100.5, "high": 101.0}
    ob = {"last_price": 100.0, "trap_zones": [trap], "footprint": {"bar_delta_divergence": "BEARISH"}}
    ind = {"vwap": {"session": {"value": 95.0, "stddev": 2.0, "z_at_snapshot": 2.5}}}
    x = d.inputs(T0 + 5 * 60 * NS, ob, ind, [], [101.0], 10.0)
    assert "key_level" in x["trap_confluence"]
    assert x["reversal_tell"] is True  # bearish bar divergence after an upside stretch
    assert x["stop_distance"] >= 8.0
