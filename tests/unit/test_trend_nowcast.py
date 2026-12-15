"""agents/trend_nowcast.py: the live record-mode nowcast gives the history test's label path."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

from agents.trend_nowcast import TrendNowcast, load_nowcast
from tests.unit.test_trend_nowcast_lab import _day
from tools.trend_nowcast_lab import BASE_N, MA_COLS, features, fit_logit, label_path_af, predict, truth

CTX = {"atr_d": 200.0, "prev_close": 26000.0, "sigma_1m": 2.0, "daily_closes": [26000.0] * 25}


def _params() -> dict[str, Any]:
    days = [_day(s) for s in range(1, 6)]
    xs = np.vstack([features(d, CTX)[:, :BASE_N] for d in days])
    ys = np.concatenate([[1 - v for v in truth([float(b["c"]) for b in d], 200.0)] for d in days])
    model = fit_logit(xs, ys, iters=150)
    return {"model": model, "cols": list(range(BASE_N)), "passes": False, "fitted": "test",
            "anti_flicker": {"enter": 0.6, "confirm": 3, "hold": 10, "ma_gate": True}}  # fmt: skip


def test_live_label_equals_the_history_path(tmp_path: Path) -> None:
    prm = _params()
    (tmp_path / "learned").mkdir()
    (tmp_path / "learned" / "trend_nowcast.json").write_text(json.dumps(prm))
    loaded = load_nowcast(tmp_path)
    assert loaded is not None
    nc = TrendNowcast(loaded)
    bars = _day(9)
    x = features(bars, CTX)
    ref = label_path_af(predict(prm["model"], x[:, :BASE_N]), x[:, MA_COLS], prm["anti_flicker"])
    names = {1: "UP", 0: "BALANCE", -1: "DOWN"}
    for n in (30, 120, 375):
        out = nc.update(CTX, bars[:n])
        assert out["status"] == "OK"
        assert out["mode"] == "RECORD"
        assert out["direction"] == names[label_path_af(
            predict(prm["model"], features(bars[:n], CTX)[:, :BASE_N]),
            features(bars[:n], CTX)[:, MA_COLS], prm["anti_flicker"])[-1]]  # fmt: skip
    assert out["changes_today"] == sum(1 for i in range(1, len(ref)) if ref[i] != ref[i - 1])


def test_no_model_and_no_context_are_reported_not_raised(tmp_path: Path) -> None:
    assert load_nowcast(tmp_path) is None
    assert TrendNowcast(None).update(CTX, _day())["status"] == "NO_MODEL"
    assert TrendNowcast(_params()).update(None, _day())["status"] == "NO_DATA"
