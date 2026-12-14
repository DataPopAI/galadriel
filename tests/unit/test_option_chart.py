"""Options chart panel (owner 2026-12-14 02:28): the contracts used that day and their real 1-minute candles."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from engine.plumbing.clock import IST
from engine.plumbing.option_chart import candles, contracts, parse_history

SYM = "NSE:NIFTY26D1526100CE"
DAY = "2026-12-14"


def resp(n: int = 3, base: float = 100.0) -> dict[str, Any]:
    t0 = int(dt.datetime(2026, 12, 14, 9, 15, tzinfo=IST).timestamp())
    return {"s": "ok", "candles": [[t0 + 60 * i, base + i, base + i + 2, base + i - 1, base + i + 1, 650 * (i + 1)]
                                   for i in range(n)]}  # fmt: skip


def test_parse_history_is_the_fyers_candle_verbatim() -> None:
    c = parse_history(resp())
    assert c[0] == {"t": "2026-12-14T09:15:00+05:30", "o": 100.0, "h": 102.0, "l": 99.0, "c": 101.0, "v": 650.0}
    assert len(c) == 3


def test_candles_come_from_fyers_and_are_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    calls: list[str] = []

    def fetch(sym: str, d: dt.date) -> dict[str, Any]:
        calls.append(sym)
        return resp()

    now = dt.datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    b = candles(SYM, DAY, fetch, now)
    assert b["source"] == "FYERS_HISTORY"
    assert len(b["candles"]) == 3
    candles(SYM, DAY, fetch, now)  # within the live TTL: served from the cache
    assert len(calls) == 1
    after = dt.datetime(2026, 12, 15, 10, 0, tzinfo=IST)  # a closed session: never re-fetched
    assert candles(SYM, DAY, fetch, after)["candles"]
    assert len(calls) == 1
    assert candles("NSE:RELIANCE-EQ", DAY, fetch, now)["error"]


def test_no_fyers_candles_falls_back_to_recorded_ticks_labelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    b = candles(SYM, "2026-12-08", lambda s, d: {"s": "error", "message": "no data"},
                dt.datetime(2026, 12, 14, 10, 0, tzinfo=IST))  # fmt: skip
    assert b["source"] == "RECORDED_TICKS"
    assert b["fyers_error"] == "no data"
    assert b["candles"] == []  # nothing recorded here → nothing invented


def test_contracts_list_trades_first_with_markers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    sig = tmp_path / "signals"
    sig.mkdir()
    (sig / f"{DAY}.json").write_text(json.dumps([
        {"kind": "SIGNAL", "source": "REPLAY", "symbol": "NSE:NIFTY26D1526000PE", "strike": 26000, "side": "PE",
         "expiry": "2026-12-15", "entry_premium": 120.0, "stop_premium": 90.0, "target_premium": 170.0,
         "ts": f"{DAY}T10:00:00+05:30", "status": "TARGET", "exit_premium": 171.0, "pnl_net": 3200.0}]))  # fmt: skip
    jr = tmp_path / "agents"
    jr.mkdir()
    (jr / "agents_journal.jsonl").write_text(json.dumps({
        "ts": f"{DAY}T09:35:00+05:30", "event": "FILL_BUY", "symbol": SYM, "strike": 26100, "side": "CE",
        "expiry": "2026-12-15", "entry": 101.0, "stop": 80.0, "target": 140.0, "strategy": "orb_15m_confirmed",
        "lots": 1}) + "\n")  # fmt: skip
    ledger = [{"day": DAY, "symbol": "NSE:NIFTY26D1526200CE", "strike": 26200, "side": "CE", "expiry": "2026-12-15",
               "ts": f"{DAY}T11:00:00+05:30", "strategy": "x", "pipeline_verdict": "TO_RISK"},
              {"day": DAY, "symbol": "NSE:NIFTY26D1526300CE", "strike": 26300, "side": "CE", "expiry": "2026-12-15",
               "ts": f"{DAY}T11:00:00+05:30", "strategy": "y", "pipeline_verdict": "NOT_SELECTED"}]  # fmt: skip
    cs = contracts(DAY, ledger)
    assert [c["symbol"] for c in cs] == [SYM, "NSE:NIFTY26D1526000PE", "NSE:NIFTY26D1526200CE"]
    assert cs[0]["label"] == "Nifty 15 Dec 26 26100 CE"
    assert cs[0]["roles"] == ["PAPER"]
    t = cs[0]["trades"][0]
    assert (t["entry"], t["stop"], t["target"]) == (101.0, 80.0, 140.0)
    assert cs[1]["trades"][0]["exit"] == 171.0
    assert cs[2]["roles"] == ["CANDIDATE"]


def test_simulated_trades_are_never_listed_and_only_selected_candidates_are(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner 2026-12-14 10:29: no simulation results — the list is paper / live / replay trades + selected."""
    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    sig = tmp_path / "signals"
    sig.mkdir()
    (sig / f"{DAY}.json").write_text(json.dumps([
        {"kind": "SIGNAL", "source": "LIVE_SIM", "symbol": "NSE:NIFTY26D1525900PE", "strike": 25900, "side": "PE",
         "entry_premium": 110.0},
        {"kind": "SIGNAL", "source": "REPLAY", "symbol": "NSE:NIFTY26D1526000PE", "strike": 26000, "side": "PE",
         "entry_premium": 150.0}]))  # fmt: skip
    ledger = [{"day": DAY, "symbol": "NSE:NIFTY26D1526100PE", "strike": 26100, "side": "PE",
               "pipeline_verdict": "NOT_SELECTED"},
              {"day": DAY, "symbol": "NSE:NIFTY26D1526150PE", "strike": 26150, "side": "PE",
               "pipeline_verdict": "RISK_REJECT"}]  # fmt: skip
    cs = contracts(DAY, ledger)
    assert [(c["symbol"], c["roles"]) for c in cs] == [("NSE:NIFTY26D1526000PE", ["REPLAY"]),
                                                       ("NSE:NIFTY26D1526150PE", ["CANDIDATE"])]  # fmt: skip
