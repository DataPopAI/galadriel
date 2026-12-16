"""The Central Decision Engine (owner brief 2026-12-12 §7, §10): code, not an AI.

Seven stages, in order, each recorded in the decision:

1. data quality and freshness — the three specialist reports (orderbook, options, indicators) must be
   SUCCESS and inside their validity (report_ttl_sec; fast decisions 2026-12-14 17:30 — no longer the same
   snapshot); a missing one means NO_TRADE (critical information
   missing is never substituted);
2. directional alignment — each report's signed score = direction × confidence / 100 × quality weight;
3. agreements and disagreements — supporting / contradicting / neutral agents;
4. quality of the evidence — the weighted score (``WEIGHTS``; neutral counts 0, never against);
5. mandatory strategy conditions — the Strategies agent's setup is valid, selects an UNBLOCKED code plan on
   the plan's side, every mandatory condition it lists is met, confidence ≥ ``MIN_SETUP_CONFIDENCE``;
6. critical contradictions — a specialist against the trade with confidence ≥ ``CRITICAL_CONF`` and data
   quality at least MEDIUM vetoes it, unless the strategy's archetype permits that dissent
   (``PERMITTED_DISSENT``) AND the Strategies agent gave an evidence-based explanation;
7. the decision — LONG / SHORT when the consensus score reaches ``ENTER_MIN`` (+ ``AGAINST_BIAS_EXTRA``
   against a confirmed market bias, the hysteresis of §10), else NO_TRADE.

Mandatory entry gate (owner 2026-12-14 16:21, ``entry_gate`` — the same function runs here, on EVERY path
(agent setup, selection engine, trend engine, ORB, straddle), and again at risk approval on the state of that moment):

* the OVERALL market direction (``overall_direction``) must be usable: the MRTIE day direction (all desks fused) is
  BULLISH / BEARISH, confirmed by order flow or options, at least MODERATE strength and fresh (≤
  ``MARKET_STATE_MAX_AGE_SEC``), AND the specialists' market bias is confirmed the same way. NEUTRAL, missing, stale,
  unconfirmed, weak or contradictory → NO TRADE with a reason code. A price level is a location, never an
  authorisation;
* the plan is unblocked and the strategy's own documented entry condition is CURRENT: the live view evaluates every
  strategy every 2 s, so a trigger older than ``TRIGGER_MAX_AGE_SEC`` means the condition no longer holds;
* the MRTIE trend lifecycle phase admits the side (agents/mrtie_lifecycle.py ``eligibility``): no entry while
  SIDEWAYS, in a TRANSITION not yet accepted, after a FAILED breakout, while a REVERSAL is DEVELOPING, in EXHAUSTION,
  or against the lifecycle's direction; WEAKENING, a MATURE trend or 15-minute structure against need TWO independent
  desks;
* at least one specialist desk supports the side with data INDEPENDENT of the strategy's own (``DESK_OF_FAMILY``):
  an order-flow strategy is not confirmed by the Orderbook desk re-reading the same flow, nor a profile strategy by
  the Indicators desk that owns the profile (no circular consensus).

Existing positions are NOT closed by the gate: they keep the Structure Engine / trade-management / risk rules.

Not majority voting: one strong opposite specialist can veto three weak agreeing ones, and a neutral desk
neither helps nor hurts. Every weight and threshold here is provisional, recorded per decision, and refit only
from enough out-of-sample outcomes (agent_performance); nothing is refit automatically.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from agents.mrtie_lifecycle import eligibility as lifecycle_eligibility
from agents.protocol import usable

__all__ = [
    "CRITICAL_CONF",
    "DESK_OF_FAMILY",
    "ENTER_MIN",
    "MARKET_STATE_MAX_AGE_SEC",
    "SPECIALISTS",
    "STRADDLE_MAX_LEAN",
    "TRIGGER_MAX_AGE_SEC",
    "WEIGHTS",
    "MarketBias",
    "decide",
    "entry_gate",
    "evidence_record",
    "independent_support",
    "overall_direction",
    "specialist_score",
]

SPECIALISTS = ("orderbook", "options", "indicators")
WEIGHTS = {"orderbook": 0.30, "options": 0.20, "indicators": 0.25, "strategies": 0.25}
QUALITY = {"HIGH": 1.0, "MEDIUM": 0.7, "LOW": 0.4}
ENTER_MIN = 0.20
AGAINST_BIAS_EXTRA = 0.15
CRITICAL_CONF = 60
MIN_SETUP_CONFIDENCE = 55
# archetype → specialists whose dissent the setup expects (a reversal is traded while the indicators still show
# the old move); the Strategies agent must still explain it for the dissent to be accepted
PERMITTED_DISSENT: dict[str, frozenset[str]] = {"REVERSAL": frozenset({"indicators"})}
DECISION_TTL_SEC = 60.0
# a two-leg (straddle) plan needs a market without direction: the specialists' weighted lean within this, and no
# specialist directional at STRADDLE_STRONG or more (a strong direction is traded with one leg, not two)
STRADDLE_MAX_LEAN = 0.25
STRADDLE_STRONG = 70
# market-bias hysteresis (§10): a classification changes only on clear evidence; reversal needs confirmation
BIAS_ON = 0.30
BIAS_WEAK = 0.10
BIAS_OFF = -0.10
REVERSAL_CYCLES = 2
# mandatory entry gate (owner 2026-12-14 16:21). Ages: the MRTIE report is refreshed every analysis cycle (~3 s) and
# a strategy is re-evaluated every ENTRY_EVAL_SEC (2 s) — 30 s is the live view's own EVAL_STALE_SEC
MARKET_STATE_MAX_AGE_SEC = 30.0
TRIGGER_MAX_AGE_SEC = 30.0
# MRTIE strength bands (agents/mrtie.py): WEAK = 0.12–0.26 of the fused, agreement- and uncertainty-scaled score
DIRECTION_MIN_STRENGTH = ("MODERATE", "STRONG", "VERY_STRONG")
# the specialist desk that owns each evidence family (engine/strat/arbitration.py FAMILY): its read of the same data
# is not an independent confirmation of a strategy built on that data
DESK_OF_FAMILY = {"order_flow": "orderbook", "profile": "indicators", "price": "indicators", "options": "options"}


def _sign(direction: Any, side: str) -> int:
    d = str(direction or "NEUTRAL").upper()
    if d == "NEUTRAL":
        return 0
    want = "LONG" if side == "CE" else "SHORT"
    return 1 if d == want else -1


def specialist_score(reports: Mapping[str, Mapping[str, Any]]) -> float | None:
    """The specialists' direction-free market score in [-1, 1] (+ = up), weighted; None without any report."""
    num = den = 0.0
    for a in SPECIALISTS:
        r = reports.get(a)
        if not r or r.get("status") != "SUCCESS":
            continue
        w = WEIGHTS[a]
        d = str(r.get("direction") or "NEUTRAL")
        s = 0.0 if d == "NEUTRAL" else (1.0 if d == "LONG" else -1.0)
        num += w * s * float(r.get("confidence") or 0) / 100 * QUALITY.get(str(r.get("data_quality")), 0.4)
        den += w
    return None if den == 0 else round(num / den, 3)


@dataclass
class MarketBias:
    """BULLISH / BULLISH_WEAKENING / NEUTRAL / BEARISH_WEAKENING / BEARISH with hysteresis: a one-cycle dip does
    not reverse the classification; a reversal needs ``REVERSAL_CYCLES`` consecutive cycles past −BIAS_ON."""

    state: str = "NEUTRAL"
    against: int = 0
    history: list[tuple[str, float]] = field(default_factory=list)

    def update(self, score: float | None, ts: str = "") -> str:
        if score is None:
            return self.state
        s = score
        bull = self.state.startswith("BULLISH")
        bear = self.state.startswith("BEARISH")
        if (bull and s <= -BIAS_ON) or (bear and s >= BIAS_ON):
            self.against += 1
            if self.against >= REVERSAL_CYCLES:
                self.state, self.against = ("BEARISH" if bull else "BULLISH"), 0
            elif not self.state.endswith("WEAKENING"):
                self.state += "_WEAKENING"
        else:
            self.against = 0
            if self.state == "NEUTRAL":
                if s >= BIAS_ON:
                    self.state = "BULLISH"
                elif s <= -BIAS_ON:
                    self.state = "BEARISH"
            elif bull:
                if s >= BIAS_ON:
                    self.state = "BULLISH"
                elif s < BIAS_OFF:
                    self.state = "NEUTRAL"
                elif s < BIAS_WEAK:
                    self.state = "BULLISH_WEAKENING"
            elif bear:
                if s <= -BIAS_ON:
                    self.state = "BEARISH"
                elif s > -BIAS_OFF:
                    self.state = "NEUTRAL"
                elif s > -BIAS_WEAK:
                    self.state = "BEARISH_WEAKENING"
        self.history = [*self.history, (ts, s)][-20:]
        return self.state

    def confirmed(self) -> str | None:
        """The side a confirmed bias favours (CE / PE), or None."""
        return {"BULLISH": "CE", "BEARISH": "PE"}.get(self.state)


def _age(ts: Any, now: dt.datetime) -> float | None:
    try:
        t = dt.datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    if t.tzinfo is None and now.tzinfo is not None:
        t = t.replace(tzinfo=now.tzinfo)
    return round((now - t).total_seconds(), 1)


def overall_direction(market: Mapping[str, Any] | None, bias: str, now: dt.datetime) -> dict[str, Any]:
    """The OVERALL market direction for a new entry: MRTIE (all desks fused) and the specialists' bias together.
    ``status`` OK → ``direction`` BULLISH / BEARISH; anything else is NO TRADE with ``code``."""
    day = (market or {}).get("day") or {}
    age = _age((market or {}).get("ts"), now) if market else None
    mr = {"direction": day.get("direction"), "strength": day.get("strength"), "health": day.get("health"),
          "confirmed": day.get("confirmed"), "score": day.get("score"), "ts": (market or {}).get("ts"),
          "age_sec": age}  # fmt: skip
    tr = (market or {}).get("trend_read") or {}
    gate = str((market or {}).get("trend_gate") or "RECORD")
    out: dict[str, Any] = {"direction": "NEUTRAL", "status": "OK", "code": None, "mrtie": mr, "bias": bias,
                           "lifecycle": (market or {}).get("lifecycle"), "trend_gate": gate,
                           "trend_read": {k: tr.get(k) for k in TREND_READ_KEYS}}  # fmt: skip

    def no(status: str, code: str, why: str) -> dict[str, Any]:
        return {**out, "status": status, "code": code, "why": why}

    if gate == "ACTIVE":
        return _trend_read_direction(out, {**tr, "source": "trend read"}, age, bias, no)
    if gate == "RULES":
        # owner 2026-12-16 11:08: the entry rules the lab chose (tools/entry_rules_lab.py; agents/noise_area.py) —
        # the time-of-day noise area (or the early layer's developing flag) with the late-entry guard; only while that
        # rule set passed its history test, otherwise the RECORD rules below apply unchanged
        nz = (market or {}).get("noise_area") or {}
        out["noise_area"] = {k: nz.get(k) for k in ("status", "entry", "direction", "since", "late", "upper", "lower",
                                                    "move", "passed_history_test")}  # fmt: skip
        if nz.get("passed_history_test") and nz.get("status") == "OK":
            out["trend_gate_effective"] = "ACTIVE"
            return _trend_read_direction(out, {**nz, "source": "noise area"}, age, bias, no)
        out["trend_gate_effective"] = "RECORD"
    if gate == "NOWCAST":
        # owner 2026-12-15 23:43: the gate follows the anti-flicker trend nowcast (agents/trend_nowcast.py) — but
        # only while its fitted model passed the history test; otherwise the RECORD rules below apply unchanged
        nc = (market or {}).get("trend_nowcast") or {}
        out["trend_nowcast"] = {k: nc.get(k) for k in ("status", "direction", "since", "p_up", "p_balance", "p_down",
                                                       "changes_today", "passed_history_test")}  # fmt: skip
        if nc.get("passed_history_test") and nc.get("status") in ("OK", "WAITING"):
            out["trend_gate_effective"] = "ACTIVE"
            src = {**nc, "source": "trend nowcast", "late": False, "conviction": f"since {nc.get('since')}"}
            return _trend_read_direction(out, src, age, bias, no)
        out["trend_gate_effective"] = "RECORD"
    if not day:
        return no("UNAVAILABLE", "MARKET_DIRECTION_UNAVAILABLE", "no MRTIE market state")
    if age is None or age > MARKET_STATE_MAX_AGE_SEC or age < -5:
        return no("STALE", "MARKET_DIRECTION_STALE", f"MRTIE state {age} s old (> {MARKET_STATE_MAX_AGE_SEC:g} s)")
    d = str(day.get("direction") or "NEUTRAL")
    if d not in ("BULLISH", "BEARISH"):
        return no("NEUTRAL", "MARKET_NEUTRAL", f"MRTIE day direction {d}")
    if not day.get("confirmed"):
        return no("UNCONFIRMED", "MARKET_DIRECTION_UNCONFIRMED", f"MRTIE {d} not confirmed by order flow / options")
    if str(day.get("strength")) not in DIRECTION_MIN_STRENGTH:
        return no("WEAK", "MARKET_DIRECTION_WEAK", f"MRTIE {d} strength {day.get('strength')} (< MODERATE)")
    if bias == "NEUTRAL":
        return no("NEUTRAL", "MARKET_NEUTRAL", f"MRTIE {d} but the specialists' market bias is NEUTRAL")
    if bias not in ("BULLISH", "BEARISH"):
        return no("UNCONFIRMED", "MARKET_DIRECTION_UNCONFIRMED", f"MRTIE {d}, specialists' bias {bias}")
    if bias != d:
        return no("CONTRADICTED", "MARKET_DIRECTION_CONTRADICTED", f"MRTIE {d} vs specialists' bias {bias}")
    return {**out, "direction": d, "why": f"MRTIE {d} {day.get('strength')} confirmed, specialists {bias}"}


ACTIVE_LIFECYCLE_SKIP = ("LIFECYCLE_UNDETERMINED", "LIFECYCLE_SIDEWAYS", "LIFECYCLE_TRANSITION_UNCONFIRMED",
                         "LIFECYCLE_AGAINST_DIRECTION", "LIFECYCLE_UNAVAILABLE")  # fmt: skip
TREND_READ_KEYS = ("status", "direction", "conviction", "p_up", "p_balance", "p_down", "late", "fading", "move")


def _trend_read_direction(out: dict[str, Any], tr: Mapping[str, Any], age: float | None, bias: str,
                          no: Any) -> dict[str, Any]:  # fmt: skip
    """ACTIVE trend gate (owner 2026-12-15 10:56; agents/trend_read.py): the overall direction is the trend read's —
    UP / DOWN at P ≥ P_EARLY; BALANCE / UNCLEAR → no new entry; LATE → no new with-trend entry; the specialists' bias
    may only veto (opposite), its NEUTRAL no longer blocks (the read replaces the slow consensus)."""
    if age is None or age > MARKET_STATE_MAX_AGE_SEC or age < -5:
        return dict(
            no("STALE", "MARKET_DIRECTION_STALE", f"market state {age} s old (> {MARKET_STATE_MAX_AGE_SEC:g} s)")
        )
    src = str(tr.get("source") or "trend read")
    if tr.get("status") != "OK":
        return dict(no("UNAVAILABLE", "MARKET_DIRECTION_UNAVAILABLE", f"{src} {tr.get('status')}: {tr.get('why')}"))
    d = {"UP": "BULLISH", "DOWN": "BEARISH"}.get(str(tr.get("direction")))
    p = f"P(up) {tr.get('p_up')} · P(balance) {tr.get('p_balance')} · P(down) {tr.get('p_down')}"
    if tr.get("direction") == "BALANCE":
        return dict(no("NEUTRAL", "MARKET_NEUTRAL", f"{src} BALANCE ({p})"))
    if d is None:
        return dict(no("UNCONFIRMED", "MARKET_DIRECTION_UNCONFIRMED", f"{src} UNCLEAR ({p})"))
    if tr.get("late"):
        mv = tr.get("move") or {}
        why = f"{src} {d} but the move is late: {mv.get('extension_atr')} ATR, {mv.get('legs')} legs, " \
            f"{mv.get('age_min')} min"  # fmt: skip
        return dict(no("LATE", "MARKET_TREND_LATE", why))
    if bias in ("BULLISH", "BEARISH") and bias != d:
        return dict(no("CONTRADICTED", "MARKET_DIRECTION_CONTRADICTED", f"{src} {d} vs specialists' bias {bias}"))
    return {**out, "direction": d, "why": f"{src} {d} {tr.get('conviction')} ({p})"}


def independent_support(side: str, plan: Mapping[str, Any], reports: Mapping[str, Mapping[str, Any]],
                        ) -> tuple[list[str], list[str]]:  # fmt: skip
    """(independent supporting specialists, same-data supporting specialists) for a CE / PE plan."""
    own = DESK_OF_FAMILY.get(str(plan.get("family") or ("price" if plan.get("strategy") in CODE_PRIMARY
                                                        else "order_flow")))  # fmt: skip
    ind: list[str] = []
    same: list[str] = []
    for a in SPECIALISTS:
        r = reports.get(a) or {}
        if r.get("status", "SUCCESS") == "SUCCESS" and _sign(r.get("direction"), side) > 0 \
                and float(r.get("confidence") or 0) > 0:  # fmt: skip
            (same if a == own else ind).append(a)
    return ind, same


def entry_gate(plan: Mapping[str, Any] | None, md: Mapping[str, Any], now: dt.datetime,
               reports: Mapping[str, Mapping[str, Any]] | None = None) -> list[str]:  # fmt: skip
    """The mandatory entry gate (module docstring): [] = pass, else the reason codes (first = the main one)."""
    codes: list[str] = []
    orb = plan is not None and plan.get("strategy") == ORB_ID  # its own tested gate (owner 2026-12-15 07:09)
    if md.get("status") != "OK" and not orb:
        codes.append(str(md.get("code") or "MARKET_DIRECTION_UNAVAILABLE"))
    if plan is None:
        return [*codes, "NO_PLAN"]
    if plan.get("blocked"):
        codes.append(f"PLAN_BLOCKED_{plan['blocked']}")
    if plan.get("signal_ts") and plan.get("strategy") not in CODE_PRIMARY and plan.get("side") in ("CE", "PE"):
        age = _age(plan["signal_ts"], now)
        if age is None or age > TRIGGER_MAX_AGE_SEC:
            codes.append("STRATEGY_TRIGGER_EXPIRED")
    stricter = False
    if plan.get("side") in ("CE", "PE") and not orb:
        # the trend lifecycle (MRTIE, owner 2026-12-14 16:57): the phase decides WHETHER a side may be entered; it
        # never generates an entry. Weakening / mature / 15-minute context against → two independent desks
        lc_code, stricter = lifecycle_eligibility(md.get("lifecycle"), str(plan["side"]))
        if md.get("trend_gate") == "ACTIVE" or md.get("trend_gate_effective") == "ACTIVE":
            # the trend read replaces the slow lifecycle phases (undetermined / sideways / transition / against the
            # lifecycle's older direction); a failed breakout, a developing reversal and exhaustion still block, and
            # the entry must be on the read's side
            if lc_code in ACTIVE_LIFECYCLE_SKIP:
                lc_code = None
            want = "BULLISH" if plan["side"] == "CE" else "BEARISH"
            if md.get("status") == "OK" and md.get("direction") != want:
                codes.append(
                    {"NOWCAST": "AGAINST_TREND_NOWCAST", "RULES": "AGAINST_NOISE_AREA"}.get(
                        str(md.get("trend_gate")), "AGAINST_TREND_READ"
                    )
                )
        if lc_code:
            codes.append(lc_code)
    if reports is not None and plan.get("side") in ("CE", "PE") and not orb:
        ind, _ = independent_support(str(plan["side"]), plan, reports)
        if not ind:
            codes.append("NO_INDEPENDENT_DESK_CONFIRMATION")
        elif stricter and len(ind) < 2:
            codes.append("LIFECYCLE_STRICTER_NEEDS_TWO_DESKS")
    return codes


def evidence_record(dec: Mapping[str, Any], plan: Mapping[str, Any] | None, md: Mapping[str, Any],
                    reports: Mapping[str, Mapping[str, Any]], now: dt.datetime) -> dict[str, Any]:  # fmt: skip
    """The decision's evidence record: which desks actually contributed, with their timestamps and ages."""
    p = plan or {}
    side = str(p.get("side") or dec.get("side") or "")
    desks = {}
    for a in SPECIALISTS:
        r = reports.get(a) or {}
        rts = r.get("timestamp") or r.get("ts")
        desks[a] = {"direction": r.get("direction"), "confidence": r.get("confidence"),
                    "quality": r.get("data_quality"), "status": r.get("status"), "ts": rts, "age_sec": _age(rts, now),
                    "snapshot": r.get("market_snapshot_id")}  # fmt: skip
    ind, same = independent_support(side, p, reports) if side in ("CE", "PE") else ([], [])
    return {
        "setup_id": dec.get("decision_id") or f"{p.get('strategy')}|{p.get('signal_ts')}",
        "strategy": p.get("strategy") or dec.get("strategy"), "instrument": p.get("symbol"), "side": side or None,
        "signal_ts": p.get("signal_ts"),
        "trigger_age_sec": _age(p.get("signal_ts"), now) if p.get("signal_ts") else None,
        "level": p.get("at_level"), "invalidation": p.get("invalidation"),
        "market_direction": {k: md.get(k) for k in ("direction", "status", "code", "why", "bias")},
        "mrtie": md.get("mrtie"), "desks": desks,
        "lifecycle": {k: (md.get("lifecycle") or {}).get(k) for k in (
            "lifecycle_id", "current_lifecycle_phase", "previous_lifecycle_phase", "confirmed_direction",
            "developing_direction", "trend_maturity", "transition_confidence", "phase_start_time",
            "last_transition_timestamp", "timeframes")},
        "required_confirmations": ["overall market direction usable", "strategy trigger current",
                                   "≥ 1 independent specialist desk", "no critical contradiction", "risk approval"],
        "received_confirmations": {"independent": ind, "same_data": same},
        "contradicting": list(dec.get("contradicting_agents") or []),
    }  # fmt: skip


def decide(  # noqa: PLR0917
    snapshot: Mapping[str, Any],
    reports: Mapping[str, Mapping[str, Any]],
    setup: Mapping[str, Any] | None,
    plans: Sequence[Mapping[str, Any]],
    bias: MarketBias,
    now: dt.datetime,
    selected: Mapping[str, Any] | None = None,
    quality: Mapping[str, Mapping[str, Any]] | None = None,
    market: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One centralized decision. ``market``: the MRTIE report of this cycle (agents/mrtie.py) — with the
    specialists' bias it is the overall market direction the mandatory entry gate reads (stage 1b).
    ``setup`` is the Strategies agent's validated output; ``plans`` the code's
    trade plans of this snapshot. ``selected``: the strategy selection engine's choice (agents/selection.py, ACTIVE)
    — decided like a code-primary plan (desk checks; the Strategies agent's view is advisory, never a veto).
    ``quality``: the trade-quality model's verdict per strategy (agents/quality.py) — a STATISTICAL_VETO (posterior
    P(EV < 0) ≥ 95 %, sufficient sample, confirmed out of sample) is the only veto beyond the objective checks; an
    UNCERTAIN verdict travels with the decision as an advisory warning and a size factor."""
    sid = snapshot.get("id")
    reasons: list[str] = []
    stages: dict[str, Any] = {}
    out: dict[str, Any] = {
        "decision": "NO_TRADE",
        "market_snapshot_id": sid,
        "ts": now.isoformat(timespec="seconds"),
        "supporting_agents": [],
        "contradicting_agents": [],
        "neutral_agents": [],
        "consensus_score": 0.0,
        "setup_valid": False,
        "mandatory_conditions_met": False,
        "reasoning": reasons,
        "risk_approval_required": False,
        "strategy": None,
        "side": None,
        "plan": None,
        "stages": stages,
        "decision_expiry": (now + dt.timedelta(seconds=DECISION_TTL_SEC)).isoformat(timespec="seconds"),
        "market_bias": bias.state,
        "weights": dict(WEIGHTS),
    }
    # stage 1: data quality and freshness
    if snapshot.get("stale"):
        reasons.append(f"stage 1: snapshot stale ({snapshot.get('age_sec')} s)")
        stages["1_freshness"] = "STALE_SNAPSHOT"
        return out
    # fast decisions (owner 2026-12-14 17:30): a report is usable while SUCCESS and inside its own validity
    # (valid_until = report time + report_ttl_sec); the desks analyse continuously, so it need not be this cycle's
    # snapshot. Each report's age is recorded in the evidence record.
    bad = {a: usable(reports.get(a), None, now) for a in SPECIALISTS}
    bad = {a: why for a, why in bad.items() if why}
    stages["1_freshness"] = bad or "OK"
    if bad:
        reasons.append("stage 1: unusable reports " + ", ".join(f"{a} {w}" for a, w in bad.items()))
        out["reason_code"] = "DESK_REPORT_UNUSABLE"
        return out
    # stage 1b (owner 2026-12-14 16:21): the overall market direction — every path, before any strategy is looked at
    md = overall_direction(market, bias.state, now)
    out["market_direction"] = md["direction"]
    out["market_direction_detail"] = md
    stages["1b_direction"] = md["code"] or "OK"
    # the ORB keeps its own tested direction check (owner 2026-12-15 07:09): agents/direction.py ≥ ±0.25 inside
    # agents/orb.py, the gate the history test measured. MRTIE cannot call a direction before 09:45 (two complete
    # 15-minute bars) and the lifecycle is still in TRANSITION at 09:30, so the market-direction gate and the
    # lifecycle would cancel the only strategy that passed out of sample. Only the ORB plan may pass stage 1b this way.
    orb_live = next((p for p in plans if p.get("strategy") == ORB_ID and not p.get("blocked")
                     and p.get("side") in ("CE", "PE")), None)  # fmt: skip
    if md["status"] != "OK" and orb_live is None:
        reasons.append(f"stage 1b: {md['code']} — {md.get('why')}: no new entry")
        out["reason_code"] = md["code"]
        out["evidence_record"] = evidence_record(out, selected, md, reports, now)
        return out
    # stage 5 first needs the setup's side; without a valid setup nothing else matters
    s = setup or {}
    # trend days (agents/trend.py; owner 2026-12-12 11:02): when the code's trend engine has a live trend-following
    # plan and the Strategies agent did not choose another valid setup, the trend is decided from the price path
    # with the specialists as checks — a level's two-sided tape no longer vetoes a two-hour trend on its own
    # code-primary plans (owner 2026-12-12 15:22, day-type routing): the confirmed 5-minute ORB first (a bar-close
    # event inside its own window), then the trend-day plan — each already passed the router and its own checks
    code = next((p for cid in (ORB_ID, TREND_ID) for p in plans if p.get("strategy") == cid and not p.get("blocked")),
                None)  # fmt: skip
    qmap = quality or {}

    def stat_veto(p: Mapping[str, Any]) -> bool:
        v = qmap.get(str(p.get("strategy"))) or {}
        out["quality"] = v or None
        out["size_factor"] = float(v.get("size_factor") or 1.0) if v else 1.0
        if v.get("verdict") == "STATISTICAL_VETO":
            stages["5_quality"] = "STATISTICAL_VETO"
            out.update(strategy=p.get("strategy"), side=p.get("side"), vetoed_by="STATISTICAL")
            reasons.append(f"stage 5: statistical veto of {p.get('strategy')} — EV {v.get('ev')} ₹/lot, "
                           f"P(EV<0) {v.get('p_ev_negative')}, n_eq {v.get('n_equivalent')}, out-of-sample "
                           f"{(v.get('oos') or {}).get('holdout_mean')}")  # fmt: skip
            return True
        if v:
            stages["5_quality"] = {"verdict": v.get("verdict"), "ev": v.get("ev"), "p_ev_negative":
                                   v.get("p_ev_negative"), "size_factor": out["size_factor"]}  # fmt: skip
        return False

    def gated(p: Mapping[str, Any]) -> bool:
        """The plan-level part of the mandatory gate (blocked, trigger current, independent desk)."""
        codes = entry_gate(p, md, now, reports)
        out["evidence_record"] = evidence_record(out, p, md, reports, now)
        if codes:
            stages["1c_gate"] = codes
            out.update(strategy=p.get("strategy"), side=p.get("side"), reason_code=codes[0])
            reasons.append(f"stage 1c: entry gate {', '.join(codes)} for {p.get('strategy')}")
            return True
        stages["1c_gate"] = "OK"
        return False

    if md["status"] != "OK" and orb_live is not None:
        reasons.append(f"stage 1b: {md['code']} — ORB uses its own tested direction check (agents/orb.py)")
        stages["1b_direction"] = f"ORB_OWN_GATE ({md['code']})"
        if gated(orb_live) or stat_veto(orb_live):
            return out
        return _decide_trend(out, reports, s, orb_live, reasons, stages)
    if selected is not None and selected.get("side") in ("CE", "PE"):
        if gated(selected) or stat_veto(selected):
            return out
        return _decide_trend(out, reports, s, selected, reasons, stages)
    if code is not None and not (s.get("setup_valid") and s.get("strategy") not in (None, *CODE_PRIMARY)):
        if gated(code) or stat_veto(code):
            return out
        return _decide_trend(out, reports, s, code, reasons, stages)
    plan = next((p for p in plans if p.get("strategy") == s.get("strategy")), None)
    side = None if plan is None else str(plan.get("side"))
    mand: list[str] = []
    if not s.get("setup_valid"):
        mand.append("strategies agent: no valid setup")
    elif plan is None:
        mand.append(f"setup names {s.get('strategy')!r}, not a live code plan")
    else:
        if plan.get("blocked"):
            mand.append(f"plan blocked: {plan['blocked']}")
        want = "NEUTRAL" if side == "BOTH" else "LONG" if side == "CE" else "SHORT"
        if str(s.get("direction")) != want:
            mand.append(f"setup direction {s.get('direction')} is not the plan's {want}")
        unmet = [str(c.get("condition")) for c in s.get("mandatory_conditions") or [] if not c.get("met")]
        if unmet:
            mand.append("unmet: " + "; ".join(unmet[:3]))
        if float(s.get("confidence") or 0) < MIN_SETUP_CONFIDENCE:
            mand.append(f"setup confidence {s.get('confidence')} < {MIN_SETUP_CONFIDENCE}")
    out["setup_valid"] = bool(s.get("setup_valid")) and plan is not None and not plan.get("blocked")
    out["mandatory_conditions_met"] = not mand
    stages["5_mandatory"] = mand or "OK"
    if mand or side is None or plan is None:
        reasons.append("stage 5: " + "; ".join(mand))
        return out
    out.update(strategy=plan["strategy"], side=side)
    if gated(plan) or stat_veto(plan):
        return out
    if side == "BOTH":
        return _decide_structure(out, reports, s, plan, reasons, stages)
    # stages 2-4: alignment and weighted evidence
    num = den = 0.0
    for a in (*SPECIALISTS, "strategies"):
        r = (
            reports.get(a)
            if a != "strategies"
            else {"direction": s.get("direction"), "confidence": s.get("confidence"), "data_quality": "HIGH"}
        )
        sg = _sign((r or {}).get("direction"), side)
        conf = float((r or {}).get("confidence") or 0)
        q = QUALITY.get(str((r or {}).get("data_quality")), 0.4)
        num += WEIGHTS[a] * sg * conf / 100 * q
        den += WEIGHTS[a]
        key = "supporting_agents" if sg > 0 else "contradicting_agents" if sg < 0 else "neutral_agents"
        out[key].append(a)
    score = round(num / den, 3) if den else 0.0
    out["consensus_score"] = score
    stages["2_4_alignment"] = {
        "supporting": out["supporting_agents"],
        "contradicting": out["contradicting_agents"],
        "neutral": out["neutral_agents"],
        "score": score,
    }
    # stage 6: critical contradictions
    arch = str(plan.get("archetype") or "UNCLASSIFIED")
    crit = []
    for a in SPECIALISTS:
        r = reports[a]
        if (
            _sign(r.get("direction"), side) < 0
            and float(r.get("confidence") or 0) >= CRITICAL_CONF
            and r.get("data_quality") in ("HIGH", "MEDIUM")
        ):
            permitted = a in PERMITTED_DISSENT.get(arch, frozenset()) and bool(s.get("contradiction_explanation"))
            if permitted:
                reasons.append(
                    f"stage 6: {a} against ({r.get('confidence')}) accepted for a {arch}: "
                    f"{s.get('contradiction_explanation')}"
                )
            else:
                crit.append(f"{a} {r.get('direction')} {r.get('confidence')} ({r.get('data_quality')})")
    stages["6_critical"] = crit or "NONE"
    if crit:
        reasons.append("stage 6: critical contradiction — " + "; ".join(crit))
        return out
    # stage 7: the decision, with the market-bias hysteresis
    need = ENTER_MIN
    conf_side = bias.confirmed()
    if conf_side is not None and conf_side != side:
        need += AGAINST_BIAS_EXTRA
        reasons.append(f"stage 7: against the confirmed {bias.state} bias: needs {need:.2f}")
    stages["7_threshold"] = need
    if score < need:
        reasons.append(f"stage 7: consensus {score:+.2f} below {need:.2f}")
        return out
    out.update(
        decision="LONG" if side == "CE" else "SHORT",
        risk_approval_required=True,
        plan={
            k: plan.get(k)
            for k in (
                "strategy",
                "side",
                "strike",
                "symbol",
                "expiry",
                "entry_premium",
                "stop_premium",
                "target_premium",
                "paid_premium",
                "reward_risk",
                "invalidation",
                "nifty_fut",
                "time_stop_min",
                "delta",
                "management",
                "archetype",
                "at_level",
                "signal_ts",
                "legs",
                "structure",
                "level_price",
            )
        },
    )
    reasons.append(
        f"stage 7: {out['decision']} {plan['strategy']} — consensus {score:+.2f} ≥ {need:.2f}, "
        f"supporting {', '.join(out['supporting_agents'])}"
    )
    return out


TREND_ID = "trend_day_momentum"
ORB_ID = "orb_15m_confirmed"
CODE_PRIMARY = (ORB_ID, TREND_ID)
TREND_SPECIALIST_MIN = -0.30  # one specialist strongly against (e.g. Orderbook 65 ≈ −0.26) is not a veto; two are
# the ORB needs every desk broadly WITH it (owner: "entries backed by data analysis from all desks"): the weighted
# specialist score ≥ 0 and no specialist against at confidence ≥ CRITICAL_CONF
ORB_SPECIALIST_MIN = 0.0
SOURCE = {True: "code ORB (agents/orb.py)", False: "code trend engine (agents/trend.py)"}
ORB_STRENGTH = 0.75  # confidence 75 once every check passed; to be replaced by a calibrated P(win) (meta-label)
PLAN_KEYS = ("strategy", "side", "strike", "symbol", "expiry", "entry_premium", "stop_premium", "target_premium",
             "paid_premium", "reward_risk", "invalidation", "nifty_fut", "time_stop_min", "delta", "management",
             "archetype", "at_level", "signal_ts", "legs", "structure", "level_price")  # fmt: skip


def _decide_trend(  # noqa: PLR0917
    out: dict[str, Any],
    reports: Mapping[str, Mapping[str, Any]],
    s: Mapping[str, Any],
    plan: Mapping[str, Any],
    reasons: list[str],
    stages: dict[str, Any],
) -> dict[str, Any]:
    """A trend-day entry. Primary evidence = the code's trend engine (efficiency ratio, trend t-stat, VWAP
    persistence, swing structure, delta — agents/trend.py). Checks: the Indicators agent may not be against at
    confidence ≥ CRITICAL_CONF (it reads trend and momentum), and the three specialists together may not be broadly
    against (weighted score ≥ TREND_SPECIALIST_MIN). The Strategies agent's view is recorded, not a veto."""
    side = str(plan["side"])
    sid = str(plan.get("strategy") or TREND_ID)
    orb = sid == ORB_ID
    st = plan.get("trend") or {}
    if orb:  # every fakeout and desk check passed (else the plan is blocked): a fixed strength until outcomes exist
        st = {"regime": ((plan.get("orb") or {}).get("day_type") or {}).get("type"), "score": ORB_STRENGTH,
              "parts": {}}  # fmt: skip
    elif sid != TREND_ID and plan.get("selection_score") is not None:
        # a level plan chosen by the strategy selection engine: its strength is the engine's ranking score (≥ S_MIN)
        st = {"regime": plan.get("selection_regime"), "score": round(float(plan["selection_score"]) / 100, 3),
              "parts": {"selection_score": plan["selection_score"]}}  # fmt: skip
    smin = ORB_SPECIALIST_MIN if orb else TREND_SPECIALIST_MIN
    out.update(strategy=sid, side=side, setup_valid=True)
    num = den = 0.0
    for a in SPECIALISTS:
        r = reports.get(a) or {}
        sg = _sign(r.get("direction"), side)
        num += WEIGHTS[a] * sg * float(r.get("confidence") or 0) / 100 * QUALITY.get(str(r.get("data_quality")), 0.4)
        den += WEIGHTS[a]
        key = "supporting_agents" if sg > 0 else "contradicting_agents" if sg < 0 else "neutral_agents"
        out[key].append(a)
    spec = round(num / den, 3) if den else 0.0
    strength = abs(float(st.get("score") or 0))
    out["consensus_score"] = round(0.5 * strength + 0.5 * max(spec, 0.0), 3)
    agrees = bool(s.get("setup_valid")) and s.get("strategy") == sid
    thesis = str(s.get("thesis") or "no setup")[:120]
    code_r = s.get("veto_reason_code")
    advisory = "agrees" if agrees else (f"advisory refusal {code_r}: {thesis}" if code_r else
                                        f"did not choose it ({thesis})")  # fmt: skip
    stages["5_trend"] = {"regime": st.get("regime"), "score": st.get("score"), "parts": st.get("parts"),
                         "trigger": plan.get("trigger"), "strategies_agent": advisory}  # fmt: skip
    stages["2_4_alignment"] = {
        "specialists_score": spec,
        "supporting": out["supporting_agents"],
        "contradicting": out["contradicting_agents"],
        "neutral": out["neutral_agents"],
    }
    # the ORB and the selection engine's level plans: no specialist strongly against (a level plan has no
    # two-hour price path behind it — owner 2026-12-14 16:21); the trend engine: the Indicators desk (12 Dec rule)
    for a in ("indicators",) if sid == TREND_ID else SPECIALISTS:
        r = reports.get(a) or {}
        if (_sign(r.get("direction"), side) < 0 and float(r.get("confidence") or 0) >= CRITICAL_CONF
                and r.get("data_quality") in ("HIGH", "MEDIUM")):  # fmt: skip
            stages["6_critical"] = f"{a} {r.get('direction')} {r.get('confidence')}"
            out["confirmation_requested"] = True  # desk conflict: re-checked next cycle, not a permanent rejection
            reasons.append(f"stage 6: the {a.capitalize()} agent reads against it ({r.get('direction')} "
                           f"{r.get('confidence')}) — confirmation requested, re-checked next cycle")  # fmt: skip
            return out
    if spec < smin:
        stages["6_critical"] = f"specialists {spec:+.2f}"
        out["confirmation_requested"] = True
        reasons.append(f"stage 6: the specialists together are not with it ({spec:+.2f} < {smin}) — confirmation "
                       "requested, re-checked next cycle")  # fmt: skip
        return out
    stages["6_critical"] = "NONE"
    out.update(decision="LONG" if side == "CE" else "SHORT", risk_approval_required=True,
               mandatory_conditions_met=True, plan={k: plan.get(k) for k in PLAN_KEYS})  # fmt: skip
    # the setup that risk approval, the supervisor and the journal see: the code's trend engine (confidence = its
    # score × 100), with the Strategies agent's own answer attached beside it by the orchestrator
    out["code_setup"] = {
        "setup_valid": True, "strategy": sid, "direction": out["decision"],
        "confidence": round(100 * strength), "quality": "A" if strength >= 0.7 else "B",
        "thesis": str(plan.get("at_level") or "")[:200],
        "source": SOURCE[orb] if orb or sid == TREND_ID else "strategy selection engine (agents/selection.py)",
        "mandatory_conditions": [
            {"condition": f"day type {st.get('regime')}" if orb else
             f"{st.get('regime')} score ≥ 0.55 (now {st.get('score')})", "met": True},
            *([{"condition": f"trigger {plan.get('trigger')}", "met": True}] if plan.get("trigger") else []),
            {"condition": "independent desk confirmation: " + ", ".join(
                ((out.get("evidence_record") or {}).get("received_confirmations") or {}).get("independent") or []),
             "met": True},
            {"condition": f"overall market direction {out.get('market_direction')}", "met": True},
            {"condition": f"specialists ≥ {smin} (now {spec:+.2f})", "met": True},
            *([{"condition": f"{r['check']} ({r.get('value')})", "met": True}
               for r in ((plan.get("orb") or {}).get("checks") or []) if r.get("on")]
              + [{"condition": f"{r['desk']}: {r['check']}", "met": True} for r in plan.get("desk_checks") or []]),
        ],
    }  # fmt: skip
    reasons.append(
        f"stage 5: {st.get('regime')} (score {st.get('score')}, ER {(st.get('parts') or {}).get('er')}, "
        f"t {(st.get('parts') or {}).get('t')}) — {plan.get('trigger')}; Strategies agent {advisory}"
    )
    reasons.append(f"stage 7: {out['decision']} {sid} — specialists {spec:+.2f} ≥ {smin}")
    return out


def _decide_structure(  # noqa: PLR0917
    out: dict[str, Any], reports: Mapping[str, Mapping[str, Any]], s: Mapping[str, Any], plan: Mapping[str, Any],
    reasons: list[str], stages: dict[str, Any],
) -> dict[str, Any]:  # fmt: skip
    """Stages 2-7 for a non-directional (straddle) plan: the edge is a move either way, so agreement means the
    specialists see NO side — a strong directional specialist is the critical contradiction."""
    lean = specialist_score(reports) or 0.0
    strong = []
    for a in SPECIALISTS:
        r = reports[a]
        d = str(r.get("direction") or "NEUTRAL")
        conf = float(r.get("confidence") or 0)
        if d != "NEUTRAL" and conf >= STRADDLE_STRONG and r.get("data_quality") in ("HIGH", "MEDIUM"):
            strong.append(f"{a} {d} {conf:g}")
            out["contradicting_agents"].append(a)
        elif d == "NEUTRAL" or conf < 50:
            out["supporting_agents"].append(a)
        else:
            out["neutral_agents"].append(a)
    out["supporting_agents"].append("strategies")
    score = round(1.0 - min(1.0, abs(lean) / STRADDLE_MAX_LEAN), 3) if abs(lean) <= STRADDLE_MAX_LEAN else 0.0
    out["consensus_score"] = score
    stages["2_4_alignment"] = {"lean": lean, "max_lean": STRADDLE_MAX_LEAN, "score": score}
    stages["6_critical"] = strong or "NONE"
    if strong:
        reasons.append(
            "stage 6: a strongly directional specialist — trade the direction, not a straddle: " + "; ".join(strong)
        )
        return out
    if abs(lean) > STRADDLE_MAX_LEAN:
        reasons.append(f"stage 7: the specialists lean {lean:+.2f}: not two-sided (≤ {STRADDLE_MAX_LEAN})")
        return out
    out.update(decision="STRADDLE", risk_approval_required=True,
               plan={k: plan.get(k) for k in ("strategy", "side", "structure", "strike", "expiry", "legs",
                                               "entry_premium", "stop_premium", "target_premium", "paid_premium",
                                               "reward_risk", "nifty_fut", "time_stop_min", "management",
                                               "archetype", "at_level", "signal_ts")})  # fmt: skip
    reasons.append(f"stage 7: STRADDLE — specialists two-sided (lean {lean:+.2f}), catalyst {plan.get('at_level')}")
    return out
