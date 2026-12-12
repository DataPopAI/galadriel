"""The scored veto (agents/veto.py): exact Beta tail, ledger join to the code simulation, verdicts, calibration,
and the orchestrator's shadow wiring (ABSOLUTE changes nothing)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from agents.strategist import validate_setup
from agents.veto import MIN_N, VetoLedger, beta_cdf, normalize_code

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
T0 = dt.datetime(2026, 12, 14, 10, 0, tzinfo=IST)


def test_beta_cdf_exact() -> None:
    assert abs(beta_cdf(0.5, 1, 1) - 0.5) < 1e-12
    assert abs(beta_cdf(0.3, 2, 1) - 0.09) < 1e-12  # Beta(2,1): F = x²
    assert abs(beta_cdf(0.3, 1, 2) - (1 - 0.7**2)) < 1e-12  # Beta(1,2): F = 1 − (1−x)²
    assert beta_cdf(0.0, 3, 4) == 0.0
    assert beta_cdf(1.0, 3, 4) == 1.0


def _ledger(tmp: Path, code: str, wins: int, losses: int, *, win: float = 900.0, loss: float = -600.0) -> VetoLedger:
    v = VetoLedger(tmp / "veto.json")
    sig = []
    for i in range(wins + losses):
        t = T0 + dt.timedelta(minutes=10 * i)
        v.record(t, "VETO", f"s{i}", "CE", f"s{i}|CE|25500", code, 40.0)
        sig.append({"kind": "SIGNAL", "strategy": f"s{i}", "signal_ts": (t - dt.timedelta(seconds=20)).isoformat(),
                    "status": "CLOSED", "pnl_net": win if i < wins else loss})  # fmt: skip
    assert v.resolve(sig) == wins + losses
    return v


def test_join_breakeven_and_verdicts(tmp_path: Path) -> None:
    v = _ledger(tmp_path, "FLOW_AGAINST", 16, 4)
    assert abs(v.p_be() - 900 / 1500) < 1e-9  # W̄/(W̄+L̄) = 0.6
    sc = v.scores()["by_code"]["FLOW_AGAINST"]
    assert sc["n"] == MIN_N
    assert sc["verdict"] == "HARMFUL"  # refused 16 winners of 20: the veto costs money
    assert sc["veto_value"] == -(16 * 900 - 4 * 600)
    v2 = _ledger(tmp_path / "b", "ABSORPTION_AGAINST", 3, 17)
    assert v2.verdict("ABSORPTION_AGAINST") == "EARNED"
    v3 = _ledger(tmp_path / "c", "FLOW_AGAINST", 15, 4)  # n = 19 < MIN_N
    assert v3.verdict("FLOW_AGAINST") == "UNPROVEN"
    v4 = _ledger(tmp_path / "d", "DATA_DOUBT", 18, 2)
    assert v4.verdict("DATA_DOUBT") == "UNPROVEN"  # never overruled, however it scores
    assert VetoLedger(tmp_path / "veto.json").scores()["resolved"] == 20  # persisted


def test_one_record_per_opportunity_and_no_match_outside_window(tmp_path: Path) -> None:
    v = VetoLedger(None)
    v.record(T0, "VETO", "sweep", "CE", "sweep|CE|25500", "NO_ROOM", 50.0)
    v.record(T0 + dt.timedelta(seconds=45), "VETO", "sweep", "CE", "sweep|CE|25500", "NO_ROOM", 50.0)
    assert len(v.rows) == 1
    assert v.rows[0]["cycles"] == 2
    far = {"kind": "SIGNAL", "strategy": "sweep", "signal_ts": (T0 + dt.timedelta(minutes=9)).isoformat(),
           "status": "CLOSED", "pnl_net": 100.0}  # fmt: skip
    assert v.resolve([far, {**far, "status": "OPEN"}]) == 0


def test_brier_calibration(tmp_path: Path) -> None:
    v = _ledger(tmp_path, "OTHER", 2, 2)  # confidence 40 on every record
    c = v.calibration()
    assert c["n"] == 4
    assert abs(c["brier"] - (2 * 0.36 + 2 * 0.16) / 4) < 1e-4
    assert c["brier_ref"] == 0.25


def test_validate_setup_keeps_reason_code_and_raw_confidence() -> None:
    plans = [{"strategy": "sweep", "side": "CE"}]
    r = validate_setup({"setup_valid": False, "strategy": "sweep", "direction": "LONG", "confidence": 48,
                        "veto_reason_code": "flow against"}, plans)  # fmt: skip
    assert r["veto_reason_code"] == "FLOW_AGAINST"
    assert r["raw_confidence"] == 48
    assert r["confidence"] == 0.0
    assert normalize_code("smart money") == "OTHER"
    ok = validate_setup({"setup_valid": True, "strategy": "sweep", "direction": "LONG", "confidence": 70}, plans)
    assert ok["veto_reason_code"] is None


def test_orchestrator_scores_but_absolute_mode_changes_nothing(tmp_path: Path) -> None:
    from tests.unit.test_agents import runtime

    rt = runtime(tmp_path)
    o = rt.orch
    assert o.s.veto_mode == "ABSOLUTE"
    o.veto = _ledger(tmp_path / "l", "FLOW_AGAINST", 16, 4)
    live = [{"strategy": "sweep", "side": "CE", "level_price": 25500.0}]
    setup: dict[str, Any] = {"setup_valid": False, "strategy": "sweep", "veto_reason_code": "FLOW_AGAINST",
                             "raw_confidence": 45.0, "status": "SUCCESS"}  # fmt: skip
    sv = o._score_veto(T0 + dt.timedelta(hours=3), setup, live)
    assert sv["verdict"] == "HARMFUL"
    assert sv["overrule"] is True
    assert sv["applied"] is False  # ABSOLUTE: recorded only
    assert o.veto.rows[-1]["kind"] == "VETO"
    assert o.veto.rows[-1]["code"] == "FLOW_AGAINST"
    # an unnamed refusal is recorded against every live plan but never overruled
    sv2 = o._score_veto(T0 + dt.timedelta(hours=4), {**setup, "strategy": None}, live)
    assert sv2["overrule"] is False
    assert "veto" in o.view()
