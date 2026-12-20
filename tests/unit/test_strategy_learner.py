"""The S/R battle learning engine (agents/strategy_learner.py): grading, re-admission, safe-bounded changes,
proposals-only settings and rollback."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from agents import strategy_learner as sl
from engine.ind import sr_battle

IST = sl.IST


def _bars_up(day: dt.date, start: float = 175.0, step: float = 0.5, n: int = 300):
    t0 = dt.datetime.combine(day, dt.time(9, 15), IST)
    out = []
    p = start
    for i in range(n):
        out.append((t0 + dt.timedelta(minutes=i), p + 1.0, p - 0.2, p + 0.5))
        p += step
    return out


def _cand(day: dt.date, *, disp: float, passed: bool, fam: str = "O_CONTESTED_BREAKOUT_BUY", minute: int = 0,
          tier: str = "WEAK", untuned=None, target=None):  # fmt: skip
    t = dt.datetime.combine(day, dt.time(10, 0), IST) + dt.timedelta(minutes=minute)
    return {"family": fam, "level_id": "L1", "t": t.isoformat(), "bar_min": 5, "direction": "BUY",
            "entry": 200.0, "stop": 190.0, "target": target, "passed": passed, "untuned": untuned or [],
            "m": {"disp": disp, "tier": tier, "rr": 2.0, "q": 60.0, "atr": 10.0, "stop_buf": 0.2}}  # fmt: skip


def test_outcome_stop_first_and_target():
    assert sl.outcome([(105, 89, 100)], True, 100, 90, 110) == -1.0  # both touched: stop first
    assert sl.outcome([(111, 95, 100)], True, 100, 90, 110) == 1.0
    assert sl.outcome([(101, 95, 104)], True, 100, 90, None) == 0.4  # marked to market
    assert sl.outcome([(101, 95, 96)], False, 100, 110, 80) == 0.4


def test_admitted_reproduces_and_untuned_blocks():
    base = sr_battle.current_params()
    day = dt.date(2026, 12, 1)
    c = _cand(day, disp=0.25, passed=False)  # WEAK needs 0.30
    assert not sl.admitted(c, base, base)
    assert sl.admitted(c, {**base, "REBREAK_DISP_TIERS.WEAK": 0.25}, base)
    c2 = _cand(day, disp=0.5, passed=False, untuned=["13:pressure against"])
    assert not sl.admitted(c2, {**base, "REBREAK_DISP_TIERS.WEAK": 0.1}, base)


def test_learn_applies_one_bounded_change_and_logs(tmp_path: Path):
    base = sr_battle.current_params()
    days = [dt.date(2026, 11, 1) + dt.timedelta(days=i) for i in range(25)]
    bars = {d: _bars_up(d) for d in days}
    cands = []
    for d in days:  # a winning setup that today's 0.30 WEAK floor rejects (0.27)
        cands.append(_cand(d, disp=0.27, passed=False, minute=0))
    gs = sl.grade(cands, lambda d: bars[d])
    assert all(g.r_actual and g.r_actual > 0 for g in gs)
    rep = sl.learn(gs, base, tmp_path, dt.datetime(2026, 12, 1, 16, 5, tzinfo=IST))
    ch = rep["change"]
    assert ch
    assert ch["param"] == "REBREAK_DISP_TIERS.WEAK"
    assert 0.30 * 0.85 - 1e-9 <= ch["new"] < 0.30  # at most 15 % a step
    ov = json.loads((tmp_path / "overrides.json").read_text())
    assert ov["params"]["REBREAK_DISP_TIERS.WEAK"] == ch["new"]
    assert ov["history"][-1]["state"] == "TRIAL"
    assert "CHANGE" in (tmp_path / "changes.jsonl").read_text()
    # the volume / delta limits and RR are never applied, only proposed
    assert not set(ov["params"]) & set(sl.PROPOSE)


def test_too_few_trades_changes_nothing(tmp_path: Path):
    base = sr_battle.current_params()
    days = [dt.date(2026, 11, 1) + dt.timedelta(days=i) for i in range(5)]
    bars = {d: _bars_up(d) for d in days}
    gs = sl.grade([_cand(d, disp=0.27, passed=False) for d in days], lambda d: bars[d])
    rep = sl.learn(gs, base, tmp_path, dt.datetime(2026, 12, 1, 16, 5, tzinfo=IST))
    assert rep["change"] is None
    assert "NO_CHANGE" in (tmp_path / "changes.jsonl").read_text()


def test_rollback_when_change_underperforms(tmp_path: Path):
    base = {**sr_battle.current_params(), "REBREAK_DISP_TIERS.WEAK": 0.26}
    chg = dt.datetime(2026, 12, 1, 16, 5, tzinfo=IST)
    (tmp_path / "overrides.json").write_text(
        json.dumps(
            {
                "params": {"REBREAK_DISP_TIERS.WEAK": 0.26},
                "history": [
                    {
                        "param": "REBREAK_DISP_TIERS.WEAK",
                        "old": 0.30,
                        "new": 0.26,
                        "ts": chg.isoformat(),
                        "state": "TRIAL",
                    }
                ],
            }
        )
    )
    days = [dt.date(2026, 12, 2) + dt.timedelta(days=i) for i in range(12)]
    bars = {d: _bars_up(d, start=225.0, step=-0.5) for d in days}  # the newly admitted setups all lose
    gs = sl.grade([_cand(d, disp=0.27, passed=True) for d in days], lambda d: bars[d])
    rep = sl.learn(gs, base, tmp_path, dt.datetime(2026, 12, 14, 16, 5, tzinfo=IST))
    assert rep["rollback"]
    assert rep["rollback"]["back_to"] == 0.30
    ov = json.loads((tmp_path / "overrides.json").read_text())
    assert ov["params"]["REBREAK_DISP_TIERS.WEAK"] == 0.30
    assert ov["history"][-1]["state"] == "ROLLED_BACK"
    assert rep["change"] is None


def test_apply_overrides_only_learnable(tmp_path: Path):
    keep = sr_battle.current_params()
    try:
        p = tmp_path / "o.json"
        p.write_text(json.dumps({"params": {"REBREAK_DISP_TIERS.WEAK": 0.27, "LIVE_TRADING": 1, "QUALITY_MIN": 45}}))
        done = sr_battle.apply_overrides(p)
        assert done == {"REBREAK_DISP_TIERS.WEAK": 0.27, "QUALITY_MIN": 45.0}
        assert sr_battle.REBREAK_DISP_TIERS["WEAK"] == 0.27
        assert sr_battle.apply_overrides(tmp_path / "missing.json") == {}
    finally:
        sr_battle.apply_overrides_dict(keep)


def test_review_uses_gate_and_never_decides():
    class Gate:
        def call(self, role, model, system, user, **kw):
            assert role == "LEARNER"

            r = type("R", (), {})()
            r.obj = {"summary": "ok", "flags": ["O few trades"], "apply": "x"}
            return r

    out = sl.review({"graded": 3}, Gate(), "m", dt.datetime(2026, 12, 1, tzinfo=IST))
    assert out == {"summary": "ok", "flags": ["O few trades"]}
