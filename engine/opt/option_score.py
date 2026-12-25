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
direction"): gain per rupee favours cheap contracts, so the fast rank scores how much of the underlying's move the
premium follows and how liquid the contract is, with time decay as the cost:

    speed    = (|Δ|·M + ½·Γ·M²) / M                      (the effective delta over the move)
    liquid   = 0.4 + 0.6 · √(volume / the side's top volume), × 0.85 below the side's median OI
    decay    = max(0.2, 1 − |Θ|·h / ask)                  (the share of the premium time costs over the hold)
    score    = speed × liquid × decay × (1 − 2 · spread / mid) × (0.85 if rich IV)

inside |Δ| ``FAST_DELTA_BAND`` and a spread of at most ``FAST_MAX_SPREAD``: at-the-money to in-the-money, traded
contracts, not cheap out-of-the-money ones. Analysis for paper trading only.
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
    rank: str = "value",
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
        if spread > max_sp:
            continue
        decay = (th or 0.0) * hold_days
        gain = abs(d) * move + 0.5 * g * move * move + decay
        loss = -abs(d) * move + 0.5 * g * move * move + decay
        iv = _iv_pct(r.get("iv"))
        rich = atm is not None and iv is not None and iv > RICH_IV * atm
        if fast:
            speed = (abs(d) * move + 0.5 * g * move * move) / move
            liquid = 0.4 + 0.6 * math.sqrt(vol / vol_top) if vol_top > 0 else 0.4
            dec = max(0.2, 1 - abs(th or 0.0) * hold_days / a)
            factors = {"speed": round(speed, 3), "liquidity": round(liquid, 3), "decay": round(dec, 3),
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
                f"follows {factors['speed'] * 100:.0f}% of the move, volume {vol:,.0f} "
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
        })  # fmt: skip
    out.sort(key=lambda x: -x["score"])
    return out
