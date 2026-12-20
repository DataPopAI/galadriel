"""Build-up score: the evidence that a level is about to break, read from the CANDLES BEFORE the break — not one
candle — across five independent families, with double counting controlled (owner 2026-12-21 01:30).

Display and recording only: no gate reads it. Phase 3 lets it arm the early entry only after 15–20 graded sessions show
that breaks with a high score hold better than the rest.

Families (each feature is a signed reading e ∈ [−1, 1] for a break the given way; a missing input is left out, never a
zero):
* PRICE (cap 25 %) — tests of the level in the window, compression (recent ranges small against ATR5), higher lows
  into a resistance (lower highs into a support), closes pressed near the level.
* FLOW (cap 25 %) — summed delta of the window as z = Σ / (σ·√n) against the 24 candles before, CVD slope, stacked
  imbalances the break's way.
* LIQUIDITY (cap 20 %) — book imbalance (I5) and order-flow imbalance at the top of the book, offers pulled at the level
  against bids pulled (for a break up).
* OPTIONS (cap 15 %) — the cleaned chain (engine/opt/chain_clean.py): call writers COVERING at the level (for a break
  up) / writing, put writers building below, PCR change over the window.
* GREEKS (cap 15 %) — dealer gamma regime (negative = moves extend), price near the gamma flip on the break side,
  risk-reversal change.

Double counting:
1. Families are capped: overlapping readings inside one family cannot add beyond its cap.
2. Overlap is MEASURED on the session's own readings (a history of every feature, sampled each minute): inside a
   family each feature's weight is 1 / (1 + Σ|ρ| with the others), and each family's cap is divided by
   (1 + Σ|ρ| with the other families). A feature that mostly repeats another gets about half weight. With fewer than
   ``CORR_MIN_N`` readings no discount is applied (and that is flagged).
3. Breadth, not just the sum: ``eligible`` needs ≥ 3 families agreeing (score ≥ 0.2 the break's way), one of them FLOW
   or LIQUIDITY (executed or resting evidence), mirroring gate 3's executed-group rule.
"""

from __future__ import annotations

import math
import statistics
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["CAPS", "CORR_MIN_N", "BuildUp"]

CAPS = {"price": 0.25, "flow": 0.25, "liquidity": 0.20, "options": 0.15, "greeks": 0.15}
FAMILY_OF = {
    "tests": "price", "compression": "price", "structure": "price", "pressed": "price",
    "delta_z": "flow", "cvd_slope": "flow", "stacked": "flow",
    "book_imb": "liquidity", "ofi": "liquidity", "pulled": "liquidity",
    "wall_writers": "options", "puts_below": "options", "pcr_chg": "options",
    "gamma_regime": "greeks", "flip_near": "greeks", "rr_chg": "greeks",
}  # fmt: skip
WINDOW = 6  # 5-minute candles before (30 minutes)
CORR_MIN_N = 30  # readings before overlap is measured
AGREE_MIN = 0.2


def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _corr(a: Sequence[float], b: Sequence[float]) -> float | None:
    n = min(len(a), len(b))
    if n < CORR_MIN_N:
        return None
    a, b = list(a)[-n:], list(b)[-n:]
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True)) / math.sqrt(va * vb)


class BuildUp:
    """Per-level build-up readings and the session's feature history (for the overlap discount)."""

    def __init__(self) -> None:
        self.hist: dict[str, deque[float]] = {k: deque(maxlen=400) for k in FAMILY_OF}
        self.fam_hist: dict[str, deque[float]] = {k: deque(maxlen=400) for k in CAPS}

    def features(  # noqa: PLR0917
        self, lv: Mapping[str, Any], up: bool, closed: Sequence[Mapping[str, Any]], atr: float,
        rows_at: Mapping[int, Mapping[Any, Mapping[str, Any]]], samples: Mapping[int, Mapping[str, list[float]]],
        stacked: Mapping[int, Sequence[Mapping[str, Any]]], desk_at: Mapping[int, Mapping[str, Any]],
        chain: Any = None, now: Any = None, ofi_scale: float | None = None,
    ) -> dict[str, float]:  # fmt: skip
        """The signed readings for a break of ``lv`` up (``up``) or down, from the last WINDOW closed candles."""
        sg = 1.0 if up else -1.0
        w = list(closed[-WINDOW:])
        if len(w) < 3 or atr <= 0:
            return {}
        lo_b, hi_b = float(lv["low"]), float(lv["high"])
        edge = hi_b if up else lo_b
        out: dict[str, float] = {}
        # PRICE
        near = [(float(b["h"]) >= lo_b - 0.15 * atr) if up else (float(b["l"]) <= hi_b + 0.15 * atr) for b in w]
        tests = sum(1 for x in near if x)
        out["tests"] = _clip(tests / 3 - 0.33)
        rng3 = statistics.fmean(float(b["h"]) - float(b["l"]) for b in w[-3:])
        out["compression"] = _clip(1.0 - rng3 / atr)
        ext = [float(b["l"]) if up else float(b["h"]) for b in w]
        slope = (ext[-1] - ext[0]) / max(1, len(ext) - 1)
        out["structure"] = _clip(sg * slope * len(ext) / atr)
        dist = statistics.fmean(abs(float(b["c"]) - edge) for b in w[-3:])
        out["pressed"] = _clip(1.0 - dist / atr)
        # FLOW
        i0 = len(closed) - len(w)
        prior = [float(b["delta"]) for b in closed[max(0, i0 - 24) : i0] if b.get("delta_known")]
        kn = [float(b["delta"]) for b in w if b.get("delta_known")]
        if len(prior) >= 3 and kn:
            scale = 1.4826 * statistics.median([abs(d) for d in prior])
            if scale > 0:
                out["delta_z"] = _clip(math.tanh(sg * sum(kn) / (scale * math.sqrt(len(kn))) / 2))
        if len(kn) >= 3:  # CVD slope: how consistently the window's deltas point the break's way
            out["cvd_slope"] = _clip(2 * sum(1 for d in kn if d * sg > 0) / len(kn) - 1)
        starts = [int(b["start"]) for b in w if b.get("start") is not None]
        if starts:
            n_up = n_dn = 0
            for st in starts:
                for s in stacked.get(st, []) or []:
                    name = str(s.get("name") or "").upper()
                    n_up += 1 if ("BUY" in name or "BID" in name) else 0
                    n_dn += 1 if ("SELL" in name or "ASK" in name) else 0
            if n_up or n_dn:
                out["stacked"] = _clip(sg * (n_up - n_dn) / 3)
            # LIQUIDITY
            i5 = [v for st in starts for v in (samples.get(st, {}) or {}).get("I5", [])]
            if i5:
                out["book_imb"] = _clip(sg * statistics.fmean(i5))
            ofi = [v for st in starts for v in (samples.get(st, {}) or {}).get("ofi_depth3", [])]
            if ofi and ofi_scale:
                out["ofi"] = _clip(math.tanh(sg * statistics.fmean(ofi) / ofi_scale))
            ask_p = bid_p = 0.0
            for st in starts:
                for (side, p), acc in (rows_at.get(st, {}) or {}).items():
                    if lo_b - 0.5 * atr <= float(p) <= hi_b + 0.5 * atr:
                        n = float(acc.get("pulled") or 0) + (1.0 if float(acc.get("cancel") or 0) > 0 else 0.0)
                        if side == "ASK":
                            ask_p += n
                        else:
                            bid_p += n
            if ask_p + bid_p > 0:
                out["pulled"] = _clip(sg * (ask_p - bid_p) / (ask_p + bid_p + 2))
            # OPTIONS / GREEKS from the desk's per-candle readings
            d_first = (desk_at.get(starts[0], {}) or {}).get("first") or {}
            d_last = (desk_at.get(starts[-1], {}) or {}).get("last") or {}
            p0, p1 = _f(d_first.get("pcr_oi")), _f(d_last.get("pcr_oi"))
            if p0 is not None and p1 is not None:
                out["pcr_chg"] = _clip(math.tanh(sg * (p1 - p0) * 10))
            g = _f(d_last.get("net_gex"))
            if g is not None:
                out["gamma_regime"] = 0.5 if g < 0 else -0.3  # negative dealer gamma: moves extend, either way
            fl = _f(d_last.get("flip"))
            c_now = float(w[-1]["c"])
            if fl is not None:
                ahead = (fl - c_now) * sg  # the flip lies the break's way, within reach
                out["flip_near"] = 0.5 if 0 <= ahead <= 1.0 * atr else (-0.2 if ahead < 0 else 0.0)
            r0, r1 = _f(d_first.get("rr25")), _f(d_last.get("rr25"))
            if r0 is not None and r1 is not None:
                out["rr_chg"] = _clip(math.tanh(sg * (r1 - r0) / 0.5))
        k = _f(lv.get("strike"))
        if chain is not None and k is not None and now is not None:
            try:
                wall = chain.strike_flow(k, "CE" if up else "PE", now)
                if wall["counts"]:
                    out["wall_writers"] = {"COVERING": 1.0, "LONG_UNWINDING": 0.3, "WRITING": -1.0,
                                           "BUYING": 0.3}.get(str(wall["who"]), 0.0)  # fmt: skip
                below = chain.strike_flow(k - chain.step * sg, "PE" if up else "CE", now)
                if below["counts"]:
                    out["puts_below"] = {"WRITING": 1.0, "COVERING": -1.0}.get(str(below["who"]), 0.0)
            except (KeyError, TypeError, ValueError):
                pass
        return out

    def score(self, feats: Mapping[str, float], record: bool = True) -> dict[str, Any]:
        """Combine signed readings into the 0–100 score with the double-counting controls (see the module notes)."""
        if record:
            for k, v in feats.items():
                self.hist[k].append(v)
        fams: dict[str, dict[str, Any]] = {}
        for f in CAPS:
            ks = [k for k in feats if FAMILY_OF.get(k) == f]
            if not ks:
                continue
            wts = {}
            for k in ks:
                ov = sum(abs(r) for j in ks if j != k and (r := _corr(self.hist[k], self.hist[j])) is not None)
                wts[k] = 1.0 / (1.0 + ov)
            s = sum(wts[k] * feats[k] for k in ks) / sum(wts.values())
            fams[f] = {"score": round(s, 3), "features": {k: round(feats[k], 3) for k in ks},
                       "weights": {k: round(wts[k], 2) for k in ks}}  # fmt: skip
        if record:
            for f, x in fams.items():
                self.fam_hist[f].append(x["score"])
        measured = any(len(h) >= CORR_MIN_N for h in self.hist.values())
        tot_w = tot = 0.0
        for f, x in fams.items():
            ov = sum(abs(r) for g in fams if g != f and (r := _corr(self.fam_hist[f], self.fam_hist[g])) is not None)
            wf = CAPS[f] / (1.0 + ov)
            x["weight"] = round(wf, 3)
            tot += wf * x["score"]
            tot_w += wf
        total = tot / tot_w if tot_w else 0.0
        agree = [f for f, x in fams.items() if x["score"] >= AGREE_MIN]
        return {
            "score": round(50 + 50 * total, 1), "families": fams, "agree": agree,
            "eligible": len(agree) >= 3 and bool({"flow", "liquidity"} & set(agree)),
            "overlap_measured": measured,
        }  # fmt: skip
