"""Price × open-interest buildup (owner 2026-12-07 19:26 and brief 2026-12-12 §5.2): futures and option chain.

The four classes (standard F&O practice; Hong & Yogo 2012 show OI changes carry information beyond prices):

  price ↑, OI ↑  LONG_BUILDUP    new longs   — bullish, conviction (fresh positions)
  price ↓, OI ↑  SHORT_BUILDUP   new shorts  — bearish, conviction
  price ↑, OI ↓  SHORT_COVERING  shorts exit — bullish, but closing flow (often short-lived)
  price ↓, OI ↓  LONG_UNWINDING  longs exit  — bearish, closing flow

OBSERVED: the price change and the OI change. INFERRED: who traded — the feed never says (every contract has a
buyer and a seller); every output says so. For options, a strike's own premium and OI give its class: call /
put SHORT_BUILDUP is writing (calls written above = resistance, puts written below = support), LONG_BUILDUP is
buying. The chain summary weights each near-ATM leg by its |ΔOI| into a −1..+1 lean (+ = bullish for Nifty).

Thresholds are provisional (OPEN_VALUES): futures price change ≥ max(``MIN_PTS``, ``ATR_MULT`` × ATR) and OI
change ≥ ``OI_SIG_PCT`` of OI over the window; option legs need both changes non-zero.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["CLASSES", "chain_buildup", "classify", "futures_buildup"]

CLASSES = ("LONG_BUILDUP", "SHORT_BUILDUP", "SHORT_COVERING", "LONG_UNWINDING")
MIN_PTS = 5.0
ATR_MULT = 0.5
OI_SIG_PCT = 0.003
WINDOWS_MIN = (15, 60)
NEAR_ATM = 5
# option leg class → its lean for the index (+ bullish): written calls / bought puts are bearish, etc.
LEG_LEAN = {("CE", "LONG_BUILDUP"): 1.0, ("CE", "SHORT_BUILDUP"): -1.0, ("CE", "SHORT_COVERING"): 0.6,
            ("CE", "LONG_UNWINDING"): -0.4, ("PE", "LONG_BUILDUP"): -1.0, ("PE", "SHORT_BUILDUP"): 1.0,
            ("PE", "SHORT_COVERING"): -0.6, ("PE", "LONG_UNWINDING"): 0.4}  # fmt: skip
NAME = {("CE", "SHORT_BUILDUP"): "call writing", ("PE", "SHORT_BUILDUP"): "put writing",
        ("CE", "LONG_BUILDUP"): "call buying", ("PE", "LONG_BUILDUP"): "put buying",
        ("CE", "SHORT_COVERING"): "call short covering", ("PE", "SHORT_COVERING"): "put short covering",
        ("CE", "LONG_UNWINDING"): "call long unwinding", ("PE", "LONG_UNWINDING"): "put long unwinding"}  # fmt: skip


def classify(dp: float, doi: float) -> str:
    if dp == 0 or doi == 0:
        return "NEUTRAL"
    if dp > 0:
        return "LONG_BUILDUP" if doi > 0 else "SHORT_COVERING"
    return "SHORT_BUILDUP" if doi > 0 else "LONG_UNWINDING"


def futures_buildup(
    closes: Mapping[int, float], ois: Mapping[int, float], atr: float | None, windows: Sequence[int] = WINDOWS_MIN
) -> dict[str, Any]:
    """Nifty futures buildup over each window (minutes) and since the open, from 1-minute candles with OI
    (bar-start ns → close / OI)."""
    ts = sorted(t for t in closes if ois.get(t))
    if len(ts) < 2:
        return {"status": "NO_OI", "note": "futures OI not available yet (candles with oi_flag)"}
    t1 = ts[-1]
    min_pts = max(MIN_PTS, ATR_MULT * float(atr or 0))
    out: dict[str, Any] = {"observed_at": dt.datetime.fromtimestamp(t1 / 1e9, dt.UTC).isoformat(timespec="minutes"),
                           "oi": ois[t1], "label": "INFERRED (observed: price and OI changes)"}  # fmt: skip
    spans = [(f"{w}m", t1 - w * 60 * 10**9) for w in windows] + [("day", ts[0])]
    for name, t0w in spans:
        t0 = next((t for t in ts if t >= t0w), None)
        if t0 is None or t0 == t1:
            continue
        dp = closes[t1] - closes[t0]
        doi = ois[t1] - ois[t0]
        pct = doi / ois[t0] if ois[t0] else 0.0
        sig = abs(dp) >= min_pts and abs(pct) >= OI_SIG_PCT
        out[name] = {"price_change": round(dp, 1), "oi_change": round(doi), "oi_change_pct": round(100 * pct, 2),
                     "class": classify(dp, doi) if sig else "NEUTRAL", "significant": sig}  # fmt: skip
    return out


def chain_buildup(rows: Sequence[Mapping[str, Any]], atm: float | None, step: float = 50.0) -> dict[str, Any]:
    """Near-ATM option legs (± ``NEAR_ATM`` strikes) classified on the day (LTP change × OI change), weighted by
    |ΔOI| into a lean for the index (+ bullish). Inferred positioning, labelled so."""
    if atm is None:
        return {"status": "NO_ATM"}
    legs: list[dict[str, Any]] = []
    num = den = 0.0
    for r in rows:
        try:
            k, dp, doi = float(r["strike"]), float(r.get("ltp_ch")), float(r.get("oi_change"))  # type: ignore[arg-type]
        except (TypeError, ValueError, KeyError):
            continue
        typ = str(r.get("type"))
        if abs(k - atm) > NEAR_ATM * step or typ not in ("CE", "PE"):
            continue
        c = classify(dp, doi)
        if c == "NEUTRAL":
            continue
        lean = LEG_LEAN[(typ, c)]
        num += lean * abs(doi)
        den += abs(doi)
        legs.append({"strike": k, "type": typ, "class": c, "reading": NAME[(typ, c)], "oi_change": doi,
                     "ltp_change": dp})  # fmt: skip
    legs.sort(key=lambda x: -abs(float(x["oi_change"])))
    score = round(num / den, 2) if den else None
    return {
        "lean": score, "bias": None if score is None else "BULLISH" if score >= 0.2 else "BEARISH" if score <= -0.2
        else "MIXED", "top": legs[:6], "legs": len(legs),
        "label": "INFERRED from each leg's LTP and OI change on the day; who traded is not observed",
    }  # fmt: skip
