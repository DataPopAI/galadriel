"""tools/early_transition_lab.py: calibration, the owner's metrics and the feature audit on synthetic sessions."""

from __future__ import annotations

from typing import Any

import pytest

from tests.unit.test_trend_nowcast_lab import _day
from tools.early_transition_lab import GRID, choose, extra, features, legs_table, run, scored
from tools.trend_nowcast_lab import truth

CTX = {"atr_d": 200.0, "sigma_1m": 2.0}


def _data(n: int = 4) -> list[dict[str, Any]]:
    out = []
    for s in range(1, n + 1):
        bars = _day(s)
        cl = [float(b["c"]) for b in bars]
        out.append({"d": str(s), "bars": bars, "ctx": CTX, "y": truth(cl, 200.0), "c": cl, "bb": [0] * len(cl)})
    return out


def test_metrics_choice_legs_and_features_run_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _data()
    monkeypatch.setattr("tools.early_transition_lab.GRID", {k: v[:2] for k, v in GRID.items()})
    monkeypatch.setattr("tools.early_transition_lab.START_MIN", 0)
    ch = choose(data)
    assert ch["searched"] >= 1
    run(data, ch["best"]["params"], keep_features=True)
    sc = scored(data, "dev")
    assert sc["trend_legs"] >= 4
    ex = extra(data, "early")
    assert ex["events"] >= 1
    assert ex["warning_to_backbone_60m"] == 0.0  # the backbone stub never confirms
    assert ex["consolidation_recall"] is not None
    lt = legs_table(data)
    assert lt["summary"]["early_layer_A"]["legs"] >= 4
    assert lt["summary"]["early_layer_A"]["flagged"] >= lt["summary"]["developing_layer_B"]["flagged"]
    ft = features(data[:2], data[2:])
    assert ft.get("status") == "INSUFFICIENT DATA" or len(ft["correlation"]) == 6
