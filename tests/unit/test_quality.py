"""Trade-quality evaluator (owner 2026-12-12 21:05; spec §1–§8): the EV model's verdicts, hierarchical shrinkage,
sample sufficiency, out-of-sample check, agent calibration, VOC, the counterfactual ledger and the decision policy."""

from __future__ import annotations

import datetime as dt
import random
from pathlib import Path
from typing import Any

from agents.counterfactual import CounterfactualLedger
from agents.decision import MarketBias, decide
from agents.quality import QualityConfig, QualityModel, calibration, normalize_code, voc
from agents.risk import Quote
from shared.config import startup
from tests.unit.market_pin import market
from tests.unit.test_orchestrator import NOW, rep

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
CFG = startup()


def rows(n_days: int, per_day: int, mean: float, sd: float, *, strategy: str = "sweep", seed: int = 1,
         reason: str | None = None, side: str = "CE", regime: str = "TREND_UP") -> list[dict[str, Any]]:  # fmt: skip
    rnd = random.Random(seed)
    out = []
    d0 = dt.date(2026, 9, 1)
    for i in range(n_days):
        day = d0 + dt.timedelta(days=i)
        for k in range(per_day):
            x = rnd.gauss(mean, sd)
            gross = x + 80.0
            out.append({"day": day.isoformat(), "ts": f"{day.isoformat()}T11:{10 + k:02d}:00+05:30",
                        "strategy": strategy, "side": side, "regime": regime, "session": "MID", "reason": reason,
                        "pnl": round(x, 2), "gross": round(gross, 2), "costs": 80.0, "win": x > 0})  # fmt: skip
    return out


CAND = {"strategy": "sweep", "side": "CE", "regime": "TREND_UP", "session": "MID"}


def test_no_history_is_uncertain_never_a_veto() -> None:
    v = QualityModel([]).evaluate(CAND, "FLOW_AGAINST")
    assert v["verdict"] == "UNCERTAIN"
    assert abs(v["p_ev_negative"] - 0.5) < 1e-9
    assert v["size_factor"] == 0.5


def test_strong_negative_evidence_is_a_statistical_veto_confirmed_out_of_sample() -> None:
    v = QualityModel(rows(40, 2, -900.0, 1500.0)).evaluate(CAND)
    assert v["p_ev_negative"] >= 0.95
    assert v["sufficient"]
    assert v["oos"]["passed"]
    assert v["verdict"] == "STATISTICAL_VETO"


def test_twenty_observations_are_not_enough_by_default() -> None:
    v = QualityModel(rows(4, 5, -900.0, 1500.0)).evaluate(CAND)  # n 20, 4 sessions
    assert v["verdict"] == "UNCERTAIN"
    assert not v["sufficient"]


def test_a_wide_negative_estimate_is_not_proof() -> None:
    v = QualityModel(rows(40, 2, -100.0, 6000.0, seed=7)).evaluate(CAND)  # sample mean ≈ −770, sd 6,000
    assert v["ev"] < 0
    assert v["p_ev_negative"] < 0.95
    assert v["verdict"] == "UNCERTAIN"


def test_positive_expectancy_with_evidence_is_positive_and_full_size() -> None:
    v = QualityModel(rows(40, 2, 900.0, 1500.0)).evaluate(CAND)
    assert v["verdict"] == "POSITIVE"
    assert v["size_factor"] == 1.0


def test_small_cells_are_shrunk_toward_the_parent() -> None:
    base = rows(40, 2, 500.0, 1500.0)
    odd = rows(1, 2, -20000.0, 10.0, regime="RANGE", seed=9)  # two extreme trades in another regime
    m = QualityModel(base + odd)
    v = m.evaluate({**CAND, "regime": "RANGE"})
    assert v["ev"] > -20000 + 5000  # pulled well toward the parent, not taken at face value
    assert v["verdict"] != "STATISTICAL_VETO"


def test_a_reason_with_a_losing_record_lowers_the_estimate() -> None:
    base = rows(40, 2, 400.0, 1500.0)
    refused = rows(40, 1, -1500.0, 1200.0, reason="ABSORPTION_AGAINST", seed=5)
    m = QualityModel(base + refused)
    plain = m.evaluate(CAND)["ev"]
    with_reason = m.evaluate(CAND, "ABSORPTION_AGAINST")["ev"]
    assert with_reason < plain


def test_binary_decomposition_matches_its_formula() -> None:
    d = QualityModel(rows(40, 2, 300.0, 1500.0)).decomposition(CAND)
    assert abs(d["ev"] - (d["p_win"] * d["avg_win"] - (1 - d["p_win"]) * d["avg_loss"] - d["costs"])) < 3  # rounding
    assert abs(d["p_loss_breakeven"] - d["avg_win"] / (d["avg_win"] + d["avg_loss"])) < 1e-3


def test_an_uncalibrated_agent_gets_no_weight() -> None:
    m = QualityModel(rows(40, 2, 900.0, 1500.0))
    with_agent = m.evaluate(CAND, agent_p=0.01, agent_weight=0.0)
    assert with_agent["agent_adjustment"] == 0.0
    assert with_agent["verdict"] == "POSITIVE"


def test_calibration_metrics_and_weight() -> None:
    rnd = random.Random(2)
    pts = []
    for i in range(120):
        p = rnd.random()
        pts.append({"p_win": p, "win": rnd.random() < p, "refused": p < 0.5, "strategy": "s", "regime": "R",
                    "day": f"2026-10-{1 + i % 28:02d}"})  # fmt: skip
    c = calibration(pts, min_n=10)
    assert c["n"] == 120
    assert c["brier"] < 0.25  # informative forecasts beat a coin
    assert c["log_loss"] > 0
    assert len(c["buckets"]) == 10
    assert 0 <= c["false_veto_rate"] <= 1
    assert 0 < c["weight"] <= 0.5
    assert calibration(pts[:20])["weight"] == 0.0  # below calib_min_n


def test_voc_sign_and_groups() -> None:
    r = [{"pnl": 900.0, "vetoed_by": "A", "reason": "X", "strategy": "s", "regime": "R"},
         {"pnl": -400.0, "vetoed_by": "A", "reason": "Y", "strategy": "s", "regime": "R"},
         {"pnl": 50.0, "vetoed_by": None}]  # fmt: skip
    v = voc(r)
    assert v["total"] == 500.0  # + = the vetoes missed net profit
    assert v["by_reason"]["X"]["missed_winners"] == 1
    assert v["by_reason"]["Y"]["avoided_losers"] == 1
    assert v["n"] == 2


def test_two_day_owner_figures_give_the_stated_voc() -> None:
    winners = [6820.0, 6820.0, 6820.0]  # 3 × ≈ 20,460 / 3
    losers = [-17166.0]
    v = voc([{"pnl": x, "vetoed_by": "STRATEGIES_AGENT"} for x in [*winners, *losers]])
    assert v["total"] == 20460.0 - 17166.0


def _plan(**kw: Any) -> dict[str, Any]:
    return {"strategy": "sweep", "side": "CE", "strike": 25500.0, "symbol": "NSE:NIFTY-CE", "nifty_fut": 25500.0,
            "invalidation": 25470.0, "time_stop_min": 30, "delta": 0.5, "level_price": 25480.0,
            "management": {"stop_fut": 25470.0, "t1_pts": 40.0, "t2_pts": 80.0}, **kw}  # fmt: skip


def q(bid: float, ask: float) -> Quote:
    return Quote("NSE:NIFTY-CE", 25500.0, "CE", bid=bid, ask=ask, ltp=bid, age_sec=1.0)


def test_counterfactual_entry_at_ask_exit_at_bid_with_costs(tmp_path: Path) -> None:
    led = CounterfactualLedger(CFG, tmp_path / "l.json")
    t0 = dt.datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    r = led.record(
        t0,
        "k1",
        _plan(),
        q(100.0, 101.0),
        {
            "pipeline_verdict": "NOT_SELECTED",
            "vetoed_by": "SELECTION",
            "agent_verdict": "REFUSED",
            "reason": "FLOW_AGAINST",
        },
    )
    assert r is not None
    assert r["entry_premium"] == 101.05  # ask + one tick, never the mid
    assert led.record(t0, "k2", _plan(), None, {}) is None  # no quote → no hypothetical entry
    # the index falls through the stop: STOP, sold at bid − tick
    led.update(t0 + dt.timedelta(minutes=1), 25520.0, lambda _r: 104.0, 10.0)
    led.update(t0 + dt.timedelta(minutes=2), 25460.0, lambda _r: 90.0, 10.0)
    r = led.rows[0]
    assert r["status"] != "OPEN"
    assert r["exit_premium"] == 89.95
    assert r["costs"] > 0
    assert r["pnl"] == round((89.95 - 101.05) * 65 - r["costs"], 2)
    assert r["veto_effect"] == "PREVENTED_LOSS"
    assert r["mfe"] > 0
    assert r["mae"] < 0
    out = led.outcomes()
    assert out[0]["refused"]
    assert out[0]["pnl"] == r["pnl"]
    assert CounterfactualLedger(CFG, tmp_path / "l.json").rows[0]["pnl"] == r["pnl"]  # persisted


def test_decide_statistical_veto_blocks_uncertain_passes_with_half_size() -> None:
    snap = {"id": "S1", "stale": False}
    reps = {a: rep(a, "LONG", 60) for a in ("orderbook", "options", "indicators")}
    refused = {"setup_valid": False, "strategy": "sweep", "veto_reason_code": "FLOW_AGAINST"}
    plan = _plan()
    veto = {"sweep": {"verdict": "STATISTICAL_VETO", "ev": -800, "p_ev_negative": 0.99, "size_factor": 0.5}}
    d = decide(
        snap,
        reps,
        refused,
        [plan],
        MarketBias("BULLISH"),
        NOW,
        market=market("BULLISH", NOW),
        selected=plan,
        quality=veto,
    )
    assert d["decision"] == "NO_TRADE"
    assert d["vetoed_by"] == "STATISTICAL"
    unc = {"sweep": {"verdict": "UNCERTAIN", "ev": 50, "p_ev_negative": 0.45, "size_factor": 0.5}}
    d = decide(
        snap,
        reps,
        refused,
        [plan],
        MarketBias("BULLISH"),
        NOW,
        market=market("BULLISH", NOW),
        selected=plan,
        quality=unc,
    )
    assert d["decision"] == "LONG"  # the agent's refusal alone never blocks a valid code plan
    assert d["size_factor"] == 0.5
    assert "advisory refusal FLOW_AGAINST" in str(d["stages"])


def test_desk_conflict_requests_confirmation_instead_of_rejecting() -> None:
    snap = {"id": "S1", "stale": False}
    reps = {"orderbook": rep("orderbook", "LONG", 50), "options": rep("options", "LONG", 50),
            "indicators": rep("indicators", "SHORT", 80)}  # fmt: skip
    plan = _plan()
    d = decide(snap, reps, {"setup_valid": False}, [plan], MarketBias("BULLISH"), NOW, selected=plan,
               quality={"sweep": {"verdict": "UNCERTAIN", "size_factor": 0.5}},
               market=market("BULLISH", NOW))  # fmt: skip
    assert d["decision"] == "NO_TRADE"
    assert d["confirmation_requested"]


def test_reason_codes_are_normalised() -> None:
    assert normalize_code("flow against") == "FLOW_AGAINST"
    assert normalize_code("anything else") == "OTHER"


def test_thresholds_are_configurable() -> None:
    from agents.settings import Settings

    c = QualityConfig.from_settings(Settings())
    assert c.veto_p == 0.95
    assert c.n_floor == 30


def test_nothing_runs_in_shadow_mode() -> None:
    from agents.selection import DEFAULT_CONFIG
    from agents.settings import Settings

    s = Settings()
    assert DEFAULT_CONFIG["mode"] == "ACTIVE"
    assert s.trend_mode == "ACTIVE"
    assert s.orb_mode == "ACTIVE"
    assert not hasattr(s, "veto_mode")


def test_a_vetoed_selection_falls_to_the_next_positive_alternative(tmp_path: Path) -> None:
    from agents.orchestrator import _size_factor
    from tests.unit.test_agents import runtime

    o = runtime(tmp_path).orch
    o.sel_cfg = {**o.sel_cfg, "mode": "ACTIVE"}
    o.selection = {"result": "SELECTED", "regime": "TREND_UP", "selected": {"strategy": "a", "score": 70},
                   "alternatives": [{"strategy": "b", "final": 62}]}  # fmt: skip
    plans = [_plan(strategy="a"), _plan(strategy="b")]
    p = o._choose(plans, {"a": {"verdict": "STATISTICAL_VETO"}, "b": {"verdict": "POSITIVE"}})
    assert p is not None
    assert p["strategy"] == "b"
    assert p["selection_score"] == 62
    assert _size_factor({"size_factor": 0.5}) == 0.5
    assert _size_factor({"size_factor": 3}) == 1.0  # never above the existing limit
