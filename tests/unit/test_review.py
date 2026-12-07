"""engine/mem/review.py: trade grades, counterfactuals of refused setups, gate verdicts, lessons."""

from __future__ import annotations

from engine.mem.review import BREAKEVEN_WR, counterfactual, dedupe_rejects, gate_stats, grade_trade, lessons, wilson

T0 = "2026-12-04T10:07:00+05:30"


def bar(m: int, h: float, lo: float) -> dict[str, object]:
    return {"t": f"2026-12-04T10:{m:02d}:00+05:30", "h": h, "l": lo}


def test_grade_tags_with_their_evidence() -> None:
    fast = {
        "ts": T0,
        "strategy": "sweep_reversal",
        "entry_premium": 100.0,
        "stop_premium": 90.0,
        "lots": 2,
        "lot": 65,
        "pnl_net": -1400.0,
        "status": "STOP",
        "held_min": 3.0,
        "target_premium": 115.0,
        "mfe": 2.0,
    }
    g = grade_trade(fast)
    assert g["tags"] == ["FAST_FAIL"]
    assert g["r"] == round(-1400 / (10 * 65 * 2), 2)
    turned = {**fast, "held_min": 12.0, "mfe": 16.0}
    assert grade_trade(turned)["tags"] == ["WINNER_TURNED_LOSER"]
    run = {
        **fast,
        "pnl_net": 3000.0,
        "status": "TRAIL",
        "held_min": 40.0,
        "legs": [{}],
        "first_target_ts": T0,
        "fixed_arm": {"pnl_net": 1900.0},
    }
    assert grade_trade(run)["tags"] == ["TRAIL_ADDED"]


def test_counterfactual_on_recorded_bars() -> None:
    r = {"ts": T0, "why": "TWO_SIDED_MARKET", "side": "CE", "fut": 25686.0, "invalidation": 25580.4}
    # stop 105.6 pts → target 2 × = 211.2 → 25,897.2 (risk.MIN_RR 2)
    assert counterfactual(r, [bar(8, 25700, 25650), bar(9, 25900, 25700)]) == "WIN"
    assert counterfactual(r, [bar(8, 25700, 25570)]) == "LOSS"
    assert counterfactual(r, [bar(8, 25900, 25570)]) == "LOSS"  # both in one bar: counted as a loss
    assert counterfactual({**r, "why": "POSITION_OPEN"}, [bar(8, 25900, 25700)]) is None
    assert counterfactual(r, [bar(m, 25700, 25650) for m in range(8, 40)]) == "TIMEOUT"


def test_dedupe_keeps_one_refusal_per_5_minutes() -> None:
    rows = [{"ts": f"2026-12-04T10:0{s}:00+05:30", "strategy": "s", "side": "CE", "why": "X"} for s in range(8)]
    assert [r["ts"][14:16] for r in dedupe_rejects(rows)] == ["00", "05"]


def test_gate_verdicts_need_30_and_a_clear_interval() -> None:
    win = [{"why": "G", "strategy": "s", "cf": "WIN"}] * 24 + [{"why": "G", "strategy": "s", "cf": "LOSS"}] * 6
    g = gate_stats(win)[0]
    assert g["verdict"] == "PROPOSE_RELAX"
    assert g["ci95"][0] > BREAKEVEN_WR
    lose = [{"why": "H", "strategy": "s", "cf": "LOSS"}] * 30
    assert gate_stats(lose)[0]["verdict"] == "CONFIRMED"
    assert gate_stats(win[:10])[0]["verdict"] == "COLLECTING"
    lo, hi = wilson(0, 0)
    assert (lo, hi) == (0.0, 1.0)


def test_lessons_name_the_weak_cell_and_the_gate() -> None:
    gr = [
        {"strategy": "sweep_reversal", "regime": "IMBALANCE_UP", "win": False, "net": -5000.0, "tags": ["FAST_FAIL"]},
        {"strategy": "sweep_reversal", "regime": "BALANCE", "win": True, "net": 7000.0, "tags": []},
    ]
    gates = gate_stats(
        [{"why": "G", "strategy": "s", "cf": "WIN"}] * 24 + [{"why": "G", "strategy": "s", "cf": "LOSS"}] * 6
    )
    ls = lessons(gr, gates)
    assert any("weakest" in x and "IMBALANCE_UP" in x for x in ls)
    assert any("strongest" in x for x in ls)
    assert any(x.startswith("FAST_FAIL") for x in ls)
    assert any("PROPOSE_RELAX" in x for x in ls)
