"""BOS / CHoCH / MSS, fair value gaps and their use by the MRTIE trend lifecycle (owner 2026-12-14 17:19)."""

from __future__ import annotations

from typing import Any

from engine.ind.smc import fvgs, smc_state, structure_events
from tests.unit.test_mrtie_lifecycle import BULL, NEUTRAL_EV, SIDEWAYS, UP, LifecycleTracker, bar, run


def _bars(rows: list[Any]) -> list[dict[str, Any]]:
    return [bar(i, *r) if isinstance(r, tuple) else bar(i, r) for i, r in enumerate(rows)]


def test_bos_then_choch_and_mss_with_displacement() -> None:
    # up: swing high 104 confirmed, broken (BOS up); then a swing low confirmed and broken hard (CHoCH + displacement)
    rows = [100, 102, 104, 103, 102, 103, 105.5, 106, 104.5, 104, 104.6, 105, 100.0]
    ev, trend = structure_events(_bars(rows), atr5=2.0)
    kinds = [(e["kind"], e["direction"]) for e in ev]
    assert ("BOS", "BULLISH") in kinds
    ch = [e for e in ev if e["kind"] == "CHOCH"]
    assert ch
    assert ch[-1]["direction"] == "BEARISH"
    assert ch[-1]["mss"]  # closed ≥ 1 ATR5 beyond the swing low: a market structure shift
    assert trend == -1


def test_no_break_is_counted_before_the_swing_is_confirmed() -> None:
    # the swing high at index 2 is confirmed only at index 4; a close above it at index 3 is not a BOS
    rows = [100, 101, 104, 104.2, 103, 102]
    ev, _ = structure_events(_bars(rows), atr5=2.0)
    assert ev == []


def test_fair_value_gap_open_mitigated_filled() -> None:
    b = _bars([(100, 100.5, 99.5), (103, 103.5, 100.6), (105, 105.5, 102), (104, 104.5, 101.0)])
    g = [x for x in fvgs(b, 2.0) if x["kind"] == "BULLISH"]
    assert g[0]["low"] == 100.5
    assert g[0]["high"] == 102.0
    assert g[0]["state"] == "MITIGATED"  # bar 4 traded into it, not through 100.5
    b.append(bar(4, 100.0, 101.0, 99.0))
    assert next(x for x in fvgs(b, 2.0) if x["kind"] == "BULLISH")["state"] == "FILLED"


def test_lifecycle_records_bos_choch_fvg_and_reports_smc() -> None:
    tr = LifecycleTracker()
    b5 = run(tr, SIDEWAYS, NEUTRAL_EV)
    kinds: list[str] = []
    for k, c in enumerate(UP):
        b5.append(bar(len(SIDEWAYS) + k, *c) if isinstance(c, tuple) else bar(len(SIDEWAYS) + k, c))
        from tests.unit.test_mrtie_lifecycle import ATR5, T0, dt

        kinds += [e["kind"] for e in tr.step(T0 + dt.timedelta(minutes=5 * (len(SIDEWAYS) + k + 1)), b5, ATR5, BULL)]
    assert "BOS" in kinds
    rep = tr.report(T0, BULL, None)
    assert rep["smc"]["trend"] == "BULLISH"
    assert rep["smc"]["last_bos"]["direction"] == "BULLISH"
    st = smc_state(b5, 2.0)
    assert st["trend"] == "BULLISH"
