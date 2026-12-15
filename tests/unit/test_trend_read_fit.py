"""tools/trend_read_fit.py runs end to end on synthetic sessions: the prior and the ratios are fitted, the grid is
searched, both test periods are evaluated against the backbone, and nothing is written unless it passes."""

from __future__ import annotations

import datetime as dt
import random
from collections.abc import Iterator
from typing import Any

import pytest

import tools.router_backtest as rb
from tools import trend_read_fit as fit


def _days(start: dt.date, n: int) -> list[dt.date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def _session(d: dt.date, rng: random.Random, px: float) -> list[dict[str, Any]]:
    drift = rng.choice((-1.2, 0.0, 0.0, 1.2))
    start = rng.randint(0, 90)
    t = dt.datetime.combine(d, dt.time(9, 15))
    out = []
    for i in range(375):
        o = px
        c = o + (drift if i >= start else 0.0) + rng.gauss(0, 4)
        out.append({"t": t + dt.timedelta(minutes=i), "o": o, "h": max(o, c) + 1, "l": min(o, c) - 1, "c": c,
                    "v": 2000.0 + rng.random() * 500})  # fmt: skip
        px = c
    return out


@pytest.fixture
def synthetic(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(3)
    data, px = [], 11000.0
    for d in [*_days(dt.date(2022, 9, 1), 60), *_days(dt.date(2023, 3, 1), 20), *_days(dt.date(2025, 3, 3), 20)]:
        b = _session(d, rng, px)
        px = b[-1]["c"]
        data.append((d.isoformat(), b))

    def sessions(_dsn: str, d0: str, d1: str) -> Iterator[tuple[str, list[dict[str, Any]]]]:
        start = (dt.date.fromisoformat(d0) - dt.timedelta(days=60)).isoformat()
        return iter([(d, b) for d, b in data if start <= d <= d1])

    monkeypatch.setattr(rb, "sessions", sessions)
    monkeypatch.setattr(fit, "GRID", {"HAZARD": (1 / 75,), "DRIFT": (0.4, 0.9)})


def test_fit_and_check_run_end_to_end(synthetic: None) -> None:
    f = fit.fit("unused")
    p = f["params"]
    assert set(p["LR_OPEN"]) == set(fit.OPEN_TYPES)
    assert len(f["design_grid"]) == 2
    assert 0 < p["PRIOR_TREND"] < 1
    ev = fit.evaluate("unused", "2023-01-01", "2024-12-31", {**fit.PARAMS, **p})
    assert ev["sessions"] >= 14  # sessions need 21 earlier sessions of context
    assert ev["first_call"]["backbone"]["calls"] >= 1
    assert ev["brier_rest_of_day"] is not None


def test_ratios_mirror_and_smooth() -> None:
    lr = fit.fit_ratios([("OPEN_DRIVE", 1, 1)] * 8 + [("OPEN_DRIVE", -1, -1)] * 8 + [("OPEN_AUCTION", 1, 0)] * 10)
    assert lr["OPEN_DRIVE"][0] > 1 > lr["OPEN_DRIVE"][2]  # a drive up is evidence for UP, against DOWN
    assert lr["OPEN_AUCTION"][1] > 1
