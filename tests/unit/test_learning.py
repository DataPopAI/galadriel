"""Continuous calibration (owner 2026-12-14 02:01) and the ORB statistics (no removal rule)."""

from __future__ import annotations

import datetime as dt
import random
from pathlib import Path
from typing import Any

from agents.learning import MIN_N, STEP, Learner
from agents.orb_review import evaluate

TODAY = dt.date(2026, 12, 21)


def rows(n: int, mean: float, state: str, seed: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    return [{"day": "2026-12-18", "side": "CE", "pnl": rng.gauss(mean, 300.0),
             "ctx": {"or_state": state, "group": "DIRECTIONAL"}} for _ in range(n)]  # fmt: skip


def test_a_factor_moves_one_step_only_on_significant_evidence(tmp_path: Path) -> None:
    lr = Learner(tmp_path / "l.json")
    assert lr.value("or_inside_factor") == 0.75
    # too few outcomes: unchanged, COLLECTING
    lr.update_factors(rows(10, -400, "INSIDE", 1) + rows(10, 300, "BROKEN_UP", 2), TODAY)
    assert lr.value("or_inside_factor") == 0.75
    assert lr.d["factors"]["or_inside_factor"]["status"].startswith("COLLECTING")
    # trades taken inside the unbroken range lose clearly more → the factor steps DOWN by one step only
    lr2 = Learner(tmp_path / "l2.json")
    ch = lr2.update_factors(rows(MIN_N + 10, -400, "INSIDE", 3) + rows(MIN_N + 10, 300, "BROKEN_UP", 4), TODAY)
    assert lr2.value("or_inside_factor") == 0.75 - STEP
    assert ch[0]["factor"] == "or_inside_factor"
    assert lr2.update_factors(rows(80, -400, "INSIDE", 5) + rows(80, 300, "BROKEN_UP", 6), TODAY) == []  # once a day
    # better inside → steps UP, never above 1
    lr3 = Learner(tmp_path / "l3.json")
    lr3.d["factors"]["or_inside_factor"]["value"] = 0.98
    lr3.update_factors(rows(60, 600, "INSIDE", 7) + rows(60, -200, "BROKEN_UP", 8), TODAY)
    assert lr3.value("or_inside_factor") == 1.0
    # no significant difference → unchanged
    lr4 = Learner(tmp_path / "l4.json")
    lr4.update_factors(rows(60, 100, "INSIDE", 9) + rows(60, 100, "BROKEN_UP", 10), TODAY)
    assert lr4.value("or_inside_factor") == 0.75
    lr4.save()
    assert Learner(tmp_path / "l4.json").value("or_inside_factor") == 0.75


def test_the_floor_holds(tmp_path: Path) -> None:
    lr = Learner(tmp_path / "l.json")
    lr.d["factors"]["or_inside_factor"]["value"] = 0.5
    lr.update_factors(rows(80, -900, "INSIDE", 11) + rows(80, 500, "BROKEN_UP", 12), TODAY)
    assert lr.value("or_inside_factor") == 0.5


def test_expected_range_correction_is_shrunk_and_bounded(tmp_path: Path) -> None:
    lr = Learner(tmp_path / "l.json")
    assert lr.range_multiplier() == 1.0
    lr.seed_range([0.8] * 1000 + [1.2] * 200, "2018-11-27", "2026-12-08")
    m = lr.range_multiplier()
    assert 0.8 <= m < 1.0  # the archive's median 0.8, shrunk a little toward the owner's formula
    lr.add_range_obs("2026-12-14", 300.0, 200.0)
    assert lr.d["range"]["n"] == 1201
    lr.add_range_obs("2026-12-14", 300.0, 200.0)  # the same session twice counts once
    assert lr.d["range"]["n"] == 1201


def test_orb_is_kept_and_its_paper_stats_reported(tmp_path: Path) -> None:
    trades = [{"strategy": "orb_15m_confirmed", "status": "TARGET" if i < 4 else "STOP", "pnl": 900 if i < 4 else -300,
               "mode": "PAPER", "ts": f"2026-12-{i + 1:02d}T09:35:00+05:30"} for i in range(10)]  # fmt: skip
    r = evaluate(tmp_path / "orb.json", TODAY, "orb_15m_confirmed", trades)
    assert r["verdict"] == "KEEP"  # 40 % win rate: kept (owner 02:01), the numbers are shown
    assert r["stats"]["win_rate"] == 0.4
    assert r["stats"]["profit_factor"] == 2.0
    assert r["history_test"]["win_rate"] == 0.489


def test_desk_weights_follow_measured_accuracy_in_small_steps(tmp_path: Path) -> None:
    prior = {"orderbook": 0.30, "options": 0.20, "indicators": 0.25}
    out = []
    for i in range(80):
        win = i % 2 == 0
        out.append({"day": "2026-12-18", "side": "CE", "pnl": 500.0 if win else -400.0, "agents": {
            "orderbook": {"direction": "LONG" if win else "SHORT"},  # right every time
            "options": {"direction": "SHORT" if win else "LONG"},  # wrong every time
            "indicators": {"direction": "LONG"}}})  # a coin flip  # fmt: skip
    lr = Learner(tmp_path / "l.json")
    w = lr.update_desk_weights(out, prior, TODAY)
    assert w["orderbook"] > prior["orderbook"]
    assert w["options"] < prior["options"]
    assert all(abs(w[a] - prior[a]) <= 0.03 + 1e-9 for a in prior)  # one bounded step per session
    assert abs(sum(w.values()) - sum(prior.values())) < 0.02
    assert lr.d["desks"]["calls"]["orderbook"]["accuracy"] == 1.0
    few = Learner(tmp_path / "f.json").update_desk_weights(out[:10], prior, TODAY)
    assert few == prior  # under MIN_N scored calls: unchanged
