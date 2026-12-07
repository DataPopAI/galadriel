"""Strategy triggers — one evaluator per entry-capable strategy (BUILD_PLAN 9.3; Execution §3.A.1c).

Each ``trigger_<id>`` is the registry ``entry_rule`` (or the book setup's ``entry_conditions``) as
code, over a flat mapping of **published** fields (``inputs``; assembled by ``engine.strat.inputs``).
It returns a ``TriggerResult`` and never a guess:

* ``FIRED`` with a direction (``CE`` / ``PE``), the signal price and, where the rule names one, the level;
* ``NONE`` — every input known and the rule did not fire;
* ``FIELD_NOT_BUILT`` — an input no desk publishes yet (§3.A.1c: "returns null with FIELD_NOT_BUILT,
  never a guess"); ``missing`` names them;
* ``INPUT_NULL`` — the publisher exists but the value is null now (warm-up, stale, SPEC_GAP).

A trigger only produces candidates. Regime filters are eligibility (``engine.strat.eligibility``), the
Context Gate's WITH/AGAINST test and the ECS are the Execution Desk's, and size is the Risk Desk's.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.ind.extras import jump_flag
from engine.strat.registry import Entry

__all__ = ["NOT_BUILT", "TRIGGERS", "TriggerResult", "run_trigger"]


class _NotBuilt:
    """Sentinel for a field with no publisher yet. Distinct from None (published, null now)."""

    _inst: _NotBuilt | None = None

    def __new__(cls) -> _NotBuilt:
        if cls._inst is None:
            cls._inst = super().__new__(cls)
        return cls._inst

    def __repr__(self) -> str:
        return "NOT_BUILT"


NOT_BUILT: Any = _NotBuilt()


@dataclass(frozen=True)
class TriggerResult:
    strategy_id: str
    status: str  # FIRED | NONE | FIELD_NOT_BUILT | INPUT_NULL
    direction: str | None = None  # CE | PE
    signal_price: float | None = None
    level_price: float | None = None
    level_id: str | None = None
    target_price: float | None = None
    missing: tuple[str, ...] = ()
    reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def fired(self) -> bool:
        return self.status == "FIRED"


class _Missing(Exception):  # noqa: N818 - control flow, not an error
    def __init__(self, status: str, names: tuple[str, ...]) -> None:
        super().__init__(status)
        self.status, self.names = status, names


def _need(x: Mapping[str, Any], *names: str) -> list[Any]:
    """The named inputs, or raise: FIELD_NOT_BUILT outranks INPUT_NULL (a fix is code, not time)."""
    vals = [x.get(n, NOT_BUILT) for n in names]
    nb = tuple(n for n, v in zip(names, vals, strict=True) if v is NOT_BUILT)
    if nb:
        raise _Missing("FIELD_NOT_BUILT", nb)
    nul = tuple(n for n, v in zip(names, vals, strict=True) if v is None)
    if nul:
        raise _Missing("INPUT_NULL", nul)
    return vals


def _sign(v: float) -> int:
    return 1 if v > 0 else -1 if v < 0 else 0


def _fire(e: Entry, d: str, px: float, *reasons: str, **kw: Any) -> TriggerResult:
    return TriggerResult(e.id, "FIRED", d, px, reasons=tuple(reasons), **kw)


def _none(e: Entry) -> TriggerResult:
    return TriggerResult(e.id, "NONE")


# A trap stays tradable while its thesis holds, not for a fixed time (owner 2026-12-06 10:52): it is in
# force (ACTIVE, or TESTED — re-entered and held on the trap side, a retest), and it has not been RELEASED
# (closed back through the sweep extreme on opposing delta: the trap reading was wrong). How far price may
# have travelled from the level before the entry is stale is the plan's stop allowance
# max(30, 2 × min target, 3 × ATR) (agents/plans.py), which scales with volatility. (Before 2026-12-06 an
# ACTIVE zone had neither limit, so a 10:05 sweep of 25,583 still fired at 12:00 with price 200 pts away;
# the plan's allowance now blocks that.)
TRAP_LIVE_STATES = ("ACTIVE", "TESTED")


# --- Family A — order flow -----------------------------------------------------------------------


def trigger_flow_ofi_thin_book(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """long_ce = ofi > 0 and ofi_p >= OFI_PCTILE_ENTRY and depth_p <= DEPTH_PCTILE_MAX; PE mirror."""
    px, ofi, ofi_p, depth_p = _need(x, "price", "ofi_multilevel", "ofi_abs_pctile", "depth_pctile")
    if ofi_p < float(e.param("OFI_PCTILE_ENTRY")) or depth_p > float(e.param("DEPTH_PCTILE_MAX")):
        return _none(e)
    if ofi == 0:
        return _none(e)
    return _fire(e, "CE" if ofi > 0 else "PE", px, f"ofi_p={ofi_p:.0f}", f"depth_p={depth_p:.0f}")


def trigger_flow_queue_imbalance(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """I = (n_bid − n_ask)/(n_bid + n_ask); |I| >= QI_ABS_MIN with both queues above their session median."""
    px, n_bid, n_ask, q_med = _need(x, "price", "best_bid_qty", "best_ask_qty", "best_queue_p50")
    tot = n_bid + n_ask
    if tot <= 0 or min(n_bid, n_ask) < q_med:
        return _none(e)
    i = (n_bid - n_ask) / tot
    qmin = float(e.param("QI_ABS_MIN"))
    if i >= qmin:
        return _fire(e, "CE", px, f"I={i:.2f}")
    if i <= -qmin:
        return _fire(e, "PE", px, f"I={i:.2f}")
    return _none(e)


def trigger_flow_jump_followthrough(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """jump at JUMP_ALPHA; with JUMP_FLOW_CONFIRM the jump bar's delta must agree in sign."""
    px, stat, n, bar_delta = _need(x, "price", "jump_stat", "jump_n", "bar_delta")
    if not jump_flag(stat, int(n), float(e.param("JUMP_ALPHA"))):
        return _none(e)
    agree = _sign(bar_delta) == _sign(stat)
    if bool(e.param("JUMP_FLOW_CONFIRM")) and not agree:
        return _none(e)
    return _fire(e, "CE" if stat > 0 else "PE", px, f"L={stat:.2f}", f"delta_agrees={agree}")


# --- Family B — volume profile -------------------------------------------------------------------


def trigger_vp_value_area_acceptance(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """Outside VAH/VAL for ACCEPT_MIN_MIN, outside volume ≥ pctile, CVD slope agreeing, profile mature."""
    px, vah, val, mins, vol_p, slope, mat = _need(
        x, "price", "vah", "val", "minutes_outside_va", "volume_outside_pctile", "cvd_slope", "maturity"
    )
    above, below = px > vah, px < val
    if not (above or below):
        return _none(e)
    ok = (
        mins >= float(e.param("ACCEPT_MIN_MIN"))
        and vol_p >= float(e.param("ACCEPT_MIN_VOL_PCTILE"))
        and _sign(slope) == (1 if above else -1)
        and mat >= float(e.param("ACCEPT_MIN_MATURITY"))
    )
    if not ok:
        return _none(e)
    edge = vah if above else val
    return _fire(
        e, "CE" if above else "PE", px, f"outside {mins:.0f} min", level_price=edge, level_id="VAH" if above else "VAL"
    )


def trigger_vp_lvn_traversal(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """in_lvn and sign(cvd_slope) and sign(ofi) agree."""
    px, lvns, slope, ofi = _need(x, "price", "lvn_zones", "cvd_slope", "ofi_multilevel")
    buf = float(e.param("LVN_ENTRY_BUFFER_PTS"))
    zone = next(((lo, hi) for lo, hi in lvns if lo - buf <= px <= hi + buf), None)
    if zone is None:
        return _none(e)
    # regime filter: an LVN narrower than the minimum target leaves no room to pay the trade's costs
    if zone[1] - zone[0] < float(e.min_target_pts or 0.0):
        return _none(e)
    # the near edge is where the thesis fails (price stalls back into the node's entry side); the far
    # edge is the target. (Was: the far edge as the level, so the stop sat beyond price and every plan
    # was PRICE_ALREADY_BEYOND_INVALIDATION.)
    if slope > 0 and ofi > 0:
        return _fire(e, "CE", px, "in LVN, flow up", level_price=zone[0], level_id="LVN", target_price=zone[1])
    if slope < 0 and ofi < 0:
        return _fire(e, "PE", px, "in LVN, flow down", level_price=zone[1], level_id="LVN", target_price=zone[0])
    return _none(e)


def trigger_vp_ib_extension(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """price beyond IB edge by IB_EXT_MIN_PTS with |cvd_slope| pctile ≥ IB_FLOW_PCTILE and slope agreeing."""
    px, ibh, ibl, slope, slope_p = _need(x, "price", "ib_high", "ib_low", "cvd_slope", "cvd_slope_abs_pctile")
    ext = float(e.param("IB_EXT_MIN_PTS"))
    if slope_p < float(e.param("IB_FLOW_PCTILE")):
        return _none(e)
    if px > ibh + ext and slope > 0:
        return _fire(e, "CE", px, "IB extension up", level_price=ibh, level_id="IB_HIGH")
    if px < ibl - ext and slope < 0:
        return _fire(e, "PE", px, "IB extension down", level_price=ibl, level_id="IB_LOW")
    return _none(e)


def trigger_day_extreme_breakout(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """A closed bar beyond the prior session extreme by BRK_MIN_PTS, volume pctile ≥ BRK_VOL_PCTILE, bar delta /
    volume ≥ BRK_DELTA_FRAC in the break direction and the CVD slope agreeing (owner 2026-12-07 15:12)."""
    closed, c, hi, lo, d, v, vp, slope = _need(
        x, "bar_closed", "bar_close", "prior_session_high", "prior_session_low", "bar_delta", "bar_volume",
        "bar_volume_pctile", "cvd_slope",
    )  # fmt: skip
    if not closed or float(v) <= 0 or float(vp) < float(e.param("BRK_VOL_PCTILE")):
        return _none(e)
    m, frac, ratio = float(e.param("BRK_MIN_PTS")), float(e.param("BRK_DELTA_FRAC")), float(d) / float(v)
    px = float(x["price"]) if x.get("price") is not None else float(c)
    if float(c) > float(hi) + m and ratio >= frac and float(slope) > 0:
        return _fire(e, "CE", px, f"closed {float(c) - float(hi):.0f} pts above the session high on a "
                     f"volume surge (pctile {float(vp):.0f}), delta {ratio:+.0%} of volume",
                     level_price=float(hi), level_id="SESSION_HIGH")  # fmt: skip
    if float(c) < float(lo) - m and ratio <= -frac and float(slope) < 0:
        return _fire(e, "PE", px, f"closed {float(lo) - float(c):.0f} pts below the session low on a "
                     f"volume surge (pctile {float(vp):.0f}), delta {ratio:+.0%} of volume",
                     level_price=float(lo), level_id="SESSION_LOW")  # fmt: skip
    return _none(e)


def trigger_flow_surge_momentum(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """A closed bar on surge volume (pctile ≥ SURGE_VOL_PCTILE), range ≥ SURGE_RANGE_ATR × ATR, closing in its
    outer SURGE_CLOSE_POS in the bar's direction, delta / volume ≥ SURGE_DELTA_FRAC that way, CVD slope agreeing.
    No break of anything required (owner 2026-12-07 15:30). Level = the surge bar's low (CE) / high (PE)."""
    closed, o, h, lo, c, d, v, vp, atr, slope = _need(
        x, "bar_closed", "bar_open", "bar_high", "bar_low", "bar_close", "bar_delta", "bar_volume",
        "bar_volume_pctile", "atr", "cvd_slope",
    )  # fmt: skip
    rng = float(h) - float(lo)
    if not closed or float(v) <= 0 or rng <= 0 or float(vp) < float(e.param("SURGE_VOL_PCTILE")):
        return _none(e)
    if rng < float(e.param("SURGE_RANGE_ATR")) * float(atr):
        return _none(e)
    pos, ratio, k = (float(c) - float(lo)) / rng, float(d) / float(v), float(e.param("SURGE_CLOSE_POS"))
    frac = float(e.param("SURGE_DELTA_FRAC"))
    px = float(x["price"]) if x.get("price") is not None else float(c)
    why = f"surge bar: volume pctile {float(vp):.0f}, range {rng:.0f} pts, delta {ratio:+.0%} of volume"
    if float(c) > float(o) and pos >= k and ratio >= frac and float(slope) > 0:
        return _fire(e, "CE", px, why, level_price=float(lo), level_id="SURGE_BAR_LOW")
    if float(c) < float(o) and pos <= 1 - k and ratio <= -frac and float(slope) < 0:
        return _fire(e, "PE", px, why, level_price=float(h), level_id="SURGE_BAR_HIGH")
    return _none(e)


# --- Family C — footprint ------------------------------------------------------------------------


def trigger_fp_unfinished_auction_return(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """Nearest unfinished auction within UA_MAX_DIST_ATR·ATR; CVD slope toward it (UA_REQUIRE_FLOW)."""
    px, levels, atr, slope = _need(x, "price", "unfinished_levels", "atr", "cvd_slope")
    reach = float(e.param("UA_MAX_DIST_ATR")) * atr
    # regime filter: an unfinished level closer than the minimum target is not worth the costs
    near = [p for p in levels if float(e.min_target_pts or 0.0) <= abs(p - px) <= reach]
    if not near:
        return _none(e)
    tgt = min(near, key=lambda p: abs(p - px))
    toward = _sign(tgt - px)
    if bool(e.param("UA_REQUIRE_FLOW")) and _sign(slope) != toward:
        return _none(e)
    return _fire(
        e,
        "CE" if toward > 0 else "PE",
        px,
        f"unfinished at {tgt}",
        level_id="UNFINISHED",
        target_price=tgt,  # the level is the target, not the invalidation (it lies ahead of price)
    )


def trigger_fp_delta_divergence_reversal(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """Bar delta divergence within DIV_LEVEL_TOL_PTS of a published level (DIV_REQUIRE_LEVEL)."""
    px, div, lvl_dist = _need(x, "price", "bar_delta_divergence", "dist_nearest_level")
    if div not in ("BEARISH", "BULLISH"):
        return _none(e)
    if bool(e.param("DIV_REQUIRE_LEVEL")) and lvl_dist > float(e.param("DIV_LEVEL_TOL_PTS")):
        return _none(e)
    return _fire(e, "PE" if div == "BEARISH" else "CE", px, f"{div.lower()} divergence at level")


def trigger_conf_absorption_at_naked_poc(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """Absorption within CONF_LEVEL_TOL_PTS of a naked POC; the absorbing side wins."""
    px, absorbed, npocs = _need(x, "price", "absorption", "naked_poc_prices")
    if not absorbed:
        return _none(e)
    a_px, aggressor = float(absorbed["price"]), str(absorbed["aggressor"])
    tol = float(e.param("CONF_LEVEL_TOL_PTS"))
    hit = [p for p in npocs if abs(p - a_px) <= tol]
    if not hit:
        return _none(e)
    d = "CE" if aggressor == "SELL" else "PE"
    return _fire(e, d, px, f"{aggressor} absorbed at naked POC", level_price=hit[0], level_id="NAKED_POC")


# --- Family D — seasonality ----------------------------------------------------------------------


def trigger_seas_intraday_momentum(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """At ENTRY_WINDOW: |r1/r1_sigma| ≥ R1_MIN_SIGMA and volume-to-09:45 pctile ≥ R1_VOL_PCTILE."""
    px, at_window, r1, sig, vol_p = _need(
        x, "price", "at_seas_entry_window", "r1_return", "r1_sigma", "volume_0945_pctile"
    )
    if not at_window or sig <= 0:
        return _none(e)
    if abs(r1 / sig) < float(e.param("R1_MIN_SIGMA")) or vol_p < float(e.param("R1_VOL_PCTILE")) or r1 == 0:
        return _none(e)
    return _fire(e, "CE" if r1 > 0 else "PE", px, f"r1_z={r1 / sig:.2f}")


# --- Options -------------------------------------------------------------------------------------


def trigger_opt_oi_wall_break(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """A wall with concentration ≥ WALL_MIN_CONCENTRATION, break_confirm == BROKEN, CVD toward the break."""
    px, walls, slope, basis = _need(x, "price", "oi_walls", "cvd_slope", "basis")
    cmin = float(e.param("WALL_MIN_CONCENTRATION"))
    confirm = bool(e.param("WALL_FLOW_CONFIRM"))
    for w in walls:
        if w.get("state") != "BROKEN" or w.get("concentration") is None or float(w["concentration"]) < cmin:
            continue
        # strikes are index (spot) prices and ``price`` is the future: compare in futures terms
        # (was strike vs future: wrong side whenever price was within the basis, ~50-150 pts, of the wall)
        k = float(w["strike"])
        kf = k + float(basis)
        side = _sign(px - kf)
        if side == 0 or (confirm and _sign(slope) != side):
            continue
        if (w.get("role") == "RESISTANCE" and side < 0) or (w.get("role") == "SUPPORT" and side > 0):
            continue  # a call wall breaks upward, a put wall downward; the other side is not this setup
        return _fire(e, "CE" if side > 0 else "PE", px, f"wall {k:g} broken", level_price=kf, level_id=f"OI_WALL_{k:g}")
    return _none(e)


def trigger_opt_writer_squeeze(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """Stressed, covering writers at the nearest wall within SQZ_DIST_EM·EM, NWB and CVD agreeing."""
    px, walls, em, nwb, slope = _need(x, "price", "writer_walls", "expected_move_hold", "nwb", "cvd_slope")
    for kind, sgn, d in (("CE", 1, "CE"), ("PE", -1, "PE")):
        w = walls.get(kind)
        if not w:
            continue
        dist = (float(w["strike"]) - px) * sgn
        if (
            w.get("stress") is not None
            and w.get("cover_rate") is not None
            and w.get("iv_rel_change") is not None
            and float(w["stress"]) >= float(e.param("STRESS_HIGH"))
            and float(w["cover_rate"]) >= float(e.param("COVER_MIN"))
            and float(w["iv_rel_change"]) > 0
            and 0 < dist <= float(e.param("SQZ_DIST_EM")) * em
            and _sign(nwb) == sgn
            and _sign(slope) == sgn
        ):
            return _fire(
                e,
                d,
                px,
                f"{kind} writers squeezed at {w['strike']}",
                level_price=float(w["strike"]),
                level_id="WRITER_WALL",
            )
    return _none(e)


# --- Trend following / mean reversion ------------------------------------------------------------


def trigger_tf_trend_pullback(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """UPTREND, vwap_slope > 0, pullback in zone on ≤ PB_MAX_EFFORT_RATIO effort, confirmation, reclaim; the
    auction IMBALANCE_UP — or, since the auction label lags a trend (owner 2026-12-07 15:30), not imbalanced
    against it with price above a rising VWAP. Level = the pullback extreme (the registered structural stop)."""
    px, trend, auction, vslope, in_zone, effort, confirm, reclaim = _need(
        x, "price", "trend_state", "auction_state", "vwap_slope", "pullback_in_zone", "pullback_effort_ratio",
        "pullback_confirmation", "pullback_reclaim",
    )  # fmt: skip
    if not (in_zone and confirm and reclaim) or effort > float(e.param("PB_MAX_EFFORT_RATIO")):
        return _none(e)
    vw_raw, ext = x.get("vwap"), x.get("pullback_extreme")
    vw = None if vw_raw is None else float(vw_raw)
    lvl = None if ext is None else float(ext)
    lag = auction in ("BALANCE", "TRANSITION", "UNDEFINED")
    if trend == "UPTREND" and vslope > 0 and (auction == "IMBALANCE_UP" or (lag and vw is not None and px > vw)):
        return _fire(e, "CE", px, f"uptrend pullback resumed (auction {auction})", level_price=lvl,
                     level_id="PULLBACK_LOW")  # fmt: skip
    if trend == "DOWNTREND" and vslope < 0 and (auction == "IMBALANCE_DOWN" or (lag and vw is not None and px < vw)):
        return _fire(e, "PE", px, f"downtrend pullback resumed (auction {auction})", level_price=lvl,
                     level_id="PULLBACK_HIGH")  # fmt: skip
    return _none(e)


def trigger_mr_vwap_extension_reversion(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """|vwap_z| ≥ MR_MIN_Z; confirmed exhaustion at a level; a reversal tell; room to VWAP; ADX < MR_MAX_ADX."""
    px, z, vwap, exh, tell, stop_d, adx = _need(
        x, "price", "vwap_z", "vwap", "exhaustion_at_level", "reversal_tell", "stop_distance", "adx"
    )
    if abs(z) < float(e.param("MR_MIN_Z")) or not exh or not tell or adx >= float(e.param("MR_MAX_ADX")):
        return _none(e)
    if abs(px - vwap) < max(float(e.min_target_pts or 0.0), 1.5 * float(stop_d)):
        return _none(e)
    return _fire(e, "PE" if z > 0 else "CE", px, f"vwap_z={z:.2f}", target_price=vwap)


# --- The six book setups (orderflow_knowledge.yaml) ----------------------------------------------


def trigger_absorption_breakout(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """Absorption ended, then imbalance in the break direction, delta, bar colour, offer/bid volume, initiative."""
    px, ended, imb, dratio, close, open_, initiative = _need(
        x,
        "price",
        "absorption_ended",
        "bar_imbalance_side",
        "bar_delta_ratio",
        "bar_close",
        "bar_open",
        "initiative_side",
    )
    if not ended:
        return _none(e)
    if imb == "BUY" and dratio > 0 and close > open_ and initiative == "BUY":
        return _fire(e, "CE", px, "released absorption, buyers")
    if imb == "SELL" and dratio < 0 and close < open_ and initiative == "SELL":
        return _fire(e, "PE", px, "released absorption, sellers")
    return _none(e)


def trigger_imbalance_at_extreme(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """Bar closed; buy imbalance AT a swing-high bar's high and close < open → PE; mirror → CE."""
    px, closed, at_high, at_low, swing_hi, swing_lo, close, open_ = _need(
        x, "price", "bar_closed", "buy_imbalance_at_high", "sell_imbalance_at_low", "bar_is_swing_high",
        "bar_is_swing_low", "bar_close", "bar_open",
    )  # fmt: skip
    if not closed:
        return _none(e)
    if at_high and swing_hi and close < open_:
        return _fire(e, "PE", px, "buy imbalance at swing high, closed down")
    if at_low and swing_lo and close > open_:
        return _fire(e, "CE", px, "sell imbalance at swing low, closed up")
    return _none(e)


def trigger_divergence_reversal(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """orderflow_divergence, the three-condition form: a new or equal session extreme, delta against it,
    and the bar closing back against it. The strong-trend suppression is the book exclusion
    ``divergence_in_strong_trend`` and runs in ``exclusion_guard``."""
    px, hi, lo, o, c, delta, prior_hi, prior_lo = _need(
        x,
        "price",
        "bar_high",
        "bar_low",
        "bar_open",
        "bar_close",
        "bar_delta",
        "prior_session_high",
        "prior_session_low",
    )
    if lo <= prior_lo and delta > 0 and c > o:
        return _fire(e, "CE", px, "bullish divergence at the session low", level_price=lo, level_id="SESSION_LOW")
    if hi >= prior_hi and delta < 0 and c < o:
        return _fire(e, "PE", px, "bearish divergence at the session high", level_price=hi, level_id="SESSION_HIGH")
    return _none(e)


def trigger_trapped_reversal(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """Trapped buyers (→ PE) or sellers (→ CE) AND at least one confluence partner."""
    px, traps, partner = _need(x, "price", "active_traps", "trap_confluence")
    if not partner:
        return _none(e)
    for t in traps:
        if t.get("source") != "trapped_trader" or t.get("state") not in TRAP_LIVE_STATES:
            continue
        d = "PE" if t["side"] == "TRAPPED_BUYERS" else "CE"
        lvl = float(t["high"] if d == "PE" else t["low"])
        return _fire(e, d, px, f"{t['side'].lower()} with confluence", level_price=lvl, level_id="TRAP")
    return _none(e)


def trigger_sweep_reversal(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """Sweep of a pool confirmed as a trap, delta turned with the reversal, bar closed back inside."""
    px, traps, bar_delta, close = _need(x, "price", "active_traps", "bar_delta", "bar_close")
    for t in traps:
        if t.get("source") != "liquidity_sweep" or t.get("state") not in TRAP_LIVE_STATES:
            continue
        # zone = swept level → sweep extreme (engine/ob/liquidity.py): a downside sweep's zone is
        # (extreme, level), an upside sweep's (level, extreme). "Bar closes back above the pool level" is
        # tested against the LEVEL (was the extreme, which nearly every later bar satisfies); the level_price
        # stays the extreme, where the stop goes ("beyond the sweep extreme").
        if t["side"] == "TRAPPED_SELLERS" and bar_delta > 0 and close > float(t["high"]):
            return _fire(e, "CE", px, "downside sweep reclaimed", level_price=float(t["low"]), level_id="SWEPT_POOL")
        if t["side"] == "TRAPPED_BUYERS" and bar_delta < 0 and close < float(t["low"]):
            return _fire(e, "PE", px, "upside sweep rejected", level_price=float(t["high"]), level_id="SWEPT_POOL")
    return _none(e)


def trigger_retest_entry(e: Entry, x: Mapping[str, Any]) -> TriggerResult:
    """break_confirmed and retest_confirmed and CVD slope in the break direction and not retest_failed."""
    px, retest, slope = _need(x, "price", "level_retest", "cvd_slope")
    if not retest or retest.get("failed") or not retest.get("break_confirmed") or not retest.get("retest_confirmed"):
        return _none(e)
    up = retest["direction"] == "UP"
    if _sign(slope) != (1 if up else -1):
        return _none(e)
    return _fire(e, "CE" if up else "PE", px, "retest held", level_price=float(retest["price"]), level_id="RETEST")


TRIGGERS: dict[str, Callable[[Entry, Mapping[str, Any]], TriggerResult]] = {
    "flow_ofi_thin_book": trigger_flow_ofi_thin_book,
    "flow_queue_imbalance": trigger_flow_queue_imbalance,
    "flow_jump_followthrough": trigger_flow_jump_followthrough,
    "vp_value_area_acceptance": trigger_vp_value_area_acceptance,
    "vp_lvn_traversal": trigger_vp_lvn_traversal,
    "vp_ib_extension": trigger_vp_ib_extension,
    "day_extreme_breakout": trigger_day_extreme_breakout,
    "flow_surge_momentum": trigger_flow_surge_momentum,
    "fp_unfinished_auction_return": trigger_fp_unfinished_auction_return,
    "fp_delta_divergence_reversal": trigger_fp_delta_divergence_reversal,
    "conf_absorption_at_naked_poc": trigger_conf_absorption_at_naked_poc,
    "seas_intraday_momentum": trigger_seas_intraday_momentum,
    "opt_oi_wall_break": trigger_opt_oi_wall_break,
    "opt_writer_squeeze": trigger_opt_writer_squeeze,
    "tf_trend_pullback": trigger_tf_trend_pullback,
    "mr_vwap_extension_reversion": trigger_mr_vwap_extension_reversion,
    "absorption_breakout": trigger_absorption_breakout,
    "imbalance_at_extreme": trigger_imbalance_at_extreme,
    "divergence_reversal": trigger_divergence_reversal,
    "trapped_reversal": trigger_trapped_reversal,
    "sweep_reversal": trigger_sweep_reversal,
    "retest_entry": trigger_retest_entry,
}


def run_trigger(e: Entry, inputs: Mapping[str, Any]) -> TriggerResult:
    """Run one strategy's trigger. Missing inputs become FIELD_NOT_BUILT / INPUT_NULL, never an exception."""
    fn = TRIGGERS.get(e.id)
    if fn is None:
        return TriggerResult(e.id, "FIELD_NOT_BUILT", missing=("trigger",))
    try:
        r = fn(e, inputs)
    except _Missing as m:
        return TriggerResult(e.id, m.status, missing=m.names)
    if r.signal_price is not None and not math.isfinite(r.signal_price):
        return TriggerResult(e.id, "INPUT_NULL", missing=("price",))
    return r


def assert_trigger_coverage(entries: Sequence[Entry]) -> None:
    """Every entry-capable strategy has exactly one trigger (Execution §3.A.1c: one definition per strategy)."""
    missing = sorted(e.id for e in entries if e.entry_capable and e.id not in TRIGGERS)
    extra = sorted(set(TRIGGERS) - {e.id for e in entries if e.entry_capable})
    if missing or extra:
        raise RuntimeError(f"trigger coverage: missing {missing}, unregistered {extra}")
