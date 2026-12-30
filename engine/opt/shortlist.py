"""The watchlist's day-trade shortlist — the green ✓ in its "Selected" column (owner 2026-12-30 09:48).

A stock is *shortlisted* (✓) when it is in play — checks 1–5 and 8 pass — and *ready* (green ✓) when checks 6 and 7
and holding near its extreme pass too; a shortlisted stock that is not ready shows an amber ✓ with what to wait for
(owner 2026-12-30 10:12). The checks (the method given to the owner at 09:38 that morning):

  1. *Not the first candle*: from 09:30 IST, once the first 15-minute candle has closed (opening spikes often reverse).
  2. *Liquid*: liquidity grade HIGH or MEDIUM (LOW-grade options are too wide to trade).
  3. *In play*:
       - volume so far ≥ ``RVOL_MIN`` × its 20-day average at this point of the session
         (pro rata to the minutes elapsed, at least ``RVOL_FLOOR_FRAC`` of the session: the opening hour trades heavy,
         so early readings run high);
       - today's range ≥ ``RANGE_MIN_ATR`` × its 14-day average daily range;
       - holding near the day's extreme in its direction: the top ``EXTREME_FRAC`` of the range when above the open
         (a CE setup), the bottom when below (PE).
  4. *Right side of VWAP*: above the day's VWAP for CE, below for PE (the data socket's average trade price; skipped,
     and said so, while the quote board does not carry it).
  5. *Options agree*: the CE / PE strength mark (engine/opt/premium_bias.py) matches the direction.
  6. *Room to run*: the nearest S/R level in the direction is at least ``ROOM_MIN_ATR`` daily ranges away, or there
     is none (open air above / below).
  7. *Fresh, not extended* (owner 2026-12-30 09:56: "hasn't the move already happened?"): today's range at most
     ``EXT_MAX_ATR`` daily ranges. A stock passing every other check but already extended is marked ``extended`` —
     wait for a pullback (to VWAP or the first-15-minute high / low), never chase.
  8. *Relative strength*: ahead of the market in its direction by at least ``RS_MIN_PP`` percentage points (the
     market: the median change of the watchlist's stocks — mostly the Nifty heavyweights — until the quote board
     carries Nifty itself).

Each reading carries an entry hint: a break of the first-15-minute high (CE) / low (PE) with the stop beyond the
other side of that range, or a pullback to the opening-range edge / VWAP once price is already past it.

``score`` orders the list (the 09:38 scan's score): range used, relative volume, position in the range, options
agreement, room and liquidity. Analysis for a paper-trading system — never an order.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

START = dt.time(9, 30)
SESSION_MIN = 375
RVOL_MIN = 1.5
RVOL_FLOOR_FRAC = 0.12
RANGE_MIN_ATR = 0.5
EXTREME_FRAC = 0.25
ROOM_MIN_ATR = 0.5
EXT_MAX_ATR = 1.3
WAIT_WHY = {
    "at_extreme": "pulled back from the day's extreme — wait for it to hold and turn again",
    "room": "right under the next S/R level — wait for a break and hold beyond it",
    "fresh": "extended (has used most of its usual day) — wait for a pullback, don't chase",
}
RS_MIN_PP = 0.5


def pick(
    eq: Mapping[str, Any], *, atr: float, avg_vol: float, grade: str | None, bias: str | None,
    levels: Sequence[Mapping[str, Any]], now: dt.datetime, market_chg: float | None = None,
    or_hi: float | None = None, or_lo: float | None = None,
) -> dict[str, Any] | None:  # fmt: skip
    """The stock's shortlist reading from its live cash quote (``ltp``, ``open``, ``high``, ``low``, ``vol`` and,
    when present, ``atp``), or None without a usable quote / history."""
    ltp, o, h, lo = (_f(eq.get(k)) for k in ("ltp", "open", "high", "low"))
    if not ltp or not o or not h or not lo or atr <= 0 or avg_vol <= 0 or h < lo:
        return None
    vol = _f(eq.get("vol")) or 0.0
    t = now.time()
    elapsed = max(1, now.hour * 60 + now.minute - (9 * 60 + 15))
    rvol = vol / (avg_vol * max(min(1.0, elapsed / SESSION_MIN), RVOL_FLOOR_FRAC))
    rng = (h - lo) / atr
    pos = (ltp - lo) / (h - lo) if h > lo else 0.5
    side = "CE" if ltp >= o else "PE"
    toward = pos if side == "CE" else 1 - pos
    atp = _f(eq.get("atp"))
    ahead = [
        float(z["price"]) for z in levels if (float(z["price"]) > ltp if side == "CE" else float(z["price"]) < ltp)
    ]
    room = min(abs(p - ltp) for p in ahead) / atr if ahead else None
    pc = _f(eq.get("prev_close"))
    chg = (ltp / pc - 1) * 100 if pc else None
    rs = None if chg is None or market_chg is None else chg - market_chg
    checks: dict[str, bool | None] = {
        "after_first_candle": t >= START,
        "liquid": grade in ("HIGH", "MEDIUM"),
        "volume": rvol >= RVOL_MIN,
        "range": rng >= RANGE_MIN_ATR,
        "at_extreme": toward >= 1 - EXTREME_FRAC,
        "vwap": None if atp is None else (ltp >= atp if side == "CE" else ltp <= atp),
        "options_agree": bias == side,
        "room": room is None or room >= ROOM_MIN_ATR,
        "relative_strength": None if rs is None else (rs >= RS_MIN_PP if side == "CE" else rs <= -RS_MIN_PP),
        "fresh": rng <= EXT_MAX_ATR,
    }
    # owner 2026-12-30 10:12: ✓ every shortlisted (in-play) stock; green when ready, amber while it should wait
    readiness = ("at_extreme", "room", "fresh")
    selected = all(v is not False for k, v in checks.items() if k not in readiness)
    ready = selected and all(checks[k] is not False for k in readiness)
    extended = selected and checks["fresh"] is False
    waits = [k for k in readiness if checks[k] is False]
    entry = _entry(side, ltp, or_hi, or_lo, atp)
    score = (min(rng, 1.5) * 2 + min(rvol, 3) + toward * 2 + (1 if bias == side else 0)
             + (min(room, 1.5) if room is not None else 1.5) + (0.5 if grade == "HIGH" else 0))  # fmt: skip
    failed = [k for k, v in checks.items() if v is False]
    why = (f"{side}: volume {rvol:.1f}× normal, range {rng:.2f} ATR, at {pos * 100:.0f}% of the day's range"
           + ("" if atp is None else f", {'above' if ltp >= atp else 'below'} VWAP {atp:,.2f}")
           + f", options {bias or 'balanced'}, room "
           + ("open air" if room is None else f"{room:.2f} ATR")
           + (f", liquidity {grade}" if grade else "")
           + ("" if rs is None else f", {rs:+.2f} pts vs the market")
           + (" — READY" if ready
              else (" — SHORTLISTED, WAIT: " + "; ".join(WAIT_WHY[k] for k in waits)) if selected
              else f" — not shortlisted: {', '.join(failed).replace('_', ' ')}")
           + (f". Entry: {entry}" if entry and selected else "")
           + (" (VWAP not in the live quote yet: check skipped)" if atp is None else ""))  # fmt: skip
    return {"selected": selected, "ready": ready, "extended": extended, "waits": waits, "entry": entry,
            "rs_pp": None if rs is None else round(rs, 2),
            "side": side, "score": round(score, 2), "rvol": round(rvol, 2),
            "range_atr": round(rng, 2), "pos": round(pos, 3), "room_atr": None if room is None else round(room, 2),
            "checks": checks, "why": why, "ts": now.isoformat(timespec="seconds")}  # fmt: skip


def _entry(side: str, ltp: float, or_hi: float | None, or_lo: float | None, atp: float | None) -> str | None:
    """Where a trade would make sense, from the first 15 minutes' range (and VWAP when the quote has it)."""
    if or_hi is None or or_lo is None:
        return None
    vw = "" if atp is None else f" or a pullback to VWAP {atp:,.2f}"
    if side == "CE":
        if ltp > or_hi:
            return (
                f"past the first-15-min high {or_hi:,.2f}: buy a pullback that holds above it{vw}; "
                f"stop below {or_hi:,.2f}"
            )
        return f"buy a break above the first-15-min high {or_hi:,.2f}; stop below its low {or_lo:,.2f}"
    if ltp < or_lo:
        return (
            f"past the first-15-min low {or_lo:,.2f}: buy puts on a bounce that fails below it{vw}; "
            f"stop above {or_lo:,.2f}"
        )
    return f"buy puts on a break below the first-15-min low {or_lo:,.2f}; stop above its high {or_hi:,.2f}"


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v
