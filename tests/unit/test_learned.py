"""D / E (owner 2026-12-06): built now, shadow only until the PAPER month ends."""

from __future__ import annotations

import datetime as dt
import json
import random
from pathlib import Path
from typing import Any

import pytest

from engine.strat import learned as ln


def trade(i: int, win: bool, regime: str = "BALANCE", strategy: str = "sweep_reversal") -> dict[str, Any]:
    entry, stop = 100.0, 90.0
    return {"strategy": strategy, "side": "CE", "regime": regime, "archetype": "REVERSAL",
            "ts": f"2026-12-04T{10 + i % 5:02d}:00:00+05:30", "reward_risk": 1.5 + (0.8 if win else 0.0),
            "room_pts": 60.0 if win else 10.0, "points_to_target": 20.0, "level_score": 6.0 if win else 2.0,
            "evidence": ["x"], "vwap_z": -2.5, "spread_pct": 0.5, "entry_premium": entry, "stop_premium": stop,
            "exit_premium": 115.0 if win else 91.0, "status": "TARGET" if win else "STOP",
            "pnl_net": 900.0 if win else -650.0}  # fmt: skip


def test_meta_model_learns_which_context_wins() -> None:
    rnd = random.Random(7)
    items = [trade(i, rnd.random() < 0.5) for i in range(200)]
    m = ln.fit_meta(items)
    assert m is not None
    assert m["n"] == 200
    good, bad = trade(0, True), trade(0, False)
    pg, pb = ln.predict(m, good), ln.predict(m, bad)
    assert pg is not None
    assert pb is not None
    assert pg > 0.8
    assert pb < 0.2


def test_strategy_weights_are_shrunk() -> None:
    w = ln.strategy_weights([trade(0, True)] + [trade(1, False, "IMBALANCE_UP")] * 30)
    assert w["sweep_reversal|BALANCE"]["n"] == 1
    assert w["sweep_reversal|BALANCE"]["w"] < w["sweep_reversal|BALANCE"]["mean_r"]  # one lucky trade ≠ edge
    assert w["sweep_reversal|IMBALANCE_UP"]["w"] < 0


def test_shadow_until_the_paper_month_ends(tmp_path: Path) -> None:
    rnd = random.Random(3)
    items = [trade(i, rnd.random() < 0.5) for i in range(150)] + [trade(1, False, "IMBALANCE_UP")] * 30
    doc = {"trades": len(items), "meta": ln.fit_meta(items), "weights": ln.strategy_weights(items)}
    p = tmp_path / "learned.json"
    p.write_text(json.dumps(doc))
    lr = ln.Learned(p)
    bad = trade(0, False, "IMBALANCE_UP")
    before = lr.score(bad, dt.date(2026, 12, 7))
    assert before[0] is not None
    # owner 2026-12-12 21:05: nothing in shadow — with enough labelled trades it gates on any date
    assert before[2] == "STRATEGY_NEGATIVE_IN_REGIME"
    after = lr.score(bad, ln.ACTIVE_FROM)
    assert after[2] == "STRATEGY_NEGATIVE_IN_REGIME"
    assert lr.score(trade(0, False), ln.ACTIVE_FROM)[2] == "META_P_BELOW_MIN"
    assert lr.score(trade(0, True), ln.ACTIVE_FROM)[2] is None


def test_too_few_trades_stays_off(tmp_path: Path) -> None:
    p = tmp_path / "learned.json"
    p.write_text(json.dumps({"trades": 12, "meta": None, "weights": {}}))
    assert not ln.Learned(p).active(dt.date(2027, 6, 1))


def test_refit_reads_every_closed_trade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    from engine.plumbing.opportunities import write_signals

    write_signals("2026-12-04", [{**trade(i, i % 2 == 0), "kind": "SIGNAL"} for i in range(30)], "REPLAY")
    doc = ln.refit(dt.date(2026, 12, 6))
    assert doc["trades"] == 30
    assert doc["meta"] is not None
    assert json.loads(ln.models_path().read_text())["trades"] == 30
