"""MRTIE early trend-transition intelligence (owner 2026-12-16 08:34: "ELIMINATE LATE INTRADAY TREND DETECTION AND
IMPLEMENT EARLY REAL-TIME TREND TRANSITION INTELLIGENCE") — part of MRTIE, owned and updated by ``agents.mrtie.MRTIE``;
not a separate trend engine. It replaces nothing: MRTIE's confirmed direction, the MODERATE strength requirement, the
30-second freshness rule, the lifecycle and every desk / risk / execution control are unchanged.

Three layers (only C may ever authorise a trade, through the existing gate in agents/decision.py):

  A  EARLY       POTENTIAL_BULLISH_TRANSITION / POTENTIAL_BEARISH_TRANSITION / POTENTIAL_CONSOLIDATION /
                 NO_SIGNIFICANT_CHANGE — no MODERATE requirement, no 5-/15-minute candle wait.
  B  DEVELOPING  BULLISH_DEVELOPING / BEARISH_DEVELOPING / TRANSITION_UNCONFIRMED / TRANSITION_REJECTED.
  C  CONFIRMED   MRTIE's existing day direction + strength (copied here for display; never changed here).

Methods (all causal; σ and ATR seeds come from the PREVIOUS sessions, never from later bars of today):
* CUSUM (Page 1954) on normalised 1-minute log returns z_t = ln(c_t / c_{t−1}) / σ₁ (σ₁ = ctx ``sigma_1m``, points,
  divided by the price; else a causal EWMA of |r|):  S⁺ = max(0, S⁺ + z − k),  S⁻ = max(0, S⁻ − z − k);
  alarm at S ≥ h. Part value = min(1, S / h).
* Kaufman efficiency ER_n = |c_t − c_{t−n}| / Σ|Δc| over the last n closes, signed by the net move.
* Displacement D = (P − P_{t−n}) / ATR_d (the previous sessions' daily ATR: the DAY scale, so a 5-minute wiggle is
  not a transition; owner 2026-12-16 08:57), n = 30 one-minute bars; acceleration A = D_t − D_{t−1}; part value =
  clip(D / disp_full, 0, 1) per side. ATR₁ (EWMA of the 1-minute true range, α = 2 / 15) is reported only.
* Scale (owner 2026-12-16 08:57: "we need a broader trend update for the day and not micro trend updates"): the layer
  UPDATES every closed minute but MEASURES 20–45-minute moves of ≥ 0.12·ATR_d — the size the history test counts as a
  trend leg. A move against MRTIE's confirmed day direction is a pullback unless it brings ``against_mult`` × the
  evidence (relation_to_day WITH_DAY_TREND / AGAINST_DAY_TREND / NO_DAY_TREND).
* Order flow (live only — no history before 2026-12-02): OFI (Cont, Kukanov & Stoikov 2014) as MRTIE's immediate
  ``ofi`` part (tanh(OFI / session median |OFI|)), and VDI = Σ(Vbuy − Vsell) / (Σ(Vbuy + Vsell) + ε) over the last
  5 one-minute bars from the exchange delta (Vbuy − Vsell = bar delta, Vbuy + Vsell = bar volume), scaled / 0.15.
  A missing field is left out (weights renormalised), never read as 0.
* Bullish score B = Σ wᵢ·upᵢ / Σ wᵢ, bearish R = Σ wᵢ·downᵢ / Σ wᵢ, T = (B − R) / (B + R + ε), ε = 0.10.
* Explicit consolidation: ER < er_cons AND |D| < disp_cons AND max(S⁺, S⁻) < h / 2.

Updates are event-driven: each newly CLOSED 1-minute bar is processed exactly once (keyed by its time, so a repeated
call is idempotent); between closes a PROVISIONAL read uses the forming bar's last price (reported as provisional,
never committed). Every state change is an event with an id, the bar time (data ts) and the processing ts. No LLM.

``early_path`` runs the same class over a session's bars for the history lab (tools/early_transition_lab.py), so
the live and the tested code are one.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULTS",
    "EARLY_STATES",
    "LEARNED",
    "EarlyTransition",
    "early_path",
    "early_states",
    "load_early",
    "path_of",
]

EPS = 1e-9
EPS_T = 0.10  # ε in T = (B − R) / (B + R + ε): damps T when both scores are noise-small (T = ±1 from 0.01 vs 0)
EARLY_STATES = ("POTENTIAL_BULLISH_TRANSITION", "POTENTIAL_BEARISH_TRANSITION", "POTENTIAL_CONSOLIDATION",
                "NO_SIGNIFICANT_CHANGE")  # fmt: skip
DEV_STATES = ("BULLISH_DEVELOPING", "BEARISH_DEVELOPING", "TRANSITION_UNCONFIRMED", "TRANSITION_REJECTED")
# research defaults; tools/early_transition_lab.py chooses them on 2019–2022 and tests on 2023–24 / 2025–26
DEFAULTS: dict[str, float] = {
    "k": 0.5, "h": 8.0,  # CUSUM drift and alarm threshold, σ units (a sustained drift, not a few strong minutes)
    "n_er": 30, "n_disp": 30,  # 1-minute bars: the day-trend scale (truth legs are 20–45 minutes)
    "disp_full": 0.25,  # daily-ATR multiples at which the displacement part is full
    "t_enter": 0.35, "b_min": 0.40,  # potential transition: T and the side's own score
    "er_min": 0.45, "disp_min": 0.12,  # the price alternative to a CUSUM alarm: ER, displacement in ATR_d (= truth's)
    "t_keep": 0.20,  # developing keeps T ≥ this; the other side at T ≤ −t_keep rejects
    "dev_bars": 2,  # closed bars a potential must hold beyond its trigger to become developing
    "max_pot": 10,  # a potential not developing after this many bars is UNCONFIRMED
    "reject_atr": 0.06,  # a close this many ATR_d back through the trigger rejects
    "er_cons": 0.25, "disp_cons": 0.06,  # consolidation (displacement in ATR_d)
    "against_mult": 2.0,  # a move against a held day direction needs this × the CUSUM / displacement evidence
    "w_cusum": 0.30, "w_er": 0.20, "w_disp": 0.30, "w_accel": 0.0, "w_ofi": 0.10, "w_vdi": 0.10,
}  # fmt: skip
ATR_ALPHA = 2.0 / 15.0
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


class EarlyTransition:
    """One instrument, one session. ``update`` on every MRTIE cycle; closed bars are stepped once each."""

    def __init__(self, cfg: Mapping[str, Any] | None = None) -> None:
        cfg = cfg or {}
        self.p: dict[str, float] = {**DEFAULTS, **dict(cfg.get("params") or {})}
        self.meta = {k: cfg.get(k) for k in ("source", "passes")}
        self.reset(None)

    def reset(self, day: dt.date | None) -> None:
        self.day = day
        self.last_t: str | None = None
        self.closes: list[float] = []
        self.disp_prev: float | None = None
        self.sp = self.sn = 0.0
        self.atr: float | None = None
        self.unit: float | None = None  # the day scale: ATR_d from the previous sessions
        self.day_u = 0  # MRTIE's confirmed day direction (layer C), for the with / against relation
        self.absr: float | None = None
        self.prev_c: float | None = None
        self.state = "NO_SIGNIFICANT_CHANGE"
        self.u = 0  # direction of the current potential / developing transition
        self.trigger: float | None = None
        self.since: int = 0  # closed bars since the potential started
        self.rej_u = 0  # direction of the last rejected / unconfirmed transition
        self.seq = 0
        self.events: list[dict[str, Any]] = []
        self.new_events: list[dict[str, Any]] = []
        self.parts: dict[str, Any] = {}

    # -- measurements ------------------------------------------------------------------------------------------------
    def _sigma(self, ctx: Mapping[str, Any] | None, price: float) -> float | None:
        sg = _f((ctx or {}).get("sigma_1m"))
        if sg and price > 0:
            return sg / price
        return self.absr * math.sqrt(math.pi / 2) if self.absr else None  # E|r| = σ·√(2/π)

    def _measure(self, price: float, flow: Mapping[str, Any] | None) -> dict[str, Any]:
        p = self.p
        cl = [*self.closes[-(max(int(p["n_er"]), int(p["n_disp"])) + 1) :], price]
        n_er, n_d = int(p["n_er"]), int(p["n_disp"])
        er = net = None
        if len(cl) > n_er:
            seg = cl[-n_er - 1 :]
            net = seg[-1] - seg[0]
            path = sum(abs(seg[i] - seg[i - 1]) for i in range(1, len(seg)))
            er = abs(net) / path if path > 0 else 0.0
        disp = None
        if self.unit and len(cl) > n_d:
            disp = (cl[-1] - cl[-n_d - 1]) / self.unit
        accel = None if disp is None or self.disp_prev is None else disp - self.disp_prev
        h = p["h"]
        up: dict[str, float] = {"cusum": min(1.0, self.sp / h)}
        dn: dict[str, float] = {"cusum": min(1.0, self.sn / h)}
        if er is not None and net is not None:
            up["er"], dn["er"] = (er, 0.0) if net > 0 else (0.0, er) if net < 0 else (0.0, 0.0)
        if disp is not None:
            up["disp"], dn["disp"] = _clip(disp / p["disp_full"], 0, 1), _clip(-disp / p["disp_full"], 0, 1)
        if accel is not None:
            up["accel"], dn["accel"] = _clip(accel / 0.02, 0, 1), _clip(-accel / 0.02, 0, 1)
        fl = flow or {}
        ofi, vdi = _f(fl.get("ofi")), _f(fl.get("vdi"))
        if ofi is not None:
            up["ofi"], dn["ofi"] = max(0.0, ofi), max(0.0, -ofi)
        if vdi is not None:
            v = _clip(vdi / 0.15)
            up["vdi"], dn["vdi"] = max(0.0, v), max(0.0, -v)
        ws = {k: p[f"w_{k}"] for k in up if p.get(f"w_{k}", 0) > 0}
        sw = sum(ws.values())
        b = sum(ws[k] * up[k] for k in ws) / sw if sw else 0.0
        r = sum(ws[k] * dn[k] for k in ws) / sw if sw else 0.0
        t = (b - r) / (b + r + EPS_T)

        def rd(x: float | None, n: int = 3) -> float | None:
            return None if x is None else round(x, n)

        return {"cusum_up": round(self.sp, 3), "cusum_down": round(self.sn, 3), "er": rd(er), "net": rd(net, 2),
                "displacement_atr": rd(disp), "acceleration": rd(accel), "ofi": ofi, "vdi": vdi,
                "bullish_score": round(b, 3), "bearish_score": round(r, 3), "transition_score": round(t, 3),
                "used": sorted(ws), "atr_1m": rd(self.atr, 2), "atr_d": rd(self.unit, 1)}  # fmt: skip

    # -- state machine -----------------------------------------------------------------------------------------------
    def _classify(self, m: Mapping[str, Any], price: float, commit: bool) -> str:
        p = self.p
        t, b, r = m["transition_score"], m["bullish_score"], m["bearish_score"]
        er, disp = m["er"], m["displacement_atr"]
        state, u, trig, since = self.state, self.u, self.trigger, self.since

        def potential(s: int) -> bool:
            side, cus = (b, self.sp) if s > 0 else (r, self.sn)
            mult = p["against_mult"] if self.day_u and s == -self.day_u else 1.0  # a pullback in a held day trend
            dmin = mult * p["disp_min"]
            price_alt = disp is not None and er is not None and disp * s >= dmin and er >= p["er_min"] and \
                (m["net"] or 0) * s > 0  # fmt: skip
            return t * s >= p["t_enter"] and side >= p["b_min"] and (cus >= mult * p["h"] or price_alt)

        cons = (er is not None and er < p["er_cons"] and disp is not None and abs(disp) < p["disp_cons"]
                and max(self.sp, self.sn) < p["h"] / 2)  # fmt: skip
        atr = self.unit or 0.0
        new: str
        if u and state.endswith(("_TRANSITION", "_DEVELOPING")):
            back = trig is not None and (price - trig) * u < -p["reject_atr"] * atr
            if back or t * u <= -p["t_keep"]:
                new = "TRANSITION_REJECTED"
            elif state.endswith("_DEVELOPING"):
                new = state
            elif since + 1 >= p["dev_bars"] and trig is not None and (price - trig) * u >= 0 and t * u >= p["t_keep"]:
                new = f"{'BULLISH' if u > 0 else 'BEARISH'}_DEVELOPING"
            elif since + 1 >= p["max_pot"]:
                new = "TRANSITION_UNCONFIRMED"
            else:
                new = state
            # an opposite potential while developing (an early reversal warning)
            if new.endswith("_DEVELOPING") and potential(-u):
                new, u, trig, since = f"POTENTIAL_{'BULLISH' if u < 0 else 'BEARISH'}_TRANSITION", -u, price, -1
        else:
            u, trig, since = 0, None, -1
            if potential(1):
                new, u, trig = "POTENTIAL_BULLISH_TRANSITION", 1, price
            elif potential(-1):
                new, u, trig = "POTENTIAL_BEARISH_TRANSITION", -1, price
            elif cons:
                new = "POTENTIAL_CONSOLIDATION"
            else:
                new = "NO_SIGNIFICANT_CHANGE"
        if commit:
            if new in ("TRANSITION_REJECTED", "TRANSITION_UNCONFIRMED"):
                self.rej_u = self.u
                if new == "TRANSITION_REJECTED":  # the rejected side's evidence is spent
                    self.sp, self.sn = (0.0, self.sn) if self.u > 0 else (self.sp, 0.0)
                self.u, self.trigger, self.since = 0, None, 0
            else:
                self.u, self.trigger, self.since = u, trig, since + 1 if u else 0
        return new

    def _step(self, bar: Mapping[str, Any], ctx: Mapping[str, Any] | None, flow: Mapping[str, Any] | None,
              now: dt.datetime) -> None:  # fmt: skip
        c, h, lo = float(bar["c"]), float(bar["h"]), float(bar["l"])
        if self.unit is None:
            ad = _f((ctx or {}).get("atr_d"))
            self.unit = ad if ad and ad > 0 else None
        pc = self.prev_c
        tr = h - lo if pc is None else max(h - lo, abs(h - pc), abs(lo - pc))
        if self.atr is None:
            sg = _f((ctx or {}).get("sigma_1m"))
            self.atr = max(tr, 1.5 * sg) if sg else tr  # seed: a 1-minute range ≈ 1.5 σ₁ (previous sessions)
        else:
            self.atr += ATR_ALPHA * (tr - self.atr)
        if self.unit is None:  # no ATR_d in the context: ≈ 18 one-minute ranges (rough; reported as atr_d)
            self.unit = 18.0 * self.atr
        if pc is not None and pc > 0 and c > 0:
            r = math.log(c / pc)
            self.absr = abs(r) if self.absr is None else self.absr + ATR_ALPHA * (abs(r) - self.absr)
            sg = self._sigma(ctx, c)
            if sg:
                z = r / sg
                self.sp = max(0.0, self.sp + z - self.p["k"])
                self.sn = max(0.0, self.sn - z - self.p["k"])
        m = self._measure(c, flow)
        new = self._classify(m, c, commit=True)
        self.closes.append(c)
        self.prev_c = c
        self.disp_prev = m["displacement_atr"]
        self.parts = m
        if new != self.state:
            self.seq += 1
            t = str(bar.get("t"))
            ev = {"event_id": f"ET-{self.day}-{self.seq}", "event_key": f"{self.day}:{t}:{new}",
                  "kind": "EARLY_TRANSITION", "prev": self.state, "state": new, "bar_ts": t,
                  "processed_ts": now.isoformat(timespec="seconds"), "price": c,
                  "transition_score": m["transition_score"], "parts": m}  # fmt: skip
            self.events.append(ev)
            self.events = self.events[-60:]
            self.new_events.append(ev)
            self.state = new

    def update(
        self,
        now: dt.datetime,
        bars: Sequence[Mapping[str, Any]],
        ctx: Mapping[str, Any] | None = None,
        flow: Mapping[str, Any] | None = None,
        confirmed: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """bars: today's 1-minute bars (dicts t, o, h, l, c, v, optional delta, forming), oldest first."""
        if self.day != now.date():
            self.reset(now.date())
        self.new_events = []
        cd = str((confirmed or {}).get("direction") or "")
        self.day_u = 1 if cd == "BULLISH" else -1 if cd == "BEARISH" else 0
        closed = [b for b in bars if not b.get("forming")]
        last_t = self.last_t
        todo = [b for b in closed if last_t is None or str(b.get("t")) > last_t]
        for i, b in enumerate(todo):
            if self.state in ("TRANSITION_REJECTED", "TRANSITION_UNCONFIRMED"):
                self.state = "NO_SIGNIFICANT_CHANGE"
            # the order-flow snapshot belongs to the latest bar only (a catch-up after a restart replays price alone)
            self._step(b, ctx, flow if i == len(todo) - 1 else None, now)
            last_t = str(b.get("t"))
        self.last_t = last_t
        forming = next((b for b in reversed(bars) if b.get("forming")), None)
        prov = None
        fp = _f((forming or {}).get("c"))
        if fp is not None and self.closes:
            saved = (self.u, self.trigger, self.since)
            m = self._measure(fp, flow)
            prov = {"state": self._classify(m, fp, commit=False), "price": fp, "transition_score":
                    m["transition_score"]}  # fmt: skip
            self.u, self.trigger, self.since = saved
        layer = "DEVELOPING" if self.state in DEV_STATES else "EARLY"
        conf = dict(confirmed or {})
        failed = "FAILED_BREAKOUT" if self.rej_u >= 0 else "FAILED_BREAKDOWN"
        hint = {"POTENTIAL_CONSOLIDATION": "SIDEWAYS", "NO_SIGNIFICANT_CHANGE": None,
                "POTENTIAL_BULLISH_TRANSITION": "BULLISH_TRANSITION", "TRANSITION_UNCONFIRMED": "SIDEWAYS",
                "POTENTIAL_BEARISH_TRANSITION": "BEARISH_TRANSITION", "TRANSITION_REJECTED": failed}.get(
                    self.state, self.state)  # fmt: skip
        return {
            "state": self.state, "layer": layer, "direction": {1: "BULLISH", -1: "BEARISH"}.get(self.u, "NEUTRAL"),
            "since_bars": self.since, "trigger_price": self.trigger, "measures": self.parts,
            "provisional": prov, "lifecycle_hint": hint, "last_bar": self.last_t,
            "confirmed": {k: conf.get(k) for k in ("direction", "strength", "confirmed")},
            "relation_to_day": "NO_DAY_TREND" if not self.day_u or not self.u else "WITH_DAY_TREND"
            if self.u == self.day_u else "AGAINST_DAY_TREND",
            "authorises_trades": False, "params_source": self.meta.get("source"),
            "passed_history_test": self.meta.get("passes"), "events": self.events[-12:],
        }  # fmt: skip


def early_states(bars: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any] | None,
                 params: Mapping[str, float] | None = None,
                 day: Sequence[int] | None = None) -> list[tuple[str, int]]:  # fmt: skip
    """(state, direction) after each bar closed — the live class stepped bar by bar (no look-ahead)."""
    et = EarlyTransition({"params": dict(params or {})})
    t0 = bars[0]["t"] if bars else None
    now = t0 if isinstance(t0, dt.datetime) else dt.datetime(2000, 1, 1)
    et.reset(now.date())
    out = []
    for i, b in enumerate(bars):
        if et.state in ("TRANSITION_REJECTED", "TRANSITION_UNCONFIRMED"):
            et.state = "NO_SIGNIFICANT_CHANGE"
        et.day_u = day[i - 1] if day is not None and i else 0  # the confirmed direction known before this close
        et._step(b, ctx, None, now)
        out.append((et.state, et.u))
    return out


def path_of(states: Sequence[tuple[str, int]], layer: str = "EARLY") -> list[int]:
    """+1 / 0 / −1 per minute: EARLY counts a potential or developing transition; DEVELOPING only the developing."""
    return [u if u and (s.endswith("_DEVELOPING") or (layer == "EARLY" and s.startswith("POTENTIAL_"))) else 0
            for s, u in states]  # fmt: skip


def early_path(bars: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any] | None,
               params: Mapping[str, float] | None = None, layer: str = "EARLY") -> list[int]:  # fmt: skip
    return path_of(early_states(bars, ctx, params), layer)
