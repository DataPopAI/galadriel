"""Strategy arbitration (owner 2026-12-06 03:28): how strategies may combine into one trade, settled by code.

Quant practice: route strategies by market regime, count agreement only between independent evidence, and stand
aside when the market fires both ways — decided deterministically before the AI Execution agent sees a plan.

A. Regime gate — every strategy has an archetype; the Indicators desk's auction state decides which may trade:

   regime (auction_state)   REVERSAL                         CONTINUATION   MAGNET
   BALANCE                  both sides                       blocked        both sides
   IMBALANCE_UP             CE (pullback); PE only stretched CE only        CE only
   IMBALANCE_DOWN           PE (pullback); CE only stretched PE only        PE only
   TRANSITION / UNDEFINED   allowed                          allowed        allowed   (level + B + C still bind)
   BREAKOUT (day_extreme_breakout) is never regime-blocked: it is the event that changes the regime.

   "stretched" (Execution §3.A.1b): a reversal may fade the imbalance only when price is at least
   exe.RESPONSIVE_MIN_Z standard deviations from session VWAP — an exhausted move, not a trend in progress.
   (2026-12-04 10:07: after the RBI-day drop the sweep reversal bought CE far below VWAP: +₹6,081/lot.)

B. Independent confirmation — strategies built on the same evidence count as one vote. Evidence families:
   order_flow (prints, footprint, CVD, depth — the knowledge setups, flow_*, fp_*, confluence), profile
   (volume at price), price (VWAP / trend bars), options (chain), time (seasonality). Besides its key level, a
   trade needs at least one confirmation from a family other than its own strategy's:
     * another strategy firing the same side from another family;
     * order flow (when the strategy is not order-flow): the CVD slope agrees with the side;
     * options (when the strategy is not an options one): the net change of put minus call open interest
       within ``OI_WINDOW_STRIKES`` of ATM agrees (put writers adding = support for a CE; call writers = a PE).

C. Two-sided market — judged on ALL the evidence together, never on one signal (owner 2026-12-07 15:30).
   ``market_read`` scores the market's direction from every input the view carries — price against session
   VWAP (in ATRs), the VWAP slope, order flow (CVD slope and the last 15 bars' delta share), the 15-minute move
   (in ATRs), bar structure (new highs vs new lows over 15 bars) and the auction state — each in [-1, 1], the
   score their mean. ``market_two_sided`` then counts the opposite-side signals still alive within
   ``TWO_SIDED_MIN`` minutes (refuted ones and level-less flow whose flow has turned are dropped) by
   EVIDENCE FAMILY: opposite evidence from two or more independent families = two-sided; from one family
   only, it is two-sided only while the market read does not lean our way by ``LEAN_MIN`` (an undecided or
   opposing market). A lone order-flow burst against a market whose VWAP, flow, move and structure all point
   one way is noise, not a second opinion. (Before 2026-12-07 any single opposite signal blocked both sides
   for 10 minutes: at 14:51 one CE OFI burst did so.)

D. Confirmed breakout (owner 2026-12-07 15:12, after the missed 14:40-14:57 move) — a breakout strategy
   (``BREAKOUT_IDS``) fired within ``BREAKOUT_LIVE_MIN`` and price still beyond the level it broke. While one
   stands, the market is not undecided: trades WITH it ignore opposite signals (a lone flow burst or a fade
   price has run through) and count the broken extreme as their key level; trades AGAINST it are blocked
   (AGAINST_CONFIRMED_BREAKOUT) until price is back inside — then it is a failed break, and the reversal
   setups take over.

Every constant is provisional (OPEN_VALUES); the regime matrix and family map are reviewed after the PAPER
month with the per-strategy, per-regime results (``engine.strat.learned``).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from typing import Any

__all__ = [
    "ARCHETYPE",
    "BREAKOUT_IDS",
    "FAMILY",
    "confirmed_breakout",
    "evidence",
    "family_of",
    "market_read",
    "market_two_sided",
    "regime_block",
    "two_sided",
]

TWO_SIDED_MIN = 10.0
# Level-less flow signals: alive only while the flow that fired them persists — each strategy's own registered
# exit ("exit when OFI crosses zero", "hold while CVD slope keeps the jump's sign"). A momentary burst the
# other way is not a second opinion once the flow behind it has turned (owner 2026-12-06 11:03).
FLOW_ALIVE = {"flow_ofi_thin_book": "ofi", "flow_queue_imbalance": "ofi", "flow_jump_followthrough": "cvd_slope"}
REFUTED_PTS = 8.0  # fallback only (no ATR yet: the first 14 minutes) = agents.plans.AT_LEVEL_PTS
OI_WINDOW_STRIKES = 2
# D: strategies whose signal is a confirmed break of a range edge, and how long that break stands while price
# stays beyond the level (provisional, OPEN_VALUES)
BREAKOUT_IDS = ("day_extreme_breakout", "vp_ib_extension", "flow_surge_momentum")
BREAKOUT_LIVE_MIN = 15.0
# C / A: the whole-market read (provisional, OPEN_VALUES): a read of at least LEAN_MIN our way outweighs a
# lone opposite family; ONE_SIDED_MIN lets a continuation trade out of a BALANCE label (the auction state
# lags a move); STRONG_MIN lifts the against-imbalance block for non-reversal trades (the label lags a turn)
LEAN_MIN = 0.2
ONE_SIDED_MIN = 0.4
STRONG_MIN = 0.6
READ_BARS = 15

ARCHETYPE = {
    # fades of an extreme / failed move back to the other side
    "sweep_reversal": "REVERSAL", "divergence_reversal": "REVERSAL", "trapped_reversal": "REVERSAL",
    "imbalance_at_extreme": "REVERSAL", "fp_delta_divergence_reversal": "REVERSAL",
    "mr_vwap_extension_reversion": "REVERSAL", "conf_absorption_at_naked_poc": "REVERSAL",
    # a volume-and-delta surge that carries on without a break (owner 2026-12-07 15:30): like BREAKOUT
    "flow_surge_momentum": "BREAKOUT",
    # a move that is accepted and carries on
    "absorption_breakout": "CONTINUATION", "retest_entry": "CONTINUATION", "flow_jump_followthrough": "CONTINUATION",
    "flow_ofi_thin_book": "CONTINUATION", "flow_queue_imbalance": "CONTINUATION",
    "vp_value_area_acceptance": "CONTINUATION", "vp_ib_extension": "CONTINUATION",
    "opt_oi_wall_break": "CONTINUATION", "opt_writer_squeeze": "CONTINUATION", "tf_trend_pullback": "CONTINUATION",
    "seas_intraday_momentum": "CONTINUATION",
    # travel to a target level
    "vp_lvn_traversal": "MAGNET", "fp_unfinished_auction_return": "MAGNET",
    # a decisive break of the session extreme (owner 2026-12-07 15:12): not gated by the auction state at all
    # — leaving a balance is what it trades, and a new session high cannot be "against" a downtrend that the
    # auction state (a lagging read) still reports
    "day_extreme_breakout": "BREAKOUT",
}  # fmt: skip

_FAMILY_OF = {"order_flow": "order_flow", "footprint": "order_flow", "confluence": "order_flow",
              "volume_profile": "profile", "trend_following": "price", "mean_reversion": "price",
              "options": "options", "seasonality": "time"}  # fmt: skip
FAMILY = _FAMILY_OF


def family_of(sid: str, raw_family: Any) -> str:
    """Evidence family; the knowledge setups (sweeps, traps, divergences, absorption, retests) read the prints."""
    return _FAMILY_OF.get(str(raw_family or ""), "order_flow")


def regime_block(  # noqa: PLR0917
    archetype: str,
    side: str,
    regime: str | None,
    vwap_z: float | None = None,
    min_z: float = 2.0,
    read: float | None = None,
) -> str | None:
    """A: the reason the regime forbids this archetype on this side, or None. ``read``: the whole-market score
    (``market_read``) — the auction-state label lags a move, so a market read one-sided our way lets a
    continuation out of BALANCE (ONE_SIDED_MIN) and a non-reversal trade past a stale opposite imbalance
    (STRONG_MIN) (owner 2026-12-07 15:30: catch trending moves); and a REVERSAL fading a read ONE_SIDED_MIN the
    other way (owner 2026-12-07 18:39; was STRONG_MIN) is AGAINST_ONE_SIDED_MARKET unless the move is stretched
    (|VWAP z| >= min_z)."""
    r = str(regime or "UNDEFINED")
    if archetype == "BREAKOUT":
        return None
    lean = None if read is None else float(read) * (1.0 if side == "CE" else -1.0)
    if r == "BALANCE" and archetype == "CONTINUATION":
        if lean is not None and lean >= ONE_SIDED_MIN:
            return None
        return "REGIME_BALANCE_NO_CONTINUATION"
    against = (r == "IMBALANCE_UP" and side == "PE") or (r == "IMBALANCE_DOWN" and side == "CE")
    stretched = vwap_z is not None and abs(float(vwap_z)) >= min_z
    if not against:
        # the mirror of the lag rule: a fade against a market read strongly one-sided the other way, while the
        # label still says BALANCE / TRANSITION, is fading a trend in progress unless the move is stretched
        # owner 2026-12-07 18:39 (CE reversals bought in a short-term downtrend): from ONE_SIDED_MIN (was STRONG_MIN)
        if archetype == "REVERSAL" and lean is not None and lean <= -ONE_SIDED_MIN and not stretched:
            return "AGAINST_ONE_SIDED_MARKET"
        return None
    if archetype != "REVERSAL" and lean is not None and lean >= STRONG_MIN:
        return None
    if archetype == "REVERSAL" and vwap_z is not None and abs(float(vwap_z)) >= min_z:
        return None  # a stretched move may be faded
    return "REGIME_TREND_UP_NO_PE" if r == "IMBALANCE_UP" else "REGIME_TREND_DOWN_NO_CE"


def _f(x: Any) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def evidence(side: str, family: str, agreeing: Sequence[tuple[str, str]], view: Mapping[str, Any]) -> list[str]:
    """B: confirmations from families other than ``family``. ``agreeing``: (strategy id, family) firing the
    same side."""
    up = side == "CE"
    out = [f"{sid} ({fam})" for sid, fam in agreeing if fam != family]
    if family != "order_flow":
        slope = _f(((view.get("orderbook") or {}).get("cvd") or {}).get("slope"))
        if slope is not None and slope != 0 and (slope > 0) == up:
            out.append(f"order flow: CVD slope {slope:+.0f} {'rising' if up else 'falling'}")
    if family != "options":
        opt = view.get("options") or {}
        rows = [r for r in opt.get("rows") or [] if _f(r.get("oi_change")) is not None and _f(r.get("strike"))]
        atm = _f((opt.get("desk") or {}).get("atm_strike"))
        strikes = sorted({float(r["strike"]) for r in rows})
        if rows and strikes:
            if atm is None:
                spot = _f(opt.get("spot")) or strikes[len(strikes) // 2]
                atm = min(strikes, key=lambda s: abs(s - spot))
            i = min(range(len(strikes)), key=lambda j: abs(strikes[j] - atm))
            near = set(strikes[max(0, i - OI_WINDOW_STRIKES) : i + OI_WINDOW_STRIKES + 1])
            pe = sum(float(r["oi_change"]) for r in rows if r.get("type") == "PE" and float(r["strike"]) in near)
            ce = sum(float(r["oi_change"]) for r in rows if r.get("type") == "CE" and float(r["strike"]) in near)
            net = pe - ce
            if net != 0 and (net > 0) == up:
                who = "put writers adding" if up else "call writers adding"
                out.append(f"options: {who} near ATM (net ΔOI {net:+,.0f})")
    return out


def two_sided(  # noqa: PLR0917
    fired: Sequence[Mapping[str, Any]],
    side: str,
    now: dt.datetime,
    fut: float | None = None,
    refuted_pts: float = REFUTED_PTS,
    flow: Mapping[str, Any] | None = None,
) -> str | None:
    """C: the opposite-side strategy that fired within TWO_SIDED_MIN minutes and is still alive, or None.

    An opposite signal that price has since refuted — moved past its own level by more than
    ``refuted_pts`` in our direction — is no longer a second opinion: it is the trapped side a reversal
    feeds on. ``refuted_pts`` is the caller's level tolerance τ = min(25, max(5, ATR(14) of 1-minute
    bars)) (agents/plans.py): the same distance that decides whether price is "at" a level decides whether
    it is through one, so the rule widens on fast days and tightens on quiet ones; ``REFUTED_PTS`` only
    when no ATR is known yet.

    A level-less order-flow signal (``FLOW_ALIVE``) is alive only while its own flow still points its way:
    ``flow`` carries the current ``ofi`` and ``cvd_slope``; once that flow has turned to our side the
    signal has expired by its own exit rule. Unknown flow falls back to the price test."""
    up = 1.0 if side == "CE" else -1.0
    for c in reversed(list(fired)):
        try:
            age = (now - dt.datetime.fromisoformat(str(c["ts"]))).total_seconds() / 60
        except (KeyError, ValueError):
            continue
        if age > TWO_SIDED_MIN:
            continue
        if c.get("dir") in {"CE", "PE"} and c.get("dir") != side and age >= 0:
            key = FLOW_ALIVE.get(str(c.get("strategy")))
            now_flow = None if key is None or flow is None else flow.get(key)
            if c.get("level_price") is None and now_flow is not None:
                if float(now_flow) * up > 0:
                    continue  # its flow has turned our way: expired by its own exit rule
                still = f"its {key} still {float(now_flow):+.0f}"
                return f"{c.get('strategy')} fired {c.get('dir')} {age:.0f} min ago ({still})"
            ref = c.get("level_price") if c.get("level_price") is not None else c.get("price")
            if fut is not None and ref is not None and (fut - float(ref)) * up > refuted_pts:
                continue  # price has run through the opposite signal's level: refuted, not two-sided
            return f"{c.get('strategy')} fired {c.get('dir')} {age:.0f} min ago"
    return None


def confirmed_breakout(
    fired: Sequence[Mapping[str, Any]], now: dt.datetime, fut: float | None
) -> dict[str, Any] | None:
    """D: the newest breakout (``BREAKOUT_IDS``) that fired within ``BREAKOUT_LIVE_MIN`` minutes and that price
    is still beyond — {side, level, strategy, age_min} — or None (no breakout, or price is back inside: failed)."""
    if fut is None:
        return None
    for c in reversed(list(fired)):
        if str(c.get("strategy")) not in BREAKOUT_IDS or c.get("dir") not in {"CE", "PE"}:
            continue
        try:
            age = (now - dt.datetime.fromisoformat(str(c["ts"]))).total_seconds() / 60
        except (KeyError, ValueError):
            continue
        if age < 0 or age > BREAKOUT_LIVE_MIN:
            continue
        lvl = _f(c.get("level_price"))
        if lvl is None:
            continue
        up = 1.0 if c["dir"] == "CE" else -1.0
        if (fut - lvl) * up > 0:
            return {"side": c["dir"], "level": lvl, "strategy": str(c.get("strategy")), "age_min": round(age, 1)}
    return None


def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


def market_read(view: Mapping[str, Any], fut: float | None) -> dict[str, Any]:
    """C: the market's direction from all the evidence together — {score in [-1, 1] (+ = up), parts, n}.

    Parts (each in [-1, 1]; a missing input is left out, never guessed): ``vwap`` = (price − session VWAP) /
    (2 × ATR); ``vwap_slope`` = its sign; ``cvd`` = the CVD slope's sign; ``delta`` = 3 × the last 15 closed
    bars' net delta / volume; ``move`` = 15-bar close change / (3 × ATR); ``structure`` = (new highs − new
    lows) over the last 15 bars / 5; ``auction`` = +1 IMBALANCE_UP, −1 IMBALANCE_DOWN, 0 otherwise."""
    ob = view.get("orderbook") or {}
    il = view.get("ind_live") or {}
    vw = il.get("vwap") or {}
    atr = _f(ob.get("atr_1m"))
    parts: dict[str, float] = {}
    v = _f(vw.get("value"))
    if fut is not None and v is not None and atr:
        parts["vwap"] = _clip((fut - v) / (2.0 * atr))
    sl = _f(vw.get("slope"))
    if sl is not None:
        parts["vwap_slope"] = 0.0 if sl == 0 else (1.0 if sl > 0 else -1.0)
    cvd = ob.get("cvd")
    cs = _f(cvd.get("slope")) if isinstance(cvd, Mapping) else None
    if cs is not None:
        parts["cvd"] = 0.0 if cs == 0 else (1.0 if cs > 0 else -1.0)
    bars = [b for b in view.get("bars") or [] if not b.get("forming") and _f(b.get("c")) is not None]
    win = bars[-READ_BARS:]
    if len(win) >= 5:
        vol = sum(_f(b.get("v")) or 0.0 for b in win)
        dl = [_f(b.get("delta")) for b in win]
        if vol > 0 and all(d is not None for d in dl):
            parts["delta"] = _clip(3.0 * sum(d for d in dl if d is not None) / vol)
        if atr:
            parts["move"] = _clip((float(win[-1]["c"]) - float(win[0]["c"])) / (3.0 * atr))
        hh = ll = 0
        top, bot = float(win[0]["h"]), float(win[0]["l"])
        for b in win[1:]:
            if float(b["h"]) > top:
                hh, top = hh + 1, float(b["h"])
            if float(b["l"]) < bot:
                ll, bot = ll + 1, float(b["l"])
        parts["structure"] = _clip((hh - ll) / 5.0)
    st = str(((il.get("auction") or {}).get("auction_state")) or "")
    if st:
        parts["auction"] = 1.0 if st == "IMBALANCE_UP" else -1.0 if st == "IMBALANCE_DOWN" else 0.0
    score = round(sum(parts.values()) / len(parts), 3) if parts else None
    return {"score": score, "parts": {k: round(x, 2) for k, x in parts.items()}, "n": len(parts)}


def _opposite_alive(  # noqa: PLR0917
    fired: Sequence[Mapping[str, Any]],
    side: str,
    now: dt.datetime,
    fut: float | None,
    refuted_pts: float,
    flow: Mapping[str, Any] | None,
) -> list[tuple[str, str]]:
    """The opposite-side signals within TWO_SIDED_MIN that are still alive, newest first: (strategy, text)."""
    up = 1.0 if side == "CE" else -1.0
    out: list[tuple[str, str]] = []
    for c in reversed(list(fired)):
        try:
            age = (now - dt.datetime.fromisoformat(str(c["ts"]))).total_seconds() / 60
        except (KeyError, ValueError):
            continue
        if age > TWO_SIDED_MIN or age < 0 or c.get("dir") not in {"CE", "PE"} or c.get("dir") == side:
            continue
        sid = str(c.get("strategy"))
        key = FLOW_ALIVE.get(sid)
        now_flow = None if key is None or flow is None else flow.get(key)
        if c.get("level_price") is None and now_flow is not None:
            if float(now_flow) * up > 0:
                continue  # its flow has turned our way: expired by its own exit rule
            out.append((sid, f"{sid} fired {c.get('dir')} {age:.0f} min ago (its {key} still {float(now_flow):+.0f})"))
            continue
        ref = c.get("level_price") if c.get("level_price") is not None else c.get("price")
        if fut is not None and ref is not None and (fut - float(ref)) * up > refuted_pts:
            continue  # price has run through it: refuted
        out.append((sid, f"{sid} fired {c.get('dir')} {age:.0f} min ago"))
    return out


def market_two_sided(  # noqa: PLR0917
    fired: Sequence[Mapping[str, Any]],
    side: str,
    now: dt.datetime,
    fut: float | None,
    refuted_pts: float,
    flow: Mapping[str, Any] | None,
    read: Mapping[str, Any],
    family: Callable[[str], str],
) -> dict[str, Any]:
    """C on the whole market: {two_sided: reason | None, opposite: [...], families: [...], note}.

    Two-sided when live opposite evidence comes from >= 2 independent families, or from one family while the
    market read does not lean our way by LEAN_MIN. A lone family against a market leaning our way is recorded
    in ``note`` and does not block."""
    up = 1.0 if side == "CE" else -1.0
    opp = _opposite_alive(fired, side, now, fut, refuted_pts, flow)
    fams = sorted({family(sid) for sid, _ in opp})
    score = read.get("score")
    out: dict[str, Any] = {"two_sided": None, "opposite": [d for _, d in opp], "families": fams, "note": None}
    if not opp:
        return out
    lean = None if score is None else float(score) * up
    head = opp[0][1]
    if len(fams) >= 2:
        out["two_sided"] = f"{head}; opposite evidence from {len(fams)} families ({', '.join(fams)})"
    elif lean is None or lean < LEAN_MIN:
        r = "unknown" if score is None else f"{float(score):+.2f}"
        out["two_sided"] = f"{head}; market read {r} does not lean {side}"
    else:
        out["note"] = f"{head}: lone {fams[0]} signal against a market read of {lean * up:+.2f}, not two-sided"
    return out
