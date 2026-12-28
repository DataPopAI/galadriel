"""The watchlist's CE / PE strength marks (engine/opt/premium_bias.py, owner 2026-12-28)."""

from __future__ import annotations

import datetime as dt

from engine.opt.premium_bias import premium_bias, side_change

TODAY = dt.date(2026, 12, 28)


def _strikes(ce_ch: float, pe_ch: float) -> list[dict[str, float]]:
    """Strikes 900–1100; every call's premium changed by ``ce_ch`` %, every put's by ``pe_ch`` %."""
    out = []
    for k in range(900, 1110, 10):
        ce = max(1.0, 1000 - k) + 20
        pe = max(1.0, k - 1000) + 20
        out.append({"strike": float(k), "ce_ltp": ce, "ce_ltpch": ce - ce / (1 + ce_ch / 100),
                    "pe_ltp": pe, "pe_ltpch": pe - pe / (1 + pe_ch / 100)})  # fmt: skip
    return out


def test_side_change_is_the_premium_sum_against_yesterday() -> None:
    c = side_change(_strikes(-30, 10), 1000.0, "ce")
    assert c["legs"] == 11
    assert abs(c["pct"] + 30) < 0.01


def test_calls_decaying_makes_puts_strong() -> None:
    b = premium_bias([{"expiry": "2027-01-25", "spot": 1000.0, "strikes": _strikes(-30, 10)}], TODAY)
    assert b is not None
    assert b["strong"] == "PE"
    assert b["diff"] < 0


def test_puts_decaying_makes_calls_strong_and_a_small_gap_is_balanced() -> None:
    b = premium_bias([{"expiry": "2027-01-25", "spot": 1000.0, "strikes": _strikes(12, -25)}], TODAY)
    assert b is not None
    assert b["strong"] == "CE"
    flat = premium_bias([{"expiry": "2027-01-25", "spot": 1000.0, "strikes": _strikes(-8, -6)}], TODAY)
    assert flat is not None
    assert flat["strong"] is None  # 2 pp apart: balanced


def test_the_expiring_month_is_skipped_for_the_next() -> None:
    snaps = [{"expiry": "2026-12-29", "spot": 1000.0, "strikes": _strikes(-50, 50)},
             {"expiry": "2027-01-25", "spot": 1000.0, "strikes": _strikes(20, -20)}]  # fmt: skip
    b = premium_bias(snaps, TODAY)
    assert b is not None
    assert b["expiry"] == "2027-01-25"
    assert b["strong"] == "CE"


def test_bias_all_reads_the_live_chain_files(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import json
    import time

    from engine.plumbing.swing_view import bias_all, read_bias

    (tmp_path / "swing").mkdir()
    exp = {"expiry": "25-01-2027", "spot": 1000.0, "strikes": _strikes(-30, 10), "ns": int(time.time() * 1e9)}
    (tmp_path / "swing" / "chain_X.json").write_text(json.dumps({"expiries": {"25-01-2027": exp}, "ts": time.time()}))
    out = bias_all(tmp_path, ["X", "MISSING"])
    assert out["X"]["strong"] == "PE"
    assert read_bias(tmp_path)["X"]["strong"] == "PE"
