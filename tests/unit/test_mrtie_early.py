"""agents/mrtie_early.py: early (A) and developing (B) transition layers inside MRTIE — causal, idempotent, advisory."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from agents.mrtie_early import DEFAULTS, EarlyTransition, early_path, load_early

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
T0 = dt.datetime(2026, 12, 16, 9, 15, tzinfo=IST)
CTX = {"sigma_1m": 2.0, "atr_d": 200.0}


def _bars(closes: list[float]) -> list[dict[str, Any]]:
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        out.append({"t": (T0 + dt.timedelta(minutes=i)).isoformat(), "o": prev, "h": max(prev, c) + 0.5,
                    "l": min(prev, c) - 0.5, "c": c, "v": 1000.0})  # fmt: skip
        prev = c
    return out


def _flat(n: int, base: float = 26000.0) -> list[float]:
    return [base + (0.8 if i % 2 else -0.8) for i in range(n)]


def _run(closes: list[float], confirmed: dict[str, Any] | None = None) -> list[str]:
    et = EarlyTransition()
    out = []
    for n in range(2, len(closes) + 1):
        r = et.update(T0 + dt.timedelta(minutes=n), _bars(closes[:n]), CTX, None, confirmed)
        assert r["authorises_trades"] is False
        out.append(r["state"])
    return out


def _first(st: list[str], name: str) -> int:
    """The number of bars seen when ``name`` first appears (st[i] is the state after bar i + 2 closed)."""
    return st.index(name) + 2


RALLY_AT = 45
PRE = (_flat(20) + [25990.0 - 6 * k for k in range(1, 6)] + [25960.0 + 6 * k for k in range(1, 8)]
       + _flat(10, 26002.0))  # fmt: skip  # a swing low at 25960 inside the last 30 bars, then a range near 26000
HELD = {"direction": "BULLISH", "strength": "MODERATE", "confirmed": True}


def test_flat_is_consolidation_and_a_rally_is_flagged_within_minutes() -> None:
    st = _run(_flat(RALLY_AT) + [26000.0 + 3.0 * k for k in range(1, 21)])
    assert "POTENTIAL_CONSOLIDATION" in st[: RALLY_AT - 2]
    assert _first(st, "POTENTIAL_BULLISH_TRANSITION") <= RALLY_AT + 5  # v2 needed 8 minutes
    assert _first(st, "BULLISH_DEVELOPING") <= RALLY_AT + 7  # no fixed wait (v2: 10)


def test_a_slow_steady_drift_develops_drift_is_not_volatility() -> None:
    st = _run(_flat(RALLY_AT) + [26000.0 + 1.0 * k for k in range(1, 41)])
    assert _first(st, "BULLISH_DEVELOPING") <= RALLY_AT + 15


def test_micro_swings_below_the_day_floor_are_not_transitions() -> None:
    # 5-minute bursts of 10 points up and back (0.05·ATR_d, below floor_early 0.06): noise, not a day transition
    burst = [26000.0 + 2.0 * k for k in range(1, 6)] + [26010.0 - 2.0 * k for k in range(1, 6)]
    st = _run(_flat(40) + burst * 4)
    assert not any(s.startswith(("POTENTIAL_BULL", "POTENTIAL_BEAR", "BULLISH", "BEARISH")) for s in st[40:])


def test_counter_trend_pullback_stays_a_warning_without_structure_or_flow() -> None:
    dip = PRE + [26000.0 - 2.0 * k for k in range(1, 14)]  # down to 25974, above the 25960 swing low
    neutral, held = _run(dip), _run(dip, HELD)
    n = len(PRE) - 2
    assert "BEARISH_DEVELOPING" in neutral[n:]
    assert "POTENTIAL_BEARISH_TRANSITION" in held[n:]  # warned at the same speed (no 2x multiplier) ...
    assert "BEARISH_DEVELOPING" not in held[n:]  # ... but a pullback in a held up-day does not develop


def test_counter_trend_reversal_develops_once_structure_breaks() -> None:
    brk = PRE + [26000.0 - 3.0 * k for k in range(1, 20)]  # through the 25960 swing low
    held = _run(brk, HELD)
    n = len(PRE) - 2
    i = held.index("BEARISH_DEVELOPING", n)
    assert brk[i + 1] < 25960.0  # developed only after the close broke the swing


def test_counter_trend_reversal_develops_on_agreeing_order_flow() -> None:
    dip = PRE + [26000.0 - 2.0 * k for k in range(1, 14)]
    et = EarlyTransition()
    states = []
    for n in range(2, len(dip) + 1):
        flow = {"ofi": -0.6, "vdi": -0.08} if n > len(PRE) else None
        states.append(et.update(T0 + dt.timedelta(minutes=n), _bars(dip[:n]), CTX, flow, HELD)["state"])
    assert "BEARISH_DEVELOPING" in states[len(PRE) - 2 :]


def test_failed_breakout_is_rejected() -> None:
    closes = _flat(40) + [26000.0 + 3.0 * k for k in range(1, 9)] + [26024.0 - 6.0 * k for k in range(1, 10)]
    st = _run(closes)
    i = min(st.index(x) for x in ("POTENTIAL_BULLISH_TRANSITION", "BULLISH_DEVELOPING") if x in st)
    assert "TRANSITION_REJECTED" in st[i:]


def test_live_path_flags_before_the_bar_closes() -> None:
    closes = _flat(RALLY_AT) + [26000.0 + 3.0 * k for k in range(1, 4)]
    bars = _bars(closes)
    et = EarlyTransition()
    out = et.update(T0, bars, CTX)
    assert not out["state"].startswith(("POTENTIAL_BULL", "BULLISH"))
    forming = {**bars[-1], "t": "9999", "o": closes[-1], "c": closes[-1] + 12.0, "forming": True}
    live = et.update(T0, [*bars, forming], CTX)
    assert live["state"].startswith(("POTENTIAL_BULL", "BULLISH"))
    assert live["events"][-1]["live"] is True
    assert live["last_bar"] == bars[-1]["t"]  # nothing committed from the forming bar


def test_updates_are_idempotent() -> None:
    bars = _bars(_flat(RALLY_AT) + [26000.0 + 3.0 * k for k in range(1, 8)])
    a, b = EarlyTransition(), EarlyTransition()
    out_a = a.update(T0, bars, CTX)
    for _ in range(3):
        out_b = b.update(T0, bars, CTX)
    assert out_a["state"] == out_b["state"]
    assert out_a["measures"] == out_b["measures"]
    assert [e["event_key"] for e in a.events] == [e["event_key"] for e in b.events]


def test_no_look_ahead_history_path_matches_prefixes() -> None:
    closes = _flat(40) + [26000.0 - 3.0 * k for k in range(1, 16)] + _flat(15, 25955.0)
    bars = _bars(closes)
    for b in bars:
        b["t"] = dt.datetime.fromisoformat(b["t"])
    full = early_path(bars, CTX)
    for n in (10, 40, 50, 60, 70):
        assert early_path(bars[:n], CTX) == full[:n]
    assert -1 in full


def test_price_measures_are_one_family_and_missing_flow_is_left_out() -> None:
    bars = _bars(_flat(RALLY_AT) + [26000.0 + 3.0 * k for k in range(1, 6)])
    out = EarlyTransition().update(T0, bars, CTX, {"ofi": None, "vdi": None})
    assert out["measures"]["families"] == ["PRICE"]
    assert out["measures"]["bullish_score"] == out["measures"]["price_up"]  # one price vote, not four
    out2 = EarlyTransition().update(T0, bars, CTX, {"ofi": -0.9, "vdi": -0.1})
    assert out2["measures"]["families"] == ["PRICE", "FLOW"]
    assert out2["measures"]["bullish_score"] < out["measures"]["bullish_score"]


def test_load_early_defaults_and_learned(tmp_path: Path) -> None:
    assert load_early(None)["params"] == DEFAULTS
    (tmp_path / "learned").mkdir()
    (tmp_path / "learned" / "early_transition.json").write_text(json.dumps(
        {"params": {"h": 5.5, "bogus": 1}, "passes": True, "fitted": "x"}))  # fmt: skip
    cfg = load_early(tmp_path)
    assert cfg["params"]["h"] == 5.5
    assert "bogus" not in cfg["params"]
    assert cfg["passes"] is True
