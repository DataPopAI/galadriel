"""The watchlist's S / R letters (engine/ind/sr_touch.py, owner 2026-12-28)."""

from __future__ import annotations

from pathlib import Path

from engine.ind.sr_touch import SRTouch, read_flags

LV = [
    {"role": "SUPPORT", "price": 4205.87, "low": 4203.0, "high": 4208.0, "label": "S2"},
    {"role": "SUPPORT", "price": 4130.63, "low": 4128.0, "high": 4133.0, "label": "S1"},
    {"role": "RESISTANCE", "price": 4238.82, "low": 4236.0, "high": 4241.0, "label": "R3"},
    {"role": "RESISTANCE", "price": 4263.90, "low": 4262.0, "high": 4266.0, "label": "R2"},
]
ATR = 60.0  # tol = 9


def test_no_letter_until_a_level_is_met() -> None:
    t = SRTouch()
    assert t.update("LT", 4222.0, LV, ATR, now=0) is None


def test_support_touch_holds_until_resistance_is_met(tmp_path: Path) -> None:
    t = SRTouch(tmp_path / "sr.json")
    f = t.update("LT", 4214.0, LV, ATR, now=0)  # 6 above S2's zone: near
    assert f is not None
    assert f["flag"] == "S"
    assert f["how"] == "near"
    assert t.update("LT", 4222.0, LV, ATR, now=10)["flag"] == "S"  # type: ignore[index]  # mid-range: held
    assert t.update("LT", 4205.0, LV, ATR, now=100)["flag"] == "S"  # type: ignore[index]  # again: still S
    r = t.update("LT", 4232.0, LV, ATR, now=200)  # 4 below R3's zone
    assert r is not None
    assert r["flag"] == "R"
    assert read_flags(tmp_path / "sr.json")["LT"]["flag"] == "R"  # saved on the change
    assert SRTouch(tmp_path / "sr.json").flags["LT"]["flag"] == "R"  # survives a restart


def test_a_cross_counts_even_when_no_sample_lands_near() -> None:
    t = SRTouch()
    t.update("LT", 4250.0, LV, ATR, now=0)  # between R3 and R2, 9 from R3's zone high: near R3 → R
    t2 = SRTouch()
    t2.update("LT", 4225.0, LV, 1.0, now=0)  # tiny ATR: nothing near
    f = t2.update("LT", 4300.0, LV, 1.0, now=1)  # gapped through R3 and R2
    assert f is not None
    assert f["flag"] == "R"
    assert f["how"] == "cross"
    g = t2.update("LT", 4100.0, LV, 1.0, now=2)  # gapped down through every support
    assert g is not None
    assert g["flag"] == "S"


def test_the_nearer_level_decides() -> None:
    narrow = [
        {"role": "SUPPORT", "price": 100.0, "low": 99.8, "high": 100.2},
        {"role": "RESISTANCE", "price": 101.0, "low": 100.8, "high": 101.2},
    ]
    t = SRTouch()
    assert t.update("X", 100.7, narrow, 10.0, now=0)["flag"] == "R"  # type: ignore[index]
