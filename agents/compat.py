"""Strategy × market-regime compatibility (owner brief 2026-12-12 16:13, §3).

Compatibility means "this kind of market suits this strategy's logic" — never "there is an entry". Scores are 0–1,
configurable in galadriel.strategy_regime_compat (migration 0023, seeded from ``DEFAULTS``); the database row wins
over the code default, so the matrix is changed by data, not by editing strategies.

The six regimes are side-aware for directional strategies: for a CE, STRONG_BULL is a trend WITH the trade and
STRONG_BEAR a trend AGAINST it (mirrored for a PE). The columns are therefore:
  trend_with, trend_against, range, vol_expansion, compression, transition
and the expected compatibility under the regime probabilities p is
  C = p(trend with)·c_with + p(trend against)·c_against + p(range)·c_range + p(expansion)·c_exp
      + p(compression)·c_comp + p(transition)·c_trans.

Defaults come from each strategy's ARCHETYPE (engine/strat/arbitration.py: what its trigger actually does) and are
overridden where its registry ``regime_filter`` (spec/strategy_registry.yaml) states a regime rule — each override
quotes that rule. IDEA-tier blocked, RETIRED and NOT_AN_ENTRY registrations are listed with zeros: they never compete.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from typing import Any

__all__ = ["COLUMNS", "DEFAULTS", "REGIMES", "expected_compat", "load_matrix", "seed_sql"]

REGIMES = ("STRONG_BULL", "STRONG_BEAR", "RANGE", "VOL_EXPANSION", "COMPRESSION", "TRANSITION")
COLUMNS = ("trend_with", "trend_against", "range", "vol_expansion", "compression", "transition")

ARCHETYPE_DEFAULTS: dict[str, tuple[float, ...]] = {
    # a move that is accepted and carries on: needs a trend its way or expanding volatility
    "CONTINUATION": (0.9, 0.1, 0.2, 0.7, 0.3, 0.5),
    # leaving a range / a surge: best when volatility expands, also out of compression
    "BREAKOUT": (0.8, 0.1, 0.3, 0.9, 0.6, 0.5),
    # a fade of an extreme back to the other side: ranges; against a strong trend it is the trapped side
    "REVERSAL": (0.5, 0.1, 0.9, 0.4, 0.4, 0.6),
    # travel to a target level (LVN, unfinished auction): rotational markets
    "MAGNET": (0.5, 0.2, 0.8, 0.4, 0.5, 0.6),
    # the code's trend-day plan
    "TREND_DAY": (1.0, 0.0, 0.1, 0.6, 0.2, 0.3),
    # a long straddle: cheap volatility before it expands; poor once it has expanded (paid up)
    "VOLATILITY": (0.3, 0.3, 0.3, 0.4, 0.9, 0.6),
}

# strategy id → (archetype, overrides by column, rationale)
_S: dict[str, tuple[str, dict[str, float], str]] = {
    "flow_ofi_thin_book": ("CONTINUATION", {}, "order-flow imbalance into a thin book: continuation"),
    "flow_queue_imbalance": (
        "CONTINUATION",
        dict.fromkeys(COLUMNS, 0.0),
        "registry: 'BLOCKED ENTIRELY until the tick-regime diagnostic resolves' (IDEA)",
    ),
    "flow_jump_followthrough": ("CONTINUATION", {"vol_expansion": 0.9}, "a jump that follows through: expansion"),
    "vp_value_area_acceptance": (
        "CONTINUATION",
        {"range": 0.4, "transition": 0.7},
        "acceptance outside value: the balance → imbalance transition",
    ),
    "vp_lvn_traversal": ("MAGNET", {}, "travel through a low-volume node to the next node"),
    "vp_ib_extension": (
        "CONTINUATION",
        {"compression": 0.4},
        "registry: blocked before 10:15 (IB not formed); extension of the initial balance",
    ),
    "day_extreme_breakout": ("BREAKOUT", {}, "registry: a decisive break of the session extreme"),
    "flow_surge_momentum": ("BREAKOUT", {}, "a volume-and-delta surge that carries on"),
    "fp_unfinished_auction_return": ("MAGNET", {}, "return to an unfinished auction"),
    "fp_delta_divergence_reversal": (
        "REVERSAL",
        {"trend_with": 0.3, "trend_against": 0.0},
        "registry: 'Blocked in a strong trend' (divergence_in_strong_trend)",
    ),
    "conf_absorption_at_naked_poc": ("REVERSAL", {}, "absorption at a naked POC: a fade"),
    "seas_intraday_momentum": ("CONTINUATION", dict.fromkeys(COLUMNS, 0.0), "RETIRED (M3: option proxy negative)"),
    "opt_oi_wall_break": ("CONTINUATION", {}, "an OI wall that breaks: writers forced to cover"),
    "tf_trend_pullback": (
        "CONTINUATION",
        {"trend_with": 1.0, "range": 0.1},
        "registry: 'Requires auction_state IMBALANCE in the trade direction'",
    ),
    "mr_vwap_extension_reversion": (
        "REVERSAL",
        {"range": 0.3, "trend_against": 0.3, "vol_expansion": 0.5},
        "registry: 'Blocked in BALANCE'; fades an extension in an imbalance",
    ),
    "opt_writer_squeeze": (
        "CONTINUATION",
        {"range": 0.1},
        "registry: 'Requires auction_state IMBALANCE in the trade direction'",
    ),
    "absorption_breakout": ("CONTINUATION", {}, "book setup: absorption then a break"),
    "imbalance_at_extreme": ("REVERSAL", {}, "book setup: stacked imbalance at an extreme"),
    "divergence_reversal": ("REVERSAL", {"trend_against": 0.05}, "book setup: delta divergence at an extreme"),
    "trapped_reversal": ("REVERSAL", {}, "book setup: trapped traders forced out"),
    "sweep_reversal": ("REVERSAL", {}, "liquidity setup: a sweep of a level reclaimed"),
    "retest_entry": ("CONTINUATION", {"range": 0.3}, "liquidity setup: a broken level retested and held"),
    "trend_day_momentum": ("TREND_DAY", {}, "code plan agents/trend.py"),
    "orb_15m_confirmed": ("BREAKOUT", {"range": 0.2, "compression": 0.7}, "code plan agents/orb.py"),
    "long_straddle": ("VOLATILITY", {}, "code plan agents/straddle.py"),
}

NON_ENTRY = ("flow_vpin_expansion", "vp_naked_poc_magnet", "opt_vrp_timing", "opt_iv_percentile_entry",
             "opt_gamma_regime", "exit_trend_continuation", "seas_closing_hour_carry", "gate_context_precondition",
             "exit_runner_trail")  # fmt: skip


def _row(sid: str) -> dict[str, Any]:
    arch, over, why = _S[sid]
    base = dict(zip(COLUMNS, ARCHETYPE_DEFAULTS[arch], strict=True))
    base.update(over)
    return {"archetype": arch, "scores": base, "rationale": why}


DEFAULTS: dict[str, dict[str, Any]] = {sid: _row(sid) for sid in _S}


def load_matrix(dsn: str | None) -> dict[str, dict[str, Any]]:
    """The matrix: the code defaults, each score replaced by its galadriel.strategy_regime_compat row if any."""
    out = {k: {"archetype": v["archetype"], "scores": dict(v["scores"]), "rationale": v["rationale"],
               "source": "code default"} for k, v in DEFAULTS.items()}  # fmt: skip
    if not dsn:
        return out
    try:
        import psycopg  # noqa: PLC0415

        with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as conn:
            for sid, col, score in conn.execute(
                "SELECT strategy_id, column_name, score FROM galadriel.strategy_regime_compat"
            ):
                if sid in out and col in COLUMNS:
                    out[sid]["scores"][col] = float(score)
                    out[sid]["source"] = "database"
    except Exception:
        logging.getLogger("galadriel.agents.compat").warning(
            "strategy_regime_compat unreadable: the code's default compatibility matrix is used"
        )
        return out
    return out


def expected_compat(row: Mapping[str, Any] | None, side: str, probs: Mapping[str, float]) -> float | None:
    """C = Σ p(regime) · c(column) with the directional regimes mapped by the trade's side."""
    if row is None:
        return None
    sc = row["scores"]
    up = side == "CE"
    m = {"STRONG_BULL": "trend_with" if up else "trend_against",
         "STRONG_BEAR": "trend_against" if up else "trend_with", "RANGE": "range",
         "VOL_EXPANSION": "vol_expansion", "COMPRESSION": "compression", "TRANSITION": "transition"}  # fmt: skip
    if side == "BOTH":  # a straddle has no direction: a trend either way counts as trend_with
        m["STRONG_BULL"] = m["STRONG_BEAR"] = "trend_with"
    tot = sum(probs.values()) or 1.0
    c = sum(float(probs.get(r, 0.0)) * float(sc[m[r]]) for r in REGIMES) / tot
    return round(c, 3) if math.isfinite(c) else None


def seed_sql() -> str:
    """INSERT rows for migration 0023 (the code defaults)."""
    vals = []
    for sid, v in DEFAULTS.items():
        for col in COLUMNS:
            why = v["rationale"].replace("'", "''")
            vals.append(f"  ('{sid}', '{col}', {v['scores'][col]}, '{v['archetype']}', '{why}')")
    return ("INSERT INTO galadriel.strategy_regime_compat (strategy_id, column_name, score, archetype, rationale) "
            "VALUES\n" + ",\n".join(vals) + ";\n")  # fmt: skip
