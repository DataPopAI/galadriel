"""TrendRead — an early, probabilistic read of the day's trend (owner 2026-12-15 10:53: "Build steps 1–6 … check how
we can integrate how professional desks do it … Any additional technical, statistical or mathematical aspects to fix
the above issue are welcome"). Diagnosis: claude/TREND_DETECTION_REVIEW.md — the current day direction stacks ten
slow layers (09:45 floor, 2-bar pivots on 5/15-min bars, measures cumulative from the open, multiplicative strength,
lifecycle ESTABLISHED) and so calls a trend when most of it is done.

How a professional desk reads the day, made explicit and measurable:

1. DAY HYPOTHESIS before the first trade (``day_prior``): where the market opens against yesterday's value area and
   range (open location: IN_VALUE / ABOVE_VALUE / ABOVE_RANGE, mirrored), the gap in daily ATRs, yesterday's close
   location in its range, the 5-day and 20-day trend and the value migration (POC yesterday vs the day before). The
   09:15 open of the futures IS the pre-open auction's equilibrium price (NSE F&O pre-open call auction since
   2025-12-08), so the hypothesis is ready at the first bar. Output: P(UP trend), P(DOWN trend), P(BALANCE).
2. OPENING READ (``open_read``) at 09:30 and 09:45 (Dalton's open types against the open location): OPEN_DRIVE,
   OPEN_TEST_DRIVE, OPEN_REJECTION_REVERSE, OPEN_AUCTION; at 10:15 the initial balance width in daily ATRs (narrow IB
   = room to trend, wide IB = balance) and the opening volume against the same clock slots of the last sessions.
   Each is applied ONCE as a likelihood ratio on the three states (Bayes' rule), so it moves the read without
   swamping the evidence that follows.
3. ONLINE REGIME FILTER (the core; replaces the 09:45 floor and the 2-bar-pivot lag): a three-state sticky hidden
   Markov model {UP, BALANCE, DOWN} updated on EVERY closed 1-minute bar with the forward algorithm — the
   statistically optimal online filter for a drift that switches at unknown times (equivalent to Bayesian online
   change-point detection with a constant hazard, Adams & MacKay 2007, restricted to three drift levels):
     transition  stay 1 − h, move to each other state h / 2 (h = HAZARD per minute: expected regime length 1 / h);
     emission    r_t / σ_t ~ Student-t(ν) around μ_s / σ_t, μ_UP = +DRIFT · ATR_d / 60 per minute, μ_DOWN = −μ_UP,
                 μ_BALANCE = 0; heavy tails (ν = 4) so one large bar does not flip the read;
     scale       σ_t = robust EWMA of |r| (half-life VOL_HL minutes) × √(π/2), floored at the slot-adjusted 1-minute σ
                 of the last sessions — the open's larger bars are expected, not read as trend;
     order flow  (live only, when the order book publishes it) the 1-minute order-flow imbalance z-score is a second
                 emission, N(±FLOW_MU, 1) in UP / DOWN and N(0, 1) in BALANCE (Cont, Kukanov & Stoikov 2014: price
                 change is linear in OFI). History has no aggressor side, so the calibration and the history check
                 use price only; flow can only sharpen the live read.
4. THE MOVE, NOT THE SESSION: once a direction leads, its ORIGIN is the extreme price since the read last stood
   against it; displacement, the anchored VWAP from that origin, the share of closes on the right side of it and the
   efficiency ratio are measured from the origin — not from 09:15 (the session-cumulative measures stay as context).
5. FASTER STRUCTURE: BOS / CHoCH / MSS (engine.ind.smc) on 3-minute bars inside the move — confirmation that a
   swing has been broken with intent, 3× faster than 2-bar pivots on 5-minute bars.
6. TREND AGE: minutes since the origin, extension from the origin in daily ATRs and the number of with-trend legs
   (3-minute swings broken in the trend direction). LATE when extension ≥ LATE_EXT_ATR or legs ≥ LATE_LEGS or age
   ≥ LATE_AGE_MIN — the point where a professional desk stops adding and manages what it has.

Output (``TrendRead.report``): p_up / p_balance / p_down, ``direction`` (UP / DOWN when its probability ≥ P_EARLY,
BALANCE when P(BALANCE) ≥ P_BALANCE, else UNCLEAR — with hysteresis: a label is kept until its probability falls below
P_EXIT / P_BALANCE_EXIT or another label reaches its entry level, held ≥ MIN_HOLD_MIN, left only after EXIT_CONFIRM_MIN
minutes), ``conviction`` EARLY (≥ P_EARLY) / CONFIRMED (≥ P_CONFIRM and a 3-minute BOS or anchored-VWAP persistence
with it), the prior, the open read, the move (origin, age, extension, legs,
anchored VWAP), ``late`` and a plain explanation.

Every number in PARAMS is a declared default, refitted on 2019–2022 by tools/trend_read_fit.py (its output
``state/learned/trend_read.json`` overrides them) and checked out of sample on 2023–2026 by the trend-lag probe before
the entry gate may use the read (Settings.trend_gate; claude/TREND_DETECTION_REVIEW.md step 7).
"""

from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = ["PARAMS", "STATES", "TrendRead", "day_prior", "load_params", "open_location", "open_read"]

STATES = ("UP", "BALANCE", "DOWN")
PARAMS: dict[str, Any] = {
    "HAZARD": 1 / 75,  # per minute: an intraday regime lasts ~75 minutes on average
    "DRIFT": 0.6,  # a trend leg moves ~0.6 daily ATR per hour
    "NU": 4.0,  # Student-t degrees of freedom (heavy tails)
    "VOL_HL": 20.0,  # minutes, half-life of the |r| EWMA
    "FLOW_MU": 0.5,  # mean OFI z in a trending state
    # live evidence streams (agents/trend_evidence.py: the full option chain since the open, the order flow): each a
    # score in [−1, 1] read as N(±EVID_MU, EVID_SD) in UP / DOWN and N(0, EVID_SD) in BALANCE, its log-likelihood
    # tempered by the stream's earned weight κ ∈ [0, 1]
    "EVID_MU": 0.5,
    "EVID_SD": 0.5,
    "P_EARLY": 0.65,
    "P_CONFIRM": 0.80,
    "P_BALANCE": 0.60,
    "P_EXIT": 0.50,  # a trend label is kept until its probability falls below this (hysteresis)
    "P_BALANCE_EXIT": 0.50,
    "EXIT_CONFIRM_MIN": 3,  # a committed label falls to UNCLEAR only after this many consecutive minutes
    "MIN_HOLD_MIN": 5,  # a committed label is held at least this many minutes (unless a trend reaches P_CONFIRM)
    "LATE_EXT_ATR": 1.0,
    "LATE_LEGS": 3,
    "LATE_AGE_MIN": 150.0,
    # day prior: logistic for P(UP | trend) and for P(trend); a weak declared default until fitted
    "PRIOR_TREND": 0.45,  # share of sessions moving ≥ TREND_ATR open→15:15 (refitted)
    "PRIOR_W_DIR": {
        "bias": 0.0,
        "gap": 0.35,
        "location": 0.25,
        "clv": 0.10,
        "ret5": 0.10,
        "trend20": 0.10,
        "migration": 0.10,
    },
    "PRIOR_W_TREND": {"bias": 0.0, "abs_gap": 0.30, "out_of_range": 0.30},
    # opening likelihood ratios on (UP, BALANCE, DOWN) for an UP-side open type (mirrored for DOWN)
    "LR_OPEN": {
        "OPEN_DRIVE": [2.0, 0.6, 0.45],
        "OPEN_TEST_DRIVE": [1.6, 0.8, 0.6],
        "OPEN_REJECTION_REVERSE": [1.25, 1.0, 0.85],
        "OPEN_AUCTION": [0.85, 1.4, 0.85],
    },
    "LR_IB": {"NARROW": [1.2, 0.75, 1.2], "NORMAL": [1.0, 1.0, 1.0], "WIDE": [0.85, 1.3, 0.85]},
    "IB_NARROW": 0.35,
    "IB_WIDE": 0.70,
    "LR_RELVOL_HIGH": [1.15, 0.8, 1.15],  # opening volume ≥ 1.5× the same clock slots
    "TREND_ATR": 0.5,  # a trend session for the prior: |15:15 − open| ≥ 0.5 daily ATR
}
LEARNED = Path("learned") / "trend_read.json"


def load_params(state: Path | None) -> dict[str, Any]:
    """PARAMS overlaid with the fitted values (``state/learned/trend_read.json``) when present."""
    p: dict[str, Any] = json.loads(json.dumps(PARAMS))
    if state is not None:
        try:
            fitted = json.loads((state / LEARNED).read_text())
            for k, v in (fitted.get("params") or {}).items():
                if k in p:
                    p[k] = v
        except (OSError, ValueError, AttributeError):
            pass
    return p


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _sig(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _norm(p: Sequence[float]) -> list[float]:
    s = sum(p)
    return [x / s for x in p] if s > 0 else [1 / 3] * 3


# -- 1. day hypothesis ------------------------------------------------------------------------------------------------
def open_location(open_px: float, ctx: Mapping[str, Any]) -> tuple[str, float]:
    """(label, score in [−1, 1]): out of range ±1, out of value ±0.5, in value 0 (prior value area and range)."""
    hi, lo = _f(ctx.get("prev_high")), _f(ctx.get("prev_low"))
    vah, val = _f(ctx.get("prev_vah")), _f(ctx.get("prev_val"))
    if hi is not None and open_px > hi:
        return "ABOVE_RANGE", 1.0
    if lo is not None and open_px < lo:
        return "BELOW_RANGE", -1.0
    if vah is not None and open_px > vah:
        return "ABOVE_VALUE", 0.5
    if val is not None and open_px < val:
        return "BELOW_VALUE", -0.5
    return ("IN_VALUE", 0.0) if vah is not None and val is not None else ("UNKNOWN", 0.0)


def prior_features(open_px: float, ctx: Mapping[str, Any]) -> dict[str, float]:
    atr, pc = _f(ctx.get("atr_d")), _f(ctx.get("prev_close"))
    if not atr or pc is None:
        return {}
    closes = [float(x) for x in ctx.get("daily_closes") or []]
    hi, lo = _f(ctx.get("prev_high")), _f(ctx.get("prev_low"))
    p1, p2 = _f(ctx.get("prev_poc")), _f(ctx.get("prev2_poc"))
    _, loc = open_location(open_px, ctx)
    gap = max(-2.0, min(2.0, (open_px - pc) / atr))
    return {
        "gap": gap,
        "abs_gap": abs(gap),
        "location": loc,
        "out_of_range": 1.0 if abs(loc) == 1.0 else 0.0,
        "clv": 0.0 if hi is None or lo is None or hi <= lo else 2 * (pc - lo) / (hi - lo) - 1,
        "ret5": max(-1.0, min(1.0, (pc - closes[-6]) / (2 * atr))) if len(closes) >= 6 else 0.0,
        "trend20": max(-1.0, min(1.0, (pc - sum(closes[-20:]) / 20) / (2 * atr))) if len(closes) >= 20 else 0.0,
        "migration": 0.0 if p1 is None or p2 is None else max(-1.0, min(1.0, (p1 - p2) / (0.5 * atr))),
    }


def day_prior(open_px: float, ctx: Mapping[str, Any], params: Mapping[str, Any] = PARAMS) -> dict[str, Any]:
    """P(UP), P(BALANCE), P(DOWN) for the session, from the open against yesterday and the multi-day trend."""
    x = prior_features(open_px, ctx)
    if not x:
        return {"p": [1 / 3, 1 / 3, 1 / 3], "features": {}, "location": "UNKNOWN"}
    wd, wt = params["PRIOR_W_DIR"], params["PRIOR_W_TREND"]
    p_dir = _sig(float(wd.get("bias", 0)) + sum(float(wd.get(k, 0)) * v for k, v in x.items() if k in wd))
    base = float(params["PRIOR_TREND"])
    z0 = math.log(base / (1 - base))
    p_tr = _sig(z0 + float(wt.get("bias", 0)) + sum(float(wt.get(k, 0)) * v for k, v in x.items() if k in wt))
    p = [p_tr * p_dir, 1 - p_tr, p_tr * (1 - p_dir)]
    return {"p": [round(v, 4) for v in p], "features": {k: round(v, 3) for k, v in x.items()},
            "location": open_location(open_px, ctx)[0]}  # fmt: skip


# -- 2. opening read ------------------------------------------------------------------------------------------------
def open_read(b1: Sequence[Mapping[str, Any]], atr: float, minutes: int) -> dict[str, Any]:
    """Dalton's open type over the first ``minutes`` (15 or 30) of 1-minute bars; direction +1 / −1 / 0."""
    w = [b for b in b1 if (b["t"] - b1[0]["t"]).total_seconds() < minutes * 60]
    if len(w) < minutes - 2 or atr <= 0:
        return {"type": None}
    o = float(w[0]["o"])
    c = float(w[-1]["c"])
    hi, lo = max(float(b["h"]) for b in w), min(float(b["l"]) for b in w)
    up_ext, dn_ext = (hi - o) / atr, (o - lo) / atr
    move = (c - o) / atr
    s = 1 if move > 0 else -1
    against = dn_ext if s > 0 else up_ext  # how far it traded the other way from the open
    # where did the first probe go? the first bar that left the open by 0.05 ATR
    first = next((1 if float(b["h"]) - o >= 0.05 * atr else -1 for b in w
                  if float(b["h"]) - o >= 0.05 * atr or o - float(b["l"]) >= 0.05 * atr), 0)  # fmt: skip
    if abs(move) >= 0.20 and against <= 0.05:
        t = "OPEN_DRIVE"
    elif abs(move) >= 0.20 and first == -s and against <= 0.20:
        t = "OPEN_TEST_DRIVE"
    elif first not in (0, s) and abs(move) >= 0.10 and against >= 0.15:
        t = "OPEN_REJECTION_REVERSE"
    elif (hi - lo) / atr <= 0.30 and abs(move) < 0.10:
        t = "OPEN_AUCTION"
    else:
        t = "OPEN_AUCTION" if abs(move) < 0.10 else "OPEN_TEST_DRIVE" if first == -s else "OPEN_DRIVE"
    return {"type": t, "direction": 0 if t == "OPEN_AUCTION" else s, "move_atr": round(move, 3),
            "against_atr": round(against, 3), "range_atr": round((hi - lo) / atr, 3), "minutes": minutes}  # fmt: skip


def _lr(table: Mapping[str, Sequence[float]], key: str, sgn: int) -> list[float]:
    lr = list(table.get(key) or [1.0, 1.0, 1.0])
    return lr if sgn >= 0 else [lr[2], lr[1], lr[0]]


# -- 3–6. the online read ----------------------------------------------------------------------------------------------
def _t_logpdf(x: float, nu: float) -> float:
    return math.lgamma((nu + 1) / 2) - math.lgamma(nu / 2) - 0.5 * math.log(nu * math.pi) - (nu + 1) / 2 * math.log1p(
        x * x / nu)  # fmt: skip


def _bars3(b1: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i in range(0, len(b1) - len(b1) % 3, 3):
        g = b1[i : i + 3]
        out.append({"t": g[0]["t"], "o": float(g[0]["o"]), "h": max(float(x["h"]) for x in g),
                    "l": min(float(x["l"]) for x in g), "c": float(g[-1]["c"]),
                    "v": sum(float(x.get("v") or 0) for x in g)})  # fmt: skip
    return out


class TrendRead:
    """Stateful per session; ``update`` on every cycle, work done once per newly closed 1-minute bar."""

    def __init__(self, params: Mapping[str, Any] | None = None) -> None:
        self.params = dict(params or PARAMS)
        self.reset(None)

    def reset(self, day: dt.date | None) -> None:
        self.day = day
        self.p = [1 / 3, 1 / 3, 1 / 3]
        self.n = 0  # 1-minute bars consumed
        self.ewma_abs: float | None = None
        self.prior: dict[str, Any] = {}
        self.opening: dict[str, Any] = {}
        self.applied: set[str] = set()
        self.up_origin: dict[str, Any] | None = None
        self.dn_origin: dict[str, Any] | None = None
        self.was_up = self.was_dn = False
        self.lead = 0
        self.label = "UNCLEAR"
        self.label_since = 0
        self.exit_from: int | None = None
        self.peak_p = 0.0
        self.report: dict[str, Any] = {}
        self.history: list[tuple[str, float, float, float]] = []

    def update(self, ctx: Mapping[str, Any], b1: Sequence[Mapping[str, Any]], now: dt.datetime,
               flow_z: Mapping[str, float] | None = None,
               evidence: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:  # fmt: skip
        """``b1``: the session's CLOSED 1-minute bars (t as datetime); ``flow_z``: {bar time iso → OFI z} when live;
        ``evidence``: {stream → {"score": [−1, 1], "kappa": [0, 1]}} — the live streams' current readings, applied to
        each newly closed bar (agents/trend_evidence.py)."""
        if self.day != now.date():
            self.reset(now.date())
        bars = [b for b in b1 if not b.get("forming")]
        atr = _f(ctx.get("atr_d"))
        if not bars or not atr:
            self.report = {"status": "NO_DATA", "why": "no closed bar or no daily ATR"}
            return self.report
        if not self.prior:
            self.prior = day_prior(float(bars[0]["o"]), ctx, self.params)
            self.p = list(self.prior["p"])
        pr = self.params
        h = float(pr["HAZARD"])
        stay, move = 1 - h, h / 2
        mu = float(pr["DRIFT"]) * atr / 60.0
        nu = float(pr["NU"])
        alpha = 1 - 0.5 ** (1 / float(pr["VOL_HL"]))
        sig_floor = _f(ctx.get("sigma_1m"))
        prev_c = float(bars[self.n - 1]["c"]) if self.n else float(bars[0]["o"])
        for b in bars[self.n :]:
            c = float(b["c"])
            r = c - prev_c
            prev_c = c
            self.ewma_abs = abs(r) if self.ewma_abs is None else (1 - alpha) * self.ewma_abs + alpha * abs(r)
            sig = max(self.ewma_abs * math.sqrt(math.pi / 2), (sig_floor or 0.0) * 0.8, 1e-6)
            u, bal, d = self.p
            pred = [
                stay * u + move * bal + move * d,
                move * u + stay * bal + move * d,
                move * u + move * bal + stay * d,
            ]
            logs = [_t_logpdf((r - m) / sig, nu) for m in (mu, 0.0, -mu)]
            fz = None if not flow_z else _f(flow_z.get(b["t"].isoformat() if hasattr(b["t"], "isoformat") else b["t"]))
            if fz is not None:
                fm = float(pr["FLOW_MU"])
                logs = [lg - 0.5 * (fz - m) ** 2 for lg, m in zip(logs, (fm, 0.0, -fm), strict=True)]
            for ev in (evidence or {}).values():
                x, k = _f(ev.get("score")), _f(ev.get("kappa"))
                if x is None or not k:
                    continue
                em, es = float(pr["EVID_MU"]), float(pr["EVID_SD"])
                logs = [lg - k * 0.5 * ((x - m) / es) ** 2 for lg, m in zip(logs, (em, 0.0, -em), strict=True)]
            top = max(logs)
            self.p = _norm([q * math.exp(lg - top) for q, lg in zip(pred, logs, strict=True)])
            self.n += 1
            self._opening(bars[: self.n], atr, ctx)
            self._track_origin(b)
            self.label = self._label(*self.p)  # once per closed bar: the same path live, after a restart, in history
            pu, pb, pd = (round(x, 4) for x in self.p)
            self.history = [*self.history[-400:], (str(b["t"]), pu, pb, pd)]
        self.report = self._report(bars, atr)
        self.report["evidence"] = {k: {"score": v.get("score"), "kappa": v.get("kappa")}
                                   for k, v in (evidence or {}).items()}  # fmt: skip
        return self.report

    def _apply(self, key: str, lr: Sequence[float]) -> None:
        if key in self.applied:
            return
        self.applied.add(key)
        self.p = _norm([q * float(x) for q, x in zip(self.p, lr, strict=True)])

    def _opening(self, bars: Sequence[Mapping[str, Any]], atr: float, ctx: Mapping[str, Any]) -> None:
        pr = self.params
        n = len(bars)
        if n == 15 and "open15" not in self.applied:
            o = open_read(bars, atr, 15)
            self.opening["15"] = o
            if o.get("type"):
                self._apply("open15", [x**0.5 for x in _lr(pr["LR_OPEN"], o["type"], o["direction"])])  # half weight
        if n == 30 and "open30" not in self.applied:
            o = open_read(bars, atr, 30)
            self.opening["30"] = o
            if o.get("type"):
                self._apply("open30", [x**0.5 for x in _lr(pr["LR_OPEN"], o["type"], o["direction"])])
            slot = ctx.get("slot_vol") or {}
            hist = sum(float(v) for k, v in slot.items() if str(k) < "09:45") if slot else 0.0
            vol = sum(float(b.get("v") or 0) for b in bars)
            if hist > 0:
                rv = vol / hist
                self.opening["rel_volume"] = round(rv, 2)
                if rv >= 1.5:
                    self._apply("relvol", pr["LR_RELVOL_HIGH"])
        if n == 60 and "ib" not in self.applied:
            ib = (max(float(b["h"]) for b in bars) - min(float(b["l"]) for b in bars)) / atr
            cls = "NARROW" if ib <= float(pr["IB_NARROW"]) else "WIDE" if ib >= float(pr["IB_WIDE"]) else "NORMAL"
            self.opening["ib"] = {"ratio_atr": round(ib, 3), "class": cls}
            self._apply("ib", pr["LR_IB"][cls])

    def _track_origin(self, b: Mapping[str, Any]) -> None:
        """The move's origin. UP: the lowest low since the last DOWN phase began (P(DOWN) crossing 0.5) — i.e. the
        bottom of the move down that preceded it; DOWN: the highest high since the last UP phase began. Origins are
        running extremes, reset only when the opposite phase starts, so a V-reversal is measured from its turn."""
        u, _, d = self.p
        lo, hi = float(b["l"]), float(b["h"])
        up_now, dn_now = u >= 0.5, d >= 0.5
        if self.up_origin is None or (dn_now and not self.was_dn) or lo < self.up_origin["px"]:
            self.up_origin = {"t": b["t"], "px": lo}
        if self.dn_origin is None or (up_now and not self.was_up) or hi > self.dn_origin["px"]:
            self.dn_origin = {"t": b["t"], "px": hi}
        self.was_up, self.was_dn = up_now, dn_now
        lead = 1 if u > d else -1
        if self.lead != lead:
            self.lead, self.peak_p = lead, 0.0
        self.peak_p = max(self.peak_p, u, d)

    def _move(self, bars: Sequence[Mapping[str, Any]], atr: float) -> dict[str, Any]:
        lead = 1 if self.p[0] > self.p[2] else -1
        o = self.up_origin if lead > 0 else self.dn_origin
        if o is None:
            return {}
        seg = [b for b in bars if b["t"] >= o["t"]]
        if not seg:
            return {}
        c = float(seg[-1]["c"])
        ext = (c - float(o["px"])) * lead / atr
        pv = vv = 0.0
        above = 0
        for b in seg:
            pv += (float(b["h"]) + float(b["l"]) + float(b["c"])) / 3 * float(b.get("v") or 1.0)
            vv += float(b.get("v") or 1.0)
            above += 1 if (float(b["c"]) - pv / vv) * lead > 0 else 0
        path = sum(abs(float(seg[i]["c"]) - float(seg[i - 1]["c"])) for i in range(1, len(seg)))
        er = abs(c - float(seg[0]["c"])) / path if path > 0 else 0.0
        b3 = _bars3(seg)
        legs = 0
        bos = None
        if len(b3) >= 5:
            from engine.ind.smc import structure_events  # noqa: PLC0415

            ev, _ = structure_events(b3, None, 1)
            dname = "BULLISH" if lead > 0 else "BEARISH"
            legs = sum(1 for e in ev if e["direction"] == dname)
            last = ev[-1] if ev else None
            bos = None if last is None else {"kind": last["kind"], "direction": last["direction"], "t": last["t"]}
        age = (seg[-1]["t"] - o["t"]).total_seconds() / 60 + 1
        return {"origin_t": str(o["t"]), "origin_px": round(float(o["px"]), 2), "age_min": round(age, 1),
                "extension_atr": round(ext, 3), "anchored_vwap": round(pv / vv, 2) if vv else None,
                "avwap_persistence": round(above / len(seg), 3), "efficiency": round(er, 3), "legs": legs,
                "last_structure": bos}  # fmt: skip

    def _label(self, u: float, bal: float, d: float) -> str:
        """The label with hysteresis (owner 2026-12-15 11:43: no DOWN ↔ UNCLEAR flicker):
        * bands — a trend is ENTERED at P ≥ P_EARLY and KEPT until its probability falls below P_EXIT (or the opposite
          trend reaches P_EARLY); BALANCE is entered at P_BALANCE and kept until below P_BALANCE_EXIT;
        * minimum hold — a committed label (UP / DOWN / BALANCE) is held at least MIN_HOLD_MIN minutes, unless another
          trend reaches P_CONFIRM (strong evidence switches at once). UNCLEAR commits to nothing and may change any
          minute;
        * exit confirmation — a committed label drops to UNCLEAR only after EXIT_CONFIRM_MIN consecutive minutes."""
        pr = self.params
        enter, keep = float(pr["P_EARLY"]), float(pr["P_EXIT"])
        b_enter, b_keep = float(pr["P_BALANCE"]), float(pr["P_BALANCE_EXIT"])
        prev = self.label
        if prev == "UP" and d < enter and u >= keep:
            new = "UP"
        elif prev == "DOWN" and u < enter and d >= keep:
            new = "DOWN"
        elif prev == "BALANCE" and max(u, d) < enter and bal >= b_keep:
            new = "BALANCE"
        elif max(u, d) >= enter:
            new = "UP" if u >= d else "DOWN"
        elif bal >= b_enter:
            new = "BALANCE"
        else:
            new = "UNCLEAR"
        if new == "UNCLEAR" and prev != "UNCLEAR":
            # debounce: a committed label falls to UNCLEAR only after the weaker reading has lasted EXIT_CONFIRM_MIN
            # consecutive minutes (a dip of one or two minutes is not the end of a trend or a balance)
            if self.exit_from is None:
                self.exit_from = self.n
            if self.n - self.exit_from + 1 < int(pr["EXIT_CONFIRM_MIN"]):  # the weak reading's minutes so far
                return prev
        else:
            self.exit_from = None
        if prev not in (new, "UNCLEAR") and self.n - self.label_since < int(pr["MIN_HOLD_MIN"]):
            strong = (new == "UP" and u >= float(pr["P_CONFIRM"])) or (new == "DOWN" and d >= float(pr["P_CONFIRM"]))
            if not strong:
                return prev
        if new != prev:
            self.label_since, self.exit_from = self.n, None
        return new

    def _report(self, bars: Sequence[Mapping[str, Any]], atr: float) -> dict[str, Any]:
        pr = self.params
        u, bal, d = self.p
        pl = max(u, d)
        mv = self._move(bars, atr) if pl >= 0.40 else {}
        late = bool(mv) and (float(mv.get("extension_atr") or 0) >= float(pr["LATE_EXT_ATR"])
                             or int(mv.get("legs") or 0) >= int(pr["LATE_LEGS"])
                             or float(mv.get("age_min") or 0) >= float(pr["LATE_AGE_MIN"]))  # fmt: skip
        direction = self.label
        conviction = None
        if direction in ("UP", "DOWN"):
            pd_ = u if direction == "UP" else d
            st = (mv.get("last_structure") or {}) if mv else {}
            structured = st.get("direction") == ("BULLISH" if direction == "UP" else "BEARISH") or float(
                mv.get("avwap_persistence") or 0) >= 0.7  # fmt: skip
            conviction = "CONFIRMED" if pd_ >= float(pr["P_CONFIRM"]) and structured else "EARLY"
        fading = direction in ("UP", "DOWN") and self.peak_p - pl >= 0.25
        why = [f"P(up) {u:.2f} · P(balance) {bal:.2f} · P(down) {d:.2f} after {self.n} one-minute bars",
               f"prior from the open ({self.prior.get('location')}): "
               f"{' / '.join(f'{x:.2f}' for x in self.prior.get('p') or [])}"]  # fmt: skip
        for k in ("15", "30"):
            o = self.opening.get(k) or {}
            if o.get("type"):
                why.append(
                    f"first {k} min: {o['type'].replace('_', ' ').lower()} "
                    f"{'up' if o['direction'] > 0 else 'down' if o['direction'] < 0 else ''}".rstrip()
                )
        if self.opening.get("ib"):
            why.append(f"initial balance {self.opening['ib']['ratio_atr']} ATR ({self.opening['ib']['class'].lower()})")
        if mv:
            why.append(f"move from {mv['origin_px']} ({str(mv['origin_t'])[11:16]}): {mv['extension_atr']} ATR in "
                       f"{mv['age_min']:.0f} min, {mv['legs']} legs{' — LATE' if late else ''}")  # fmt: skip
        return {
            "status": "OK", "p_up": round(u, 4), "p_balance": round(bal, 4), "p_down": round(d, 4),
            "direction": direction, "conviction": conviction, "late": late, "fading": fading,
            "prior": self.prior, "opening": self.opening, "move": mv, "bars": self.n, "why": why,
        }  # fmt: skip
