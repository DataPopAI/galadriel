"""Phase 10.6 — journal templates (Memory §4.5B) and the WAL-backed writer."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from engine.exe import journal as j
from engine.plumbing.wal import Wal, read_wal

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def test_templates_reproduce_the_spec_examples() -> None:
    assert j.desc_entry(
        25500,
        "CE",
        2,
        148.05,
        "Absorption at naked POC 25,420 confirmed over 2 bars",
        "IMBALANCE_UP",
        0.76,
        0.41,
        25372,
        121.40,
    ) == (
        "Bought 25500 CE ×2 at ₹148.05. Absorption at naked POC 25,420 confirmed over 2 bars; auction "
        "IMBALANCE_UP; ECS 0.76, EV +0.41R. Stop 25,372 (₹121.40)."
    )
    assert j.desc_halve(134.70, 1.3, 0.62, 25451) == (
        "Stop halved to ₹134.70: +1.3R, TCS 0.62, new swing low confirmed at 25,451."
    )
    assert j.desc_scale_out(1, 2, 201.35, 2.0) == (
        "Sold 1 of 2 lots at ₹201.35 at +2.0R. Stop on the remaining lot unchanged; runner trail active."
    )
    assert j.desc_runner(25570, 2.5, 4.0) == "Runner trail to Nifty 25,570 (k 2.5 at +4R open)."
    assert j.desc_exit(1, 228.0, "Runner trail hit — 1-min close 25,566 below trail 25,570", 2.5, 8661.25, 2) == (
        "Sold 1 lot at ₹228.00. Runner trail hit — 1-min close 25,566 below trail 25,570. Trade of both lots: "
        "+2.5R gross, +₹8,661.25 before costs."
    )
    assert j.inr(-1234567.5) == "−₹12,34,567.50"


def test_trade_result_uses_every_fill() -> None:
    r = j.trade_result([(1, 148.0), (1, 150.0)], [(1, 201.35), (1, 228.0)], 65, 130.0, 1700.0)
    assert r["gross_pnl"] == pytest.approx((201.35 + 228.0 - 298.0) * 65)
    gross = (201.35 + 228.0 - 298.0) * 65
    assert r["net_pnl"] == pytest.approx(gross - 130.0)
    assert r["r_multiple"] == pytest.approx((gross - 130.0) / 3400.0, abs=1e-4)
    with pytest.raises(ValueError, match="exactly"):
        j.trade_result([(2, 1.0)], [(1, 1.0)], 65, 0.0, 1.0)


def test_writer_orders_records_and_numbers_events(tmp_path: Path) -> None:
    wal = Wal(tmp_path, "2026-12-03")
    jr = j.Journal(wal, "cfg123")
    t0 = dt.datetime(2026, 12, 3, 10, 5, tzinfo=IST)
    trade = {"trade_id": "T1", "mode": "PAPER", "fill_model": "PAPER_V1", "entry_ts": t0, "entry_price": 148.05,
             "lots": 2, "stop_underlying": 25372.0, "target_t1": 25560.0}  # fmt: skip
    jr.entry(trade, {"entry_reason": "absorption", "scores_entry": {}, "regime_entry": {}}, "Bought …")
    jr.stop("T1", "PAPER", t0, 25380.0, "Stop halved …")
    jr.scale_out("T1", "PAPER", t0, 1, 201.35, "Sold 1 of 2 …")
    jr.exit("T1", "PAPER", t0, 1, 228.0, "RUNNER_TRAIL", {"gross_pnl": 1.0}, "Sold 1 lot …")
    recs = list(read_wal(wal.path))
    assert [r.table for r in recs] == ["trade_log", "trade_reasons", "trade_events", "trade_events", "trade_events",
                                       "trade_events", "trade_log_close"]  # fmt: skip
    assert [r.row["seq"] for r in recs if r.table == "trade_events"] == [1, 2, 3, 4]
    assert recs[0].row["config_hash"] == "cfg123"
    with pytest.raises(ValueError, match="fill_model"):
        jr.entry({**trade, "trade_id": "T2", "fill_model": None}, {}, "x")
    with pytest.raises(ValueError, match="short description"):
        jr.stop("T1", "PAPER", t0, 1.0, "")
