"""Inputs the registry's strategies need that no desk published (owner 2026-12-07: build them now).

Every value is computed from what the desks already hold — the Orderbook desk's footprint bars and
their detections, its zigzag swings and absorption events, the Indicators' value area and VWAP, the
key levels — and handed to ``InputAssembler.assemble(exe=...)``, which accepts exactly the fields in
``NOT_BUILT_FIELDS``. Each rule is the one written in ``spec/orderflow_knowledge.yaml`` or the strategy's
``spec/strategy_registry.yaml`` entry; where the spec leaves a number open it is a named constant here
(provisional, to be calibrated on the PAPER month like every other value).

Fields built:
* bar_imbalance_side, bar_delta_ratio, buy_imbalance_at_high, sell_imbalance_at_low,
  bar_is_swing_high, bar_is_swing_low                  — the last closed bar's footprint (Orderbook §6.3)
* initiative_side                                      — initiative_vs_responsive (knowledge)
* absorption, absorption_ended                         — the Orderbook §9.4 confirmed absorption events
* trap_confluence                                      — confluence_rules: trapped_trader + heavy_extreme /
                                                         single_print / absorption at the zone / key level
* level_retest                                         — knowledge ``retest`` on the key levels
* trend_state, trend_engine_flags, pullback_*          — Execution §15 swing structure and effort asymmetry
* exhaustion_at_level, reversal_tell, stop_distance    — mr_vwap_extension_reversion's entry rule
* best_bid_qty, best_ask_qty, best_queue_p50           — the futures book's best queues (flow_queue_imbalance)
"""

from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = ["DerivedInputs"]

NS = 1_000_000_000
SWING_BARS = 10  # a bar is a swing high when its high tops the previous SWING_BARS bars
ABS_RECENT_SEC = 180.0  # an absorption is "current" this long after it was confirmed
ABS_RELEASE_MIN = 15.0  # a break of an absorbed level counts as its release within this window
INITIATIVE_MIN_DELTA_RATIO = 0.15  # knowledge initiative_vs_responsive
HEAVY_RATIO_MAX = 0.699  # knowledge heavy_extreme
HEAVY_MIN_VOL_PCTILE = 60.0
SINGLE_PRINT_MAX_PCTILE = 5.0  # knowledge single_print
SMALL_PRINT_MIN_RATIO = 28.0
RETEST_MAX_DISTANCE_ATR = 0.2  # knowledge retest
RETEST_MIN_HOLD_BARS = 2
RETEST_MAX_WAIT_MIN = 45.0
RETEST_MAX_VOL_PCTILE = 50.0
BREAK_MIN_ATR = 0.2  # a close this far beyond a level (and ≥ 2 pts) confirms the break
CONTEXT_TOL_MIN_PTS = 5.0  # the location tolerance τ floor (agents/plans.py LEVEL_TOL_FLOOR_PTS)
D_NOISE_PTS = 8.0  # stop floor (orderflow_knowledge stop_floor_pts)
QUEUE_WINDOW = 600  # best-queue samples kept for the session median


@dataclass
class _Retest:
    price: float
    direction: str  # UP | DOWN
    broke_ts: int
    touched: bool = False
    hold: int = 0
    touch_vol: float | None = None
    confirmed: bool = False
    failed: bool = False


@dataclass
class DerivedInputs:
    tick: float
    bars: list[dict[str, Any]] = field(default_factory=list)  # closed bars, points
    last_ts: int = 0
    feat: dict[str, Any] = field(default_factory=dict)  # the last closed bar's features
    abs_events: list[dict[str, Any]] = field(default_factory=list)
    released: dict[str, Any] | None = None
    retests: dict[float, _Retest] = field(default_factory=dict)
    queues: list[float] = field(default_factory=list)

    # -- per closed bar ---------------------------------------------------------------------------
    def on_bar(  # noqa: PLR0917
        self, b: Any, det: Any, native_rank: Any, atr: float | None, vah: float | None, val: float | None,
        levels: Sequence[float], bucket_ticks: int,
    ) -> None:  # fmt: skip
        """``b``: the footprint Bar (ticks); ``det``: its BarDetections (or None); ``native_rank``: the
        session's per-tick volume percentile function (or None)."""
        t = self.tick
        o, h, lo, c = b.open * t, b.high * t, b.low * t, b.close * t
        classified = b.volume - b.unclassified - b.auction
        ratio = None if classified <= 0 else b.delta / classified
        prev = self.bars[-SWING_BARS:]
        bar = {
            "ts": b.bar_ts,
            "o": o,
            "h": h,
            "l": lo,
            "c": c,
            "v": float(b.volume),
            "delta": float(b.delta),
            "stacked": None if det is None or det.quality_low or not det.stacked else det.stacked[-1][0],
        }
        f: dict[str, Any] = {"bar_delta_ratio": ratio}
        imb = None if det is None or det.quality_low else dict(det.imbalances)
        if imb is None:
            f.update(bar_imbalance_side=None, buy_imbalance_at_high=None, sell_imbalance_at_low=None)
        else:
            nb, ns_ = sum(1 for v in imb.values() if v == "BUY"), sum(1 for v in imb.values() if v == "SELL")
            for d_, _lo, _hi in det.stacked:  # a stacked run outweighs scattered cells
                nb, ns_ = (nb + 2, ns_) if d_ == "BUY" else (nb, ns_ + 2)
            f["bar_imbalance_side"] = "BUY" if nb > ns_ else "SELL" if ns_ > nb else "NONE"
            bt = max(1, int(bucket_ticks))
            # the imbalance AT the extreme: the footprint row (bucket) that holds the bar's high / low
            f["buy_imbalance_at_high"] = imb.get((b.high // bt) * bt) == "BUY"
            f["sell_imbalance_at_low"] = imb.get((b.low // bt) * bt) == "SELL"
        f["bar_is_swing_high"] = bool(prev) and h > max(p["h"] for p in prev)
        f["bar_is_swing_low"] = bool(prev) and lo < min(p["l"] for p in prev)
        # initiative vs responsive: outside value, with delta behind it
        out_up, out_dn = vah is not None and c > vah, val is not None and c < val
        if ratio is None or not (out_up or out_dn):
            f["initiative_side"] = "NONE" if ratio is not None else None
        elif abs(ratio) >= INITIATIVE_MIN_DELTA_RATIO and (ratio > 0) == out_up:
            f["initiative_side"] = "BUY" if out_up else "SELL"
        else:
            f["initiative_side"] = "RESPONSIVE"
        f.update(self._extremes(b, det, native_rank))
        self.bars.append(bar)
        self.bars = self.bars[-400:]
        self.feat = f
        self._release(b.bar_ts, c)
        self._retests(bar, atr, levels)
        self.last_ts = b.bar_ts

    def _extremes(self, b: Any, det: Any, rank: Any) -> dict[str, Any]:
        """heavy_extreme and single_print at the bar's high and low (native ticks)."""
        out: dict[str, Any] = {"top_heavy": None, "bottom_heavy": None, "single_print_high": None,
                               "single_print_low": None}  # fmt: skip
        if rank is None or not b.native or b.high == b.low:
            return out
        doji = abs(b.close - b.open) <= max(1, (b.high - b.low) // 10)
        for which, ext, nxt in (("high", b.high, b.high - 1), ("low", b.low, b.low + 1)):
            ce, cn = b.native.get(ext), b.native.get(nxt)
            ev = 0 if ce is None else ce.vol + ce.uncl
            nv = 0 if cn is None else cn.vol + cn.uncl
            pct = rank(ev)
            if pct is None:
                continue
            ratio = nv / max(ev, 1)
            heavy = ratio <= HEAVY_RATIO_MAX and pct >= HEAVY_MIN_VOL_PCTILE and not doji
            single = pct <= SINGLE_PRINT_MAX_PCTILE and ratio >= SMALL_PRINT_MIN_RATIO
            if which == "high":
                out["top_heavy"], out["single_print_high"] = heavy, single and b.close < b.open
            else:
                out["bottom_heavy"], out["single_print_low"] = heavy, single and b.close > b.open
        _ = det
        return out

    # -- absorption ---------------------------------------------------------------------------------
    def on_absorption(self, events: Sequence[Mapping[str, Any]]) -> None:
        seen = {(e["ts"], e["price"]) for e in self.abs_events}
        for e in events or []:
            if e.get("ts") is not None and (e["ts"], e["price"]) not in seen:
                self.abs_events.append(dict(e))
        self.abs_events = self.abs_events[-50:]

    def _release(self, ts: int, close: float) -> None:
        """absorption_ended: the last closed bar closed through a level absorbed in the last
        ABS_RELEASE_MIN — the absorbing side gave way (the release absorption_breakout trades)."""
        self.released = None
        prev_c = self.bars[-2]["c"] if len(self.bars) >= 2 else None
        for e in reversed(self.abs_events):
            if (ts - int(e["ts"])) / NS > ABS_RELEASE_MIN * 60 or prev_c is None:
                continue
            p = float(e["price"])
            if e.get("side") == "ASK" and close > p >= prev_c:
                self.released = {"price": p, "direction": "UP"}
                return
            if e.get("side") == "BID" and close < p <= prev_c:
                self.released = {"price": p, "direction": "DOWN"}
                return

    def _absorption_now(self, now_ns: int) -> dict[str, Any] | None:
        for e in reversed(self.abs_events):
            if (now_ns - int(e["ts"])) / NS <= ABS_RECENT_SEC:
                # a BID row absorbed sellers' aggression; an ASK row absorbed buyers'
                return {"price": float(e["price"]), "aggressor": "SELL" if e.get("side") == "BID" else "BUY",
                        "side": e.get("side")}  # fmt: skip
        return None

    # -- retest ------------------------------------------------------------------------------------
    def _retests(self, bar: Mapping[str, Any], atr: float | None, levels: Sequence[float]) -> None:
        if atr is None or atr <= 0 or len(self.bars) < 2:
            return
        prev_c = self.bars[-2]["c"]
        near = RETEST_MAX_DISTANCE_ATR * atr
        brk = max(2.0, BREAK_MIN_ATR * atr)
        vols = [b["v"] for b in self.bars[-120:]]
        for lv in levels:
            r = self.retests.get(lv)
            if r is not None and (bar["ts"] - r.broke_ts) / NS > RETEST_MAX_WAIT_MIN * 60:
                del self.retests[lv]
                r = None
            if r is None:
                if prev_c <= lv < bar["c"] - brk + 1e-9 and bar["delta"] > 0:
                    self.retests[lv] = _Retest(lv, "UP", bar["ts"])
                elif prev_c >= lv > bar["c"] + brk - 1e-9 and bar["delta"] < 0:
                    self.retests[lv] = _Retest(lv, "DOWN", bar["ts"])
                continue
            if r.confirmed or r.failed:
                continue
            up = r.direction == "UP"
            if (bar["c"] < lv) if up else (bar["c"] > lv):
                r.failed = True
                continue
            if not r.touched and ((bar["l"] <= lv + near) if up else (bar["h"] >= lv - near)):
                r.touched = True
                r.touch_vol = bar["v"]
                r.hold = 0
                continue
            if r.touched:
                r.hold += 1
                pct = 100.0 * sum(1 for v in vols if v < (r.touch_vol or 0.0)) / len(vols)
                if r.hold >= RETEST_MIN_HOLD_BARS and pct <= RETEST_MAX_VOL_PCTILE:
                    r.confirmed = True

    def _retest_now(self) -> dict[str, Any]:
        live = [r for r in self.retests.values() if r.confirmed or r.failed]
        if not live:
            return {}
        r = max(live, key=lambda x: x.broke_ts)
        return {"price": r.price, "direction": r.direction, "break_confirmed": True,
                "retest_confirmed": r.confirmed, "failed": r.failed}  # fmt: skip

    # -- trend engine (Execution §15) -----------------------------------------------------------------
    def _trend(self, swings: Sequence[Any], price: float | None, vwap: Mapping[str, Any],
               levels: Sequence[float], tol: float) -> dict[str, Any]:  # fmt: skip
        hs = [s for s in swings if s.kind == "HIGH"][-2:]
        ls = [s for s in swings if s.kind == "LOW"][-2:]
        out: dict[str, Any] = {"trend_state": "RANGE", "trend_engine_flags": [], "pullback_in_zone": False,
                               "pullback_effort_ratio": None, "pullback_confirmation": False,
                               "pullback_reclaim": False, "pullback_extreme": None}  # fmt: skip
        if len(hs) < 2 or len(ls) < 2 or price is None or not self.bars:
            out["trend_engine_flags"] = ["STRUCTURE_INDETERMINATE"]
            return out
        # higher high AND higher low, one of the two may be equal (owner 2026-12-07 15:30: a double bottom inside
        # an uptrend is still an uptrend; requiring both strictly kept tf_trend_pullback dark on trend days)
        h1, h0, l1, l0 = hs[1].price, hs[0].price, ls[1].price, ls[0].price
        up = (h1 > h0 and l1 >= l0) or (h1 >= h0 and l1 > l0)
        dn = (h1 < h0 and l1 <= l0) or (h1 <= h0 and l1 < l0)
        if not (up or dn):
            out["trend_engine_flags"] = ["STRUCTURE_INDETERMINATE"]
            return out
        out["trend_state"] = "UPTREND" if up else "DOWNTREND"
        # the impulse: last swing in the trend's direction from the swing before it; the pullback since
        a, z = (ls[1], hs[1]) if up else (hs[1], ls[1])
        if z.bar_ts < a.bar_ts:
            return out  # the last swing is against the trend: no impulse ended yet
        imp = [b for b in self.bars if a.bar_ts <= b["ts"] <= z.bar_ts]
        pb = [b for b in self.bars if b["ts"] > z.bar_ts]
        if not imp or not pb:
            return out
        mv_i, mv_p = sum(b["v"] for b in imp) / len(imp), sum(b["v"] for b in pb) / len(pb)
        sd_i, sd_p = abs(sum(b["delta"] for b in imp)), abs(sum(b["delta"] for b in pb))
        eff_v = mv_p / mv_i if mv_i > 0 else None
        eff_d = sd_p / sd_i if sd_i > 0 else None
        out["pullback_effort_ratio"] = None if eff_v is None or eff_d is None else max(eff_v, eff_d)
        ext = min(b["l"] for b in pb) if up else max(b["h"] for b in pb)
        out["pullback_extreme"] = ext  # the structural stop (registry exit_rule): the trade's level
        v, s = _f(vwap.get("value")), _f(vwap.get("stddev"))
        zone = []
        if v is not None and s is not None:
            zone.append((v, v + s) if up else (v - s, v))
        zone.append((ls[1].price - tol, ls[1].price + tol) if up else (hs[1].price - tol, hs[1].price + tol))
        zone += [(lv - tol, lv + tol) for lv in levels]
        out["pullback_in_zone"] = any(lo_ - tol <= ext <= hi_ + tol for lo_, hi_ in zone)
        # confirmation at the pullback level: stacked imbalance or confirmed absorption in the trend direction
        side = "BUY" if up else "SELL"
        stacked = any(b.get("stacked") == side for b in pb[-3:])
        absorbed = any(e.get("side") == ("BID" if up else "ASK") and abs(float(e["price"]) - ext) <= tol
                       and int(e["ts"]) >= z.bar_ts for e in self.abs_events)  # fmt: skip
        out["pullback_confirmation"] = stacked or absorbed or self.feat.get("bar_imbalance_side") == side
        last = self.bars[-1]
        if len(pb) >= 2:
            first = pb[0]["h"] if up else pb[0]["l"]  # the pullback's first lower high / higher low
            out["pullback_reclaim"] = (
                last["c"] > first and last["c"] > last["o"] if up else (last["c"] < first and last["c"] < last["o"])
            )
        return out

    # -- mean reversion (mr_vwap_extension_reversion) --------------------------------------------------
    def _mr(  # noqa: PLR0917
            self, price: float | None, z: float | None, traps: Sequence[Mapping[str, Any]],
            levels: Sequence[float], tol: float, div: str | None, now_ns: int) -> dict[str, Any]:  # fmt: skip
        out: dict[str, Any] = {"exhaustion_at_level": False, "reversal_tell": False, "stop_distance": None}
        if price is None or z is None or not self.bars:
            return out
        up = z > 0  # an upside stretch, fading with PE
        recent = self.bars[-5:]
        ext = max(b["h"] for b in recent) if up else min(b["l"] for b in recent)
        at_level = any(abs(ext - lv) <= tol for lv in levels)
        absorbed = any(e.get("side") == ("ASK" if up else "BID") and abs(float(e["price"]) - ext) <= tol
                       and (now_ns - int(e["ts"])) / NS <= ABS_RELEASE_MIN * 60 for e in self.abs_events)  # fmt: skip
        heavy = self.feat.get("top_heavy" if up else "bottom_heavy")
        single = self.feat.get("single_print_high" if up else "single_print_low")
        out["exhaustion_at_level"] = bool(at_level and (absorbed or heavy or single))
        tell = div == ("BEARISH" if up else "BULLISH")
        want = "TRAPPED_BUYERS" if up else "TRAPPED_SELLERS"
        tell = tell or any(t.get("side") == want and t.get("state") in ("ACTIVE", "TESTED") for t in traps or [])
        out["reversal_tell"] = bool(tell)
        out["stop_distance"] = max(D_NOISE_PTS, abs(ext - price) + tol)
        return out

    # -- trap confluence -------------------------------------------------------------------------------
    def _trap_confluence(self, traps: Sequence[Mapping[str, Any]], levels: Sequence[float], tol: float,
                         now_ns: int) -> list[str]:  # fmt: skip
        """confluence_rules: trapped_trader with single_print, heavy_extreme; plus absorption at the zone
        and a key level at the zone (prior_session_levels). The partners found for the newest live trap."""
        live = [t for t in traps or []
                if t.get("source") == "trapped_trader" and t.get("state") in ("ACTIVE", "TESTED")]  # fmt: skip
        if not live:
            return []
        t = live[-1]
        lo, hi = float(t["low"]), float(t["high"])
        buyers = t.get("side") == "TRAPPED_BUYERS"
        out = []
        if self.feat.get("top_heavy" if buyers else "bottom_heavy"):
            out.append("heavy_extreme")
        if self.feat.get("single_print_high" if buyers else "single_print_low"):
            out.append("single_print")
        if any(lo - tol <= float(e["price"]) <= hi + tol and (now_ns - int(e["ts"])) / NS <= ABS_RELEASE_MIN * 60
               for e in self.abs_events):  # fmt: skip
            out.append("absorption")
        if any(lo - tol <= lv <= hi + tol for lv in levels):
            out.append("key_level")
        return out

    # -- the fields ------------------------------------------------------------------------------------
    def inputs(  # noqa: PLR0917
        self, now_ns: int, ob: Mapping[str, Any], ind: Mapping[str, Any], swings: Sequence[Any],
        levels: Sequence[float], atr: float | None,
    ) -> dict[str, Any]:  # fmt: skip
        self.on_absorption(ob.get("absorption") or [])
        price = _f(ob.get("last_price"))
        tol = max(CONTEXT_TOL_MIN_PTS, min(25.0, atr or 0.0))
        vw = (ind.get("vwap") or {}).get("session") or {}
        traps = ob.get("trap_zones") or []
        fp = ob.get("footprint") or {}
        x: dict[str, Any] = {}
        if self.bars:
            x.update({k: self.feat.get(k) for k in ("bar_imbalance_side", "bar_delta_ratio", "buy_imbalance_at_high",
                                                    "sell_imbalance_at_low", "bar_is_swing_high", "bar_is_swing_low",
                                                    "initiative_side")})  # fmt: skip
        x["absorption"] = self._absorption_now(now_ns)
        x["absorption_ended"] = self.released is not None
        x["trap_confluence"] = self._trap_confluence(traps, levels, tol, now_ns)
        x["level_retest"] = self._retest_now()
        x.update(self._trend(swings, price, vw, levels, tol))
        div = fp.get("bar_delta_divergence")
        x.update(self._mr(price, _f(vw.get("z_at_snapshot")), traps, levels, tol, div, now_ns))
        bq, aq = _best_queues(ob)
        if bq is not None and aq is not None:
            self.queues.append(min(bq, aq))
            self.queues = self.queues[-QUEUE_WINDOW:]
            x.update(best_bid_qty=bq, best_ask_qty=aq, best_queue_p50=statistics.median(self.queues))
        return {k: v for k, v in x.items() if v is not None or k in ("absorption",)}


def _best_queues(ob: Mapping[str, Any]) -> tuple[float | None, float | None]:
    """Lots resting at the best bid and best ask (the per-level book, Orderbook §12.1)."""
    out: list[float | None] = []
    for side, px in (("BID", _f(ob.get("best_bid"))), ("ASK", _f(ob.get("best_ask")))):
        hit = None
        if px is not None:
            for r in ob.get("per_level") or []:
                if r.get("side") == side and abs(float(r.get("price") or 0) - px) < 1e-6:
                    hit = float(r.get("lots") or 0)
                    break
        out.append(hit)
    return out[0], out[1]


def _f(x: Any) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None
