"""Gamma regime from measured data only (owner 2026-12-14 00:55: "from options data live feed and if required from
historical data calculate gamma regime and use it. Do not use assumptions.").

What a gamma regime IS, observably: when the hedgers who hold the options' gamma are long it, their re-hedging sells
rallies and buys dips — the underlying mean-reverts; short gamma, they chase — moves extend. Nobody publishes who holds
the gamma (Fyers has no dealer-positioning data), so this module does not posit a sign. It measures two things:

1. **Realised gamma** (the effect itself, always measured): over the last ``WINDOW`` closed 1-minute futures bars, the
   variance ratio VR = Var(k-minute log returns, overlapping) / (k · Var(1-minute log returns)), k = 5, and the lag-1
   autocorrelation. VR < 1 = mean reversion (positive-gamma behaviour), VR > 1 = trending (negative-gamma behaviour).
   Scaled against the HISTORICAL distribution of the same statistic (8 years of 1-minute Nifty futures, stored in the
   calibration file by tools/gamma_calibrate.py): r = clip((median − VR) / IQR, −1, 1). No VR history → no realised
   score (UNKNOWN), never a default.
2. **Positioning gamma** (a forecast, from the live option chain): net GEX at the reference price under each sign
   convention the Options desk computes (engine/opt/gex.py: dealers long calls / short puts, dealers short both, the
   short-window OI-flow classification, and today's OI added since the previous session classified by its premium
   move). Each convention is SCORED: every 30 minutes (non-overlapping windows) its sign is recorded and, 30 minutes
   later, compared with the
   realised regime over those 30 minutes (VR below the historical lower tercile = +, above the upper tercile = −, in
   between = not scored). Hits / n per convention persist across sessions (history from the chain recordings, then
   every live / paper session). Weight w_c = |2p̂ − 1| only when the Wilson 95 % interval excludes ½ with n ≥
   ``MIN_SCORED`` (orientation = the side it beats chance on); otherwise 0 — an unproven convention does not count.

Combined: g = (r + Σ w_c · o_c · sign(net_c) · m_c) / (1 + Σ w_c), m_c = |tanh((ref − flip_c)/(0.5 R))| (1 with no
flip in the scan), R = the India VIX expected range. POSITIVE ≥ +0.2, NEGATIVE ≤ −0.2, else NEUTRAL; UNKNOWN when
neither part is measurable. GEX walls are used only when the convention they are computed under (dealers long calls /
short puts) has evidence with positive orientation.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import itertools
import json
import math
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = ["GammaCalibration", "combine", "realized", "variance_ratio", "wilson"]

WINDOW = 60  # closed 1-minute bars for the realised statistic
K = 5
MIN_BARS = 30
HORIZON_SEC = 1800
# one scored sample per non-overlapping 30-minute window: overlapping windows (e.g. every 5 min) are not independent
# observations and would overstate the evidence (a first calibration at 5-minute spacing did exactly that)
SAMPLE_EVERY_SEC = HORIZON_SEC
MIN_SCORED = 30
BAND = 0.2
WALL_CONVENTION = "DEALER_LONG_CALLS_SHORT_PUTS"


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def variance_ratio(closes: Sequence[float], k: int = K) -> tuple[float | None, float | None]:
    """(VR(k), lag-1 autocorrelation) of log returns; None when too short or flat."""
    c = [x for x in closes if x and x > 0]
    if len(c) < max(MIN_BARS, 3 * k):
        return None, None
    r1 = [math.log(b / a) for a, b in itertools.pairwise(c)]
    n = len(r1)
    m1 = sum(r1) / n
    v1 = sum((x - m1) ** 2 for x in r1) / (n - 1)
    if v1 <= 0:
        return None, None
    rk = [math.log(c[i + k] / c[i]) for i in range(len(c) - k)]
    mk = sum(rk) / len(rk)
    vk = sum((x - mk) ** 2 for x in rk) / (len(rk) - 1)
    cov = sum((r1[i] - m1) * (r1[i + 1] - m1) for i in range(n - 1)) / (n - 1)
    return vk / (k * v1), cov / v1


def _closes(bars: Sequence[Mapping[str, Any]], end: dt.datetime | None = None,
            start: dt.datetime | None = None) -> list[float]:  # fmt: skip
    out = []
    for b in bars:
        if b.get("forming"):
            continue
        try:
            t = dt.datetime.fromisoformat(str(b.get("t")))
        except ValueError:
            continue
        if (end is not None and t >= end) or (start is not None and t < start):
            continue
        c = _f(b.get("c"))
        if c is not None:
            out.append(c)
    return out


def realized(bars: Sequence[Mapping[str, Any]], hist: Mapping[str, Any] | None,
             now: dt.datetime | None = None) -> dict[str, Any]:  # fmt: skip
    closes = _closes(bars, end=now)[-WINDOW:]
    vr, ac1 = variance_ratio(closes)
    out: dict[str, Any] = {"vr": None if vr is None else round(vr, 3), "ac1": None if ac1 is None else round(ac1, 3),
                           "bars": len(closes), "score": None}  # fmt: skip
    if vr is None or not hist or not hist.get("iqr"):
        out["why"] = "too few closed 1-minute bars" if vr is None else "no historical VR distribution"
        return out
    out["score"] = round(max(-1.0, min(1.0, (float(hist["median"]) - vr) / float(hist["iqr"]))), 3)
    out["label"] = ("MEAN_REVERTING" if vr <= float(hist["p33"]) else "TRENDING" if vr >= float(hist["p67"])
                    else "MIXED")  # fmt: skip
    return out


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 1.0
    p = hits / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h


class GammaCalibration:
    """Historical VR distribution + per-convention sign scores, persisted as JSON; online scoring of live samples."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        # conventions = live / paper / replay scoring; conventions_history = tools/gamma_calibrate.py over recorded
        # sessions not scored live (``live_days``), replaced on every run — so no session is counted twice
        self.d: dict[str, Any] = {"vr": None, "conventions": {}, "conventions_history": {}, "history_days": [],
                                  "live_days": [], "pending": [], "updated": None}  # fmt: skip
        if path is not None and path.exists():
            with contextlib.suppress(OSError, ValueError):
                self.d.update(json.loads(path.read_text()))
        self.last_sample: float | None = None
        self.dirty = False

    def weights(self) -> dict[str, dict[str, Any]]:
        out = {}
        live, hist = self.d.get("conventions") or {}, self.d.get("conventions_history") or {}
        for c in sorted(set(live) | set(hist)):
            a, b = live.get(c) or {}, hist.get(c) or {}
            n = int(a.get("n") or 0) + int(b.get("n") or 0)
            h = int(a.get("hits") or 0) + int(b.get("hits") or 0)
            lo, hi = wilson(h, n)
            p = h / n if n else None
            if n >= MIN_SCORED and lo > 0.5:
                w, o, ev = 2 * (p or 0) - 1, 1.0, "BEATS_CHANCE"
            elif n >= MIN_SCORED and hi < 0.5:
                w, o, ev = 1 - 2 * (p or 0), -1.0, "INVERSELY_PREDICTIVE"
            else:
                w, o, ev = 0.0, 1.0, "INSUFFICIENT_EVIDENCE" if n < MIN_SCORED else "NOT_BETTER_THAN_CHANCE"
            out[c] = {"n": n, "hit_rate": None if p is None else round(p, 3), "ci95": [round(lo, 3), round(hi, 3)],
                      "weight": round(w, 3), "orientation": o, "evidence": ev}  # fmt: skip
        return out

    def score(self, conv: str, sign: float, regime_sign: float) -> None:
        st = self.d.setdefault("conventions", {}).setdefault(conv, {"n": 0, "hits": 0})
        st["n"] = int(st["n"]) + 1
        st["hits"] = int(st["hits"]) + (1 if sign == regime_sign else 0)
        self.dirty = True

    def regime_sign(self, vr: float | None) -> float | None:
        hist = self.d.get("vr") or {}
        if vr is None or not hist:
            return None
        return 1.0 if vr <= float(hist["p33"]) else -1.0 if vr >= float(hist["p67"]) else None

    def observe(self, now: dt.datetime, nets: Mapping[str, Any], bars: Sequence[Mapping[str, Any]]) -> None:
        """Online scoring (live / paper / replay): a sample of every convention's sign every 30 minutes
        (non-overlapping windows), resolved 30 minutes later against the realised VR of that window."""
        ts = now.timestamp()
        if self.last_sample is None or ts - self.last_sample >= SAMPLE_EVERY_SEC:
            signs = {c: (1.0 if v > 0 else -1.0) for c, v in nets.items() if _f(v) not in (None, 0.0)}
            if signs:
                self.d.setdefault("pending", []).append({"t": now.isoformat(timespec="seconds"), "signs": signs})
                self.last_sample, self.dirty = ts, True
        keep = []
        for p in self.d.get("pending") or []:
            t0 = dt.datetime.fromisoformat(p["t"])
            if t0.date() != now.date():
                continue  # a window never spans sessions
            if ts - t0.timestamp() < HORIZON_SEC:
                keep.append(p)
                continue
            vr, _ = variance_ratio(_closes(bars, start=t0, end=t0 + dt.timedelta(seconds=HORIZON_SEC)))
            rs = self.regime_sign(vr)
            if rs is not None:
                for c, s in p["signs"].items():
                    self.score(c, float(s), rs)
                day = t0.date().isoformat()
                if day not in self.d.setdefault("live_days", []):
                    self.d["live_days"].append(day)
            self.dirty = True
        self.d["pending"] = keep

    def save(self) -> None:
        if self.path is None or not self.dirty:
            return
        self.d["updated"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, indent=1))
        os.replace(tmp, self.path)
        self.dirty = False


def combine(  # noqa: PLR0917
    gamma: Mapping[str, Any] | None, bars: Sequence[Mapping[str, Any]], calib: GammaCalibration,
            ref: float | None, range_pts: float | None, now: dt.datetime | None = None) -> dict[str, Any]:  # fmt: skip
    """The gamma regime the trading decisions use (see the module docstring)."""
    rz = realized(bars, calib.d.get("vr"), now)
    g = gamma or {}
    nets, flips = g.get("net_gex") or {}, g.get("flip_level") or {}
    flags = [f for f in g.get("flags") or [] if f in ("GEX_OI_STALE", "OI_UNIT_UNVERIFIED")]
    ws = calib.weights()
    scale = 0.5 * range_pts if range_pts and range_pts > 0 else None
    parts, num, den = [], 0.0, 0.0
    if rz["score"] is not None:
        num, den = float(rz["score"]), 1.0
    for c, net in nets.items():
        w = ws.get(c) or {"weight": 0.0, "orientation": 1.0, "evidence": "INSUFFICIENT_EVIDENCE", "n": 0}
        nv = _f(net)
        used = bool(w["weight"] > 0 and nv not in (None, 0.0) and ref is not None and scale and not flags)
        m = None
        if used and nv is not None and ref is not None and scale:
            fl = _f(flips.get(c))
            m = 1.0 if fl is None else abs(math.tanh((float(ref) - fl) / float(scale)))
            gc = float(w["orientation"]) * math.copysign(1.0, float(nv)) * m
            num += float(w["weight"]) * gc
            den += float(w["weight"])
        parts.append({"convention": c, "net_gex": nv, "flip": _f(flips.get(c)), "used": used, **w})
    gv = None if den == 0 else num / den
    reg = "UNKNOWN" if gv is None else "POSITIVE" if gv >= BAND else "NEGATIVE" if gv <= -BAND else "NEUTRAL"
    wall_ok = (ws.get(WALL_CONVENTION) or {}).get("weight", 0) > 0 and (ws.get(WALL_CONVENTION) or {}).get(
        "orientation") == 1.0  # fmt: skip
    return {"g": None if gv is None else round(gv, 3), "regime": reg, "realized": rz, "conventions": parts,
            "flip": _f(flips.get(WALL_CONVENTION)) if wall_ok else None, "ref": ref,
            "call_wall": _f(g.get("call_wall")) if wall_ok else None,
            "put_wall": _f(g.get("put_wall")) if wall_ok else None, "flags": flags,
            "basis_of_regime": "realised" + (" + positioning" if den > (1.0 if rz["score"] is not None else 0.0)
                                             else "")}  # fmt: skip
