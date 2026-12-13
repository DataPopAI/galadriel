"""The Options Desk: per chain refresh, everything §2–§7 computes, published as one snapshot (Options §10).

Two clocks (§4.4.10): ``on_chain`` (every ``CHAIN_REFRESH_SEC``) snapshots OI, IV and quotes and runs the
filters, writers, smile, levels and volatility; ``on_spot`` / ``on_fut`` (every tick) keep the basis and
the per-expiry reference current. ``decide`` runs the ten gates in order for one direction and returns a
proposal or a NO_TRADE report; triggers, the trend engine and Risk clearance are supplied by the caller
(Phases 9–10). The desk never sizes, never places an order and carries no mode (§0).
"""

from __future__ import annotations

import datetime as dt
import itertools
import logging
import math
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.opt.chain import IST, Chain, strike_step, t_years
from engine.opt.economics import CostSchedule
from engine.opt.filters import FilterResult, IvEwma, LiquidityParams, OiWindow, SpreadSampler, StaleQuotes, filter_chain
from engine.opt.gex import GexReading, gex_reading, strikes_from
from engine.opt.levels import ExternalLevel, LevelTracker, StrikeInfo, level_candidates, proximity, publish
from engine.opt.oi_analysis import OiAnalysis, params_from
from engine.opt.reference import BasisMonitor, fp_identity, underlying_ref
from engine.opt.smile import SmileTracker, fit_smile, rr_bf_25
from engine.opt.strike import StrikeParams
from engine.opt.vol import IvSpike, atm, max_pain, parity_atm, pcr, straddle_em
from engine.opt.writers import (
    Flow,
    WriterBook,
    classify,
    iv_sig,
    net_writer_bias,
    nwb_min_notional,
    writer_wall,
)
from shared.config.schema import Config

__all__ = ["OptionsDesk"]

log = logging.getLogger(__name__)


@dataclass
class OptionsDesk:
    cfg: Config
    session_date: dt.date
    lot_size: int
    fut_expiry: dt.date | None
    tick: float = 0.05
    rfr: float = 0.0
    oi_unit: str | None = None  # CONTRACTS | UNITS (§4.4.9); None → opt.OI_UNIT; still None → rupee/GEX figures null
    gamma_validated: bool = False
    externals: list[ExternalLevel] = field(default_factory=list)  # Indicators / Orderbook levels (§4.10)

    def __post_init__(self) -> None:
        o = self.cfg.opt
        if self.oi_unit is None:
            self.oi_unit = o.OI_UNIT
        # MIN_STRIKE_VOLUME / MIN_STRIKE_OI are in contracts (§3.2); the feed counts units unless verified
        # CONTRACTS, so an unverified unit takes the stricter (×LOT) reading — fail closed.
        per = 1.0 if self.oi_unit == "CONTRACTS" else float(self.lot_size)
        self.basis = BasisMonitor(float(o.BASIS_JUMP_PTS), float(o.BASIS_MAX_AGE_SEC), float(o.BASIS_EWMA_SEC))
        self.spreads = SpreadSampler(float(o.SPREAD_SAMPLE_SEC), int(o.SPREAD_MIN_SAMPLES))
        self.stale = StaleQuotes(int(o.STALE_QUOTE_TICKS), float(o.STALE_QUOTE_FP_MOVE))
        self.iv_ewma = IvEwma(float(o.IV_EWMA_SEC))
        self.oi = OiWindow(float(o.OI_WINDOW_MIN) * 60)
        self.oi_prev: dict[str, float] = {}
        self.oi_changed: dict[str, float] = {}  # symbol → when its OI last changed (strat OI_STALE_MIN)
        self.open_ltp: dict[str, float] = {}  # symbol → premium at the session's first chain (OI_SESSION_INFERRED)
        self.writers = WriterBook(float(o.WRITER_SEED_SHARE), float(o.OI_WINDOW_MIN) * 60)
        self.smile = SmileTracker(
            float(o.IV_WALL_HALFLIFE_MIN) * 60, float(o.IV_WALL_PERSIST_MIN) * 60, float(o.IV_WALL_PERSIST_FRAC)
        )
        self.levels = LevelTracker(
            float(o.LEVEL_TEST_PTS),
            float(o.BREAK_CONFIRM_PTS),
            float(o.BREAK_HOLD_SEC),
            float(o.BREAK_OI_UNWIND_PCT),
            float(o.BREAK_WINDOW_MIN) * 60,
            float(o.OI_SIGNIFICANCE),
            float(o.FLIP_MEMORY_MIN) * 60,
        )
        # IV_SPIKE_MIN is a SPEC_GAP: no spike window, so the spike test stays unknown (fails closed)
        self.spike = None if o.IV_SPIKE_MIN is None else IvSpike(float(o.IV_SPIKE_MIN) * 60)
        self.lp = LiquidityParams(
            float(o.SPREAD_HARD_MAX),
            float(o.MIN_STRIKE_VOLUME) * per,
            float(o.MIN_STRIKE_OI) * per,
            float(o.MIN_PREMIUM),
            float(o.ARB_TOLERANCE_PTS),
        )
        self.sp = StrikeParams(
            float(o.DELTA_MIN),
            float(o.DELTA_TARGET_LOW),
            float(o.DELTA_TARGET_HIGH),
            float(o.DELTA_MAX),
            float(o.MAX_THETA_PCT_PER_DAY),
            float(o.MAX_REQUIRED_MOVE_RATIO),
            float(o.MIN_STRIKE_SCORE),
            float(o.SPREAD_HARD_MAX),
            float(o.IV_RICH_REJECT_Z),
            dict(o.STRIKE_SCORE_WEIGHTS),
        )
        self.cost = CostSchedule(
            float(o.COST_BROKERAGE_PER_ORDER),
            float(o.COST_STT_SELL_FRAC),
            float(o.COST_EXCH_TXN_FRAC),
            float(o.COST_CLEARING_FRAC),
            float(o.COST_SEBI_FRAC),
            float(o.COST_IPFT_FRAC),
            float(o.COST_GST_FRAC),
            float(o.COST_STAMP_BUY_FRAC),
        )
        self.spot: float | None = None
        self.smile_unfit: bool | None = None  # §4.12, set on every chain
        self.fut: float | None = None
        self.identity = "PENDING"
        self.identity_expiry: dt.date | None = None
        self.chain: Chain | None = None
        self.filtered: FilterResult | None = None
        self.flows: dict[tuple[float, str], Flow] = {}
        self.prev: dict[str, tuple[float, float | None, float | None]] = {}  # symbol -> (ts, iv, mid) at window start
        self.iv_hist: dict[str, deque[tuple[float, float]]] = {}
        self.nwb_dens: list[float] = []
        self.pcr_open: tuple[float | None, float | None] | None = None
        self.iv_atm: float | None = None
        self.parity: Any = None
        self.gex: GexReading | None = None
        self.snapshot_last: dict[str, Any] = {}
        self.blocked_today = 0
        # additive OI / change-in-OI analysis (owner 2026-12-14 04:24; engine/opt/oi_analysis.py): its own state,
        # fed the same chains, published under the one new key ``oi_analysis``; advisory only
        self.oi_an = OiAnalysis(params_from(self.cfg, self.lot_size, self.oi_unit, self.tick))

    # -- ticks --------------------------------------------------------------------------------

    def on_spot(self, price: float, ts: float) -> None:
        self.spot = price
        self.basis.on_spot(ts)

    def on_fut(self, price: float, ts: float) -> None:
        self.fut = price
        self.basis.on_fut(ts)

    def on_quote(self, symbol: str, bid: float | None, ask: float | None, ts: float) -> None:
        self.spreads.add(symbol, bid, ask, ts)

    def ref_for(self, expiry: dt.date, now: dt.datetime) -> tuple[float | None, str]:
        o = self.cfg.opt
        fp = None if self.chain is None else self.chain.fp
        t_fut = None if self.fut_expiry is None else t_years(now, self.fut_expiry)
        return underlying_ref(
            self.identity,
            expiry,
            self.fut_expiry,
            self.spot,
            fp,
            self.fut,
            t_years(now, expiry),
            t_fut,
            float(o.SPOT_REF_DAYS),
        )

    # -- chain refresh ------------------------------------------------------------------------

    def on_chain(self, chain: Chain, now_ts: float, primary: bool = True) -> None:
        """``primary`` = the trade-expiry chain. A secondary (next-expiry) chain feeds only the OI analysis's
        cross-expiry history: before 2026-12-14 it ran the whole desk, so every Nth cycle the published snapshot
        (strategy inputs, IV gate, levels) showed the next expiry for ~3 s, and the shared ATM-IV EWMA, smile and
        level trackers (keyed by strike) and the expiry identity mixed the two expiries."""
        if not primary:
            try:
                self.oi_an.update(chain, self.ref_for(chain.expiry, dt.datetime.fromtimestamp(now_ts, tz=IST))[0]
                                  if chain.expiry is not None else None, self.fut, now_ts)  # fmt: skip
            except Exception:
                log.exception("OI analysis (secondary expiry) failed; the desk is unaffected")
            return
        o = self.cfg.opt
        now = dt.datetime.fromtimestamp(now_ts, tz=IST)
        self.chain = chain
        if chain.spot is not None:
            self.on_spot(chain.spot, now_ts)
        live = now.time() >= dt.time(9, 15)
        if self.identity in ("PENDING", "UNKNOWN") or chain.expiry != self.identity_expiry:
            self.identity = fp_identity(chain.fp, self.fut, chain.spot, float(o.FP_MATCH_PTS), live)
            self.identity_expiry = chain.expiry
        if chain.expiry is None:
            return
        ref, _branch = self.ref_for(chain.expiry, now)
        for x in chain.legs:
            self.spreads.add(x.symbol, x.bid, x.ask, now_ts)
            self.oi.add(x.symbol, x.oi, now_ts)
            if x.oi is not None:
                if x.symbol in self.oi_prev and self.oi_prev[x.symbol] != x.oi:
                    self.oi_changed[x.symbol] = now_ts
                self.oi_prev[x.symbol] = x.oi
            self.iv_ewma.update(x.symbol, x.iv, now_ts)
            self.writers.seed(x.symbol, x.prev_oi, x.ltp, now_ts)
        if self.pcr_open is None:
            self.pcr_open = pcr(chain.legs)
        t = t_years(now, chain.expiry)
        self.parity = parity_atm(chain.legs, self.rfr, t)
        raw = None if self.parity is None else self.parity.atm_iv
        self.iv_atm = self.iv_ewma.update("__ATM_PARITY__", raw, now_ts)  # §5.1: EWMA-smoothed
        if self.spike is not None:
            self.spike.add(now_ts, self.iv_atm)
        fit, smile_flags = fit_smile(
            chain.legs,
            None if self.parity is None else self.parity.forward,
            int(o.SMILE_MIN_STRIKES),
            float(o.SMILE_MAX_RMSE),
            float(o.PCP_IV_TOL),
        )
        self.smile_unfit = fit is None or "SMILE_UNFIT" in smile_flags
        outliers: set[str] = set()
        if fit is not None:
            self.smile.update(fit.z, now_ts)
            for x in chain.legs:
                z = fit.z.get(round(x.strike, 6))
                if z is not None and abs(z) > float(o.IV_OUTLIER_SIGMA) and not self.smile.persistent(x.strike, now_ts):
                    outliers.add(x.symbol)
        self.filtered = filter_chain(chain, ref, self.lp, self.spreads, self.stale, now_ts, outliers)
        # the aggressor arrow over the OI window (§4.11.1)
        atm_k, _ = atm(ref, chain.strikes())
        w = float(o.OI_WINDOW_MIN) * 60
        iv_now = {x.symbol: x.iv for x in chain.legs}
        for x in chain.legs:
            dq = self.iv_hist.setdefault(x.symbol, deque())
            if x.iv is not None:
                dq.append((now_ts, x.iv))
            while len(dq) > 1 and now_ts - dq[1][0] >= w:
                dq.popleft()
        atm_syms = [x.symbol for x in chain.legs if x.strike == atm_k]
        d_atm = statistics_mean([self._d_iv(s, now_ts) for s in atm_syms])
        rels: dict[str, float] = {}
        for x in chain.legs:
            d = self._d_iv(x.symbol, now_ts)
            if d is not None and d_atm is not None:
                rels[x.symbol] = (d - d_atm) * 100.0
        self.rels = rels  # per-leg IV change relative to ATM over the OI window (writer squeeze, §4.11)
        sig = iv_sig(list(rels.values()), float(o.IV_SIG_FLOOR))
        self.flows = {}
        for x in chain.legs:
            d_oi, base = self.oi.change(x.symbol, now_ts)
            f = classify(x.kind, d_oi, base, float(o.OI_SIGNIFICANCE), rels.get(x.symbol), sig, None, x.mid, self.tick)
            self.flows[(x.strike, x.kind)] = f
            if f.writer in ("WRITING", "COVERING"):
                self.writers.apply(x.symbol, f, x.mid, now_ts)
        lot_mult = None if self.oi_unit is None else (float(self.lot_size) if self.oi_unit == "CONTRACTS" else 1.0)
        rows = [(x.strike, x.kind, x.oi, iv_now.get(x.symbol)) for x in chain.legs]
        writer_map = {(k, kind): f.writer for (k, kind), f in self.flows.items()}
        day_map: dict[tuple[float, str], tuple[float | None, str | None]] = {}
        for x in chain.legs:  # today's positioning: OI added since the previous session × premium move since the open
            if x.ltp is not None and x.ltp > 0:
                self.open_ltp.setdefault(x.symbol, float(x.ltp))
            d_day = x.oich if x.oich is not None else (None if x.oi is None or x.prev_oi is None else x.oi - x.prev_oi)
            p0 = self.open_ltp.get(x.symbol)
            cls = None
            if d_day is not None and d_day > 0 and p0 is not None and x.ltp is not None and x.ltp != p0:
                cls = "WRITING" if x.ltp < p0 else "BUYING_OPEN"
            day_map[(x.strike, x.kind)] = (d_day, cls)
        step = strike_step(chain.strikes()) or 50.0
        price = ref
        self.gex = gex_reading(
            strikes_from(rows, writer_map, day_map),
            price,
            t,
            lot_mult,
            step,
            float(o.GAMMA_FLIP_SCAN_PTS),
            str(o.GEX_SIGN_CONVENTION),
            self.gamma_validated,
            0.0,
            float(o.GEX_OI_MAX_AGE_SEC),
        )
        self._publish(chain, ref, atm_k, step, fit, now, now_ts)
        try:  # additive: a failure here never touches the existing snapshot or the desk's state
            stored = self.oi_an.update(chain, ref, self.fut, now_ts)
            self.snapshot_last["oi_analysis"] = self.oi_an.report_cached(chain.expiry, now_ts, stored)
        except Exception:
            log.exception("OI analysis failed; the existing options snapshot is unaffected")
            self.snapshot_last["oi_analysis"] = {"status": "ERROR", "advisory": True}

    def _writer_walls(
        self, legs: Any, prox: Mapping[float, float], ref: float | None, basis: float | None, now_ts: float
    ) -> dict[str, Any] | None:
        """§4.11.4 writer walls: per side the strike with the largest writer inventory × proximity beyond spot,
        with its stress, cover rate and relative IV change — opt_writer_squeeze's inputs. ``strike`` is in
        futures terms (+ basis) so it compares with the futures price; ``strike_spot`` is the listed strike."""
        if ref is None or basis is None:
            return None
        out: dict[str, Any] = {}
        spot = self.spot if self.spot is not None else ref
        for kind, above in (("CE", True), ("PE", False)):
            q = {x.strike: float(self.writers.q(x.symbol) or 0.0) for x in legs if x.kind == kind}
            k = writer_wall(q, prox, spot, above)
            if k is None:
                continue
            leg = next((x for x in legs if x.strike == k and x.kind == kind), None)
            if leg is None:
                continue
            out[kind] = {"strike": k + basis, "strike_spot": k, "stress": self.writers.stress(leg.symbol, leg.mid),
                         "cover_rate": self.writers.cover_rate(leg.symbol, now_ts),
                         "iv_rel_change": getattr(self, "rels", {}).get(leg.symbol)}  # fmt: skip
        return out

    def _d_iv(self, symbol: str, now_ts: float) -> float | None:
        dq = self.iv_hist.get(symbol)
        if not dq or now_ts - dq[0][0] < float(self.cfg.opt.OI_WINDOW_MIN) * 60 * 0.9:
            return None
        return dq[-1][1] - dq[0][1]

    def _publish(  # noqa: PLR0917
        self, chain: Chain, ref: float | None, atm_k: float | None, step: float, fit: Any, now: dt.datetime,
        now_ts: float,
    ) -> None:  # fmt: skip
        o = self.cfg.opt
        legs = chain.legs
        decay = float(o.PROXIMITY_DECAY_PTS)
        prox = {} if ref is None else {k: proximity(k, ref, decay) for k in chain.strikes()}
        calls: list[StrikeInfo] = []
        puts: list[StrikeInfo] = []
        for x in legs:
            if x.oi is None:
                continue
            f = self.flows.get((x.strike, x.kind))
            d_oi, _ = self.oi.change(x.symbol, now_ts)
            st = self.writers.state(x.symbol, x.mid, now_ts, float(o.STRESS_HIGH), float(o.COVER_MIN))
            info = StrikeInfo(
                x.strike, x.kind, x.oi, d_oi, x.volume or 0.0, "NEUTRAL" if f is None else f.buildup, st, None
            )
            (calls if x.kind == "CE" else puts).append(info)
        zones_pub: list[Any] = []
        if ref is not None:
            cands = level_candidates(
                calls,
                puts,
                ref,
                int(o.LEVEL_TOP_N),
                float(o.OI_CONCENTRATION_MIN),
                float(o.CHURN_RATIO),
                float(o.OI_SIGNIFICANCE),
                dict(o.STALE_OI_PCTILES),
            )
            for c in cands:
                self.levels.update(c.strike, c.role, ref, c.info.oi, now_ts)
            ext = list(self.externals)
            if self.gex is not None:
                if self.gex.call_wall is not None:
                    ext.append(ExternalLevel(self.gex.call_wall, "GEX_WALL", f"GEX_CALL_WALL_{self.gex.call_wall:g}"))
                if self.gex.put_wall is not None:
                    ext.append(ExternalLevel(self.gex.put_wall, "GEX_WALL", f"GEX_PUT_WALL_{self.gex.put_wall:g}"))
            zones_pub, _all = publish(
                cands,
                ext,
                ref,
                dict(o.LEVEL_STRENGTH_WEIGHTS),
                self.gamma_validated,
                decay,
                int(o.CONFLUENCE_CAP),
                float(o.LEVEL_MERGE_PTS),
                float(o.LEVEL_MIN_STRENGTH),
                float(o.LEVEL_MAJOR_STRENGTH),
                int(o.MAX_PUBLISHED_LEVELS),
                self.levels.states(),
                self.levels.flipped(now_ts),
            )
        flows = [(k, kind, f, next((x.mid for x in legs if x.strike == k and x.kind == kind), None))
                 for (k, kind), f in self.flows.items()]  # fmt: skip
        _, den = net_writer_bias(flows, ref or 0.0, step, None if ref is None else 10 * step, prox, 0.0)
        if den > 0:
            self.nwb_dens.append(den)
        floor = o.NWB_MIN_NOTIONAL if o.NWB_MIN_NOTIONAL is not None else nwb_min_notional(self.nwb_dens, 20)
        nwb, _ = net_writer_bias(flows, ref or 0.0, step, None if ref is None else 10 * step, prox, floor)
        mp = max_pain(legs, float(o.MAX_PAIN_FLAT_FRAC))
        pcr_oi, pcr_vol = pcr(legs)
        rr, bf = rr_bf_25(legs, self.iv_atm)
        oi_share: dict[float, float] = {}
        tot = {k: sum(x.oi or 0 for x in legs if x.kind == k) for k in ("CE", "PE")}
        for x in legs:
            if x.oi and tot[x.kind]:
                oi_share[x.strike] = max(oi_share.get(x.strike, 0.0), x.oi / tot[x.kind])
        oimax = max((x.oi or 0 for x in legs), default=0) or 1
        walls = self.smile.walls(
            fit,
            oi_share,
            {x.strike: (x.oi or 0) / oimax for x in legs},
            prox,
            float(o.IV_WALL_Z),
            float(o.OI_CONCENTRATION_MIN),
            now_ts,
        )
        basis = None if self.fut is None or self.spot is None else self.fut - self.spot
        scheduled = [d for d in (self.fut_expiry,) if d is not None]
        basis, bflags = self.basis.update(basis, now_ts, self.session_date, scheduled)
        g = self.gex
        # Registry opt_oi_wall_break: every tracked (strike, role) with its lifecycle state and its OI
        # concentration = strike OI / mean OI across the published side's strikes (Options §4.2).
        side_oi = {"RESISTANCE": {x.strike: x.oi for x in calls}, "SUPPORT": {x.strike: x.oi for x in puts}}
        oi_walls = []
        for (k, role), state in sorted(self.levels.states().items()):
            book = side_oi.get(role, {})
            mean = sum(book.values()) / len(book) if book else 0.0
            oi_k = book.get(k)
            oi_walls.append(
                {
                    "strike": k,
                    "role": role,
                    "state": state,
                    "concentration": None if oi_k is None or mean <= 0 else oi_k / mean,
                }
            )
        basis_now = None if self.fut is None or self.spot is None else self.fut - self.spot
        self.snapshot_last = {
            "writer_walls": self._writer_walls(legs, prox, ref, basis_now, now_ts),
            "expected_move_hold": _em_hold(ref, self.iv_atm, EM_HOLD_MIN),
            "desk": "OPTIONS",
            "ts": now.isoformat(timespec="milliseconds"),
            "expiry": None if chain.expiry is None else chain.expiry.isoformat(),
            "fp_identity": self.identity,
            "underlying_ref": ref,
            "basis": basis,
            "parity_forward": None if self.parity is None else self.parity.forward,
            "atm_strike": atm_k,
            "oi_age_min": self._oi_age_min(chain, atm_k, step, now_ts),
            "smile_unfit": self.smile_unfit,
            "iv_atm": self.iv_atm,
            "filter": None
            if self.filtered is None
            else {
                "strikes_requested": self.filtered.requested,
                "after_liquidity": self.filtered.after_liquidity,
                "after_sanity": self.filtered.after_sanity,
                "removed": self.filtered.removed,
            },
            "levels": {
                "published": [z.as_dict() for z in zones_pub],
                "gamma": None
                if g is None
                else {
                    "net_gex": dict(g.net),
                    "flip_level": dict(g.flip),
                    "call_wall": g.call_wall,
                    "put_wall": g.put_wall,
                    "convention": g.convention,
                    "validated": g.validated,
                    "flags": list(g.flags),
                },
                "iv_walls": [
                    {"strike": w.strike, "kind": w.kind, "z_bar": w.z_bar, "strength": w.strength} for w in walls
                ],
                "max_pain": None if mp is None else {"price": mp.price, "flat": mp.flat, "label": mp.label},
                "pcr_oi": pcr_oi,
                "pcr_vol": pcr_vol,
                "pcr_change": None
                if self.pcr_open is None or pcr_oi is None or self.pcr_open[0] is None
                else pcr_oi - self.pcr_open[0],
            },
            "writers": {"nwb": nwb, "rr25": rr, "bf25": bf},
            "oi_walls": oi_walls,
            "straddle_em": straddle_em(legs, atm_k),
            "quality_flags": sorted({*chain.flags, *bflags}),
        }

    def seed_oi_history(self, symbol: str, points: list[tuple[float, float]]) -> None:
        """1-minute OI from the history API for minutes before the first chain poll (late start), so the
        ΔOI window and OI age have no blank from the open."""
        self.oi.seed(symbol, points)
        if points and symbol not in self.oi_changed:
            ordered = sorted(points)
            for (_t0, a), (t1, b) in itertools.pairwise(ordered):
                if a != b:
                    self.oi_changed[symbol] = t1

    def _oi_age_min(self, chain: Chain, atm_k: float | None, step: float, now_ts: float) -> float | None:
        """Minutes since the OI of any leg within two strikes of ATM last changed (the exchange updates OI
        in batches; null until a change has been seen this session — strat OI_STALE_MIN fails closed)."""
        if atm_k is None:
            return None
        near = [self.oi_changed[x.symbol] for x in chain.legs
                if abs(x.strike - atm_k) <= 2 * step + 1e-9 and x.symbol in self.oi_changed]  # fmt: skip
        return None if not near else round((now_ts - max(near)) / 60.0, 2)

    def snapshot(self) -> dict[str, Any]:
        return self.snapshot_last


def statistics_mean(xs: Sequence[float | None]) -> float | None:
    vals = [x for x in xs if x is not None and math.isfinite(x)]
    return sum(vals) / len(vals) if vals else None


EM_HOLD_MIN = 30.0  # holding period for the expected move (registry time stops 20-40 min)


def _em_hold(ref: float | None, iv: float | None, minutes: float) -> float | None:
    """§4.11.8 expected move over the holding period: ref × IV × √(minutes / (375 × 252)); IV in % or decimal."""
    if ref is None or iv is None or iv <= 0:
        return None
    sigma = iv / 100.0 if iv > 1.0 else iv
    return ref * sigma * math.sqrt(minutes / (375.0 * 252.0))
