"""The Strategies agent (setup evaluation) and the Memory agent (context retrieval) — owner brief 2026-12-12
§5.4, §5.5.

Strategies agent: reads the three specialist reports of ONE snapshot, the memory context and the code's trade
plans, and says whether a valid setup exists. It may only select a live, unblocked code plan (or none): every
price, stop, target, trail and time stop comes from the plan's approved management block, so the
trade-management plan is complete before any approval and no model ever types a price. It lists supporting and
contradictory evidence, the strategy's mandatory conditions with met / not met, and — only when a specialist
disagrees — an evidence-based explanation. It must not force a trade.

Memory agent: curates the retrieved memory (agents/memory_ctx.py) into the few items relevant to the setups on
the table, each with source, date and relevance. It has no direction and no vote.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from agents.llm import LlmGate
from agents.quality import normalize_code
from agents.settings import Settings

__all__ = ["MEMORY_SYSTEM", "STRATEGIES_SYSTEM", "MemoryAgent", "StrategiesAgent", "validate_memory", "validate_setup"]

STRATEGIES_SYSTEM = (
    "You are the STRATEGIES AGENT of Galadriel, an AI-run fund that only BUYS Nifty 50 weekly options (long CE = "
    "Nifty up, long PE = Nifty down; lot 65; PAPER). You evaluate whether a valid trading setup exists NOW.\n"
    "INPUT (JSON, one market snapshot): reports from the orderbook, options and indicators agents (direction, "
    "confidence 0-100, observed evidence, interpretation, contradictory evidence, invalidation conditions, data "
    "quality); memory = permanent rules, relevant history (source, date, relevance) and today's trades — context, "
    "never stronger than live evidence; trade_plans = the code's plans for strategy signals of the last 10 min "
    "(each with side, strike, premiums, index invalidation, archetype, at_level, market_read, evidence, blocked "
    "reason if any, and `management`: index stop, T1/T2 points, breakeven at +1R, half at T1, ATR trail, time "
    "stop); sr_zones = the 3 supports and 3 resistances of the frozen level map (id, state, tests, holds, confluence); "
    "a HELD or freshly FLIPPED level is stronger than an UNTESTED one, a BREAKING one is in doubt; "
    "strategy cards in this prompt.\n"
    "RULES:\n"
    "1. Choose at most ONE plan that is not blocked, or none. Never invent a strategy, side, strike or price.\n"
    "2. A setup is valid only when its mandatory conditions hold on the reports' evidence: the location "
    "(at_level), the strategy's own trigger and the archetype's context (a reversal at a major level with order "
    "flow turning; a continuation/breakout with the market read and flow in its direction). List each condition "
    "with met true/false.\n"
    "3. Weigh disagreement honestly. If a specialist with confidence >= 60 points the other way, the setup is "
    "valid only with an evidence-based explanation from the reports (contradiction_explanation); a reversal may "
    "explain lagging indicators, nothing may explain away opposite order flow at the level. Do not manufacture "
    "consensus; prefer no setup when evidence is thin.\n"
    "4. confidence (0-100) is your judgement of setup quality, not a probability. Below 55 means no setup.\n"
    "5. long_straddle (side BOTH: buy the ATM call AND put, equal lots) is the hedged, non-directional plan: "
    "valid only with direction NEUTRAL, when the reports show NO side (two-sided, no specialist strongly "
    "directional), its catalyst holds (a scheduled release or a compression coil) and IV is cheap — a move either "
    "way must outrun two premiums' decay. Prefer a single leg whenever the evidence has a direction.\n"
    "6. trend_day_momentum is the code's trend-day plan (price-path regime: efficiency ratio, trend t-stat, VWAP "
    "persistence, rising swing lows / falling swing highs, delta): judge it on STRUCTURE — a lower low in an uptrend, "
    "a close back through VWAP, momentum gone — not on one level's two-sided tape (absorption at a level, a minute of "
    "opposite OFI are normal inside a trend). The code decides trend entries from the price path; your view is "
    "recorded beside it.\n"
    "7. selection_engine is the deterministic strategy selection engine (regime probabilities, eligibility, ranking, "
    "clusters). Explain in contradiction_explanation where you agree or disagree with its pick and why, citing the "
    "reports; you do not out-vote it and it does not out-vote you — a strategy that only disagrees in direction is "
    "not a reason to refuse a valid setup.\n"
    "7b. market_state.trend_read is the FAST trend read (updated every minute from 09:16): P(up / balance / down) from "
    "the open's location against yesterday's value, the open type, a regime filter on every 1-minute bar and the live "
    "full option chain (since the open) and order flow, each weighted by its measured accuracy; move = where the "
    "current move started, its extension in ATR, legs and age; late = do not start a new with-trend entry. Use it "
    "to judge whether a setup is early in a move or chasing an old one.\n"
    "8. market_state is the MRTIE unified market-state report: every desk's evidence fused without double counting — "
    "day direction (never from price alone), strength, health (ACCELERATING / CONTINUING / SLOWING / FADING / "
    "EXHAUSTED / REVERSING / CONSOLIDATING), immediate 1-minute pressure and its relation to the day, conflicts and "
    "the explanation. Reason from it: an immediate move against the day trend is a PULLBACK unless the report says "
    "COUNTER_TREND_THREAT with a FADING / REVERSING / EXHAUSTED health. market_state.lifecycle is HOW the trend got "
    "here (MRTIE trend lifecycle: SIDEWAYS → TRANSITION → DEVELOPING → ESTABLISHED → CONTINUATION → WEAKENING → "
    "EXHAUSTION → REVERSAL_DEVELOPING → REVERSAL_CONFIRMED, FAILED_BREAKOUT / FAILED_BREAKDOWN, "
    "RETURN_TO_CONSOLIDATION; its history, maturity and legs). Keep three things apart: confirmed_direction (the only "
    "direction a trade may follow), the phase (context) and developing_direction (an early warning, never a reason "
    "to trade the other side). Code refuses entries while SIDEWAYS, in an unaccepted TRANSITION, after a failed "
    "breakout, while a reversal is developing, in EXHAUSTION or against the lifecycle; say whether the setup fits the "
    "phase (a continuation after a held pullback fits ESTABLISHED / CONTINUATION; a late entry in a MATURE trend does "
    "not). lifecycle.smc gives the structure behind it: BOS / CHoCH / MSS, open FVGs, valid order blocks and "
    "price_in (a pullback into a with-trend FVG or order block is the location a continuation wants; a CHoCH "
    "against the trend is an early warning, an MSS a stronger one — neither is a trade by itself).\n"
    "9. You are a trade-quality evaluator, not a veto authority. Code-generated plans that pass the code's checks go "
    "on to a statistical expected-value test, the desks and Risk even when you refuse; your refusal is an ADVISORY "
    "opinion "
    "that is scored against what the plan would have made. So: give p_win, your honest probability (0-1) that the "
    "plan you judged (strategy) ends with a net profit after costs — a calibrated probability, scored by Brier and "
    "log loss, not a mood. When you refuse while unblocked plans exist, name that plan in strategy and give ONE "
    "veto_reason_code: ABSORPTION_AGAINST, FLOW_AGAINST, OI_WALL_AHEAD, NO_ROOM, LATE_CHASE, CONDITIONS_NOT_MET, "
    "LOW_CONFIDENCE, DATA_DOUBT, OTHER; veto_evidence = the measurable facts behind it, each with the report or plan "
    'field and its value (e.g. {"source": "orderbook", "field": "absorption ASK 26100", "value": '
    '"441 vs 28 lots"}); expected_impact_r = how many R you expect the plan to make (negative = a loss). A '
    "refusal without measurable evidence carries no weight.\n"
    'Reply with ONE JSON object, no prose: {"setup_valid": true|false, "strategy": "<plan strategy id>"|null, '
    '"direction": "LONG"|"SHORT"|"NEUTRAL", "confidence": 0-100, "quality": "A"|"B"|"C", '
    '"market_conditions": "<=20 words", "entry_trigger": "<=20 words", '
    '"mandatory_conditions": [{"condition": "<=12 words", "met": true|false}] (at most 5), '
    '"supporting_evidence": ["<=15 words"] (at most 5), "contradictory_evidence": ["<=15 words"] (at most 5), '
    '"contradiction_explanation": "<=30 words"|null, "maintain_conditions": ["<=12 words"] (at most 3), '
    '"thesis": "<=30 words", "p_win": 0-1, "veto_reason_code": "<code>"|null, '
    '"veto_evidence": [{"source": "orderbook|options|indicators|plan|market_state", "field": "<=8 words", '
    '"value": "<=8 words"}] (at most 4), "expected_impact_r": number|null}.'
)

MEMORY_SYSTEM = (
    "You are the MEMORY AGENT of Galadriel (an AI-run fund buying Nifty 50 options, PAPER). You never give a "
    "market direction. INPUT: permanent rules, retrieved history (lessons, each strategy's recorded outcomes, "
    "trade outcomes, mistakes — each with source and date), today's trades and decisions, and the setups now on "
    "the table. Pick the few items that matter for THESE setups and today: repeated failures of a strategy, a "
    "rule that applies, a mistake being repeated. Quote sources and dates; do not invent history.\n"
    'Reply with ONE JSON object, no prose: {"context": [{"text": "<=25 words", "source": "...", '
    '"date": "YYYY-MM-DD"|null, "relevance": "HIGH"|"MEDIUM"|"LOW"}] (at most 6), '
    '"warnings": ["<=15 words"] (at most 4), "note": "<=25 words"}.'
)


def _strs(x: Any, n: int, k: int = 140) -> list[str]:
    if not isinstance(x, (list, tuple)):
        return []
    return [" ".join(str(i).split())[:k] for i in list(x)[:n] if str(i).strip()]


def _prob(x: Any) -> float | None:
    try:
        p = float(x)
    except (TypeError, ValueError):
        return None
    return p if 0.0 <= p <= 1.0 else None


def _num(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def validate_setup(reply: Mapping[str, Any] | None, plans: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Strict: a malformed reply is an invalid setup (NO_TRADE), never repaired into one."""
    r = reply or {}
    errors: list[str] = []
    direction = str(r.get("direction", "NEUTRAL")).upper()
    if direction not in ("LONG", "SHORT", "NEUTRAL"):
        errors.append(f"direction {direction!r}")
        direction = "NEUTRAL"
    try:
        conf = float(r.get("confidence", 0))
    except (TypeError, ValueError):
        conf = 0.0
        errors.append("confidence")
    if not isinstance(r.get("setup_valid"), bool):
        errors.append("setup_valid not a boolean")
    sid = r.get("strategy")
    live = {str(p.get("strategy")) for p in plans if not p.get("blocked")}
    if r.get("setup_valid") is True and str(sid) not in live:
        errors.append(f"strategy {sid!r} is not a live unblocked plan")
    conds = []
    for c in list(r.get("mandatory_conditions") or [])[:5]:
        if isinstance(c, Mapping) and isinstance(c.get("met"), bool):
            conds.append({"condition": " ".join(str(c.get("condition")).split())[:100], "met": c["met"]})
        else:
            errors.append("mandatory_conditions entry malformed")
    valid = r.get("setup_valid") is True and not errors and conf >= 0
    return {
        "setup_valid": valid,
        "strategy": str(sid) if valid else (str(sid) if sid else None),
        "direction": direction if valid else "NEUTRAL",
        "confidence": max(0.0, min(100.0, conf)) if valid else 0.0,
        "quality": str(r.get("quality") or "C")[:1],
        "market_conditions": " ".join(str(r.get("market_conditions") or "").split())[:160],
        "entry_trigger": " ".join(str(r.get("entry_trigger") or "").split())[:160],
        "mandatory_conditions": conds,
        "supporting_evidence": _strs(r.get("supporting_evidence"), 5),
        "contradictory_evidence": _strs(r.get("contradictory_evidence"), 5),
        "contradiction_explanation": (
            " ".join(str(r.get("contradiction_explanation")).split())[:240]
            if r.get("contradiction_explanation")
            else None
        ),
        "maintain_conditions": _strs(r.get("maintain_conditions"), 3),
        "thesis": " ".join(str(r.get("thesis") or "").split())[:240],
        # the scored veto (agents/veto.py): the refusal's reason and the agent's own quality score, kept even when
        # the setup is invalid (confidence above is zeroed then)
        "veto_reason_code": None if valid else normalize_code(r.get("veto_reason_code")),
        "raw_confidence": max(0.0, min(100.0, conf)),
        "p_win": _prob(r.get("p_win")),
        "veto_evidence": [
            {k: " ".join(str(e.get(k) or "").split())[:60] for k in ("source", "field", "value")}
            for e in list(r.get("veto_evidence") or [])[:4]
            if isinstance(e, Mapping) and e.get("field") and e.get("value") not in (None, "")
        ],
        "expected_impact_r": _num(r.get("expected_impact_r")),
        "errors": errors,
    }


def validate_memory(reply: Mapping[str, Any] | None) -> dict[str, Any]:
    r = reply or {}
    ctx = []
    for c in list(r.get("context") or [])[:6]:
        if not isinstance(c, Mapping) or not str(c.get("text") or "").strip():
            continue
        rel = str(c.get("relevance") or "LOW").upper()
        ctx.append(
            {
                "text": " ".join(str(c["text"]).split())[:200],
                "source": str(c.get("source") or "")[:80],
                "date": c.get("date"),
                "relevance": rel if rel in ("HIGH", "MEDIUM", "LOW") else "LOW",
            }
        )
    return {"context": ctx, "warnings": _strs(r.get("warnings"), 4), "note": str(r.get("note") or "")[:200]}


class StrategiesAgent:
    def __init__(self, gate: LlmGate, s: Settings, cards: str) -> None:
        self.gate, self.s = gate, s
        self.system = STRATEGIES_SYSTEM + ("\n\nSTRATEGY CARDS:\n" + cards if cards else "")
        self.setup: dict[str, Any] | None = None
        self.calls_day: int = 0
        self.day: dt.date | None = None

    def run(
        self,
        now: dt.datetime,
        snapshot: Mapping[str, Any],
        payload: Mapping[str, Any],
        plans: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        if self.day != now.date():
            self.day, self.calls_day = now.date(), 0
        self.calls_day += 1
        user = json.dumps(
            {"now": now.isoformat(timespec="seconds"), "market_snapshot_id": snapshot.get("id"), **payload},
            separators=(",", ":"),
            default=str,
        )
        res = self.gate.call(
            "strategies",
            self.s.strategies_model,
            self.system,
            user,
            reasoning=self.s.strategies_reasoning,
            max_tokens=self.s.strategies_max_tokens,
            now=now,
        )
        if res is None:
            setup = validate_setup(None, plans)
            setup["errors"] = [f"agent unavailable: {self.gate.last_error}"]
        else:
            setup = validate_setup(res.obj, plans)
        setup.update(
            ts=now.isoformat(timespec="seconds"),
            market_snapshot_id=snapshot.get("id"),
            agent="strategies",
            status="SUCCESS" if res is not None and not setup["errors"] else "FAILED",
        )
        self.setup = setup
        return setup


class MemoryAgent:
    def __init__(self, gate: LlmGate, s: Settings) -> None:
        self.gate, self.s = gate, s
        self.out: dict[str, Any] | None = None
        self.key: tuple[Any, ...] | None = None

    def due(self, now: dt.datetime, key: tuple[Any, ...]) -> bool:
        return self.out is None or self.key != key or str(self.out.get("ts", ""))[:10] != now.date().isoformat()

    def run(
        self, now: dt.datetime, key: tuple[Any, ...], retrieved: Mapping[str, Any], setups: Sequence[Mapping[str, Any]]
    ) -> dict[str, Any]:
        user = json.dumps(
            {
                "now": now.isoformat(timespec="seconds"),
                "retrieved": retrieved,
                "setups": [{k: p.get(k) for k in ("strategy", "side", "archetype", "at_level")} for p in setups],
            },
            separators=(",", ":"),
            default=str,
        )
        res = self.gate.call(
            "desk:memory",
            self.s.desk_model,
            MEMORY_SYSTEM,
            user,
            reasoning=self.s.desk_reasoning,
            max_tokens=self.s.desk_max_tokens,
            now=now,
        )
        out = validate_memory(None if res is None else res.obj)
        out.update(
            ts=now.isoformat(timespec="seconds"),
            agent="memory",
            status="CONTEXT LOADED" if res is not None else f"RETRIEVAL ONLY ({self.gate.last_error})",
        )
        self.out, self.key = out, key
        return out
