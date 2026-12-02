"""Indicators §6.7 auction state, opening type and the registry fields ib_range / r1_return / jump_stat."""

from __future__ import annotations

import math
import random

import pytest

from engine.ind.auction import (
    OpenBar,
    OpeningType,
    auction_state,
    early_auction_state,
    efficiency_ratio,
    er_percentile,
    opening_type,
)
from engine.ind.extras import ib_range, jump_critical, jump_flag, jump_stat, lm_window, r1_return

ATR = 6.0  # 1-minute ATR: path floor 0.25·6·30 = 45 pts, net floor 3 pts


def test_er_guards_reproduce_the_dead_feed_table() -> None:
    flat = [25000.0] * 31
    assert efficiency_ratio(flat, 30, ATR, 0.25, 0.5)[0] is None  # frozen
    one_tick = [25000.0] * 30 + [25000.05]
    assert efficiency_ratio(one_tick, 30, ATR, 0.25, 0.5)[0] is None  # was 1.000 unguarded
    two = [25000.0] * 29 + [25000.05, 25000.10]
    assert efficiency_ratio(two, 30, ATR, 0.25, 0.5)[0] is None
    trend = [25000.0 + 1.5 * i for i in range(31)]  # a flawless 45-point trend
    er, net = efficiency_ratio(trend, 30, ATR, 0.25, 0.5)
    assert er == pytest.approx(1.0)
    assert net == pytest.approx(45.0)
    rot = [25000.0 + (4.0 if i % 2 else 0.0) for i in range(31)]  # long path, no net: guard on net
    assert efficiency_ratio(rot, 30, ATR, 0.25, 0.5)[0] is None
    assert efficiency_ratio(trend, 30, None, 0.25, 0.5) == (None, None)  # cold start fails closed


def test_er_percentile_null_propagates() -> None:
    assert er_percentile(None, [0.1] * 60, 20) is None
    assert er_percentile(0.5, [0.1] * 5, 20) is None
    assert er_percentile(0.5, [0.1] * 30 + [0.9] * 30, 20) == pytest.approx(50.0)


def state(**kw: object) -> str:
    base: dict[str, object] = {
        "er": 0.6, "er_p": 80.0, "net": 20.0, "shape": "TREND", "price": 25100.0, "val": 25000.0,
        "vah": 25080.0, "maturity": 0.5, "min_maturity": 0.25, "imbalance_pctile": 65.0,
        "balance_pctile": 35.0, "poc": 25050.0, "pd_poc": 25010.0, "lvn_decision_price": None,
    }  # fmt: skip
    base.update(kw)
    return auction_state(**base).state  # type: ignore[arg-type]


def test_auction_state_machine() -> None:
    assert state() == "IMBALANCE_UP"
    assert state(net=-20.0, shape="b", price=24990.0) == "IMBALANCE_DOWN"
    assert state(er_p=20.0, shape="D", price=25040.0) == "BALANCE"
    assert state(shape="B", lvn_decision_price=25040.0) == "TRANSITION"
    assert state(er_p=50.0) == "UNDEFINED"  # the deliberate middle
    assert state(maturity=0.2) == "UNDEFINED"
    assert state(er_p=None) == "UNDEFINED"
    s = auction_state(0.6, 80.0, 20.0, "B", 25100.0, 25000.0, 25080.0, 0.5, 0.25, 65.0, 35.0, 25050.0, 25010.0, 25040.0)
    assert (s.lvn_decision_price, s.value_migration_pts, s.state_source) == (25040.0, 40.0, "TODAY_PROFILE")


def bars(path: list[tuple[float, float, float]]) -> list[OpenBar]:
    return [OpenBar(i, h, low, c) for i, (h, low, c) in enumerate(path)]


OPEN = 25000.0
A = 5.0  # prior 1-min ATR: drive 30, probe 10, tol 2.5


def ot(path: list[tuple[float, float, float]], price: float = 25000.0, levels: tuple[float, ...] = ()) -> OpeningType:
    r = opening_type(bars(path), OPEN, A, 30, 6.0, 2.0, 0.5, 5, 2, levels, 5.0, price, 24980.0, 25020.0)
    assert r is not None
    return r


def test_opening_types() -> None:
    drive = [(OPEN + 1 + i * 1.2, OPEN - 1 if i < 3 else OPEN + i * 1.2 - 2, OPEN + i * 1.2) for i in range(30)]
    assert ot(drive) == OpeningType("OPEN_DRIVE", "UP")
    down = [(OPEN + 1 if i < 3 else OPEN - i * 1.2 + 2, OPEN - 1 - i * 1.2, OPEN - i * 1.2) for i in range(30)]
    assert ot(down) == OpeningType("OPEN_DRIVE", "DOWN")
    # probe down 12 to a prior level at 24988, reject, then drive up 32 without recrossing OPEN
    td = [(OPEN, OPEN - 4 * i, OPEN - 4 * i) for i in range(4)] + [
        (OPEN - 12 + 4 * j, OPEN - 13 + 4 * j, OPEN - 12 + 4 * j) for j in range(1, 12)
    ]
    td += [(OPEN + 32, OPEN + 28, OPEN + 30)] * (30 - len(td))
    assert ot(td, levels=(24988.0,)) == OpeningType("OPEN_TEST_DRIVE", "UP")
    assert ot(td).kind != "OPEN_TEST_DRIVE"  # no prior level at the probe: not a test
    rr = [(OPEN + 11, OPEN, OPEN + 10)] * 5 + [(OPEN + 10, OPEN - 12, OPEN - 11)] * 25
    assert ot(rr).kind == "OPEN_REJECTION_REVERSE"
    auc = [(OPEN + 3, OPEN - 3, OPEN + (2 if i % 4 < 2 else -2)) for i in range(30)]
    assert ot(auc).kind == "OPEN_AUCTION"
    assert ot(auc, price=25030.0).kind == "INDETERMINATE"  # outside prior value
    assert opening_type(bars(auc[:20]), OPEN, A, 30, 6, 2, 0.5, 5, 2, (), 5, OPEN, 24980.0, 25020.0) is None
    assert opening_type(bars(auc), OPEN, None, 30, 6, 2, 0.5, 5, 2, (), 5, OPEN, 24980.0, 25020.0) == OpeningType(
        "INDETERMINATE", None
    )


def test_early_state_has_imbalance_down() -> None:
    dn = OpeningType("OPEN_DRIVE", "DOWN")
    s = early_auction_state(dn, 0.7, 80.0, 24970.0, 24980.0, 25020.0, 65.0, 10.0, None, 0.1)
    assert (s.state, s.state_source, s.flags) == ("IMBALANCE_DOWN", "PRIOR_PROFILE", ("EARLY_SESSION",))
    assert early_auction_state(dn, 0.7, 70.0, 24970.0, 24980.0, 25020.0, 65.0, 10.0, None, 0.1).state == "UNDEFINED"
    up = OpeningType("OPEN_TEST_DRIVE", "UP")
    assert early_auction_state(up, 0.7, 76.0, 25030.0, 24980.0, 25020.0, 65.0, 10.0, None, 0.1).state == "IMBALANCE_UP"
    auc = OpeningType("OPEN_AUCTION", None)
    assert early_auction_state(auc, 0.1, 10.0, 25000.0, 24980.0, 25020.0, 65.0, 10.0, None, 0.1).state == "BALANCE"
    rr = OpeningType("OPEN_REJECTION_REVERSE", None)
    assert early_auction_state(rr, None, None, 25000.0, 24980.0, 25020.0, 65.0, 10.0, None, 0.1).state == "TRANSITION"
    assert early_auction_state(None, None, None, 25000.0, 24980.0, 25020.0, 65.0, 10.0, None, 0.1).state == "UNDEFINED"


def test_ib_and_r1() -> None:
    b = [(i, 25000.0 + i, 24990.0 - (i % 7)) for i in range(59)]
    assert ib_range(b, 60) is None  # 10:14 bar not closed yet
    b.append((59, 25010.0, 24985.0))
    b.append((60, 25200.0, 24800.0))  # after the IB: ignored
    assert ib_range(b, 60) == (25058.0, 24984.0)
    r1, sig = r1_return(25000.0, 25125.0, [0.001, -0.002, 0.003], 3)
    assert r1 == pytest.approx(0.005)
    assert sig == pytest.approx(0.0025166, abs=1e-6)
    assert r1_return(None, 25125.0, [], 3) == (None, None)


def test_jump_stat_detects_a_planted_jump_and_not_noise() -> None:
    rng = random.Random(3)
    n = 385
    k = lm_window(n)
    assert k == 312
    rets = [rng.gauss(0, 0.0002) for _ in range(k + 200)]
    alpha = 0.01
    flags = [jump_flag(jump_stat(rets[: i + 1], k), n, alpha) for i in range(k, len(rets))]
    assert sum(1 for f in flags if f) <= 2  # ~no false jumps at the 1% max-statistic level
    rets.append(0.004)  # a 20-sigma move
    assert jump_flag(jump_stat(rets, k), n, alpha) is True
    assert jump_stat(rets[:10], k) is None
    cn, sn = jump_critical(n)
    assert cn > 0
    assert sn > 0
    assert math.isfinite(cn)
