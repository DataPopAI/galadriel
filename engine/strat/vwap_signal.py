"""VWAP Confluence — BUY / SELL signals for the TBT watchlist (owner 2027-01-01 01:14; design:
claude/VWAP_SIGNAL_RESEARCH.md in the project). Analysis and display only: nothing here places, proposes or sizes an
order. Galadriel buys options only, so **BUY = buy a CE, SELL = buy a PE**.

The same class runs live (gateway, one per stock, fed each closed minute) and in the backtest
(tools/vwap_signal_backtest.py, fed the stored minutes of a past session), so a replayed day gives exactly what the
live engine would have shown with the same inputs.

Per closed candle — **15 minutes** live (owner 2027-01-01 01:38: generated and shown on the 15-minute chart; ``tf=1``
keeps a 1-minute research mode) — (stage 2, TRIGGER):

* the session VWAP (the exchange's average traded price when given, else Σ typical price × volume / Σ volume from
  09:15) and its volume-weighted σ, bands ±1σ / ±2σ;
* VWAP slope over 15 minutes (in daily ATRs), closes crossing VWAP since 09:30 (with a 0.03 ATR deadband), the
  opening range (09:15–09:29), per-minute delta and CVD from the future's classified prints;
* buyer / seller traps on 1-minute and 5-minute bars from the future's footprint (engine/ob/traps.py — the detector
  behind the chart's 15-minute T, used here internally only);
* the regime: CHOP (≥ CHOP_CROSSES crosses in CROSS_WIN_MIN), TREND_UP / TREND_DOWN (≤ TREND_MAX_CROSSES crosses,
  outside the opening range, and either the VWAP sloping that way ≥ SLOPE_TREND or price held on that side of VWAP
  ≥ HELD_SIGMA σ away for HELD_MIN) or RANGE.

Playbooks (priority D > E > B > A > C; entries 09:30–15:00, one open signal a stock, COOLDOWN_MIN after an exit):

* **D trap reversal** — a newly confirmed seller (buyer) trap whose low (high) is within TRAP_NEAR_ATR of VWAP and a
  close back on the far side of VWAP → BUY (SELL); stop beyond the trap bar's extreme.
* **E opening-range breakout through VWAP** (owner 2027-01-01 01:52: HDFCBANK 30 Dec should have signalled at the
  10:00 candle) — the close outside the opening range (or ≥ BREAK_SIGMA from VWAP) and
  BREAK_MIN_CLOSES…BREAK_MAX_CLOSES consecutive closes beyond VWAP, with this candle's delta in the direction and the
  last two candles' delta ≥ BREAK_DELTA_SHARE of their volume; stop beyond the extreme of
  those two candles. Catches the start of a trend, which A (needs a trend) and B (needs closes on the other side
  first) cannot.
* **B reclaim** — three closes on one side of VWAP, then a close across it beyond the deadband with delta and the
  5-minute CVD in the same direction; not in CHOP; not against the CE / PE premium bias.
* **A trend pullback** — TREND in the direction, price has been ≥ 1σ from VWAP today, the candle reaches back to
  within PULLBACK_BAND σ of VWAP (VWAP or the 1σ band) without closing beyond VWAP, and closes in the trend's
  direction with delta, the pullback's |delta| smaller than the impulse's.
* **C band fade** — RANGE with positive GEX, price beyond −2σ (+2σ) in the last 3 bars, a close back inside with
  delta, and a seller (buyer) trap or a CVD divergence; target VWAP. Graded separately.

No entry in CHOP (any playbook). A fresh opposite trap within TRAP_NEAR_ATR ahead of price vetoes an entry. The
confirmation score (−1…1) weighs
order flow 0.25, traps 0.15, location 0.15, options bias 0.15, GEX 0.15, regime 0.15 — priors, to be graded on live
data (owner rule 2026-12-18), not tuned. A signal needs score ≥ MIN_SCORE.

Stage 3 (CONFIRM): at the next completed 5-minute bar the signal is CONFIRMED (grade A ≥ GRADE_A, else B) if that
bar closed on the signal's side of VWAP (C: back inside the 2σ band) with delta in the direction; otherwise
CANCELLED. Stage 1 (EARLY) is ``peek``: the reclaim / trap rules on the minute still forming — shown, never stored.

Exits (each closed minute after entry): STOP (price through the stop), TARGET (target 1 reached), VWAP (B / D: a close
back across VWAP with opposite delta; A: below −0.25σ), WARN (two distinct warnings: an opposite 1- or 5-minute trap,
a CVD divergence at a new extreme, a positive-GEX level or the GEX wall reached, the premium bias flipping — the first
warning moves the stop to the entry), EOD at 15:20. No theta time stop (owner rule 2026-12-18).
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.ob.traps import footprint, mark_traps
from engine.plumbing.clock import IST

OPEN, OR_END, ENTRY_FROM, ENTRY_TO, EOD = (
    dt.time(9, 15),
    dt.time(9, 30),
    dt.time(9, 30),
    dt.time(15, 0),
    dt.time(15, 20),
)
DEADBAND_ATR = 0.03  # a close must clear VWAP by this many daily ATRs to count as across it
SLOPE_TREND = 0.04  # VWAP change over 15 minutes, in daily ATRs, for a trend
SLOPE_WIN_MIN = 30  # VWAP slope measured over this many minutes, expressed per 15 minutes
CROSS_WIN_MIN = 75  # VWAP crosses counted over this rolling window (not since the open: a trend after a choppy
#                    open is still a trend — owner 2027-01-01, HDFCBANK 30 Dec)
TF_MIN = 15  # the signal's candle (owner 2027-01-01 01:38: generated and shown on the 15-minute chart)
CHOP_CROSSES = 3  # crosses in CROSS_WIN_MIN (15-minute closes; 1-minute bars use 5)
TREND_MAX_CROSSES = 1  # (1-minute bars use 2)
HELD_MIN = 45  # minutes on one side of VWAP for a held trend
HELD_SIGMA = 1.0  # …at least this many σ from VWAP
PULLBACK_BAND = 1.25  # a trend pullback reaches back to within this many σ of VWAP (the 1σ band, with a margin)
BREAK_MIN_CLOSES = 2  # E: closes beyond VWAP (and outside the opening range) that make a breakout…
BREAK_MAX_CLOSES = 3  # …and the last close still counted as the start of the move, not a late chase
BREAK_SIGMA = 1.0  # E: or this many σ beyond VWAP when the opening range has not broken
BREAK_DELTA_SHARE = 0.15  # E: the two candles' delta at least this share of their classified volume (aggression)
TRAP_NEAR_ATR = 0.25
TRAP_FRESH_MIN = 30
STOP_PAD_ATR = 0.02
COOLDOWN_MIN = 10
MIN_SCORE = 0.15
GRADE_A = 0.40
WEIGHTS = {"flow": 0.25, "trap": 0.15, "location": 0.15, "options": 0.15, "gex": 0.15, "regime": 0.15}


@dataclass
class Ctx:
    """The slower inputs as of the bar: daily ATR, the levels (role, price, low, high, gex_cr), the nearest expiry's
    GEX (regime, flip, call_wall, put_wall) and the CE / PE premium bias."""

    atr: float | None = None
    levels: Sequence[Mapping[str, Any]] = ()
    gex: Mapping[str, Any] | None = None
    bias: str | None = None


@dataclass
class _Trap:
    t: dt.datetime
    kind: str  # BUYER | SELLER
    hi: float
    lo: float
    tf: str


@dataclass
class VwapSignal:
    name: str
    tf: int = TF_MIN  # minutes per candle: 15 live (owner 2027-01-01), 1 for the minute-level research mode
    bars: list[dict[str, Any]] = field(default_factory=list)  # closed 1-minute bars with their computed fields
    events: list[dict[str, Any]] = field(default_factory=list)
    active: dict[str, Any] | None = None
    traps: list[_Trap] = field(default_factory=list)
    _pv: float = 0.0
    _v: float = 0.0
    _p0: float | None = None
    _s1: float = 0.0
    _s2: float = 0.0
    _cvd: float = 0.0
    _or: tuple[float, float] | None = None
    _crosses: int = 0
    _cross_t: list[dt.datetime] = field(default_factory=list)
    _side: int = 0
    _cool: dt.datetime | None = None
    _fp1: list[dict[float, list[float]] | None] = field(default_factory=list)
    _b5: list[dict[str, Any]] = field(default_factory=list)
    _fp5: list[dict[float, list[float]] | None] = field(default_factory=list)
    _seen: set[tuple[str, str]] = field(default_factory=set)
    _day: dt.date | None = None

    # ------------------------------------------------------------------ feeding
    def feed(self, bar: Mapping[str, Any], buy: float | None, sell: float | None,
             cells: Sequence[Sequence[float]] | None, ctx: Ctx, *,
             emit: bool = True) -> list[dict[str, Any]]:  # fmt: skip
        """One closed minute: ``bar`` {t (aware, minute start), o, h, l, c, v, atp?}; ``buy`` / ``sell`` the future's
        aggressive volume in the minute (None: not recorded); ``cells`` its footprint. Returns the new events."""
        t = bar["t"].astimezone(IST)
        if self._day != t.date():  # a new session starts from nothing
            fresh = VwapSignal(self.name, self.tf)
            self.__dict__.update(fresh.__dict__)
            self._day = t.date()
        if self.bars and t <= self.bars[-1]["t"]:
            return []  # each minute once
        o, h, lo, c, v = (float(bar[k]) for k in ("o", "h", "l", "c", "v"))
        atr = ctx.atr if ctx.atr and ctx.atr > 0 else max(c * 0.012, 1e-6)
        tp = (h + lo + c) / 3
        if self._p0 is None:
            self._p0 = tp
        if v > 0:
            self._pv += tp * v
            self._v += v
            d = tp - self._p0
            self._s1 += d * v
            self._s2 += d * d * v
        own = self._pv / self._v if self._v > 0 else c
        vwap = float(bar["atp"]) if bar.get("atp") else own
        var = self._s2 / self._v - (self._s1 / self._v) ** 2 if self._v > 0 else 0.0
        sigma = math.sqrt(max(var, 0.0)) or atr * 0.1
        delta = None if buy is None or sell is None else float(buy) - float(sell)
        self._cvd += delta or 0.0
        tt = t.time()
        if tt < OR_END:
            self._or = (h, lo) if self._or is None else (max(self._or[0], h), min(self._or[1], lo))
        dead = DEADBAND_ATR * atr
        side = 1 if c > vwap + dead else -1 if c < vwap - dead else 0
        if tt >= OR_END and side and self._side and side != self._side:
            self._cross_t.append(t)
        self._cross_t = [x for x in self._cross_t if t - x < dt.timedelta(minutes=CROSS_WIN_MIN)]
        self._crosses = len(self._cross_t)
        if side:
            self._side = side
        fv = None if buy is None or sell is None else float(buy) + float(sell)
        b = {"t": t, "o": o, "h": h, "l": lo, "c": c, "v": v, "vwap": vwap, "sigma": sigma, "delta": delta,
             "cvd": self._cvd, "fv": fv}  # fmt: skip
        self.bars.append(b)
        self._fp1.append(footprint([cells]) if cells else None)
        win = self._k(SLOPE_WIN_MIN)
        b["slope"] = ((vwap - self.bars[-win - 1]["vwap"]) / atr * 15 / (win * self.tf)
                      if len(self.bars) > win else 0.0)  # fmt: skip
        b["regime"] = self._regime(b, atr)
        new_traps = self._update_traps(t)
        out: list[dict[str, Any]] = []
        if self.active is not None:
            out += self._manage(b, ctx, atr, new_traps)
        if self.active is None and ENTRY_FROM <= tt <= ENTRY_TO and (self._cool is None or t >= self._cool):
            sig = self._entry(b, ctx, atr, new_traps)
            if sig is not None:
                out.append(sig)
        if emit:
            self.events += out
        return out if emit else []

    def peek(self, bar: Mapping[str, Any], buy: float | None, sell: float | None, ctx: Ctx) -> dict[str, Any] | None:
        """Stage 1 EARLY: the reclaim rule on the minute still forming (provisional; nothing is stored)."""
        if not self.bars or self.active is not None:
            return None
        atr = ctx.atr if ctx.atr and ctx.atr > 0 else max(float(bar["c"]) * 0.012, 1e-6)
        last = self.bars[-1]
        vwap = float(bar["atp"]) if bar.get("atp") else last["vwap"]
        c, dead = float(bar["c"]), DEADBAND_ATR * atr
        delta = None if buy is None or sell is None else float(buy) - float(sell)
        np_ = 3 if self.tf == 1 else 2
        prev = self.bars[-np_:]
        if len(prev) < np_ or delta is None or last["regime"] == "CHOP":
            return None
        if all(x["c"] < x["vwap"] for x in prev) and c > vwap + dead and delta > 0 and ctx.bias != "PE":
            return {"kind": "EARLY", "side": "BUY", "playbook": "B", "price": c,
                    "reasons": [f"forming minute crossing above VWAP {vwap:.2f}, buying Δ {delta:+.0f}"]}  # fmt: skip
        if all(x["c"] > x["vwap"] for x in prev) and c < vwap - dead and delta < 0 and ctx.bias != "CE":
            return {"kind": "EARLY", "side": "SELL", "playbook": "B", "price": c,
                    "reasons": [f"forming minute crossing below VWAP {vwap:.2f}, selling Δ {delta:+.0f}"]}  # fmt: skip
        return None

    def _k(self, minutes: int, lo: int = 1) -> int:
        """A span of ``minutes`` in candles of this engine (at least ``lo``)."""
        return max(lo, round(minutes / self.tf))

    # ------------------------------------------------------------------ pieces
    def _regime(self, b: Mapping[str, Any], atr: float) -> str:
        if b["t"].time() < OR_END:
            return "OPENING"
        if self._crosses >= (CHOP_CROSSES if self.tf >= 5 else 5):
            return "CHOP"
        orr = self._or
        outside = orr is not None and (b["c"] > orr[0] or b["c"] < orr[1])
        if self._crosses > (TREND_MAX_CROSSES if self.tf >= 5 else 2) or not outside:
            return "RANGE"
        # a trend: the VWAP sloping that way, or price held on one side of VWAP at least HELD_SIGMA away for
        # HELD_MIN (the session VWAP flattens as the day goes on, so slope alone loses a trend by midday — owner
        # 2027-01-01: HDFCBANK 30 Dec, below VWAP from 09:45 to the close with no cross, read as RANGE)
        held = self.bars[-self._k(HELD_MIN, 2) :]
        for side, name in ((1, "TREND_UP"), (-1, "TREND_DOWN")):
            if (b["c"] - b["vwap"]) * side <= 0:
                continue
            sloped = b["slope"] * side >= SLOPE_TREND
            away = (
                all((x["c"] - x["vwap"]) * side > 0 for x in held)
                and (b["c"] - b["vwap"]) * side >= HELD_SIGMA * b["sigma"]
            )
            if sloped or away:
                return name
        return "RANGE"

    def _update_traps(self, t: dt.datetime) -> list[_Trap]:
        """Newly confirmed traps on 1-minute bars (each minute) and 5-minute bars (when one completes)."""
        new: list[_Trap] = []
        one = [{"t": x["t"].isoformat(), "o": x["o"], "h": x["h"], "l": x["l"], "c": x["c"]} for x in self.bars]
        mark_traps(one, self._fp1, -1)
        new += self._collect(one, f"{self.tf}m")
        if self.tf == 1 and (t.minute + 1) % 5 == 0:  # 1-minute mode: a 5-minute bar completed with this minute
            start = t.replace(minute=t.minute - t.minute % 5)
            grp = [x for x in self.bars[-5:] if x["t"] >= start]
            fps = self._fp1[-len(grp) :]
            fp5: dict[float, list[float]] = {}
            for fp in fps:
                for k, vv in (fp or {}).items():
                    a = fp5.setdefault(k, [0.0, 0.0])
                    a[0] += vv[0]
                    a[1] += vv[1]
            self._b5.append({"t": grp[0]["t"].isoformat(), "o": grp[0]["o"], "h": max(x["h"] for x in grp),
                             "l": min(x["l"] for x in grp), "c": grp[-1]["c"]})  # fmt: skip
            self._fp5.append(fp5 or None)
            five = [dict(x) for x in self._b5]
            mark_traps(five, self._fp5, -1)
            new += self._collect(five, "5m")
        fresh_min = max(TRAP_FRESH_MIN, 3 * self.tf)
        self.traps = [x for x in self.traps if t - x.t <= dt.timedelta(minutes=fresh_min)] + new
        return new

    def _collect(self, bars: Sequence[Mapping[str, Any]], tf: str) -> list[_Trap]:
        out = []
        for x in bars:
            tr = x.get("trap")
            if not tr or not tr.get("confirmed") or (tf, x["t"]) in self._seen:
                continue
            self._seen.add((tf, x["t"]))
            out.append(_Trap(dt.datetime.fromisoformat(x["t"]), str(tr["kind"]), float(x["h"]), float(x["l"]), tf))
        return out

    def _score(self, side: int, b: Mapping[str, Any], ctx: Ctx, atr: float, *, trap_ok: bool, fade: bool) -> tuple[
            float, dict[str, float], list[str]]:  # fmt: skip
        last = self.bars[-self._k(5, 2) :]
        dl = [x["delta"] for x in last if x["delta"] is not None]
        fv = sum(x["fv"] or 0 for x in last)
        why: list[str] = []
        e: dict[str, float] = {}
        e["flow"] = math.tanh(side * sum(dl) / (0.15 * fv)) if dl and fv > 0 else 0.0
        why.append(f"recent delta {sum(dl):+,.0f}" if dl else "no order flow recorded")
        e["trap"] = 1.0 if trap_ok else 0.0
        c = b["c"]
        sup = [
            z
            for z in ctx.levels
            if str(z.get("role")) == "SUPPORT" and 0 <= c - float(z["price"]) <= TRAP_NEAR_ATR * atr
        ]
        res = [
            z
            for z in ctx.levels
            if str(z.get("role")) == "RESISTANCE" and 0 <= float(z["price"]) - c <= TRAP_NEAR_ATR * atr
        ]
        e["location"] = (0.5 if sup else 0.0) - (0.5 if res else 0.0)
        e["location"] *= side
        bias = 1 if ctx.bias == "CE" else -1 if ctx.bias == "PE" else 0
        e["options"] = float(bias * side)
        if bias:
            why.append(f"premium bias {ctx.bias}")
        reg = str((ctx.gex or {}).get("regime") or "")
        g = (0.5 if reg == "POSITIVE" else -0.3 if reg == "NEGATIVE" else 0.0) if fade else (
            0.5 if reg == "NEGATIVE" else -0.3 if reg == "POSITIVE" else 0.0)  # fmt: skip
        ahead = self._next_level(c, side, ctx)
        if ahead is not None and ahead.get("gex_cr") is not None and not fade:
            g += 0.5 if float(ahead["gex_cr"]) < 0 else -0.3
            why.append(f"next level {float(ahead['price']):.2f} GEX {float(ahead['gex_cr']):+.1f} Cr")
        e["gex"] = max(-1.0, min(1.0, g))
        if reg:
            why.append(f"GEX {reg.lower()}")
        rg = b["regime"]
        e["regime"] = 1.0 if rg == ("TREND_UP" if side > 0 else "TREND_DOWN") else -1.0 if rg == (
            "TREND_DOWN" if side > 0 else "TREND_UP") else 0.0  # fmt: skip
        why.append(f"regime {rg}")
        return round(sum(WEIGHTS[k] * e[k] for k in WEIGHTS), 3), {k: round(v, 2) for k, v in e.items()}, why

    @staticmethod
    def _next_level(c: float, side: int, ctx: Ctx) -> Mapping[str, Any] | None:
        ahead = [z for z in ctx.levels if (float(z["price"]) - c) * side > 0]
        return min(ahead, key=lambda z: abs(float(z["price"]) - c)) if ahead else None

    def _entry(self, b: dict[str, Any], ctx: Ctx, atr: float, new: Sequence[_Trap]) -> dict[str, Any] | None:
        n = len(self.bars)
        if n < self._k(6, 3) or b["delta"] is None or b["regime"] in ("CHOP", "OPENING"):
            return None  # CHOP is no-trade for every playbook (design §3.1)
        c, vw, sg, dead = b["c"], b["vwap"], b["sigma"], DEADBAND_ATR * atr
        np_ = 3 if self.tf == 1 else 2  # closes on the old side before a reclaim
        prev = self.bars[-np_ - 1 : -1]
        k5 = self._k(5, 2)
        cvd5 = b["cvd"] - self.bars[-self._k(5) - 1]["cvd"]
        cand: list[tuple[str, int, float, list[str], bool]] = []  # playbook, side, stop, reasons, trap confirms
        for tr in new:  # D: a trap at VWAP, then a close on the far side
            if abs((tr.lo if tr.kind == "SELLER" else tr.hi) - vw) <= TRAP_NEAR_ATR * atr:
                if tr.kind == "SELLER" and c > vw + dead:
                    cand.append(("D", 1, tr.lo - STOP_PAD_ATR * atr,
                                 [f"seller trap ({tr.tf}) at VWAP {vw:.2f}, close back above"], True))  # fmt: skip
                if tr.kind == "BUYER" and c < vw - dead:
                    cand.append(("D", -1, tr.hi + STOP_PAD_ATR * atr,
                                 [f"buyer trap ({tr.tf}) at VWAP {vw:.2f}, close back below"], True))  # fmt: skip
        orr = self._or
        for side in (1, -1):  # E: the opening range breaks through VWAP with order flow — the start of a trend
            if orr is None:
                break
            # outside the opening range, or ≥ BREAK_SIGMA from VWAP (an opening flush can set the range's low / high
            # beyond where the trend starts — HDFCBANK 30 Dec: range low 849.10 from the 09:15 flush, the 10:00 close
            # 849.30 at −2.1σ under a falling VWAP with 30 % of its volume sold aggressively)
            beyond_or = (c > orr[0] if side > 0 else c < orr[1]) or (c - vw) * side >= BREAK_SIGMA * sg
            run = 0  # consecutive closes on this side of VWAP, this candle included
            for x in reversed(self.bars):
                if (x["c"] - x["vwap"]) * side > dead:
                    run += 1
                else:
                    break
            pair = self.bars[-2:]
            d2 = sum(x["delta"] or 0 for x in pair)
            fv2 = sum(x["fv"] or 0 for x in pair)
            aggressive = fv2 > 0 and d2 * side / fv2 >= BREAK_DELTA_SHARE
            if (
                beyond_or
                and aggressive
                and BREAK_MIN_CLOSES <= run <= BREAK_MAX_CLOSES
                and b["delta"] * side > 0
                and d2 * side > 0
            ):
                ext = max(x["h"] for x in pair) if side < 0 else min(x["l"] for x in pair)
                stop = ext - side * STOP_PAD_ATR * atr
                txt = (f"{'above' if side > 0 else 'below'} the opening range "
                       f"({orr[0] if side > 0 else orr[1]:.2f}) and VWAP {vw:.2f} for {run} closes, "
                       f"order flow Δ {d2:+,.0f}")  # fmt: skip
                cand.append(
                    ("E", side, stop, [txt], any(tr.kind == ("SELLER" if side > 0 else "BUYER") for tr in self.traps))
                )
        if b["regime"] != "CHOP":  # B: reclaim / rejection
            if (
                all(x["c"] < x["vwap"] for x in prev)
                and c > vw + dead
                and b["delta"] > 0
                and cvd5 > 0
                and ctx.bias != "PE"
            ):
                cand.append(("B", 1, min(x["l"] for x in self.bars[-k5:]) - STOP_PAD_ATR * atr,
                             [f"reclaimed VWAP {vw:.2f} with buying, CVD rising"], False))  # fmt: skip
            if (
                all(x["c"] > x["vwap"] for x in prev)
                and c < vw - dead
                and b["delta"] < 0
                and cvd5 < 0
                and ctx.bias != "CE"
            ):
                cand.append(("B", -1, max(x["h"] for x in self.bars[-k5:]) + STOP_PAD_ATR * atr,
                             [f"lost VWAP {vw:.2f} with selling, CVD falling"], False))  # fmt: skip
        for side, rg in ((1, "TREND_UP"), (-1, "TREND_DOWN")):  # A: pullback in a trend
            if b["regime"] != rg:
                continue
            ext = max(x["h"] for x in self.bars) if side > 0 else min(x["l"] for x in self.bars)
            impulse = (ext - vw) * side >= sg
            # the pullback reaches back to VWAP or the 1σ band (institutions add at VWAP, or at the first band in a
            # strong trend) without closing beyond VWAP
            dip = (
                b["l"] <= vw + PULLBACK_BAND * sg and c >= vw - 0.25 * sg
                if side > 0
                else b["h"] >= vw - PULLBACK_BAND * sg and c <= vw + 0.25 * sg
            )
            turn = (c > b["o"] and b["delta"] > 0) if side > 0 else (c < b["o"] and b["delta"] < 0)
            k = max(range(n), key=lambda i: self.bars[i]["h"] * side if side > 0 else -self.bars[i]["l"])
            imp = [abs(x["delta"] or 0) for x in self.bars[max(0, k - 4) : k + 1]]
            pull = [abs(x["delta"] or 0) for x in self.bars[-k5:]]
            lighter = sum(pull) / len(pull) < (sum(imp) / len(imp) if imp else math.inf)
            if impulse and dip and turn and lighter:
                stop = (min(x["l"] for x in self.bars[-k5:]) - STOP_PAD_ATR * atr if side > 0
                        else max(x["h"] for x in self.bars[-k5:]) + STOP_PAD_ATR * atr)  # fmt: skip
                cand.append(("A", side, stop, [f"trend pullback into VWAP…1σ ({vw:.2f}…{vw + side * sg:.2f})"],
                             any(tr.kind == ("SELLER" if side > 0 else "BUYER") for tr in self.traps)))  # fmt: skip
        if b["regime"] == "RANGE" and str((ctx.gex or {}).get("regime")) == "POSITIVE":  # C: band fade
            k3, k10 = self._k(3, 2), self._k(10, 4)
            lo3, hi3 = min(x["l"] for x in self.bars[-k3:]), max(x["h"] for x in self.bars[-k3:])
            div_up = (
                n > 11
                and b["l"] < min(x["l"] for x in self.bars[-k10 - 1 : -1])
                and b["cvd"] > min(x["cvd"] for x in self.bars[-k10 - 1 : -1])
            )
            div_dn = (
                n > 11
                and b["h"] > max(x["h"] for x in self.bars[-k10 - 1 : -1])
                and b["cvd"] < max(x["cvd"] for x in self.bars[-k10 - 1 : -1])
            )
            st = any(tr.kind == "SELLER" for tr in self.traps)
            bt = any(tr.kind == "BUYER" for tr in self.traps)
            if lo3 <= vw - 2 * sg and c > vw - 2 * sg and b["delta"] > 0 and (st or div_up):
                cand.append(("C", 1, lo3 - STOP_PAD_ATR * atr, [f"faded −2σ ({vw - 2 * sg:.2f}) back inside"], st))
            if hi3 >= vw + 2 * sg and c < vw + 2 * sg and b["delta"] < 0 and (bt or div_dn):
                cand.append(("C", -1, hi3 + STOP_PAD_ATR * atr, [f"faded +2σ ({vw + 2 * sg:.2f}) back inside"], bt))
        for pb, side, stop, why, trap_ok in sorted(cand, key=lambda x: "DEBAC".index(x[0])):
            veto = [tr for tr in self.traps if tr.kind == ("BUYER" if side > 0 else "SELLER")
                    and 0 <= ((tr.hi if side > 0 else tr.lo) - c) * side <= TRAP_NEAR_ATR * atr]  # fmt: skip
            if veto or (stop - c) * side >= 0:
                continue
            score, parts, more = self._score(side, b, ctx, atr, trap_ok=trap_ok, fade=pb == "C")
            if score < MIN_SCORE:
                continue
            if pb == "C":
                target = vw
            else:
                nxt = self._next_level(c, side, ctx)
                band = vw + side * 2 * sg
                target = float(nxt["price"]) if nxt is not None and (float(nxt["price"]) - band) * side < 0 else band
            if (target - c) * side <= 0:
                continue
            self.active = {"t": b["t"], "side": side, "playbook": pb, "entry": c, "stop": stop, "stop0": stop,
                           "target": target, "score": score, "state": "EARLY", "warns": [], "hi": c, "cvd_hi": b["cvd"],
                           "bias": ctx.bias}  # fmt: skip
            return self._ev(b, "SIGNAL", why + more, score=score, parts=parts)
        return None

    def _manage(self, b: dict[str, Any], ctx: Ctx, atr: float, new: Sequence[_Trap]) -> list[dict[str, Any]]:
        a = self.active
        assert a is not None
        side, out = a["side"], []
        vw, sg, c, dead = b["vwap"], b["sigma"], b["c"], DEADBAND_ATR * atr
        due = (b["t"].minute + 1) % 5 == 0 if self.tf == 1 else True  # 1-minute mode: the next 5-minute close
        if a["state"] == "EARLY" and due and b["t"] > a["t"]:
            grp = [x for x in self.bars if x["t"] > b["t"] - dt.timedelta(minutes=max(5, self.tf))]
            d5 = sum(x["delta"] or 0 for x in grp)
            held = (c - vw) * side > 0 if a["playbook"] != "C" else (c - (vw - side * 2 * sg)) * side > 0
            if held and d5 * side > 0:
                a["state"] = "CONFIRMED"
                held_txt = f"next close held {'above' if side > 0 else 'below'} with Δ {d5:+,.0f}"
                out.append(self._ev(b, "CONFIRM", [held_txt],
                                    grade="A" if a["score"] >= GRADE_A else "B"))  # fmt: skip
            else:
                out.append(self._ev(b, "CANCEL", [f"next close did not hold (Δ {d5:+,.0f})"]))
                self.active, self._cool = None, b["t"] + dt.timedelta(minutes=COOLDOWN_MIN)
                return out
        if (b["l"] <= a["stop"]) if side > 0 else (b["h"] >= a["stop"]):
            return out + self._exit(b, "STOP", a["stop"], ["price through the stop"])
        if (b["h"] >= a["target"]) if side > 0 else (b["l"] <= a["target"]):
            return out + self._exit(b, "TARGET", a["target"], ["target reached"])
        back = (c < vw - dead) if side > 0 else (c > vw + dead)
        if a["playbook"] == "A":
            back = (c < vw - 0.25 * sg) if side > 0 else (c > vw + 0.25 * sg)
        if a["playbook"] in ("A", "B", "D") and back and (b["delta"] or 0) * side < 0:
            return out + self._exit(b, "VWAP", c, ["closed back across VWAP against the trade"])
        warns: list[str] = []
        if any(tr.kind == ("BUYER" if side > 0 else "SELLER") for tr in new):
            warns.append("opposite trap")
        if (b["h"] > a["hi"]) if side > 0 else (b["l"] < a["hi"]):
            if (b["cvd"] - a["cvd_hi"]) * side < 0:
                warns.append("CVD divergence at a new extreme")
            a["hi"], a["cvd_hi"] = (b["h"] if side > 0 else b["l"]), b["cvd"]
        wall = (ctx.gex or {}).get("call_wall" if side > 0 else "put_wall")
        near = [z for z in ctx.levels if z.get("gex_cr") is not None and float(z["gex_cr"]) > 0
                and abs(float(z["price"]) - c) <= 0.1 * atr
                and (float(z["price"]) - a["entry"]) * side > 0]  # fmt: skip
        if near or (wall is not None and abs(float(wall) - c) <= 0.1 * atr):
            warns.append("at a positive-GEX level / GEX wall")
        if ctx.bias and ctx.bias != a["bias"] and ctx.bias == ("PE" if side > 0 else "CE"):
            warns.append("premium bias flipped")
        fresh = [w for w in warns if w not in a["warns"]]
        if fresh:
            a["warns"] += fresh
            if len(a["warns"]) >= 2:
                return out + self._exit(b, "WARN", c, a["warns"])
            if (a["entry"] - a["stop"]) * side > 0:
                a["stop"] = a["entry"]
            out.append(self._ev(b, "WARN", [*fresh, "stop moved to the entry"]))
        if (b["t"] + dt.timedelta(minutes=self.tf)).time() >= EOD:
            return out + self._exit(b, "EOD", c, ["end of the session"])
        return out

    def _exit(self, b: Mapping[str, Any], why: str, px: float, reasons: list[str]) -> list[dict[str, Any]]:
        a = self.active
        assert a is not None
        pts = (px - a["entry"]) * a["side"]
        risk = abs(a["entry"] - a["stop0"])
        ev = self._ev(b, "EXIT", reasons, exit=why, exit_price=round(px, 2), pts=round(pts, 2),
                      r=round(pts / risk, 2) if risk > 0 else None)  # fmt: skip
        self.active, self._cool = None, b["t"] + dt.timedelta(minutes=COOLDOWN_MIN)
        return [ev]

    def _ev(self, b: Mapping[str, Any], kind: str, reasons: list[str], **kw: Any) -> dict[str, Any]:
        a = self.active or {}
        at = (b["t"] + dt.timedelta(minutes=self.tf)).isoformat()  # the candle's close: when the event was known
        return {"t": b["t"].isoformat(), "at": at, "kind": kind, "side": "BUY" if a.get("side", 0) > 0 else "SELL",
                "option": "CE" if a.get("side", 0) > 0 else "PE", "playbook": a.get("playbook"),
                "price": round(b["c"], 2), "entry": round(a["entry"], 2) if a.get("entry") else None,
                "stop": round(a["stop"], 2) if a.get("stop") else None,
                "target": round(a["target"], 2) if a.get("target") else None,
                "vwap": round(b["vwap"], 2), "sigma": round(b["sigma"], 3), "regime": b["regime"],
                "reasons": reasons, **kw}  # fmt: skip

    def state(self) -> dict[str, Any]:
        """The display state: the open signal, the latest VWAP / σ / regime."""
        b = self.bars[-1] if self.bars else None
        a = self.active
        return {
            "vwap": round(b["vwap"], 2) if b else None, "sigma": round(b["sigma"], 3) if b else None,
            "regime": b["regime"] if b else None, "crosses": self._crosses,
            "active": None if a is None else {"t": a["t"].isoformat(), "side": "BUY" if a["side"] > 0 else "SELL",
                                              "playbook": a["playbook"], "entry": a["entry"], "stop": a["stop"],
                                              "target": a["target"], "state": a["state"], "warns": a["warns"]},
        }  # fmt: skip


def bucket_start(t: dt.datetime, tf: int) -> dt.datetime:
    """The start of the ``tf``-minute candle holding ``t``, aligned on 09:15 IST (as the charts draw them)."""
    t = t.astimezone(IST)
    m = t.hour * 60 + t.minute - (OPEN.hour * 60 + OPEN.minute)
    return dt.datetime.combine(t.date(), OPEN, IST) + dt.timedelta(minutes=m // tf * tf)


def candles(minutes: Sequence[Mapping[str, Any]], tf: int) -> list[dict[str, Any]]:
    """1-minute rows {t, o, h, l, c, v, atp?, buy?, sell?, cells?} → ``tf``-minute candles with the same keys: flow
    summed (None when no minute of the candle had any), footprint cells joined, ``atp`` the last minute's, ``n``
    the minutes it holds."""
    out: dict[dt.datetime, dict[str, Any]] = {}
    for r in sorted(minutes, key=lambda x: x["t"]):
        k = bucket_start(r["t"], tf)
        c = out.get(k)
        if c is None:
            c = out[k] = {"t": k, "o": r["o"], "h": r["h"], "l": r["l"], "c": r["c"], "v": 0.0, "atp": None,
                          "buy": None, "sell": None, "cells": [], "n": 0}  # fmt: skip
        c["h"], c["l"], c["c"] = max(c["h"], r["h"]), min(c["l"], r["l"]), r["c"]
        c["v"] += float(r.get("v") or 0)
        c["n"] += 1
        if r.get("atp"):
            c["atp"] = r["atp"]
        for key in ("buy", "sell"):
            if r.get(key) is not None:
                c[key] = (c[key] or 0.0) + float(r[key])
        c["cells"] += list(r.get("cells") or [])
    return [out[k] for k in sorted(out)]


def grade(
    events: Sequence[Mapping[str, Any]], bars: Sequence[Mapping[str, Any]], atr: float | None
) -> list[dict[str, Any]]:
    """Each signal's outcome: entry, exit (reason, price, points, R) and the best / worst excursion (MFE / MAE, in
    points and daily ATRs) between entry and exit, from the 1-minute bars."""
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for e in events:
        if e["kind"] == "SIGNAL":
            cur = {"t": e["t"], "side": e["side"], "option": e["option"], "playbook": e["playbook"],
                   "entry": e["price"],
                   "stop": e["stop"], "target": e["target"], "score": e.get("score"), "state": "EARLY"}  # fmt: skip
        elif cur is not None and e["kind"] == "CONFIRM":
            cur["state"], cur["grade"] = "CONFIRMED", e.get("grade")
        elif cur is not None and e["kind"] in ("CANCEL", "EXIT"):
            cur["end"] = e["t"]
            cur["exit"] = "CANCELLED" if e["kind"] == "CANCEL" else e.get("exit")
            cur["exit_price"] = e.get("exit_price", e["price"])
            sgn = 1 if cur["side"] == "BUY" else -1
            cur["pts"] = round((cur["exit_price"] - cur["entry"]) * sgn, 2)
            seg = [
                b
                for b in bars
                if cur["t"] <= (b["t"].isoformat() if hasattr(b["t"], "isoformat") else b["t"]) <= cur["end"]
            ]
            if seg:
                mfe = max((b["h"] - cur["entry"]) * sgn if sgn > 0 else (cur["entry"] - b["l"]) for b in seg)
                mae = min((b["l"] - cur["entry"]) * sgn if sgn > 0 else (cur["entry"] - b["h"]) for b in seg)
                cur["mfe"], cur["mae"] = round(mfe, 2), round(mae, 2)
                if atr:
                    cur["mfe_atr"], cur["mae_atr"] = round(mfe / atr, 3), round(mae / atr, 3)
            out.append(cur)
            cur = None
    if cur is not None:
        out.append(cur)
    return out
