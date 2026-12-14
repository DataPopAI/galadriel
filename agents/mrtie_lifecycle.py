"""MRTIE's persistent Trend Lifecycle State (owner 2026-12-14 16:57) — part of MRTIE, owned and updated by
``agents.mrtie.MRTIE``; not a separate engine.

MRTIE answers "what is the direction now" (fused, confirmed, with hysteresis). This module keeps HOW the market got
there: a deterministic state machine evaluated on every newly CLOSED 5-minute bar (no forming bar, no look-ahead), with
a chronological, append-only transition history.

Structure is the primary input, read with the Structure Engine's own primitives and parameters
(``engine.strat.dtme.confirmed_swings`` / ``bars_n``; DEFAULTS["structure5"]: a swing = 2 closed 5-minute bars each
side, buffer 0.3 × ATR5, displacement 1.0 × ATR5, 2 probes = fading). The other desks enter through MRTIE's fused
families (already de-duplicated by MRTIE's Σ⁻¹ weighting): ORDER_FLOW (Orderbook desk), OPTIONS (Options desk) are the
non-price confirmations; INDICATORS / PRICE / STRATEGIES / MEMORY are reported as support / contradiction. Nothing is
invented: a missing family is "not available", never counted as confirmation.

Phases (mirrored for BEARISH; ``u`` = +1 bullish, −1 bearish):

  UNDETERMINED        fewer than three closed 5-minute bars (no range yet)
  SIDEWAYS            range = latest confirmed 5-minute swing high / low (the 15-minute opening range until swings
                      exist); sweeps of an edge (wick beyond + buffer, close back inside) are recorded
  {DIR}_TRANSITION    a 5-minute close beyond the range edge + buffer (a breakout / breakdown ATTEMPT)
  FAILED_BREAKOUT / FAILED_BREAKDOWN
                      the attempt closes back inside before acceptance (the Structure Engine's BREAK_PENDING →
                      reclaimed rule, mirrored); one bar, then RETURN_TO_CONSOLIDATION → SIDEWAYS
  {DIR}_DEVELOPING    accepted: the next close stays beyond (or the break bar displaced ≥ 1 ATR5) AND no non-price
                      family is against at ≤ −0.30 (MRTIE's CONFLICT)
  {DIR}_ESTABLISHED   HH + HL (LL + LH) with a swing formed after the transition AND MRTIE's day direction is the same
                      and confirmed (MRTIE needs order flow or options to agree) → confirmed_direction set
  {DIR}_CONTINUATION  after a pullback (a protective swing formed after the last extreme) a new extreme is ACCEPTED
  {DIR}_WEAKENING     MRTIE health FADING, the protective swing probed twice, two failed continuation attempts, or a
                      close through the protective swing WITHOUT non-price confirmation (price-only = fading, as MRTIE)
  {DIR}_EXHAUSTION    MRTIE health EXHAUSTED, or a further failed continuation while weakening
  {OPP}_REVERSAL_DEVELOPING
                      a 5-minute close through the protective swing − buffer AND (a non-price family against at
                      ≤ −0.15 OR MRTIE's immediate relation COUNTER_TREND_THREAT); one lower high alone never does it
  {OPP}_REVERSAL_CONFIRMED
                      the opposite pattern (LH + LL) with its new swing after the break AND a non-price family agreeing
                      with the new direction (≥ +0.15) → a NEW lifecycle (new id); the old one is kept in the history
  RETURN_TO_CONSOLIDATION
                      directional structure lost (MRTIE NEUTRAL and no HH/HL, or a reversal that formed no structure in
                      six bars); directional assumptions reset; next bar SIDEWAYS
  A reversal that is reclaimed (close back beyond the broken swing + buffer) returns to {DIR}_WEAKENING
  (FAILED_REVERSAL).

Three directions are kept apart: ``confirmed_direction`` (trading eligibility), ``current_lifecycle_phase`` (context)
and ``developing_direction`` (early warning: a transition or reversal in progress, MRTIE's unconfirmed lean, or a
1-minute counter-trend threat). Maturity: EARLY (transition / developing), ESTABLISHED, MATURE (legs ≥ MATURE_LEGS),
WEAKENING, EXHAUSTED — from the phase, the number of accepted legs, extension from the lifecycle's origin in ATR5 and
the
pullback depths (MATURE_LEGS is validated by tools/lifecycle_backtest.py).

Every transition, swing, sweep, fakeout and later validation is an event (event_key = lifecycle_id:seq, idempotent);
each transition carries the full state so the lifecycle can be rebuilt from the events (``load``).
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

from engine.ind.smc import smc_state
from engine.strat.dtme import DEFAULTS, confirmed_swings

__all__ = ["ELIGIBLE_PHASES", "MATURE_LEGS", "LifecycleTracker", "eligibility"]

S5 = DEFAULTS["structure5"]
PIVOT = int(S5["pivot_bars"])
BUF_K = float(S5["buffer_atr5_k"])
DISP_K = float(S5["displacement_atr5"])
PROBES = int(S5["hl_tests"])
CONFIRM, CONFLICT = 0.15, 0.30  # = agents/mrtie.py
MATURE_LEGS = 3  # accepted legs in one lifecycle from which a with-trend entry counts as late (lifecycle_backtest)
NO_STRUCTURE_BARS = 2 * PIVOT + 2  # bars in which a swing could have been confirmed (5-minute pivot window)
FAMILY_DESK = {"ORDER_FLOW": "orderbook", "OPTIONS": "options", "INDICATORS": "indicators", "PRICE": "indicators",
               "STRATEGIES": "strategies", "MEMORY": "memory"}  # fmt: skip
DIRS = {1: "BULLISH", -1: "BEARISH"}
# phases in which a NEW entry may be considered, and on which side (the gate in agents/decision.py)
ELIGIBLE_PHASES = ("DEVELOPING", "ESTABLISHED", "CONTINUATION", "WEAKENING", "REVERSAL_CONFIRMED")


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _name(u: int, base: str) -> str:
    return f"{DIRS[u]}_{base}"


class LifecycleTracker:
    """One instrument's lifecycle for one session. ``step`` on each new closed 5-minute bar; ``report`` every cycle."""

    def __init__(self, symbol: str = "NIFTY-FUT") -> None:
        self.symbol = symbol
        self.reset(None)

    # -- state ---------------------------------------------------------------------------------------
    def reset(self, day: dt.date | None) -> None:
        self.day = day
        self.s: dict[str, Any] = {
            "phase": "UNDETERMINED", "prev_phase": None, "u": 0, "confirmed": None, "prev_confirmed": None,
            "lifecycle_n": 0, "lifecycle_id": None, "lifecycle_start": None, "phase_start": None, "seq": 0,
            "last_bar": None, "range": None, "level": None, "origin": None, "break_t": None, "bars_in_phase": 0,
            "legs": 0, "continuations": 0, "failed_cont": 0, "attempt": None, "extreme": None, "pullbacks": [],
            "n_highs": 0, "n_lows": 0, "last_transition": None, "pending": [], "trigger": None, "reason": None,
            "confidence": None, "status": None, "smc_seen": [],
        }  # fmt: skip
        self.smc: dict[str, Any] = {}
        self.history: list[dict[str, Any]] = []
        self.new_events: list[dict[str, Any]] = []

    def load(self, events: Sequence[Mapping[str, Any]]) -> None:
        """Rebuild from persisted events (oldest first): the last event's state wins; the history is the transitions."""
        tr = [e for e in events if e.get("kind") == "TRANSITION" and e.get("state")]
        if not tr:
            return
        self.s = dict(tr[-1]["state"])
        self.history = [{k: e.get(k) for k in ("ts", "lifecycle_id", "prev_phase", "phase", "trigger", "reason")}
                        for e in tr]  # fmt: skip

    # -- evidence ------------------------------------------------------------------------------------
    @staticmethod
    def _np(ev: Mapping[str, Any]) -> list[float]:
        return [v for v in (_f(ev.get("order_flow")), _f(ev.get("options"))) if v is not None]

    def _agree(self, ev: Mapping[str, Any], u: int) -> bool:
        return any(v * u >= CONFIRM for v in self._np(ev))

    def _against(self, ev: Mapping[str, Any], u: int, k: float = CONFIRM) -> bool:
        return any(v * u <= -k for v in self._np(ev))

    # -- events --------------------------------------------------------------------------------------
    def _event(self, now: dt.datetime, kind: str, **kw: Any) -> dict[str, Any]:
        s = self.s
        s["seq"] += 1
        e = {"event_key": f"{s['lifecycle_id'] or f'L{now:%Y%m%d}-0'}:{s['seq']}", "kind": kind,
             "ts": now.isoformat(timespec="seconds"), "lifecycle_id": s["lifecycle_id"], "seq": s["seq"],
             **kw}  # fmt: skip
        self.new_events.append(e)
        return e

    def _go(  # noqa: PLR0917
        self, now: dt.datetime, phase: str, trigger: str, reason: str, ev: Mapping[str, Any],
            status: str = "PRELIMINARY", new_lifecycle: bool = False) -> None:  # fmt: skip
        s = self.s
        if new_lifecycle:
            s["lifecycle_n"] += 1
            s["lifecycle_id"] = f"L{now:%Y%m%d}-{s['lifecycle_n']}"
            s["lifecycle_start"] = now.isoformat(timespec="seconds")
            s["legs"] = s["continuations"] = s["failed_cont"] = 0
            s["pullbacks"], s["accepted_level"], s["attempt"] = [], None, None
        prev = s["phase"]
        s.update(prev_phase=prev, phase=phase, phase_start=now.isoformat(timespec="seconds"), bars_in_phase=0,
                 trigger=trigger, reason=reason, status=status,
                 last_transition=now.isoformat(timespec="seconds"))  # fmt: skip
        # validation of the transition this one follows (a later outcome: validated / invalidated / fakeout)
        for p in s["pending"]:
            p["outcome"] = ("FAKEOUT" if phase.startswith("FAILED_") else
                            "INVALIDATED" if phase in ("RETURN_TO_CONSOLIDATION",) or "FAILED_REVERSAL" in reason
                            else "VALIDATED")  # fmt: skip
            self._event(now, "VALIDATION", of_seq=p["seq"], of_phase=p["phase"], outcome=p["outcome"], by_phase=phase)
        e = self._event(now, "TRANSITION", prev_phase=prev, phase=phase, trigger=trigger, reason=reason,
                        status=status, prev_direction=s["prev_confirmed"], confirmed_direction=s["confirmed"],
                        evidence=self._evidence_lists(ev), state=None)  # fmt: skip
        s["pending"] = [{"seq": e["seq"], "phase": phase}]
        e["state"] = dict(s)  # the state AFTER the transition (rebuild with ``load``)
        self.history.append({k: e.get(k) for k in ("ts", "lifecycle_id", "prev_phase", "phase", "trigger", "reason")})

    def _evidence_lists(self, ev: Mapping[str, Any]) -> dict[str, Any]:
        u = self.s["u"] or 0
        fam = ev.get("families") or {}
        sup: list[str] = []
        con: list[str] = []
        for f, v in fam.items():
            x = _f(v)
            if x is None or not u:
                continue
            (sup if x * u >= CONFIRM else con if x * u <= -CONFIRM else []).append(f"{FAMILY_DESK.get(f, f)}:{f} "
                                                                                  f"{x:+.2f}")  # fmt: skip
        return {"supporting": sup, "contradicting": con, "mrtie": {k: ev.get(k) for k in (
            "mrtie_direction", "mrtie_confirmed", "strength", "health", "immediate_relation")}}  # fmt: skip

    # -- the state machine (one closed 5-minute bar) -------------------------------------------------
    def step(self, now: dt.datetime, b5: Sequence[Mapping[str, Any]], atr5: float | None,
             ev: Mapping[str, Any]) -> list[dict[str, Any]]:  # fmt: skip
        """Evaluate the newest closed 5-minute bar of ``b5`` (closed bars, oldest first). Returns the new events.
        A bar at or before the last evaluated one is ignored (duplicates / out-of-order data never move the state)."""
        self.new_events = []
        if self.day != now.date():
            self.reset(now.date())
        s = self.s
        if not b5:
            return []
        bar = b5[-1]
        bt = str(bar["t"])
        if s["last_bar"] is not None and bt <= str(s["last_bar"]):
            return []
        s["last_bar"] = bt
        s["bars_in_phase"] += 1
        if atr5 is None or atr5 <= 0:
            rs = [float(b["h"]) - float(b["l"]) for b in b5[-6:]]
            atr5 = sum(rs) / len(rs) if rs else None
        if not atr5:
            return []
        buf, disp = BUF_K * atr5, DISP_K * atr5
        c, h, lo = float(bar["c"]), float(bar["h"]), float(bar["l"])
        # BOS / CHoCH / MSS, FVG, order blocks (engine/ind/smc.py; owner 2026-12-14 17:19) on the same closed bars
        self.smc = smc_state(b5, atr5)
        last_i = len(b5) - 1
        here = [e for e in self.smc.get("events") or [] if e.get("bar_index") == last_i]
        seen = set(s.get("smc_seen") or [])
        for e in here:
            self._event(now, e["kind"], direction=e["direction"], level=e["level"], close=e["close"],
                        displacement=e["displacement"], mss=e["mss"], swing_t=e["swing_t"])  # fmt: skip
        for g in self.smc.get("fvg") or []:
            key = f"FVG:{g['t']}:{g['kind']}"
            if g.get("bar_index") == last_i and key not in seen:
                seen.add(key)
                self._event(now, "FVG", direction=g["kind"], low=g["low"], high=g["high"], size_atr5=g["size_atr5"])
        for z in self.smc.get("order_blocks") or []:
            key = f"OB:{z['t']}:{z['kind']}"
            if key not in seen:
                seen.add(key)
                self._event(now, "ORDER_BLOCK", direction=z["kind"], low=z["low"], high=z["high"], block_t=z["t"])
        s["smc_seen"] = sorted(seen)[-300:]

        def smc_break(sg: int) -> dict[str, Any] | None:
            return next((e for e in here if e["direction"] == DIRS[sg]), None)

        highs, lows = confirmed_swings(b5, PIVOT)
        if len(highs) > s["n_highs"] or len(lows) > s["n_lows"]:
            for t, p, kind in [*[(t, p, "HIGH") for t, p in highs[s["n_highs"]:]],
                               *[(t, p, "LOW") for t, p in lows[s["n_lows"]:]]]:  # fmt: skip
                seq_ = highs if kind == "HIGH" else lows
                i = next(j for j, x in enumerate(seq_) if x[0] == t)
                lab = None
                if i > 0:
                    up_ = p > seq_[i - 1][1]
                    lab = ("HH" if up_ else "LH") if kind == "HIGH" else ("HL" if up_ else "LL")
                self._event(now, "SWING", swing=kind, label=lab, price=p, swing_t=str(t))
            s["n_highs"], s["n_lows"] = len(highs), len(lows)
        ph = s["phase"]
        u = int(s["u"] or 0)
        # ---- no range yet
        if ph == "UNDETERMINED":
            if len(b5) >= 3:
                rng = (max(float(b["h"]) for b in b5[:3]), min(float(b["l"]) for b in b5[:3]))
                s["range"] = list(rng)
                self._go(now, "SIDEWAYS", "OPENING_RANGE", f"15-minute range {rng[1]:.1f}–{rng[0]:.1f}", ev,
                         new_lifecycle=True)  # fmt: skip
            return self.new_events
        if ph in ("FAILED_BREAKOUT", "FAILED_BREAKDOWN"):
            self._go(now, "RETURN_TO_CONSOLIDATION", "FAKEOUT", "the attempt failed; back to the range", ev)
            return self.new_events
        if ph == "RETURN_TO_CONSOLIDATION":
            s.update(u=0, prev_confirmed=s["confirmed"], confirmed=None, attempt=None, level=None)
            s["range"] = [highs[-1][1] if highs else h, lows[-1][1] if lows else lo]
            self._go(now, "SIDEWAYS", "CONSOLIDATION", "directional assumptions reset", ev, new_lifecycle=True)
            return self.new_events
        # ---- sideways: range, sweeps, breakout attempts
        if ph == "SIDEWAYS":
            hi, rl = (float(x) for x in s["range"])
            # the range = the latest confirmed 5-minute swing high / low (classical structure), once they exist
            hi = float(highs[-1][1]) if highs else hi
            rl = float(lows[-1][1]) if lows else rl
            for sgn, edge in ((1, hi), (-1, rl)):
                beyond_c = (c - edge) * sgn > buf
                wick = ((h if sgn > 0 else lo) - edge) * sgn > buf
                if beyond_c:
                    s.update(u=sgn, level=edge, origin=rl if sgn > 0 else hi, break_t=bt, extreme=h if sgn > 0 else lo)
                    sb = smc_break(sgn)
                    tag = f"{sb['kind']}{' / MSS' if sb['mss'] else ''}: " if sb else ""
                    if ((c - edge) * sgn >= disp or (sb is not None and sb["displacement"])) and not self._against(
                            ev, sgn, CONFLICT):  # fmt: skip
                        self._go(now, _name(sgn, "DEVELOPING"), "DISPLACEMENT_BREAK",
                                 f"{tag}close {c:.1f} beyond {edge:.1f} with displacement (≥ {DISP_K:g} ATR5 or a "
                                 f"fair value gap left behind)", ev, "DEVELOPING", new_lifecycle=True)  # fmt: skip
                        s["legs"] = 1
                    else:
                        self._go(now, _name(sgn, "TRANSITION"), "BREAKOUT_ATTEMPT" if sgn > 0 else "BREAKDOWN_ATTEMPT",
                                 f"{tag}5-minute close {c:.1f} beyond the range {'high' if sgn > 0 else 'low'} "
                                 f"{edge:.1f}", ev, new_lifecycle=True)  # fmt: skip
                    return self.new_events
                if wick:
                    self._event(now, "SWEEP", side="HIGH" if sgn > 0 else "LOW", level=edge,
                                extreme=h if sgn > 0 else lo, close=c)  # fmt: skip
            s["range"] = [hi, rl]
            return self.new_events
        # ---- directional phases (u = the lifecycle's direction; for a reversal, the NEW direction)
        level = _f(s["level"])
        if ph.endswith("_TRANSITION"):
            assert level is not None
            if (c - level) * u <= 0:
                self._go(now, "FAILED_BREAKOUT" if u > 0 else "FAILED_BREAKDOWN", "NO_ACCEPTANCE",
                         f"closed back at {c:.1f} inside {level:.1f}", ev)  # fmt: skip
            elif not self._against(ev, u, CONFLICT):
                s["legs"] = 1
                self._go(now, _name(u, "DEVELOPING"), "ACCEPTANCE", f"second close beyond {level:.1f}", ev,
                         "DEVELOPING")  # fmt: skip
            return self.new_events
        ext = s["extreme"]
        s["extreme"] = (max(ext, h) if u > 0 else min(ext, lo)) if ext is not None else (h if u > 0 else lo)
        prot_sw = lows if u > 0 else highs
        opp_sw = highs if u > 0 else lows
        after = [x for x in prot_sw if str(x[0]) >= str(s["break_t"] or "")]
        after_opp = [x for x in opp_sw if str(x[0]) >= str(s["break_t"] or "")]
        pattern_with = (len(opp_sw) >= 2 and (opp_sw[-1][1] - opp_sw[-2][1]) * u > 0 and len(prot_sw) >= 2
                        and (prot_sw[-1][1] - prot_sw[-2][1]) * u > 0)  # fmt: skip
        mr_same = ev.get("mrtie_direction") == DIRS[u] and bool(ev.get("mrtie_confirmed"))
        prot = prot_sw[-1][1] if prot_sw else level
        if ph.endswith("_DEVELOPING") and "REVERSAL" not in ph:
            if level is not None and (c - level) * u < -buf:
                self._go(now, "FAILED_BREAKOUT" if u > 0 else "FAILED_BREAKDOWN", "LATE_FAILURE",
                         f"back inside {level:.1f} after acceptance", ev)  # fmt: skip
            elif pattern_with and (after or after_opp) and mr_same:
                s.update(prev_confirmed=s["confirmed"], confirmed=DIRS[u])
                self._go(now, _name(u, "ESTABLISHED"), "STRUCTURE_CONFIRMED",
                         f"{'HH + HL' if u > 0 else 'LL + LH'} after the break and MRTIE {DIRS[u]} confirmed", ev,
                         "ESTABLISHED")  # fmt: skip
            return self.new_events
        if ph.endswith("_REVERSAL_DEVELOPING"):
            assert level is not None
            new_pat = (len(opp_sw) >= 2 and (opp_sw[-1][1] - opp_sw[-2][1]) * u > 0 and len(prot_sw) >= 2
                       and (prot_sw[-1][1] - prot_sw[-2][1]) * u > 0 and (after or after_opp))  # fmt: skip
            # a market structure shift (CHoCH with displacement) in the new direction after the break also confirms
            mss_new = any(e.get("mss") and e["direction"] == DIRS[u] and str(e["t"]) > str(s["break_t"] or "")
                          for e in self.smc.get("events") or [])  # fmt: skip
            if (c - level) * u < -buf:  # reclaimed: the old trend's broken swing is back
                s.update(u=-u, level=None, break_t=s.get("trend_break_t"), accepted_level=None, attempt=None,
                         extreme=s.get("old_extreme"))  # fmt: skip
                self._go(now, _name(-u, "WEAKENING"), "FAILED_REVERSAL", f"reclaimed {level:.1f}", ev)
            elif (new_pat or mss_new) and self._agree(ev, u):
                s.update(prev_confirmed=s["confirmed"], confirmed=DIRS[u], origin=s.get("old_extreme"), legs=1)
                why = f"{'LH + LL' if u < 0 else 'HL + HH'}" if new_pat else "MSS"
                self._go(now, _name(u, "REVERSAL_CONFIRMED"), "REVERSAL_CONFIRMED",
                         f"{why} after the break of {level:.1f}, order flow / options confirm", ev, "ESTABLISHED",
                         new_lifecycle=True)  # fmt: skip
                s["legs"] = 1
            elif s["bars_in_phase"] >= NO_STRUCTURE_BARS and ev.get("mrtie_direction") not in (DIRS[u], DIRS[-u]):
                self._go(now, "RETURN_TO_CONSOLIDATION", "NO_NEW_STRUCTURE",
                         f"no structure in {NO_STRUCTURE_BARS} bars after the break; MRTIE NEUTRAL", ev)  # fmt: skip
            return self.new_events
        # ESTABLISHED / CONTINUATION / WEAKENING / EXHAUSTION / REVERSAL_CONFIRMED
        brk = prot is not None and (c - float(prot)) * u < -buf
        threat = ev.get("immediate_relation") == "COUNTER_TREND_THREAT"
        if brk:
            if self._against(ev, u) or threat:
                s.update(old_extreme=s["extreme"], trend_break_t=s["break_t"], u=-u, level=prot, break_t=bt,
                         extreme=lo if u > 0 else h, accepted_level=None, attempt=None)  # fmt: skip
                sb = smc_break(-u)
                self._go(now, _name(-u, "REVERSAL_DEVELOPING"),
                         ("MSS" if sb["mss"] else sb["kind"]) if sb else "PROTECTIVE_SWING_BROKEN",
                         f"close {c:.1f} through the protective swing {prot:.1f} with "
                         + ("non-price evidence against" if self._against(ev, u)
                            else "a 1-minute counter-trend threat"),
                         ev, "DEVELOPING")  # fmt: skip
                return self.new_events
            if not ph.endswith(("WEAKENING", "EXHAUSTION")):
                self._go(now, _name(u, "WEAKENING"), "PRICE_ONLY_BREAK",
                         f"close through {prot:.1f} without order-flow / options confirmation", ev)  # fmt: skip
                return self.new_events
        # continuation attempts: a close beyond the latest swing extreme in the trend direction
        last_ext = opp_sw[-1][1] if opp_sw else None
        att = s["attempt"]
        if att is not None:
            if (c - float(att["level"])) * u > 0:
                s["attempt"] = None
                s["accepted_level"] = float(att["level"])
                s["legs"] += 1
                pulled = bool(prot_sw) and str(prot_sw[-1][0]) > str(att.get("since") or "")
                if pulled or ph.endswith(("WEAKENING", "EXHAUSTION", "ESTABLISHED", "REVERSAL_CONFIRMED")):
                    s["continuations"] += 1
                    why = (f"new {'high' if u > 0 else 'low'} beyond {float(att['level']):.1f} accepted"
                           f"{' after a pullback' if pulled else ''}")  # fmt: skip
                    if ph.endswith("CONTINUATION"):  # another leg of the same phase: an event, not a transition
                        self._event(now, "CONTINUATION_LEG", legs=s["legs"], reason=why)
                        return self.new_events
                    # out of weakening / exhaustion only with order flow or options agreeing (missing ≠ confirmed)
                    if not ph.endswith(("WEAKENING", "EXHAUSTION")) or self._agree(ev, u):
                        self._go(now, _name(u, "CONTINUATION"), "BOS_ACCEPTED", why, ev, "ESTABLISHED")
                        return self.new_events
            else:
                s["attempt"] = None
                s["failed_cont"] += 1
                self._event(now, "FAILED_CONTINUATION", level=att["level"], close=c)
        elif (
            last_ext is not None
            and (c - float(last_ext)) * u > 0
            and (s.get("accepted_level") is None or (float(last_ext) - float(s["accepted_level"])) * u > 0)
        ):
            # a NEW swing extreme is being attacked (an already accepted level is not attempted twice)
            s["attempt"] = {"level": last_ext, "t": bt, "since": str(opp_sw[-1][0])}
        # deterioration
        probes = 0
        if prot is not None:
            t_p = str(prot_sw[-1][0]) if prot_sw else ""
            later = [b for b in b5 if str(b["t"]) > t_p][PIVOT:]  # the swing's own confirming bars are not probes
            probes = sum(1 for b in later if ((float(b["l"]) if u > 0 else float(b["h"])) - float(prot)) * u <= buf)
        health = str(ev.get("health") or "")
        if health == "EXHAUSTED" or (ph.endswith("WEAKENING") and s["failed_cont"] >= PROBES + 1):
            if not ph.endswith("EXHAUSTION"):
                self._go(now, _name(u, "EXHAUSTION"), "EXHAUSTION",
                         f"MRTIE health {health}; failed continuations {s['failed_cont']}", ev)  # fmt: skip
            return self.new_events
        if not ph.endswith(("WEAKENING", "EXHAUSTION")) and (health == "FADING" or probes >= PROBES
                                                              or s["failed_cont"] >= PROBES):  # fmt: skip
            self._go(now, _name(u, "WEAKENING"), "MOMENTUM_FADING",
                     f"MRTIE health {health}, protective swing probed {probes}×, failed continuations "
                     f"{s['failed_cont']}", ev)  # fmt: skip
            return self.new_events
        if ph.endswith(("WEAKENING", "EXHAUSTION")) and ev.get("mrtie_direction") not in (DIRS[u],) \
                and not pattern_with and s["bars_in_phase"] >= NO_STRUCTURE_BARS:  # fmt: skip
            self._go(now, "RETURN_TO_CONSOLIDATION", "TREND_LOST",
                     "MRTIE no longer in the trend's direction and no HH/HL structure", ev)  # fmt: skip
            return self.new_events
        # pullback depth of the last leg (maturity input)
        if prot_sw and s["extreme"] is not None and s.get("origin") is not None:
            leg = abs(float(s["extreme"]) - float(s["origin"]))
            if leg > 0:
                s["last_pullback"] = round(abs(float(s["extreme"]) - c) / leg, 3)
        return self.new_events

    # -- output ----------------------------------------------------------------------------------------
    def maturity(self) -> str:
        ph, s = self.s["phase"], self.s
        if ph.endswith("EXHAUSTION"):
            return "EXHAUSTED"
        if ph.endswith("WEAKENING"):
            return "WEAKENING"
        if ph.endswith(("TRANSITION", "_DEVELOPING")) and "REVERSAL" not in ph:
            return "EARLY" if ph.endswith("TRANSITION") else "DEVELOPING"
        if ph.endswith(("ESTABLISHED", "CONTINUATION", "REVERSAL_CONFIRMED")):
            return "MATURE" if int(s["legs"]) >= MATURE_LEGS else "ESTABLISHED"
        return "NONE"

    def report(self, now: dt.datetime, ev: Mapping[str, Any], data_ts: str | None,
               ctx15: str | None = None) -> dict[str, Any]:  # fmt: skip
        s = self.s
        ph = s["phase"]
        u = int(s["u"] or 0)
        developing = None
        if ph.endswith(("TRANSITION", "REVERSAL_DEVELOPING")) or (ph.endswith("_DEVELOPING") and u):
            developing = DIRS.get(u)
        elif ev.get("immediate_relation") == "COUNTER_TREND_THREAT" and s["confirmed"]:
            developing = "BEARISH" if s["confirmed"] == "BULLISH" else "BULLISH"
        elif ev.get("unconfirmed_lean"):
            developing = ev.get("unconfirmed_lean")
        age = None
        if data_ts:
            try:
                age = round((now - dt.datetime.fromisoformat(str(data_ts))).total_seconds(), 1)
            except ValueError:
                age = None
        try:
            dur = round((now - dt.datetime.fromisoformat(str(s["phase_start"]))).total_seconds() / 60, 1)
        except (TypeError, ValueError):
            dur = None
        lists = self._evidence_lists(ev)
        # phase confidence: structural certainty (status) × share of available non-price evidence agreeing
        stw = {"PRELIMINARY": 0.5, "DEVELOPING": 0.75, "ESTABLISHED": 1.0}.get(str(s["status"]), 0.5)
        npv = self._np(ev)
        agr = (sum(1 for v in npv if v * u >= CONFIRM) / len(npv)) if npv and u else None
        conf = round(stw * (0.5 + 0.5 * agr), 2) if agr is not None else round(0.5 * stw, 2)
        return {
            "lifecycle_id": s["lifecycle_id"], "current_lifecycle_phase": ph,
            "previous_lifecycle_phase": s["prev_phase"],
            "lifecycle_start_time": s["lifecycle_start"], "phase_start_time": s["phase_start"],
            "phase_duration_min": dur, "trend_maturity": self.maturity(), "legs": s["legs"],
            "continuations": s["continuations"], "failed_continuations": s["failed_cont"],
            "last_pullback_of_leg": s.get("last_pullback"),
            "transition_status": s["status"], "transition_reason": s["reason"], "transition_trigger": s["trigger"],
            "transition_confidence": conf, "confidence_calibrated": False,
            "confirmed_direction": s["confirmed"], "developing_direction": developing,
            "previous_confirmed_direction": s["prev_confirmed"],
            "reversal_status": ("CONFIRMED" if ph.endswith("REVERSAL_CONFIRMED") else
                                "DEVELOPING" if ph.endswith("REVERSAL_DEVELOPING") else "NONE"),
            "fakeout_status": ("FAILED_BREAKOUT" if ph == "FAILED_BREAKOUT" else
                               "FAILED_BREAKDOWN" if ph == "FAILED_BREAKDOWN" else
                               "ATTEMPT_PENDING" if ph.endswith("TRANSITION") else "NONE"),
            "continuation_status": ("ATTEMPT_PENDING" if s["attempt"] else
                                    "CONTINUING" if ph.endswith(("CONTINUATION", "ESTABLISHED")) else
                                    "DETERIORATING" if ph.endswith(("WEAKENING", "EXHAUSTION")) else "NONE"),
            "supporting_desks": sorted({x.split(":")[0] for x in lists["supporting"]}),
            "contradicting_desks": sorted({x.split(":")[0] for x in lists["contradicting"]}),
            "supporting_evidence": lists["supporting"], "contradicting_evidence": lists["contradicting"],
            "structural_validation": {"range": s["range"], "breakout_level": s["level"], "origin": s["origin"],
                                      "extreme": s["extreme"], "pending_attempt": s["attempt"]},
            "timeframes": {"15m": ctx15, "5m": ph, "1m": ev.get("immediate_relation")},
            "smc": {k: self.smc.get(k) for k in ("trend", "last_bos", "last_choch", "last_mss", "fvg",
                                                 "order_blocks", "price_in")},
            "data_timestamp": data_ts, "data_age_seconds": age,
            "last_transition_timestamp": s["last_transition"],
            "history": self.history[-30:],
        }  # fmt: skip


def eligibility(lc: Mapping[str, Any] | None, side: str) -> tuple[str | None, bool]:
    """(refusal code or None, stricter) for a NEW entry on ``side`` (CE / PE). Context and eligibility only — the
    lifecycle never generates an order. ``stricter`` = two independent desks are required instead of one."""
    if not lc:
        return "LIFECYCLE_UNAVAILABLE", False
    ph = str(lc.get("current_lifecycle_phase") or "UNDETERMINED")
    want = "BULLISH" if side == "CE" else "BEARISH"
    if ph in ("UNDETERMINED",):
        return "LIFECYCLE_UNDETERMINED", False
    if ph in ("SIDEWAYS", "RETURN_TO_CONSOLIDATION"):
        return "LIFECYCLE_SIDEWAYS", False
    if ph in ("FAILED_BREAKOUT", "FAILED_BREAKDOWN"):
        return "LIFECYCLE_FAILED_BREAKOUT", False
    if ph.endswith("_TRANSITION"):
        return "LIFECYCLE_TRANSITION_UNCONFIRMED", False
    if ph.endswith("REVERSAL_DEVELOPING"):
        return "LIFECYCLE_REVERSAL_DEVELOPING", False
    if ph.endswith("EXHAUSTION"):
        return "LIFECYCLE_EXHAUSTED_LATE_ENTRY", False
    d = ph.split("_", 1)[0]
    if d != want:
        return "LIFECYCLE_AGAINST_DIRECTION", False
    stricter = ph.endswith("WEAKENING") or lc.get("trend_maturity") == "MATURE" or \
        (lc.get("timeframes") or {}).get("15m") == "AGAINST"  # fmt: skip
    return None, stricter
