"""Strategy selection and orchestration engine — the owner brief's ten scenarios (2026-12-12 16:13, §12), plus the
regime classifier, the compatibility matrix and the overfitting check."""

from __future__ import annotations

import datetime as dt
from typing import Any

from agents.compat import DEFAULTS, NON_ENTRY, expected_compat, seed_sql
from agents.perf import pbo, strategy_stats
from agents.regime import RegimeClassifier, regime_probs
from agents.selection import select

NOW = dt.datetime(2026, 12, 14, 10, 30)
MATRIX = {k: {**v, "source": "code default"} for k, v in DEFAULTS.items()}
GOOD_REPORTS = {a: {"direction": "LONG", "confidence": 70, "data_quality": "HIGH"}
                for a in ("orderbook", "options", "indicators")}  # fmt: skip


def regime(top: str, p: float = 0.7, mixed: bool = False) -> dict[str, Any]:
    rest = (1 - p) / 5
    probs = dict.fromkeys(("STRONG_BULL", "STRONG_BEAR", "RANGE", "VOL_EXPANSION", "COMPRESSION", "TRANSITION"), rest)
    probs[top] = p
    return {"regime": "TRANSITION" if mixed else top, "held_regime": top, "probabilities": probs,
            "confidence": p, "mixed": mixed, "coverage": 0.9, "direction": "UP", "direction_score": 0.5}  # fmt: skip


def plan(sid: str, side: str, arch: str, fam: str = "order_flow", blocked: str | None = None, **kw: Any) -> dict:
    return {"strategy": sid, "side": side, "archetype": arch, "family": fam, "blocked": blocked,
            "evidence": kw.pop("evidence", ["price", "options"]), "at_level": kw.pop("at_level", "R1 26,100"),
            "reward_risk": kw.pop("rr", 2.0), "invalidation": 26000.0, "time_stop_min": 30, **kw}  # fmt: skip


def view(slope: float = 3.0) -> dict[str, Any]:
    return {"orderbook": {"cvd": {"slope": slope}}}


def test_1_bull_regime_selects_the_strongest_bullish_breakout() -> None:
    plans = [plan("day_extreme_breakout", "CE", "BREAKOUT", "profile"),
             plan("vp_lvn_traversal", "CE", "MAGNET", "profile", evidence=[])]  # fmt: skip
    r = select(plans, regime("STRONG_BULL"), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    assert r["result"] == "SELECTED", r["no_trade_reason"]
    assert r["selected"]["strategy"] == "day_extreme_breakout"
    assert r["selected"]["direction"] == "LONG"


def test_2_bear_regime_selects_the_bearish_continuation() -> None:
    reps = {a: {"direction": "SHORT", "confidence": 70, "data_quality": "HIGH"} for a in GOOD_REPORTS}
    plans = [plan("tf_trend_pullback", "PE", "CONTINUATION", "price")]
    r = select(plans, regime("STRONG_BEAR"), MATRIX, {}, reps, view(-3.0), NOW)
    assert r["result"] == "SELECTED", r["no_trade_reason"]
    assert (r["selected"]["strategy"], r["selected"]["side"]) == ("tf_trend_pullback", "PE")


def test_3_range_ranks_mean_reversion_above_continuation() -> None:
    plans = [plan("sweep_reversal", "CE", "REVERSAL"), plan("absorption_breakout", "CE", "CONTINUATION")]
    r = select(plans, regime("RANGE"), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    scores = {c["strategy"]: c["score"] for c in r["candidates"]}
    rej = {x["strategy"] for x in r["rejected"]}
    assert "sweep_reversal" in scores
    assert "absorption_breakout" in rej or scores["sweep_reversal"] > scores["absorption_breakout"]


def test_4_a_weak_bearish_fade_does_not_veto_a_valid_bullish_breakout() -> None:
    plans = [plan("day_extreme_breakout", "CE", "BREAKOUT", "profile"),
             plan("sweep_reversal", "PE", "REVERSAL", evidence=[], rr=1.6, blocked="TWO_SIDED_MARKET")]  # fmt: skip
    r = select(plans, regime("STRONG_BULL"), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    assert r["result"] == "SELECTED", r["no_trade_reason"]
    assert r["selected"]["side"] == "CE"
    pe = [c for c in r["candidates"] if c["side"] == "PE"] + [x for x in r["rejected"] if x["side"] == "PE"]
    assert pe  # it was heard (as a candidate with a penalty or rejected on its own merits), never a veto


def test_5_no_valid_entry_is_no_trade() -> None:
    r = select([], regime("STRONG_BULL"), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    assert r["result"] == "NO_TRADE"
    assert r["selected"] is None
    blocked = [plan("absorption_breakout", "CE", "CONTINUATION", blocked="NOT_AT_KEY_LEVEL")]
    r2 = select(blocked, regime("STRONG_BULL"), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    assert r2["result"] == "NO_TRADE"
    assert r2["hard_vetoes"][0]["strategy"] == "absorption_breakout"


def test_6_identical_opportunities_cluster_under_one_primary() -> None:
    plans = [plan("day_extreme_breakout", "CE", "BREAKOUT", "profile"),
             plan("flow_surge_momentum", "CE", "BREAKOUT", "order_flow"),
             plan("absorption_breakout", "CE", "CONTINUATION", "order_flow")]  # fmt: skip
    r = select(plans, regime("STRONG_BULL"), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    assert len(r["clusters"]) == 1
    cl = r["clusters"][0]
    assert len(cl["supporting"]) == 2
    assert r["selected"]["strategy"] == cl["primary"]
    assert cl["support_bonus"] <= 10  # correlated signals are not counted as independent votes


def test_7_stale_data_is_a_hard_veto() -> None:
    plans = [plan("day_extreme_breakout", "CE", "BREAKOUT", blocked="STALE_QUOTE")]
    r = select(plans, regime("STRONG_BULL"), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    assert r["result"] == "NO_TRADE"
    assert "stale" in r["hard_vetoes"][0]["reason"]
    r2 = select([plan("day_extreme_breakout", "CE", "BREAKOUT")], regime("STRONG_BULL"), MATRIX, {}, GOOD_REPORTS,
                view(), NOW, global_veto="snapshot stale (21 s)")  # fmt: skip
    assert r2["result"] == "NO_TRADE"
    assert r2["no_trade_reason"].startswith("snapshot stale")


def test_8_a_risk_restriction_means_no_trade() -> None:
    r = select([plan("day_extreme_breakout", "CE", "BREAKOUT")], regime("STRONG_BULL"), MATRIX, {}, GOOD_REPORTS,
               view(), NOW, global_veto="risk: DAILY_LOSS_LIMIT")  # fmt: skip
    assert r["result"] == "NO_TRADE"
    assert r["hard_vetoes"][0]["reason"] == "risk: DAILY_LOSS_LIMIT"


def test_9_uncertain_regime_lowers_confidence_and_eligibility() -> None:
    p = [plan("vp_value_area_acceptance", "CE", "CONTINUATION", "profile")]
    clean = select(p, regime("TRANSITION", 0.7), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    mixed = select(p, regime("TRANSITION", 0.3, mixed=True), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    s_clean = clean["candidates"][0]["score"]
    assert not mixed["candidates"] or mixed["candidates"][0]["score"] < s_clean
    fade = [plan("fp_delta_divergence_reversal", "CE", "REVERSAL", "footprint")]
    ok = select(fade, regime("VOL_EXPANSION", 0.3), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    assert ok["candidates"]  # C ≈ 0.43 ≥ 0.35: eligible in a clear regime
    r = select(fade, regime("VOL_EXPANSION", 0.3, mixed=True), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    assert r["rejected"]
    assert "mixed" in r["rejected"][0]["reason"]  # < 0.45 when the regime is mixed


def _items(sid: str, r: float, n: int, regime6: str = "STRONG_BULL") -> list[dict[str, Any]]:
    return [{"strategy": sid, "R": r, "regime6": regime6, "exit_ts": f"2026-11-{1 + i % 28:02d}T10:00:00",
             "pnl": r * 1000} for i in range(n)]  # fmt: skip


def test_10_deteriorating_performance_lowers_the_ranking() -> None:
    plans = [plan("day_extreme_breakout", "CE", "BREAKOUT", "profile"),
             plan("flow_surge_momentum", "CE", "BREAKOUT", "order_flow", evidence=["price"])]  # fmt: skip
    good = strategy_stats(_items("day_extreme_breakout", 0.6, 40) + _items("flow_surge_momentum", 0.1, 40))
    r1 = select(plans, regime("STRONG_BULL"), MATRIX, good, GOOD_REPORTS, view(), NOW)
    assert r1["selected"]["strategy"] == "day_extreme_breakout"
    bad = strategy_stats(_items("day_extreme_breakout", -0.5, 40) + _items("flow_surge_momentum", 0.4, 40))
    r2 = select(plans, regime("STRONG_BULL"), MATRIX, bad, GOOD_REPORTS, view(), NOW)
    assert r2["selected"]["strategy"] == "flow_surge_momentum"


def test_missing_components_are_left_out_not_neutral() -> None:
    r = select([plan("day_extreme_breakout", "CE", "BREAKOUT")], regime("STRONG_BULL"), MATRIX, {}, {}, {}, NOW)
    c = r["candidates"][0]
    assert {"performance", "profit", "orderflow"} <= set(c["missing"])
    assert c["coverage"] < 1


def test_small_samples_never_drive_performance() -> None:
    st = strategy_stats(_items("day_extreme_breakout", -2.0, 5))
    r = select([plan("day_extreme_breakout", "CE", "BREAKOUT")], regime("STRONG_BULL"), MATRIX, st, GOOD_REPORTS,
               view(), NOW)  # fmt: skip
    assert r["candidates"][0]["components"]["performance"] is None
    late = strategy_stats(_items("day_extreme_breakout", 1.0, 30), asof=dt.date(2026, 11, 2))
    assert late["day_extreme_breakout|*|*"]["n"] == 2  # only the trades exited before the as-of date (no look-ahead)


def test_matrix_covers_every_entry_strategy_and_is_side_aware() -> None:
    from pathlib import Path

    import yaml

    reg = yaml.safe_load(Path("spec/strategy_registry.yaml").read_text())
    entries = {s["id"] for s in reg["strategies"] if s["auction_relation"] != "NOT_AN_ENTRY"}
    assert entries <= set(DEFAULTS)
    assert set(NON_ENTRY) == {s["id"] for s in reg["strategies"]} - entries
    up = {"STRONG_BULL": 1.0}
    row = DEFAULTS["tf_trend_pullback"]
    assert expected_compat(row, "CE", up) == 1.0
    assert expected_compat(row, "PE", up) == 0.1
    assert "INSERT INTO galadriel.strategy_regime_compat" in seed_sql()


def test_regime_probabilities_and_hysteresis() -> None:
    bull = regime_probs({"D": 0.8, "T": 0.9, "V": 0.1, "B": 0.1, "U": 0.1})
    assert max(bull, key=lambda k: bull[k]) == "STRONG_BULL"
    rng = regime_probs({"D": 0.0, "T": 0.1, "V": -0.1, "B": 0.9, "U": 0.6})
    assert max(rng, key=lambda k: rng[k]) == "RANGE"
    flat = regime_probs({"D": None, "T": None, "V": None, "B": None, "U": None})
    assert abs(sum(flat.values()) - 1) < 0.01
    rc = RegimeClassifier()
    t0 = dt.datetime(2026, 12, 14, 10, 0)

    def bar(i: int) -> list[dict[str, Any]]:
        return [{"t": t0 + dt.timedelta(minutes=5 * i), "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]

    rep = {"score": 0.0, "components": {}}
    ctx: dict[str, Any] = {}
    first = rc.update(ctx, [], bar(0), None, rep, None, t0)["held_regime"]
    assert first in bull  # any label to start with; it must not flip on one changed bar below the lead rule
    rc.update(ctx, [], bar(1), None, rep, None, t0 + dt.timedelta(minutes=5))
    assert rc.current == first


def test_pbo_flags_noise_selection() -> None:
    import random

    random.seed(3)
    noise = [[random.gauss(0, 1) for _ in range(400)] for _ in range(6)]
    assert pbo(noise)["pbo"] > 0.2
    real = [[random.gauss(0.5, 1) for _ in range(400)]] + [[random.gauss(0, 1) for _ in range(400)] for _ in range(5)]
    assert pbo(real)["pbo"] < 0.2


def test_allocation_leaderboard_memory_and_independent_opportunities() -> None:
    plans = [plan("day_extreme_breakout", "CE", "BREAKOUT", "profile"),
             plan("flow_surge_momentum", "CE", "BREAKOUT", "order_flow"),
             plan("vp_lvn_traversal", "CE", "MAGNET", "profile"),
             plan("sweep_reversal", "PE", "REVERSAL", blocked="STALE_QUOTE")]  # fmt: skip
    mem = {"day_extreme_breakout": {"record": {"n": 4}, "by_regime": {}, "lessons": ["broke and held twice"]}}
    r = select(plans, regime("STRONG_BULL"), MATRIX, {}, GOOD_REPORTS, view(), NOW, memory=mem)
    assert r["result"] == "SELECTED"
    al = r["allocation"]
    assert 0.5 <= al["risk_fraction"] <= 1.0  # a multiplier on the existing limit, never above it
    st = {x["strategy"]: x["status"] for x in r["leaderboard"]}
    assert st[r["selected"]["strategy"]] == "SELECTED"
    assert "SUPPORTING" in st.values()
    assert st["sweep_reversal"] == "INELIGIBLE"
    sel = next(c for c in r["candidates"] if c["strategy"] == "day_extreme_breakout")
    assert sel["memory"]["lessons"] == ["broke and held twice"]  # memory is evidence on the candidate, not a vote
    mixed = select(plans, regime("STRONG_BULL", 0.35, mixed=True), MATRIX, {}, GOOD_REPORTS, view(), NOW)
    if mixed["allocation"]:
        assert mixed["allocation"]["risk_fraction"] <= al["risk_fraction"]


def test_breakout_behaviour_raises_expansion_and_frequency_reliability_are_tracked() -> None:
    base = {"D": 0.2, "T": 0.3, "V": 0.0, "B": 0.4, "U": 0.5}
    p0 = regime_probs({**base, "Bk": 0.0})
    p1 = regime_probs({**base, "Bk": 1.0})
    assert p1["VOL_EXPANSION"] > p0["VOL_EXPANSION"]
    assert p1["RANGE"] < p0["RANGE"]
    items = [{**x, "pred_p": 0.6} for x in _items("day_extreme_breakout", 0.5, 30)]
    c = strategy_stats(items)["day_extreme_breakout|*|*"]
    assert c["trades_per_session"] > 0
    assert c["reliability_gap"] == -0.4  # promised 60 %, delivered 100 %
