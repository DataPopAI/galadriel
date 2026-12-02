"""tools/recover_manifest.py: a session without a manifest gets one, marked recovered, with gaps."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.plumbing.recorder import Recorder
from tools.recover_manifest import rebuild


def test_rebuild_from_streams(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, "2026-12-02")
    rec.meta("tbt", 1, {"session_date": "2026-12-02", "hours": ["09:15", "15:30"]})
    rec.meta("tbt", 2, {"event": "CONNECTED", "detail": "x"})
    rec.raw("tbt", 3, 3, b"abc")
    rec.gap("tbt", 4, True, "silent")
    rec.gap("tbt", 5, False, "resumed")
    rec.json("data", 6, 6, {"ltp": 1})
    rec.close()
    m = rebuild(tmp_path / "2026-12-02", "test")
    assert m["recovered"] is True
    assert m["session_date"] == "2026-12-02"  # the session META, not the CONNECTED event
    assert m["streams"]["tbt"]["records"] == 5
    assert len(m["gaps"]["tbt"]) == 2
    assert json.loads((tmp_path / "2026-12-02" / "manifest.json").read_text())["recovered_reason"] == "test"
    with pytest.raises(SystemExit):
        rebuild(tmp_path / "2026-12-02", "again")
