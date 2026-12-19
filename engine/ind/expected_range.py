"""Expected range of the day: calibrated high-of-day / low-of-day bands (owner 2026-12-19 20:03; research in the
project doc claude/EXPECTED_RANGE_RESEARCH.md).

σ_day (a fraction of price) = India VIX at the open / 100 / 19.105 (√365 — the VIX is an annualised 30-calendar-day
figure); fallback: the previous close's ATM IV / √365. Over 1,982 sessions (2018-11 → 2026-12) the futures' move from
the open in units of open × σ_day was (VIX): up p50 0.49 / p80 0.96 / p90 1.26, down p50 0.51 / p80 1.05 / p90 1.43,
range p50 1.15 / p80 1.62 / p90 1.98 — the default table below; ``tools/expected_range_calib.py`` recomputes it after
every session into ``<state>/expected_range_calib.json`` together with the CONDITIONAL table used through the day:
for a time-of-day bucket and the range used so far u = (H − L) / (open × σ), the share of sessions whose final high
(low) was already in, and the quantiles of the further extension beyond the current high (low).

Display only: bands and probabilities, not orders.
"""

from __future__ import annotations

import json
import math
import statistics
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = ["DEFAULT", "U_EDGES", "bands", "calibrate_rows", "load_calib", "sigma_of"]

VIX_DAYS = 19.105  # √365
U_EDGES = (0.0, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 99.0)
CHECK_MIN = tuple(range(30, 346, 15))  # minutes after 09:15: 09:45 … 15:00
DEFAULT: dict[str, Any] = {
    "vix": {"up": {"p50": 0.49, "p80": 0.96, "p90": 1.26}, "down": {"p50": 0.51, "p80": 1.05, "p90": 1.43},
            "range": {"p50": 1.15, "p80": 1.62, "p90": 1.98}, "n": 1982},
    "iv": {"up": {"p50": 0.54, "p80": 1.05, "p90": 1.41}, "down": {"p50": 0.56, "p80": 1.16, "p90": 1.64},
           "range": {"p50": 1.27, "p80": 1.80, "p90": 2.23}, "n": 1940},
    "conditional": {},
    "source": "default table (8-year calibration 2026-12-19)",
}  # fmt: skip


def sigma_of(vix_open: float | None, prev_atm_iv: float | None) -> tuple[float | None, str | None]:
    """(σ_day as a fraction, which table): VIX at the open first, the previous close's ATM IV otherwise."""
    if vix_open is not None and vix_open > 0:
        return vix_open / 100.0 / VIX_DAYS, "vix"
    if prev_atm_iv is not None and prev_atm_iv > 0:
        iv = prev_atm_iv / 100.0 if prev_atm_iv > 1 else prev_atm_iv
        return iv / math.sqrt(365.0), "iv"
    return None, None


def _q(xs: Sequence[float], p: float) -> float:
    s = sorted(xs)
    return s[int(p * (len(s) - 1))]


def _u_bucket(u: float) -> int:
    for i in range(len(U_EDGES) - 1):
        if U_EDGES[i] <= u < U_EDGES[i + 1]:
            return i
    return len(U_EDGES) - 2


def calibrate_rows(sessions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """sessions: {"o", "sig_vix", "sig_iv", "bars": [(minute_after_0915, h, l), …]} → the calibration table."""
    out: dict[str, Any] = {"source": f"{len(sessions)} sessions"}
    for key in ("vix", "iv"):
        up, dn, rg = [], [], []
        for s in sessions:
            sig = s.get(f"sig_{key}")
            if not sig or not s["bars"]:
                continue
            e = float(s["o"]) * float(sig)
            h = max(b[1] for b in s["bars"])
            lo = min(b[2] for b in s["bars"])
            up.append((h - s["o"]) / e)
            dn.append((s["o"] - lo) / e)
            rg.append((h - lo) / e)
        if len(rg) >= 50:
            out[key] = {name: {f"p{int(p * 100)}": round(_q(xs, p), 3) for p in (0.5, 0.8, 0.9)}
                        for name, xs in (("up", up), ("down", dn), ("range", rg))} | {"n": len(rg)}  # fmt: skip
    cond: dict[str, dict[str, list[float]]] = {}
    for s in sessions:
        sig = s.get("sig_vix") or s.get("sig_iv")
        if not sig or not s["bars"]:
            continue
        e = float(s["o"]) * float(sig)
        hf = max(b[1] for b in s["bars"])
        lf = min(b[2] for b in s["bars"])
        for cm in CHECK_MIN:
            seen = [b for b in s["bars"] if b[0] < cm]
            if not seen:
                continue
            h = max(b[1] for b in seen)
            lo = min(b[2] for b in seen)
            k = f"{cm}:{_u_bucket((h - lo) / e)}"
            d = cond.setdefault(k, {"hi_in": [], "lo_in": [], "ext_up": [], "ext_dn": []})
            d["hi_in"].append(1.0 if hf - h <= 0.5 else 0.0)
            d["lo_in"].append(1.0 if lo - lf <= 0.5 else 0.0)
            d["ext_up"].append((hf - h) / e)
            d["ext_dn"].append((lo - lf) / e)
    out["conditional"] = {
        k: {"n": len(d["hi_in"]), "p_high_in": round(statistics.fmean(d["hi_in"]), 3),
            "p_low_in": round(statistics.fmean(d["lo_in"]), 3),
            "ext_up": {"p50": round(_q(d["ext_up"], 0.5), 3), "p80": round(_q(d["ext_up"], 0.8), 3)},
            "ext_dn": {"p50": round(_q(d["ext_dn"], 0.5), 3), "p80": round(_q(d["ext_dn"], 0.8), 3)}}
        for k, d in cond.items() if len(d["hi_in"]) >= 20
    }  # fmt: skip
    return out


def load_calib(path: Path) -> dict[str, Any]:
    """The calibration file, merged over the default table (missing parts keep the defaults)."""
    try:
        body = json.loads(path.read_text())
        return {**DEFAULT, **{k: v for k, v in body.items() if v}}
    except (OSError, ValueError):
        return dict(DEFAULT)


def bands(  # noqa: PLR0917
    o: float | None,
    sig: float | None,
    table: str | None,
    calib: Mapping[str, Any],
    h: float | None = None,
    lo: float | None = None,
    minute: int | None = None,
) -> dict[str, Any] | None:
    """The day's bands from the open (p50 / p80 / p90 up and down) and, when the session's high / low so far and the
    minute after 09:15 are given, the live projection: probability that the high (low) is already in and the projected
    high (low) at the p50 / p80 extension for that time and range used."""
    if o is None or sig is None or table is None:
        return None
    t = calib.get(table) or DEFAULT[table]
    e = o * sig
    out: dict[str, Any] = {
        "open": round(o, 1), "sigma_pct": round(sig * 100, 3), "sigma_pts": round(e, 1), "source": table,
        "up": {p: round(o + float(t["up"][p]) * e, 1) for p in ("p50", "p80", "p90")},
        "down": {p: round(o - float(t["down"][p]) * e, 1) for p in ("p50", "p80", "p90")},
        "range_pts": {p: round(float(t["range"][p]) * e, 1) for p in ("p50", "p80", "p90")},
    }  # fmt: skip
    if h is None or lo is None or minute is None or e <= 0:
        return out
    u = (h - lo) / e
    cm = max([c for c in CHECK_MIN if c <= minute] or [CHECK_MIN[0]])
    c = (calib.get("conditional") or {}).get(f"{cm}:{_u_bucket(u)}")
    live: dict[str, Any] = {"high": round(h, 1), "low": round(lo, 1), "range_used": round(u, 2), "minute": minute}
    if c:
        live |= {
            "p_high_in": c["p_high_in"], "p_low_in": c["p_low_in"], "n": c["n"],
            "proj_high": {p: round(h + float(c["ext_up"][p]) * e, 1) for p in ("p50", "p80")},
            "proj_low": {p: round(lo - float(c["ext_dn"][p]) * e, 1) for p in ("p50", "p80")},
        }  # fmt: skip
    else:  # no conditional table yet: the range quantiles from the other extreme
        live |= {"proj_high": {p: round(max(h, lo + float(t["range"][p]) * e), 1) for p in ("p50", "p80")},
                 "proj_low": {p: round(min(lo, h - float(t["range"][p]) * e), 1) for p in ("p50", "p80")}}  # fmt: skip
    out["live"] = live
    return out
