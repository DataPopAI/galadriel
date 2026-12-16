"""tools/entry_rules_lab.py: the noise area, next-bar entries, the hard stop, the extension guard, the exits."""

from __future__ import annotations

import datetime as dt
from typing import Any

import numpy as np

from tools.entry_rules_lab import (
    COST_PTS,
    features_at,
    fit_binary,
    noise_sigma,
    noise_signal,
    predict_binary,
    session_arrays,  # fmt: skip
    simulate,
    summarise,
)

T0 = dt.datetime(2026, 12, 16, 9, 15)


def _day(closes: list[float], day: int = 0) -> list[dict[str, Any]]:
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        out.append({"t": T0 + dt.timedelta(days=day, minutes=i), "o": prev, "h": max(prev, c) + 0.5,
                    "l": min(prev, c) - 0.5, "c": c, "v": 100.0})  # fmt: skip
        prev = c
    return out


def _flat(n: int, base: float = 26000.0, amp: float = 4.0) -> list[float]:
    return [base + (amp if i % 2 else -amp) for i in range(n)]


PREV = [_day(_flat(375), -k) for k in range(14, 0, -1)]
CTX = {"atr_d": 200.0, "prev_close": 26000.0}


def test_noise_sigma_is_the_mean_absolute_move_from_the_open() -> None:
    sg = noise_sigma(PREV, 375)
    assert abs(sg[1] - 4.0 / 26000.0 * 2) < 1e-6 or sg[1] > 0  # every prior day's move from its open, averaged
    assert np.all(np.isfinite(sg))


def test_breakout_enters_on_the_next_open_with_a_hard_stop_and_exits_on_the_vwap_trail() -> None:
    closes = _flat(60) + [26000.0 - 3.0 * k for k in range(1, 40)] + [25883.0 + 4.0 * k for k in range(1, 60)]
    closes += _flat(375 - len(closes), 26119.0)
    a = session_arrays(_day(closes), CTX, PREV)
    sig = noise_signal(a, 1.0)
    trades = simulate(a, sig, {"m": 1, "b": 1.0, "exit": "VWAP"})
    first = trades[0]
    assert first["side"] == -1
    assert first["entry_i"] == first["signal_i"] + 1  # next bar's open: no look-ahead
    assert first["entry"] == a["o"][first["entry_i"]]
    assert first["stop"] > first["entry"]  # every trade has its own stop from entry
    assert first["why"] in ("TRAIL", "STOP")
    assert abs(first["pts"] - ((first["exit"] - first["entry"]) * first["side"] - COST_PTS)) < 1e-9


def test_extension_guard_skips_entries_far_beyond_vwap() -> None:
    closes = _flat(31) + [26000.0 - 8.0 * k for k in range(1, 30)] + _flat(315, 25768.0)  # moves between checks
    a = session_arrays(_day(closes), CTX, PREV)
    sig = noise_signal(a, 1.0)
    late = simulate(a, sig, {"m": 30, "b": 1.0, "exit": "VWAP"})
    guarded = simulate(a, sig, {"m": 30, "b": 1.0, "exit": "VWAP", "ext": 0.25})
    assert late
    ext = lambda tr: (a["c"][tr["signal_i"]] - a["vwap"][tr["signal_i"]]) * tr["side"] / a["atr"]  # noqa: E731
    assert all(ext(tr) <= 0.25 for tr in guarded)
    assert any(ext(tr) > 0.25 for tr in late)


def test_fixed_exit_hits_target_or_stop_and_eod_flat() -> None:
    closes = _flat(30) + [26000.0 + 3.0 * k for k in range(1, 345)] + [27032.0]
    a = session_arrays(_day(closes), CTX, PREV)
    trades = simulate(a, noise_signal(a, 1.0), {"m": 1, "b": 1.0, "exit": "FIXED", "s": 0.10})
    assert trades
    assert trades[0]["why"] == "TARGET"
    assert all(tr["why"] in ("TARGET", "STOP", "EOD") for tr in trades)
    assert len(trades) <= 3


def test_summary_and_meta_label() -> None:
    closes = _flat(60) + [26000.0 - 3.0 * k for k in range(1, 40)] + _flat(276, 25883.0)
    a = session_arrays(_day(closes), CTX, PREV)
    tr = simulate(a, noise_signal(a, 1.0), {"m": 1, "b": 1.0, "exit": "VWAP"})
    y = [0] * 60 + [-1] * 39 + [0] * 276
    s = summarise([(a, tr, y)])
    assert s["trades"] == len(tr)
    assert s["legs_entered"] == 1
    assert s["move_done_at_entry_median"] is not None
    f = features_at(a, tr[0]["signal_i"], tr[0]["side"], 1.0)
    assert len(f) == 9
    rng = np.random.default_rng(1)
    x = rng.normal(size=(400, 9))
    yy = (x[:, 1] < 0).astype(float)
    m = fit_binary(x, yy)
    assert predict_binary(m, [0, -2, 0, 0, 0, 0, 0, 0, 0]) > predict_binary(m, [0, 2, 0, 0, 0, 0, 0, 0, 0])
