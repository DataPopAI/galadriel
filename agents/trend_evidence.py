"""Live evidence for the trend read: the FULL option chain since the open and the order flow (owner 2026-12-15 11:25:
"should we use live options chain overall analysis of full options chain throughout the day from start of trading
day as well to support the evidence of trend being (up / balance / down)? … Should we leave orderflow out?").

Both are used, as EVIDENCE whose weight is EARNED on live data (neither has intraday history before Dec 2026, so
neither can be fitted on the 8-year archive like the price read):

CHAIN SCORE ∈ [−1, +1] (+ = bullish), from the Options desk's full-chain OI analysis (engine/opt/oi_analysis.py, every
strike of the trade expiry, refreshed with NSE's ~1-minute OI batches), the mean of the available parts:
  * since_open   (put OI added − call OI added since the open) / (|put| + |call|): fresh put writing below = support,
                 fresh call writing above = resistance — the day's positioning from the first snapshot;
  * pcr_open     the PCR (OI) change since the open / 0.20;
  * lean_15m     the positioning lean over the 15-minute window (each strike's premium × OI class, |ΔOI|-weighted);
  * walls        the call and put OI centroids' 15-minute shift (writers moving their strikes up = bullish) in
                 strike steps / 2;
  * assessment   the analysis' own overall reading: bullish +1, bearish −1, neutral / mixed 0;
  * nwb          net writer bias (engine/opt/writers.py), when fitted;
  * fut_oi       the 15-minute futures price × OI buildup class (long buildup +1, short covering +0.5, …).
FLOW SCORE ∈ [−1, +1], from the Orderbook desk: order-flow imbalance (Cont, Kukanov & Stoikov 2014; tanh of OFI over
the session's median |OFI|), the last minutes' delta share, the 60-second executed flow imbalance and the CVD slope.

WEIGHT κ ∈ [0, 1] per stream (a tempering exponent on its likelihood in the trend filter — κ = 0 ignores it):
  fewer than KAPPA_MIN_SESSIONS scored sessions → KAPPA_START (a small fixed influence while the evidence is collected);
  after that κ = clip((hit₁₅ − 0.5) / KAPPA_FULL_EDGE, 0, 1) × n / (n + KAPPA_SHRINK_N): a stream that calls the next
  15 minutes no better than a coin gets weight 0, one that is right 58 % of the time gets full weight once enough
  sessions back it. hit₁₅ is measured every minute by agents/options_score.py (galadriel.options_call_scores).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["KAPPA_START", "chain_score", "flow_score", "kappa", "kappas_from_rows"]

KAPPA_START = 0.25
KAPPA_MIN_SESSIONS = 10
KAPPA_FULL_EDGE = 0.08
KAPPA_SHRINK_N = 20.0
CALL_MIN = 0.15  # |score| from which a stream's minute counts as a call when it is scored
FUT_OI = {"LONG_BUILDUP": 1.0, "SHORT_COVERING": 0.5, "LONG_UNWINDING": -0.5, "SHORT_BUILDUP": -1.0}


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


def chain_score(view: Mapping[str, Any], step: float = 50.0) -> dict[str, Any]:
    o = view.get("options") or {}
    desk = o.get("desk") or {}
    oa = desk.get("oi_analysis") or {}
    ch = oa.get("chain") or {}
    parts: dict[str, float | None] = {}
    if oa.get("status") == "OK":
        ce, pe = _f(ch.get("ce_d_oi_open")), _f(ch.get("pe_d_oi_open"))
        if ce is not None and pe is not None and (abs(ce) + abs(pe)) > 0:
            parts["since_open"] = _clip((pe - ce) / (abs(pe) + abs(ce)))
        pc = _f(ch.get("pcr_change_open"))
        parts["pcr_open"] = None if pc is None else _clip(pc / 0.20)
        ln = _f(ch.get("positioning_lean"))
        parts["lean_15m"] = None if ln is None else _clip(ln)
        mig = ch.get("migration") or {}
        shifts = [
            _f(v.get(k)) for v in mig.values() if isinstance(v, Mapping) for k in v if str(k).startswith("shift_")
        ]
        sh = [x for x in shifts if x is not None]
        parts["walls"] = None if not sh else _clip(sum(sh) / len(sh) / (2 * step))
        ov = str((oa.get("assessment") or {}).get("overall") or "")
        parts["assessment"] = 1.0 if ov.startswith("BULLISH") else -1.0 if ov.startswith("BEARISH") else (
            0.0 if ov in ("NEUTRAL_POSITIONING", "MIXED_POSITIONING") else None)  # fmt: skip
    nwb = _f((desk.get("writers") or {}).get("nwb"))
    parts["nwb"] = None if nwb is None else _clip(nwb)
    fb = (view.get("fut_buildup") or {}).get("15m") or {}
    parts["fut_oi"] = FUT_OI.get(str(fb.get("class"))) if fb.get("significant") else (0.0 if fb else None)
    vals = [v for v in parts.values() if v is not None]
    return {"score": None if not vals else round(sum(vals) / len(vals), 3), "parts": parts, "n": len(vals),
            "status": oa.get("status") or "NO_DATA"}  # fmt: skip


def flow_score(view: Mapping[str, Any], immediate_parts: Mapping[str, Any] | None) -> dict[str, Any]:
    ob = view.get("orderbook") or {}
    raw = ob.get("imbalance")
    imb: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    ip = immediate_parts or {}
    cs = _f((ob.get("cvd") or {}).get("slope"))
    parts = {
        "ofi": _f(ip.get("ofi")),
        "delta_share": None if _f(ip.get("delta")) is None else _clip(float(ip["delta"])),
        "flow_fi_60s": None if _f(imb.get("flow_FI_60s")) is None else _clip(float(imb["flow_FI_60s"])),
        "cvd_slope": None if cs is None else (math.copysign(1.0, cs) if cs else 0.0),
    }
    vals = [v for v in parts.values() if v is not None]
    return {"score": None if not vals else round(sum(vals) / len(vals), 3), "parts": parts, "n": len(vals)}


def kappa(hit_rate: float | None, sessions: int) -> float:
    """The stream's weight from its measured 15-minute hit rate over ``sessions`` scored sessions."""
    if sessions < KAPPA_MIN_SESSIONS or hit_rate is None:
        return KAPPA_START
    edge = max(0.0, min(1.0, (hit_rate - 0.5) / KAPPA_FULL_EDGE))
    return round(edge * sessions / (sessions + KAPPA_SHRINK_N), 3)


def kappas_from_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """κ for the chain and the flow stream from scored minutes (galadriel.options_call_scores rows: ``features``
    carrying ``chain_score`` / ``flow_score``, and ``ret_15_pts``)."""
    out: dict[str, dict[str, Any]] = {}
    for name in ("chain_score", "flow_score"):
        hits: list[bool] = []
        days: set[str] = set()
        for r in rows:
            v = _f((r.get("features") or {}).get(name))
            ret = _f(r.get("ret_15_pts"))
            if v is None or ret is None or ret == 0 or abs(v) < CALL_MIN:
                continue
            hits.append((ret > 0) == (v > 0))
            days.add(str(r.get("session_date")))
        h = sum(hits) / len(hits) if hits else None
        out[name.replace("_score", "")] = {"kappa": kappa(h, len(days)), "hit_rate_15": None if h is None
                                           else round(h, 3), "calls": len(hits), "sessions": len(days)}  # fmt: skip
    return out
