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
