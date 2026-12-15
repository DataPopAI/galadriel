"""TrendRead (agents/trend_read.py): the early probabilistic trend read — prior from the open, open type, the online
regime filter, the move's origin and age, the late flag."""

from __future__ import annotations

import datetime as dt
import itertools
import random
from typing import Any

import pytest

from agents.trend_read import PARAMS, TrendRead, day_prior, load_params, open_location, open_read

D = dt.date(2026, 12, 16)
SLOTS = {"09:15": 9000.0, "09:20": 7000.0, "09:25": 6000.0, "09:30": 5000.0, "09:35": 5000.0, "09:40": 5000.0}
CTX = {"atr_d": 200.0, "prev_close": 26000.0, "prev_high": 26100.0, "prev_low": 25900.0, "prev_vah": 26060.0,
       "prev_val": 25950.0, "prev_poc": 26010.0, "prev2_poc": 25980.0, "sigma_1m": 6.0,
       "daily_closes": [25800.0 + 10 * i for i in range(25)], "slot_vol": SLOTS}  # fmt: skip


def session(path: list[float], seed: int = 1, noise: float = 4.0, open_px: float = 26000.0) -> list[dict[str, Any]]:
    """1-minute bars whose closes follow ``path`` (per-minute drifts) plus noise."""
    rng = random.Random(seed)
    t = dt.datetime.combine(D, dt.time(9, 15))
    px, out = open_px, []
    for i, mu in enumerate(path):
        o = px
        c = o + mu + rng.gauss(0, noise)
        out.append({"t": t + dt.timedelta(minutes=i), "o": o, "h": max(o, c) + abs(rng.gauss(0, 2)),
                    "l": min(o, c) - abs(rng.gauss(0, 2)), "c": c, "v": 3000.0})  # fmt: skip
        px = c
    return out


def run(bars: list[dict[str, Any]], every: int = 1) -> tuple[TrendRead, list[dict[str, Any]]]:
    tr = TrendRead()
    reps = []
    for n in range(1, len(bars) + 1, every):
        reps.append(tr.update(CTX, bars[:n], bars[n - 1]["t"] + dt.timedelta(minutes=1)))
    return tr, reps


def first(reps: list[dict[str, Any]], direction: str) -> int | None:
    return next((i for i, r in enumerate(reps) if r.get("direction") == direction), None)


def test_up_trend_is_read_early_not_after_most_of_the_move() -> None:
    bars = session([0.0] * 20 + [2.5] * 120 + [0.0] * 60)  # a trend starts at 09:35
    _, reps = run(bars)
    i = first(reps, "UP")
    assert i is not None
    assert i <= 20 + 40, f"read UP only after {i - 20} minutes of the move"  # within 40 min of the start
    moved_at_call = bars[i]["c"] - bars[20]["o"]
    total = bars[140]["c"] - bars[20]["o"]
    assert moved_at_call < 0.5 * total  # most of the move still ahead when called


def test_balance_day_is_not_called_a_trend() -> None:
    _, reps = run(session([0.0] * 240, seed=3))
    calls = [r["direction"] for r in reps[30:]]
    assert calls.count("UP") + calls.count("DOWN") < 0.15 * len(calls)
    assert "BALANCE" in calls


def test_reversal_flips_with_a_new_origin() -> None:
    bars = session([2.5] * 80 + [-3.0] * 100, seed=5)
    _, reps = run(bars)
    assert first(reps, "UP") is not None
    j = first(reps[80:], "DOWN")
    assert j is not None
    assert j <= 45  # the reversal is read within 45 minutes
    assert reps[-1]["move"]["origin_px"] >= max(b["h"] for b in bars[:80]) - 1  # origin = the top of the up move


def test_late_flag_on_an_old_extended_move() -> None:
    _, reps = run(session([3.5] * 200, seed=7))
    r = reps[-1]
    assert r["direction"] == "UP"
    assert r["late"] is True
    assert r["move"]["extension_atr"] >= PARAMS["LATE_EXT_ATR"]


def test_one_big_bar_does_not_flip_the_read() -> None:
    path = [2.5] * 90
    path[60] = -60.0  # one -60 point minute inside an up trend
    _, reps = run(session(path, seed=11))
    assert reps[62]["direction"] == "UP"


def test_prior_and_open_location() -> None:
    assert open_location(26150.0, CTX) == ("ABOVE_RANGE", 1.0)
    assert open_location(26080.0, CTX) == ("ABOVE_VALUE", 0.5)
    assert open_location(26000.0, CTX)[0] == "IN_VALUE"
    up = day_prior(26150.0, CTX)["p"]
    dn = day_prior(25850.0, CTX)["p"]
    assert up[0] > up[2]
    assert dn[2] > dn[0]
    assert abs(sum(up) - 1) < 1e-6


@pytest.mark.parametrize(("path", "want"), [
    ([3.0] * 30, "OPEN_DRIVE"),
    ([-1.5] * 6 + [3.5] * 24, "OPEN_TEST_DRIVE"),
    ([0.0] * 30, "OPEN_AUCTION"),
])  # fmt: skip
def test_open_types(path: list[float], want: str) -> None:
    o = open_read(session(path, noise=0.5), 200.0, 30)
    assert o["type"] == want


def test_restart_rebuilds_the_same_read_and_learned_params_override(tmp_path: Any) -> None:
    bars = session([0.0] * 20 + [2.0] * 60, seed=13)
    _, reps = run(bars)
    fresh = TrendRead().update(CTX, bars, bars[-1]["t"] + dt.timedelta(minutes=1))  # all bars at once (a restart)
    assert fresh["p_up"] == pytest.approx(reps[-1]["p_up"], abs=1e-9)
    assert fresh["direction"] == reps[-1]["direction"]  # the label path is per bar: identical after a restart
    (tmp_path / "learned").mkdir()
    (tmp_path / "learned" / "trend_read.json").write_text('{"params": {"HAZARD": 0.05, "unknown": 1}}')
    p = load_params(tmp_path)
    assert p["HAZARD"] == 0.05
    assert "unknown" not in p


def test_mrtie_publishes_the_read_from_live_bars() -> None:
    from agents.mrtie import MRTIE

    bars = session([0.0] * 10 + [2.5] * 50, seed=17)
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    live = [{**b, "t": b["t"].replace(tzinfo=ist).isoformat()} for b in bars]  # live bars carry ISO strings
    live.append({**live[-1], "forming": True})
    live.insert(0, {**live[0], "t": "2026-12-15T15:29:00+05:30"})  # yesterday's bar is ignored
    now = bars[-1]["t"].replace(tzinfo=ist) + dt.timedelta(minutes=1)
    m = MRTIE()
    rep = m.update(now, {"bars": live}, {}, [], {}, {}, ctx=CTX)
    tr = rep["trend_read"]
    assert tr["status"] == "OK"
    assert tr["bars"] == 60
    assert tr["direction"] == "UP"
    assert rep["trend_gate"] == "RECORD"
    assert MRTIE().update(now, {"bars": live}, {}, [], {}, {})["trend_read"]["status"] == "NO_DATA"


def test_label_hysteresis_no_flicker_near_the_threshold() -> None:
    tr = TrendRead()
    tr.n, tr.label_since = 100, 0  # past the minimum hold
    seq = [(0.10, 0.20, 0.70), (0.12, 0.25, 0.63), (0.10, 0.30, 0.60), (0.12, 0.36, 0.52)]
    labels = []
    for u, b, d in seq:  # P(down) drifting 0.70 → 0.52: stays DOWN (exit only below 0.50)
        labels.append(tr._label(u, b, d))
        tr.label = labels[-1]
    assert labels == ["DOWN"] * 4
    tr.label_since = 0  # DOWN held long past the minimum hold
    for k in range(3):  # below the exit level: DOWN is kept for the 3-minute exit confirmation, then UNCLEAR
        tr.n += 1
        tr.label = tr._label(0.15, 0.41, 0.44)
        assert tr.label == ("DOWN" if k < 2 else "UNCLEAR")
    tr.n += 1
    tr.label, tr.label_since = "DOWN", 0
    assert tr._label(0.66, 0.24, 0.10) == "UP"  # the opposite reaching its entry level switches (hold passed)
    tr.label, tr.label_since = "DOWN", tr.n - 1
    assert tr._label(0.66, 0.24, 0.10) == "DOWN"  # within the 5-minute hold: kept …
    assert tr._label(0.85, 0.12, 0.03) == "UP"  # … unless the evidence is strong (≥ P_CONFIRM)
    tr.label = "UNCLEAR"
    assert tr._label(0.10, 0.27, 0.63) == "UNCLEAR"  # not entered below 0.65
    tr.label, tr.label_since = "BALANCE", 0
    assert tr._label(0.25, 0.52, 0.23) == "BALANCE"  # balance kept until below 0.50


def test_down_then_balance_like_15_dec() -> None:
    bars = session([-2.5] * 35 + [0.0] * 150, seed=29)  # a 35-minute downtrend, then a balanced market
    _, reps = run(bars)
    labels = [r["direction"] for r in reps]
    i_down = labels.index("DOWN")
    assert i_down <= 30  # inside the 35-minute down leg (calibration on real sessions sets the real speed)
    runs, n = [], 1  # (label, minutes) of consecutive equal labels
    for a, b in itertools.pairwise(labels):
        if a == b:
            n += 1
        else:
            runs.append((a, n))
            n = 1
    committed = [m for lab, m in runs[1:] if lab != "UNCLEAR"]
    assert not committed or min(committed) >= 5  # UP / DOWN / BALANCE hold ≥ 5 minutes: no flicker
    runs.append((labels[-1], n))
    # flicker = a label returning after a blip of < 3 minutes (A → X → A); a short UNCLEAR passage between two
    # different labels (BALANCE → UNCLEAR → DOWN) is a transition, not flicker
    blips = [runs[i] for i in range(1, len(runs) - 1) if runs[i - 1][0] == runs[i + 1][0] and runs[i][1] < 3]
    assert len(blips) <= 1  # 1 of 41 random sessions shows one 2-minute blip; none flickers minute by minute
    assert labels[-1] in ("BALANCE", "UNCLEAR", "UP")  # after the down leg: no longer DOWN
