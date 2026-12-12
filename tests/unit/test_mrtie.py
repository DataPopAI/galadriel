"""MRTIE evidence fusion (agents/mrtie.py; owner 2026-12-12 17:36) and its use in strategy selection."""

from __future__ import annotations

import datetime as dt
from typing import Any

from agents.mrtie import MRTIE, fuse
from agents.selection import _options_component, _trend_component, _trend_soft

NOW = dt.datetime(2026, 12, 14, 10, 30, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))


def _life(p: float = 0.6, imm: float = 0.5, **hi: Any) -> dict[str, Any]:
    h = {"accel_ratio": 1.0, "recent_slope": 0.2, "range_expansion": 1.0, "range_contraction": 1.0,
         "structure_30m": p, "extension_atr": 0.3, "pullback_of_leg": 0.1, "delta_divergence": False,
         "climax_bar": False, "structure_broken_against": False, "back_through_vwap": False}  # fmt: skip
    h.update(hi)
    return {"day": {"direction": "NEUTRAL", "health": "CONTINUING", "score": p, "er5": 0.6,
                    "components": {"structure": p, "displacement": p, "vwap": p, "ema15": p, "prior": 0.0},
                    "health_inputs": h, "bars": {"5m": 15, "15m": 5}},
            "immediate": {"parts": {"delta": imm, "return": imm, "ofi": imm}}}  # fmt: skip


def _view(
    flow: float | None = None,
    opt: float | None = None,
    fast: float | None = None,
) -> dict[str, Any]:
    v: dict[str, Any] = {"bars": [{"t": NOW, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1000.0}]}
    if flow is not None:
        f = flow if fast is None else fast
        v["orderbook"] = {"cvd": {"session": flow * 100.0, "slope": f, "quality": "OK"},
                          "imbalance": {"flow_FI_60s": f}, "absorption": []}  # fmt: skip
    if opt is not None:
        v["options"] = {"desk": {"writers": {"nwb": opt}, "pcr_change": opt * 0.2}, "rows": []}
        v["fut_buildup"] = {"15m": {"class": "LONG_BUILDUP" if opt > 0 else "SHORT_BUILDUP", "significant": True}}
    return v


def _run(life: dict[str, Any], view: dict[str, Any], plans: list[dict[str, Any]] | None = None,
         eng: MRTIE | None = None, risk: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    return (eng or MRTIE()).update(NOW, view, {}, plans or [], life, {"groups": {"multi_day": {"value": 0.0}}},
                                   risk=risk)  # fmt: skip


def test_correlated_desks_share_one_vote() -> None:
    fam = {"PRICE": {"value": 1.0, "reliability": 1.0}, "INDICATORS": {"value": 1.0, "reliability": 1.0},
           "ORDER_FLOW": {"value": -1.0, "reliability": 1.0}}  # fmt: skip
    f = fuse(fam)
    # price and the indicators (ρ 0.8) together weigh less than two independent votes would (2/3)
    assert f["weights"]["PRICE"] + f["weights"]["INDICATORS"] < 2 / 3
    assert f["n_eff"] < 3
    assert f["agreement"] is not None
    assert f["agreement"] < 1


def test_price_alone_never_sets_the_day_direction() -> None:
    r = _run(_life(0.8), _view())  # no order flow, no options
    assert r["day"]["direction"] == "NEUTRAL"
    assert r["day"]["unconfirmed_lean"] == "BULLISH"
    assert any("no order-flow / options confirmation" in x for x in r["explanation"])


def test_price_plus_order_flow_confirms() -> None:
    r = _run(_life(0.7), _view(flow=0.6))
    assert r["day"]["direction"] == "BULLISH"
    assert r["day"]["confirmed"]
    assert r["day"]["strength"] != "NONE"
    assert {c["family"] for c in r["fusion"]["contributions"]} >= {"PRICE", "ORDER_FLOW"}


def test_options_against_the_price_is_a_conflict_not_a_trend() -> None:
    r = _run(_life(0.7), _view(flow=0.5, opt=-0.9))
    assert "OPTIONS" in r["day"]["conflicts"]
    assert r["day"]["direction"] == "NEUTRAL"
    assert any(x.startswith("Conflict") for x in r["explanation"])


def test_risk_scales_strength_never_direction() -> None:
    calm = _run(_life(0.7), _view(flow=0.6))
    risky = _run(_life(0.7), _view(flow=0.6), risk={"d_day": True, "loss_used": 1.0, "regime_mixed": True})
    assert calm["day"]["direction"] == risky["day"]["direction"] == "BULLISH"
    assert risky["day"]["strength_value"] < calm["day"]["strength_value"]
    assert risky["uncertainty"]["value"] == 1.0


def test_accelerating_needs_order_flow_and_options_with_the_trend() -> None:
    life = _life(0.7, 0.6, accel_ratio=2.0, range_expansion=1.5)
    assert _run(life, _view(flow=0.6, opt=0.5))["day"]["health"] == "ACCELERATING"
    # the same price acceleration with the immediate flow turned against it is not acceleration
    assert _run(_life(0.7, -0.6, accel_ratio=2.0, range_expansion=1.5), _view(flow=0.6, opt=0.5))["day"][
        "health"] != "ACCELERATING"  # fmt: skip


def test_exhausted_needs_extension_plus_divergence_and_stalled_flow() -> None:
    life = _life(0.7, 0.0, extension_atr=0.8, delta_divergence=True)
    assert _run(life, _view(flow=0.6, opt=0.4, fast=0.0))["day"]["health"] == "EXHAUSTED"
    assert _run(_life(0.7, 0.6, extension_atr=0.8), _view(flow=0.6, opt=0.4))["day"]["health"] != "EXHAUSTED"


def test_a_price_only_break_is_fading_a_confirmed_one_is_reversing() -> None:
    eng = MRTIE()
    _run(_life(0.7), _view(flow=0.6, opt=0.4), eng=eng)
    assert eng.direction == "BULLISH"
    broke = {"structure_broken_against": True, "back_through_vwap": True}
    r = _run(_life(0.35, 0.4, **broke), _view(flow=0.6, opt=0.4), eng=eng)  # flow / options still with the trend
    assert r["day"]["health"] == "FADING"
    rev = [{"strategy": "fade_hi", "side": "PE", "archetype": "REVERSAL"}]
    r = _run(_life(0.35, -0.6, **broke), _view(flow=0.6, opt=-0.3, fast=-0.6), rev, eng=eng)
    assert r["day"]["health"] == "REVERSING"


def test_selection_uses_accelerating_and_exhausted() -> None:
    acc = {"day": {"direction": "BULLISH", "health": "ACCELERATING", "score": 0.6, "strength": "STRONG"},
           "fusion": {"agreement": 0.9, "families": {"OPTIONS": {"value": 0.5}}}}  # fmt: skip
    exh = {**acc, "day": {**acc["day"], "health": "EXHAUSTED"}}
    brk_acc = _trend_component(acc, "CE", "DIRECTIONAL_MOVE")
    brk_exh = _trend_component(exh, "CE", "DIRECTIONAL_MOVE")
    fade_acc = _trend_component(acc, "PE", "FADE")
    fade_exh = _trend_component(exh, "PE", "FADE")
    assert None not in (brk_acc, brk_exh, fade_acc, fade_exh)
    assert brk_acc > brk_exh  # type: ignore[operator]  # a with-trend breakout ranks higher while the trend accelerates
    assert fade_exh > fade_acc  # type: ignore[operator]  # a fade ranks higher once the trend is exhausted
    assert "FADING_AN_ACCELERATING_DAY_TREND" in _trend_soft(acc, "PE", "FADE")
    assert "DAY_TREND_EXHAUSTED" in _trend_soft(exh, "CE", "DIRECTIONAL_MOVE")
    assert _options_component(acc, "CE") == 75.0
    assert _options_component(acc, "PE") == 25.0
