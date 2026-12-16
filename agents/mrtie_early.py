"""MRTIE early trend-transition intelligence, v3 (owner 2026-12-16 08:34 spec; 08:57 day scale; 09:09 audit) — part
of MRTIE, owned and updated by ``agents.mrtie.MRTIE``; not a separate trend engine. It replaces nothing: MRTIE's
confirmed direction, the MODERATE strength requirement, the 30-second freshness rule, the lifecycle and every desk /
risk / execution control are unchanged.

Three layers (only C may ever authorise a trade, through the existing gate in agents/decision.py):

  A  EARLY       POTENTIAL_BULLISH_TRANSITION / POTENTIAL_BEARISH_TRANSITION / POTENTIAL_CONSOLIDATION /
                 NO_SIGNIFICANT_CHANGE
  B  DEVELOPING  BULLISH_DEVELOPING / BEARISH_DEVELOPING / TRANSITION_UNCONFIRMED / TRANSITION_REJECTED
  C  CONFIRMED   MRTIE's existing day direction + strength (copied here for display; never changed here)

Two paths (audit A1):
* CLOSED-BAR path — once per closed 1-minute bar (idempotent, keyed by bar time): local volatility, CUSUM, the window
  statistics, the recent swing levels, the confidence; the only path that can REJECT or call UNCONFIRMED.
* LIVE path — every MRTIE cycle (~2 s) with the live futures price and the latest order flow: may ADVANCE the state
  (no change → potential → developing) between closes; such changes carry ``live: true``. No LLM anywhere.

Measures (all causal; σ₁ and ATR_d come from the previous sessions):
* local volatility σ_loc = EWMA(|Δc_t − Δc_{t−1}|)·√(π/2)/√2 (α 2/16; second differences, so a steady drift is NOT
  counted as volatility), floored at 0.3·σ₁ — the scale adapts to today's market (audit A2/A3: the previous
  session's σ₁ and the daily ATR are the wrong units for a 5–30-minute move).
* window statistic z_n = (P − P₋ₙ) / (σ_loc·√n), n = 5, 15, 30 (short / medium / long).
* CUSUM on u_t = Δc_t / σ_loc: S⁺ = max(0, S⁺ + u − k), S⁻ = max(0, S⁻ − u − k); part = min(1, S / h).
* efficiency ER₁₅ = |c − c₋₁₅| / Σ|Δc| (a quality multiplier, not a vote); acceleration = z₅ now − z₅ a bar ago
  (reported only).
* ONE price family (audit A6 — the price measures read the same closes, so they are one vote):
  price_up = max(clip(max_n z_n / z_full, 0, 1), CUSUM⁺ part) × (0.5 + 0.5·ER₁₅ if the 15-minute move is up else 0.5),
  mirrored for down.
* ONE flow family: mean of OFI (Cont, Kukanov & Stoikov 2014; MRTIE's tanh(OFI / session median |OFI|)) and
  VDI = Σ(Vbuy − Vsell) / (Σ(Vbuy + Vsell) + ε) over the last 5 bars / 0.15 (exchange delta). Missing → left out.
* B = (w_p·price_up + w_f·flow_up) / (w_p + w_f), R likewise, T = (B − R) / (B + R + 0.10).
* confidence c ∈ [−1, 1] = EWMA of T over closed bars (λ = 0.35); the live path reads c with the live T (not
  committed). Evidence accumulates; a brief reversal lowers c instead of restarting (audit A4).

States (separate thresholds per layer, audit A2):
* POTENTIAL (side s): T·s ≥ t_early AND (max(z₁₅, z₃₀)·s ≥ z_early OR (S_s ≥ h AND max(z₁₅, z₃₀)·s ≥ z_early / 2))
  AND the window move ≥ floor_early·ATR_d
  (a small day-scale floor: 5-minute noise is not a transition, owner 08:57) AND flow not against (flow·s > −0.25).
* DEVELOPING: max(z₁₅, z₃₀)·s ≥ z_dev AND c·s ≥ c_dev AND the move from the origin (the 30-bar extreme it started
  from) ≥ floor_dev·ATR_d — as soon as the evidence is there, no fixed wait (audit A4). AGAINST a held day direction
  it additionally needs a structural invalidation (a close beyond the recent swing: lowest low / highest high of bars
  t−30 … t−3) OR order flow agreeing ≥ 0.25 (audit A5: transition-specific, no blanket multiplier). A wick beyond the
  swing that closes back inside is a LIQUIDITY SWEEP: reported, stays a warning.
* REJECTED (closed bar): the close falls back through the flag price by z_reject·σ_loc·√5, or c·s ≤ −c_rej.
* UNCONFIRMED (closed bar): a potential whose confidence faded (c·s < c_keep) without developing.
* CONSOLIDATION: every |z_n| < z_cons AND both CUSUMs < h / 2 AND ER₁₅ < 0.35.

``early_trace`` runs the same class over a session's closes for the history lab (tools/early_transition_lab.py);
history has only closed 1-minute bars, so the live path's extra 0–60 s is measured on the recordings.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = ["DEFAULTS", "EARLY_STATES", "LEARNED", "WINDOWS", "EarlyTransition", "early_path", "early_states",
           "early_trace", "load_early", "path_of"]  # fmt: skip

EPS_T = 0.10  # ε in T = (B − R) / (B + R + ε): damps T when both scores are noise-small
EARLY_STATES = ("POTENTIAL_BULLISH_TRANSITION", "POTENTIAL_BEARISH_TRANSITION", "POTENTIAL_CONSOLIDATION",
                "NO_SIGNIFICANT_CHANGE")  # fmt: skip
DEV_STATES = ("BULLISH_DEVELOPING", "BEARISH_DEVELOPING", "TRANSITION_UNCONFIRMED", "TRANSITION_REJECTED")
WINDOWS = (5, 15, 30)
SWING_BACK, SWING_SKIP = 30, 3  # the recent swing: bars t−30 … t−3
VOL_ALPHA = 2.0 / 16.0
CONF_LAMBDA = 0.35
# research defaults; tools/early_transition_lab.py chooses them on 2019–2022 and tests on 2023–24 / 2025–26
DEFAULTS: dict[str, float] = {
    "k": 0.25, "h": 4.0,  # CUSUM drift and alarm threshold, σ_loc units
    "z_full": 3.0,  # window z at which the price part is full
    "z_early": 1.5, "t_early": 0.30, "floor_early": 0.06,  # EARLY: z (15 / 30 min), T, window move in ATR_d
    "z_dev": 2.5, "c_dev": 0.40, "floor_dev": 0.05,  # DEVELOPING: z (15 / 30 min), confidence, move from origin
    "z_reject": 1.5, "c_rej": 0.20, "c_keep": 0.10,  # REJECTED / UNCONFIRMED
    "z_cons": 0.8,  # CONSOLIDATION
    "flow_agree": 0.25,  # order flow agreeing (counter-day developing) / against (blocks a potential)
    "w_price": 0.5, "w_flow": 0.5,
}  # fmt: skip
LEARNED = "early_transition.json"


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def load_early(sd: Path | None) -> dict[str, Any]:
    """The lab's chosen parameters (state/learned/early_transition.json), else the research defaults."""
    p = dict(DEFAULTS)
    meta: dict[str, Any] = {"source": "research defaults (not yet calibrated)", "passes": None}
    if sd is not None:
        try:
            doc = json.loads((Path(sd) / "learned" / LEARNED).read_text())
            p.update({k: float(v) for k, v in (doc.get("params") or {}).items() if k in DEFAULTS})
            meta = {"source": f"calibrated {doc.get('fitted')}", "passes": doc.get("passes")}
        except (OSError, ValueError, TypeError):
            pass
    return {"params": p, **meta}


def _side(u: int) -> str:
    return "BULLISH" if u > 0 else "BEARISH"


class EarlyTransition:
    """One instrument, one session. ``update`` on every MRTIE cycle."""

    def __init__(self, cfg: Mapping[str, Any] | None = None) -> None:
        cfg = cfg or {}
        self.p: dict[str, float] = {**DEFAULTS, **dict(cfg.get("params") or {})}
        self.meta = {k: cfg.get(k) for k in ("source", "passes")}
        self.reset(None)

    def reset(self, day: dt.date | None) -> None:
        self.day = day
        self.last_t: str | None = None
        self.closes: list[float] = []
        self.lows: list[float] = []
        self.highs: list[float] = []
        self.sp = self.sn = 0.0
        self.absd: float | None = None  # EWMA |second difference|
        self.d_prev: float | None = None
        self.sig1: float | None = None
        self.atr_d: float | None = None
        self.conf = 0.0
        self.z5_prev: float | None = None
        self.state = "NO_SIGNIFICANT_CHANGE"
        self.u = 0  # side of the current potential / developing transition
        self.trigger: float | None = None  # price at the flag
        self.rej_u = 0
        self.day_u = 0  # MRTIE's confirmed day direction (layer C)
        self.seq = 0
        self.events: list[dict[str, Any]] = []
        self.new_events: list[dict[str, Any]] = []
        self.parts: dict[str, Any] = {}

    # -- measurements ------------------------------------------------------------------------------------------------
    def _sigma(self) -> float | None:
        loc = self.absd * math.sqrt(math.pi / 2) / math.sqrt(2) if self.absd is not None else None
        floor = 0.3 * self.sig1 if self.sig1 else None
        if loc is None:
            return self.sig1
        return max(loc, floor) if floor else loc

    def _measure(self, price: float, flow: Mapping[str, Any] | None) -> dict[str, Any]:
        p = self.p
        sg = self._sigma()
        cl = [*self.closes[-(max(WINDOWS) + 1) :], price]
        z: dict[int, float | None] = {}
        mv: dict[int, float | None] = {}
        for n in WINDOWS:
            if len(cl) > n and sg:
                d = cl[-1] - cl[-n - 1]
                mv[n], z[n] = d, d / (sg * math.sqrt(n))
            else:
                z[n] = mv[n] = None
        er = None
        if len(cl) > 15:
            seg = cl[-16:]
            path = sum(abs(seg[i] - seg[i - 1]) for i in range(1, len(seg)))
            er = abs(seg[-1] - seg[0]) / path if path > 0 else 0.0
        zs = [v for v in z.values() if v is not None]
        zmax, zmin = (max(zs), min(zs)) if zs else (0.0, 0.0)
        net15 = mv.get(15) or 0.0
        q_up = 0.5 + 0.5 * (er or 0.0) if net15 > 0 else 0.5
        q_dn = 0.5 + 0.5 * (er or 0.0) if net15 < 0 else 0.5
        h = p["h"]
        price_up = max(_clip(zmax / p["z_full"], 0, 1), min(1.0, self.sp / h)) * q_up
        price_dn = max(_clip(-zmin / p["z_full"], 0, 1), min(1.0, self.sn / h)) * q_dn
        fl = flow or {}
        ofi, vdi = _f(fl.get("ofi")), _f(fl.get("vdi"))
        fparts = [x for x in (ofi, None if vdi is None else _clip(vdi / 0.15)) if x is not None]
        fv = sum(fparts) / len(fparts) if fparts else None
        wp = p["w_price"]
        wf = p["w_flow"] if fv is not None else 0.0
        b = (wp * price_up + wf * max(0.0, fv or 0.0)) / (wp + wf)
        r = (wp * price_dn + wf * max(0.0, -(fv or 0.0))) / (wp + wf)
        t = (b - r) / (b + r + EPS_T)
        accel = None if z[5] is None or self.z5_prev is None else z[5] - self.z5_prev
        # recent swing (closed bars t−30 … t−3) for structural invalidation / liquidity sweeps
        lo_sw = min(self.lows[-SWING_BACK:-SWING_SKIP]) if len(self.lows) > SWING_SKIP + 5 else None
        hi_sw = max(self.highs[-SWING_BACK:-SWING_SKIP]) if len(self.highs) > SWING_SKIP + 5 else None
        win = cl[-(max(WINDOWS) + 1) :]

        def rd(x: float | None, n: int = 3) -> float | None:
            return None if x is None else round(x, n)

        return {"z5": rd(z[5]), "z15": rd(z[15]), "z30": rd(z[30]), "move5": rd(mv[5], 2), "move15": rd(mv[15], 2),
                "move30": rd(mv[30], 2), "cusum_up": round(self.sp, 3), "cusum_down": round(self.sn, 3),
                "er15": rd(er), "acceleration": rd(accel), "sigma_local": rd(sg, 2), "atr_d": rd(self.atr_d, 1),
                "price_up": round(price_up, 3), "price_down": round(price_dn, 3), "ofi": ofi, "vdi": vdi,
                "flow": rd(fv), "bullish_score": round(b, 3), "bearish_score": round(r, 3),
                "transition_score": round(t, 3), "swing_low": lo_sw, "swing_high": hi_sw,
                "origin_up": min(win), "origin_down": max(win),
                "families": ["PRICE"] + (["FLOW"] if fv is not None else [])}  # fmt: skip

    # -- state machine -----------------------------------------------------------------------------------------------
    def _classify(self, m: Mapping[str, Any], price: float, conf: float, bar: Mapping[str, Any] | None,
                  closed: bool) -> tuple[str, int, dict[str, Any]]:  # fmt: skip
        """(new state, side, notes). ``closed`` False = the live path: it may only advance the state."""
        p = self.p
        t = m["transition_score"]
        zs = {n: m[f"z{n}"] for n in WINDOWS}
        sg = m["sigma_local"] or 0.0
        atr = self.atr_d or 0.0
        fv = m["flow"]
        notes: dict[str, Any] = {}

        def zside(s: int, ns: Sequence[int]) -> float:
            vals = [zs[n] * s for n in ns if zs[n] is not None]
            return max(vals) if vals else 0.0

        def potential(s: int) -> bool:
            moves = [m[f"move{n}"] for n in WINDOWS if m[f"move{n}"] is not None]
            big = max((x * s for x in moves), default=0.0) >= p["floor_early"] * atr
            cus = (self.sp if s > 0 else self.sn) >= p["h"]
            zm = zside(s, (15, 30))
            return (t * s >= p["t_early"] and (zm >= p["z_early"] or (cus and zm >= p["z_early"] / 2)) and big
                    and (fv is None or fv * s > -p["flow_agree"]))  # fmt: skip

        def developing(s: int) -> bool:
            origin = m["origin_up"] if s > 0 else m["origin_down"]
            if zside(s, (15, 30)) < p["z_dev"] or conf * s < p["c_dev"] or (price - origin) * s < p["floor_dev"] * atr:
                return False
            if self.day_u and s == -self.day_u:  # against the held day direction: transition-specific evidence
                swing = m["swing_low"] if s < 0 else m["swing_high"]
                broke = swing is not None and (price - swing) * s > 0
                notes["structure_broken"] = broke
                if bar is not None and swing is not None and not broke:
                    wick = float(bar["l"]) if s < 0 else float(bar["h"])
                    notes["liquidity_sweep"] = (wick - swing) * s > 0
                flow_ok = fv is not None and fv * s >= p["flow_agree"]
                return broke or flow_ok
            return True

        state, u = self.state, self.u
        if u and state.endswith(("_TRANSITION", "_DEVELOPING")):
            if closed:
                back = self.trigger is not None and (price - self.trigger) * u <= -p["z_reject"] * sg * math.sqrt(5)
                if back or conf * u <= -p["c_rej"]:
                    return "TRANSITION_REJECTED", u, notes
            if state.endswith("_TRANSITION") and developing(u):
                return f"{_side(u)}_DEVELOPING", u, notes
            if potential(-u):  # an opposite transition while this one is live: an early reversal warning
                return f"POTENTIAL_{_side(-u)}_TRANSITION", -u, notes
            if closed and state.endswith("_TRANSITION") and conf * u < p["c_keep"] and not potential(u):
                return "TRANSITION_UNCONFIRMED", u, notes
            return state, u, notes
        for s in (1, -1):
            if potential(s):
                return (f"{_side(s)}_DEVELOPING" if developing(s) else f"POTENTIAL_{_side(s)}_TRANSITION"), s, notes
        if not closed:
            return state, 0, notes  # the live path never calls consolidation / no change: closes do
        cons = all(v is not None and abs(v) < p["z_cons"] for v in zs.values()) and max(self.sp, self.sn) < p["h"] / 2 \
            and (m["er15"] is not None and m["er15"] < 0.35)  # fmt: skip
        return ("POTENTIAL_CONSOLIDATION" if cons else "NO_SIGNIFICANT_CHANGE"), 0, notes

    def _relation(self, u: int) -> str:
        if not self.day_u or not u:
            return "NO_DAY_TREND"
        return "WITH_DAY_TREND" if u == self.day_u else "AGAINST_DAY_TREND"

    def _transition(  # noqa: PLR0917
        self,
        new: str,
        u: int,
        m: Mapping[str, Any],
        price: float,
        ts: str,
        now: dt.datetime,
        live: bool,
        notes: Mapping[str, Any],
    ) -> None:
        if new == self.state and (u == self.u or not new.startswith(("POTENTIAL_B", "BULLISH", "BEARISH"))):
            return
        rel = self._relation(u)
        if new in ("TRANSITION_REJECTED", "TRANSITION_UNCONFIRMED"):
            self.rej_u = u
            if new == "TRANSITION_REJECTED":  # the rejected side's evidence is spent
                self.sp, self.sn = (0.0, self.sn) if u > 0 else (self.sp, 0.0)
            self.u, self.trigger = 0, None
        elif new.startswith("POTENTIAL_") and u:
            self.u, self.trigger = u, price
        elif new.endswith("_DEVELOPING"):
            if self.u != u or self.trigger is None:
                self.trigger = price
            self.u = u
        else:
            self.u, self.trigger = 0, None
        self.seq += 1
        ev = {"event_id": f"ET-{self.day}-{self.seq}", "event_key": f"{self.day}:{ts}:{new}:{'L' if live else 'C'}",
              "kind": "EARLY_TRANSITION", "prev": self.state, "state": new, "live": live, "bar_ts": ts,
              "processed_ts": now.isoformat(timespec="seconds"), "price": price,
              "transition_score": m["transition_score"], "confidence": round(self.conf, 3),
              "relation_to_day": rel, **dict(notes)}  # fmt: skip
        self.events = [*self.events, ev][-60:]
        self.new_events.append(ev)
        self.state = new

    def _step(self, bar: Mapping[str, Any], ctx: Mapping[str, Any] | None, flow: Mapping[str, Any] | None,
              now: dt.datetime) -> None:  # fmt: skip
        """The closed-bar path."""
        c = float(bar["c"])
        if self.sig1 is None:
            self.sig1 = _f((ctx or {}).get("sigma_1m"))
            self.atr_d = _f((ctx or {}).get("atr_d"))
        if self.closes:
            d = c - self.closes[-1]
            if self.d_prev is not None:
                a2 = abs(d - self.d_prev)
                self.absd = a2 if self.absd is None else self.absd + VOL_ALPHA * (a2 - self.absd)
            self.d_prev = d
            sg = self._sigma()
            if sg:
                x = d / sg
                self.sp = max(0.0, self.sp + x - self.p["k"])
                self.sn = max(0.0, self.sn - x - self.p["k"])
        if self.atr_d is None and self.sig1:
            self.atr_d = 20.0 * self.sig1  # no ATR_d in the context: a rough day scale (reported as atr_d)
        m = self._measure(c, flow)
        self.conf = (1 - CONF_LAMBDA) * self.conf + CONF_LAMBDA * m["transition_score"]
        if self.state in ("TRANSITION_REJECTED", "TRANSITION_UNCONFIRMED"):
            self.state = "NO_SIGNIFICANT_CHANGE"
        new, u, notes = self._classify(m, c, self.conf, bar, closed=True)
        self._transition(new, u, m, c, str(bar.get("t")), now, False, notes)
        self.closes.append(c)
        self.lows.append(float(bar["l"]))
        self.highs.append(float(bar["h"]))
        keep = max(SWING_BACK, *WINDOWS) + 2
        del self.closes[:-keep]
        del self.lows[:-keep]
        del self.highs[:-keep]
        self.z5_prev = m["z5"]
        self.parts = {**m, "confidence": round(self.conf, 3)}

    def update(  # noqa: PLR0917
        self,
        now: dt.datetime,
        bars: Sequence[Mapping[str, Any]],
        ctx: Mapping[str, Any] | None = None,
        flow: Mapping[str, Any] | None = None,
        confirmed: Mapping[str, Any] | None = None,
        live_price: float | None = None,
    ) -> dict[str, Any]:
        """bars: today's 1-minute bars (dicts t, o, h, l, c, v, optional delta, forming), oldest first; live_price:
        the latest futures LTP (else the forming bar's close)."""
        if self.day != now.date():
            self.reset(now.date())
        self.new_events = []
        cd = str((confirmed or {}).get("direction") or "")
        self.day_u = 1 if cd == "BULLISH" else -1 if cd == "BEARISH" else 0
        closed = [b for b in bars if not b.get("forming")]
        last_t = self.last_t
        todo = [b for b in closed if last_t is None or str(b.get("t")) > last_t]
        for i, b in enumerate(todo):
            # the order-flow snapshot belongs to the latest bar only (a catch-up after a restart replays price alone)
            self._step(b, ctx, flow if i == len(todo) - 1 else None, now)
            last_t = str(b.get("t"))
        self.last_t = last_t
        # the LIVE path: the live price and order flow between closes; it may only advance the state
        forming = next((b for b in reversed(bars) if b.get("forming")), None)
        lp = live_price if live_price is not None else _f((forming or {}).get("c"))
        live: dict[str, Any] | None = None
        if lp is not None and self.closes:
            m = self._measure(lp, flow)
            conf_live = (1 - CONF_LAMBDA) * self.conf + CONF_LAMBDA * m["transition_score"]
            new, u, notes = self._classify(m, lp, conf_live, None, closed=False)
            advanced = (new, u) != (self.state, self.u) and (
                new.startswith("POTENTIAL_B") or new.endswith("_DEVELOPING")
            )
            if advanced:
                self._transition(new, u, m, lp, str((forming or {}).get("t") or now.isoformat()), now, True, notes)
            live = {"price": lp, "transition_score": m["transition_score"], "confidence": round(conf_live, 3),
                    "z5": m["z5"], "z15": m["z15"], "flow": m["flow"], "advanced": advanced}  # fmt: skip
        layer = "DEVELOPING" if self.state in DEV_STATES else "EARLY"
        failed = "FAILED_BREAKOUT" if self.rej_u >= 0 else "FAILED_BREAKDOWN"
        hint = {"POTENTIAL_CONSOLIDATION": "SIDEWAYS", "NO_SIGNIFICANT_CHANGE": None,
                "POTENTIAL_BULLISH_TRANSITION": "BULLISH_TRANSITION", "TRANSITION_UNCONFIRMED": "SIDEWAYS",
                "POTENTIAL_BEARISH_TRANSITION": "BEARISH_TRANSITION", "TRANSITION_REJECTED": failed}.get(
                    self.state, self.state)  # fmt: skip
        conf_c = dict(confirmed or {})
        return {
            "state": self.state, "layer": layer, "direction": {1: "BULLISH", -1: "BEARISH"}.get(self.u, "NEUTRAL"),
            "trigger_price": self.trigger, "confidence": round(self.conf, 3), "measures": self.parts,
            "live": live, "lifecycle_hint": hint, "last_bar": self.last_t,
            "relation_to_day": self._relation(self.u),
            "confirmed": {k: conf_c.get(k) for k in ("direction", "strength", "confirmed")},
            "authorises_trades": False, "params_source": self.meta.get("source"),
            "passed_history_test": self.meta.get("passes"), "events": self.events[-12:],
        }  # fmt: skip


def early_trace(bars: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any] | None,
                params: Mapping[str, float] | None = None,
                day: Sequence[int] | None = None) -> list[tuple[str, int, dict[str, Any]]]:  # fmt: skip
    """(state, side, measures) after each bar closed — the closed-bar path stepped bar by bar (no look-ahead); ``day``
    = the confirmed day direction per minute (the value known before each close is used)."""
    et = EarlyTransition({"params": dict(params or {})})
    t0 = bars[0]["t"] if bars else None
    now = t0 if isinstance(t0, dt.datetime) else dt.datetime(2000, 1, 1)
    et.reset(now.date())
    out = []
    for i, b in enumerate(bars):
        et.day_u = day[i - 1] if day is not None and i else 0
        et._step(b, ctx, None, now)
        out.append((et.state, et.u, et.parts))
    return out


def early_states(bars: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any] | None,
                 params: Mapping[str, float] | None = None,
                 day: Sequence[int] | None = None) -> list[tuple[str, int]]:  # fmt: skip
    return [(s, u) for s, u, _ in early_trace(bars, ctx, params, day)]


def path_of(states: Sequence[tuple[str, int]], layer: str = "EARLY") -> list[int]:
    """+1 / 0 / −1 per minute: EARLY counts a potential or developing transition; DEVELOPING only the developing."""
    return [u if u and (s.endswith("_DEVELOPING") or (layer == "EARLY" and s.startswith("POTENTIAL_"))) else 0
            for s, u in states]  # fmt: skip


def early_path(bars: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any] | None,
               params: Mapping[str, float] | None = None, layer: str = "EARLY") -> list[int]:  # fmt: skip
    return path_of(early_states(bars, ctx, params), layer)
