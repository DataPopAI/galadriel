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


def test_flat_market_is_consolidation_then_a_day_scale_rally_is_seen() -> None:
    closes = _flat(45) + [26000.0 + 3.0 * k for k in range(1, 21)]
    st = _run(closes)
    assert "POTENTIAL_CONSOLIDATION" in st[:44]
    first = st.index("POTENTIAL_BULLISH_TRANSITION") + 2  # bars seen at that state
    assert 45 < first <= 55  # ≥ 0.12·ATR_d (24 pts) of a sustained drift, within ~10 minutes of the start
    assert st.index("BULLISH_DEVELOPING") + 2 > first


def test_micro_swings_inside_a_range_are_not_transitions() -> None:
    # 5-minute bursts of 15 points up and back down (0.075·ATR_d): short-term noise, not a day-trend transition
    burst = [26000.0 + 3.0 * k for k in range(1, 6)] + [26015.0 - 3.0 * k for k in range(1, 6)]
    closes = _flat(40) + burst * 4
    st = _run(closes)
    assert not any(s.startswith(("POTENTIAL_BULL", "POTENTIAL_BEAR", "BULLISH", "BEARISH")) for s in st)


def test_a_pullback_against_the_day_trend_needs_more_evidence() -> None:
    closes = _flat(40) + [26000.0 - 2.0 * k for k in range(1, 16)]  # a 30-point dip (0.15·ATR_d)
    neutral = _run(closes)
    held = _run(closes, {"direction": "BULLISH", "strength": "MODERATE", "confirmed": True})
    assert "POTENTIAL_BEARISH_TRANSITION" in neutral
    assert "POTENTIAL_BEARISH_TRANSITION" not in held


def test_failed_breakout_is_rejected() -> None:
    closes = _flat(40) + [26000.0 + 3.0 * k for k in range(1, 13)] + [26036.0 - 6.0 * k for k in range(1, 10)]
    states = _run(closes)
    assert "POTENTIAL_BULLISH_TRANSITION" in states
    i = states.index("POTENTIAL_BULLISH_TRANSITION")
    assert "TRANSITION_REJECTED" in states[i:]


def test_updates_are_idempotent_and_the_forming_bar_is_provisional() -> None:
    closes = _flat(20) + [26000.0 + 3.0 * k for k in range(1, 6)]
    bars = _bars(closes)
    a, b = EarlyTransition(), EarlyTransition()
    out_a = a.update(T0, bars, CTX)
    for _ in range(3):
        out_b = b.update(T0, bars, CTX)
    assert out_a["state"] == out_b["state"]
    assert out_a["measures"] == out_b["measures"]
    assert [e["event_key"] for e in a.events] == [e["event_key"] for e in b.events]
    forming = [*bars, {**bars[-1], "t": "9999", "c": closes[-1] + 30.0, "forming": True}]
    out_f = a.update(T0, forming, CTX)
    assert out_f["provisional"] is not None
    assert out_f["last_bar"] == bars[-1]["t"]
    assert a.update(T0, bars, CTX)["measures"] == out_a["measures"]


def test_no_look_ahead_history_path_matches_prefixes() -> None:
    closes = _flat(40) + [26000.0 - 3.0 * k for k in range(1, 16)] + _flat(15, 25955.0)
    bars = _bars(closes)
    for b in bars:
        b["t"] = dt.datetime.fromisoformat(b["t"])
    full = early_path(bars, CTX)
    for n in (10, 40, 50, 60, 70):
        assert early_path(bars[:n], CTX) == full[:n]
    assert -1 in full
    assert 1 not in full


def test_missing_order_flow_is_left_out_not_zero() -> None:
    closes = _flat(20)
    et = EarlyTransition()
    out = et.update(T0, _bars(closes), CTX, {"ofi": None, "vdi": None})
    assert "ofi" not in out["measures"]["used"]
    assert "vdi" not in out["measures"]["used"]
    out2 = EarlyTransition().update(T0, _bars(closes), CTX, {"ofi": 0.9, "vdi": 0.1})
    assert "ofi" in out2["measures"]["used"]
    assert out2["measures"]["bullish_score"] > out["measures"]["bullish_score"]


def test_load_early_defaults_and_learned(tmp_path: Path) -> None:
    assert load_early(None)["params"] == DEFAULTS
    (tmp_path / "learned").mkdir()
    (tmp_path / "learned" / "early_transition.json").write_text(json.dumps(
        {"params": {"h": 5.5, "bogus": 1}, "passes": True, "fitted": "x"}))  # fmt: skip
    cfg = load_early(tmp_path)
    assert cfg["params"]["h"] == 5.5
    assert "bogus" not in cfg["params"]
    assert cfg["passes"] is True
