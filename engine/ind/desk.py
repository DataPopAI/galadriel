"""The Indicators Desk: live VWAP, profile and auction state from the Orderbook Desk's prints (Indicators §3, §9).

Inputs are the Orderbook Desk's **classified prints** and **completed 1-minute bars** (§2), the feed's
``atp`` and cumulative volume for reconciliation (§4.6), and a ``PriorContext`` loaded at START from
the archive. The profile is keyed by the same integer bucket the footprint uses
(``price_ticks // (PROFILE_TICK / tick)``), so it equals the footprint summed over bars by
construction (§5.1); unclassified prints are kept in their bucket (§5.8).

Publication is continuous and degraded rather than silent (§0 rule 4): every unknown is null with a
flag. Decision consumers take the levels and compute position against live price themselves; every
``*_at_snapshot`` field is display only (§9 naming rule).
"""

from __future__ import annotations

import datetime as dt
import math
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.exe.swing import ZigZag
from engine.ind.auction import (
    AuctionState,
    OpenBar,
    OpeningType,
    auction_state,
    early_auction_state,
    efficiency_ratio,
    er_percentile,
    opening_type,
)
from engine.ind.extras import ib_range, jump_stat, lm_window, r1_return
from engine.ind.naked import NakedPocs
from engine.ind.profile import Profile, hvn_lvn_zones, maturity, poc, profile_vs_prior, shape, value_area
from engine.ind.vwap import (
    Anchor,
    MinuteVwap,
    RollingVwap,
    VwapAcc,
    WindowVwap,
    band_state,
    candle_price,
    position,
    reconcile_atp,
    vwap_crosses,
    vwap_slope,
)
from engine.ob.desk import ProfileInput  # one-way: ob imports nothing from ind
from shared.config.schema import Config

__all__ = ["IndicatorsDesk", "PriorContext"]

NS = 1_000_000_000
NS_MIN = 60 * NS
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
IB_WINDOW_MIN = 60  # registry vp_ib_extension IB_WINDOW_MIN: 09:15-10:15 ("must_be_built" ib_high, ib_low)
R1_TIME = dt.time(9, 45)  # registry must_be_built r1_return: previous close through 09:45


@dataclass
class PriorContext:
    """Everything the desk needs from history, loaded once at START (Execution §6.2B.1.1 steps 6–10)."""

    session_date: dt.date | None = None
    poc: float | None = None
    vah: float | None = None
    val: float | None = None
    vwap: float | None = None
    vwap_tier: str | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    atr_1min: float | None = None  # prior session's 1-min ATR, from the Options Desk (opening type)
    trailing_full_vols: list[float] = field(default_factory=list)  # maturity denominator
    er_tod: Mapping[int, Sequence[float]] = field(default_factory=dict)  # minute index -> ER samples
    trailing_r1: list[float] = field(default_factory=list)
    weekly: VwapAcc | None = None  # this week's prior sessions, merged
    naked: list[tuple[dt.date, float]] = field(default_factory=list)
    session_dates: list[dt.date] = field(default_factory=list)  # exchange calendar, for lookbacks
    returns_1m: list[float] = field(default_factory=list)  # trailing 1-min log returns, within sessions


@dataclass
class IndicatorsDesk:
    cfg: Config
    ticker: str
    tick: float  # instrument tick
    session_date: dt.date
    session_open: dt.time
    session_close: dt.time
    prior: PriorContext | None = None

    def __post_init__(self) -> None:
        ind = self.cfg.ind
        self.ptick = float(ind.PROFILE_TICK)
        self.bucket_ticks = round(self.ptick / self.tick)
        if abs(self.bucket_ticks * self.tick - self.ptick) > 1e-9:
            raise RuntimeError(f"PROFILE_TICK {self.ptick} is not a multiple of the tick {self.tick}: halt")
        self.session = VwapAcc()  # today's own session VWAP: exchange-ATP reconciliation, archive, weekly
        self.minutes = MinuteVwap()
        self.rolling = RollingVwap(int(ind.ROLLING_VWAP_MIN))
        # the fund's VWAP (published as vwap.session): continuous from the previous session (owner 2026-12-21)
        self.cont_size = max(1, round((_secs(self.session_close) - _secs(self.session_open)) / 60))
        self.cont = WindowVwap(self.cont_size)
        self.cont_seed: list[tuple[int, VwapAcc]] = []  # the previous session's minutes (CANDLE tier)
        self.profile = Profile(self.ptick)
        self.prof_min: deque[tuple[int, dict[int, list[float]]]] = deque()
        self.naked = NakedPocs(int(ind.NAKED_POC_LOOKBACK), int(ind.MAX_NAKED_POCS))
        p = self.prior
        if p is not None:
            for d, px in p.naked:
                self.naked.add(d, px)
            self.naked.start_session(self.session_date, p.session_dates)
        self.zz = ZigZag(1.0)  # swings beyond SWING_PTS: threshold = 1 × SWING_PTS
        self.bars: list[OpenBar] = []
        self.closes: list[float] = []
        self.vwap_at_close: list[float] = []
        self.close_minus_vwap: list[float] = []
        self.returns = list(p.returns_1m) if p is not None else []
        self.first_px: float | None = None
        self.last_px: float | None = None
        self.last_print_ns = 0
        self.high: tuple[float, int] | None = None  # price, minute ts
        self.low: tuple[float, int] | None = None
        self.touched_2 = self.touched_3 = False
        self.atp: float | None = None
        self.feed_vol: float | None = None
        self.feed_ts = 0
        self.reconcile_log: list[tuple[int, float | None, str | None]] = []
        self.atr_1min: float | None = (
            None  # today's 1-minute ATR(opt.ATR_PERIOD), set from the Orderbook Desk on each bar
        )
        self.opening: OpeningType | None = None
        self.state: AuctionState | None = None
        self.er: float | None = None
        self.er_p: float | None = None
        self.consumed: list[tuple[float, str]] = []
        self.late_start = False  # a START after the open: VWAP rebuilt from candles (MIXED), no profile today
        self._net: float | None = None
        o = dt.datetime.combine(self.session_date, self.session_open, IST)
        self.open_ns = int(o.timestamp()) * NS

    # -- inputs -----------------------------------------------------------------------------------

    def on_print(self, price_ticks: int, qty: int, side: str | None, ts_ns: int) -> None:
        """One classified print from the Orderbook Desk (``side`` None = UNCLASSIFIED, ``"AUCTION"`` = the
        pre-open auction block: in the profile's no-side bucket volume, never counted as unclassified)."""
        if qty <= 0:
            return
        px = price_ticks * self.tick
        minute = ts_ns - ts_ns % NS_MIN
        self.session.add(px, qty, ts_ns)
        self.minutes.add(minute, px, qty, ts_ns)
        self.cont.push(minute, self.minutes.groups[minute])
        k = price_ticks // self.bucket_ticks
        self.profile.add_bucket(
            k, qty if side == "BUY" else 0, qty if side == "SELL" else 0, qty if side not in ("BUY", "SELL") else 0
        )
        if side == "AUCTION":
            self.profile.auction_vol += qty
        if not self.prof_min or self.prof_min[-1][0] != minute:
            self.prof_min.append((minute, {}))
        cell = self.prof_min[-1][1].setdefault(k, [0.0, 0.0, 0.0])
        cell[0 if side == "BUY" else 1 if side == "SELL" else 2] += qty
        if self.first_px is None:
            self.first_px = px
        self.last_px, self.last_print_ns = px, ts_ns
        if self.high is None or px > self.high[0]:
            self.high = (px, minute)
        if self.low is None or px < self.low[0]:
            self.low = (px, minute)
        for x in self.naked.on_price(px, self.session_date):
            self.consumed.append((x.price, x.origin_date.isoformat()))
        z = self.cont.acc().z(px)
        if z is not None:
            self.touched_2 |= abs(z) >= 2
            self.touched_3 |= abs(z) >= 3

    def on_feed(self, atp: float | None, vol_traded_today: float | None, ts_ns: int) -> None:
        """The feed's ``atp`` and cumulative volume, for §4.6 reconciliation only."""
        if atp:
            self.atp = float(atp)
        if vol_traded_today:
            self.feed_vol = float(vol_traded_today)
        self.feed_ts = ts_ns

    def on_bar_close(self, bar_ts: int, o: float, h: float, low: float, c: float) -> None:
        """A completed 1-minute futures bar (prices in points)."""
        ind, exe = self.cfg.ind, self.cfg.exe
        idx = (bar_ts - self.open_ns) // NS_MIN
        self.bars.append(OpenBar(int(idx), h, low, c))
        if self.closes:
            self.returns.append(math.log(c / self.closes[-1]))
        self.closes.append(c)
        v = self.cont.acc().value()
        if v is not None:
            self.vwap_at_close.append(v)
            self.close_minus_vwap.append(c - v)
        g = self.minutes.groups.get(bar_ts)
        if g is not None:
            self.rolling.add_minute(bar_ts, g)
        self.zz.update(bar_ts, h, low, float(ind.SWING_PTS))
        n = int(exe.ER_WINDOW)
        self.er, net = efficiency_ratio(
            self.closes, n, self.atr_1min, float(ind.ER_PATH_ATR_MULT), float(ind.ER_NET_ATR_MULT)
        )
        tod = (self.prior.er_tod if self.prior else {}).get(int(idx), ())
        # min valid samples of the trailing CALIB_SESSIONS window: NORM_CALIB_SESSIONS (guarded ERs can be null)
        self.er_p = er_percentile(self.er, tod, int(exe.NORM_CALIB_SESSIONS))
        if self.opening is None:
            p = self.prior
            levels = [x for x in ((p.poc, p.vah, p.val, p.vwap, p.high, p.low, p.close) if p else ()) if x is not None]
            self.opening = opening_type(
                self.bars,
                self.first_px,
                None if p is None else p.atr_1min,
                int(ind.OPEN_WINDOW_MIN),
                float(ind.OPEN_DRIVE_ATR),
                float(ind.OPEN_PROBE_ATR),
                float(ind.OPEN_RETURN_TOL_ATR),
                int(ind.OPEN_SETTLE_MIN),
                int(ind.OPEN_AUCTION_CROSSES),
                levels,
                float(exe.CONTEXT_LEVEL_TOL_PTS),
                c,
                None if p is None else p.val,
                None if p is None else p.vah,
            )
        self._net = net

    def seed_from_candles(self, bars: Sequence[tuple[int, float, float, float, float, float]]) -> None:
        """Late START or restart without a usable snapshot (§7.1, Execution §6.2B.1.3): today's 1-minute
        candles up to the last completed bar rebuild the VWAP as CANDLE tier (MIXED once prints flow) and
        the bar series ER, swings and the opening type read. The profile is **not** rebuilt from candles —
        an approximation would be read as exact (§5.1) — so today's POC/VAH/VAL stay null with
        ``PROFILE_QUALITY_LOW`` for the rest of the session."""
        method = str(self.cfg.ind.CANDLE_VWAP_PRICE)
        for ts, o, h, lo, c, v in bars:
            px = candle_price(method, o, h, lo, c)
            self.session.add(px, v, ts + NS_MIN - 1, candle=True)
            self.minutes.add(ts, px, v, ts + NS_MIN - 1, candle=True)
            if ts in self.minutes.groups:
                self.cont.push(ts, self.minutes.groups[ts])
            if self.first_px is None:
                self.first_px = o
            if self.high is None or h > self.high[0]:
                self.high = (h, ts)
            if self.low is None or lo < self.low[0]:
                self.low = (lo, ts)
            self.last_px = c
            self.on_bar_close(ts, o, h, lo, c)
        self.late_start = bool(bars)

    def seed_previous(self, bars: Sequence[tuple[int, float, float, float, float, float]]) -> None:
        """The previous sessions' 1-minute candles (minute ts ns, o, h, l, c, volume; oldest first): their last
        ``cont_size`` minutes open the continuous VWAP window (CANDLE tier), so the fund's VWAP carries on from
        yesterday's close instead of restarting at 09:15 (owner 2026-12-21 03:52). Call before any print."""
        method = str(self.cfg.ind.CANDLE_VWAP_PRICE)
        seed: list[tuple[int, VwapAcc]] = []
        for ts, o, h, lo, c, v in bars:
            if v and v > 0:
                g = VwapAcc()
                g.add(candle_price(method, o, h, lo, c), float(v), int(ts) + NS_MIN - 1, candle=True)
                seed.append((int(ts), g))
        self.cont_seed = seed[-self.cont_size :]
        self._rebuild_cont()

    def _rebuild_cont(self) -> None:
        self.cont = WindowVwap(self.cont_size)
        for ts, g in self.cont_seed:
            self.cont.push(ts, g)
        for ts in sorted(self.minutes.groups):
            self.cont.push(ts, self.minutes.groups[ts])

    # -- restart recovery (§3 step 6, test 26) -------------------------------------------------------

    def to_state(self) -> dict[str, Any]:
        """Every accumulator, JSON-serialisable, for ``live_state`` every ``STATE_SNAPSHOT_SEC``."""
        return {
            "session": _acc(self.session),
            "cont_seed": [[ts, _acc(g)] for ts, g in self.cont_seed],
            "minutes": {str(k): _acc(g) for k, g in self.minutes.groups.items()},
            "profile": [_kv(self.profile.buy), _kv(self.profile.sell), _kv(self.profile.uncl)],
            "profile_auction_vol": self.profile.auction_vol,
            "prof_min": [[m, {str(k): v for k, v in cells.items()}] for m, cells in self.prof_min],
            "bars": [[b.ts_min, b.high, b.low, b.close] for b in self.bars],
            "closes": self.closes,
            "vwap_at_close": self.vwap_at_close,
            "close_minus_vwap": self.close_minus_vwap,
            "returns": self.returns,
            "first_px": self.first_px, "last_px": self.last_px, "last_print_ns": self.last_print_ns,
            "high": self.high, "low": self.low, "touched": [self.touched_2, self.touched_3],
            "atp": self.atp, "feed_vol": self.feed_vol, "feed_ts": self.feed_ts,
            "opening": None if self.opening is None else [self.opening.kind, self.opening.direction],
            "zz": {"swings": [[x.kind, x.price, x.bar_ts, x.confirmed_ts] for x in self.zz.swings],
                   "dir": self.zz._dir, "ext": self.zz._ext, "ext_ts": self.zz._ext_ts,
                   "hi": self.zz._hi, "lo": self.zz._lo},
            "naked": [[x.origin_date.isoformat(), x.price, x.status,
                       None if x.consumed_date is None else x.consumed_date.isoformat()] for x in self.naked.items],
            "naked_range": [self.naked._lo, self.naked._hi],
            "consumed": self.consumed, "er": self.er, "er_p": self.er_p, "net": self._net,
            "late_start": self.late_start,
        }  # fmt: skip

    def restore(self, st: Mapping[str, Any]) -> None:
        """Resume from a ``to_state`` snapshot (after ``__post_init__`` with the same prior context)."""
        from engine.exe.swing import Swing  # noqa: PLC0415
        from engine.ind.naked import NakedPoc  # noqa: PLC0415

        self.session = _unacc(st["session"])
        self.minutes = MinuteVwap({int(k): _unacc(v) for k, v in st["minutes"].items()})
        if st.get("cont_seed") is not None:
            self.cont_seed = [(int(ts), _unacc(g)) for ts, g in st["cont_seed"]]
        self._rebuild_cont()
        b, se, u = st["profile"]
        self.profile = Profile(
            self.ptick, "FOOTPRINT", _unkv(b), _unkv(se), _unkv(u), float(st.get("profile_auction_vol", 0.0))
        )
        self.prof_min = deque((int(m), {int(k): list(v) for k, v in cells.items()}) for m, cells in st["prof_min"])
        self.bars = [OpenBar(int(t), h, lo, c) for t, h, lo, c in st["bars"]]
        # the rolling window holds completed minutes only; the open minute joins at snapshot time
        self.rolling = RollingVwap(int(self.cfg.ind.ROLLING_VWAP_MIN))
        for bt in (self.open_ns + x.ts_min * NS_MIN for x in self.bars):
            if bt in self.minutes.groups:
                self.rolling.add_minute(bt, self.minutes.groups[bt])
        self.closes, self.vwap_at_close = list(st["closes"]), list(st["vwap_at_close"])
        self.close_minus_vwap, self.returns = list(st["close_minus_vwap"]), list(st["returns"])
        self.first_px, self.last_px, self.last_print_ns = st["first_px"], st["last_px"], st["last_print_ns"]
        self.high = None if st["high"] is None else (st["high"][0], int(st["high"][1]))
        self.low = None if st["low"] is None else (st["low"][0], int(st["low"][1]))
        self.touched_2, self.touched_3 = st["touched"]
        self.atp, self.feed_vol, self.feed_ts = st["atp"], st["feed_vol"], st["feed_ts"]
        self.opening = None if st["opening"] is None else OpeningType(st["opening"][0], st["opening"][1])
        z = st["zz"]
        self.zz.swings = [Swing(k, p, int(t), int(c)) for k, p, t, c in z["swings"]]
        self.zz._dir, self.zz._ext, self.zz._ext_ts = z["dir"], z["ext"], z["ext_ts"]
        self.zz._hi = None if z["hi"] is None else (z["hi"][0], int(z["hi"][1]))
        self.zz._lo = None if z["lo"] is None else (z["lo"][0], int(z["lo"][1]))
        self.naked.items = [
            NakedPoc(dt.date.fromisoformat(d), p, s, None if c is None else dt.date.fromisoformat(c))
            for d, p, s, c in st["naked"]
        ]
        self.naked._lo, self.naked._hi = st["naked_range"]
        self.consumed = [tuple(x) for x in st["consumed"]]
        self.er, self.er_p, self._net, self.late_start = st["er"], st["er_p"], st["net"], st["late_start"]

    # -- derived ----------------------------------------------------------------------------------

    def volume_coverage(self) -> float | None:
        """Profile volume ÷ the feed's cumulative traded volume (``vol_traded_today``); None before the feed
        has reported any. A START after the open, or volume lost before the first in-session quote, shows
        here as coverage below 1."""
        if not self.feed_vol:
            return None
        return min(1.0, self.profile.total() / self.feed_vol)

    def _maturity(self) -> float | None:
        return maturity(self.profile.total(), self.prior.trailing_full_vols if self.prior else [])

    def profile_levels(self, price: float | None) -> dict[str, Any]:
        ind = self.cfg.ind
        flags: list[str] = []
        pc = poc(self.profile, price, float(ind.POC_MIN_STRENGTH))
        va = (
            None
            if pc is None
            else value_area(self.profile, pc.key, float(ind.VA_PCT), int(ind.VA_STEP_BUCKETS), str(ind.VA_TIE_PREFER))
        )
        hvn, lvn = hvn_lvn_zones(self.profile, float(ind.HVN_MULT), float(ind.LVN_MULT))
        mat = self._maturity()
        sh = shape(
            self.profile,
            None if pc is None else pc.volume,
            hvn,
            lvn,
            mat,
            float(ind.PROFILE_MIN_MATURITY),
            float(ind.SHAPE_TREND_POC_MAX),
            float(ind.SHAPE_SKEW_MIN),
        )
        # §5.8 (amended 2026-12-02): POC/VAH/VAL need volume at each price, not aggressor sides, so they
        # are gated on how much of the exchange's traded volume the profile holds. Unclassified share stays
        # published and still gates delta, CVD and footprint signals (Orderbook §5.2, §6.5.6).
        cov = self.volume_coverage()
        quality_low = self.late_start or cov is None or cov < float(ind.PROFILE_MIN_VOL_COVERAGE)
        if quality_low:
            flags.append("PROFILE_QUALITY_LOW")
        if mat is None or mat < float(ind.PROFILE_MIN_MATURITY):
            flags.append("PROFILE_DEVELOPING")
        if pc is not None and pc.weak:
            flags.append("POC_WEAK")
        if pc is not None and pc.tie:
            flags.append("POC_TIE")
        null = quality_low or pc is None
        return {
            "poc": None if null or pc is None else pc.price,
            "poc_strength": None if pc is None else pc.strength,
            "vah": None if null or va is None else va.vah,
            "val": None if null or va is None else va.val,
            "maturity": mat,
            "shape": sh.shape,
            "shape_provisional": True,
            "shape_inputs": {
                "poc_share": sh.poc_share,
                "skew": sh.skew,
                "n_hvn": sh.n_hvn,
                "lvn_between": sh.lvn_between,
            },
            "lvn_decision_price": sh.lvn_decision_price,
            "hvn": [{"low": z.low, "high": z.high, "volume": z.volume} for z in hvn],
            "lvn": [{"low": z.low, "high": z.high, "volume": z.volume} for z in lvn],
            "unclassified_pct": self.profile.unclassified_pct(),
            "volume_coverage": cov,
            "flags": flags,
            "_poc_vol": None if pc is None else pc.volume,
        }

    def _rolling_profile(self, now_minute: int) -> Profile:
        cut = now_minute - (int(self.cfg.ind.PROFILE_WINDOW_MIN) - 1) * NS_MIN
        while self.prof_min and self.prof_min[0][0] < cut:
            self.prof_min.popleft()
        p = Profile(self.ptick)
        for _, cells in self.prof_min:
            for k, (b, s, u) in cells.items():
                p.add_bucket(k, b, s, u)
        return p

    def anchors(self) -> list[Anchor]:
        ind, p = self.cfg.ind, self.prior
        out: list[Anchor] = []
        if self.high is not None:
            out.append(Anchor("SESSION_HIGH", self.high[1], self.high[0]))
        if self.low is not None:
            out.append(Anchor("SESSION_LOW", self.low[1], self.low[0]))
        for kind in ("HIGH", "LOW"):
            s = self.zz.last(kind)
            if s is not None:
                out.append(Anchor(f"SWING_{kind}", s.bar_ts, s.price))
        if (
            p is not None
            and p.close is not None
            and self.first_px is not None
            and abs(self.first_px - p.close) >= float(ind.GAP_PTS)
        ):
            out.append(Anchor("GAP_OPEN", self.open_ns, self.first_px))
        return out[: int(ind.MAX_ANCHORS)]

    def auction(self, price: float | None, lv: Mapping[str, Any]) -> AuctionState:
        ind, p = self.cfg.ind, self.prior
        mat = lv["maturity"]
        if mat is not None and mat >= float(ind.PROFILE_MIN_MATURITY):
            return auction_state(
                self.er,
                self.er_p,
                self._net,
                lv["shape"],
                price,
                lv["val"],
                lv["vah"],
                mat,
                float(ind.PROFILE_MIN_MATURITY),
                float(ind.ER_IMBALANCE_PCTILE),
                float(ind.ER_BALANCE_PCTILE),
                lv["poc"],
                None if p is None else p.poc,
                lv["lvn_decision_price"],
            )
        return early_auction_state(
            self.opening,
            self.er,
            self.er_p,
            price,
            None if p is None else p.val,
            None if p is None else p.vah,
            float(ind.ER_IMBALANCE_PCTILE),
            float(ind.EARLY_PCTILE_BUMP),
            lv["shape"],
            mat,
        )

    # -- consumers ---------------------------------------------------------------------------------

    def attach(self, ob: Any) -> None:
        """Subscribe to an Orderbook Desk's classified prints and completed bars (§2). Bound methods, not
        closures, so the desks can be checkpointed (live-view restart resumes, owner 2026-12-04)."""
        self._ob = ob
        ob.print_sinks.append(self._on_ob_print)
        ob.bar_sinks.append(self._on_ob_bar)

    def _on_ob_print(self, pr: Any, ts: Any) -> None:
        self.on_print(
            pr.price_ticks,
            pr.qty,
            "AUCTION" if getattr(pr, "auction", False) else None if pr.side is None else pr.side.value,
            ts,
        )

    def _on_ob_bar(self, b: Any) -> None:
        # today's 1-minute ATR(opt.ATR_PERIOD), maintained by the Orderbook Desk before its bar sinks run
        self.atr_1min = getattr(self._ob, "atr_for_traps", None)
        self.on_bar_close(b.bar_ts, b.open * self.tick, b.high * self.tick, b.low * self.tick, b.close * self.tick)

    def profile_input(self, now_ns: int) -> ProfileInput:
        """The Orderbook Desk's §7.1 view of this desk's profile (it never computes one itself)."""
        lv = self.profile_levels(self.last_px)
        return ProfileInput(
            ts_ns=now_ns,
            poc=lv["poc"],
            vah=lv["vah"],
            val=lv["val"],
            shape=lv["shape"],
            hvn=tuple((z["low"], z["high"]) for z in lv["hvn"]),
            lvn=tuple((z["low"], z["high"]) for z in lv["lvn"]),
            vol_at={k * self.ptick: self.profile.vol(k) for k in self.profile.keys()},  # noqa: SIM118  (Profile.keys(), the contiguous range)
            bucket=self.ptick,
        )

    # -- publication ------------------------------------------------------------------------------

    def snapshot(self, now_ns: int) -> dict[str, Any]:
        """The §9 contract. ``ts_input`` is the last contributing input, not the publication time."""
        ind, p = self.cfg.ind, self.prior
        price = self.last_px
        ks = [float(k) for k in ind.BAND_MULTIPLES]
        flags: list[str] = []
        if self.last_print_ns == 0 or (now_ns - self.last_print_ns) / NS > float(ind.PRINTS_STALE_SEC):
            flags.append("PRINTS_UNAVAILABLE")
        if p is None:
            flags.append("HISTORY_UNAVAILABLE")
        raw = self.session  # today's own session VWAP: what the exchange's ATP reports
        s = self.cont.acc()  # the fund's VWAP, continuous from the previous session
        v, sd = s.value(), s.std()
        z = s.z(price)
        rec = reconcile_atp(
            raw.value(), self.atp, raw.w, self.feed_vol, float(ind.VWAP_DRIFT_WARN), float(ind.VWAP_DRIFT_FAIL)
        )
        if rec.flag:
            flags.append(rec.flag)
        if raw.tier() in ("CANDLE", "MIXED"):
            flags.append("CANDLE_TIER")
        slope, slope_n = vwap_slope(self.vwap_at_close[-int(ind.VWAP_SLOPE_MIN) :], sd)
        now_min = now_ns - now_ns % NS_MIN
        cur = self.minutes.groups.get(now_min)
        roll = self.rolling.value(now_min, cur)
        lv = self.profile_levels(price)
        flags += lv.pop("flags")
        lv.pop("_poc_vol")
        rp = self._rolling_profile(now_min)
        rpc = poc(rp, price, float(ind.POC_MIN_STRENGTH))
        rva = (
            None
            if rpc is None
            else value_area(rp, rpc.key, float(ind.VA_PCT), int(ind.VA_STEP_BUCKETS), str(ind.VA_TIE_PREFER))
        )
        st = self.auction(price, lv)
        self.state = st
        anchored = []
        for a in self.anchors():
            acc = self.minutes.since(a.anchor_ts)
            anchored.append(
                {
                    "label": a.label,
                    "anchor_ts": _iso(a.anchor_ts),
                    "anchor_price": a.anchor_price,
                    "value": acc.value(),
                    "tier": acc.tier(),
                }
            )
        weekly = None
        if p is not None and p.weekly is not None:
            wk = p.weekly.copy()
            wk.merge(raw)
            weekly = {"value": wk.value(), "tier": wk.tier()}
        ib = ib_range([(b.ts_min, b.high, b.low) for b in self.bars], IB_WINDOW_MIN)
        r1_idx = (_secs(R1_TIME) - _secs(self.session_open)) // 60 - 1  # the bar that closes at 09:45
        r1_bar = next((b for b in self.bars if b.ts_min == r1_idx), None)
        r1, r1_sig = r1_return(
            None if p is None else p.close,
            None if r1_bar is None else r1_bar.close,
            [] if p is None else p.trailing_r1,
            int(self.cfg.exe.NORM_CALIB_SESSIONS),
        )
        bars_per_session = max(1, round((_secs(self.session_close) - _secs(self.session_open)) / 60))
        js = jump_stat(self.returns, lm_window(bars_per_session))
        return {
            "desk": "INDICATORS",
            "ts_input": _iso(max(self.last_print_ns, self.feed_ts)) if self.last_print_ns else None,
            "ts_published": _iso(now_ns),
            "symbol": self.ticker,
            "session_date": self.session_date.isoformat(),
            "vwap": {
                "session": {
                    "value": v,
                    "stddev": sd,
                    "sigma": sd,
                    "bands": s.bands(ks),
                    "tier": s.tier(),
                    "tick_volume_pct": s.tick_volume_pct(),
                    "anchor_ts": _iso(self.cont.groups[0][0]) if self.cont.groups else _iso(self.open_ns),
                    "continuous": True,
                    "window_min": self.cont_size,
                    "position_at_snapshot": position(price, v, float(ind.VWAP_AT_PTS)),
                    "distance_pts_at_snapshot": None if price is None or v is None else price - v,
                    "z_at_snapshot": z,
                    "snapshot_price": price,
                    "slope": slope,
                    "slope_norm": slope_n,
                    "band_state": band_state(z, ks),
                    "touched_2": self.touched_2,
                    "touched_3": self.touched_3,
                    "crosses_today": vwap_crosses(self.close_minus_vwap),
                },
                # today's own session VWAP (resets at the open), as the exchange's ATP reports it
                "daily": {
                    "value": raw.value(),
                    "stddev": raw.std(),
                    "tier": raw.tier(),
                    "anchor_ts": _iso(self.open_ns),
                },
                "rolling": {"minutes": int(ind.ROLLING_VWAP_MIN), "value": roll.value(), "tier": roll.tier()},
                "previous_session": {
                    "value": None if p is None else p.vwap,
                    "tier": None if p is None else p.vwap_tier,
                },
                "weekly": weekly,
                "anchored": anchored,
                "atp_feed": self.atp,
                "drift": rec.drift,
                "volume_diff_pct": rec.volume_diff_pct,
            },
            "profile": {
                "session": {
                    **lv,
                    "position_at_snapshot": _va_pos(price, lv["val"], lv["vah"]),
                    "snapshot_price": price,
                    "buckets": self.profile.buckets(),
                    "tier": s.tier(),
                    "source": self.profile.source,
                    "bucket_size": self.ptick,
                    "va_method": {
                        "pct": float(ind.VA_PCT),
                        "step_buckets": int(ind.VA_STEP_BUCKETS),
                        "tie_prefer": str(ind.VA_TIE_PREFER),
                    },
                },
                "rolling": {
                    "minutes": int(ind.PROFILE_WINDOW_MIN),
                    "poc": None if rpc is None else rpc.price,
                    "vah": None if rva is None else rva.vah,
                    "val": None if rva is None else rva.val,
                },
                "previous_session": None
                if p is None
                else {
                    "poc": p.poc,
                    "vah": p.vah,
                    "val": p.val,
                    "high": p.high,
                    "low": p.low,
                    "close": p.close,
                },
                "profile_vs_prior": profile_vs_prior(
                    lv["poc"],
                    lv["val"],
                    lv["vah"],
                    None if p is None else p.poc,
                    None if p is None else p.val,
                    None if p is None else p.vah,
                    self.ptick,
                    float(ind.PROFILE_COMPARE_OVERLAP_PCT),
                ),
                "naked_pocs": self.naked.published(price),
                "unclassified_pct": lv["unclassified_pct"],
            },
            "auction": {
                "auction_state": st.state,
                "state_source": st.state_source,
                "er": st.er,
                "er_pctile": st.er_pctile,
                "profile_shape": st.profile_shape,
                "maturity": st.maturity,
                "value_migration_pts": st.value_migration_pts,
                "lvn_decision_price": st.lvn_decision_price,
                "opening_type": None if self.opening is None else self.opening.kind,
                "opening_direction": None if self.opening is None else self.opening.direction,
                "opening_type_provisional": True,
            },
            "registry_fields": {
                "ib_high": None if ib is None else ib[0],
                "ib_low": None if ib is None else ib[1],
                "r1_return": r1,
                "r1_sigma": r1_sig,
                "jump_stat": js,
                "jump_n": bars_per_session,
            },
            "quality": {
                "flags": sorted(set(flags + list(st.flags))),
                "degraded": bool(set(flags) - {"PROFILE_DEVELOPING"}),
                "inputs_ok": {
                    "prints": "PRINTS_UNAVAILABLE" not in flags,
                    "history": p is not None,
                    "feed": self.atp is not None,
                },
            },
            "spec_gaps": self.spec_gaps(),
        }

    def spec_gaps(self) -> list[str]:
        gaps = []
        if self.cfg.ind.BOUNDARY_SEC is None:
            gaps.append("BOUNDARY_SEC (SESSION_BOUNDARY flag)")
        if self.atr_1min is None:
            gaps.append("opt.ATR_PERIOD (ER guards: auction_state UNDEFINED)")
        return gaps


def _acc(a: VwapAcc) -> list[Any]:
    return [a.p0, a.w, a.mean, a.m2, a.tick_vol, a.candle_vol, a.candle_bars, a.last_ts]


def _unacc(x: Sequence[Any]) -> VwapAcc:
    return VwapAcc(*x)


def _kv(d: Mapping[int, float]) -> dict[str, float]:
    return {str(k): v for k, v in d.items()}


def _unkv(d: Mapping[str, float]) -> dict[int, float]:
    return {int(k): float(v) for k, v in d.items()}


def _va_pos(price: float | None, val: float | None, vah: float | None) -> str | None:
    if price is None or val is None or vah is None:
        return None
    return "ABOVE_VA" if price > vah else "BELOW_VA" if price < val else "INSIDE_VA"


def _iso(ns: int) -> str:
    return dt.datetime.fromtimestamp(ns / NS, tz=IST).isoformat(timespec="milliseconds")


def _secs(t: dt.time) -> int:
    return t.hour * 3600 + t.minute * 60 + t.second
