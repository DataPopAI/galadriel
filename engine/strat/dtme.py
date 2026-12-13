"""Dynamic Trade Management Engine (owner brief 2026-12-12 09:12: dynamic profit-taking & trend continuation).

Three logical parts, deterministic code only (no model call — the agents' reports are evidence, never orders):

A. **Trend Continuation Engine** (``continuation``): six component scores in [-100, +100], each relative to the
   position's direction (+ = the move continues), each with its own data-quality status; missing / stale inputs are
   reported MISSING and dropped from the weighted sum (never read as neutral); ``H = Σ wᵢ·Sᵢ / Σ wᵢ`` over the
   components present, with the coverage (Σ wᵢ present) reported beside it. Bands + hysteresis (§9).
B. **Dynamic Profit-Taking Engine** (inside ``decide``): stage 1 protection (breakeven at +1R, never wider than the
   approved stop), stage 2 partial booking at the plan's objective (fraction configurable, only with ≥ 2 lots), stage
   3 the runner — no fixed ceiling while continuation holds, trailed by ``structural_trail``.
C. **Intelligent Exit Decision Engine** (``decide``): HOLD / PROTECT / PARTIAL_EXIT / CLOSE with the precedence hard
   flat → hard risk → approved stop → premium backstop → structural invalidation → objectives → protection → time
   rule → HOLD. A continuation score alone never closes; one agent's opinion never closes.

Structure is read only from CONFIRMED swing pivots: a pivot needs ``pivot_bars`` closed bars on both sides, so a swing
is known ``pivot_bars`` minutes after it printed — no look-ahead (the same rule in replays and live).

Every number in ``DEFAULTS`` is an initial research value (brief §4: "not proven optimal"); the live values come from
``galadriel.dtme_config`` (migration 0022) when the database answers, else these. Calibrate on separate training /
validation / out-of-sample sessions only.
"""

from __future__ import annotations

import copy
import datetime as dt
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "BANDS",
    "DEFAULTS",
    "Decision",
    "confirmed_swings",
    "continuation",
    "decide",
    "load_config_rows",
    "merge_config",
    "new_dtme_state",
    "structural_trail",
]

DEFAULTS: dict[str, Any] = {
    "mode": "ACTIVE",  # ACTIVE: manages the PAPER position | SHADOW: records recommendations, the old rules manage
    "weights": {"structure": 0.25, "orderflow": 0.25, "delta_cvd": 0.15, "volume_profile": 0.15, "options": 0.15,
                "indicators": 0.05},
    # band floors (inclusive): +60 STRONG, +25 CONTINUATION, -24 NEUTRAL, -59 WEAKENING, below REVERSAL
    "bands": {"strong": 60.0, "continuation": 25.0, "neutral": -24.0, "weakening": -59.0},
    "min_coverage": 0.60,  # below: the score is LOW quality and cannot confirm a structural exit
    "hysteresis": {"persist_evals": 2, "min_opposing_components": 2},
    "eval_sec": 15.0,  # periodic evaluation; bar closes and structure events evaluate at once
    "pivot_bars": 3,  # confirmed swing = this many closed 1-min bars each side
    "trail_atr_k": 0.5,  # structural trail = last confirmed higher low − k × ATR (long)
    "trail_min_gap_atr": 0.5,  # never trail closer than this × ATR to the current price
    "tick": 0.05,  # Nifty futures tick
    "min_stop_move": 0.5,  # index points; smaller changes are not events
    "partial_frac": 0.5,  # stage 2: share of lots booked at the objective (floor, ≥ 1, leaves ≥ 1)
    "weak_partial": True,  # book once on confirmed WEAKENING while in profit (≥ 2 lots)
    "report_max_age_sec": 180.0,  # an agent report older than this is stale evidence
    "displacement_bars": 5,
    "breakout_lookback_bars": 10,
    "invalidation_score": -60.0,  # H at or below this (hysteresis-confirmed) can confirm STRUCTURAL_INVALIDATION
    "option_efficiency_min": 0.35,  # premium change / (|delta| × index change) below this = the option lags
    "held_report_every_sec": 300.0,  # a POSITION_HELD event at most this often
    # owner 2026-12-14: 5-minute price structure is the PRIMARY HOLD / EXIT input (starting design values)
    "structure5": {
        "pivot_bars": 2,  # a 5-minute swing is confirmed by 2 closed 5-minute bars on each side
        "buffer_atr5_k": 0.3,  # volatility buffer = k × ATR(5-min) (ATR5 ≈ ATR1 × √5) beyond the swing
        "displacement_atr5": 1.0,  # a break bar closing this × ATR5 beyond the swing = accepted at once
        "hl_tests": 2,  # 5-minute bars probing within the buffer of the protective swing = FADING
        "ctx15_pivot": 1,  # 15-minute context swings (context only, never an exit on its own)
        "close_conf_max": 25.0,  # REVERSED closes unless confirmation C is above this
        "against_conf": -25.0,  # BROKEN closes when C is at or below this (or ≤ 0 with 15-min context against)
        "primary_weight": 0.55,  # display blend E = w·S + (1 − w)·C (decisions follow the hierarchy, not E)
    },
}  # fmt: skip

BANDS = ("STRONG_CONTINUATION", "CONTINUATION", "NEUTRAL", "WEAKENING", "REVERSAL")
_RANK = {"STRONG_CONTINUATION": 2, "CONTINUATION": 1, "NEUTRAL": 0, "WEAKENING": -1, "REVERSAL": -2}


def merge_config(over: Mapping[str, Any] | None) -> dict[str, Any]:
    """DEFAULTS overlaid with the database rows (one level deep for dict values)."""
    cfg = copy.deepcopy(DEFAULTS)
    for k, v in (over or {}).items():
        if isinstance(v, Mapping) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        elif k in cfg:
            cfg[k] = v
    w = cfg["weights"]
    tot = sum(max(0.0, float(x)) for x in w.values()) or 1.0
    cfg["weights"] = {k: max(0.0, float(x)) / tot for k, x in w.items()}  # normalised Wᵢ
    return cfg


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clip(x: float, lo: float = -100.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def _closed(bars: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for b in bars:
        if b.get("forming"):
            continue
        o, h, lo, c = _f(b.get("o")), _f(b.get("h")), _f(b.get("l")), _f(b.get("c"))
        if None in (o, h, lo, c):
            continue
        out.append({"t": str(b.get("t")), "o": o, "h": h, "l": lo, "c": c, "v": _f(b.get("v")) or 0.0,
                    "delta": _f(b.get("delta"))})  # fmt: skip
    return out


def confirmed_swings(
    bars: Sequence[Mapping[str, Any]], k: int
) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """Swing highs / lows confirmed by ``k`` CLOSED bars on each side (no look-ahead: the last ``k`` bars can
    confirm nothing yet). Returns ([(t, high)], [(t, low)]) oldest first."""
    cb = _closed(bars)
    highs, lows = [], []
    for i in range(k, len(cb) - k):
        win = cb[i - k : i + k + 1]
        if cb[i]["h"] >= max(b["h"] for b in win) and cb[i]["h"] > max(b["h"] for b in win[:k]):
            highs.append((cb[i]["t"], cb[i]["h"]))
        if cb[i]["l"] <= min(b["l"] for b in win) and cb[i]["l"] < min(b["l"] for b in win[:k]):
            lows.append((cb[i]["t"], cb[i]["l"]))
    return highs, lows


@dataclass
class Component:
    score: float | None  # None = MISSING
    quality: str  # HIGH | MEDIUM | LOW | MISSING | STALE
    label: str
    evidence: list[str] = field(default_factory=list)

    def out(self) -> dict[str, Any]:
        return {"score": None if self.score is None else round(self.score, 1), "quality": self.quality,
                "label": self.label, "evidence": self.evidence[:5]}  # fmt: skip


def _missing(why: str, quality: str = "MISSING") -> Component:
    return Component(None, quality, quality, [why])


# ---------------------------------------------------------------------------------------------------------------
# A. Trend Continuation Engine — components
# ---------------------------------------------------------------------------------------------------------------
def _structure(
    up: float, view: Mapping[str, Any], st: Mapping[str, Any], cfg: Mapping[str, Any],
               atr: float | None) -> Component:  # fmt: skip
    cb = _closed(view.get("bars") or [])
    k = int(cfg["pivot_bars"])
    if len(cb) < 2 * k + 3:
        return _missing("fewer closed 1-min bars than a confirmed swing needs")
    a = atr if atr and atr > 0 else None
    highs, lows = confirmed_swings(cb, k)
    s, ev = 0.0, []
    # higher highs / higher lows (long) — lower lows / lower highs (short), on the last two confirmed swings
    if len(highs) >= 2:
        d = (highs[-1][1] - highs[-2][1]) * up
        s += 25 if d > 0 else -25 if d < 0 else 0
        ev.append(("higher high" if up > 0 else "lower high") if d * up > 0 else
                  ("lower high" if up > 0 else "higher high") if d != 0 else "equal swing highs")  # fmt: skip
    if len(lows) >= 2:
        d = (lows[-1][1] - lows[-2][1]) * up
        s += 25 if d > 0 else -25 if d < 0 else 0
        ev.append(("higher low" if up > 0 else "lower low") if d * up > 0 else
                  ("lower low" if up > 0 else "higher low") if d != 0 else "equal swing lows")  # fmt: skip
    last = cb[-1]["c"]
    # the protective swing: last confirmed low (long) / high (short); a close beyond it = structure broken
    prot = (lows[-1][1] if lows else None) if up > 0 else (highs[-1][1] if highs else None)
    broken = prot is not None and (last - prot) * up < 0
    if broken:
        s -= 55
        ev.append(f"closed beyond the last confirmed swing {prot:.1f}")
    # displacement: the last N closes, in ATR
    n = min(int(cfg["displacement_bars"]), len(cb) - 1)
    disp = (last - cb[-1 - n]["c"]) * up
    disp_atr = disp / a if a else None
    if disp_atr is not None:
        s += _clip(disp_atr * 12, -30, 30)
        if broken and disp_atr <= -1.0:
            s -= 15  # displacement THROUGH the protective structure: acceptance against, not a probe
        ev.append(f"{n}-bar move {disp * up:+.1f} pts ({disp_atr:+.1f} ATR in favour)")
    # pullback depth: from the best extreme since entry back toward entry
    best = _f(st.get("best_fut"))
    entry = _f(st.get("entry_fut"))
    depth = None
    if best is not None and entry is not None and (best - entry) * up > 0:
        depth = (best - last) * up / ((best - entry) * up)
        if depth > 0.62:
            s -= 15
            ev.append(f"pullback {depth:.0%} of the move")
        elif depth <= 0.38:
            s += 5
    # breakout: a close beyond the latest confirmed opposite swing (resistance for longs) in the last bars
    brk = False
    look = cb[-int(cfg["breakout_lookback_bars"]) :]
    res = (highs[-1][1] if highs else None) if up > 0 else (lows[-1][1] if lows else None)
    if res is not None and any((b["c"] - res) * up > 0 for b in look) and (last - res) * up > 0:
        brk = True
        s += 15
        ev.append(f"accepted beyond {res:.1f} (broken {'resistance' if up > 0 else 'support'})")
    s = _clip(s)
    label = ("REVERSING" if broken and s <= -40 else "TRENDING_STRONG" if s >= 55 else
             "TRENDING_MODERATE" if s >= 20 else "PULLBACK" if depth is not None and depth > 0.38 and not broken else
             "LOSING_MOMENTUM" if s <= -20 else "CONSOLIDATING")  # fmt: skip
    c = Component(s, "HIGH" if a else "MEDIUM", label, ev)
    c.evidence.append(f"breakout={brk}")
    return c


def _report_ok(r: Mapping[str, Any] | None, now: dt.datetime, max_age: float) -> str | None:
    """None when the agent report is current valid evidence, else why not (TEST 13)."""
    if not r:
        return "no report"
    if str(r.get("status") or "SUCCESS") != "SUCCESS":
        return f"report {r.get('status')}"
    ts = r.get("valid_until") or r.get("ts")
    try:
        t = dt.datetime.fromisoformat(str(ts))
    except ValueError:
        return "report without a timestamp"
    if r.get("valid_until"):
        if t < now:
            return "report expired"
    elif (now - t).total_seconds() > max_age:
        return "report stale"
    if r.get("contradictory_evidence") and r.get("direction") not in ("LONG", "SHORT", "NEUTRAL"):
        return "report contradictory"
    return None


def _report_score(up: float, r: Mapping[str, Any]) -> float:
    d = {"LONG": 1.0, "SHORT": -1.0}.get(str(r.get("direction")), 0.0)
    return d * up * float(_f(r.get("confidence")) or 0.0)


def _orderflow(
    up: float, view: Mapping[str, Any], now: dt.datetime, report: Mapping[str, Any] | None,
               cfg: Mapping[str, Any]) -> Component:  # fmt: skip
    ob = view.get("orderbook") or {}
    imb = ob.get("imbalance") or {}
    if not ob or ob.get("data_state") in ("STALE", "NO_DATA"):
        return _missing("order book not updating", "STALE")
    s, w, ev = 0.0, 0.0, []
    fi = _f(imb.get("flow_FI_60s"))  # EXECUTED aggressor imbalance, last 60 s
    if fi is not None:
        s += 0.45 * _clip(fi * up * 200)
        w += 0.45
        ev.append(f"executed flow imbalance {fi:+.2f}")
    last = _f(ob.get("last_price"))
    buy_x = sell_x = 0.0  # executed at rows near price (pending size is NOT evidence of support)
    for r in ob.get("per_row") or []:
        p = _f(r.get("price"))
        if last is None or p is None or abs(p - last) > 20:
            continue
        ex = _f(r.get("executed")) or 0.0
        if r.get("side") == "ASK":
            buy_x += ex
        elif r.get("side") == "BID":
            sell_x += ex
    if buy_x + sell_x > 0:
        x = (buy_x - sell_x) / (buy_x + sell_x)
        s += 0.25 * _clip(x * up * 150)
        w += 0.25
        ev.append(f"executed near price: buy {buy_x:.0f} / sell {sell_x:.0f}")
    # absorption: who absorbed recently, and did price respond (absorbed against us while price keeps going = consumed)
    cb = _closed(view.get("bars") or [])
    mv = (cb[-1]["c"] - cb[-3]["c"]) * up if len(cb) >= 3 else 0.0
    ab = 0.0
    for e in (ob.get("absorption") or [])[-6:]:
        ns = e.get("ts")
        if isinstance(ns, (int, float)) and (now.timestamp() - ns / 1e9) > 180:
            continue
        ours = (e.get("side") == "BID") == (up > 0)  # bids absorbing selling help a long
        ab += 40 if ours else (-10 if mv > 0 else -40)
    if ab:
        s += 0.15 * _clip(ab)
        w += 0.15
        ev.append(f"absorption score {ab:+.0f} (price response {mv:+.1f})")
    i5 = _f(imb.get("I5"))  # PENDING book imbalance: least weight (cancellable, not proof of anything)
    if i5 is not None:
        s += 0.10 * _clip(i5 * up * 100)
        w += 0.10
    rep = _report_ok(report, now, float(cfg["report_max_age_sec"]))
    if rep is None and report is not None:
        s += 0.05 * _report_score(up, report)
        w += 0.05
    elif report is not None:
        ev.append(f"Orderbook agent: {rep} — not used")
    if w == 0:
        return _missing("no executed-flow or book data")
    sc = _clip(s / w)
    q = "HIGH" if fi is not None and buy_x + sell_x > 0 else "MEDIUM" if fi is not None else "LOW"
    lab = ("STRONG_BUYING" if up > 0 else "STRONG_SELLING") if sc >= 50 else \
          ("STRONG_SELLING" if up > 0 else "STRONG_BUYING") if sc <= -50 else "MIXED"  # fmt: skip
    return Component(sc, q, lab, ev)


def _delta_cvd(up: float, view: Mapping[str, Any]) -> Component:
    ob = view.get("orderbook") or {}
    cvd = ob.get("cvd") or {}
    cb = [b for b in _closed(view.get("bars") or []) if b["delta"] is not None]
    if len(cb) < 6 and cvd.get("slope") is None:
        return _missing("no bar delta / CVD")
    quality = "HIGH" if cvd.get("quality") == "OK" else "LOW"
    s, ev, warn = 0.0, [], False
    if len(cb) >= 6:
        r5 = cb[-5:]
        vol = sum(b["v"] for b in r5) or 1.0
        ratio = sum(float(b["delta"]) for b in r5) / vol
        s += _clip(ratio * up * 250, -50, 50)
        ev.append(f"5-bar delta {ratio:+.0%} of volume")
        now3 = sum(float(b["delta"]) for b in cb[-3:]) / 3
        prev3 = sum(float(b["delta"]) for b in cb[-6:-3]) / 3
        acc = (now3 - prev3) * up
        if abs(acc) > 0:
            s += 10 if acc > 0 else -10
            ev.append("delta accelerating" if acc > 0 else "delta decelerating")
        pull = (cb[-1]["c"] - cb[-3]["c"]) * up < 0
        if pull and now3 * up > 0:
            s += 10
            ev.append("pullback on supportive delta")
    sl = _f(cvd.get("slope"))
    if sl is not None and sl != 0:
        s += 20 if sl * up > 0 else -20
        ev.append(f"CVD slope {'with' if sl * up > 0 else 'against'} the position")
    div = str(cvd.get("divergence") or "")
    if div and ((div.startswith("BEAR") and up > 0) or (div.startswith("BULL") and up < 0)):
        s -= 25
        warn = True
        ev.append(f"CVD divergence {div} — warning, not an exit")
    c = Component(_clip(s), quality, "DIVERGENCE" if warn else "SUPPORTIVE" if s > 15 else
                  "AGAINST" if s < -15 else "FLAT", ev)  # fmt: skip
    return c


def _volume_profile(up: float, view: Mapping[str, Any], st: Mapping[str, Any]) -> Component:
    today = view.get("indicators") or {}
    prev = (view.get("previous") or [{}])[0] or {}
    last = _f((view.get("live") or {}).get("price")) or _f((view.get("orderbook") or {}).get("last_price"))
    cb = _closed(view.get("bars") or [])
    if last is None or (today.get("poc") is None and prev.get("vah") is None):
        return _missing("no volume profile (today's POC / previous value area)")
    s, ev = 0.0, []
    edge = _f(prev.get("vah") if up > 0 else prev.get("val"))
    if edge is not None:
        closes = [b["c"] for b in cb[-5:]]
        outside = [((c - edge) * up > 0) for c in closes]
        if closes and all(outside):
            s += 40
            ev.append(f"accepted {'above previous VAH' if up > 0 else 'below previous VAL'} {edge:.1f}")
        elif any(outside) and not outside[-1]:
            s -= 30
            ev.append("rejected back into the previous value area — warning")
    far = _f(prev.get("val") if up > 0 else prev.get("vah"))  # the opposite edge: acceptance beyond it is against
    if far is not None:
        closes = [b["c"] for b in cb[-5:]]
        if closes and all((c - far) * up < 0 for c in closes):
            s -= 40
            ev.append(f"accepted {'below previous VAL' if up > 0 else 'above previous VAH'} {far:.1f}")
    poc = _f(today.get("poc"))
    if poc is not None:
        s += 20 if (last - poc) * up > 0 else -20
        p0 = _f(st.get("poc_at_entry"))
        if p0 is not None and poc != p0:
            s += 20 if (poc - p0) * up > 0 else -20
            ev.append(f"developing POC {'migrating with' if (poc - p0) * up > 0 else 'migrating against'} the trade")
    for z in view.get("fast_zones") or []:
        lo, hi = _f(z.get("low")), _f(z.get("high"))
        if lo is not None and hi is not None and lo <= last <= hi:
            s += 10
            ev.append("inside a low-volume node: fast price discovery")
            break
    lab = (
        "ACCEPTANCE" if s >= 30 else ("ACCEPTANCE_AGAINST" if s <= -50 else "REJECTION") if s <= -30 else "INSIDE_VALUE"
    )
    return Component(_clip(s), "MEDIUM", lab, ev)


def _options(  # noqa: PLR0917
    up: float, view: Mapping[str, Any], st: Mapping[str, Any], now: dt.datetime,
             report: Mapping[str, Any] | None, cfg: Mapping[str, Any], bid: float | None, fut: float | None,
             delta: float | None) -> Component:  # fmt: skip
    """Thesis confirmation (chain, agent) kept apart from the held option's own profitability (efficiency)."""
    s, w, ev = 0.0, 0.0, []
    o = view.get("options") or {}
    rows = o.get("rows") or []
    if rows:
        from engine.opt.buildup import chain_buildup  # noqa: PLC0415

        cbu = chain_buildup(rows, _f((o.get("desk") or {}).get("atm_strike")))
        lean = _f(cbu.get("lean"))
        if lean is not None:
            s += 0.35 * _clip(lean * up * 100)
            w += 0.35
            ev.append(f"chain buildup lean {lean:+.2f}")
    b0, f0 = _f(st.get("eff_bid0")), _f(st.get("eff_fut0"))
    eff = None
    if bid is not None and fut is not None and b0 is not None and f0 is not None and delta:
        dfu = (fut - f0) * up
        if abs(dfu) >= 5:
            eff = (bid - b0) / (abs(delta) * dfu)
            ok = eff >= float(cfg["option_efficiency_min"])
            s += 0.35 * (40 if ok else -40)
            w += 0.35
            ev.append(f"premium tracks the index at {eff:.2f}× Δ" + ("" if ok else " — option lagging (IV / theta)"))
    iv0, iv = _f(st.get("iv_at_entry")), _f((o.get("desk") or {}).get("iv_atm"))
    if iv0 is not None and iv is not None:
        d_iv = iv - iv0
        if d_iv <= -1.5:
            s += 0.10 * -50
            w += 0.10
            ev.append(f"IV {d_iv:+.1f} pts since entry")
    rep = _report_ok(report, now, float(cfg["report_max_age_sec"]))
    if rep is None and report is not None:
        s += 0.20 * _report_score(up, report)
        w += 0.20
    elif report is not None:
        ev.append(f"Options agent: {rep} — not used")
    if w == 0:
        return _missing("no chain, option price or Options report")
    sc = _clip(s / w)
    lab = ("BULLISH_CONFIRMATION" if up > 0 else "BEARISH_CONFIRMATION") if sc >= 30 else \
          ("BEARISH_CONFIRMATION" if up > 0 else "BULLISH_CONFIRMATION") if sc <= -30 else "MIXED"  # fmt: skip
    if eff is not None and eff < float(cfg["option_efficiency_min"]):
        lab = "OPTION_DETERIORATION"
    return Component(sc, "HIGH" if w >= 0.7 else "MEDIUM", lab, ev)


def _indicators(
    up: float, view: Mapping[str, Any], now: dt.datetime, report: Mapping[str, Any] | None,
                cfg: Mapping[str, Any]) -> Component:  # fmt: skip
    s, w, ev = 0.0, 0.0, []
    vw = (view.get("ind_live") or {}).get("vwap") or {}
    last = _f((view.get("live") or {}).get("price"))
    v = _f(vw.get("value"))
    if v is not None and last is not None:
        s += 0.4 * (60 if (last - v) * up > 0 else -60)
        w += 0.4
        ev.append(f"price {'above' if last > v else 'below'} VWAP")
    sl = _f(vw.get("slope"))
    if sl is not None and sl != 0:
        s += 0.2 * (60 if sl * up > 0 else -60)
        w += 0.2
    rep = _report_ok(report, now, float(cfg["report_max_age_sec"]))
    if rep is None and report is not None:
        s += 0.4 * _report_score(up, report)
        w += 0.4
    elif report is not None:
        ev.append(f"Indicators agent: {rep} — not used")
    if w == 0:
        return _missing("no VWAP and no current Indicators report")
    return Component(_clip(s / w), "MEDIUM", "WITH" if s > 0 else "AGAINST" if s < 0 else "FLAT", ev)


def _band(h: float, b: Mapping[str, float]) -> str:
    if h >= b["strong"]:
        return "STRONG_CONTINUATION"
    if h >= b["continuation"]:
        return "CONTINUATION"
    if h >= b["neutral"]:
        return "NEUTRAL"
    if h >= b["weakening"]:
        return "WEAKENING"
    return "REVERSAL"


def new_dtme_state(entry_fut: float, view: Mapping[str, Any] | None, bid: float | None) -> dict[str, Any]:
    v = view or {}
    return {
        "band": "NEUTRAL", "pending_band": None, "pending_n": 0, "score": None, "components": {},
        "coverage": None, "quality": None, "structure": None, "last_eval": None, "last_bar": None,
        "warnings": [], "events": [], "weak_partial_done": False, "breakout_mode": False,
        "poc_at_entry": _f((v.get("indicators") or {}).get("poc")),
        "iv_at_entry": _f(((v.get("options") or {}).get("desk") or {}).get("iv_atm")),
        "eff_bid0": bid, "eff_fut0": entry_fut, "last_held_report": None, "rejected_stops": 0,
    }  # fmt: skip


def continuation(  # noqa: PLR0917
    side: str, view: Mapping[str, Any], mgmt: Mapping[str, Any], ds: dict[str, Any], cfg: Mapping[str, Any],
    now: dt.datetime, atr: float | None, reports: Mapping[str, Mapping[str, Any]] | None, bid: float | None,
    fut: float | None, delta: float | None,
) -> dict[str, Any]:  # fmt: skip
    """Score the position's continuation and update the hysteresis band in ``ds`` (the DTME state)."""
    up = 1.0 if side == "CE" else -1.0
    rp = reports or {}
    st = {**mgmt, **ds}
    comps = {
        "structure": _structure(up, view, st, cfg, atr),
        "orderflow": _orderflow(up, view, now, rp.get("orderbook"), cfg),
        "delta_cvd": _delta_cvd(up, view),
        "volume_profile": _volume_profile(up, view, st),
        "options": _options(up, view, st, now, rp.get("options"), cfg, bid, fut, delta),
        "indicators": _indicators(up, view, now, rp.get("indicators"), cfg),
    }
    w = cfg["weights"]
    present = {k: c for k, c in comps.items() if c.score is not None}
    cov = sum(float(w.get(k, 0)) for k in present)
    h = sum(float(w.get(k, 0)) * float(c.score or 0) for k, c in present.items()) / cov if cov > 0 else None
    quality = "LOW" if cov < float(cfg["min_coverage"]) else "HIGH" if cov >= 0.8 else "MEDIUM"
    raw = _band(h, cfg["bands"]) if h is not None else "NEUTRAL"
    prev = str(ds.get("band") or "NEUTRAL")
    # hysteresis (§9): upgrades at once; a downgrade by more than one step, or into a negative band, needs
    # ``persist_evals`` consecutive evaluations AND enough independent opposing components
    opposing = sum(1 for c in present.values() if (c.score or 0) <= -25 and c.quality not in ("LOW",))
    need_n = int(cfg["hysteresis"]["persist_evals"])
    need_opp = int(cfg["hysteresis"]["min_opposing_components"])
    band = prev
    if _RANK[raw] >= _RANK[prev]:
        band, ds["pending_band"], ds["pending_n"] = raw, None, 0
    else:
        neg = _RANK[raw] < 0
        if ds.get("pending_band") == raw:
            ds["pending_n"] = int(ds.get("pending_n") or 0) + 1
        else:
            ds["pending_band"], ds["pending_n"] = raw, 1
        if _RANK[prev] - _RANK[raw] == 1 and not neg:
            band = raw
        elif ds["pending_n"] >= need_n and (not neg or opposing >= need_opp) and quality != "LOW":
            band, ds["pending_band"], ds["pending_n"] = raw, None, 0
        elif neg and _RANK[prev] >= 0:
            band = "NEUTRAL" if _RANK[prev] > 0 else prev  # held back to caution, never straight to an exit band
    events = []
    if band != prev:
        if _RANK[band] >= 1 and _RANK[prev] < 1:
            events.append("CONTINUATION_CONFIRMED")
        if band == "WEAKENING":
            events.append("MOMENTUM_WEAKENING")
        if _RANK[band] < 0:
            events.append("EXIT_WARNING")
    warnings = []
    if comps["delta_cvd"].label == "DIVERGENCE":
        warnings.append("DELTA_DIVERGENCE")
    if comps["options"].label == "OPTION_DETERIORATION":
        warnings.append("OPTION_DETERIORATION")
    if comps["volume_profile"].label == "REJECTION":
        warnings.append("VALUE_AREA_REJECTION")
    if _RANK[band] < 0:
        warnings.append(band)
    if warnings and not ds.get("warnings"):
        events.append("EXIT_WARNING")
    ds.update(band=band, score=None if h is None else round(h, 1), coverage=round(cov, 2), quality=quality,
              structure=comps["structure"].label, components={k: c.out() for k, c in comps.items()},
              warnings=warnings, last_eval=now.isoformat(timespec="seconds"),
              breakout_mode="breakout=True" in comps["structure"].evidence and _RANK[band] >= 1,
              opposing=opposing)  # fmt: skip
    return {"score": ds["score"], "band": band, "raw_band": raw, "coverage": ds["coverage"], "quality": quality,
            "events": events, "warnings": warnings}  # fmt: skip


# ---------------------------------------------------------------------------------------------------------------
# Structure Engine (owner 2026-12-14): 5-minute HH / HL / LH / LL is the primary HOLD / EXIT input
# ---------------------------------------------------------------------------------------------------------------
def _ts(x: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(x))
    except ValueError:
        return None


def bars_n(bars: Sequence[Mapping[str, Any]], minutes: int, now: dt.datetime | None = None) -> list[dict[str, Any]]:
    """Closed ``minutes``-minute bars from closed 1-minute bars (a bucket is closed once its last minute closed, a
    later minute exists, or ``now`` is past its end) — no forming bar, no look-ahead."""
    cb = _closed(bars)
    out: dict[dt.datetime, dict[str, Any]] = {}
    last_t = None
    for b in cb:
        t = _ts(b["t"])
        if t is None:
            continue
        k = t.replace(minute=t.minute - t.minute % minutes, second=0, microsecond=0)
        x = out.get(k)
        if x is None:
            out[k] = {"t": k.isoformat(), "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"],
                      "delta": b["delta"], "last": t}  # fmt: skip
        else:
            x.update(h=max(x["h"], b["h"]), l=min(x["l"], b["l"]), c=b["c"], v=x["v"] + b["v"], last=t)
        last_t = t if last_t is None or t > last_t else last_t
    res = []
    for k in sorted(out):
        end = k + dt.timedelta(minutes=minutes)
        x = out[k]
        if x["last"] >= end - dt.timedelta(minutes=1) or (last_t is not None and last_t >= end) or (
                now is not None and now >= end):  # fmt: skip
            res.append({kk: v for kk, v in x.items() if kk != "last"})
    return res


S5_SCORE = {"INTACT": 80.0, "COUNTER_SWING": 30.0, "FADING": -20.0, "BREAK_PENDING": -40.0, "BROKEN": -70.0,
            "REVERSED": -100.0}  # fmt: skip


def structure5(  # noqa: PLR0917
    side: str, view: Mapping[str, Any], mgmt: Mapping[str, Any], cfg: Mapping[str, Any], atr: float | None,
    now: dt.datetime | None = None, opened: dt.datetime | None = None,
) -> dict[str, Any]:  # fmt: skip
    """The Structure Engine: is the trade's thesis still structurally valid on CONFIRMED 5-minute swings?

    Long (mirrored for a PE): INTACT (HH + HL) → HOLD; COUNTER_SWING (a lower high, the protective higher low intact)
    → HOLD / MONITOR; FADING (the protective HL probed ≥ ``hl_tests`` times without a close below) → MONITOR;
    BREAK_PENDING (one 5-minute close below HL − buffer) → EXIT candidate pending; BROKEN (the next close fails to
    reclaim, or the break bar displaced ≥ ``displacement_atr5`` × ATR5) → EXIT candidate; REVERSED (LH + LL) → strong
    EXIT evidence. BUILDING: fewer confirmed 5-minute swings than a judgement needs (the approved stop protects).
    The 15-minute swings are context only.

    Only structure that formed while the trade was open can end it (fix 2026-12-14, replay 32a7e3f, 8 Dec 09:40
    absorption_breakout closed 2 minutes after entry as REVERSED on swings from before the entry): with ``opened``
    given, a break counts only on 5-minute bars of the entry bucket or later, and REVERSED needs its new extreme in
    the trade's adverse direction (the lower low for a long) to be a swing at or after the entry bucket. A reversal
    or turn entry is taken against the prior structure by design; that prior structure is not new evidence."""
    c5 = cfg.get("structure5") or DEFAULTS["structure5"]
    up = 1.0 if side == "CE" else -1.0
    b5 = bars_n(view.get("bars") or [], 5, now)
    k = int(c5["pivot_bars"])
    atr5 = atr * math.sqrt(5) if atr and atr > 0 else None
    if atr5 is None and len(b5) >= 3:
        atr5 = sum(b["h"] - b["l"] for b in b5[-6:]) / len(b5[-6:])
    buf = float(c5["buffer_atr5_k"]) * (atr5 or 0.0)
    highs, lows = confirmed_swings(b5, k)
    ext: dict[str, Any] = {"bars5": len(b5), "buffer_pts": round(buf, 2),
                           "atr5": None if atr5 is None else round(atr5, 2)}  # fmt: skip
    # 15-minute context: the direction of the last two confirmed 15-minute swing highs and lows
    b15 = bars_n(view.get("bars") or [], 15, now)
    h15, l15 = confirmed_swings(b15, int(c5["ctx15_pivot"]))
    ctx = 0
    if len(h15) >= 2 and len(l15) >= 2:
        dh, dl = (h15[-1][1] - h15[-2][1]) * up, (l15[-1][1] - l15[-2][1]) * up
        ctx = 1 if dh > 0 and dl > 0 else -1 if dh < 0 and dl < 0 else 0
    ext["ctx15"] = {1: "WITH", -1: "AGAINST", 0: "MIXED"}[ctx]
    prot_sw, opp_sw = (lows, highs) if up > 0 else (highs, lows)
    if not prot_sw or len(b5) < 2 * k + 2:
        return {"state": "BUILDING", "score": None, "pattern": None, "protective": None, **ext}
    prot = prot_sw[-1][1]
    level = prot - up * buf
    pat = []
    if len(opp_sw) >= 2:  # the swings in the trade's direction (highs for a long)
        d = (opp_sw[-1][1] - opp_sw[-2][1]) * up
        pat.append(("HH" if up > 0 else "LL") if d > 0 else ("LH" if up > 0 else "HL") if d < 0 else "EQ")
    if len(prot_sw) >= 2:
        d = (prot_sw[-1][1] - prot_sw[-2][1]) * up
        pat.append(("HL" if up > 0 else "LH") if d > 0 else ("LL" if up > 0 else "HH") if d < 0 else "EQ")
    t_prot = prot_sw[-1][0]
    t0 = None if opened is None else opened.replace(minute=opened.minute - opened.minute % 5, second=0, microsecond=0)

    def _since(t: Any) -> bool:
        tt = _ts(t)
        return t0 is None or (tt is not None and tt >= t0)

    after = [b for b in b5 if str(b["t"]) > str(t_prot) and _since(b["t"])]
    beyond = [i for i, b in enumerate(after) if (b["c"] - level) * up < 0]
    state = "INTACT"
    against_pat = (up > 0 and pat == ["LH", "LL"]) or (up < 0 and pat == ["HL", "HH"])
    counter = (up > 0 and pat[:1] == ["LH"]) or (up < 0 and pat[:1] == ["HL"])
    if beyond:
        i0 = beyond[0]
        brk = after[i0]
        disp = (level - brk["c"]) * up
        reclaimed = any((b["c"] - level) * up >= 0 for b in after[i0 + 1 :])
        following = after[i0 + 1 :]
        if reclaimed:
            state = "INTACT" if not counter else "COUNTER_SWING"
            ext["reclaimed"] = True
        elif following or (atr5 and disp >= float(c5["displacement_atr5"]) * atr5):
            state = "BROKEN"
        else:
            state = "BREAK_PENDING"
        ext["break"] = {"t": str(brk["t"])[11:16], "close": brk["c"], "displacement_pts": round(disp, 2)}
    if state in ("INTACT", "COUNTER_SWING"):
        probes = sum(1 for b in after if (b["l"] if up > 0 else b["h"]) * up <= (prot + up * buf) * up)
        ext["probes"] = probes
        if probes >= int(c5["hl_tests"]):
            state = "FADING"
        elif counter:
            state = "COUNTER_SWING"
    if against_pat and _since(prot_sw[-1][0]):  # LH + LL (long) confirmed, its new low made during the trade
        state = "REVERSED"
    elif against_pat:
        ext["prior_structure_against"] = True  # the pattern predates the entry: context, not an exit
    return {"state": state, "score": S5_SCORE[state], "pattern": "+".join(pat) or None, "protective": round(prot, 2),
            "protective_t": str(t_prot)[11:16], "exit_level": round(level, 2), **ext}  # fmt: skip


def confirmation(  # noqa: PLR0917
    ds: Mapping[str, Any], cfg: Mapping[str, Any], gamma: Mapping[str, Any] | None = None, side: str = "CE",
    fut: float | None = None, range_pts: float | None = None,
) -> dict[str, Any]:  # fmt: skip
    """The Confirmation Engine: order flow, delta / CVD, options, indicators and volume profile (the continuation
    components WITHOUT structure, renormalised), plus the gamma regime's pin / acceleration evidence."""
    w = {k: v for k, v in (cfg.get("weights") or {}).items() if k != "structure"}
    comps = ds.get("components") or {}
    num = den = 0.0
    for k, wt in w.items():
        sc = (comps.get(k) or {}).get("score")
        if sc is not None:
            num += float(wt) * float(sc)
            den += float(wt)
    c = num / den if den > 0 else None
    ev = []
    gam: Mapping[str, Any] = gamma or {}
    g = gam.get("g")
    if c is not None and g is not None and fut is not None and range_pts:
        up = 1.0 if side == "CE" else -1.0
        basis = float(gam["basis"]) if isinstance(gam.get("basis"), (int, float)) else 0.0
        wall = gam.get("call_wall") if up > 0 else gam.get("put_wall")
        if g >= 0.2 and wall is not None and 0 <= (float(wall) + basis - fut) * up <= PIN_ROOM_R5 * range_pts:
            c -= 20.0 * float(g)
            ev.append(f"positive gamma pin: {'call' if up > 0 else 'put'} wall {float(wall):g} within reach")
        flip = gam.get("flip")
        if g <= -0.2 and flip is not None and (fut - (float(flip) + basis)) * up > 0:
            c += 10.0 * abs(float(g))
            ev.append("negative gamma beyond the flip in the trade's direction: moves extend")
        c = _clip(c)
    return {"score": None if c is None else round(c, 1), "coverage": round(den, 2), "evidence": ev}


PIN_ROOM_R5 = 0.15  # = engine/strat/day_context.py PIN_ROOM_R


# ---------------------------------------------------------------------------------------------------------------
# Structural trailing stop (§6)
# ---------------------------------------------------------------------------------------------------------------
def _round_tick(x: float, tick: float, up: float) -> float:
    """Round a protective stop AWAY from price to the tick (never tighter than computed by rounding)."""
    n = x / tick
    return round((math.floor(n) if up > 0 else math.ceil(n)) * tick, 2)


def structural_trail(  # noqa: PLR0917
    side: str, view: Mapping[str, Any], mgmt: Mapping[str, Any], cfg: Mapping[str, Any],
    atr: float | None, fut: float | None, opened: dt.datetime | None,
) -> tuple[float | None, str]:  # fmt: skip
    """Candidate stop = latest confirmed 5-minute higher low − buffer (long) / lower high + buffer (short), only from
    swings confirmed AFTER entry; buffer = max(k·ATR, the Structure Engine's 5-minute volatility buffer). Owner
    2026-12-14: the 5-minute structure decides HOLD / EXIT, so a 1-minute swing no longer moves the stop (a 1-minute
    trail was an ordinary exit on 1-minute structure). Returns (candidate or None, why)."""
    if fut is None or not atr or atr <= 0:
        return None, "no index price / ATR"
    up = 1.0 if side == "CE" else -1.0
    c5 = cfg.get("structure5") or DEFAULTS["structure5"]
    cb = bars_n(view.get("bars") or [], 5)
    highs, lows = confirmed_swings(cb, int(c5["pivot_bars"]))
    buf = max(float(cfg["trail_atr_k"]) * atr, float(c5["buffer_atr5_k"]) * atr * math.sqrt(5))
    sw = lows if up > 0 else highs
    if opened is not None:
        t0 = opened.isoformat(timespec="seconds")[:16]
        sw = [x for x in sw if str(x[0])[:16] >= t0]
    if not sw:
        return None, "no swing confirmed since entry"
    if len(sw) >= 2 and (sw[-1][1] - sw[-2][1]) * up <= 0:
        return None, "latest swing is not a higher low" if up > 0 else "latest swing is not a lower high"
    cand = sw[-1][1] - up * buf
    if (fut - cand) * up < float(cfg["trail_min_gap_atr"]) * atr:
        return None, "would sit inside the noise band"
    return _round_tick(cand, float(cfg["tick"]), up), (
        f"confirmed 5-min swing {sw[-1][1]:.1f} at {str(sw[-1][0])[11:16]}")  # fmt: skip


# ---------------------------------------------------------------------------------------------------------------
# C. Intelligent Exit Decision Engine (+ B. profit-taking stages)
# ---------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Decision:
    kind: str  # HOLD | PROTECT | PARTIAL_EXIT | CLOSE
    reason: str = ""
    stop_fut: float | None = None
    lots: int = 0  # PARTIAL_EXIT: lots to sell; CLOSE: all remaining
    emergency: bool = False
    rejected_stop: float | None = None  # a wider stop proposal that was refused (TEST 9)
    triggered: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "reason": self.reason, "stop_fut": self.stop_fut, "lots": self.lots,
                "emergency": self.emergency, "rejected_stop": self.rejected_stop,
                "triggered": list(self.triggered)}  # fmt: skip


def _partial_lots(lots: int, frac: float) -> int:
    if lots < 2:
        return 0
    return max(1, min(lots - 1, math.floor(lots * frac)))


def decide(
    mgmt: dict[str, Any], ds: dict[str, Any], cfg: Mapping[str, Any], *, side: str, fut: float | None,
    bid: float | None, atr: float | None, now: dt.datetime, hard_flat: dt.time, lots: int,
    opened: dt.datetime | None, view: Mapping[str, Any] | None, hard_loss: bool = False,
    time_stop_min: float | None = None, paid_premium: float | None = None, target_premium: float | None = None,
    day_ctx: Mapping[str, Any] | None = None,
) -> Decision:  # fmt: skip
    """One management decision on the CURRENT remaining ``lots``. Mutates ``mgmt`` (stops, flags, best price) and
    ``ds``. Continuous checks (flat / risk / stops) come first with no confirmation delay; the continuation
    band (refreshed by ``continuation``) only shapes objectives, partials and the structural exit."""
    up = 1.0 if side == "CE" else -1.0
    if now.time() >= hard_flat:
        return Decision("CLOSE", "HARD_FLAT", lots=lots, triggered=("HARD_FLAT",))
    if hard_loss:
        return Decision("CLOSE", "MAX_LOSS_EMERGENCY", lots=lots, emergency=True, triggered=("HARD_LOSS_LIMIT",))
    bs = mgmt.get("backstop_premium")
    if fut is None:
        if bid is not None and bs is not None and bid <= float(bs):
            return Decision("CLOSE", "PREMIUM_BACKSTOP", lots=lots, triggered=("PREMIUM_BACKSTOP",))
        return Decision("HOLD", "NO_INDEX_PRICE")
    stop = float(mgmt["stop_fut"])
    if (fut - stop) * up <= 0:
        why = "TRAIL" if mgmt.get("trailing") or mgmt.get("t1_done") else (
            "BREAKEVEN_STOP" if mgmt.get("be_done") else "STOP")  # fmt: skip
        return Decision("CLOSE", why, lots=lots, triggered=("APPROVED_STOP",))
    if bid is not None and bs is not None and bid <= float(bs):
        return Decision("CLOSE", "PREMIUM_BACKSTOP", lots=lots, triggered=("PREMIUM_BACKSTOP",))
    best = float(mgmt["best_fut"])
    mgmt["best_fut"] = round(max(best, fut) if up > 0 else min(best, fut), 2)
    band = str(ds.get("band") or "NEUTRAL")
    rank = _RANK[band]
    v = view or {}
    # ---- Trade Exit Engine (owner 2026-12-14): the 5-minute Structure Engine is primary, the Confirmation Engine
    # secondary; the hard rules above (flat, loss, approved stop, backstop) stay independent and come first ----
    gain0 = (fut - float(mgmt["entry_fut"])) * up
    s5 = structure5(side, v, mgmt, cfg, atr, now, opened)
    dc_ = day_ctx or {}
    gm = dict(dc_.get("gamma") or {})
    od = (v.get("options") or {}).get("desk") or {}
    ref = _f(od.get("underlying_ref"))
    gm["basis"] = None if ref is None else fut - ref  # walls / flip are spot strikes; the position is on futures
    er = dc_.get("expected_range") or {}
    conf = confirmation(ds, cfg, gm, side, fut, _f(er.get("range_eff_pts")))
    c5 = cfg.get("structure5") or DEFAULTS["structure5"]
    st5, cs = s5["state"], conf["score"]
    w5 = float(c5["primary_weight"])
    blend = None if s5["score"] is None or cs is None else round(w5 * s5["score"] + (1 - w5) * cs, 1)
    stage = ("REVERSED" if st5 == "REVERSED" else "REVERSAL_DEVELOPING" if st5 in ("BROKEN", "BREAK_PENDING") else
             "FADING" if st5 == "FADING" else "SLOWING" if cs is not None and cs < 0 else
             "CONTINUING" if st5 in ("INTACT", "COUNTER_SWING") else "BUILDING")  # fmt: skip
    verdict = {"INTACT": "HOLD", "COUNTER_SWING": "HOLD_MONITOR", "FADING": "MONITOR", "BREAK_PENDING": "MONITOR",
               "BROKEN": "EXIT_CANDIDATE", "REVERSED": "EXIT", "BUILDING": "HOLD"}[st5]  # fmt: skip
    ds["structure5"], ds["confirmation"] = s5, conf
    ds["exit_engine"] = {"structure_state": st5, "stage": stage, "confirmation": cs, "blend": blend,
                         "verdict": verdict, "ctx15": s5.get("ctx15"), "gamma": gm.get("regime")}  # fmt: skip
    if st5 == "REVERSED" and (cs is None or cs <= float(c5["close_conf_max"])):
        return Decision("CLOSE", "STRUCTURE_REVERSED_5M", lots=lots,
                        triggered=("STRUCTURE_5M_REVERSED", f"pattern {s5.get('pattern')}", f"C={cs}"))  # fmt: skip
    if st5 == "BROKEN":
        ctx_against = s5.get("ctx15") == "AGAINST"
        if cs is not None and (cs <= float(c5["against_conf"]) or (ctx_against and cs <= 0)):
            return Decision("CLOSE", "STRUCTURE_BROKEN_5M", lots=lots,
                            triggered=("STRUCTURE_5M_BROKEN", f"beyond {s5.get('exit_level')}", f"C={cs}",
                                       f"15m {s5.get('ctx15')}"))  # fmt: skip
        if lots >= 2 and not ds.get("partial5_done"):
            ds["partial5_done"] = True
            n = _partial_lots(lots, float(cfg["partial_frac"]))
            if n > 0:
                if gain0 > 0:
                    _breakeven(mgmt)
                return Decision("PARTIAL_EXIT", "STRUCTURE_BROKEN_5M_PARTIAL", float(mgmt["stop_fut"]), lots=n,
                                triggered=("STRUCTURE_5M_BROKEN", f"C={cs} not confirming"))  # fmt: skip
    # the 1-minute structural invalidation is an early warning: it may close only when the 5-minute structure is not
    # intact (owner: the 1-minute feed must not trigger an ordinary exit against intact 5-minute structure)
    struct_ok = st5 in ("INTACT", "COUNTER_SWING", "FADING")
    # structural invalidation: price closed beyond the protective swing AND the hysteresis band says REVERSAL AND
    # executed flow and delta are both against — never the score alone, never one agent (§7)
    comps = ds.get("components") or {}
    of, dc = (comps.get("orderflow") or {}).get("score"), (comps.get("delta_cvd") or {}).get("score")
    if (not struct_ok and ds.get("structure") == "REVERSING" and band == "REVERSAL" and ds.get("quality") != "LOW"
            and (ds.get("score") or 0) <= float(cfg["invalidation_score"])
            and of is not None and of <= -25 and dc is not None and dc <= -25):  # fmt: skip
        return Decision("CLOSE", "STRUCTURAL_INVALIDATION", lots=lots,
                        triggered=("STRUCTURE_BROKEN", "REVERSAL_BAND", "EXECUTED_FLOW_AGAINST",
                                   "DELTA_AGAINST"))  # fmt: skip
    gain = (float(mgmt["best_fut"]) - float(mgmt["entry_fut"])) * up
    risk = max(float(mgmt["risk_pts"]), 1e-6)
    t1_hit = (fut - float(mgmt["t1_fut"])) * up >= 0 or (
        target_premium is not None and bid is not None and bid >= float(target_premium))  # fmt: skip
    # stage 2 — the plan's objective: book part, keep the runner (stop to breakeven first)
    if not mgmt.get("t1_done") and t1_hit:
        mgmt["t1_done"] = True
        _breakeven(mgmt)
        n = _partial_lots(lots, float(cfg["partial_frac"]))
        if n > 0:
            mgmt["state"] = "PARTIAL_EXIT"
            return Decision("PARTIAL_EXIT", "TARGET1", float(mgmt["stop_fut"]), lots=n, triggered=("OBJECTIVE_T1",))
        if rank >= 1 or mgmt.get("runner_one_lot") or ds.get("breakout_mode"):
            mgmt["state"] = "RUNNER"
            return Decision("PROTECT", "TARGET1_RUNNER", float(mgmt["stop_fut"]), triggered=("OBJECTIVE_T1", band))
        return Decision("CLOSE", "TARGET", lots=lots, triggered=("OBJECTIVE_T1", band))
    # the full objective: closes only when continuation is no longer supportive (no fixed ceiling on a runner)
    if mgmt.get("t1_done") and (fut - float(mgmt["t2_fut"])) * up >= 0 and rank < 1 and not ds.get("breakout_mode"):
        return Decision("CLOSE", "TARGET2", lots=lots, triggered=("OBJECTIVE_T2", band))
    # deterioration without a confirmed reversal: book once (in profit, ≥ 2 lots, strategy allows partials)
    if (cfg.get("weak_partial") and band == "WEAKENING" and not ds.get("weak_partial_done") and lots >= 2
            and st5 not in ("INTACT", "COUNTER_SWING")
            and gain >= risk and (fut - float(mgmt["entry_fut"])) * up > 0):  # fmt: skip
        ds["weak_partial_done"] = True
        n = _partial_lots(lots, float(cfg["partial_frac"]))
        if n > 0:
            _breakeven(mgmt)
            return Decision("PARTIAL_EXIT", "WEAKENING", float(mgmt["stop_fut"]), lots=n,
                            triggered=("MOMENTUM_WEAKENING", f"H={ds.get('score')}"))  # fmt: skip
    # stage 1 / 3 — protection: breakeven at +1R, then the structural trail; never wider, never beyond stop0
    moved, why, rejected = False, "", None
    if not mgmt.get("be_done") and gain >= risk:
        moved = _breakeven(mgmt)
        why = "BREAKEVEN"
    if mgmt.get("be_done") or mgmt.get("t1_done"):
        cand, cwhy = structural_trail(side, v, mgmt, cfg, atr, fut, opened)
        if cand is not None:
            cur = float(mgmt["stop_fut"])
            if (cand - cur) * up >= float(cfg["min_stop_move"]):
                mgmt["stop_fut"], mgmt["trailing"] = cand, True
                moved, why = True, f"STRUCTURAL_TRAIL ({cwhy})"
            elif (cand - cur) * up < 0:
                rejected = cand  # wider than the approved stop: refused (TEST 9)
                ds["rejected_stops"] = int(ds.get("rejected_stops") or 0) + 1
    if moved:
        mgmt["state"] = "RUNNER" if mgmt.get("t1_done") else "PROTECTING"
        return Decision("PROTECT", why, float(mgmt["stop_fut"]), rejected_stop=rejected, triggered=(why.split(" ")[0],))
    # maximum holding rule (the strategy's time stop: not paid by then) — waived while continuation is confirmed
    if (not mgmt.get("t1_done") and time_stop_min is not None and opened is not None and paid_premium is not None
            and bid is not None and (now - opened).total_seconds() / 60 >= float(time_stop_min)
            and bid < float(paid_premium)):  # fmt: skip
        return Decision("CLOSE", "TIME_STOP", lots=lots, triggered=("MAX_HOLDING_TIME", band))
    if mgmt.get("state") == "OPEN":
        mgmt["state"] = "HOLDING"
    return Decision("HOLD", band, rejected_stop=rejected)


def _breakeven(m: dict[str, Any]) -> bool:
    up = 1.0 if m["side"] == "CE" else -1.0
    be = float(m["entry_fut"]) + up * float(m.get("be_pts") or 0.0)
    m["be_done"] = True
    if (be - float(m["stop_fut"])) * up > 0:
        m["stop_fut"] = round(be, 2)
        return True
    return False


def load_config_rows(dsn: str | None) -> dict[str, Any]:
    """``galadriel.dtme_config`` (key → jsonb value) when the database answers; {} otherwise (DEFAULTS stand)."""
    if not dsn:
        return {}
    try:
        import psycopg  # noqa: PLC0415

        with psycopg.connect(dsn, autocommit=True, connect_timeout=3) as conn:
            rows = conn.execute("SELECT key, value FROM galadriel.dtme_config").fetchall()
    except Exception:  # unreachable / not migrated: the defaults stand
        return {}
    return {str(k): v for k, v in rows}
