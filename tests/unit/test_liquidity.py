"""Liquidity pools, sweeps and failed auctions — the trap-zone sources of Orderbook §6.7.8."""

from __future__ import annotations

from engine.exe.swing import Swing
from engine.ob.levels import TrapZone
from engine.ob.liquidity import ExcursionTracker, LiquidityParams, Pool, liquidity_pools

T = 0.1  # tick
S = 1_000_000_000
M = 60 * S
P = LiquidityParams(
    buffer_atr=0.1,
    buffer_min_pts=2.0,
    min_swing_pts=20.0,
    round_step=100.0,
    sweep_pen_atr=0.1,
    sweep_max_beyond_sec=180.0,
    sweep_rev_atr=0.3,
    sweep_min_vol_pctile=80.0,
    sweep_confirm_bars=2,
    fa_max_min=30.0,
    fa_max_vol_pctile=40.0,
)
ATR = 30.0  # buffer max(3, 2) = 3 pts; penetration >= 3 pts; reversal >= 9 pts


def tk(pts: float) -> int:
    return round(pts / T)


def test_pools_sit_beyond_their_levels_on_the_right_side_of_price() -> None:
    swings = [
        Swing("LOW", 26000.0, 0, 0),
        Swing("HIGH", 26050.0, 1, 1),  # 50 pts from the low: counts
        Swing("LOW", 26040.0, 2, 2),  # 10 pts from the high: too small
    ]
    pools = liquidity_pools(swings, 26120.0, 25950.0, 26030.0, ATR, P, T)
    got = {(x.side, x.level * T, x.source) for x in pools}
    assert ("BUY_SIDE", 26050.0, "SWING_HIGH") in got
    assert ("BUY_SIDE", 26100.0, "ROUND") in got
    assert ("BUY_SIDE", 26120.0, "PDH") in got
    assert ("SELL_SIDE", 26000.0, "ROUND") in got  # the swing low at 26000 merges with the round number
    assert ("SELL_SIDE", 25950.0, "PDL") in got
    assert not any(src == "SWING_LOW" and lvl == 26040.0 for _, lvl, src in got)
    sh = next(x for x in pools if x.source == "SWING_HIGH")
    assert sh.pool_price * T == 26053.0  # level + max(0.1 * 30, 2)
    assert liquidity_pools(swings, None, None, 26030.0, None, P, T) == []  # null ATR: no pools


class Feed:
    """Drives a tracker with prints and completed bars; bar volumes ranked against a fixed sample."""

    def __init__(self, pool: Pool, sample: list[float]) -> None:
        self.tr = ExcursionTracker(P, T)
        self.tr.set_pools([pool])
        self.bar_index: dict[int, int] = {}
        self.bar_vol: dict[int, int] = {}
        self.sample = sorted(sample)
        self.out: list[TrapZone] = []

    def rank(self, v: float) -> float | None:
        return 100.0 * sum(1 for x in self.sample if x <= v) / len(self.sample)

    def bar(self, i: int, prints: list[tuple[float, int, float]], close: float) -> None:
        """prints: (price, qty, seconds into the minute)."""
        bts = i * M
        self.bar_index[bts] = i
        for px, q, sec in prints:
            self.tr.on_print(tk(px), q, bts + int(sec * S), bts)
        self.bar_vol[bts] = sum(q for _, q, _ in prints)
        self.out += self.tr.on_bar_close(bts, tk(close), self.bar_index, ATR, self.bar_vol, self.rank)


POOL_UP = Pool("BUY_SIDE", tk(26050.0), tk(26053.0), "SWING_HIGH")


def test_a_brief_spike_through_the_pool_on_volume_that_reverses_is_a_sweep() -> None:
    f = Feed(POOL_UP, [1000.0] * 9 + [5000.0])
    f.bar(
        0, [(26045, 100, 1), (26060, 4000, 20), (26052, 500, 50), (26043, 100, 55)], close=26043
    )  # 30 s beyond the pool
    assert len(f.out) == 1
    z = f.out[0]
    assert (z.source, z.side) == ("liquidity_sweep", "TRAPPED_BUYERS")
    assert (z.low * T, z.high * T) == (26050.0, 26060.0)  # swept level to the sweep extreme
    assert (POOL_UP.side, POOL_UP.level) in f.tr.consumed


def test_the_reversal_may_come_on_the_next_bar_but_not_later() -> None:
    f = Feed(POOL_UP, [1000.0] * 9 + [5000.0])
    f.bar(0, [(26060, 4000, 10), (26049, 100, 50)], close=26049)  # returned, but only 4 pts below the pool
    assert f.out == []
    f.bar(1, [(26042, 100, 30)], close=26042)  # 11 pts below the pool: reversed
    assert [z.source for z in f.out] == ["liquidity_sweep"]

    g = Feed(POOL_UP, [1000.0] * 9 + [5000.0])
    g.bar(0, [(26060, 4000, 10), (26049, 100, 50)], close=26049)
    g.bar(1, [(26048, 100, 30)], close=26048)
    g.bar(2, [(26030, 100, 30)], close=26030)  # too late
    assert g.out == []


def test_too_long_beyond_the_pool_is_not_a_sweep() -> None:
    f = Feed(POOL_UP, [1000.0] * 9 + [5000.0])
    f.bar(0, [(26060, 4000, 0)], close=26058)
    f.bar(1, [(26059, 100, 0)], close=26059)
    f.bar(2, [(26057, 100, 30)], close=26057)
    f.bar(3, [(26040, 100, 50)], close=26040)  # 230 s beyond the pool
    assert all(z.source != "liquidity_sweep" for z in f.out)


def test_a_slow_thin_excursion_that_returns_is_a_failed_auction() -> None:
    f = Feed(POOL_UP, [400.0, 500.0, 600.0, 700.0, 800.0, 900.0, 1000.0, 1100.0, 1200.0, 1300.0])
    f.bar(0, [(26051, 100, 10)], close=26051)  # beyond the level, not the pool: no sweep possible
    for i in range(1, 6):
        f.bar(i, [(26052, 100, 30)], close=26052)
    f.bar(6, [(26048, 100, 30)], close=26048)  # back inside after ~6 min, ~100 lots/min beyond
    assert [(z.source, z.side) for z in f.out] == [("failed_auction", "TRAPPED_BUYERS")]
    assert (f.out[0].low * T, f.out[0].high * T) == (26050.0, 26052.0)


def test_heavy_volume_beyond_is_not_a_failed_auction_and_acceptance_consumes_the_level() -> None:
    f = Feed(POOL_UP, [100.0] * 10)
    f.bar(0, [(26051, 5000, 10)], close=26051)
    f.bar(1, [(26048, 100, 10)], close=26048)
    assert f.out == []  # interest beyond the level: not a failure

    g = Feed(POOL_UP, [100.0] * 10)
    for i in range(32):
        g.bar(i, [(26051, 10, 10)], close=26051)
    assert (POOL_UP.side, POOL_UP.level) in g.tr.consumed  # 30 min beyond: accepted, a real break
    g.bar(32, [(26040, 10, 10)], close=26040)
    assert g.out == []


def test_downside_mirror_traps_sellers() -> None:
    pool = Pool("SELL_SIDE", tk(26000.0), tk(25997.0), "ROUND")
    f = Feed(pool, [1000.0] * 9 + [5000.0])
    f.bar(0, [(25990, 4000, 5), (26008, 100, 40)], close=26008)
    assert [(z.source, z.side, z.low * T, z.high * T) for z in f.out] == [
        ("liquidity_sweep", "TRAPPED_SELLERS", 25990.0, 26000.0)
    ]
