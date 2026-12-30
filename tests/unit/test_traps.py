"""Buyer / seller traps from the footprint (engine/ob/traps.py, owner 2026-12-30)."""

from __future__ import annotations

from typing import Any

from engine.ob.traps import bar_trap, footprint, mark_traps


def _fp(rows: list[tuple[float, float, float]]) -> dict[float, list[float]]:
    return footprint([[[p, s, b, 0] for p, s, b in rows]])


BUYER_FP = _fp([(100.0, 50, 40), (100.5, 40, 60), (101.0, 30, 50), (101.5, 20, 300), (102.0, 10, 260)])
SELLER_FP = _fp([(100.0, 280, 20), (100.5, 310, 10), (101.0, 40, 30), (101.5, 50, 40), (102.0, 40, 60)])


def test_buyer_trap_needs_buying_at_the_top_and_a_weak_close() -> None:
    t = bar_trap(BUYER_FP, 101.0, 102.0, 100.0, 100.6)
    assert t is not None
    assert t["kind"] == "BUYER"
    assert "trapped" in t["why"]
    assert bar_trap(BUYER_FP, 101.0, 102.0, 100.0, 101.8) is None  # closed strong: the buyers won


def test_seller_trap_is_the_mirror() -> None:
    t = bar_trap(SELLER_FP, 101.0, 102.0, 100.0, 101.6)
    assert t is not None
    assert t["kind"] == "SELLER"
    assert bar_trap(SELLER_FP, 101.0, 102.0, 100.0, 100.2) is None


def _bar(o: float, h: float, lo: float, c: float) -> dict[str, Any]:
    return {"t": "x", "o": o, "h": h, "l": lo, "c": c, "v": 1000}


def test_confirmation_cancels_when_the_next_bar_escapes() -> None:
    plain = _fp([(100.0, 60, 60), (101.0, 60, 60), (102.0, 60, 60)])
    bars = [
        _bar(101, 102, 100, 100.6),
        _bar(100.6, 101.5, 100.1, 100.9),
        _bar(101, 102, 100, 101),
        _bar(100.6, 102.5, 100.2, 102.4),
    ]
    fps = [BUYER_FP, plain, BUYER_FP, plain]
    n = mark_traps(bars, fps, forming=-1)
    assert n == 1
    assert bars[0]["trap"]["kind"] == "BUYER"
    assert bars[0]["trap"]["confirmed"] is True
    assert "trap" not in bars[2]  # the next bar broke its high: the buyers escaped


def test_the_forming_bar_is_never_marked_and_its_predecessor_is_provisional() -> None:
    plain = _fp([(100.0, 60, 60), (101.0, 60, 60), (102.0, 60, 60)])
    bars = [_bar(101, 102, 100, 101), _bar(101, 102, 100, 100.6), _bar(100.6, 101.0, 100.4, 100.8)]
    fps = [plain, BUYER_FP, BUYER_FP]
    mark_traps(bars, fps, forming=2)
    assert bars[1]["trap"]["confirmed"] is False
    assert "trap" not in bars[2]


def test_failed_breakout_across_bars_like_jiofin() -> None:
    """JIOFIN 30 Dec: buyers lifting offers at the top of the 09:15 bar (it closed in its upper half: no single-bar
    trap); 09:30 held, 09:45 closed below 09:15's midpoint with no new high — those buyers are trapped."""
    top_buying = _fp([(203.1, 300, 250), (203.6, 250, 250), (204.2, 150, 250), (205.6, 60, 420)])
    plain = _fp([(203.2, 200, 200), (203.6, 200, 200), (204.0, 200, 200)])
    bars = [{"t": "2026-12-30T09:15:00+05:30", "o": 202.5, "h": 204.85, "l": 202.14, "c": 203.93, "v": 1},
            {"t": "2026-12-30T09:30:00+05:30", "o": 203.8, "h": 203.95, "l": 203.37, "c": 203.79, "v": 1},
            {"t": "2026-12-30T09:45:00+05:30", "o": 203.76, "h": 204.1, "l": 203.2, "c": 203.21, "v": 1},
            {"t": "2026-12-30T10:00:00+05:30", "o": 203.21, "h": 203.33, "l": 202.68, "c": 202.78, "v": 1}]  # fmt: skip
    mark_traps(bars, [top_buying, plain, plain, plain], forming=-1)
    t = bars[0].get("trap")  # the 09:15 peak's buyers: 09:30 stayed above its midpoint, 09:45 closed below it
    assert t is not None
    assert t["kind"] == "BUYER"
    assert t["pattern"] == "failed breakout"
    assert "09:45" in t["why"]


def test_no_failed_breakout_when_price_makes_a_new_high_first() -> None:
    top_buying = _fp([(100.0, 300, 250), (100.5, 200, 200), (101.0, 60, 420)])
    plain = _fp([(100.0, 200, 200), (101.0, 200, 200)])
    bars = [_bar(100, 101, 99.5, 100.9), _bar(100.9, 101.5, 100.2, 100.3), _bar(100.3, 100.5, 99.0, 99.2)]
    mark_traps(bars, [top_buying, plain, plain], forming=-1)
    assert "trap" not in bars[0]  # the next bar traded above its high: they got out


def test_a_small_candle_gets_its_t_too() -> None:
    # owner 2026-12-30: a trap on a narrow 15-minute candle (here a third of the others' range) is still marked
    plain = _fp([(100.0, 60, 60), (103.0, 60, 60), (106.0, 60, 60)])
    bars = [
        _bar(103, 106, 100, 103),
        _bar(103, 106, 100, 104),
        _bar(101, 102, 100, 100.6),
        _bar(100.6, 101.5, 99.5, 100),
    ]
    mark_traps(bars, [plain, plain, BUYER_FP, plain], forming=-1)
    assert bars[2]["trap"]["kind"] == "BUYER"
    assert bars[2]["trap"]["confirmed"] is True
