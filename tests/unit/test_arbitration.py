"""Strategy arbitration (owner 2026-12-06): regime gate, independent confirmation, two-sided market."""

from __future__ import annotations

import datetime as dt

from engine.plumbing.clock import IST
from engine.strat.arbitration import (
    ARCHETYPE,
    confirmed_breakout,
    evidence,
    family_of,
    market_read,
    market_two_sided,
    regime_block,
    two_sided,
)

NOW = dt.datetime(2026, 12, 4, 11, 31, tzinfo=IST)


def test_regime_gate() -> None:
    assert regime_block("CONTINUATION", "CE", "BALANCE") == "REGIME_BALANCE_NO_CONTINUATION"
    assert regime_block("REVERSAL", "PE", "BALANCE") is None
    assert regime_block("REVERSAL", "PE", "IMBALANCE_UP") == "REGIME_TREND_UP_NO_PE"
    assert regime_block("CONTINUATION", "CE", "IMBALANCE_UP") is None
    assert regime_block("MAGNET", "CE", "IMBALANCE_DOWN") == "REGIME_TREND_DOWN_NO_CE"
    assert regime_block("CONTINUATION", "PE", "UNDEFINED") is None
    # a reversal may fade a trend only when price is stretched from VWAP (Execution §3.A.1b)
    assert regime_block("REVERSAL", "CE", "IMBALANCE_DOWN", vwap_z=-2.6) is None
    assert regime_block("REVERSAL", "CE", "IMBALANCE_DOWN", vwap_z=-1.2) == "REGIME_TREND_DOWN_NO_CE"
    assert regime_block("CONTINUATION", "CE", "IMBALANCE_DOWN", vwap_z=-3.0) == "REGIME_TREND_DOWN_NO_CE"


def test_every_entry_strategy_has_an_archetype_and_a_family() -> None:
    from engine.strat.registry import load_registry

    reg = load_registry(15.0, 15.0)
    for e in reg.entry_capable():
        assert e.id in ARCHETYPE, e.id
        assert family_of(e.id, e.raw.get("family")) in {"order_flow", "profile", "price", "options", "time"}


def test_same_family_agreement_is_one_vote() -> None:
    # 2026-12-04 11:31: sweep_reversal + vp_value_area_acceptance — different families, so that one counts;
    # two order-flow setups agreeing do not confirm each other
    assert evidence("CE", "order_flow", [("trapped_reversal", "order_flow")], {}) == []
    assert evidence("CE", "order_flow", [("vp_value_area_acceptance", "profile")], {}) == [
        "vp_value_area_acceptance (profile)"
    ]


def test_measured_evidence_from_other_families() -> None:
    view = {
        "orderbook": {"cvd": {"slope": 250.0}},
        "options": {"desk": {"atm_strike": 25800}, "rows": [
            {"strike": 25750, "type": "PE", "oi_change": 90000}, {"strike": 25800, "type": "CE", "oi_change": 20000},
            *({"strike": k, "type": "CE", "oi_change": 0} for k in (25850, 25900, 25950)),
            {"strike": 26200, "type": "CE", "oi_change": 900000}]},  # far from ATM: ignored
    }  # fmt: skip
    ev = evidence("CE", "profile", [], view)
    assert any(e.startswith("order flow: CVD slope +250") for e in ev)
    assert any(e.startswith("options: put writers adding") for e in ev)
    assert not any(e.startswith("order flow") for e in evidence("CE", "order_flow", [], view))  # own family
    assert evidence("PE", "profile", [], view) == []  # both point up: nothing confirms a PE


def test_two_sided_market() -> None:
    fired = [{"ts": "2026-12-04T11:25:00+05:30", "strategy": "sweep_reversal", "dir": "PE"},
             {"ts": "2026-12-04T11:30:00+05:30", "strategy": "vp_lvn_traversal", "dir": "CE"}]  # fmt: skip
    assert two_sided(fired, "CE", NOW) == "sweep_reversal fired PE 6 min ago"
    assert two_sided(fired, "PE", NOW) == "vp_lvn_traversal fired CE 1 min ago"
    assert two_sided(fired, "CE", NOW + dt.timedelta(minutes=10)) is None


def test_a_refuted_opposite_signal_is_not_a_two_sided_market() -> None:
    """2026-12-04 10:07: a PE fired at the low before the sweep reclaimed; price then ran 100 pts up."""
    fired = [{"ts": "2026-12-04T11:27:00+05:30", "strategy": "divergence_reversal", "dir": "PE",
              "price": 25590.0, "level_price": 25595.0}]  # fmt: skip
    assert two_sided(fired, "CE", NOW, 25690.0) is None  # 95 pts through its level: refuted
    assert two_sided(fired, "CE", NOW, 25600.0) is not None  # still around its level: two-sided
    assert two_sided(fired, "CE", NOW) is not None  # no price: unchanged behaviour


def test_refutation_distance_is_the_volatility_scaled_tolerance() -> None:
    fired = [{"ts": "2026-12-04T11:27:00+05:30", "strategy": "flow_ofi_thin_book", "dir": "PE", "price": 25680.0,
              "level_price": None}]  # fmt: skip
    assert two_sided(fired, "CE", NOW, 25700.0, refuted_pts=25.0) is not None  # 20 pts on a fast day: alive
    assert two_sided(fired, "CE", NOW, 25700.0, refuted_pts=12.0) is None  # 20 pts on a quiet day: refuted


def test_a_level_less_flow_signal_expires_when_its_flow_turns() -> None:
    """Owner 2026-12-06 11:03: an OFI burst PE is a second opinion only while OFI still points down."""
    fired = [{"ts": "2026-12-04T11:28:00+05:30", "strategy": "flow_ofi_thin_book", "dir": "PE", "price": 25680.0,
              "level_price": None}]  # fmt: skip
    assert two_sided(fired, "CE", NOW, 25686.0, 25.0, {"ofi": 120.0, "cvd_slope": 3.0}) is None  # flow turned up
    assert two_sided(fired, "CE", NOW, 25686.0, 25.0, {"ofi": -80.0, "cvd_slope": 3.0}) is not None  # still down
    assert two_sided(fired, "CE", NOW, 25686.0, 25.0, {"ofi": None}) is not None  # unknown: price test (6 < 25)


def test_a_confirmed_breakout_overrides_a_two_sided_market() -> None:
    """Owner 2026-12-07 15:12: while price holds beyond a broken session extreme, trades with the break ignore
    opposite signals and trades against it are blocked; back inside, the break has failed."""
    fired = [{"ts": "2026-12-04T11:20:00+05:30", "strategy": "day_extreme_breakout", "dir": "CE", "price": 25931.0,
              "level_price": 25920.0},
             {"ts": "2026-12-04T11:28:00+05:30", "strategy": "flow_ofi_thin_book", "dir": "PE", "price": 25935.0,
              "level_price": None}]  # fmt: skip
    b = confirmed_breakout(fired, NOW, 25940.0)
    assert b is not None
    assert (b["side"], b["level"]) == ("CE", 25920.0)
    assert confirmed_breakout(fired, NOW, 25915.0) is None  # back inside the old high: a failed break
    assert confirmed_breakout(fired, NOW + dt.timedelta(minutes=20), 25940.0) is None  # older than 15 min
    assert regime_block("BREAKOUT", "CE", "IMBALANCE_DOWN") is None
    assert regime_block("BREAKOUT", "CE", "BALANCE") is None


def _trend_view(up: bool = True) -> dict[str, object]:
    k = 1.0 if up else -1.0
    bars = [
        {
            "t": f"2026-12-04T11:{i:02d}:00+05:30",
            "o": 25900 + k * 3 * i,
            "h": 25904 + k * 3 * i,
            "l": 25898 + k * 3 * i,
            "c": 25902 + k * 3 * i,
            "v": 1000.0,
            "delta": k * 300.0,
        }
        for i in range(15)
    ]
    return {
        "bars": bars,
        "orderbook": {"atr_1m": 10.0, "cvd": {"slope": k * 4.0}},
        "ind_live": {"vwap": {"value": 25900.0 - k * 10, "slope": k * 0.3}, "auction": {"auction_state": "BALANCE"}},
    }


def test_market_read_scores_all_the_evidence() -> None:
    """Owner 2026-12-07 15:30: two-sidedness from all the data together, not one signal."""
    r = market_read(_trend_view(), 25945.0)
    assert r["score"] is not None
    assert r["score"] > 0.6
    assert set(r["parts"]) == {"vwap", "vwap_slope", "cvd", "delta", "move", "structure", "auction"}
    assert market_read(_trend_view(up=False), 25855.0)["score"] < -0.6
    assert market_read({}, None) == {"score": None, "parts": {}, "n": 0}


def test_a_lone_flow_signal_against_a_one_sided_market_is_not_two_sided() -> None:
    fired = [{"ts": "2026-12-04T11:29:00+05:30", "strategy": "flow_ofi_thin_book", "dir": "PE", "price": 25944.0,
              "level_price": None}]  # fmt: skip
    fam = {"flow_ofi_thin_book": "order_flow", "sweep_reversal": "order_flow", "vp_lvn_traversal": "profile"}.get
    flow = {"ofi": -40.0, "cvd_slope": 4.0}
    up = market_read(_trend_view(), 25945.0)
    ms = market_two_sided(fired, "CE", NOW, 25945.0, 12.0, flow, up, lambda s: fam(s) or "order_flow")
    assert ms["two_sided"] is None
    assert "not two-sided" in ms["note"]
    flat = {"score": 0.05, "parts": {}}
    assert market_two_sided(fired, "CE", NOW, 25945.0, 12.0, flow, flat, lambda s: fam(s) or "x")["two_sided"]
    two = [*fired, {"ts": "2026-12-04T11:30:00+05:30", "strategy": "vp_lvn_traversal", "dir": "PE",
                    "price": 25944.0, "level_price": 25946.0}]  # fmt: skip
    ms2 = market_two_sided(two, "CE", NOW, 25945.0, 12.0, flow, up, lambda s: fam(s) or "x")
    assert ms2["two_sided"] is not None  # opposite evidence from two families
    assert ms2["families"] == ["order_flow", "profile"]


def test_the_regime_label_yields_to_a_one_sided_read() -> None:
    assert regime_block("CONTINUATION", "CE", "BALANCE", read=0.1) == "REGIME_BALANCE_NO_CONTINUATION"
    assert regime_block("CONTINUATION", "CE", "BALANCE", read=0.45) is None
    assert regime_block("CONTINUATION", "CE", "IMBALANCE_DOWN", read=0.45) == "REGIME_TREND_DOWN_NO_CE"
    assert regime_block("CONTINUATION", "CE", "IMBALANCE_DOWN", read=0.65) is None
    assert regime_block("REVERSAL", "CE", "IMBALANCE_DOWN", read=0.65) == "REGIME_TREND_DOWN_NO_CE"
    assert regime_block("REVERSAL", "PE", "BALANCE", vwap_z=1.0, read=0.7) == "AGAINST_ONE_SIDED_MARKET"
    assert regime_block("REVERSAL", "PE", "BALANCE", vwap_z=2.5, read=0.7) is None  # stretched: may fade
    assert regime_block("REVERSAL", "PE", "BALANCE", vwap_z=1.0, read=0.3) is None  # mildly against: allowed
    # owner 2026-12-07 18:39: a reversal against a short-term trend (read -0.45) is refused from 0.4
    assert regime_block("REVERSAL", "CE", "BALANCE", vwap_z=-1.0, read=-0.45) == "AGAINST_ONE_SIDED_MARKET"
