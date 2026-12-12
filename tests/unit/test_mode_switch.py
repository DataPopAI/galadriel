"""PAPER / LIVE switch: LIVE stays locked in this build; PAPER trial progress from the agents' journal."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gateway.app import PAPER_TRIAL_SESSIONS, _live_blockers, _paper_progress
from shared.config import startup


def test_live_locked_and_progress(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    (tmp_path / "agents").mkdir()
    rows = [{"event": "DECISION", "ts": "2026-12-04T10:00:00+05:30"},
            {"event": "FILL_BUY", "ts": "2026-12-04T10:00:01+05:30"},
            {"event": "FILL_SELL", "ts": "2026-12-04T10:20:00+05:30"},
            {"event": "DECISION", "ts": "2026-12-07T10:00:00+05:30"}]  # fmt: skip
    (tmp_path / "agents" / "agents_journal.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nbad\n")
    p = _paper_progress()
    assert p["sessions"] == 2
    assert p["closed_trades"] == 1
    assert p["earliest_live"] == "2027-01-04"
    b = _live_blockers(startup(), p)
    assert any(f"2 of {PAPER_TRIAL_SESSIONS}" in x for x in b)
    assert any("owner LIVE authorisation" in x for x in b)  # locked until the owner authorises in writing
