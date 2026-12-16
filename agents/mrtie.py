"""MRTIE — Market Regime, daily Trend and real-time Trend-lifecycle Intelligence Engine: the central market-intelligence
layer (owner 2026-12-12 17:36: "uses combined intelligence from ALL existing desks, not primarily 5-minute and 15-minute
price action … never allow price action alone to determine the market trend … centralized evidence-fusion").

Pipeline (architecture: MRTIE → strategy eligibility → strategy ranking → risk approval → execution):

1. EVIDENCE — every desk's data that ALREADY exists, as items in [−1, +1] (+ = up), each with a family, a reliability
   and its freshness (an expired / failed / stale input is excluded and listed with the reason, never read as 0):
   * PRICE (Indicators desk's multi-timeframe structure, agents/trend_lifecycle.py): 1-, 5-, 15-, 30-minute swing
     structure, displacement from the open, VWAP persistence, the 15-minute EMA slope.
   * INDICATORS: the Indicators agent's report (direction × confidence × quality), VWAP slope and band state.
   * ORDER_FLOW (Orderbook desk): day horizon — session CVD / volume, executed flow imbalance flow_FI_60s, CVD slope;
     immediate horizon — OFI (Cont, Kukanov & Stoikov 2014) scaled by the session's median |OFI|, the last 1-minute
     bars' delta share, book imbalance I5 (pending, half weight); absorption against the trend (health); the Orderbook
     agent's report.
   * OPTIONS (Options desk): chain buildup lean (each near-ATM leg's LTP × OI change), net writer bias NWB, PCR change
     since the open, the 15-minute futures OI buildup, the Options agent's report; ATM IV change (health / risk).
   * STRATEGIES (Strategies desk): the code's live plans — continuation / breakout plans net CE − PE (direction);
     reversal plans against the trend (health: reversal evidence); magnet / straddle plans (consolidation evidence).
   * MEMORY (Memory desk): the previous sessions' prior (direction engine's multi-day group; measured ~no edge, so low
     reliability) and the measured base rate of follow-through after the current price-health label (history,
     §19) — continuation evidence for health and strength, not a direction vote.
   * RISK (Risk desk) never votes direction: IVP ≥ 80, VRP percentile ≥ 75, a D-shaped day, the day's loss used, a
     mixed regime and a scheduled macro release ±15 min (opt.EVENT_CALENDAR) raise UNCERTAINTY U ∈ [0, 1]
     = min(1, Σ parts / 3), which scales strength and is reported.
2. FUSION without double counting — family value = reliability-weighted mean of its items; the families are combined
   with weights w = Σ⁻¹ r (r = family reliability × mean freshness × confidence; Σ = the assumed correlation between
   families: price–indicators 0.8, price–strategies 0.6, indicators–strategies 0.5, price–order flow 0.4, others
   0.2–0.3), negative weights clipped to 0, renormalised. Price and the indicators agent, which read the same bars,
   therefore share one vote instead of two. N_eff = (Σw)² / (wᵀΣw) is reported (effective independent desks).
3. SEPARATE OUTPUTS
   * day direction D (slow evidence: price structure, day-horizon order flow, options positioning, indicators,
     strategies, memory prior) with hysteresis — BULLISH at D ≥ +0.30, kept until D ≤ +0.05 with a 5-/15-minute
     structure break or order flow AND options both turned (≤ −0.25), flipped at D ≤ −0.30 (confirmed). **Price alone
     never sets it:** a new direction needs PRICE plus ORDER_FLOW or OPTIONS agreeing (|s| ≥ 0.15, same sign); with
     neither present the lean is reported UNCONFIRMED (direction NEUTRAL); with either against at ≤ −0.30 no direction
     is entered (conflict). A conflict during a held trend does not end it by itself: it feeds the health (FADING /
     REVERSING) and the conflict list.
   * strength = |D| · agreement · (0.5 + 0.5·ER₅) · (1 − 0.5·U), agreement = |Σwᵢsᵢ| / Σwᵢ|sᵢ|.
   * immediate pressure (fast evidence: 1-minute price, OFI, flow imbalance, CVD slope, book) and its relation to the
     day trend (WITH_TREND, PULLBACK, COUNTER_TREND_THREAT).
   * health from combined evidence (precedence): REVERSING (5-minute structure broken against the trend + back
     through VWAP + at least TWO non-price confirmations against: immediate order flow, options, reversal plans; a
     price-only break is reported as FADING, not a reversal) → EXHAUSTED (extension ≥ 0.6·ATR_d + a delta divergence /
     climax bar / absorption against + order flow no longer pushing ≤ +0.10) → FADING (momentum ≤ 0 with ≥ 50 %
     pullback, or day order flow and options both ≤ 0 while price stalls) → CONSOLIDATING (range contraction ≤ 0.6×,
     balanced immediate flow, or magnet / straddle plans) → ACCELERATING (acceleration ≥ 1.5 + range expansion ≥ 1.2×
     + immediate order flow with the trend ≥ +0.25 + options not against) → SLOWING (0 < acceleration < 0.6 or flow
     turned) → CONTINUING.
   * the regime probabilities (agents/regime.py) computed on the FUSED direction and strength.
4. EXPLANATION — every decision lists the desks and fields that moved it (top contributions wᵢ·sᵢ, conflicts,
   exclusions, and the rule that fired for health).
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["FAMILIES", "MRTIE", "fuse"]

from agents.daytype import _ts
from agents.mrtie_early import EarlyTransition, load_early
from agents.mrtie_lifecycle import LifecycleTracker
from agents.noise_area import NoiseArea, load_entry_rules
from agents.trend_evidence import KAPPA_START, chain_score, flow_score
from agents.trend_nowcast import TrendNowcast, load_nowcast
from agents.trend_read import TrendRead
from engine.plumbing.paths import state_dir
from engine.strat.dtme import bars_n, confirmed_swings

FAMILIES = ("PRICE", "INDICATORS", "ORDER_FLOW", "OPTIONS", "STRATEGIES", "MEMORY")
BASE_REL = {"PRICE": 1.0, "INDICATORS": 0.7, "ORDER_FLOW": 1.0, "OPTIONS": 0.9, "STRATEGIES": 0.6, "MEMORY": 0.3}
_RHO = {("PRICE", "INDICATORS"): 0.8, ("PRICE", "STRATEGIES"): 0.6, ("INDICATORS", "STRATEGIES"): 0.5,
        ("PRICE", "ORDER_FLOW"): 0.4, ("ORDER_FLOW", "STRATEGIES"): 0.4, ("PRICE", "OPTIONS"): 0.3,
        ("ORDER_FLOW", "OPTIONS"): 0.3, ("INDICATORS", "ORDER_FLOW"): 0.3, ("INDICATORS", "OPTIONS"): 0.3,
        ("OPTIONS", "STRATEGIES"): 0.3}  # fmt: skip
ENTER, EXIT, CONFIRM, CONFLICT = 0.30, 0.05, 0.15, 0.30
QUALITY = {"HIGH": 1.0, "MEDIUM": 0.7, "LOW": 0.4}
_FUT = {"LONG_BUILDUP": 1.0, "SHORT_COVERING": 0.5, "LONG_UNWINDING": -0.5, "SHORT_BUILDUP": -1.0}
# forward 30-minute drift in the trend's direction after each PRICE-health label, train 2019–2022 (§19), points
HEALTH_BASE_RATE = {"ACCELERATING": 1.9, "CONTINUING": 0.1, "SLOWING": 1.2, "CONSOLIDATING": 0.2, "FADING": -1.7,
                    "REVERSING": -2.2, "EXHAUSTED": 5.7}  # fmt: skip


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


def _rho(a: str, b: str) -> float:
    if a == b:
        return 1.0
    return _RHO.get((a, b), _RHO.get((b, a), 0.2))


def _solve(m: list[list[float]], v: list[float]) -> list[float]:
    """Gaussian elimination (the matrices here are at most 6 × 6)."""
    n = len(v)
    a = [[*row, v[i]] for i, row in enumerate(m)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(a[r][c]))
        a[c], a[p] = a[p], a[c]
        if abs(a[c][c]) < 1e-12:
            continue
        for r in range(n):
            if r != c:
                k = a[r][c] / a[c][c]
                a[r] = [x - k * y for x, y in zip(a[r], a[c], strict=True)]
    return [a[i][n] / a[i][i] if abs(a[i][i]) > 1e-12 else 0.0 for i in range(n)]


def fuse(fam: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Correlation-aware combination of family values: w = Σ⁻¹ r (clipped ≥ 0, normalised)."""
    names = [k for k, v in fam.items() if v.get("value") is not None and v.get("reliability", 0) > 0]
    if not names:
        return {"score": None, "weights": {}, "n_eff": 0.0, "agreement": None}
    sig = [[_rho(a, b) for b in names] for a in names]
    r = [float(fam[k]["reliability"]) for k in names]
    w = [max(0.0, x) for x in _solve(sig, r)]
    if sum(w) <= 0:
        w = r[:]
    tot = sum(w)
    w = [x / tot for x in w]
    s = [float(fam[k]["value"]) for k in names]
    score = sum(wi * si for wi, si in zip(w, s, strict=True))
    quad = sum(w[i] * w[j] * sig[i][j] for i in range(len(w)) for j in range(len(w)))
    den = sum(wi * abs(si) for wi, si in zip(w, s, strict=True))
    return {"score": round(score, 3), "weights": {k: round(x, 3) for k, x in zip(names, w, strict=True)},
            "n_eff": round(1.0 / quad, 2) if quad > 0 else 0.0,
            "agreement": round(abs(score) / den, 3) if den > 0 else None}  # fmt: skip


def _report_item(rep: Mapping[str, Any] | None, now: dt.datetime) -> tuple[float | None, float, str | None]:
    """An agent report as (signed value, reliability multiplier, exclusion reason)."""
    if not rep:
        return None, 0.0, "no report"
    if rep.get("status") != "SUCCESS":
        return None, 0.0, f"report {rep.get('status')}"
    try:
        if dt.datetime.fromisoformat(str(rep.get("valid_until"))) < now:
            return None, 0.0, "report expired"
    except ValueError:
        return None, 0.0, "report has no valid_until"
    d = {"LONG": 1.0, "SHORT": -1.0, "NEUTRAL": 0.0}.get(str(rep.get("direction")))
    if d is None:
        return None, 0.0, "no direction"
    conf = (_f(rep.get("confidence")) or 0.0) / 100
    return d * conf, QUALITY.get(str(rep.get("data_quality")), 0.4), None


class MRTIE:
    """Stateful per session (the day direction's hysteresis). ``update`` returns the unified market-state report."""

    def __init__(self, trend_params: Mapping[str, Any] | None = None, trend_gate: str = "RECORD") -> None:
        self.day: dt.date | None = None
        self.direction = "NEUTRAL"
        self.report: dict[str, Any] = {}
        # the fast probabilistic trend read (owner 2026-12-15 10:56; agents/trend_read.py): computed every cycle and
        # published beside the day direction; the entry gate uses it when trend_gate is ACTIVE (agents/decision.py)
        self.trend_read = TrendRead(trend_params)
        self.trend_gate = trend_gate
        # the anti-flicker trend nowcast (owner 2026-12-15 23:17; agents/trend_nowcast.py): RECORD — shown and logged
        self.nowcast = TrendNowcast(load_nowcast(state_dir()))
        # early trend-transition intelligence (owner 2026-12-16 08:34; agents/mrtie_early.py): layers A (early) and
        # B (developing) beside the confirmed direction (layer C); advisory — it authorises no trade
        self.early = EarlyTransition(load_early(state_dir()))
        # the time-of-day noise area (owner 2026-12-16 11:08; agents/noise_area.py): the overall direction in
        # trend-gate mode RULES once the lab's rule set passed its history test
        self.noise = NoiseArea(load_entry_rules(state_dir()))
        # the live evidence streams' earned weights (agents/trend_evidence.py), set by the orchestrator at session
        # start from the scored minutes; KAPPA_START until enough sessions are scored
        self.evidence_kappa: dict[str, dict[str, Any]] = {}
        self.evidence: dict[str, dict[str, Any]] = {}
        # the persistent trend lifecycle (owner 2026-12-14 16:57): MRTIE owns it (agents/mrtie_lifecycle.py)
        self.lifecycle = LifecycleTracker()

    def update(  # noqa: PLR0917
        self,
        now: dt.datetime,
        view: Mapping[str, Any],
        reports: Mapping[str, Mapping[str, Any]],
        plans: Sequence[Mapping[str, Any]],
        lifecycle: Mapping[str, Any],
        direction: Mapping[str, Any],
        risk: Mapping[str, Any] | None = None,
        memory: Mapping[str, Any] | None = None,
        ctx: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.day != now.date():
            self.day, self.direction = now.date(), "NEUTRAL"
        items: list[dict[str, Any]] = []
        excluded: list[dict[str, str]] = []

        def add(  # noqa: PLR0917
            desk: str,
            fam: str,
            name: str,
            v: float | None,
            rel: float = 1.0,
            horizon: str = "day",
            why_missing: str | None = None,
        ) -> None:
            if v is None:
                excluded.append({"desk": desk, "item": name, "why": why_missing or "not available"})
                return
            items.append({"desk": desk, "family": fam, "item": name, "value": round(_clip(v), 3),
                          "reliability": round(rel, 3), "horizon": horizon})  # fmt: skip

        day = lifecycle.get("day") or {}
        imm = lifecycle.get("immediate") or {}
        comp = day.get("components") or {}
        hi = day.get("health_inputs") or {}
        # PRICE (multi-timeframe structure)
        add("indicators", "PRICE", "structure 5m+15m swings", _f(comp.get("structure")))
        add("indicators", "PRICE", "structure 30m swings", _f(hi.get("structure_30m")))
        add("indicators", "PRICE", "displacement from the open", _f(comp.get("displacement")))
        add("indicators", "PRICE", "VWAP persistence (5m)", _f(comp.get("vwap")))
        add("indicators", "PRICE", "15m EMA8 slope", _f(comp.get("ema15")))
        add("indicators", "PRICE", "1m price pressure", _f((imm.get("parts") or {}).get("return")), 1.0, "immediate")
        # INDICATORS (agent + VWAP state)
        v, q, why = _report_item(reports.get("indicators"), now)
        add("indicators", "INDICATORS", "Indicators agent report", v, q, why_missing=why)
        vw = ((view.get("ind_live") or {}).get("vwap")) or {}
        bs = str(vw.get("band_state") or "")
        band = None if not bs else 0.0 if bs.startswith("INSIDE") else (1.0 if bs[0] == "+" else -1.0) * (
            1.0 if "BEYOND" in bs else 0.6 if bs[1:].startswith("1_") else 0.9)  # fmt: skip
        add("indicators", "INDICATORS", "VWAP band state (±σ bands)", band, 0.6)
        slope = _f(vw.get("slope"))
        add("indicators", "INDICATORS", "VWAP slope sign", None if slope is None else math.copysign(1, slope) if slope
            else 0.0, 0.6)  # fmt: skip
        # ORDER_FLOW
        ob = view.get("orderbook") or {}
        cvd = ob.get("cvd") or {}
        raw_imb = ob.get("imbalance")
        imb: Mapping[str, Any] = raw_imb if isinstance(raw_imb, Mapping) else {}
        bars = [b for b in view.get("bars") or [] if not b.get("forming")]
        vol = sum(float(b.get("v") or 0) for b in bars)
        sess = _f(cvd.get("session"))
        add("orderbook", "ORDER_FLOW", "session CVD / volume", None if sess is None or not vol else sess / vol / 0.10,
            1.0 if cvd.get("quality") == "OK" else 0.4, why_missing="no classified CVD")  # fmt: skip
        fi = _f(imb.get("flow_FI_60s"))
        add("orderbook", "ORDER_FLOW", "executed flow imbalance 60s", fi, 1.0, "immediate")
        cs = _f(cvd.get("slope"))
        add("orderbook", "ORDER_FLOW", "CVD slope sign", None if cs is None else (math.copysign(1, cs) if cs else 0.0),
            0.8, "immediate")  # fmt: skip
        add("orderbook", "ORDER_FLOW", "OFI (Cont-Kukanov-Stoikov)", _f((imm.get("parts") or {}).get("ofi")), 1.0,
            "immediate")  # fmt: skip
        add("orderbook", "ORDER_FLOW", "1m delta share", _f((imm.get("parts") or {}).get("delta")), 0.9, "immediate")
        i5 = _f(imb.get("I5"))
        add("orderbook", "ORDER_FLOW", "book imbalance I5 (pending)", None if i5 is None else i5 / 0.5, 0.5,
            "immediate")  # fmt: skip
        v, q, why = _report_item(reports.get("orderbook"), now)
        add("orderbook", "ORDER_FLOW", "Orderbook agent report", v, 0.5 * q, why_missing=why)
        # OPTIONS
        o = view.get("options") or {}
        od = o.get("desk") or {}
        try:
            from engine.opt.buildup import chain_buildup  # noqa: PLC0415

            lean = chain_buildup(o.get("rows") or [], _f(od.get("atm_strike"))).get("lean")
        except Exception:
            lean = None
        add("options", "OPTIONS", "chain buildup lean (LTP × OI change)", _f(lean))
        add("options", "OPTIONS", "net writer bias (NWB)", _f((od.get("writers") or {}).get("nwb")), 0.9,
            why_missing="NWB not fitted yet")  # fmt: skip
        pc = _f(od.get("pcr_change"))
        add("options", "OPTIONS", "PCR change since the open", None if pc is None else pc / 0.2, 0.6)
        fb = (view.get("fut_buildup") or {}).get("15m") or {}
        add("options", "OPTIONS", "futures OI buildup 15m", _FUT.get(str(fb.get("class"))) if fb.get("significant")
            else (0.0 if fb else None), 0.8, why_missing="futures OI not available")  # fmt: skip
        # the full option chain since the open (owner 2026-12-15 11:25; agents/trend_evidence.py): every strike's OI
        # change since the first snapshot, PCR change, the writers' walls moving, the OI analysis' own assessment
        ch_ev = chain_score(view)
        add("options", "OPTIONS", "full option chain since the open", ch_ev["score"], 1.0,
            why_missing=f"option-chain OI analysis {ch_ev['status']}")  # fmt: skip
        fl_ev = flow_score(view, imm.get("parts"))
        self.evidence = {
            "chain": {**ch_ev, "kappa": (self.evidence_kappa.get("chain") or {}).get("kappa", KAPPA_START)},
            "flow": {**fl_ev, "kappa": (self.evidence_kappa.get("flow") or {}).get("kappa", KAPPA_START)},
        }  # fmt: skip
        v, q, why = _report_item(reports.get("options"), now)
        add("options", "OPTIONS", "Options agent report", v, 0.5 * q, why_missing=why)
        # STRATEGIES
        cont = [p for p in plans if p.get("archetype") in ("BREAKOUT", "CONTINUATION", "TREND_DAY")
                and p.get("side") in ("CE", "PE") and not _hard_blocked(p)]  # fmt: skip
        if cont:
            n_ce = sum(1 for p in cont if p["side"] == "CE")
            add("strategies", "STRATEGIES", f"continuation plans CE {n_ce} / PE {len(cont) - n_ce}",
                (2 * n_ce - len(cont)) / len(cont), min(1.0, 0.4 + 0.2 * len(cont)))  # fmt: skip
        else:
            excluded.append({"desk": "strategies", "item": "continuation plans", "why": "none live"})
        rev = [p for p in plans if p.get("archetype") == "REVERSAL" and p.get("side") in ("CE", "PE")
               and not _hard_blocked(p)]  # fmt: skip
        cons = [p for p in plans if p.get("archetype") in ("MAGNET", "VOLATILITY") and not _hard_blocked(p)]
        # MEMORY
        mp = _f(((direction.get("groups") or {}).get("multi_day") or {}).get("value"))
        add("memory", "MEMORY", "previous sessions' prior", mp, 1.0)
        # family values (reliability-weighted means) and freshness
        fam: dict[str, dict[str, Any]] = {}
        for f in FAMILIES:
            its = [x for x in items if x["family"] == f and x["horizon"] == "day"]
            if not its:
                continue
            rw = sum(x["reliability"] for x in its)
            val = sum(x["value"] * x["reliability"] for x in its) / rw if rw else None
            rel_f = BASE_REL[f] * min(1.0, rw / max(len(its), 1))
            fam[f] = {"value": None if val is None else round(val, 3), "reliability": round(rel_f, 3),
                      "items": len(its)}  # fmt: skip
        fused = fuse(fam)
        d = fused["score"]
        # RISK uncertainty
        rk = dict(risk or {})
        vg = view.get("vol_gate") or {}
        unc_parts = {"ivp_high": 1.0 if (_f(vg.get("effective_ivp")) or 0) >= 80 else 0.0,
                     "vrp_high": 1.0 if (_f(vg.get("vrp_pctile")) or 0) >= 75 else 0.0,
                     "d_day": 1.0 if rk.get("d_day") else 0.0,
                     "loss_used": min(1.0, float(rk.get("loss_used") or 0.0)),
                     "regime_mixed": 1.0 if rk.get("regime_mixed") else 0.0,
                     "event_window": 1.0 if rk.get("event_window") else 0.0}  # fmt: skip
        unc = round(min(1.0, sum(unc_parts.values()) / 3), 3)
        # direction with confirmation and hysteresis
        pv = (fam.get("PRICE") or {}).get("value")
        nonprice = {k: (fam.get(k) or {}).get("value") for k in ("ORDER_FLOW", "OPTIONS")}
        conflicts = []
        confirmed = False
        if d is not None and pv is not None:
            sgn = 1 if d > 0 else -1
            confirmed = any(v is not None and v * sgn >= CONFIRM for v in nonprice.values())
            conflicts = [k for k, v in nonprice.items() if v is not None and v * sgn <= -CONFLICT]
        broke_up = (day.get("health_inputs") or {}).get("structure_broken_against") and self.direction == "BEARISH"
        broke_dn = (day.get("health_inputs") or {}).get("structure_broken_against") and self.direction == "BULLISH"
        of_v, op_v = nonprice["ORDER_FLOW"], nonprice["OPTIONS"]

        def both_turned(sg: int) -> bool:
            return of_v is not None and op_v is not None and of_v * sg <= -0.25 and op_v * sg <= -0.25

        prev = self.direction
        if d is None:
            direc = prev
        elif prev == "BULLISH":
            weak = d <= EXIT and (broke_dn or both_turned(1))
            direc = "BEARISH" if d <= -ENTER and confirmed else "NEUTRAL" if weak else "BULLISH"
        elif prev == "BEARISH":
            weak = d >= -EXIT and (broke_up or both_turned(-1))
            direc = "BULLISH" if d >= ENTER and confirmed else "NEUTRAL" if weak else "BEARISH"
        elif (day.get("bars") or {}).get("15m", 0) < 2:
            direc = "NEUTRAL"
        elif abs(d) >= ENTER and not conflicts:
            direc = ("BULLISH" if d > 0 else "BEARISH") if confirmed else "NEUTRAL"
        else:
            direc = "NEUTRAL"
        lean_only = d is not None and abs(d) >= ENTER and not confirmed and not conflicts and direc == "NEUTRAL"
        self.direction = direc
        u = 1 if direc == "BULLISH" else -1 if direc == "BEARISH" else 0
        er5 = _f(day.get("er5")) or 0.0
        agr = fused.get("agreement") or 0.0
        sval = 0.0 if d is None else abs(d) * agr * (0.5 + 0.5 * er5) * (1 - 0.5 * unc)
        bands = ((0.6, "VERY_STRONG"), (0.42, "STRONG"), (0.26, "MODERATE"), (0.12, "WEAK"))
        strength = "NONE" if u == 0 else next((n for t, n in bands if sval >= t), "NONE")
        if u and not confirmed and strength in ("VERY_STRONG", "STRONG", "MODERATE"):
            strength = "WEAK"
        # immediate pressure (fast evidence)
        fast = [x for x in items if x["horizon"] == "immediate"]
        rw = sum(x["reliability"] for x in fast)
        ip = round(sum(x["value"] * x["reliability"] for x in fast) / rw, 3) if rw else None
        ipl = "UNKNOWN" if ip is None else "BUYING" if ip >= 0.25 else "SELLING" if ip <= -0.25 else "BALANCED"
        # health from combined evidence
        a = _f(hi.get("accel_ratio"))
        ext = _f(hi.get("extension_atr"))
        pull = _f(hi.get("pullback_of_leg")) or 0.0
        s_rec = _f(hi.get("recent_slope")) or 0.0
        rexp, rcon = _f(hi.get("range_expansion")), _f(hi.get("range_contraction"))
        ofi_now = None if ip is None else ip * (u or 1)
        opt_u = None if op_v is None else op_v * (u or 1)
        of_day_u = None if of_v is None else of_v * (u or 1)
        now_ns = now.timestamp() * 1e9
        against_sides = ("ASK", "SELL") if u > 0 else ("BID", "BUY")
        absorbed_against = bool(u) and any(
            str(x.get("side", "")).upper() in against_sides and now_ns - float(x.get("ts") or 0) <= 300e9
            for x in (ob.get("absorption") or [])[-5:]
        )
        rev_against = [p["strategy"] for p in rev if (p["side"] == "CE") != (u > 0)] if u else []
        why_h: list[str] = []
        nonprice_against = sum([ofi_now is not None and ofi_now <= -0.25, opt_u is not None and opt_u <= -0.15,
                                bool(rev_against)])  # fmt: skip
        if u == 0:
            health = "CONSOLIDATING" if (rcon is not None and rcon <= 0.6) or cons else "UNDEFINED"
            why_h.append("no confirmed day direction")
        elif hi.get("structure_broken_against") and hi.get("back_through_vwap") and nonprice_against >= 2:
            health = "REVERSING"
            why_h.append(f"5-/15-min structure broken, back through VWAP, {nonprice_against} non-price confirmations "
                         f"(immediate flow {ofi_now}, options {opt_u}, reversal plans {rev_against})")  # fmt: skip
        elif (ext is not None and ext >= 0.6 and (hi.get("delta_divergence") or hi.get("climax_bar")
              or absorbed_against) and (ofi_now is None or ofi_now <= 0.10)):  # fmt: skip
            health = "EXHAUSTED"
            why_h.append(f"extension {ext} ATR_d, divergence {hi.get('delta_divergence')}, climax "
                         f"{hi.get('climax_bar')}, absorption against {absorbed_against}, flow {ofi_now}")  # fmt: skip
        elif (s_rec <= 0 and pull >= 0.5) or (hi.get("structure_broken_against")) or (
                of_day_u is not None and opt_u is not None and of_day_u <= 0 and opt_u <= 0
                and (a or 0) < 0.6):  # fmt: skip
            health = "FADING"
            why_h.append(f"momentum {s_rec}, pullback {pull}, day flow {of_day_u}, options {opt_u}" +
                         (" — price-only structure break, not enough non-price confirmation for a reversal"
                          if hi.get("structure_broken_against") else ""))  # fmt: skip
        elif ((rcon is not None and rcon <= 0.6 and pull < 0.382) and (ofi_now is None or abs(ofi_now) < 0.25)) or (
                cons and not cont):  # fmt: skip
            health = "CONSOLIDATING"
            why_h.append(f"range contraction {rcon}, immediate flow {ofi_now}, magnet/straddle plans {len(cons)}")
        elif (a is not None and a >= 1.5 and (rexp or 0) >= 1.2 and ofi_now is not None and ofi_now >= 0.25
              and (opt_u is None or opt_u >= 0)):  # fmt: skip
            health = "ACCELERATING"
            why_h.append(f"acceleration {a}, range expansion {rexp}, immediate flow {ofi_now} with the trend, options "
                         f"{opt_u}")  # fmt: skip
        elif (a is not None and 0 < a < 0.6) or (ofi_now is not None and ofi_now < 0):
            health = "SLOWING"
            why_h.append(f"acceleration {a}, immediate flow {ofi_now}")
        else:
            health = "CONTINUING"
            why_h.append(f"acceleration {a}, flow {ofi_now}, options {opt_u}")
        base = HEALTH_BASE_RATE.get(str(day.get("health")))
        # relation of immediate pressure to the day
        if u == 0 or ip is None:
            rel = "NO_DAY_TREND" if u == 0 else "UNKNOWN"
        elif ip * u >= 0.25:
            rel = "WITH_TREND"
        elif ip * u > -0.25:
            rel = "BALANCED"
        else:
            rel = "COUNTER_TREND_THREAT" if health in ("FADING", "REVERSING", "EXHAUSTED") else "PULLBACK"
        contrib = sorted(({"family": k, "value": fam[k]["value"], "weight": w,
                           "contribution": round(w * float(fam[k]["value"]), 3)}
                          for k, w in fused["weights"].items()), key=lambda x: -abs(x["contribution"]))  # fmt: skip
        explanation = [
            f"Day {direc} ({'confirmed by ' + ', '.join(k for k, v in nonprice.items() if v is not None and d is not None and v * (1 if d > 0 else -1) >= CONFIRM) if confirmed else 'not confirmed by order flow / options'}); fused score {d}, agreement {agr}, effective independent desks {fused['n_eff']}",  # noqa: E501
            "Top contributions: " + ", ".join(f"{c['family']} {c['contribution']:+.2f}" for c in contrib[:4]),
            f"Health {health}: {'; '.join(why_h)}",
            f"Immediate {ipl} ({ip}) — {rel.replace('_', ' ').lower()}",
        ]  # fmt: skip
        if conflicts:
            explanation.append("Conflict: " + ", ".join(f"{k} {nonprice[k]}" for k in conflicts) + " against the price")
        if lean_only:
            explanation.append("Price leans but no order-flow / options confirmation: direction left NEUTRAL (lean "
                               "reported as UNCONFIRMED)")  # fmt: skip
        if unc >= 0.34:
            explanation.append("Risk uncertainty " + ", ".join(k for k, v in unc_parts.items() if v))
        self.report = {
            "ts": now.isoformat(timespec="seconds"),
            "day": {"direction": direc, "strength": strength, "health": health, "score": d,
                    "strength_value": round(sval, 3), "confirmed": confirmed, "unconfirmed_lean": lean_only and (
                        "BULLISH" if (d or 0) > 0 else "BEARISH"), "conflicts": conflicts, "er5": er5,
                    "price_only_health": day.get("health"), "health_base_rate_pts": base,
                    "levels": day.get("levels")},
            "immediate": {"score": ip, "pressure": ipl, "relation_to_day": rel},
            "fusion": {**fused, "families": fam, "contributions": contrib},
            "uncertainty": {"value": unc, "parts": unc_parts},
            "evidence": items, "excluded": excluded,
            "strategy_evidence": {"continuation": [p.get("strategy") for p in cont],
                                  "reversal_against_trend": rev_against,
                                  "consolidation": [p.get("strategy") for p in cons]},
            "memory": dict(memory or {}),
            "regime": None,  # set by the orchestrator after the classifier runs on this report
            "explanation": explanation,
            "summary": f"Day {direc} {strength} ({health}){' UNCONFIRMED lean' if lean_only else ''}; immediate "
                       f"{ipl} — {rel.replace('_', ' ').lower()}",
        }  # fmt: skip
        self.report["lifecycle"], self.report["lifecycle_events"] = self._lifecycle(now, view, fam, rel, lean_only, d)
        self.report["trend_read"] = self._trend_read(now, view, ctx)
        self.report["trend_nowcast"] = self._nowcast(now, view, ctx)
        self.report["early"] = self._early(now, view, ctx, imm)
        try:
            self.report["noise_area"] = self.noise.update(now, self._bars_today(now, view), ctx, self.report["early"])
        except Exception as e:  # the noise area never stops MRTIE
            self.report["noise_area"] = {"status": "ERROR", "why": f"{type(e).__name__}: {e}"[:200]}
        self.report["trend_gate"] = self.trend_gate
        return self.report

    def _nowcast(self, now: dt.datetime, view: Mapping[str, Any], ctx: Mapping[str, Any] | None) -> dict[str, Any]:
        """The anti-flicker trend nowcast on today's closed 1-minute bars (RECORD: it gates nothing)."""
        b1 = []
        for b in view.get("bars") or []:
            t = _ts(b.get("t"))
            vals = [_f(b.get(k)) for k in ("o", "h", "l", "c")]
            if b.get("forming") or t is None or t.date() != now.date() or None in vals:
                continue
            o, h, lo, c = (float(x) for x in vals)  # type: ignore[arg-type]
            b1.append({"t": t, "o": o, "h": h, "l": lo, "c": c, "v": _f(b.get("v")) or 0.0})
        try:
            return self.nowcast.update(ctx, b1)
        except Exception as e:  # the nowcast never stops MRTIE
            return {"status": "ERROR", "why": f"{type(e).__name__}: {e}"[:200]}

    @staticmethod
    def _bars_today(now: dt.datetime, view: Mapping[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for b in view.get("bars") or []:
            t = _ts(b.get("t"))
            vals = [_f(b.get(k)) for k in ("o", "h", "l", "c")]
            if t is None or t.date() != now.date() or None in vals:
                continue
            o, h, lo, c = (float(x) for x in vals)  # type: ignore[arg-type]
            out.append({"t": t, "o": o, "h": h, "l": lo, "c": c, "v": _f(b.get("v")) or 0.0,
                        "forming": bool(b.get("forming"))})  # fmt: skip
        return out

    def _early(self, now: dt.datetime, view: Mapping[str, Any], ctx: Mapping[str, Any] | None,
               imm: Mapping[str, Any]) -> dict[str, Any]:  # fmt: skip
        """Early (A) and developing (B) transition layers on today's 1-minute bars (closed once each, forming bar as a
        provisional read); OFI = MRTIE's immediate part, VDI from the last 5 closed bars' exchange delta."""
        b1: list[dict[str, Any]] = []
        for b in view.get("bars") or []:
            t = _ts(b.get("t"))
            vals = [_f(b.get(k)) for k in ("o", "h", "l", "c")]
            if t is None or t.date() != now.date() or None in vals:
                continue
            o, h, lo, c = (float(x) for x in vals)  # type: ignore[arg-type]
            b1.append({"t": t.isoformat(), "o": o, "h": h, "l": lo, "c": c, "v": _f(b.get("v")) or 0.0,
                       "delta": _f(b.get("delta")), "forming": bool(b.get("forming"))})  # fmt: skip
        last = [b for b in b1 if not b["forming"]][-5:]
        vdi = None
        if last and all(b["delta"] is not None for b in last):
            vol = sum(float(b["v"] or 0.0) for b in last)
            vdi = sum(float(b["delta"] or 0.0) for b in last) / (vol + 1e-9) if vol > 0 else None
        flow = {"ofi": _f((imm.get("parts") or {}).get("ofi")), "vdi": vdi}
        t0 = dt.datetime.now(dt.UTC)
        try:
            out = self.early.update(now, b1, ctx, flow, self.report.get("day"))
        except Exception as e:  # the early layer never stops MRTIE
            return {"state": "ERROR", "why": f"{type(e).__name__}: {e}"[:200], "authorises_trades": False}
        last_t = _ts(out.get("last_bar"))
        if last_t is not None and (last_t.tzinfo is None) != (now.tzinfo is None):
            last_t = None
        out["latency"] = {"compute_ms": round((dt.datetime.now(dt.UTC) - t0).total_seconds() * 1000, 2),
                          "bar_close_to_update_sec": None if last_t is None else round(
                              (now - last_t).total_seconds() - 60, 1)}  # fmt: skip
        return out

    def _trend_read(self, now: dt.datetime, view: Mapping[str, Any], ctx: Mapping[str, Any] | None) -> dict[str, Any]:
        """The trend read on the session's closed 1-minute bars (naive IST times), without its per-bar history."""
        if not ctx:
            return {"status": "NO_DATA", "why": "no day context"}
        b1 = []
        for b in view.get("bars") or []:
            t = _ts(b.get("t"))
            if b.get("forming") or t is None or t.date() != now.date():
                continue
            vals = [_f(b.get(k)) for k in ("o", "h", "l", "c")]
            if None in vals:
                continue
            o, h, lo, c = (float(x) for x in vals)  # type: ignore[arg-type]
            b1.append({"t": t, "o": o, "h": h, "l": lo, "c": c, "v": _f(b.get("v")) or 0.0})
        try:
            ev = {k: {"score": v.get("score"), "kappa": v.get("kappa")} for k, v in self.evidence.items()}
            out = dict(self.trend_read.update(ctx, b1, now, evidence=ev))
            out["evidence"] = {
                k: {kk: v.get(kk) for kk in ("score", "kappa", "parts", "n")} | {"measured": self.evidence_kappa.get(k)}
                for k, v in self.evidence.items()
            }
            return out
        except Exception as e:  # the read never stops MRTIE
            return {"status": "ERROR", "why": f"{type(e).__name__}: {e}"[:200]}

    def _lifecycle(  # noqa: PLR0917
        self, now: dt.datetime, view: Mapping[str, Any], fam: Mapping[str, Mapping[str, Any]], rel: str,
        lean_only: bool, d: float | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:  # fmt: skip
        """Step the trend lifecycle on a newly closed 5-minute bar and report it with this cycle's evidence."""
        day = self.report.get("day") or {}
        ev = {
            "mrtie_direction": day.get("direction"), "mrtie_confirmed": day.get("confirmed"),
            "strength": day.get("strength"), "health": day.get("health"), "immediate_relation": rel,
            "order_flow": (fam.get("ORDER_FLOW") or {}).get("value"),
            "options": (fam.get("OPTIONS") or {}).get("value"),
            "families": {k: v.get("value") for k, v in fam.items()},
            "unconfirmed_lean": ("BULLISH" if (d or 0) > 0 else "BEARISH") if lean_only else None,
        }  # fmt: skip
        raw = view.get("bars") or []
        b5 = bars_n(raw, 5, now)
        ob = view.get("orderbook") or {}
        a1 = _f(ob.get("atr_1m"))
        events: list[dict[str, Any]] = []
        try:
            events = self.lifecycle.step(now, b5, None if a1 is None else a1 * math.sqrt(5), ev)
            b15 = bars_n(raw, 15, now)
            h15, l15 = confirmed_swings(b15, 1)
            u = {"BULLISH": 1, "BEARISH": -1}.get(str(self.lifecycle.s.get("confirmed") or ""), 0)
            ctx15 = None
            if u and len(h15) >= 2 and len(l15) >= 2:
                dh, dl = (h15[-1][1] - h15[-2][1]) * u, (l15[-1][1] - l15[-2][1]) * u
                ctx15 = "WITH" if dh > 0 and dl > 0 else "AGAINST" if dh < 0 and dl < 0 else "MIXED"
            rep = self.lifecycle.report(now, ev, (view.get("live") or {}).get("data_ts"), ctx15)
        except Exception as exc:  # the lifecycle never stops MRTIE: no lifecycle = no new entry (the gate)
            rep = {"current_lifecycle_phase": "UNDETERMINED", "error": repr(exc)[:200]}
        return rep, events


_HARD = ("NO_LIQUID_STRIKE", "SPREAD_TOO_WIDE", "STALE_QUOTE", "NO_QUOTE", "PRICE_ALREADY_BEYOND_INVALIDATION",
         "LEVEL_TOO_FAR_FROM_PRICE")  # fmt: skip


def _hard_blocked(p: Mapping[str, Any]) -> bool:
    """A plan whose own trigger fired counts as strategy evidence unless its data or setup is invalid."""
    b = str(p.get("blocked") or "")
    return any(b.startswith(h) for h in _HARD)
