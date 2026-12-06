"""engine/mem/approvals.py: proposals filed by the weekend review, decided only by the owner."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from engine.mem import approvals as ap

NOW = dt.datetime(2026, 12, 12, 7, 30, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
G = {"gate": "TWO_SIDED_MARKET", "strategy": "sweep_reversal", "verdict": "PROPOSE_RELAX", "n": 40,
     "blocked_wins": 26, "saved_losses": 10, "timeouts": 4, "win_rate": 0.65, "ci95": [0.5, 0.78]}  # fmt: skip


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))


def test_only_relaxable_gates_are_proposed_and_once() -> None:
    rr = {**G, "gate": "REWARD_RISK_BELOW_MIN_RR"}
    new = ap.file_proposals([G, rr, {**G, "verdict": "CONFIRMED", "gate": "NOT_AT_KEY_LEVEL"}], NOW)
    assert [(p["id"], p["gate"], p["status"]) for p in new] == [(1, "TWO_SIDED_MARKET", "PENDING")]
    assert ap.file_proposals([G], NOW) == []  # already pending


def test_nothing_is_in_force_until_the_owner_approves_on_the_dashboard() -> None:
    ap.file_proposals([G], NOW)
    assert ap.relaxed() == frozenset()
    with pytest.raises(ValueError, match="dashboard"):
        ap.decide(1, "APPROVE", "TELEGRAM", NOW)
    ap.decide(1, "APPROVE", "DASHBOARD", NOW)
    assert ("TWO_SIDED_MARKET", "sweep_reversal") in ap.relaxed()
    ap.decide(1, "REVOKE", "TELEGRAM", NOW)  # undoing reduces risk: allowed anywhere
    assert ap.relaxed() == frozenset()


def test_a_rejected_proposal_returns_only_with_half_again_the_evidence() -> None:
    ap.file_proposals([G], NOW)
    ap.decide(1, "REJECT", "TELEGRAM", NOW)
    assert ap.file_proposals([{**G, "n": 50}], NOW) == []
    assert [p["id"] for p in ap.file_proposals([{**G, "n": 60}], NOW)] == [2]


def test_an_approved_gate_lets_the_plan_through_and_marks_it() -> None:
    from agents.plans import _block

    ap.file_proposals([G], NOW)
    plan = {"strategy": "sweep_reversal"}
    assert _block(plan, "TWO_SIDED_MARKET") is True
    ap.decide(1, "APPROVE", "DASHBOARD", NOW)
    plan = {"strategy": "sweep_reversal"}
    assert _block(plan, "TWO_SIDED_MARKET") is False
    assert plan == {"strategy": "sweep_reversal", "relaxed": ["TWO_SIDED_MARKET"]}
    assert _block({"strategy": "divergence_reversal"}, "TWO_SIDED_MARKET") is True  # per strategy only
