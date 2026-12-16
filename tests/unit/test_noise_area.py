"""agents/noise_area.py, agents/daytype.noise_profile and the RULES trend gate in agents/decision.py."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from agents.daytype import noise_profile
from agents.decision import entry_gate, overall_direction
from agents.noise_area import NoiseArea, load_entry_rules

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
D = dt.date(2026, 12, 16)


def _bars(closes: list[float], day: dt.date = D, tz: Any = None) -> list[dict[str, Any]]:
    t0 = dt.datetime(day.year, day.month, day.day, 9, 15, tzinfo=tz)
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        out.append({"t": t0 + dt.timedelta(minutes=i), "o": prev, "h": max(prev, c) + 0.5, "l": min(prev, c) - 0.5,
                    "c": c, "v": 100.0})  # fmt: skip
        prev = c
    return out


def _flat(n: int, base: float = 26000.0, amp: float = 5.0) -> list[float]:
    return [base + (amp if i % 2 else -amp) for i in range(n)]


PROF = noise_profile([_bars(_flat(375), D - dt.timedelta(days=k)) for k in range(1, 15)])
CTX = {"noise_sigma": PROF, "atr_d": 200.0, "prev_close": 26000.0}


def test_profile_is_by_clock_minute_and_timezone_safe() -> None:
    assert PROF["09:16"] > 0
    assert "15:29" in PROF
    utc = noise_profile([_bars(_flat(30), D, IST)])
    assert "09:15" in utc  # aware times are read in IST
    assert noise_profile([_bars(_flat(30))[5:]]) == {}  # a session not starting at 09:15 is left out


def _run(nz: NoiseArea, closes: list[float]) -> dict[str, Any]:
    now = dt.datetime(2026, 12, 16, 9, 15) + dt.timedelta(minutes=len(closes))
    return nz.update(now, _bars(closes), CTX)


def test_direction_on_check_minutes_and_the_late_entry_guard() -> None:
    nz = NoiseArea({"rule": {"m": 1, "b": 1.0, "ext": 0.25}, "passes": True})
    flat = _flat(20)
    assert _run(nz, flat)["direction"] == "BALANCE"
    drop = flat + [26000.0 - 4.0 * k for k in range(1, 11)]
    out = _run(nz, drop)
    assert out["direction"] == "DOWN"
    assert out["late"] is False
    far = drop + [25960.0 - 8.0 * k for k in range(1, 20)]
    out = _run(nz, far)
    assert out["direction"] == "DOWN"
    assert out["late"] is True  # far beyond VWAP: no new with-trend entry


def test_check_grid_holds_the_state_between_checks() -> None:
    nz = NoiseArea({"rule": {"m": 30, "b": 1.0, "ext": 9.0}, "passes": True})
    closes = _flat(31) + [26000.0 - 5.0 * k for k in range(1, 10)]  # 40 bars: the last check was bar 30
    assert _run(nz, closes)["direction"] == "BALANCE"
    closes += [25955.0 - 2.0 * k for k in range(1, 22)]  # bar 60 is a check minute
    assert _run(nz, closes)["direction"] == "DOWN"


def test_unavailable_without_profile() -> None:
    nz = NoiseArea()
    now = dt.datetime(2026, 12, 16, 9, 30)
    assert nz.update(now, _bars(_flat(10)), {"atr_d": 200.0})["status"] == "UNAVAILABLE"


def test_load_entry_rules(tmp_path: Path) -> None:
    assert load_entry_rules(tmp_path)["passes"] is False
    (tmp_path / "learned").mkdir()
    (tmp_path / "learned" / "entry_rules.json").write_text(json.dumps(
        {"entry": "NOISE", "rule": {"m": 5, "b": 1.25, "ext": 0.4}, "passes": True, "fitted": "x"}))  # fmt: skip
    cfg = load_entry_rules(tmp_path)
    assert cfg["passes"] is True
    assert cfg["rule"] == {"m": 5.0, "b": 1.25, "ext": 0.4}


def _market(nz: dict[str, Any], now: dt.datetime) -> dict[str, Any]:
    return {"ts": now.isoformat(), "trend_gate": "RULES", "noise_area": nz,
            "day": {"direction": "NEUTRAL", "strength": "NONE", "confirmed": False}}  # fmt: skip


def test_rules_gate_follows_the_noise_area_only_when_it_passed() -> None:
    now = dt.datetime(2026, 12, 16, 9, 40, tzinfo=IST)
    nz = {"status": "OK", "direction": "DOWN", "late": False, "passed_history_test": True, "since": "09:36"}
    md = overall_direction(_market(nz, now), "NEUTRAL", now)
    assert md["status"] == "OK"  # no 09:45 wait, no MODERATE, no flow / options confirmation in this mode
    assert md["direction"] == "BEARISH"
    assert md["trend_gate_effective"] == "ACTIVE"
    late = overall_direction(_market({**nz, "late": True, "move": {"extension_atr": 0.7}}, now), "NEUTRAL", now)
    assert late["code"] == "MARKET_TREND_LATE"
    vetoed = overall_direction(_market(nz, now), "BULLISH", now)
    assert vetoed["code"] == "MARKET_DIRECTION_CONTRADICTED"  # the specialists' opposite bias still vetoes
    off = overall_direction(_market({**nz, "passed_history_test": False}, now), "NEUTRAL", now)
    assert off["trend_gate_effective"] == "RECORD"
    assert off["status"] != "OK"  # the RECORD rules: MRTIE NEUTRAL → no trade
    plan = {"strategy": "x", "side": "CE", "signal_ts": now.isoformat()}
    assert "AGAINST_NOISE_AREA" in entry_gate(plan, md, now)
