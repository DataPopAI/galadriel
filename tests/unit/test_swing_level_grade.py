"""Swing level grading (engine/ind/swing_level_grade.py)."""

from __future__ import annotations

from engine.ind.swing_level_grade import grade, grade_levels, summarise


def _d(h: float, lo: float, c: float) -> dict[str, float]:
    return {"h": h, "l": lo, "c": c}


def test_support_held_broke_tested_untested() -> None:
    atr = 10.0
    assert grade("SUPPORT", 95, 100, [_d(110, 99, 104), _d(108, 102, 106)], atr) == "HELD"  # touch, +5 ≥ 0.5 ATR
    assert grade("SUPPORT", 95, 100, [_d(103, 98, 93), _d(94, 88, 90)], atr) == "BROKE"  # two closes below
    assert grade("SUPPORT", 95, 100, [_d(103, 99.5, 101), _d(102, 99, 101)], atr) == "TESTED"
    assert grade("SUPPORT", 95, 100, [_d(120, 110, 115)], atr) == "UNTESTED"


def test_resistance_mirror() -> None:
    assert grade("RESISTANCE", 100, 105, [_d(101, 94, 97)], 10.0) == "HELD"
    assert grade("RESISTANCE", 100, 105, [_d(108, 100, 107), _d(112, 106, 111)], 10.0) == "BROKE"


def test_summary_and_placebo() -> None:
    lv = [{"role": "SUPPORT", "price": 97.5, "low": 95, "high": 100, "strength": "MEDIUM"}]
    rows = grade_levels(lv, [_d(110, 99, 104)], 10.0, last=112.0)
    assert rows[0]["outcome"] == "HELD"
    assert rows[0]["placebo"] in {"HELD", "UNTESTED", "TESTED", "BROKE"}
    s = summarise(rows)
    assert s["hold_rate"] == 100.0
    assert s["levels"] == 1
