"""tools/early_transition_lab.py: calibration and the owner's metrics on synthetic sessions."""

from __future__ import annotations

from tests.unit.test_trend_nowcast_lab import _day
from tools.early_transition_lab import GRID, choose, extra, run, scored
from tools.trend_nowcast_lab import truth

CTX = {"atr_d": 200.0, "sigma_1m": 2.0}


def _data(n: int = 4) -> list[dict]:
    out = []
    for s in range(1, n + 1):
        bars = _day(s)
        cl = [float(b["c"]) for b in bars]
        out.append({"d": str(s), "bars": bars, "ctx": CTX, "y": truth(cl, 200.0), "c": cl, "bb": [0] * len(cl)})
    return out


def test_metrics_and_choice_run_end_to_end(monkeypatch) -> None:
    data = _data()
    monkeypatch.setattr("tools.early_transition_lab.GRID", {k: v[:1] for k, v in GRID.items()})
    monkeypatch.setattr("tools.early_transition_lab.START_MIN", 0)
    ch = choose(data)
    assert ch["best"]["params"]["k"] == GRID["k"][0]
    run(data, {**ch["best"]["params"]})
    sc = scored(data, "early")
    ex = extra(data, "early")
    assert sc["trend_legs"] >= 4
    assert sc["detected_share"] > 0.5  # the synthetic morning down legs are flagged
    assert ex["events"] >= 4
    assert ex["warning_to_confirmed_60m"] == 0.0  # the backbone stub never confirms
    assert ex["consolidation_recall"] is not None
