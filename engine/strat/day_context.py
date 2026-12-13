"""Day context for planning, sizing and exits (owner 2026-12-14 00:05 / 00:55): the India VIX expected range, the
15-minute opening range (soft) and the measured gamma regime. Deterministic, read from the live view only (no model,
no look-ahead).

**Expected daily range (India VIX).** Owner: "Divide VIX by 19 where the result will be in % … if Nifty is at 25000
then 0.8 % means NIFTY will give 200 points move in any direction (nifty's range movement for the day). Nifty might
give gap up or down and exceed the range." (VIX is annualised implied volatility; VIX/√365 ≈ VIX/19.1 is the
one-day σ in %.)

* ``pct = VIX / 19`` (VIX at the session's first quote ≥ 09:15; before that the latest), ``R = open × pct / 100``
  points, the expected high − low of the day. ``open`` = the first 1-minute bar of the session (Nifty futures, the
  traded underlying; a percentage, so the basis does not matter).
* consumed ``u = (H − L) / R`` so far; projections ``up_to = L + R`` (how far an up-move is expected to reach) and
  ``down_to = H − R``; ``gap = open − previous close``. ``u > 1`` = the expected range is spent (a gap / trend day can
  exceed it: context, never a block).
* ``R_eff = R × (1 − GAMMA_RANGE_K × g)`` clipped to [0.75 R, 1.25 R]: negative gamma (moves extend) widens the expected
  travel, positive gamma (moves revert) narrows it.
* room for a new trade: CE ``(L + R_eff) − price``, PE ``price − (H − R_eff)``; the sizing factor
  ``f_room = clip(room / T1 distance, 0.5, 1)`` (a target beyond the expected range takes at most half size; never a
  block, never above full size).

**Opening range (a soft input, owner 2026-12-14 00:55: "not a hard rule but just a simple part of trading system which
can be used in taking trading decisions").** OR = 09:15–09:30 (three closed 5-minute futures bars). State FORMING →
INSIDE → BROKEN_UP / BROKEN_DOWN at the first CLOSED 5-minute bar beyond the high / low (a wick does not count);
NO_OPENING_RANGE_DATA when the 09:15–09:30 bars are missing. It never blocks an entry. It sizes: before the break
×``OR_INSIDE_FACTOR`` 0.75; after the break a directional trade against the break side ×``OR_AGAINST_FACTOR`` 0.75
(fades are not penalised: fading a failed break is their job); with the break ×1. It is also shown to the agents and
on the dashboard. The ORB setup is the strategy that trades the break itself.

**Gamma regime — measured, not assumed** (engine/opt/gamma_regime.py): realised mean reversion vs trending of the
futures (variance ratio scaled by its 8-year history) plus the chain's net GEX under each sign convention, a convention
counting only after its sign has beaten chance against realised behaviour (historical recordings, then live). ``g`` ∈
[−1, 1]; POSITIVE ≥ +0.2 (moves revert), NEGATIVE ≤ −0.2 (moves extend), NEUTRAL, UNKNOWN (nothing measurable → no
gamma effect anywhere). How it is used to raise the win rate:

* strategy fit (sizing): a directional strategy (breakout / continuation / trend day) or a long straddle needs moves to
  extend and is the mismatch in positive gamma; a fade (reversal) or magnet needs reversion and is the mismatch in
  negative gamma: ``f_gamma = 1 − GAMMA_FIT_K × max(0, need × g)`` ∈ [0.5, 1]. Never above full size.
* range: ``R_eff`` above (negative gamma widens the expected travel, positive narrows it) → the room factor.
* exits (engine/strat/dtme.py): in positive gamma a wall in the trade's direction within 0.15 R (walls only when their
  convention has evidence) weakens confirmation; in negative gamma, beyond an evidenced flip in the trade's direction,
  strengthens it.
* context for every agent (Strategies payload, dashboard).

Every constant here is a starting research value (OPEN_VALUES "day context"), not fitted.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

from engine.opt.gamma_regime import GammaCalibration, combine

__all__ = [
    "GAMMA_FIT_K",
    "VIX_DIVISOR",
    "context_size_factor",
    "day_context",
    "expected_range",
    "gamma_regime",
    "opening_gate",
    "vix_of",
]

VIX_DIVISOR = 19.0  # owner 2026-12-14 (≈ √365 = 19.1)
GAMMA_RANGE_K = 0.25
GAMMA_FIT_K = 0.5
GAMMA_BAND = 0.2
ROOM_FLOOR = 0.5
OR_INSIDE_FACTOR = 0.75  # no 5-minute close beyond the 15-minute opening range yet (soft, owner 2026-12-14 00:55)
OR_AGAINST_FACTOR = 0.75  # a trade against the side the opening range broke to
PIN_ROOM_R = 0.15
OPEN_T = dt.time(9, 15)
OR_END = dt.time(9, 30)
GROUP_OF = {"BREAKOUT": "DIRECTIONAL", "CONTINUATION": "DIRECTIONAL", "TREND_DAY": "DIRECTIONAL",
            "REVERSAL": "FADE", "MAGNET": "FADE", "VOLATILITY": "LONG_VOL"}  # fmt: skip
# +1: the strategy needs moves to extend (hurt by positive gamma); −1: needs moves to revert (hurt by negative gamma)
NEEDS = {"DIRECTIONAL": 1.0, "LONG_VOL": 1.0, "FADE": -1.0}


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _ts(x: Any) -> dt.datetime | None:
    if isinstance(x, dt.datetime):
        return x
    try:
        return dt.datetime.fromisoformat(str(x))
    except ValueError:
        return None


def _today_bars(view: Mapping[str, Any], now: dt.datetime) -> list[dict[str, Any]]:
    out = []
    for b in view.get("bars") or []:
        t = _ts(b.get("t"))
        o, h, lo, c = (_f(b.get(k)) for k in ("o", "h", "l", "c"))
        if t is None or None in (o, h, lo, c) or t.date() != now.date() or t.time() < OPEN_T:
            continue
        out.append({"t": t, "o": o, "h": h, "l": lo, "c": c, "forming": bool(b.get("forming"))})
    return sorted(out, key=lambda b: b["t"])


def _closed5(b1: Sequence[Mapping[str, Any]], now: dt.datetime) -> list[dict[str, Any]]:
    """Closed 5-minute bars (bucket closed once its 5th minute closed, a later minute exists, or now is past it)."""
    buckets: dict[dt.datetime, dict[str, Any]] = {}
    last_t = None
    for b in b1:
        if b["forming"]:
            continue
        t = b["t"]
        k = t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0)
        x = buckets.get(k)
        if x is None:
            buckets[k] = {"t": k, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "n": 1, "last": t}
        else:
            x.update(h=max(x["h"], b["h"]), l=min(x["l"], b["l"]), c=b["c"], n=x["n"] + 1, last=t)
        last_t = t if last_t is None or t > last_t else last_t
    out = []
    for k in sorted(buckets):
        end = k + dt.timedelta(minutes=5)
        x = buckets[k]
        if x["last"] >= end - dt.timedelta(minutes=1) or (last_t is not None and last_t >= end) or now >= end:
            out.append({kk: x[kk] for kk in ("t", "o", "h", "l", "c")})
    return out


def vix_of(view: Mapping[str, Any]) -> float | None:
    """India VIX from the data socket's quotes (else the options section's copy)."""
    for k, q in (view.get("quotes") or {}).items():
        if "INDIAVIX" in str(k) and isinstance(q, Mapping) and _f(q.get("ltp")):
            return _f(q.get("ltp"))
    return _f((view.get("options") or {}).get("vix"))


def expected_range(
    view: Mapping[str, Any], now: dt.datetime, prev_close: float | None, vix_open: float | None, g: float | None = None
) -> dict[str, Any] | None:
    b1 = [b for b in _today_bars(view, now) if not b["forming"]]
    vix = vix_open if vix_open is not None else vix_of(view)
    if not b1 or vix is None or vix <= 0:
        return None
    op = float(b1[0]["o"])
    pct = vix / VIX_DIVISOR
    r = op * pct / 100.0
    hi, lo = max(b["h"] for b in b1), min(b["l"] for b in b1)
    k = 1.0 - GAMMA_RANGE_K * (g or 0.0)
    r_eff = r * max(0.75, min(1.25, k))
    return {"vix": round(vix, 2), "pct": round(pct, 3), "range_pts": round(r, 1), "range_eff_pts": round(r_eff, 1),
            "open": round(op, 2), "high": round(hi, 2), "low": round(lo, 2), "consumed": round((hi - lo) / r, 2),
            "up_to": round(lo + r_eff, 1), "down_to": round(hi - r_eff, 1),
            "gap_pts": None if prev_close is None else round(op - prev_close, 1),
            "gap_pct_of_range": None if prev_close is None else round((op - prev_close) / r, 2),
            "exceeded": (hi - lo) > r}  # fmt: skip


def opening_gate(view: Mapping[str, Any], now: dt.datetime) -> dict[str, Any]:
    """State of the 15-minute opening range: FORMING → INSIDE → BROKEN_UP / BROKEN_DOWN (the first 5-minute close
    beyond)."""
    b5 = _closed5(_today_bars(view, now), now)
    orb = [b for b in b5 if b["t"].time() < OR_END]
    if len(orb) < 3 or orb[0]["t"].time() != OPEN_T:
        if now.time() >= OR_END and any(b["t"].time() >= OR_END for b in b5):
            # the 09:15–09:30 bars are missing (feed / recorder gap): the condition can never be evaluated today, so
            # it is not applied rather than blocking the whole session — flagged on the dashboard and in the trace
            return {"state": "NO_OPENING_RANGE_DATA", "open": True,
                    "why": "no complete 09:15–09:30 bars today — opening-range gate not applicable"}  # fmt: skip
        return {"state": "FORMING", "open": False, "why": "the 09:15–09:30 range is not complete"}
    hi, lo = max(b["h"] for b in orb), min(b["l"] for b in orb)
    for b in b5:
        if b["t"].time() < OR_END:
            continue
        if b["c"] > hi or b["c"] < lo:
            up = b["c"] > hi
            return {"state": "BROKEN_UP" if up else "BROKEN_DOWN", "open": True, "or_high": hi, "or_low": lo,
                    "broken_at": b["t"].isoformat(timespec="minutes"), "close": b["c"],
                    "why": f"5-min close {b['c']:.1f} {'above' if up else 'below'} the opening range"}  # fmt: skip
    return {"state": "INSIDE", "open": False, "or_high": hi, "or_low": lo,
            "why": f"no 5-min close beyond {lo:.1f}–{hi:.1f} yet"}  # fmt: skip


def gamma_regime(
    view: Mapping[str, Any], range_pts: float | None, calib: GammaCalibration | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:  # fmt: skip
    """The measured gamma regime (engine/opt/gamma_regime.py): realised mean reversion vs trending of the futures,
    plus the chain's net GEX under each convention weighted only by its scored evidence. No assumed sign."""
    o = view.get("options") or {}
    d = o.get("desk") or {}
    ref = _f(d.get("underlying_ref")) or _f(o.get("spot"))
    return combine(d.get("gamma"), view.get("bars") or [], calib or GammaCalibration(None), ref, range_pts, now)


def day_context(
    view: Mapping[str, Any], now: dt.datetime, prev_close: float | None, vix_open: float | None,
    calib: GammaCalibration | None = None,
) -> dict[str, Any]:  # fmt: skip
    er0 = expected_range(view, now, prev_close, vix_open)
    gr = gamma_regime(view, None if er0 is None else er0["range_pts"], calib, now)
    er = expected_range(view, now, prev_close, vix_open, gr.get("g")) if er0 is not None else None
    return {"expected_range": er, "opening_gate": opening_gate(view, now), "gamma": gr}


def context_size_factor(plan: Mapping[str, Any], ctx: Mapping[str, Any], price: float | None) -> dict[str, Any]:
    """The sizing multiplier (≤ 1) from the gamma fit and the room left in the expected range, with its parts."""
    side = str(plan.get("side") or "")
    grp = GROUP_OF.get(str(plan.get("archetype") or ""), "OTHER")
    if plan.get("structure") or plan.get("strategy") == "long_straddle":
        grp = "LONG_VOL"
    g = (ctx.get("gamma") or {}).get("g")
    f_gamma = 1.0
    if g is not None and grp in NEEDS:
        mismatch = NEEDS[grp] * float(g)  # > 0: the regime works against what the strategy needs
        f_gamma = 1.0 - GAMMA_FIT_K * max(0.0, mismatch)
    er = ctx.get("expected_range") or {}
    f_room, room = 1.0, None
    t1 = _f((plan.get("management") or {}).get("t1_pts"))
    if er and price is not None and side in ("CE", "PE") and t1 and t1 > 0:
        room = (float(er["up_to"]) - price) if side == "CE" else (price - float(er["down_to"]))
        f_room = max(ROOM_FLOOR, min(1.0, room / t1)) if room > 0 else ROOM_FLOOR
    gate = ctx.get("opening_gate") or {}
    st = str(gate.get("state") or "")
    f_or = 1.0
    if st in ("FORMING", "INSIDE"):
        f_or = OR_INSIDE_FACTOR
    elif st in ("BROKEN_UP", "BROKEN_DOWN") and side in ("CE", "PE") and grp != "FADE":
        f_or = 1.0 if (side == "CE") == (st == "BROKEN_UP") else OR_AGAINST_FACTOR
    return {"factor": round(f_gamma * f_room * f_or, 3), "gamma_fit": round(f_gamma, 3),
            "range_room": round(f_room, 3), "opening_range": round(f_or, 3),
            "room_pts": None if room is None else round(room, 1), "group": grp, "g": g}  # fmt: skip


# ---------------------------------------------------------------------------------------------------------------
# Inside the opening range (owner 2026-12-14 01:13): "Do not take any trades between the opening range except there is
# strong data and analysis evidence of breakout either upside or downside."
# ---------------------------------------------------------------------------------------------------------------
STRONG_MIN_AGREE = 4  # of the five independent evidence lines below, with none against
FAMILY_MIN = 0.15  # MRTIE family value (order flow / options) in the trade's direction
SPEC_MIN = 0.30  # the three specialists' weighted score in the trade's direction


def inside_opening_range(gate: Mapping[str, Any], price: float | None) -> bool | None:
    """True while price sits inside the 09:15–09:30 range (or the range is still forming); None when unknown."""
    st = str(gate.get("state") or "")
    if st == "FORMING":
        return True
    hi, lo = _f(gate.get("or_high")), _f(gate.get("or_low"))
    if hi is None or lo is None or price is None:
        return None
    return lo <= price <= hi


def breakout_evidence(side: str, market_state: Mapping[str, Any] | None, spec_score: float | None) -> dict[str, Any]:
    """Strong breakout evidence for ``side`` (CE up / PE down / BOTH either way) from five independent lines: the
    fused day trend (direction + STRONG / VERY_STRONG), the immediate pressure, the order-flow family, the options
    family (MRTIE) and the specialists' weighted score. Strong = ≥ 4 agreeing and none against."""
    ms = market_state or {}
    day, imm = ms.get("day") or {}, ms.get("immediate") or {}
    fam = ((ms.get("fusion") or {}).get("families")) or {}

    def lines(s: float) -> dict[str, int | None]:
        d = {"BULLISH": 1.0, "BEARISH": -1.0}.get(str(day.get("direction")))
        out: dict[str, int | None] = {}
        out["day_trend"] = None if not day else (
            1 if d == s and day.get("strength") in ("STRONG", "VERY_STRONG") else -1 if d == -s else 0)  # fmt: skip
        p = {"BUYING": 1.0, "SELLING": -1.0, "BALANCED": 0.0}.get(str(imm.get("pressure")))
        out["immediate_pressure"] = None if p is None else (1 if p == s else -1 if p == -s else 0)
        for k, name in (("ORDER_FLOW", "order_flow"), ("OPTIONS", "options")):
            v = _f((fam.get(k) or {}).get("value"))
            out[name] = None if v is None else (1 if v * s >= FAMILY_MIN else -1 if v * s <= -FAMILY_MIN else 0)
        out["specialists"] = None if spec_score is None else (
            1 if spec_score * s >= SPEC_MIN else -1 if spec_score * s <= -SPEC_MIN else 0)  # fmt: skip
        return out

    best = None
    for s in (1.0,) if side == "CE" else (-1.0,) if side == "PE" else (1.0, -1.0):
        ln = lines(s)
        agree = sum(1 for v in ln.values() if v == 1)
        against = sum(1 for v in ln.values() if v == -1)
        r: dict[str, Any] = {"direction": "UP" if s > 0 else "DOWN", "agree": agree, "against": against,
             "measured": sum(1 for v in ln.values() if v is not None), "lines": ln,
             "strong": agree >= STRONG_MIN_AGREE and against == 0}  # fmt: skip
        if best is None or (bool(r["strong"]), agree - against) > (
            bool(best["strong"]),
            best["agree"] - best["against"],
        ):
            best = r
    return best or {"strong": False}
