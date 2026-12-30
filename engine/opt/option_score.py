"""Choosing the call and the put to buy from the option chain and its greeks together (owner 2026-12-25 12:08: "select
the best option based on option chain and greeks analysis and not select CE and PE randomly").

Every contract of one side with a two-sided quote, |Δ| in ``DELTA_BAND``, a spread of at most ``MAX_SPREAD`` of the
mid and open interest is valued for a favourable move of ``move`` points of the underlying over ``hold_days`` days,
from its own greeks (second order, with time decay):

    gain = |Δ|·M + ½·Γ·M² + Θ·h          (the premium change if the underlying moves M the right way)
    loss = −|Δ|·M + ½·Γ·M² + Θ·h         (the same move the wrong way; negative)

bought at the ask. The score is the gain per rupee of premium, ``gain / ask``, scaled down for

* the spread (round trip cost): × (1 − 2 · spread / mid),
* thin liquidity: × 0.85 below the side's median OI, × 0.9 below its median volume,
* a rich IV: × 0.85 when the IV is more than ``RICH_IV`` × the at-the-money IV,

so a contract wins by paying the most for the move per rupee after costs, not by a delta band and the tightest
spread alone. Each result carries the numbers behind its rank (gain, loss, payoff ratio, the penalties) as its reason.

``rank="fast"`` (owner 2026-12-25 12:52, after LT: the 29-Dec 4300 PE that went +78 % on 24 Dec was right, the
cheap January 4200 that barely moved was wrong — "we need the option with more liquidity that moves quickly in any
direction"; owner 2026-12-30 20:37: strikes that move quickly from gamma, IV and the greeks, with heavy volume):

    speed    = (|Δ|·M + ½·Γ·M²) / M                      (the effective delta over the move, gamma included)
    pace     = 0.6 + 0.4 · pct / the best pct of the side  (pct = (|Δ|·M + ½·Γ·M²) / ask: how far the premium moves
                                                            in % — gamma-rich at-the-money strikes lead)
    activity = 0.3 + 0.7 · √(volume / the side's top volume), × 0.85 below the side's median OI
    decay    = max(0.2, 1 − |Θ|·h / ask)                  (the share of the premium time costs over the hold)
    score    = speed × pace × activity × decay × (1 − 2 · spread / mid) × (0.85 if rich IV)

inside |Δ| ``FAST_DELTA_BAND``, a spread of at most ``FAST_MAX_SPREAD`` and a day's volume of at least
``FAST_MIN_VOL_FRAC`` of the side's most traded contract: at-the-money to in-the-money, heavily traded contracts,
not cheap out-of-the-money or idle ones. Each result also reports the strike's gamma exposure (Γ × OI, as a share
of the side's) and how much of the move gamma adds (convexity). Gamma exposure is shown, not scored: who is short
that gamma (dealers or buyers) is not in the data, and dealer-long gamma pins price rather than speeding it up.
Analysis for paper trading only.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

DELTA_BAND = (0.30, 0.70)
MAX_SPREAD = 0.05
FAST_DELTA_BAND = (0.45, 0.85)
FAST_MAX_SPREAD = 0.08  # stock options close 5–7 % wide (LT 24 Dec); the spread still scales the score
FAST_MIN_VOL_FRAC = 0.10  # of the side's most traded contract today (owner 2026-12-30: heavy volume)
RICH_IV = 1.2


def _f(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _iv_pct(v: Any) -> float | None:
    x = _f(v)
    if x is None or x <= 0:
        return None
    return x * 100 if x <= 3 else x  # Fyers sends %, some feeds a fraction


def atm_iv(rows: Sequence[Mapping[str, Any]], spot: float) -> float | None:
    """The at-the-money IV (%): the mean IV of the strike nearest the spot (both sides when quoted)."""
    with_iv = [r for r in rows if _iv_pct(r.get("iv")) is not None and _f(r.get("strike")) is not None]
    if not with_iv:
        return None
    k = min({float(r["strike"]) for r in with_iv}, key=lambda s: abs(s - spot))
    ivs = [v for r in with_iv if float(r["strike"]) == k and (v := _iv_pct(r.get("iv"))) is not None]
    return statistics.fmean(ivs) if ivs else None


def positioning(ltp_ch: Any, oi_ch: Any) -> str | None:
    """Price × OI on the day: long build-up, short build-up, short covering or long unwinding."""
    dp, doi = _f(ltp_ch), _f(oi_ch)
    if not dp or not doi:
        return None
    return ("LONG BUILDUP" if dp > 0 and doi > 0 else "SHORT BUILDUP" if dp < 0 < doi
            else "SHORT COVERING" if dp > 0 > doi else "LONG UNWINDING")  # fmt: skip


def score_options(
    rows: Sequence[Mapping[str, Any]], kind: str, spot: float, move: float, hold_days: float, *,
    delta_band: tuple[float, float] | None = None, max_spread: float | None = None, atm: float | None = None,
    rank: str = "value", min_vol_frac: float | None = None,
) -> list[dict[str, Any]]:  # fmt: skip
    """The side's contracts ranked best first. ``rows``: chain legs with type (CE / PE), strike, bid, ask, ltp,
    delta, gamma, theta (per day), vega, iv, oi, oi_change, volume and optionally ltp_ch, symbol."""
    fast = rank == "fast"
    band = delta_band or (FAST_DELTA_BAND if fast else DELTA_BAND)
    max_sp = max_spread if max_spread is not None else FAST_MAX_SPREAD if fast else MAX_SPREAD
    legs = [r for r in rows if str(r.get("type")) == kind]
    if not legs or spot <= 0 or move <= 0:
        return []
    atm = atm if atm is not None else atm_iv(rows, spot)
    ois = [x for r in legs if (x := _f(r.get("oi"))) is not None and x > 0]
    vols = [x for r in legs if (x := _f(r.get("volume"))) is not None and x > 0]
    oi_med = statistics.median(ois) if ois else 0.0
    vol_med = statistics.median(vols) if vols else 0.0
    vol_top = max(vols) if vols else 0.0
    min_vol = (FAST_MIN_VOL_FRAC if min_vol_frac is None else min_vol_frac) * vol_top if fast else 0.0
    gex = {id(r): (_f(r.get("gamma")) or 0.0) * (_f(r.get("oi")) or 0.0) for r in legs}
    gex_tot = sum(gex.values())
    pcts: dict[int, float] = {}  # the premium's % move per candidate, for the pace factor
    for r in legs:
        d0, a0, b0 = _f(r.get("delta")), _f(r.get("ask")), _f(r.get("bid"))
        if d0 is None or a0 is None or b0 is None or a0 <= b0 or b0 <= 0 or not band[0] <= abs(d0) <= band[1]:
            continue
        pcts[id(r)] = (abs(d0) * move + 0.5 * (_f(r.get("gamma")) or 0.0) * move * move) / a0
    pct_top = max(pcts.values()) if pcts else 0.0
    out: list[dict[str, Any]] = []
    for r in legs:
        d, g, th = _f(r.get("delta")), _f(r.get("gamma")) or 0.0, _f(r.get("theta"))
        b, a = _f(r.get("bid")), _f(r.get("ask"))
        oi, vol = _f(r.get("oi")) or 0.0, _f(r.get("volume")) or 0.0
        if d is None or b is None or a is None or b <= 0 or a <= b or oi <= 0:
            continue
        if not band[0] <= abs(d) <= band[1]:
            continue
        mid = (a + b) / 2
        spread = (a - b) / mid
        if spread > max_sp or (fast and vol < min_vol):
            continue
        decay = (th or 0.0) * hold_days
        gain = abs(d) * move + 0.5 * g * move * move + decay
        loss = -abs(d) * move + 0.5 * g * move * move + decay
        iv = _iv_pct(r.get("iv"))
        rich = atm is not None and iv is not None and iv > RICH_IV * atm
        if fast:
            speed = (abs(d) * move + 0.5 * g * move * move) / move
            pace = 0.6 + 0.4 * pcts[id(r)] / pct_top if pct_top > 0 else 0.6
            activity = 0.3 + 0.7 * math.sqrt(vol / vol_top) if vol_top > 0 else 0.3
            dec = max(0.2, 1 - abs(th or 0.0) * hold_days / a)
            factors = {"speed": round(speed, 3), "pace": round(pace, 3), "activity": round(activity, 3),
                       "decay": round(dec, 3),
                       "spread": round(1 - 2 * spread, 3), "oi": 0.85 if oi < oi_med else 1.0,
                       "iv": 0.85 if rich else 1.0}  # fmt: skip
            score = math.prod(factors.values())
        else:
            factors = {"spread": round(1 - 2 * spread, 3), "oi": 0.85 if oi < oi_med else 1.0,
                       "volume": 0.9 if vol < vol_med else 1.0, "iv": 0.85 if rich else 1.0}  # fmt: skip
            score = gain / a * math.prod(factors.values())
        pos = positioning(r.get("ltp_ch"), r.get("oi_change"))
        why = (
            (
                f"follows {factors['speed'] * 100:.0f}% of the move (gamma adds "
                f"{0.5 * g * move * move / max(abs(d) * move, 1e-9) * 100:.0f}%), premium "
                f"{(abs(d) * move + 0.5 * g * move * move) / a * 100:+.0f}% for it, volume {vol:,.0f} "
                f"({vol / vol_top * 100 if vol_top else 0:.0f}% of the most traded {kind}), time costs "
                f"{(1 - factors['decay']) * 100:.0f}% of the premium over {hold_days:g} d; "
                if fast
                else ""
            )
            + f"for a {move:.1f}-pt move in {hold_days:g} d: +{gain:.2f} vs {loss:.2f} on {a:.2f} paid "
            f"({gain / a * 100:+.0f}% / {loss / a * 100:+.0f}%); Δ {d:.2f} Γ {g:.4f} "
            f"Θ {th if th is not None else 0:.2f}/d; spread {spread * 100:.1f}%"
            + (f"; IV {iv:.1f}% vs ATM {atm:.1f}%" if iv is not None and atm is not None else "")
            + ("; rich IV" if rich else "")
            + ("; OI below the median" if oi < oi_med else "")
            + (
                f"; gamma exposure (Γ×OI) {gex[id(r)] / gex_tot * 100:.0f}% of the side's"
                if fast and gex_tot > 0
                else ""
            )
        )
        out.append({
            "type": kind, "symbol": r.get("symbol"), "strike": _f(r.get("strike")), "expiry": r.get("expiry"),
            "ltp": _f(r.get("ltp")), "bid": b, "ask": a, "spread": round(a - b, 2),
            "spread_pct": round(spread * 100, 2),
            "delta": d, "gamma": _f(r.get("gamma")), "theta": th, "vega": _f(r.get("vega")), "iv": iv, "atm_iv": atm,
            "oi": oi, "oi_change": _f(r.get("oi_change")), "volume": vol, "positioning_today": pos,
            "liquidity": "GOOD" if spread <= 0.01 else "FAIR" if spread <= 0.02 else "THIN",
            "gain": round(gain, 2), "loss": round(loss, 2),
            "payoff": None if loss >= 0 else round(gain / -loss, 2), "return_pct": round(gain / a * 100, 1),
            "score": round(score, 4), "factors": factors, "reason": why,
            "gex_share": round(gex[id(r)] / gex_tot, 3) if gex_tot > 0 else None,
            "convexity": round(0.5 * g * move * move / (abs(d) * move), 3),
        })  # fmt: skip
    out.sort(key=lambda x: -x["score"])
    return out
