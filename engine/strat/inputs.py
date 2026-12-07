"""Trigger inputs: the desks' published snapshots flattened into the registry's field names.

The Strategies Desk never asks another desk to compute anything (Strategies §12.3): everything here is
read from what the Orderbook, Indicators and Options Desks already publish, plus the clock. Session
percentiles the registry rules rank against (``|OFI|``, visible depth, ``|CVD slope|``) are accumulated
here from those same published values, null below ``PCTILE_MIN_SAMPLES`` — never a guessed threshold.

A field no desk publishes yet is ``NOT_BUILT`` (the trigger then reports ``FIELD_NOT_BUILT``); a field
that is published but null now stays ``None``. ``NOT_BUILT_FIELDS`` lists them with their owner, so the
gap is visible rather than silent.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.ob.pctile import Dist
from engine.opt.adx import WilderAdx
from engine.strat.triggers import NOT_BUILT

__all__ = ["NOT_BUILT_FIELDS", "InputAssembler"]

# field -> who will publish it (Phase 10 is the Execution Desk; the rest are named gaps)
NOT_BUILT_FIELDS: dict[str, str] = {
    "trend_regime": "Options §5 regime TREND / CHOP (computed, not published)",
    "volume_0945_pctile": "Indicators: trailing-60 volume to 09:45 (not published)",
    "suspended_strategies": "Trade Log scalping-drift monitor (Phase 10)",
    "setup_failures_today": "Trade Log (Phase 10)",
    "vrp_pctile": "Options §5.5 VRP percentile (needs the IV history, run Sat 2026-12-05)",
    "effective_ivp": "Options §5.4 IVP with the VIX cross-check (needs the IV history)",
}


@dataclass
class _VaAcceptance:
    """``minutes_continuously_outside`` the value area and the volume accumulated out there, per bar."""

    minutes: int = 0
    volume: float = 0.0
    side: int = 0

    def on_bar(self, close: float, vol: float, vah: float | None, val: float | None) -> None:
        side = 0 if vah is None or val is None else (1 if close > vah else -1 if close < val else 0)
        if side == 0 or side != self.side:
            self.minutes, self.volume = (1, vol) if side else (0, 0.0)
        else:
            self.minutes += 1
            self.volume += vol
        self.side = side


@dataclass
class InputAssembler:
    min_n: int
    session_open: dt.time
    session_close: dt.time
    ofi_abs: Dist = field(init=False)
    depth: Dist = field(init=False)
    slope_abs: Dist = field(init=False)
    bar_vol: Dist = field(init=False)
    last_bar_vol_pctile: float | None = None
    va: _VaAcceptance = field(default_factory=_VaAcceptance)
    last_bar: dict[str, Any] | None = None
    last_bar_ts: int | None = None
    _amended: set[int] = field(default_factory=set)
    prior_high: float | None = None
    prior_low: float | None = None
    session_high: float | None = None
    session_low: float | None = None
    # opt.EVENT_CALENDAR ({name: {date, start, end}}) and opt.ADX_PERIOD; None keeps the field null
    events: Mapping[str, Any] | None = None
    adx_period: int | None = None
    adx: WilderAdx | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.adx = None if self.adx_period is None else WilderAdx(int(self.adx_period))
        self.ofi_abs = Dist("abs_ofi", self.min_n)
        self.depth = Dist("visible_depth", self.min_n)
        self.slope_abs = Dist("abs_cvd_slope", self.min_n)
        self.bar_vol = Dist("bar_volume", self.min_n)

    def on_bar(self, bar: Mapping[str, Any], vah: float | None, val: float | None) -> None:
        """A completed 1-minute bar: OHLC, delta, volume (prices in points); ``ts`` = bar-open ns (optional)."""
        self.last_bar_ts = None if bar.get("ts") is None else int(bar["ts"])
        self.prior_high, self.prior_low = self.session_high, self.session_low
        h, lo = float(bar["high"]), float(bar["low"])
        self.session_high = h if self.session_high is None else max(self.session_high, h)
        self.session_low = lo if self.session_low is None else min(self.session_low, lo)
        self.va.on_bar(float(bar["close"]), float(bar["volume"]), vah, val)
        # the bar's volume ranked against this session's earlier bars (day_extreme_breakout's volume surge)
        self.last_bar_vol_pctile = self.bar_vol.rank(float(bar["volume"]))
        self.bar_vol.add(float(bar["volume"]))
        if self.adx is not None:  # Options §5.7: Wilder ADX on 1-minute bars
            self.adx.update(h, lo, float(bar["close"]))
        self.last_bar = dict(bar)

    def amend(self, xc: Mapping[int, Sequence[float]]) -> None:
        """Exchange 1-minute candles (open, high, low, close, volume by bar-open ns) replace the print-built OHLC.

        Print-built bars miss the trades between conflated pushes (2026-12-03: 131 of 385 opens, up to 24 pts),
        so the last bar's OHLC and the session extremes are corrected from the exchange's own candle as soon as
        it is recorded (~4 s after the minute). Delta and volume stay from the prints (their ratio is the
        aggressor share). Owner 2026-12-07 15:30: triggers judged the 14:47-14:48 surge bars on print OHLC."""
        lb, ts = self.last_bar, self.last_bar_ts
        if lb is None or ts is None:
            return
        for t, row in xc.items():
            if t in self._amended or t > ts:
                continue
            h, lo = float(row[1]), float(row[2])
            if t < ts:  # an earlier bar: it can only widen the extremes before the last bar
                self.prior_high = h if self.prior_high is None else max(self.prior_high, h)
                self.prior_low = lo if self.prior_low is None else min(self.prior_low, lo)
            else:
                lb.update(open=float(row[0]), high=h, low=lo, close=float(row[3]))
            self.session_high = h if self.session_high is None else max(self.session_high, h)
            self.session_low = lo if self.session_low is None else min(self.session_low, lo)
            self._amended.add(t)

    def observe(self, ob: Mapping[str, Any] | None) -> None:
        """Feed the session distributions from one published Orderbook snapshot."""
        if not ob:
            return
        ofi = (ob.get("imbalance") or {}).get("ofi_depth3")
        if ofi is not None:
            self.ofi_abs.add(abs(float(ofi)))
        d = _visible_depth(ob)
        if d is not None:
            self.depth.add(d)
        sl = (ob.get("cvd") or {}).get("slope")
        if sl is not None:
            self.slope_abs.add(abs(float(sl)))

    def assemble(
        self,
        now: dt.datetime,
        ob: Mapping[str, Any] | None,
        ind: Mapping[str, Any] | None,
        opt: Mapping[str, Any] | None,
        exe: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        x: dict[str, Any] = dict.fromkeys(NOT_BUILT_FIELDS, NOT_BUILT)
        ob, ind, opt = ob or {}, ind or {}, opt or {}
        open_dt = dt.datetime.combine(now.date(), self.session_open, now.tzinfo)
        close_dt = dt.datetime.combine(now.date(), self.session_close, now.tzinfo)
        x["now_ist"] = now
        x["minutes_since_open"] = (now - open_dt).total_seconds() / 60
        x["session_minutes_remaining"] = (close_dt - now).total_seconds() / 60
        x["at_seas_entry_window"] = dt.time(15, 0) <= now.time() < dt.time(15, 1)
        # --- Orderbook
        imb, cvd, fp = ob.get("imbalance") or {}, ob.get("cvd") or {}, ob.get("footprint") or {}
        x["price"] = ob.get("last_price")
        x["ofi_multilevel"] = imb.get("ofi_depth3")
        x["ofi_abs_pctile"] = (
            None if x["ofi_multilevel"] is None else self.ofi_abs.rank(abs(float(x["ofi_multilevel"])))
        )
        dep = _visible_depth(ob) if ob else None
        x["depth_pctile"] = self.depth.rank(dep)
        x["cvd_slope"] = cvd.get("slope")
        x["cvd_slope_abs_pctile"] = None if x["cvd_slope"] is None else self.slope_abs.rank(abs(float(x["cvd_slope"])))
        x["unclassified_pct"] = cvd.get("unclassified_pct")
        x["footprint_quality_low"] = None if not fp else fp.get("quality") == "LOW"
        x["bar_delta_divergence"] = fp.get("bar_delta_divergence")
        x["unfinished_levels"] = [float(p) for _, p in fp.get("open_unfinished") or []] if fp else None
        x["active_traps"] = ob.get("trap_zones") if ob else None
        b = self.last_bar
        for k in ("open", "high", "low", "close", "delta", "volume"):
            x[f"bar_{k}"] = None if b is None else b.get(k)
        x["bar_volume_pctile"] = self.last_bar_vol_pctile
        x["bar_closed"] = b is not None
        x["prior_session_high"], x["prior_session_low"] = self.prior_high, self.prior_low
        # --- Indicators
        prof = (ind.get("profile") or {}).get("session") or {}
        prev = (ind.get("profile") or {}).get("previous_session") or {}
        auc, vw = ind.get("auction") or {}, (ind.get("vwap") or {}).get("session") or {}
        reg = ind.get("registry_fields") or {}
        x["vah"], x["val"], x["poc"] = prof.get("vah"), prof.get("val"), prof.get("poc")
        x["maturity"] = auc.get("maturity", prof.get("maturity"))
        x["profile_source"] = prof.get("source")
        x["profile_shape"] = auc.get("profile_shape", prof.get("shape"))
        x["poc_weak"] = None if not prof else "POC_WEAK" in ((ind.get("quality") or {}).get("flags") or [])
        x["profile_quality_low"] = (
            None if not prof else "PROFILE_QUALITY_LOW" in ((ind.get("quality") or {}).get("flags") or [])
        )
        x["lvn_zones"] = None if not prof else _lvn_from(prof)
        x["naked_poc_prices"] = (
            None if not ind else [float(n["price"]) for n in (ind.get("profile") or {}).get("naked_pocs") or []]
        )
        x["auction_state"] = auc.get("auction_state")
        x["vwap"], x["vwap_z"], x["vwap_slope"] = vw.get("value"), vw.get("z_at_snapshot"), vw.get("slope")
        x["ib_high"], x["ib_low"] = reg.get("ib_high"), reg.get("ib_low")
        x["ib_complete"] = x["minutes_since_open"] >= 60
        x["r1_return"], x["r1_sigma"] = reg.get("r1_return"), reg.get("r1_sigma")
        x["jump_stat"], x["jump_n"] = reg.get("jump_stat"), reg.get("jump_n")
        x["prior_vah"], x["prior_val"] = prev.get("vah"), prev.get("val")
        x["minutes_outside_va"] = self.va.minutes if prof else None
        bucket_vols = [float(b["volume"]) for b in prof.get("buckets") or [] if b.get("volume") is not None]
        x["volume_outside_pctile"] = (
            None if not bucket_vols or self.va.side == 0 else Dist("bucket_vol", 1, bucket_vols).rank(self.va.volume)
        )
        x["atr"] = ob.get("atr_1m")  # Wilder ATR(opt.ATR_PERIOD) on 1-minute bars, from the Orderbook snapshot
        lvls = [p for p in (x["vah"], x["val"], x["poc"], *(x["naked_poc_prices"] or [])) if p is not None]
        px = x["price"]
        x["dist_nearest_level"] = None if px is None or not lvls else min(abs(float(px) - float(p)) for p in lvls)
        # --- Options
        lv = opt.get("levels") or {}
        x["oi_walls"] = opt.get("oi_walls") if opt else None
        x["basis"] = opt.get("basis") if opt else None  # future − spot: strikes are spot prices
        x["max_pain"] = (lv.get("max_pain") or {}).get("price") if lv.get("max_pain") else None
        x["nwb"] = (opt.get("writers") or {}).get("nwb")
        x["oi_age_min"] = opt.get("oi_age_min")
        x["smile_unfit"] = opt.get("smile_unfit")
        x["adx"] = None if self.adx is None else self.adx.adx
        # Options writer walls (§4.11.4) and the holding-period expected move (§4.11.8), published by the desk
        x["writer_walls"] = opt.get("writer_walls") if opt else None
        x["expected_move_hold"] = opt.get("expected_move_hold") if opt else None
        # dealer gamma: the sign convention is not validated, so the regime is UNVALIDATED — which never
        # blocks or permits on its own (ready._f_mr blocks only a validated STRONG_NEGATIVE)
        g = opt.get("gamma") if opt else None
        x["gamma_regime"] = None if not opt else (str(g.get("regime")) if g and g.get("validated") and
                                                 g.get("regime") else "UNVALIDATED")  # fmt: skip
        x["macro_event_within_15min"] = _event_near(self.events, now)
        exp = opt.get("expiry")
        x["expiry_day"] = None if exp is None else dt.date.fromisoformat(str(exp)) == now.date()
        if exe:  # engine.strat.derived.DerivedInputs: the fields built from the desks' state (2026-12-07)
            x.update(exe)
        return x


def _event_near(events: Mapping[str, Any] | None, now: dt.datetime, pad_min: float = 15.0) -> bool | None:
    """True from 15 minutes before a scheduled release until 15 minutes after its window ends (opt.EVENT_CALENDAR).
    None when no calendar is configured."""
    if events is None:
        return None
    for ev in events.values():
        if not isinstance(ev, Mapping) or str(ev.get("date")) != now.date().isoformat():
            continue
        start = dt.datetime.combine(now.date(), dt.time.fromisoformat(str(ev["start"])), now.tzinfo)
        end = dt.datetime.combine(now.date(), dt.time.fromisoformat(str(ev.get("end") or ev["start"])), now.tzinfo)
        pad = dt.timedelta(minutes=pad_min)
        if start - pad <= now <= end + pad:
            return True
    return False


def _visible_depth(ob: Mapping[str, Any]) -> float | None:
    rows = ob.get("per_row")
    if not rows:
        return None
    return float(sum(r.get("resting_lots") or 0.0 for r in rows))


def _lvn_from(prof: Mapping[str, Any]) -> list[tuple[float, float]]:
    """LVN zones as (low, high) from the Indicators snapshot's ``lvn`` list."""
    return [(float(z["low"]), float(z["high"])) for z in prof.get("lvn") or []]
