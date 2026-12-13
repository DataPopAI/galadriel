"""Open-interest and change-in-OI analysis: an ADDITIVE module of the Options Desk (owner brief 2026-12-14 04:24).

Fed by ``OptionsDesk.on_chain`` with the same parsed chain the desk already receives (no new data pipeline),
published under the one new snapshot key ``oi_analysis``; no existing field, formula or decision path changes. Every
output is ADVISORY: nothing here approves, rejects, sizes or exits a trade.

What the data shows, and what it cannot show (§5 of the brief) — stated in every report:
  * OBSERVED: each contract's OI, last traded premium, cumulative volume, IV and Greeks per chain snapshot, and
    the futures / underlying price;
  * CONSISTENT WITH: the conventional premium × OI classes (long buildup, short buildup = possible writing, short
    covering, long unwinding — ``engine.opt.buildup.classify``, reused);
  * NOT OBSERVED: whether the buyer or the seller opened or closed, who they are (market maker, institution,
    retail), and whether a position is naked, hedged, a spread, an arbitrage or a roll. Wording is therefore
    "possible writing", "probable covering", "likely unwinding" — never intent.

Snapshots. NSE refreshes OI in batches: the 2026-12-03 recording measured near-ATM OI changing every 60.8 s
(median; p90 66.9 s, p99 213 s — config OI_STALE_MIN) while premiums move every poll (3-6 s). A chain whose OIs
equal the last stored OI snapshot is counted as a duplicate OI snapshot, not stored (premium-only refresh), so ΔOI
is always between two distinct OI states and premium changes are sampled at the same instants (consistent
intervals). The optionchain response carries no exchange timestamp: the local receive time is used and labelled.
Values come only from the current snapshot (no forward fill); a contract absent from a snapshot is skipped.

Units. OI_UNIT is verified UNITS (config, 2026-12-02): OI and ΔOI are in units (contracts = units / lot). Greeks
are the feed's: delta per 1 index point, gamma per point², vega per 1 IV point, theta per calendar day (chain.py).
Exposure proxies: delta · units = index-point equivalents; gamma · units per index point; vega · units = ₹ per IV
point; theta · units = ₹ per day. They are sensitivity proxies of the OI CHANGE, not dealer or market-wide
exposure.

Thresholds are provisional (docs/OPEN_VALUES.md): OI significance = config OI_SIGNIFICANCE (5 % over the
15-minute window, the desk's own OI window), premium significance = ``writers.price_significance`` (max(2 ticks,
1 % of premium)), distance scale = config PROXIMITY_DECAY_PTS. Confidence is a documented evidence count
(``RULE_BASED_UNCALIBRATED``) until outcomes are stored and calibrated; it is not a probability.
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
import statistics
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.opt.buildup import classify
from engine.opt.chain import Chain, Leg, strike_step
from engine.opt.vol import pcr
from engine.opt.writers import centroid, price_significance

__all__ = ["UNKNOWNS", "OiAnalysis", "OiParams", "compact", "params_from"]

UNKNOWNS = (
    "whether the buyer or the seller opened or closed",
    "participant type (market maker / institution / retail)",
    "naked, hedged, spread, arbitrage or roll",
    "exchange timestamp (optionchain gives none: local receive time used)",
)
CLASS_NAME = {
    ("CE", "LONG_BUILDUP"): "call long buildup (possible call buying)",
    ("CE", "SHORT_BUILDUP"): "call short buildup (possible call writing)",
    ("CE", "SHORT_COVERING"): "call short covering (probable)",
    ("CE", "LONG_UNWINDING"): "call long unwinding (likely)",
    ("PE", "LONG_BUILDUP"): "put long buildup (possible put buying / hedging)",
    ("PE", "SHORT_BUILDUP"): "put short buildup (possible put writing)",
    ("PE", "SHORT_COVERING"): "put short covering (probable)",
    ("PE", "LONG_UNWINDING"): "put long unwinding (likely)",
}
# the conventional lean of each class for the index (+ bullish) — the same table as engine/opt/buildup.LEG_LEAN
LEAN = {
    ("CE", "LONG_BUILDUP"): 1,
    ("CE", "SHORT_BUILDUP"): -1,
    ("CE", "SHORT_COVERING"): 1,
    ("CE", "LONG_UNWINDING"): -1,
    ("PE", "LONG_BUILDUP"): -1,
    ("PE", "SHORT_BUILDUP"): 1,
    ("PE", "SHORT_COVERING"): -1,
    ("PE", "LONG_UNWINDING"): 1,
}


@dataclass(frozen=True)
class OiParams:
    lot_size: int
    oi_unit: str | None  # UNITS | CONTRACTS | None (unverified → exposure proxies null)
    tick: float = 0.05
    oi_sig: float = 0.05  # config opt.OI_SIGNIFICANCE (ratio over the window)
    conc_min: float = 0.05  # config opt.OI_CONCENTRATION_MIN
    dist_scale_pts: float = 120.0  # config opt.PROXIMITY_DECAY_PTS
    stale_min: float = 4.0  # config strat.OI_STALE_MIN
    windows_min: tuple[int, ...] = (15, 60)
    main_window_min: int = 15  # = opt.OI_WINDOW_MIN
    persist_n: int = 6  # snapshot-to-snapshot changes examined for persistence
    near_atm: int = 5  # strikes each side for the near-ATM PCR / divergences
    top_n: int = 5
    fut_move_pts: float = 5.0  # = engine/opt/buildup.MIN_PTS: the smallest futures move called a move
    keep: int = 400  # OI snapshots kept per expiry (~6.5 h at one a minute)


@dataclass
class _L:
    strike: float
    kind: str
    oi: float | None
    ltp: float | None
    vol: float | None
    iv: float | None  # IV points (feed decimal × 100)
    delta: float | None
    gamma: float | None
    theta: float | None
    vega: float | None
    prev_oi: float | None
    oich: float | None
    mid: float | None


@dataclass
class _Snap:
    ts: float
    ref: float | None
    fut: float | None
    legs: dict[str, _L]


@dataclass
class _Exp:
    snaps: deque[_Snap] = field(default_factory=deque)
    open_oi: dict[str, float] = field(default_factory=dict)
    open_ltp: dict[str, float] = field(default_factory=dict)
    open_strikes: set[float] = field(default_factory=set)
    duplicates: int = 0
    top_since: dict[tuple[str, float], float] = field(default_factory=dict)
    vols: dict[str, list[float]] = field(default_factory=dict)  # interval volumes this session (RVOL baseline)


def _fin(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _pct(d: float | None, base: float | None) -> float | None:
    """Percentage change; undefined (None) when the base is missing, zero or negative — never fabricated."""
    return None if d is None or base is None or base <= 0 else round(100.0 * d / base, 2)


def _r(x: float | None, n: int = 2) -> float | None:
    return None if x is None else round(x, n)


def _leg(x: Leg) -> _L:
    iv = _fin(x.iv)
    return _L(
        x.strike,
        x.kind,
        _fin(x.oi),
        _fin(x.ltp),
        _fin(x.volume),
        None if iv is None or iv <= 0 else iv * 100,
        _fin(x.delta),
        _fin(x.gamma),
        _fin(x.theta),
        _fin(x.vega),
        _fin(x.prev_oi),
        _fin(x.oich),
        x.mid,
    )


class OiAnalysis:
    """Per-expiry OI snapshot history and the analysis of the newest one (``update`` then ``report``)."""

    def __init__(self, p: OiParams) -> None:
        self.p = p
        self.exp: dict[str, _Exp] = {}
        self.mult = None if p.oi_unit is None else (float(p.lot_size) if p.oi_unit == "CONTRACTS" else 1.0)

    # -- ingestion -------------------------------------------------------------------------------------------
    def update(self, chain: Chain, ref: float | None, fut: float | None, now_ts: float) -> bool:
        """Store the chain as an OI snapshot of its expiry when any OI differs from the last stored one. Returns
        whether it was stored (False = duplicate OI state, premium-only refresh, or nothing usable)."""
        if chain.expiry is None or not chain.legs:
            return False
        e = self.exp.setdefault(chain.expiry.isoformat(), _Exp())
        legs = {x.symbol: _leg(x) for x in chain.legs if x.kind in ("CE", "PE")}
        if not legs:
            return False
        last = e.snaps[-1] if e.snaps else None
        if last is not None and all(last.legs.get(s) is not None and last.legs[s].oi == g.oi for s, g in legs.items()):
            e.duplicates += 1
            return False
        for s, g in legs.items():
            if g.oi is not None:
                e.open_oi.setdefault(s, g.oi)
            if g.ltp is not None and g.ltp > 0:
                e.open_ltp.setdefault(s, g.ltp)
            if last is not None and (pg := last.legs.get(s)) is not None and g.vol is not None and pg.vol is not None:
                iv_ = g.vol - pg.vol
                if iv_ >= 0:
                    e.vols.setdefault(s, []).append(iv_)
        if not e.open_strikes:
            e.open_strikes = {g.strike for g in legs.values()}
        e.snaps.append(_Snap(now_ts, ref, fut, legs))
        while len(e.snaps) > self.p.keep:
            e.snaps.popleft()
        return True

    def report_cached(self, expiry: dt.date | None, now_ts: float, stored: bool) -> dict[str, Any]:
        """``report`` only when a new OI snapshot was stored (NSE refreshes OI ~once a minute; premium-only polls
        every 3-6 s would redo identical work); otherwise the last report with its age and staleness refreshed."""
        key = None if expiry is None else expiry.isoformat()
        cache: dict[str | None, dict[str, Any]] = self.__dict__.setdefault("_cache", {})
        rep = cache.get(key)
        if stored or rep is None:
            rep = self.report(expiry, now_ts)
            cache[key] = rep
            return rep
        e = self.exp.get(key or "")
        if e is None or not e.snaps:
            return rep
        age = (now_ts - e.snaps[-1].ts) / 60
        q = dict(rep.get("data_quality") or {})
        q["snapshot_age_min"] = round(age, 2)
        q["duplicate_oi_snapshots_skipped"] = e.duplicates
        out = {**rep, "data_quality": q}
        if age > self.p.stale_min and rep.get("status") != "STALE":
            q["flags"] = sorted({*(q.get("flags") or []), "OI_SNAPSHOT_STALE"})
            q["status"] = "STALE"
            out["status"] = "STALE"
            out["assessment"] = {**(rep.get("assessment") or {}), "overall": "INSUFFICIENT_DATA"}
        return out

    # -- helpers ---------------------------------------------------------------------------------------------
    def _at(self, e: _Exp, minutes: float) -> _Snap | None:
        """The newest stored snapshot at least ``minutes`` before the newest (None when history is shorter than
        90 % of the window — a shorter span is never presented as the full window)."""
        if len(e.snaps) < 2:
            return None
        t1 = e.snaps[-1].ts
        best = None
        for s in e.snaps:
            if s.ts <= t1 - minutes * 60:
                best = s
        if best is None and t1 - e.snaps[0].ts >= 0.9 * minutes * 60:
            best = e.snaps[0]
        return best

    def _diffs(self, e: _Exp, sym: str) -> list[tuple[float, float]]:
        """(minutes, ΔOI) between consecutive stored snapshots holding the contract, oldest first."""
        out = []
        prev: _Snap | None = None
        for s in e.snaps:
            g = s.legs.get(sym)
            if g is None or g.oi is None:
                continue
            if prev is not None and (pg := prev.legs.get(sym)) is not None and pg.oi is not None:
                out.append(((s.ts - prev.ts) / 60.0, g.oi - pg.oi))
            prev = s
        return out

    # -- the report ------------------------------------------------------------------------------------------
    def report(self, expiry: dt.date | None, now_ts: float) -> dict[str, Any]:
        p = self.p
        w_ = p.main_window_min
        wk, pk, prk, ivk = f"d_oi_{w_}m", f"d_oi_pct_{w_}m", f"d_premium_{w_}m", f"d_iv_{w_}m"
        key = None if expiry is None else expiry.isoformat()
        e = self.exp.get(key or "")
        if e is None or not e.snaps:
            return {"status": "NO_DATA", "expiry": key, "advisory": True}
        cur = e.snaps[-1]
        prev = e.snaps[-2] if len(e.snaps) >= 2 else None
        w0 = self._at(e, p.main_window_min)
        ref = cur.ref
        strikes = sorted({g.strike for g in cur.legs.values()})
        step = strike_step(strikes) or 50.0
        fut_ch = None
        if w0 is not None:
            a, b = (w0.fut if w0.fut is not None else w0.ref), (cur.fut if cur.fut is not None else cur.ref)
            fut_ch = None if a is None or b is None else b - a
        fut_dir = 0 if fut_ch is None or abs(fut_ch) < p.fut_move_pts else (1 if fut_ch > 0 else -1)

        # ---- data quality ----
        ints = [(b.ts - a.ts) / 60 for a, b in itertools.pairwise(e.snaps)]
        med = statistics.median(ints) if ints else None
        miss_g = sum(1 for g in cur.legs.values() if None in (g.delta, g.gamma, g.vega, g.theta))
        bad_iv = sum(1 for g in cur.legs.values() if g.iv is None or g.iv > 300)
        age_min = (now_ts - cur.ts) / 60
        universe_added = sorted(set(strikes) - e.open_strikes)
        universe_removed = sorted(e.open_strikes - set(strikes))
        dq_flags = []
        if age_min > p.stale_min:
            dq_flags.append("OI_SNAPSHOT_STALE")
        if med and ints and max(ints) > 3 * med and max(ints) > p.stale_min:
            dq_flags.append("IRREGULAR_SNAPSHOT_INTERVALS")
        if miss_g:
            dq_flags.append("GREEKS_MISSING")
        if bad_iv:
            dq_flags.append("IV_INVALID_OR_MISSING")
        if universe_added or universe_removed:
            dq_flags.append("STRIKE_UNIVERSE_CHANGED")
        if expiry is not None and expiry < dt.datetime.fromtimestamp(now_ts, dt.UTC).date():
            dq_flags.append("EXPIRED_CONTRACTS")
        if self.mult is None:
            dq_flags.append("OI_UNIT_UNVERIFIED_EXPOSURES_NULL")
        quality = {
            "oi_snapshots": len(e.snaps),
            "duplicate_oi_snapshots_skipped": e.duplicates,
            "median_interval_min": _r(med),
            "max_interval_min": _r(max(ints) if ints else None),
            "snapshot_age_min": _r(age_min),
            "timestamp_basis": "LOCAL_RECEIVE (no exchange timestamp in optionchain)",
            "missing_greeks_legs": miss_g,
            "invalid_iv_legs": bad_iv,
            "strikes_added_since_open": universe_added,
            "strikes_removed_since_open": universe_removed,
            "flags": dq_flags,
            "status": "STALE" if "OI_SNAPSHOT_STALE" in dq_flags else ("OK" if len(e.snaps) >= 3 else "BUILDING"),
        }
        fresh = quality["status"] == "OK"

        # ---- contract level ----
        contracts: list[dict[str, Any]] = []
        for sym, g in cur.legs.items():
            if g.oi is None:
                continue
            pg = None if prev is None else prev.legs.get(sym)
            wg = None if w0 is None else w0.legs.get(sym)
            d_last = None if pg is None or pg.oi is None else g.oi - pg.oi
            d_open = None if sym not in e.open_oi else g.oi - e.open_oi[sym]
            d_prev_sess = g.oich if g.oich is not None else (None if g.prev_oi is None else g.oi - g.prev_oi)
            d_w = None if wg is None or wg.oi is None else g.oi - wg.oi
            dp_last = None if pg is None or pg.ltp is None or g.ltp is None else g.ltp - pg.ltp
            dp_w = None if wg is None or wg.ltp is None or g.ltp is None else g.ltp - wg.ltp
            div_last = None if pg is None or pg.iv is None or g.iv is None else g.iv - pg.iv
            div_w = None if wg is None or wg.iv is None or g.iv is None else g.iv - wg.iv
            ivol = None if pg is None or pg.vol is None or g.vol is None or g.vol < pg.vol else g.vol - pg.vol
            hist = e.vols.get(sym) or []
            base = statistics.fmean(hist[:-1]) if len(hist) >= 6 else None
            rvol = None if ivol is None or not base else round(ivol / base, 2)
            mins = None if pg is None else (cur.ts - prev.ts) / 60 if prev is not None else None
            diffs = self._diffs(e, sym)
            rates = [d / m for m, d in diffs if m > 0]
            rate = rates[-1] if rates else None
            accel = rates[-1] - rates[-2] if len(rates) >= 2 else None
            sgn = [1 if d > 0 else -1 if d < 0 else 0 for _, d in diffs[-p.persist_n :]]
            nz = [s for s in sgn if s]
            lead = nz[-1] if nz else 0
            persist = None if len(sgn) < 3 else round(sum(1 for s in sgn if s == lead and s) / len(sgn), 2)
            run = 0
            for s in reversed(sgn):
                if s == lead and s:
                    run += 1
                elif s:
                    break
            flips = sum(1 for a, b in itertools.pairwise(nz) if a != b)
            dist = None if ref is None else g.strike - ref
            money = None
            if dist is not None:
                money = (
                    "ATM"
                    if abs(dist) <= step / 2
                    else (("ITM" if dist < 0 else "OTM") if g.kind == "CE" else ("ITM" if dist > 0 else "OTM"))
                )
            sigp = price_significance(g.mid if g.mid is not None else g.ltp, p.tick)
            oi_ok = (
                d_w is not None and wg is not None and wg.oi is not None and wg.oi > 0 and abs(d_w) / wg.oi >= p.oi_sig
            )
            px_ok = dp_w is not None and sigp is not None and abs(dp_w) >= sigp
            cls = classify(dp_w or 0.0, d_w or 0.0) if oi_ok and px_ok else "NEUTRAL"
            cls_last = classify(dp_last or 0.0, d_last or 0.0) if d_last and dp_last else "NEUTRAL"
            m = self.mult
            dd = None if m is None or d_w is None or g.delta is None else d_w * m * g.delta
            dg = None if m is None or d_w is None or g.gamma is None else d_w * m * g.gamma
            dv = None if m is None or d_w is None or g.vega is None else d_w * m * g.vega
            prox_now = None if m is None or g.delta is None else g.oi * m * g.delta
            prox_prev = None if m is None or wg is None or wg.oi is None or wg.delta is None else wg.oi * m * wg.delta
            theta_px = None if m is None or g.theta is None else g.oi * m * g.theta
            # premium decomposition over the window, with the window-start Greeks (Taylor; residual = model/market)
            decomp = None
            if wg is not None and dp_w is not None and wg.delta is not None and w0 is not None:
                ds = None if cur.ref is None or w0.ref is None else cur.ref - w0.ref
                if ds is not None:
                    d_t = (cur.ts - w0.ts) / 86400.0
                    part_s = wg.delta * ds + 0.5 * (wg.gamma or 0.0) * ds * ds
                    part_v = 0.0 if div_w is None or wg.vega is None else wg.vega * div_w
                    part_t = 0.0 if wg.theta is None else wg.theta * d_t
                    decomp = {
                        "underlying": _r(part_s),
                        "iv": _r(part_v),
                        "time": _r(part_t),
                        "residual": _r(dp_w - part_s - part_v - part_t),
                    }
            sup: list[str] = []
            con: list[str] = []
            miss: list[str] = []
            if cls != "NEUTRAL":
                sup.append("OI change significant over the window")
                sup.append("premium change significant over the window")
                (sup if persist is not None and persist >= 0.67 else miss if persist is None else con).append(
                    "OI direction persistent over recent snapshots"
                )
                if rvol is None:
                    miss.append("relative volume (session baseline not yet available)")
                else:
                    (sup if rvol >= 1.0 else con).append(f"relative volume {rvol}")
                buy_cls = cls in ("LONG_BUILDUP", "SHORT_COVERING")
                if div_w is None:
                    miss.append("IV change")
                else:
                    (sup if (div_w > 0) == buy_cls else con).append(f"IV change {div_w:+.2f} pts")
                # premium-raising classes expect the underlying moving the option's way; premium-falling ones
                # expect it moving against the option (or time decay)
                opt_way = 1 if g.kind == "CE" else -1
                expect = opt_way if buy_cls else -opt_way
                if fut_dir == 0:
                    miss.append("a futures move over the window")
                else:
                    (sup if fut_dir == expect else con).append(f"futures {fut_ch:+.1f} pts over the window")
                (sup if fresh else miss).append("data fresh")
            conf = (
                None
                if cls == "NEUTRAL"
                else ("HIGH" if len(sup) >= 6 and not con else "MEDIUM" if len(sup) >= 4 and len(con) <= 1 else "LOW")
            )
            contracts.append(
                {
                    "symbol": sym,
                    "expiry": key,
                    "strike": g.strike,
                    "type": g.kind,
                    "oi": g.oi,
                    "oi_prev_snapshot": None if pg is None else pg.oi,
                    "d_oi_last": d_last,
                    "d_oi_pct_last": _pct(d_last, None if pg is None else pg.oi),
                    "d_oi_open": d_open,
                    "d_oi_pct_open": _pct(d_open, e.open_oi.get(sym)),
                    "d_oi_prev_session": d_prev_sess,
                    "d_oi_pct_prev_session": _pct(d_prev_sess, g.prev_oi),
                    wk: d_w,
                    pk: _pct(d_w, None if wg is None else wg.oi),
                    "new_positioning": bool(g.prev_oi == 0 and g.oi > 0) or (sym not in e.open_oi),
                    "ltp": g.ltp,
                    "d_premium_last": _r(dp_last),
                    "d_premium_pct_last": _pct(dp_last, None if pg is None else pg.ltp),
                    prk: _r(dp_w),
                    f"d_premium_pct_{p.main_window_min}m": _pct(dp_w, None if wg is None else wg.ltp),
                    "volume": g.vol,
                    "interval_volume": ivol,
                    "rvol_session": rvol,
                    "volume_oi_ratio": None if ivol is None or pg is None or not pg.oi else _r(ivol / pg.oi, 4),
                    "abs_d_oi_volume_ratio": None
                    if ivol is None or not ivol or d_last is None
                    else _r(abs(d_last) / ivol, 4),
                    "iv": _r(g.iv),
                    "d_iv_last": _r(div_last),
                    ivk: _r(div_w),
                    "d_iv_pct_last": _pct(div_last, None if pg is None else pg.iv),
                    "delta": g.delta,
                    "gamma": g.gamma,
                    "theta": g.theta,
                    "vega": g.vega,
                    "oi_rate_per_min": _r(rate, 1),
                    "oi_accel_per_min": _r(accel, 1),
                    "interval_min": _r(mins),
                    "persistence": persist,
                    "persistence_run": run,
                    "direction_changes": flips,
                    "distance_pts": _r(dist),
                    "distance_pct": None if dist is None or not ref else _r(100 * dist / ref, 3),
                    "moneyness": money,
                    "distance_weight": None if dist is None else _r(math.exp(-abs(dist) / p.dist_scale_pts), 4),
                    "class": cls,
                    "class_last_snapshot": cls_last,
                    "reading": CLASS_NAME.get((g.kind, cls), "no significant positioning change"),
                    "confidence": conf,
                    "supporting": sup,
                    "contradicting": con,
                    "missing": miss,
                    "delta_exposure_change": _r(dd),
                    "gamma_exposure_change": _r(dg, 4),
                    "vega_exposure_change": _r(dv),
                    "delta_oi_proxy": _r(prox_now),
                    "delta_oi_proxy_change": None
                    if prox_now is None or prox_prev is None
                    else _r(prox_now - prox_prev),
                    "theta_oi_proxy": _r(theta_px),
                    "premium_decomposition": decomp,
                }
            )
        contracts.sort(key=lambda c: (c["strike"], c["type"]))

        # ---- chain level ----
        def tot(kind: str, f: str, sign: int = 0) -> float | None:
            vals = [c[f] for c in contracts if c["type"] == kind and c[f] is not None]
            if sign:
                vals = [v for v in vals if (v > 0) == (sign > 0) and v != 0]
            return float(sum(vals)) if vals else None

        legs_now = [
            Leg(g.strike, g.kind, s, g.ltp, None, None, g.oi, g.oich, g.prev_oi, g.vol, None, None, None, None, None)
            for s, g in cur.legs.items()
        ]
        pcr_oi, pcr_vol = pcr(legs_now)
        prev_pcr = None
        if prev is not None:
            prev_pcr = pcr(
                [
                    Leg(g.strike, g.kind, s, None, None, None, g.oi, None, None, g.vol, None, None, None, None, None)
                    for s, g in prev.legs.items()
                ]
            )[0]
        open_ce = sum(v for s, v in e.open_oi.items() if s in cur.legs and cur.legs[s].kind == "CE")
        open_pe = sum(v for s, v in e.open_oi.items() if s in cur.legs and cur.legs[s].kind == "PE")
        open_pcr = None if not open_ce else open_pe / open_ce
        ce_w, pe_w = tot("CE", wk), tot("PE", wk)
        pcr_doi = None
        pcr_doi_note = None
        if ce_w is None or pe_w is None:
            pcr_doi_note = "window ΔOI not available yet"
        elif ce_w > 0 and pe_w > 0:
            pcr_doi = round(pe_w / ce_w, 3)
        else:
            pcr_doi_note = f"not interpreted: CE ΔOI {ce_w:+.0f}, PE ΔOI {pe_w:+.0f} (a ratio needs both positive)"
        attrib = []
        if prev is not None and pcr_oi is not None and prev_pcr is not None and pcr_oi != prev_pcr:
            dce, dpe = tot("CE", "d_oi_last"), tot("PE", "d_oi_last")
            if dpe and dpe > 0:
                attrib.append("put OI increased")
            if dpe and dpe < 0:
                attrib.append("put OI decreased")
            if dce and dce > 0:
                attrib.append("call OI increased")
            if dce and dce < 0:
                attrib.append("call OI decreased")
        atm_k = None if ref is None else min(strikes, key=lambda k: abs(k - ref))
        near = [] if atm_k is None else [k for k in strikes if abs(k - atm_k) <= p.near_atm * step + 1e-9]

        def band_pcr(keep: Iterable[tuple[float, str]]) -> float | None:
            ks = set(keep)
            ce = sum(c["oi"] for c in contracts if (c["strike"], c["type"]) in ks and c["type"] == "CE")
            pe = sum(c["oi"] for c in contracts if (c["strike"], c["type"]) in ks and c["type"] == "PE")
            return None if not ce else round(pe / ce, 3)

        pcr_near = band_pcr((k, t) for k in near for t in ("CE", "PE"))
        pcr_otm = band_pcr((c["strike"], c["type"]) for c in contracts if c["moneyness"] == "OTM")

        # concentration (shares, change since open), top strikes, migration
        conc: dict[str, list[dict[str, Any]]] = {}
        migration: dict[str, Any] = {}
        for kind in ("CE", "PE"):
            side = [c for c in contracts if c["type"] == kind]
            total = sum(c["oi"] for c in side) or 0.0
            o_tot = open_ce if kind == "CE" else open_pe
            rows = []
            for c in sorted(side, key=lambda c: -c["oi"])[: p.top_n]:
                share = c["oi"] / total if total else None
                o = e.open_oi.get(c["symbol"])
                share0 = None if o is None or not o_tot else o / o_tot
                k2 = (kind, c["strike"])
                e.top_since.setdefault(k2, cur.ts)
                dw, dwp = c[wk], c[pk]
                state = "STABLE"
                if dwp is not None and abs(dwp) >= 100 * p.oi_sig:
                    state = "STRENGTHENING" if dw > 0 else "WEAKENING"
                rows.append(
                    {
                        "strike": c["strike"],
                        "oi": c["oi"],
                        "share": _r(share, 4),
                        "share_change_since_open": None if share is None or share0 is None else _r(share - share0, 4),
                        "d_oi": dw,
                        "d_oi_pct": dwp,
                        "d_premium": c[prk],
                        "interval_volume": c["interval_volume"],
                        "d_iv": c[ivk],
                        "distance_pts": c["distance_pts"],
                        "in_top_min": _r((cur.ts - e.top_since[k2]) / 60, 1),
                        "state": state,
                        "concentration": share is not None and share >= p.conc_min,
                    }
                )
            for k2 in [k for k in e.top_since if k[0] == kind and k[1] not in {r["strike"] for r in rows}]:
                del e.top_since[k2]
            conc[kind] = rows
            now_c = centroid({c["strike"]: c["oi"] for c in side})
            open_c = centroid(
                {cur.legs[s].strike: v for s, v in e.open_oi.items() if s in cur.legs and cur.legs[s].kind == kind}
            )
            w_c = (
                None if w0 is None else centroid({g.strike: g.oi for g in w0.legs.values() if g.kind == kind and g.oi})
            )
            shift = None if now_c is None or w_c is None else now_c - w_c
            toward = None
            if shift is not None and ref is not None and w_c is not None and abs(shift) >= step / 4:
                toward = "TOWARD_SPOT" if abs(now_c - ref) < abs(w_c - ref) else "AWAY_FROM_SPOT"  # type: ignore[operator]
            migration[kind] = {
                "centroid": _r(now_c),
                "centroid_open": _r(open_c),
                f"shift_{p.main_window_min}m_pts": _r(shift),
                "direction": toward,
            }
        movers = sorted((c for c in contracts if c[wk] is not None), key=lambda c: -abs(c[wk]))
        largest_add = [
            {"strike": c["strike"], "type": c["type"], "d_oi": c[wk]}
            for c in sorted((c for c in contracts if (c[wk] or 0) > 0), key=lambda c: -c[wk])[:3]
        ]
        largest_cut = [
            {"strike": c["strike"], "type": c["type"], "d_oi": c[wk]}
            for c in sorted((c for c in contracts if (c[wk] or 0) < 0), key=lambda c: c[wk])[:3]
        ]
        largest_pct = [
            {"strike": c["strike"], "type": c["type"], "d_oi_pct": c[pk]}
            for c in sorted((c for c in contracts if c[pk] is not None), key=lambda c: -abs(c[pk]))[:3]
        ]
        dw_sum = {
            f"{k}_{s}": _r(
                sum(
                    (c["distance_weight"] or 0) * c[wk]
                    for c in contracts
                    if c["type"] == k and c[wk] is not None and (c[wk] > 0) == (s == "pos") and c[wk]
                )
            )
            for k in ("CE", "PE")
            for s in ("pos", "neg")
        }
        absw = sum(abs(c[wk]) for c in movers) or 0.0
        dist_share = {
            m: None if not absw else _r(sum(abs(c[wk]) for c in movers if c["moneyness"] == m) / absw, 3)
            for m in ("ITM", "ATM", "OTM")
        }
        top2 = None if not absw else sum(abs(c[wk]) for c in movers[:2]) / absw
        if not absw:
            spread = "NO_WINDOW_CHANGE"
        elif top2 is not None and top2 >= 0.6:
            spread = "CONCENTRATED_IN_ONE_OR_TWO_STRIKES"
        elif max(v or 0 for v in dist_share.values()) >= 0.6:
            spread = "CONCENTRATED_" + max(dist_share, key=lambda m: dist_share[m] or 0)
        else:
            spread = "BROAD_BASED"

        # ---- events: covering / unwinding / squeeze / writing / walls ----
        def legs_of(kind: str, cls: str) -> list[dict[str, Any]]:
            return [c for c in contracts if c["type"] == kind and c["class"] == cls]

        def stage(kind: str, cls: str) -> str:
            now_l = legs_of(kind, cls)
            if not now_l:
                return "NONE"
            mag = sum(abs(c[wk] or 0) for c in now_l)
            prev_w = self._at(e, 2 * p.main_window_min)
            prior = 0.0
            if prev_w is not None and w0 is not None:
                for c in now_l:
                    a, b = prev_w.legs.get(c["symbol"]), w0.legs.get(c["symbol"])
                    if a is not None and b is not None and a.oi is not None and b.oi is not None:
                        prior += abs(b.oi - a.oi)
            acc = [c["oi_accel_per_min"] for c in now_l if c["oi_accel_per_min"] is not None]
            sgn = -1 if cls in ("SHORT_COVERING", "LONG_UNWINDING") else 1
            if prev_w is None:
                return "DEVELOPING"
            if acc and statistics.fmean(acc) * sgn > 0 and mag > prior:
                return "ACCELERATING"
            if mag > prior * 1.1:
                return "STRENGTHENING"
            if mag < prior * 0.9:
                return "FADING"
            return "DEVELOPING"

        conc_strikes = {kind: {r["strike"] for r in conc[kind] if r["concentration"]} for kind in ("CE", "PE")}
        events: list[dict[str, Any]] = []
        for kind, way in (("CE", 1), ("PE", -1)):
            cov = legs_of(kind, "SHORT_COVERING")
            if cov:
                at_conc = [c["strike"] for c in cov if c["strike"] in conc_strikes[kind]]
                vol_ok = any((c["rvol_session"] or 0) >= 1.0 for c in cov)
                ok = fut_dir == way
                st_ = stage(kind, "SHORT_COVERING") if ok else "INSUFFICIENT_EVIDENCE"
                events.append(
                    {
                        "event": f"{'CALL' if kind == 'CE' else 'PUT'}_SHORT_COVERING",
                        "stage": st_,
                        "strikes": [c["strike"] for c in cov][:6],
                        "at_concentrations": at_conc,
                        "futures_confirms": ok,
                        "volume_confirms": vol_ok,
                        "needs": [
                            "Orderbook: aggressive futures " + ("buying" if way > 0 else "selling"),
                            "5-minute " + ("HH/HL" if way > 0 else "LH/LL") + " structure",
                            "price acceptance beyond the level",
                        ],
                    }
                )
                if at_conc and ok and vol_ok and any((c[pk] or 0) <= -200 * p.oi_sig for c in cov):
                    events.append(
                        {
                            "event": f"POSSIBLE_{'CALL' if kind == 'CE' else 'PUT'}_SQUEEZE",
                            "stage": st_,
                            "strikes": at_conc,
                            "basis": "rapid OI reduction at a concentration + premium up + futures move + "
                            "relative volume ≥ 1 (falling OI alone never declares a squeeze)",
                        }
                    )
            unw = legs_of(kind, "LONG_UNWINDING")
            if unw:
                events.append(
                    {
                        "event": f"{'CALL' if kind == 'CE' else 'PUT'}_LONG_UNWINDING",
                        "stage": stage(kind, "LONG_UNWINDING"),
                        "strikes": [c["strike"] for c in unw][:6],
                        "underlying_against_option": fut_dir == -way,
                        "iv_contracting": all((c[ivk] or 0) < 0 for c in unw),
                    }
                )
            wr = legs_of(kind, "SHORT_BUILDUP")
            if wr:
                where = [c["strike"] for c in wr if c["distance_pts"] is not None and c["distance_pts"] * way >= 0]
                events.append(
                    {
                        "event": "POSSIBLE_CALL_WRITING" if kind == "CE" else "POSSIBLE_PUT_WRITING",
                        "stage": stage(kind, "SHORT_BUILDUP"),
                        "strikes": [c["strike"] for c in wr][:6],
                        "beyond_spot": where,
                        "reading": ("resistance-building above spot" if kind == "CE" else "support-building below spot")
                        if where
                        else "near / through spot",
                    }
                )
            lb = legs_of(kind, "LONG_BUILDUP")
            if lb:
                events.append(
                    {
                        "event": "POSSIBLE_CALL_BUYING" if kind == "CE" else "POSSIBLE_PUT_BUYING",
                        "stage": stage(kind, "LONG_BUILDUP"),
                        "strikes": [c["strike"] for c in lb][:6],
                    }
                )
            for r in conc[kind]:
                if r["state"] == "WEAKENING":
                    events.append(
                        {
                            "event": f"{'CALL' if kind == 'CE' else 'PUT'}_CONCENTRATION_WEAKENING",
                            "strike": r["strike"],
                            "d_oi_pct": r["d_oi_pct"],
                            "reading": "possible removal of positioning ahead of a breakout"
                            if (r["distance_pts"] or 0) * way > 0
                            else "concentration through spot weakening",
                            "note": "an OI concentration is outstanding contracts, not resting orders",
                        }
                    )

        # ---- divergences (§10) over the window ----
        def near_sum(kind: str) -> float | None:
            vals = [c[wk] for c in contracts if c["type"] == kind and c["strike"] in near and c[wk] is not None]
            return float(sum(vals)) if vals else None

        nce, npe = near_sum("CE"), near_sum("PE")
        sig_abs = {
            k: p.oi_sig
            * sum(
                (w0.legs[c["symbol"]].oi or 0)
                for c in contracts
                if c["type"] == k and c["strike"] in near and w0 is not None and c["symbol"] in w0.legs
            )
            for k in ("CE", "PE")
        }

        def moved(v: float | None, kind: str, sign: int) -> bool:
            return v is not None and sig_abs[kind] > 0 and v * sign >= sig_abs[kind]

        div: list[dict[str, Any]] = []

        def add(i: int, text: str, cond: bool, **kw: Any) -> None:
            if cond:
                div.append({"id": i, "scenario": text, **kw})

        add(
            1,
            "underlying rising while near-ATM call OI decreases",
            fut_dir > 0 and moved(nce, "CE", -1),
            reading="consistent with call short covering; confirm with call premiums rising and futures buying",
        )
        add(
            2,
            "underlying falling while near-ATM put OI decreases",
            fut_dir < 0 and moved(npe, "PE", -1),
            reading="consistent with put short covering; confirm with put premiums rising and futures selling",
        )
        add(
            3,
            "underlying rising while call OI increases",
            fut_dir > 0 and moved(nce, "CE", 1),
            reading="call buying or call writing into the rise — the classes per strike decide which",
        )
        add(
            4,
            "underlying falling while put OI increases",
            fut_dir < 0 and moved(npe, "PE", 1),
            reading="put buying / hedging or put writing into the fall — the classes per strike decide which",
        )
        add(
            5,
            "both call and put OI increasing",
            moved(nce, "CE", 1) and moved(npe, "PE", 1),
            reading="fresh positioning both sides (range / straddle writing or hedged spreads possible)",
        )
        add(
            6,
            "both call and put OI decreasing",
            moved(nce, "CE", -1) and moved(npe, "PE", -1),
            reading="positions closing both sides (expiry run-off or rollover possible)",
        )
        p_up_oi_dn = [
            c["strike"] for c in contracts if (c[prk] or 0) > 0 and (c[wk] or 0) < 0 and c["class"] != "NEUTRAL"
        ]
        p_dn_oi_up = [
            c["strike"] for c in contracts if (c[prk] or 0) < 0 and (c[wk] or 0) > 0 and c["class"] != "NEUTRAL"
        ]
        add(
            7,
            "premium rising while OI decreasing",
            bool(p_up_oi_dn),
            strikes=p_up_oi_dn[:6],
            breadth="BROAD" if len(p_up_oi_dn) >= 4 else "ISOLATED",
        )
        add(
            8,
            "premium falling while OI increasing",
            bool(p_dn_oi_up),
            strikes=p_dn_oi_up[:6],
            breadth="BROAD" if len(p_dn_oi_up) >= 4 else "ISOLATED",
        )
        piv = [
            c["strike"]
            for c in contracts
            if c["strike"] in near and c[prk] and c[ivk] and (c[prk] > 0) != (c[ivk] > 0) and abs(c[ivk]) >= 0.5
        ]
        add(
            9,
            "premium and IV moving in opposite directions (near ATM, |ΔIV| ≥ 0.5 pt)",
            bool(piv),
            strikes=piv[:6],
            reading="premium driven by the underlying / time against IV — see premium_decomposition",
        )
        lean_num = sum(LEAN[(c["type"], c["class"])] * abs(c[wk] or 0) for c in contracts if c["class"] != "NEUTRAL")
        lean_den = sum(abs(c[wk] or 0) for c in contracts if c["class"] != "NEUTRAL")
        lean = None if not lean_den else round(lean_num / lean_den, 2)
        add(
            10,
            "futures moving strongly while option positioning is weak or contradictory",
            fut_ch is not None
            and abs(fut_ch) >= 2 * p.fut_move_pts
            and (lean is None or abs(lean) < 0.2 or (lean > 0) != (fut_ch > 0)),
            futures_change=_r(fut_ch),
            positioning_lean=lean,
        )
        opp = []
        for kind in ("CE", "PE"):
            side = sorted(
                (c for c in contracts if c["type"] == kind and c["class"] != "NEUTRAL"), key=lambda c: c["strike"]
            )
            for c1, c2 in itertools.pairwise(side):
                if (
                    abs(c2["strike"] - c1["strike"]) <= step + 1e-9
                    and LEAN[(kind, c1["class"])] != LEAN[(kind, c2["class"])]
                ):
                    opp.append(
                        {"type": kind, "strikes": [c1["strike"], c2["strike"]], "classes": [c1["class"], c2["class"]]}
                    )
        add(
            11,
            "neighbouring strikes showing opposing positioning",
            bool(opp),
            pairs=opp[:4],
            reading="spreads, rolls or hedges are possible — weakens any single-strike reading",
        )

        def lean_of(ms: set[str]) -> float | None:
            xs = [c for c in contracts if c["class"] != "NEUTRAL" and c["moneyness"] in ms]
            d = sum(abs(c[wk] or 0) for c in xs)
            return None if not d else round(sum(LEAN[(c["type"], c["class"])] * abs(c[wk] or 0) for c in xs) / d, 2)

        l_atm, l_otm = lean_of({"ATM"}), lean_of({"OTM"})
        add(
            12,
            "ATM and OTM positioning diverging",
            l_atm is not None and l_otm is not None and l_atm * l_otm < 0 and abs(l_atm - l_otm) >= 0.5,
            atm_lean=l_atm,
            otm_lean=l_otm,
        )

        # ---- cross-expiry (§12) ----
        cross = self._cross(key, now_ts)
        if cross.get("divergence"):
            div.append(
                {"id": 13, "scenario": "near-expiry and next-expiry positioning diverging", **cross["divergence"]}
            )

        # ---- assessment ----
        bull, bear = [], []
        for ev in events:
            n = ev["event"]
            if ev.get("stage") in ("NONE", "INSUFFICIENT_EVIDENCE"):
                continue
            if n in ("CALL_SHORT_COVERING", "POSSIBLE_CALL_SQUEEZE", "POSSIBLE_CALL_BUYING", "PUT_LONG_UNWINDING"):
                bull.append(n)
            elif n == "POSSIBLE_PUT_WRITING" and ev.get("beyond_spot"):
                bull.append("POSSIBLE_PUT_WRITING_BELOW_SPOT")
            elif n == "CALL_CONCENTRATION_WEAKENING" and "breakout" in str(ev.get("reading")):
                bull.append("CALL_CONCENTRATION_WEAKENING_ABOVE")
            if n in ("PUT_SHORT_COVERING", "POSSIBLE_PUT_SQUEEZE", "POSSIBLE_PUT_BUYING", "CALL_LONG_UNWINDING"):
                bear.append(n)
            elif n == "POSSIBLE_CALL_WRITING" and ev.get("beyond_spot"):
                bear.append("POSSIBLE_CALL_WRITING_ABOVE_SPOT")
            elif n == "PUT_CONCENTRATION_WEAKENING" and "breakout" in str(ev.get("reading")):
                bear.append("PUT_CONCENTRATION_WEAKENING_BELOW")
        if not fresh:
            overall = "INSUFFICIENT_DATA"
        elif bull and bear:
            overall = "MIXED_POSITIONING"
        elif bull:
            overall = "BULLISH_POSITIONING_EVIDENCE"
        elif bear:
            overall = "BEARISH_POSITIONING_EVIDENCE"
        else:
            overall = "NEUTRAL_POSITIONING"
        if any(d["id"] in (10, 11, 12, 13) for d in div) and overall in (
            "BULLISH_POSITIONING_EVIDENCE",
            "BEARISH_POSITIONING_EVIDENCE",
        ):
            overall_note = "divergence present: treat as weaker evidence"
        else:
            overall_note = None
        trend_rel = None
        if fut_dir and overall in ("BULLISH_POSITIONING_EVIDENCE", "BEARISH_POSITIONING_EVIDENCE"):
            trend_rel = (
                "SUPPORTS_FUTURES_MOVE" if (fut_dir > 0) == (overall.startswith("BULL")) else "CONTRADICTS_FUTURES_MOVE"
            )
        return {
            "status": "OK" if fresh else quality["status"],
            "advisory": True,
            "expiry": key,
            "ts": dt.datetime.fromtimestamp(cur.ts, dt.UTC).isoformat(timespec="seconds"),
            "window_min": p.main_window_min,
            "futures_change_window": _r(fut_ch),
            "data_quality": quality,
            "observed": "OI, premium, volume, IV, Greeks per snapshot; futures / underlying price",
            "unknown": list(UNKNOWNS),
            "chain": {
                "total_ce_oi": tot("CE", "oi"),
                "total_pe_oi": tot("PE", "oi"),
                "ce_d_oi_last": tot("CE", "d_oi_last"),
                "pe_d_oi_last": tot("PE", "d_oi_last"),
                "ce_d_oi_window": ce_w,
                "pe_d_oi_window": pe_w,
                "ce_d_oi_open": tot("CE", "d_oi_open"),
                "pe_d_oi_open": tot("PE", "d_oi_open"),
                "ce_d_oi_window_pos": tot("CE", wk, 1),
                "ce_d_oi_window_neg": tot("CE", wk, -1),
                "pe_d_oi_window_pos": tot("PE", wk, 1),
                "pe_d_oi_window_neg": tot("PE", wk, -1),
                "pcr_oi": _r(pcr_oi, 3),
                "pcr_vol": _r(pcr_vol, 3),
                "pcr_oi_near_atm": pcr_near,
                "pcr_oi_otm": pcr_otm,
                "near_atm_strikes": [min(near), max(near)] if near else None,
                "pcr_change_last": None if pcr_oi is None or prev_pcr is None else _r(pcr_oi - prev_pcr, 4),
                "pcr_change_open": None if pcr_oi is None or open_pcr is None else _r(pcr_oi - open_pcr, 4),
                "pcr_change_open_pct": None
                if pcr_oi is None or not open_pcr
                else _r(100 * (pcr_oi - open_pcr) / open_pcr),
                "pcr_change_attribution": attrib,
                "pcr_d_oi_window": pcr_doi,
                "pcr_d_oi_note": pcr_doi_note,
                "concentration": conc,
                "migration": migration,
                "largest_additions": largest_add,
                "largest_reductions": largest_cut,
                "largest_pct_changes": largest_pct,
                "distance_weighted_d_oi": dw_sum,
                "distance_scale_pts": p.dist_scale_pts,
                "change_distribution": dist_share,
                "positioning_spread": spread,
                "positioning_lean": lean,
                "strike_universe": "all strikes in the polled chain (STRIKE_UNIVERSE_CHANGED flags a change)",
            },
            "events": events[:10],
            "divergences": div,
            "cross_expiry": cross,
            "assessment": {
                "overall": overall,
                "note": overall_note,
                "relation_to_futures": trend_rel,
                "bullish_evidence": bull,
                "bearish_evidence": bear,
                "confirmation_requirements": [
                    "Orderbook: executed aggressor flow and absorption at the strikes' futures equivalents",
                    "Indicators: 5-minute HH/HL or LH/LL structure",
                    "price acceptance beyond the key level",
                ],
                "confidence_basis": "RULE_BASED_UNCALIBRATED (evidence counts; not a probability)",
                "use": "advisory evidence only: never a trade, veto, size or exit by itself",
            },
            "contracts": contracts,
        }

    def _cross(self, key: str | None, now_ts: float) -> dict[str, Any]:
        """Each expiry on its own, then rollover: near-expiry OI falling while the next expiry's rises."""
        per: dict[str, Any] = {}
        for k, e in sorted(self.exp.items()):
            if not e.snaps:
                continue
            cur = e.snaps[-1]
            ce = sum(g.oi or 0 for g in cur.legs.values() if g.kind == "CE")
            pe = sum(g.oi or 0 for g in cur.legs.values() if g.kind == "PE")
            d_open = {
                kind: sum((g.oi or 0) - e.open_oi.get(s, g.oi or 0) for s, g in cur.legs.items() if g.kind == kind)
                for kind in ("CE", "PE")
            }
            ce0 = sum(v for s, v in e.open_oi.items() if s in cur.legs and cur.legs[s].kind == "CE")
            pe0 = sum(v for s, v in e.open_oi.items() if s in cur.legs and cur.legs[s].kind == "PE")
            pcr_now = None if not ce else pe / ce
            pcr_open = None if not ce0 else pe0 / ce0
            per[k] = {
                "ce_oi": ce,
                "pe_oi": pe,
                "pcr_oi": None if pcr_now is None else round(pcr_now, 3),
                "pcr_change_open": None if pcr_now is None or pcr_open is None else round(pcr_now - pcr_open, 3),
                "ce_d_oi_open": d_open["CE"],
                "pe_d_oi_open": d_open["PE"],
                "snapshots": len(e.snaps),
                "last_snapshot_min_ago": round((now_ts - cur.ts) / 60, 1),
            }
        out: dict[str, Any] = {"expiries": per, "aggregation": "never summed across expiries"}
        ks = sorted(per)
        if len(ks) >= 2:
            a, b = per[ks[0]], per[ks[1]]
            roll = []
            for kind in ("CE", "PE"):
                da, db = a[f"{kind.lower()}_d_oi_open"], b[f"{kind.lower()}_d_oi_open"]
                if da < 0 < db:
                    roll.append(
                        {
                            "type": kind,
                            "near_d_oi": da,
                            "next_d_oi": db,
                            "overlap_pct": round(100 * min(-da, db) / max(-da, db), 1),
                        }
                    )
            out["possible_rollover"] = roll or None
            out["note"] = "a near-expiry reduction matched by a next-expiry addition may be rollover, not closure"
            # divergence = the two expiries' PCR moving in OPPOSITE directions since the open (each ≥ 0.05); their
            # levels differ by construction and are not a divergence
            pa, pb = a["pcr_change_open"], b["pcr_change_open"]
            if pa is not None and pb is not None and pa * pb < 0 and min(abs(pa), abs(pb)) >= 0.05:
                out["divergence"] = {"near_pcr_change": pa, "next_pcr_change": pb, "expiries": ks[:2]}
        else:
            out["note"] = "only one expiry seen so far this session (the next expiry is polled every Nth cycle)"
        return out


def params_from(cfg: Any, lot_size: int, oi_unit: str | None, tick: float) -> OiParams:
    """OiParams from the existing config values (no new constants where one already exists)."""
    o = cfg.opt
    stale = getattr(getattr(cfg, "strat", None), "OI_STALE_MIN", None)
    return OiParams(
        lot_size=lot_size,
        oi_unit=oi_unit,
        tick=tick,
        oi_sig=float(o.OI_SIGNIFICANCE),
        conc_min=float(o.OI_CONCENTRATION_MIN),
        dist_scale_pts=float(o.PROXIMITY_DECAY_PTS),
        stale_min=float(stale) if stale is not None else 4.0,
        main_window_min=int(float(o.OI_WINDOW_MIN)),
    )


def compact(rep: Mapping[str, Any], top: int = 4) -> dict[str, Any]:
    """The agent-facing digest (the full contract table stays in the snapshot for the dashboard / storage)."""
    if "significant_contracts" in rep and "contracts" not in rep:  # already a digest
        return dict(rep)
    if rep.get("status") in (None, "NO_DATA"):
        return {"status": rep.get("status") or "NO_DATA", "advisory": True}
    ch = rep.get("chain") or {}
    cs: Sequence[Mapping[str, Any]] = rep.get("contracts") or []
    sig = sorted(
        (c for c in cs if c.get("class") != "NEUTRAL"),
        key=lambda c: -abs(float(c.get(f"d_oi_{rep.get('window_min')}m") or 0)),
    )[:top]
    return {
        "status": rep.get("status"),
        "advisory": True,
        "expiry": rep.get("expiry"),
        "ts": rep.get("ts"),
        "window_min": rep.get("window_min"),
        "futures_change_window": rep.get("futures_change_window"),
        "assessment": rep.get("assessment"),
        "events": rep.get("events"),
        "divergences": [
            {k: d.get(k) for k in ("id", "scenario", "reading", "strikes", "breadth")}
            for d in rep.get("divergences") or []
        ],
        "chain": {
            k: ch.get(k)
            for k in (
                "pcr_oi",
                "pcr_oi_near_atm",
                "pcr_change_open",
                "pcr_change_attribution",
                "pcr_d_oi_window",
                "pcr_d_oi_note",
                "ce_d_oi_window",
                "pe_d_oi_window",
                "positioning_spread",
                "positioning_lean",
                "migration",
                "largest_additions",
                "largest_reductions",
            )
        },
        "concentration": {
            k: [
                {x: r.get(x) for x in ("strike", "oi", "share", "d_oi_pct", "state", "in_top_min")}
                for r in (ch.get("concentration") or {}).get(k) or []
            ][:3]
            for k in ("CE", "PE")
        },
        "significant_contracts": [
            {
                k: c.get(k)
                for k in (
                    "strike",
                    "type",
                    "class",
                    "reading",
                    "confidence",
                    f"d_oi_{rep.get('window_min')}m",
                    f"d_premium_{rep.get('window_min')}m",
                    "persistence",
                    "rvol_session",
                    "contradicting",
                )
            }
            for c in sig
        ],
        "cross_expiry": {k: (rep.get("cross_expiry") or {}).get(k) for k in ("possible_rollover", "divergence")},
        "data_quality": {k: (rep.get("data_quality") or {}).get(k) for k in ("status", "flags", "snapshot_age_min")},
        "unknown": rep.get("unknown"),
    }
