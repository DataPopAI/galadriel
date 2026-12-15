"""tools/trend_nowcast_lab.py: hindsight truth, features (past only), model, hysteresis and scoring."""

from __future__ import annotations

import datetime as dt
import random
from typing import Any

import numpy as np

from tools.trend_nowcast_lab import FEATURES, fit_logit, label_path, legs, predict, score, truth


def _day(seed: int = 1) -> list[dict[str, Any]]:
    rnd = random.Random(seed)
    p, out = 26000.0, []
    for m in range(375):
        drift = -3.0 if m < 35 else 0.0  # down 09:15–09:50, then balance
        c = p + drift + rnd.gauss(0, 2)
        out.append({"t": dt.datetime(2026, 12, 15, 9, 15) + dt.timedelta(minutes=m), "o": p, "h": max(p, c) + 1,
                    "l": min(p, c) - 1, "c": c, "v": 100.0})  # fmt: skip
        p = c
    return out


def test_truth_labels_the_morning_down_leg_and_balance_after() -> None:
    bars = _day()
    lab = truth([float(b["c"]) for b in bars], atr=200.0)
    assert sum(1 for x in lab[0:25] if x == -1) >= 22
    assert sum(1 for x in lab[80:] if x == 0) / len(lab[80:]) > 0.7
    s, e, d = legs(lab)[0]
    assert d == -1
    assert s <= 5
    assert 15 <= e <= 75


def test_features_use_only_the_past() -> None:
    from tools.trend_nowcast_lab import features

    bars = _day()
    ctx = {"atr_d": 200.0, "prev_close": 26000.0, "sigma_1m": 3.0, "daily_closes": [26000.0] * 25}
    full = features(bars, ctx)
    part = features(bars[:100], ctx)
    assert full.shape == (375, len(FEATURES))
    assert np.allclose(full[:100], part)


def test_model_learns_and_hysteresis_holds() -> None:
    rng = np.random.default_rng(0)
    x = rng.normal(size=(3000, len(FEATURES)))
    y = np.where(x[:, 0] > 0.7, 0, np.where(x[:, 0] < -0.7, 2, 1))
    m = fit_logit(x, y)
    acc = float((predict(m, x).argmax(1) == y).mean())
    assert acc > 0.85
    p = np.array([[0.7, 0.2, 0.1]] * 3 + [[0.52, 0.4, 0.08]] * 3 + [[0.1, 0.8, 0.1]] * 5)
    path = label_path(p, enter=0.6, hold=3)
    assert path[:6] == [1] * 6  # kept above enter − 0.15
    assert path[-1] == 0


def test_score_measures_delay() -> None:
    tr = [0] * 5 + [1] * 30 + [0] * 20
    pr = [0] * 15 + [1] * 25 + [0] * 15
    cl = [float(i) for i in range(55)]
    sc = score([(tr, pr, cl)])
    assert sc["trend_legs"] == 1
    assert sc["delay_median_min"] == 10
    assert sc["wrong_direction_share"] == 0


def test_anti_flicker_needs_confirmation_and_hold() -> None:
    from tools.trend_nowcast_lab import label_path_af  # noqa: PLC0415

    # up probability flickers above / below the bar every minute: the plain path flips, the anti-flicker one does not
    p = np.array([[0.75, 0.2, 0.05] if i % 2 == 0 else [0.3, 0.6, 0.1] for i in range(20)] + [[0.8, 0.15, 0.05]] * 10)
    plain = label_path(p, enter=0.7, hold=1)
    af = label_path_af(p, None, {"enter": 0.7, "confirm": 3, "hold": 5, "ma_gate": False})
    assert sum(1 for i in range(1, len(plain)) if plain[i] != plain[i - 1]) > 5
    assert sum(1 for i in range(1, len(af)) if af[i] != af[i - 1]) == 1
    assert af[-1] == 1
    ma = np.array([[-1.0, -1.0]] * 30)  # price below both averages: an up label is never allowed with the MA gate
    assert set(label_path_af(p, ma, {"enter": 0.7, "confirm": 3, "hold": 5, "ma_gate": True})) == {0}
