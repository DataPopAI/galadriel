"""BUILD_PLAN 9.3 — one golden test per trigger, from its registry ``entry_rule`` (FUNCTION_CATALOG §5.8).

Each case sits on the rule's boundary: the registered parameter value fires, one step short does not,
and the mirror fires the other side. A missing input is FIELD_NOT_BUILT or INPUT_NULL, never a guess.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from engine.strat.registry import Registry, load_registry
from engine.strat.triggers import NOT_BUILT, run_trigger


@pytest.fixture(scope="module")
def reg() -> Registry:
    return load_registry(15, 15)


NOW = dt.datetime(2026, 12, 4, 10, 10, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
CONF_NS = int((NOW - dt.timedelta(minutes=3)).timestamp() * 1e9)


def fire(reg: Registry, sid: str, **x: Any) -> str | None:
    r = run_trigger(reg.get(sid), x)
    assert r.status in ("FIRED", "NONE"), (r.status, r.missing)
    return r.direction


def test_ofi_thin_book(reg: Registry) -> None:
    base = {"price": 25000.0, "ofi_multilevel": 120.0, "ofi_abs_pctile": 85.0, "depth_pctile": 30.0}
    assert fire(reg, "flow_ofi_thin_book", **base) == "CE"
    assert fire(reg, "flow_ofi_thin_book", **{**base, "ofi_multilevel": -5.0}) == "PE"
    assert fire(reg, "flow_ofi_thin_book", **{**base, "ofi_abs_pctile": 84.9}) is None
    assert (
        fire(reg, "flow_ofi_thin_book", **{**base, "depth_pctile": 30.1}) is None
    )  # the depth condition is the mechanism


def test_queue_imbalance(reg: Registry) -> None:
    base = {"price": 1.0, "best_bid_qty": 800.0, "best_ask_qty": 200.0, "best_queue_p50": 150.0}
    assert fire(reg, "flow_queue_imbalance", **base) == "CE"  # I = 0.6
    assert fire(reg, "flow_queue_imbalance", **{**base, "best_ask_qty": 210.0}) is None
    assert fire(reg, "flow_queue_imbalance", **{**base, "best_queue_p50": 250.0}) is None  # thin queue


def test_jump_followthrough(reg: Registry) -> None:
    base = {"price": 1.0, "jump_stat": 9.0, "jump_n": 375, "bar_delta": 400.0}
    assert fire(reg, "flow_jump_followthrough", **base) == "CE"
    assert fire(reg, "flow_jump_followthrough", **{**base, "jump_stat": -9.0, "bar_delta": -1.0}) == "PE"
    assert fire(reg, "flow_jump_followthrough", **{**base, "bar_delta": -1.0}) is None  # flow disagrees
    assert fire(reg, "flow_jump_followthrough", **{**base, "jump_stat": 3.0}) is None  # below the 1% critical value


def test_value_area_acceptance(reg: Registry) -> None:
    base = {"price": 25110.0, "vah": 25100.0, "val": 25000.0, "minutes_outside_va": 10, "volume_outside_pctile": 60.0,
            "cvd_slope": 2.0, "maturity": 0.25}  # fmt: skip
    r = run_trigger(reg.get("vp_value_area_acceptance"), base)
    assert r.direction == "CE"
    assert r.level_id == "VAH"
    assert fire(reg, "vp_value_area_acceptance", **{**base, "minutes_outside_va": 9}) is None  # a probe
    assert fire(reg, "vp_value_area_acceptance", **{**base, "cvd_slope": -1.0}) is None
    assert fire(reg, "vp_value_area_acceptance", **{**base, "price": 24990.0, "cvd_slope": -1.0}) == "PE"
    assert fire(reg, "vp_value_area_acceptance", **{**base, "maturity": 0.2}) is None


def test_lvn_traversal(reg: Registry) -> None:
    base = {"price": 25052.0, "lvn_zones": [(25040.0, 25060.0)], "cvd_slope": 1.0, "ofi_multilevel": 3.0}
    assert fire(reg, "vp_lvn_traversal", **base) == "CE"
    assert fire(reg, "vp_lvn_traversal", **{**base, "price": 25036.0}) == "CE"  # within the 5-pt entry buffer
    assert fire(reg, "vp_lvn_traversal", **{**base, "price": 25034.0}) is None
    assert fire(reg, "vp_lvn_traversal", **{**base, "ofi_multilevel": -3.0}) is None  # flow split


def test_ib_extension(reg: Registry) -> None:
    base = {"price": 25111.0, "ib_high": 25100.0, "ib_low": 25000.0, "cvd_slope": 1.0, "cvd_slope_abs_pctile": 70.0}
    assert fire(reg, "vp_ib_extension", **base) == "CE"
    assert fire(reg, "vp_ib_extension", **{**base, "price": 25110.0}) is None  # must EXCEED edge + 10
    assert fire(reg, "vp_ib_extension", **{**base, "cvd_slope_abs_pctile": 69.0}) is None
    assert fire(reg, "vp_ib_extension", **{**base, "price": 24989.0, "cvd_slope": -1.0}) == "PE"


def test_unfinished_auction_return(reg: Registry) -> None:
    base = {"price": 25000.0, "unfinished_levels": [25030.0, 24900.0], "atr": 40.0, "cvd_slope": 1.0}
    r = run_trigger(reg.get("fp_unfinished_auction_return"), base)
    assert r.direction == "CE"
    assert r.target_price == 25030.0
    assert fire(reg, "fp_unfinished_auction_return", **{**base, "cvd_slope": -1.0}) is None  # flow required
    assert fire(reg, "fp_unfinished_auction_return", **{**base, "unfinished_levels": [25033.0]}) is None


def test_delta_divergence_at_level(reg: Registry) -> None:
    base = {"price": 1.0, "bar_delta_divergence": "BEARISH", "dist_nearest_level": 10.0}
    assert fire(reg, "fp_delta_divergence_reversal", **base) == "PE"
    assert fire(reg, "fp_delta_divergence_reversal", **{**base, "bar_delta_divergence": "BULLISH"}) == "CE"
    assert fire(reg, "fp_delta_divergence_reversal", **{**base, "dist_nearest_level": 10.5}) is None  # open space


def test_absorption_at_naked_poc(reg: Registry) -> None:
    base = {"price": 25000.0, "absorption": {"price": 25003.0, "aggressor": "SELL"}, "naked_poc_prices": [24996.0]}
    assert fire(reg, "conf_absorption_at_naked_poc", **base) == "CE"  # the absorbing side (buyers) wins
    buy = {**base, "absorption": {"price": 25003.0, "aggressor": "BUY"}}
    assert fire(reg, "conf_absorption_at_naked_poc", **buy) == "PE"
    assert fire(reg, "conf_absorption_at_naked_poc", **{**base, "naked_poc_prices": [24995.0]}) is None  # 8 > 7 pts


def test_intraday_momentum(reg: Registry) -> None:
    base = {
        "price": 1.0,
        "at_seas_entry_window": True,
        "r1_return": 0.0075,
        "r1_sigma": 0.01,
        "volume_0945_pctile": 60.0,
    }
    assert fire(reg, "seas_intraday_momentum", **base) == "CE"
    assert fire(reg, "seas_intraday_momentum", **{**base, "r1_return": -0.0075}) == "PE"
    assert fire(reg, "seas_intraday_momentum", **{**base, "r1_return": 0.0074}) is None
    assert fire(reg, "seas_intraday_momentum", **{**base, "at_seas_entry_window": False}) is None


def test_oi_wall_break(reg: Registry) -> None:
    w = {"strike": 25000.0, "role": "RESISTANCE", "state": "BROKEN", "concentration": 2.0}
    base = {"price": 25015.0, "oi_walls": [w], "cvd_slope": 1.0, "basis": 0.0}
    assert fire(reg, "opt_oi_wall_break", **base) == "CE"
    assert fire(reg, "opt_oi_wall_break", **{**base, "oi_walls": [{**w, "state": "PIERCED_NOT_BROKEN"}]}) is None
    assert fire(reg, "opt_oi_wall_break", **{**base, "oi_walls": [{**w, "concentration": 1.9}]}) is None
    assert fire(reg, "opt_oi_wall_break", **{**base, "cvd_slope": -1.0}) is None


def test_writer_squeeze(reg: Registry) -> None:
    wall = {"strike": 25050.0, "stress": 0.30, "cover_rate": 0.05, "iv_rel_change": 0.1}
    base = {"price": 25000.0, "writer_walls": {"CE": wall}, "expected_move_hold": 100.0, "nwb": 0.2, "cvd_slope": 1.0}
    assert fire(reg, "opt_writer_squeeze", **base) == "CE"  # 50 pts <= 0.5 × 100
    assert fire(reg, "opt_writer_squeeze", **{**base, "expected_move_hold": 99.0}) is None
    assert fire(reg, "opt_writer_squeeze", **{**base, "writer_walls": {"CE": {**wall, "iv_rel_change": -0.1}}}) is None


def test_trend_pullback(reg: Registry) -> None:
    base = {"price": 1.0, "trend_state": "UPTREND", "auction_state": "IMBALANCE_UP", "vwap_slope": 0.2,
            "pullback_in_zone": True, "pullback_effort_ratio": 0.6, "pullback_confirmation": True,
            "pullback_reclaim": True}  # fmt: skip
    assert fire(reg, "tf_trend_pullback", **base) == "CE"
    assert fire(reg, "tf_trend_pullback", **{**base, "pullback_effort_ratio": 0.61}) is None
    # owner 2026-12-07 15:30: the auction label lags a trend — BALANCE with price above a rising VWAP is allowed,
    # an opposite imbalance or price below VWAP is not; the pullback extreme is the level
    assert fire(reg, "tf_trend_pullback", **{**base, "auction_state": "BALANCE"}) is None  # no VWAP known
    up = {**base, "price": 25950.0, "auction_state": "BALANCE", "vwap": 25900.0, "pullback_extreme": 25930.0}
    assert fire(reg, "tf_trend_pullback", **up) == "CE"
    assert run_trigger(reg.get("tf_trend_pullback"), up).level_price == 25930.0
    assert fire(reg, "tf_trend_pullback", **{**up, "price": 25890.0}) is None
    assert fire(reg, "tf_trend_pullback", **{**up, "auction_state": "IMBALANCE_DOWN"}) is None


def test_vwap_extension_reversion(reg: Registry) -> None:
    base = {"price": 25100.0, "vwap_z": 2.0, "vwap": 25060.0, "exhaustion_at_level": True, "reversal_tell": True,
            "stop_distance": 20.0, "adx": 29.0}  # fmt: skip
    r = run_trigger(reg.get("mr_vwap_extension_reversion"), base)
    assert r.direction == "PE"
    assert r.target_price == 25060.0
    assert fire(reg, "mr_vwap_extension_reversion", **{**base, "stop_distance": 27.0}) is None  # 40 < 1.5 × 27
    assert fire(reg, "mr_vwap_extension_reversion", **{**base, "adx": 30.0}) is None


def test_book_setups(reg: Registry) -> None:
    bar = {"bar_open": 100.0, "bar_close": 102.0, "bar_high": 103.0, "bar_low": 99.0, "bar_delta": 50.0}
    ab = {"price": 1.0, "absorption_ended": True, "bar_imbalance_side": "BUY", "bar_delta_ratio": 0.2,
          "initiative_side": "BUY", **bar}  # fmt: skip
    assert fire(reg, "absorption_breakout", **ab) == "CE"
    ie = {"price": 1.0, "bar_closed": True, "buy_imbalance_at_high": True, "sell_imbalance_at_low": False,
          "bar_is_swing_high": True, "bar_is_swing_low": False, "bar_close": 99.5, "bar_open": 100.0}  # fmt: skip
    assert fire(reg, "imbalance_at_extreme", **ie) == "PE"
    dv = {"price": 1.0, **bar, "prior_session_high": 110.0, "prior_session_low": 99.0}
    assert fire(reg, "divergence_reversal", **dv) == "CE"  # equal low, positive delta, closed up
    assert fire(reg, "divergence_reversal", **{**dv, "prior_session_low": 98.0}) is None
    trap = {"side": "TRAPPED_BUYERS", "low": 101.0, "high": 103.0, "source": "trapped_trader", "state": "ACTIVE",
            "confirmed_at": CONF_NS}  # fmt: skip
    assert fire(reg, "trapped_reversal", price=1.0, active_traps=[trap], trap_confluence=True, now_ist=NOW) == "PE"
    assert fire(reg, "trapped_reversal", price=1.0, active_traps=[trap], trap_confluence=False, now_ist=NOW) is None
    sweep = {"side": "TRAPPED_SELLERS", "low": 98.0, "high": 99.0, "source": "liquidity_sweep", "state": "ACTIVE",
             "confirmed_at": CONF_NS}  # fmt: skip
    assert fire(reg, "sweep_reversal", price=1.0, active_traps=[sweep], bar_delta=5.0, bar_close=99.5,
                now_ist=NOW) == "CE"  # fmt: skip
    rt = {"price": 120.0, "break_confirmed": True, "retest_confirmed": True, "failed": False, "direction": "UP"}
    assert fire(reg, "retest_entry", price=1.0, level_retest=rt, cvd_slope=1.0) == "CE"


def test_missing_inputs_are_named_never_guessed(reg: Registry) -> None:
    r = run_trigger(reg.get("tf_trend_pullback"), {"price": 1.0, "trend_state": NOT_BUILT})
    assert r.status == "FIELD_NOT_BUILT"
    assert "trend_state" in r.missing
    r = run_trigger(reg.get("flow_ofi_thin_book"), {"price": 1.0, "ofi_multilevel": None, "ofi_abs_pctile": 90.0,
                                                    "depth_pctile": 10.0})  # fmt: skip
    assert r.status == "INPUT_NULL"
    assert r.missing == ("ofi_multilevel",)


# --- audit 2026-12-06: one regression test per bug found -------------------------------------------------


def test_sweep_reclaim_is_judged_at_the_pool_level_not_the_extreme(reg: Registry) -> None:
    """Zone (extreme 98, level 99): a close at 98.5 is still below the swept level — no reclaim yet."""
    sw = {"side": "TRAPPED_SELLERS", "low": 98.0, "high": 99.0, "source": "liquidity_sweep", "state": "ACTIVE",
          "confirmed_at": CONF_NS}  # fmt: skip
    assert fire(reg, "sweep_reversal", price=1.0, active_traps=[sw], bar_delta=5.0, bar_close=98.5, now_ist=NOW) is None
    up = {"side": "TRAPPED_BUYERS", "low": 101.0, "high": 103.0, "source": "liquidity_sweep", "state": "ACTIVE",
          "confirmed_at": CONF_NS}  # fmt: skip
    assert (
        fire(reg, "sweep_reversal", price=1.0, active_traps=[up], bar_delta=-5.0, bar_close=102.0, now_ist=NOW) is None
    )
    r = run_trigger(reg.get("sweep_reversal"), {"price": 1.0, "active_traps": [up], "bar_delta": -5.0,
                                                "bar_close": 100.5, "now_ist": NOW})  # fmt: skip
    assert r.direction == "PE"
    assert r.level_price == 103.0  # the stop goes beyond the sweep extreme


def test_a_trap_is_tradable_while_its_thesis_holds_not_for_a_fixed_time() -> None:
    """Owner 2026-12-06 10:52: no clock. ACTIVE or TESTED trades however old; RELEASED never does."""
    reg = load_registry(15, 15)
    old = int((NOW - dt.timedelta(minutes=90)).timestamp() * 1e9)
    sw = {"side": "TRAPPED_SELLERS", "low": 98.0, "high": 99.0, "source": "liquidity_sweep", "state": "ACTIVE",
          "confirmed_at": old}  # fmt: skip
    assert fire(reg, "sweep_reversal", price=1.0, active_traps=[sw], bar_delta=5.0, bar_close=99.5) == "CE"
    assert fire(reg, "sweep_reversal", price=1.0, active_traps=[{**sw, "state": "TESTED"}], bar_delta=5.0,
                bar_close=99.5) == "CE"  # fmt: skip
    assert fire(reg, "sweep_reversal", price=1.0, active_traps=[{**sw, "state": "RELEASED"}], bar_delta=5.0,
                bar_close=99.5) is None  # fmt: skip


def test_lvn_level_is_the_near_edge_and_the_target_the_far_edge(reg: Registry) -> None:
    r = run_trigger(reg.get("vp_lvn_traversal"), {"price": 25052.0, "lvn_zones": [(25040.0, 25060.0)],
                                                  "cvd_slope": 1.0, "ofi_multilevel": 3.0})  # fmt: skip
    assert (r.direction, r.level_price, r.target_price) == ("CE", 25040.0, 25060.0)
    r = run_trigger(reg.get("vp_lvn_traversal"), {"price": 25052.0, "lvn_zones": [(25040.0, 25060.0)],
                                                  "cvd_slope": -1.0, "ofi_multilevel": -3.0})  # fmt: skip
    assert (r.direction, r.level_price, r.target_price) == ("PE", 25060.0, 25040.0)
    narrow = {"price": 25045.0, "lvn_zones": [(25040.0, 25050.0)], "cvd_slope": 1.0, "ofi_multilevel": 3.0}
    assert fire(reg, "vp_lvn_traversal", **narrow) is None  # 10 pts < the 15-pt minimum target


def test_unfinished_auction_needs_room_and_never_uses_its_target_as_the_stop(reg: Registry) -> None:
    base = {"price": 25000.0, "unfinished_levels": [25010.0], "atr": 40.0, "cvd_slope": 1.0}
    assert fire(reg, "fp_unfinished_auction_return", **base) is None  # 10 pts < minimum target
    r = run_trigger(reg.get("fp_unfinished_auction_return"), {**base, "unfinished_levels": [25030.0]})
    assert r.level_price is None
    assert r.target_price == 25030.0


def test_oi_wall_is_compared_in_futures_terms(reg: Registry) -> None:
    """Strike 25,000 (spot), basis +80: the future at 25,050 is still 30 pts BELOW the wall."""
    w = {"strike": 25000.0, "role": "RESISTANCE", "state": "BROKEN", "concentration": 2.0}
    assert fire(reg, "opt_oi_wall_break", price=25050.0, oi_walls=[w], cvd_slope=1.0, basis=80.0) is None
    r = run_trigger(reg.get("opt_oi_wall_break"), {"price": 25095.0, "oi_walls": [w], "cvd_slope": 1.0,
                                                   "basis": 80.0})  # fmt: skip
    assert (r.direction, r.level_price) == ("CE", 25080.0)
    put = {"strike": 25000.0, "role": "SUPPORT", "state": "BROKEN", "concentration": 2.0}
    assert fire(reg, "opt_oi_wall_break", price=25095.0, oi_walls=[put], cvd_slope=1.0, basis=80.0) is None


def test_day_extreme_breakout(reg: Registry) -> None:
    """Owner 2026-12-07 15:12: a closed bar beyond the session extreme on a volume surge with delta behind it."""
    base = {"bar_closed": True, "bar_close": 25930.0, "prior_session_high": 25920.0, "prior_session_low": 25700.0,
            "bar_delta": 900.0, "bar_volume": 3000.0, "bar_volume_pctile": 92.0, "cvd_slope": 4.0,
            "price": 25931.0}  # fmt: skip
    assert fire(reg, "day_extreme_breakout", **base) == "CE"
    r = run_trigger(reg.get("day_extreme_breakout"), base)
    assert (r.level_price, r.level_id) == (25920.0, "SESSION_HIGH")
    assert fire(reg, "day_extreme_breakout", **{**base, "bar_close": 25922.0}) is None  # a test, not a break
    assert fire(reg, "day_extreme_breakout", **{**base, "bar_volume_pctile": 70.0}) is None  # no surge
    assert fire(reg, "day_extreme_breakout", **{**base, "bar_delta": 300.0}) is None  # 10 % of volume
    assert fire(reg, "day_extreme_breakout", **{**base, "cvd_slope": -1.0}) is None
    down = {**base, "bar_close": 25690.0, "bar_delta": -900.0, "cvd_slope": -2.0, "price": 25690.0}
    assert fire(reg, "day_extreme_breakout", **down) == "PE"
    assert run_trigger(reg.get("day_extreme_breakout"), {**base, "bar_volume_pctile": None}).status == "INPUT_NULL"


def test_flow_surge_momentum(reg: Registry) -> None:
    """Owner 2026-12-07 15:30: the 14:47-14:48 bars — heaviest volume of the day, buyers 53-59 %, no break."""
    base = {"bar_closed": True, "bar_open": 25895.0, "bar_high": 25929.0, "bar_low": 25893.0, "bar_close": 25927.7,
            "bar_delta": 21000.0, "bar_volume": 39585.0, "bar_volume_pctile": 100.0, "atr": 12.0, "cvd_slope": 5.0,
            "price": 25928.0}  # fmt: skip
    assert fire(reg, "flow_surge_momentum", **base) == "CE"
    r = run_trigger(reg.get("flow_surge_momentum"), base)
    assert (r.level_price, r.level_id) == (25893.0, "SURGE_BAR_LOW")
    assert fire(reg, "flow_surge_momentum", **{**base, "bar_volume_pctile": 85.0}) is None  # no surge
    assert fire(reg, "flow_surge_momentum", **{**base, "bar_delta": 10000.0}) is None  # 25 % of volume
    assert fire(reg, "flow_surge_momentum", **{**base, "bar_close": 25905.0}) is None  # closed mid-bar
    assert fire(reg, "flow_surge_momentum", **{**base, "atr": 40.0}) is None  # a normal-sized bar
    assert fire(reg, "flow_surge_momentum", **{**base, "cvd_slope": -1.0}) is None
    dn = {**base, "bar_open": 25927.0, "bar_close": 25895.0, "bar_delta": -21000.0, "cvd_slope": -3.0}
    assert fire(reg, "flow_surge_momentum", **dn) == "PE"
