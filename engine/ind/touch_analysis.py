"""Who won each touch of a support / resistance level, on 5-minute candles (owner 2026-12-17 08:30).

Display only: it trades nothing and changes no existing calculation. Levels come from the frozen level map
(engine/ind/level_map.py, unchanged). Bar delta, footprint cells and volume come from the classified prints as the
chart already shows them. Order-book imbalance comes from the Orderbook desk, the chain from the options view, and
the buildup classes from engine/opt/buildup.py. All of these are read as they are.

A TOUCH is a 5-minute candle (09:15, 09:20 … IST, built from the 1-minute bars) that reaches a level's band, widened
by ``NEAR_PTS`` on each side (owner 2026-12-17 08:45: candles whose body lies on the level count too). Each touch
records its type:
* ``WICK`` — only a wick reaches the band (the classic touch / probe);
* ``BODY_ON_LEVEL`` — the open–close body overlaps the band (price sat on the level);
* ``CROSS`` — the body opens on one side of the band and closes on the other (a break through it in one candle);
* ``NEAR`` — within ``NEAR_PTS`` of the band without reaching it (the level was tested from just outside).
The touching candle is analysed while it forms; the verdict is FINAL when the candle has closed, i.e. once the
next 5-minute candle has started. Only final touches are drawn as bubbles; the forming one is reported as ``live``.

Factors, + = buyers, each in −1 … +1 (weights are research priors, not measured; a missing input is left out and the
weights renormalised; ``coverage`` says how much of the full weight was available):

* outcome (0.20) — the close against the band. From above (a support test): close ≥ band low = held (+1), close below
  = broke (−1); from below mirrored. A close back inside after the previous 5-minute close was beyond the band is a
  FAILED BREAKOUT / BREAKDOWN (±1 for the defender, reported).
* close location (0.10) — CLV = (c − l)/(h − l); 2·CLV − 1.
* rejection (0.10) — the wick into the level: lower-wick share − upper-wick share of the range.
* delta (0.15) — the candle's delta as a z-score against today's earlier 5-minute deltas: tanh(z / 1.5).
* CVD (0.05) — the last three 5-minute deltas (CVD slope) as a z-score; plus a divergence flag (a new low into
  support with a higher CVD low, or a new high into resistance with a lower CVD high: ±0.5).
* footprint at the level (0.15) — the cells inside the band: aggression r = (bought − sold)/(bought + sold). When the
  attacker was the aggressor (r against the test's side) and the level held, that is ABSORPTION by the defender:
  defender side × |r|; otherwise r.
* volume (0.05) — relative volume (against today's median 5-minute volume) amplifies the delta's side:
  sign(delta) · clip(rv − 1, 0, 1); also reported against the previous touch of the same level (more / less).
* order book (0.05) — the mean level-5 book imbalance sampled while the candle formed.
* options at the level (0.15) — the two strikes nearest the level (futures → spot at the chain's basis):
  - each leg's buildup over the candle (premium change, OI change → engine/opt/buildup classify / LEG_LEAN: long
    buildup, short buildup = writing, long unwinding, short covering), weighted by |ΔOI|;
  - and who is winning there (below): put writers winning +, call writers winning −.
* futures buildup over the candle (0.05) — futures price change and OI change → the same classes (when the futures
  OI is available).

Writers at each level (all the time, not only at touches), measured SINCE 09:15 (owner 2026-12-17 11:48; it was
against yesterday's close, which read "call writers winning" all day on a session that rallied from a gap-down open):
the baseline is the first trade-expiry chain recorded at or after 09:15 IST. At the level's strike (the one nearest the
level's spot equivalent; both neighbours when the level sits between strikes), a writer side is WINNING when OI was
added since 09:15 (ΔOI > 0) AND its premium fell more than time decay alone explains: Δpremium − θ·f < −max(0.5,
1% of the 09:15 premium), with θ the feed's per-day theta and f the elapsed share of the session (minutes since 09:15 /
375). A call falling while the market rose, or a put falling while it fell, passes; a premium that only decayed does
not. The score is the ΔOI of the winning side(s), compared. Before the baseline exists the state is NO_BASELINE.
Greeks shown: gamma × OI (pin / magnet) and delta-weighted OI change since 09:15.

Verdict: S = Σ wᵢsᵢ / Σ wᵢ. BUYERS if S > 0, SELLERS if S < 0. If |S| < 0.05 the candle's own close against open
breaks the tie (marked marginal). Score = round(100·|S|).

Per level: touches, buyers / sellers wins, the dominant side (summed S), mean score, whether the last touch
rejected, the delta from the first touch's candle start until now (1-minute deltas, live), the writers, and a hold
probability for the next touch. The probability is the Beta(1, 1) posterior mean of the defender's wins:
(holds + 1)/(touches + 2).
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

from engine.opt.buildup import LEG_LEAN, NAME, classify

__all__ = ["WEIGHTS", "TouchAnalyzer", "bars_5m"]

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
OPEN_MIN = 9 * 60 + 15
WEIGHTS = {"outcome": 0.20, "close_location": 0.10, "rejection": 0.10, "delta": 0.15, "cvd": 0.05,
           "footprint": 0.15, "volume": 0.05, "orderbook": 0.05, "options": 0.15, "futures": 0.05}  # fmt: skip
TIE = 0.05
NEAR_PTS = 2.0  # a candle within 2 index points of a band counts as testing it (NEAR)
CELL = 5.0  # footprint rows are 5 index points (the chart draws [p, p + 5))
STEP = 50.0  # Nifty strike step
SYSTEM_DELTA_BAND = (0.45, 0.65)  # the trend / ORB strategies' delta band (agents/trend.py, agents/orb.py)


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _ist(t: Any) -> dt.datetime | None:
    if isinstance(t, str):
        try:
            t = dt.datetime.fromisoformat(t)
        except ValueError:
            return None
    if not isinstance(t, dt.datetime):
        return None
    return t.astimezone(IST) if t.tzinfo is not None else t.replace(tzinfo=IST)


def bars_5m(bars: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """1-minute bars → 5-minute candles aligned to 09:15 IST, by aggregation only (O first, H max, L min, C last,
    volume / delta summed, footprint cells merged). A 5-minute candle is forming while any of its minutes is."""
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for b in bars:
        t = _ist(b.get("t"))
        o, h, lo, c = (_f(b.get(k)) for k in ("o", "h", "l", "c"))
        if t is None or None in (o, h, lo, c):
            continue
        m = t.hour * 60 + t.minute
        start = OPEN_MIN + (m - OPEN_MIN) // 5 * 5
        if cur is None or cur["start"] != start or cur["day"] != t.date():
            if cur is not None:
                out.append(cur)
            st = t.replace(hour=start // 60, minute=start % 60, second=0, microsecond=0)
            cur = {"day": t.date(), "start": start, "t": st.isoformat(), "o": o, "h": h, "l": lo, "c": c, "v": 0.0,
                   "delta": 0.0, "delta_known": False, "cells": {}, "forming": False, "minutes": 0}  # fmt: skip
        cur["h"], cur["l"], cur["c"] = max(cur["h"], h), min(cur["l"], lo), c
        cur["v"] += _f(b.get("v")) or 0.0
        d = _f(b.get("delta"))
        if d is not None:
            cur["delta"] += d
            cur["delta_known"] = True
        for cell in b.get("cells") or []:
            p0 = _f(cell[0]) if len(cell) > 0 else None
            if p0 is None:
                continue
            acc = cur["cells"].setdefault(p0, [0.0, 0.0])
            acc[0] += _f(cell[1]) or 0.0  # sold at the bid
            acc[1] += _f(cell[2]) or 0.0  # bought at the ask
        cur["forming"] = cur["forming"] or bool(b.get("forming"))
        cur["minutes"] += 1
    if cur is not None:
        out.append(cur)
    # a 5-minute candle with all five minutes closed is complete even before the next minute prints
    return out


class TouchAnalyzer:
    """One session; ``update`` on every live-view publish."""

    def __init__(self) -> None:
        self.day: dt.date | None = None
        self.final: dict[str, dict[str, Any]] = {}  # "<level id>@<5m start>" → final touch
        self.levels: dict[str, dict[str, Any]] = {}  # level id → its last seen level-map record
        self.chain_at: dict[int, dict[str, tuple[float, float]]] = {}  # 5m start → {symbol: (ltp, oi)} at its start
        self.fut_at: dict[int, tuple[float, float]] = {}  # 5m start → (futures close, futures OI) at its start
        self.ob_samples: dict[int, list[float]] = {}  # 5m start → level-5 imbalance samples while it formed
        self.open_chain: dict[str, tuple[float, float]] = {}  # symbol → (ltp, oi) in the first chain at/after 09:15
        self.open_at: str | None = None  # that chain's time (HH:MM IST)
        self.open_frac = 0.0  # elapsed share of the session since that chain (for the expected time decay)

    # -- the writers at a level (continuous) -----------------------------------------------------------------------
    @staticmethod
    def _strikes(level: float, basis: float, rows: Sequence[Mapping[str, Any]]) -> list[float]:
        """The strike at the level: the nearest to its spot equivalent, plus the other neighbour when the level sits
        between two strikes (more than a quarter of the strike step from the nearest)."""
        spot = level - basis
        ks = sorted({float(r["strike"]) for r in rows if _f(r.get("strike")) is not None},
                    key=lambda k: abs(k - spot))  # fmt: skip
        if not ks:
            return []
        grid = sorted(ks)
        steps = [b - a for a, b in itertools.pairwise(grid) if b > a]
        step = min(steps) if steps else 50.0
        return sorted(ks[:2]) if len(ks) > 1 and abs(ks[0] - spot) > step / 4 else [ks[0]]

    def _writers(self, level: float, basis: float, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        ks = self._strikes(level, basis, rows)
        legs = [r for r in rows if _f(r.get("strike")) in ks]
        base, frac = self.open_chain, self.open_frac
        win = {"CE": 0.0, "PE": 0.0}
        gex = dwo = 0.0
        detail = []
        for r in legs:
            kind, sym = str(r.get("type") or ""), str(r.get("symbol"))
            ltp, oi = _f(r.get("ltp")), _f(r.get("oi")) or 0.0
            g, d, th = _f(r.get("gamma")), _f(r.get("delta")), _f(r.get("theta"))
            if g is not None:
                gex += g * oi
            b0 = base.get(sym)
            dp = doi = decay = resid = None
            if b0 is not None and ltp is not None:
                dp, doi = ltp - b0[0], oi - b0[1]
                decay = th * frac if th is not None and abs(th) <= max(b0[0], 1.0) else 0.0
                resid = dp - decay
                if d is not None:
                    dwo += d * doi
                if kind in win and doi > 0 and resid < -max(0.5, 0.01 * b0[0]):
                    win[kind] += doi
            detail.append({"strike": r.get("strike"), "type": kind, "ltp": ltp, "oi": oi, "iv": r.get("iv"),
                           "delta": d, "gamma": g, "theta": th,
                           "premium_change_since_open": None if dp is None else round(dp, 2),
                           "oi_change_since_open": doi,
                           "decay_expected": None if decay is None else round(decay, 2),
                           "premium_change_ex_decay": None if resid is None else round(resid, 2)})  # fmt: skip
        tot = win["CE"] + win["PE"]
        if not base:
            side, s = "NO_BASELINE", 0.0
        elif tot <= 0:
            side, s = "NO_WRITER_WINNING", 0.0
        else:
            s = (win["PE"] - win["CE"]) / tot
            side = "PUT_WRITERS_WINNING" if s > 0.15 else "CALL_WRITERS_WINNING" if s < -0.15 else "BOTH_WRITING"
        return {"strikes": ks, "state": side, "lean": round(s, 3), "since": self.open_at,
                "put_oi_added_winning": win["PE"], "call_oi_added_winning": win["CE"], "gamma_oi": round(gex, 2),
                "delta_weighted_oi_change": round(dwo, 1), "legs": detail}  # fmt: skip

    # -- one touch --------------------------------------------------------------------------------------------------
    def _analyse(self, lv: Mapping[str, Any], b: Mapping[str, Any], prev: Mapping[str, Any] | None,
                 hist: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any]) -> dict[str, Any]:  # fmt: skip
        lo_b, hi_b, px = float(lv["low"]), float(lv["high"]), float(lv["price"])
        o, h, lo, c, v = float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]), float(b["v"])
        bt, bb = max(o, c), min(o, c)
        if (o < lo_b and c > hi_b) or (o > hi_b and c < lo_b):
            touch_type = "CROSS"
        elif bb <= hi_b and bt >= lo_b:
            touch_type = "BODY_ON_LEVEL"
        elif lo <= hi_b and h >= lo_b:
            touch_type = "WICK"
        else:
            touch_type = "NEAR"
        rng = max(h - lo, 1e-9)
        from_above = o >= px if prev is None else float(prev["c"]) >= px
        side = 1 if from_above else -1  # +1: price came down to the level (a support test) — the defender is buyers
        s: dict[str, float] = {}
        notes: list[str] = []
        # outcome
        prev_beyond = prev is not None and ((from_above and float(prev["c"]) < lo_b) or
                                            (not from_above and float(prev["c"]) > hi_b))  # fmt: skip
        if from_above:
            held = c >= lo_b
            outcome = ("FAILED_BREAKDOWN" if prev_beyond else "HELD") if held else "BROKE_DOWN"
        else:
            held = c <= hi_b
            outcome = ("FAILED_BREAKOUT" if prev_beyond else "HELD") if held else "BROKE_UP"
        s["outcome"] = side * 1.0 if held else -side * 1.0
        rejected = held and ((from_above and (min(o, c) - lo) / rng >= 0.4) or
                             (not from_above and (h - max(o, c)) / rng >= 0.4))  # fmt: skip
        if prev_beyond and held:
            notes.append(f"{outcome.replace('_', ' ').lower()} (fakeout: the previous candle closed beyond the level)")
        # price action
        s["close_location"] = 2 * (c - lo) / rng - 1
        s["rejection"] = ((min(o, c) - lo) - (h - max(o, c))) / rng
        # delta and CVD (statistics against today's earlier 5-minute candles)
        ds = [float(x["delta"]) for x in hist if x.get("delta_known")]
        d = float(b["delta"]) if b.get("delta_known") else None
        dz = None
        if d is not None and len(ds) >= 3:
            sd = statistics.pstdev(ds) or 1.0
            dz = (d - statistics.fmean(ds)) / sd
            s["delta"] = math.tanh(dz / 1.5)
            last3 = [*ds[-2:], d]
            cz = sum(last3) / (sd * math.sqrt(len(last3)))
            cvd_s = math.tanh(cz / 1.5)
            div = 0.0
            lows = [float(x["l"]) for x in hist[-6:]]
            highs = [float(x["h"]) for x in hist[-6:]]
            cum = 0.0
            cvd_path = []
            for x in hist[-6:]:
                cum += float(x["delta"]) if x.get("delta_known") else 0.0
                cvd_path.append(cum)
            cvd_now = cum + d
            if from_above and lows and lo < min(lows) and cvd_path and cvd_now > min(cvd_path):
                div = 0.5
                notes.append("bullish CVD divergence (new low, higher CVD)")
            if not from_above and highs and h > max(highs) and cvd_path and cvd_now < max(cvd_path):
                div = -0.5
                notes.append("bearish CVD divergence (new high, lower CVD)")
            s["cvd"] = _clip(cvd_s + div)
        elif d is not None:
            s["delta"] = _clip(d / max(v, 1.0) * 3)
        # footprint inside the band
        sold = bought = 0.0
        for p0, (sb, ba) in (b.get("cells") or {}).items():
            if p0 + CELL > lo_b and p0 <= hi_b:
                sold, bought = sold + sb, bought + ba
        absorption = False
        if sold + bought > 0:
            r = (bought - sold) / (sold + bought)
            if r * side < 0 and held:
                absorption = True
                s["footprint"] = side * abs(r)
                notes.append(f"absorption by {'buyers' if side > 0 else 'sellers'} at the level "
                             f"({'selling' if side > 0 else 'buying'} aggression held)")  # fmt: skip
            else:
                s["footprint"] = r
        # volume
        vols = [float(x["v"]) for x in hist if float(x["v"]) > 0]
        rv = v / statistics.median(vols) if vols else None
        if rv is not None and d is not None:
            s["volume"] = (1 if d > 0 else -1 if d < 0 else 0) * _clip(rv - 1, 0, 1)
        # order book
        smp = self.ob_samples.get(int(b["start"])) or []
        if smp:
            s["orderbook"] = _clip(statistics.fmean(smp))
        # options at the level: buildup over the candle + the writers
        rows = ctx.get("rows") or []
        basis = float(ctx.get("basis") or 0.0)
        opt_detail: list[dict[str, Any]] = []
        wr = self._writers(px, basis, rows) if rows else None
        snap = self.chain_at.get(int(b["start"])) or {}
        if rows and snap:
            num = den = 0.0
            for r in rows:
                if _f(r.get("strike")) not in (wr or {}).get("strikes", []):
                    continue
                sym, kind = str(r.get("symbol")), str(r.get("type"))
                ltp, oi = _f(r.get("ltp")), _f(r.get("oi"))
                if sym not in snap or ltp is None or oi is None:
                    continue
                dp, doi = ltp - snap[sym][0], oi - snap[sym][1]
                cls = classify(dp, doi)
                lean = LEG_LEAN.get((kind, cls), 0.0)
                num, den = num + lean * abs(doi), den + abs(doi)
                opt_detail.append({"strike": r.get("strike"), "type": kind, "premium_change": round(dp, 2),
                                   "oi_change": doi, "pattern": cls,
                                   "meaning": NAME.get((kind, cls), "—")})  # fmt: skip
            if den > 0 or wr:
                build = num / den if den > 0 else 0.0
                s["options"] = _clip(0.6 * build + 0.4 * float((wr or {}).get("lean") or 0.0))
        elif wr and wr["state"] != "NO_WRITER_WINNING":
            s["options"] = _clip(0.4 * float(wr["lean"]))
        # futures buildup over the candle
        fut = None
        f0 = self.fut_at.get(int(b["start"]))
        f1 = ctx.get("fut_now")
        if f0 and f1 and f0[1] and f1[1]:
            fdp, fdoi = f1[0] - f0[0], f1[1] - f0[1]
            fcls = classify(fdp, fdoi)
            flean = {"LONG_BUILDUP": 1.0, "SHORT_COVERING": 0.6, "SHORT_BUILDUP": -1.0, "LONG_UNWINDING": -0.6}
            s["futures"] = flean.get(fcls, 0.0)
            fut = {"price_change": round(fdp, 2), "oi_change": fdoi, "pattern": fcls}
        # combine
        wsum = sum(WEIGHTS[k] for k in s)
        total = sum(WEIGHTS[k] * s[k] for k in s) / wsum if wsum else 0.0
        marginal = abs(total) < TIE
        buyers = total > 0 if not marginal else c >= o
        prof = ctx.get("profile") or {}
        near = [k.upper() for k in ("poc", "vah", "val") if _f(prof.get(k)) is not None
                and lo_b - CELL <= float(prof[k]) <= hi_b + CELL]  # fmt: skip
        return {
            "level_id": lv.get("id"), "level": px, "band": [lo_b, hi_b], "role": lv.get("role"),
            "level_state": lv.get("state"), "t": b["t"], "start": b["start"],
            "approach": "FROM_ABOVE" if from_above else "FROM_BELOW",
            "touch_type": touch_type, "outcome": outcome, "rejected": rejected,
            "winner": "BUYERS" if buyers else "SELLERS", "marginal": marginal, "score": round(100 * abs(total)),
            "S": round(total, 3), "coverage": round(wsum / sum(WEIGHTS.values()), 2),
            "factors": {k: round(x, 3) for k, x in s.items()}, "weights": WEIGHTS,
            "candle": {"o": o, "h": h, "l": lo, "c": c, "volume": v, "delta": d,
                       "delta_pct": None if d is None or v <= 0 else round(100 * d / v, 1),
                       "delta_z": None if dz is None else round(dz, 2),
                       "relative_volume": None if rv is None else round(rv, 2),
                       "volume_vs_previous_touch": None, "wicks": {
                           "lower": round((min(o, c) - lo) / rng, 2), "upper": round((h - max(o, c)) / rng, 2)}},
            "footprint": {"sold_at_bid_in_band": sold, "bought_at_ask_in_band": bought,
                          "aggression": None if sold + bought <= 0 else round((bought - sold) / (sold + bought), 3),
                          "absorption": absorption},
            "orderbook": {"imbalance_l5_mean": None if not smp else round(statistics.fmean(smp), 3),
                          "samples": len(smp)},
            "options": {"buildup": opt_detail, "writers": wr}, "futures": fut,
            "profile": {"near": near, "poc": prof.get("poc"), "vah": prof.get("vah"), "val": prof.get("val")},
            "notes": notes,
        }  # fmt: skip

    # -- the session ------------------------------------------------------------------------------------------------
    def update(  # noqa: PLR0917
        self, now: dt.datetime, bars: Sequence[Mapping[str, Any]], zones: Sequence[Mapping[str, Any]],
               options: Mapping[str, Any] | None, ob: Mapping[str, Any] | None, profile: Mapping[str, Any] | None,
               fut_oi: tuple[float, float] | None = None,
               open_chain: tuple[int, Mapping[str, tuple[float, float]]] | None = None) -> dict[str, Any]:  # fmt: skip
        """bars: today's 1-minute bars as the chart draws them (forming last); zones: the level map's drawn levels;
        fut_oi: (futures last price, futures OI) now; open_chain: (ns, {symbol: (ltp, oi)}) of the first trade-expiry
        chain recorded at or after 09:15 IST (the writers' baseline)."""
        if self.day != now.date():
            self.__init__()  # type: ignore[misc]
            self.day = now.date()
        if open_chain is not None and open_chain[1]:
            t0 = dt.datetime.fromtimestamp(open_chain[0] / 1e9, tz=IST)
            self.open_chain, self.open_at = dict(open_chain[1]), t0.strftime("%H:%M")
            nowi = now.astimezone(IST) if now.tzinfo else now.replace(tzinfo=IST)
            self.open_frac = max(0.0, min(1.0, (nowi - t0).total_seconds() / 60.0 / 375.0))
        drawn = {str(z["id"]) for z in zones if z.get("id") is not None}
        b5 = bars_5m(bars)
        for z in zones:
            if z.get("id") is not None:
                self.levels[str(z["id"])] = dict(z)
        opts = options or {}
        rows = [r for r in opts.get("rows") or [] if r.get("expiry") in (None, opts.get("expiry"))]
        basis = _f((opts.get("desk") or {}).get("basis")) or 0.0
        forming = b5[-1] if b5 and (b5[-1]["forming"] or b5[-1]["minutes"] < 5) else None
        if forming is not None:
            st = int(forming["start"])
            if st not in self.chain_at and rows:  # the chain as the candle began (first publish in it)
                self.chain_at[st] = {str(r.get("symbol")): (float(r["ltp"]), float(r["oi"])) for r in rows
                                     if _f(r.get("ltp")) is not None and _f(r.get("oi")) is not None}  # fmt: skip
            if st not in self.fut_at and fut_oi and fut_oi[1]:
                self.fut_at[st] = fut_oi
            i5 = _f(((ob or {}).get("imbalance") or {}).get("I5"))
            if i5 is not None:
                self.ob_samples.setdefault(st, []).append(i5)
        ctx = {"rows": rows, "basis": basis, "profile": profile or {}, "fut_now": fut_oi}
        closed = [x for x in b5 if x is not forming]
        live: list[dict[str, Any]] = []
        for i, b in enumerate(b5):
            for lid, lv in self.levels.items():
                if (
                    lv.get("state") == "RETIRED"
                    or float(b["l"]) > float(lv["high"]) + NEAR_PTS
                    or float(b["h"]) < float(lv["low"]) - NEAR_PTS
                ):
                    continue
                key = f"{lid}@{b['start']}"
                if b is forming:
                    hist = closed
                    live.append(self._analyse(lv, b, b5[i - 1] if i else None, hist, ctx))
                elif key not in self.final:
                    hist = b5[:i]
                    self.final[key] = self._analyse(lv, b, b5[i - 1] if i else None, hist, ctx)
        touches = sorted(self.final.values(), key=lambda x: (x["start"], x["level"]))
        # volume against the previous touch of the same level
        last_v: dict[str, float] = {}
        for t in touches:
            pv = last_v.get(str(t["level_id"]))
            vv = float(t["candle"]["volume"])
            t["candle"]["volume_vs_previous_touch"] = None if not pv else (
                "MORE" if vv > pv else "LESS" if vv < pv else "SAME")  # fmt: skip
            t["candle"]["previous_touch_volume"] = pv
            last_v[str(t["level_id"])] = vv
        for t in live:
            pv = last_v.get(str(t["level_id"]))
            t["candle"]["volume_vs_previous_touch"] = None if not pv else (
                "MORE" if float(t["candle"]["volume"]) > pv else "LESS")  # fmt: skip
        price = _f(bars[-1].get("c")) if bars else None
        table = self._table(touches, live, bars, rows, basis, price, drawn)
        cur = next((r for r in table if r["current"]), None)
        return {"timeframe": "5m", "touches": touches[-80:], "live": live, "levels": table,
                "current_level": None if cur is None else cur["id"],
                "favourable": self._favourable(cur, rows, price, basis), "weights": WEIGHTS}  # fmt: skip

    def _table(  # noqa: PLR0917
        self, touches: Sequence[Mapping[str, Any]], live: Sequence[Mapping[str, Any]],
               bars: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]], basis: float,
               price: float | None, drawn: set[str] | None = None) -> list[dict[str, Any]]:  # fmt: skip
        """drawn: the ids the level map draws now. Its S1–S3 / R1–R3 labels are ranks of the drawn levels at this
        moment, so a level seen earlier but no longer drawn keeps no rank (it read as a second "R3")."""
        out: list[dict[str, Any]] = []
        for lid, lv in self.levels.items():
            mine = [t for t in touches if str(t["level_id"]) == lid]
            lvl_live = next((t for t in live if str(t["level_id"]) == lid), None)
            b_w = sum(1 for t in mine if t["winner"] == "BUYERS")
            s_w = len(mine) - b_w
            tot = sum(float(t["S"]) for t in mine)
            dom = "BUYERS" if tot > 0 else "SELLERS" if tot < 0 else "—"
            holds = sum(1 for t in mine if t["outcome"] in ("HELD", "FAILED_BREAKOUT", "FAILED_BREAKDOWN"))
            first = mine[0]["t"] if mine else (lvl_live or {}).get("t")
            dsum = None
            if first is not None:
                t0 = _ist(first)
                dsum = sum(_f(x.get("delta")) or 0.0 for x in bars
                           if (tt := _ist(x.get("t"))) is not None and t0 is not None and tt >= t0)  # fmt: skip
            lo, hi = float(lv["low"]), float(lv["high"])
            on_map = drawn is None or lid in drawn
            label = (lv.get("label") or lv.get("id")) if on_map else ("S" if lv.get("role") == "SUPPORT" else "R")
            current = price is not None and lo - 3 <= price <= hi + 3
            out.append({
                "id": lid, "label": label, "drawn": on_map, "price": lv.get("price"), "low": lo, "high": hi,
                "role": lv.get("role"), "state": lv.get("state"), "flips": int(lv.get("flips") or 0),
                "flipped": int(lv.get("flips") or 0) > 0 or lv.get("state") == "FLIPPED",
                "touches": len(mine), "buyers_won": b_w, "sellers_won": s_w, "dominant": dom,
                "score": round(100 * abs(tot) / len(mine)) if mine else None,
                "last_winner": mine[-1]["winner"] if mine else None,
                "last_rejected": bool(mine[-1]["rejected"]) if mine else None,
                "delta_since_first_touch": None if dsum is None else round(dsum),
                "first_touch": None if first is None or (t0f := _ist(first)) is None else t0f.strftime("%H:%M"),
                "hold_probability": round((holds + 1) / (len(mine) + 2), 2),
                "live": None if lvl_live is None else {k: lvl_live[k] for k in ("winner", "score", "outcome")},
                "writers": None if not rows else {
                    k: v for k, v in self._writers(float(lv["price"]), basis, rows).items() if k != "legs"},
                "current": current, "dist": None if price is None else round(float(lv["price"]) - price, 1),
            })  # fmt: skip
        if not any(r["current"] for r in out) and out and price is not None:
            px = price
            near = min(out, key=lambda r: abs(float(r.get("price") or 0.0) - px))
            if abs(float(near.get("price") or 0.0) - px) <= 15:
                near["current"] = True
        return sorted(out, key=lambda r: -float(r["price"] or 0.0))

    @staticmethod
    def _favourable(cur: Mapping[str, Any] | None, rows: Sequence[Mapping[str, Any]], price: float | None,
                    basis: float) -> dict[str, Any] | None:  # fmt: skip
        """The options the trading system would use at the current level: the side the level's touches favour, and
        that side's strikes around the money with the system's own pick (delta band 0.45–0.65, tightest spread)."""
        if cur is None or not rows or price is None:
            return None
        live = cur.get("live") or {}
        who = live.get("winner") or cur.get("last_winner") or cur.get("dominant")
        role = cur.get("role")
        if who == "BUYERS":
            side, why = "CE", f"buyers {'defending' if role == 'SUPPORT' else 'attacking'} {cur['label']}"
        elif who == "SELLERS":
            side, why = "PE", f"sellers {'defending' if role == 'RESISTANCE' else 'attacking'} {cur['label']}"
        else:
            return {"level": cur["id"], "side": None, "why": "no touch verdict yet at this level", "rows": []}
        spot = price - basis
        legs = sorted((r for r in rows if r.get("type") == side and _f(r.get("strike")) is not None),
                      key=lambda r: abs(float(r["strike"]) - spot))[:5]  # fmt: skip
        lo, hi = SYSTEM_DELTA_BAND
        cands = [r for r in legs if _f(r.get("ask")) and _f(r.get("bid")) and _f(r.get("delta")) is not None]
        inside = [r for r in cands if lo <= abs(float(r["delta"])) <= hi]

        def spread(r: Mapping[str, Any]) -> float:
            a, b = float(r["ask"]), float(r["bid"])
            return (a - b) / a if a > 0 else 9.9

        pick = min(inside, key=spread) if inside else (min(cands, key=lambda r: abs(abs(float(r["delta"])) - 0.55))
                                                       if cands else None)  # fmt: skip
        out_rows = []
        for r in sorted(legs, key=lambda r: float(r["strike"])):
            oich, ch = _f(r.get("oi_change")), _f(r.get("ltp_ch"))
            cls = classify(ch or 0.0, oich or 0.0) if oich is not None and ch is not None else "NEUTRAL"
            out_rows.append({"strike": r.get("strike"), "symbol": r.get("symbol"), "ltp": r.get("ltp"),
                             "bid": r.get("bid"), "ask": r.get("ask"), "spread_pct": None if not _f(r.get("ask"))
                             else round(100 * spread(r), 2), "oi": r.get("oi"), "oi_change": oich, "iv": r.get("iv"),
                             "delta": r.get("delta"), "theta": r.get("theta"), "gamma": r.get("gamma"),
                             "today": cls, "today_meaning": NAME.get((side, cls), "—"),
                             "system_pick": pick is not None and r.get("symbol") == pick.get("symbol")})  # fmt: skip
        return {"level": cur["id"], "label": cur["label"], "side": side, "why": why,
                "delta_band": list(SYSTEM_DELTA_BAND), "rows": out_rows,
                "note": "display only — paper trading is stopped; nothing is ordered from this card"}  # fmt: skip
