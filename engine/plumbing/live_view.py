"""Live market view — automatic, all session, no START needed (owner rule 2026-12-03).

Fetching and storing are the recorder's job (it starts itself at 08:50 and records from the Fyers sign-in to
the close). This service turns that recording into what the dashboard shows, while the session runs: it
follows today's ``tbt`` / ``data`` / ``chain`` streams as they are written (``recorder.Tail``), feeds them
through the SAME Orderbook and Indicators desks the post-session archive replays (so the live view and the
archive agree), and every ``LIVE_VIEW_SEC`` writes one JSON file in the shape of ``gateway.eod.eod()`` —
bars with per-bar delta, the TICK-tier VWAP curve, profile, POC/VAH/VAL, merged S/R zones, bubbles, the
executed-volume ladder, the resting order book and the newest option chain.

It is a P3 display consumer (SYSTEM_ARCHITECTURE §3.C): read-only on the recording, no broker calls, no
trading state, no database writes. START and STOP only start and stop TRADING; they do not touch this.
Starts with ``galadriel-live.timer`` at 09:00 IST on weekdays; exits CLOSE_GRACE_MIN after the close.
"""

from __future__ import annotations

import bisect
import datetime as dt
import json
import logging
import os
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from engine.ind.candle_winner import winners as candle_winners
from engine.ind.desk import IndicatorsDesk
from engine.ind.expected_range import bands, load_calib, sigma_of
from engine.ind.key_levels import fast_zones, key_levels, trade_levels
from engine.ind.level_map import LevelMap
from engine.ind.sr_battle import SrBattle, battle_path, set_atr_seed, set_vwap_seed
from engine.ind.sr_zones import sr_zones as sr_zones_calc
from engine.ind.touch_analysis import TouchAnalyzer
from engine.ind.vwap import continuous_vwap_series
from engine.ob.desk import OrderbookDesk
from engine.opt.atr import continuous_seed
from engine.opt.buildup import futures_buildup
from engine.opt.chain import parse_chain
from engine.opt.chain_clean import ChainCleaner
from engine.opt.depth import OptionDepth
from engine.opt.desk import OptionsDesk
from engine.opt.economics import CostSchedule
from engine.opt.oi_analysis import compact as oi_compact
from engine.opt.option_levels import OptionLevels
from engine.opt.vol_history import VolGate, load_vol_history
from engine.plumbing import checkpoint
from engine.plumbing.candle_poller import exchange_candles, exchange_oi
from engine.plumbing.clock import IST
from engine.plumbing.opportunities import QUOTE_MAX_AGE_SEC as OPP_QUOTE_MAX_AGE_SEC
from engine.plumbing.opportunities import OpportunityTracker, write_rejects, write_signals
from engine.plumbing.paths import recordings_dir, state_dir
from engine.plumbing.recorder import Kind, Record, Tail
from engine.plumbing.tbt_decode import decode_depth
from engine.strat.arbitration import market_read
from engine.strat.derived import DerivedInputs
from engine.strat.guards import book_exclusions, candidates, conflicting_triggers
from engine.strat.inputs import InputAssembler
from engine.strat.ready import eligibility
from engine.strat.registry import load_registry
from shared.config import startup

__all__ = [
    "DESKS",
    "LiveView",
    "failed_desks",
    "live_status_path",
    "live_view_path",
    "main",
    "market_phase",
    "read_live_status",
    "read_live_view",
]

log = logging.getLogger("galadriel.live")

LIVE_VIEW_SEC = 1.0
HOLDBACK_NS = 1_500_000_000  # streams flush once a second: merge only up to the slower stream's last record
CLOSE_GRACE_MIN = 15
WAIT_SEC = 5.0
MAX_AGE_SEC = 30.0
MAX_FRAMES = 40  # per stream per poll: about 40 s of live data, so catch-up never holds the day in memory
POLL_BUDGET_SEC = 2.0  # one poll processes at most this long, then the run loop writes the status
PENDING_MAX = 20000  # queued records beyond which only the lagging stream is read
CATCHUP_FRAMES = 200  # while catching up after a restart (no view is built then): read faster
# 2026-12-28: was 2000. A frame is ~1 s of a stream; since the watchlist went to 49 stocks (24 Dec) the data and tbt
# streams carry every stock's quotes and the 15 stocks' 50-level books, and 2000 frames of them in one poll grew the
# view to 4.8 GB: OOM-killed at every restart (7 kills 15:10–15:24, the IT desk's "market data stalled")
# the live view is the Nifty desk's: data-stream quotes of other symbols (the watchlist stocks) are dropped as read
DATA_KEEP = (b"NIFTY", b"INDIAVIX")
STATE_HOLD_SEC = 30  # a data-state change is printed once it has held this long (no flicker)
STRAT_KEEP = 60  # newest strategy candidates kept in the view (the Strategies desk agent reads them)
# data freshness (owner 2026-12-04): after any restart, and all session, each desk checks its own input and
# shows DATA UPDATE FAILED when it is older than these (seconds, wall clock, market hours only)
CATCHUP_LAG_SEC = 10.0  # processed data this far behind the recording = catching up: the full view is withheld
FEED_STALE_SEC = 15.0  # depth (Orderbook) / futures quotes (Indicators) / recording files not written
CHAIN_STALE_SEC = 60.0  # option chain (polled every 6 s): 10 missed polls
EVAL_STALE_SEC = 30.0  # strategy evaluation (every ENTRY_EVAL_SEC = 2 s)
CLOSE_SLACK_NS = 2_000_000_000  # records up to 2 s past the close still belong to the last minute
DESKS = ("orderbook", "indicators", "options", "strategies", "memory")


def live_view_path() -> Path:
    p = state_dir() / "engine"
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p / "live_view.json"


def live_status_path() -> Path:
    return live_view_path().with_name("live_status.json")


def read_live_view(
    now: dt.datetime, path: Path | None = None, max_age_sec: float | None = MAX_AGE_SEC
) -> dict[str, Any] | None:
    """The newest live view, or None when absent, unreadable, from another day or older than
    ``max_age_sec`` (None: any age today — the gateway shows a frozen view as frozen, not yesterday's)."""
    try:
        v = json.loads((path or live_view_path()).read_text())
        ts = dt.datetime.fromisoformat(str(v["live"]["ts"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if ts.date() != now.date() or (max_age_sec is not None and (now - ts).total_seconds() > max_age_sec):
        return None
    return dict(v)


def read_live_status(now: dt.datetime, path: Path | None = None, max_age_sec: float = 10.0) -> dict[str, Any] | None:
    """The live view's small status file (written every second, also while it catches up), or None when
    absent or older than ``max_age_sec`` (the live view is not running)."""
    try:
        v = json.loads((path or live_status_path()).read_text())
        ts = dt.datetime.fromisoformat(str(v["ts"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if ts.date() != now.date() or (now - ts).total_seconds() > max_age_sec:
        return None
    return dict(v)


def market_phase(t: dt.time, t_open: dt.time, t_close: dt.time) -> str:
    return "PRE_OPEN" if t < t_open else "CLOSED" if t >= t_close else "OPEN"


def failed_desks(reason: str) -> dict[str, dict[str, Any]]:
    return {d: {"ok": False, "age_sec": None, "reason": reason} for d in DESKS}


def seed_option_oi(opt: OptionsDesk, obj: Any) -> int:
    """Feed one recorded ``option_candles`` response (1-minute history with OI) into the Options desk's
    OI window. Returns the points seeded."""
    if not isinstance(obj, Mapping) or not obj.get("symbol"):
        return 0
    resp = obj.get("resp")
    rows = resp.get("candles") if isinstance(resp, Mapping) and resp.get("s") == "ok" else None
    pts = [(float(c[0]), float(c[6])) for c in rows or [] if isinstance(c, list) and len(c) > 6 and c[6] is not None]
    if pts:
        opt.seed_oi_history(str(obj["symbol"]), pts)
    return len(pts)


def _ltpch(rec: Mapping[str, Any]) -> dict[str, float | None]:
    """Symbol → the feed's LTP change on the day (for the buildup column); not parsed into Leg."""
    out: dict[str, float | None] = {}
    for r in ((rec.get("resp") or {}).get("data") or {}).get("optionsChain") or []:
        if isinstance(r, Mapping) and r.get("symbol"):
            v = r.get("ltpch")
            out[str(r["symbol"])] = float(v) if isinstance(v, (int, float)) else None
    return out


def _iso(ns: int) -> str:
    return dt.datetime.fromtimestamp(ns / 1e9, tz=IST).isoformat()


def _meta(recs: list[Record]) -> dict[str, Any] | None:
    last = None
    for r in recs:
        if r.kind is Kind.META:
            m = r.json()
            if isinstance(m, Mapping) and "future" in m:
                last = dict(m)
    return last


def _scan_meta(path: Path) -> dict[str, Any] | None:
    """The recording's newest META record, read in bounded chunks. Reading a whole Prime day's data stream into one
    list took several GB: every restart late in the session (a deploy, the watchdog) was killed by the kernel before it
    began catching up (2026-12-15 15:19–15:58: 15 OOM kills; tools/agents_replay.py had the same fix on 2026-12-12)."""
    tail, last = Tail(path), None
    while recs := tail.poll(max_frames=2000):
        m = _meta(recs)
        if m is not None:
            last = m
    return last


def _hours(meta: Mapping[str, Any]) -> tuple[dt.time, dt.time]:
    first = str(meta["future"].get("trading_session") or "0915-1530").split("|")[0].strip(":")
    a, b = first.split("-")
    return dt.time(int(a[:2]), int(a[2:])), dt.time(int(b[:2]), int(b[2:]))


class LiveView:
    """Desks fed incrementally from the recording; ``payload`` builds the dashboard view."""

    simulate: bool = True  # the opportunity tracker's simulated trades: replays only; the live run sets False

    def __init__(self, cfg: Any, session: Path, meta: Mapping[str, Any], static: Mapping[str, Any] | None = None):
        self.cfg = cfg
        self.session = session
        self.day = dt.date.fromisoformat(session.name)
        fut = meta["future"]
        self.t_open, self.t_close = _hours(meta)
        # charts follow the market's hours (owner 2026-12-04): the F&O session ends 15:30 even where the symbol
        # master lists a later close (index options window, CHAIN_POLL_WINDOW); later records are not shown
        w_close = dt.time.fromisoformat(str(cfg.opt.CHAIN_POLL_WINDOW[1]))
        self.t_close = min(self.t_close, w_close)
        self.open_ns = int(dt.datetime.combine(self.day, self.t_open, IST).timestamp() * 1e9)
        self.close_ns = int(dt.datetime.combine(self.day, self.t_close, IST).timestamp() * 1e9)
        self.fresh_ns = {"tbt": 0, "fut": 0, "chain": 0}  # newest record fed per desk input (freshness)
        self.ob = OrderbookDesk(cfg, fut["ticker"], float(fut["tick"]), int(fut["lot_size"]), self.day, self.t_open,
                                self.t_close, prior=dict((static or {}).get("ob_prior") or {}))  # fmt: skip
        self.ind = IndicatorsDesk(cfg, fut["ticker"], float(fut["tick"]), self.day, self.t_open, self.t_close,
                                  prior=(static or {}).get("ind_prior"))  # fmt: skip
        self.ind.attach(self.ob)
        fut_exp = dt.date.fromisoformat(str(fut["expiry"])) if fut.get("expiry") else None
        self.opt = OptionsDesk(cfg, self.day, int(fut["lot_size"]), fut_exp)
        self.opt_snap: dict[str, Any] = {}
        self.spot_sym = str(meta.get("spot") or "NSE:NIFTY50-INDEX")
        self.static = dict(static or {})
        # IV percentile / VRP percentile gates (owner approval 2026-12-07 18:07; engine/opt/vol_history.py)
        self.volgate = VolGate(self.static.get("vol_history") or {}, float(cfg.opt.VIX_DISAGREE_PCTILE))
        self.lot = int(fut["lot_size"])
        self.ind_ns = int(cfg.ind.PUBLISH_SEC) * 1_000_000_000
        self.pub_ns = int(cfg.ob.PUBLISH_MS) * 1_000_000
        self.next_ind: int | None = None
        self.next_pub: int | None = None
        self.last_ind: dict[str, Any] = {}
        self.last_ob: dict[str, Any] = {}
        self.vwap_at: dict[int, float | None] = {}  # bar_ts → session VWAP when that minute closed
        self.vwap_n = 0  # footprint bars already given their VWAP point
        self.sd_at: dict[int, float | None] = {}  # bar_ts → its σ (Indicators §4.3 bands)
        self.chain: dict[str, Any] | None = None
        self.chains: dict[str, dict[str, Any]] = {}  # expiry ISO date → newest chain record of that expiry
        # the first trade-expiry chain at/after 09:15 IST: (ns, {symbol: (ltp, oi)}), the touch writers' baseline
        # (owner 2026-12-17 11:48); taken from the recorded stream, so a restart mid-session rebuilds the same one
        self.chain_open: tuple[int, dict[str, tuple[float, float]]] | None = None
        self.epoch_n: dict[str, int] = {}
        self.ev_prev: dict[str, Any] = {}  # last published state per terminal event key (state changes only)
        self.sr: list[dict[str, Any]] = []
        self.last_sr_bars = -1
        self.last_ns = 0
        self.records = 0
        self.tails = {s: Tail(session / f"{s}.galrec")
                      for s in ("tbt", "data", "chain", "candles", "option_candles", "tbt_opt")}  # fmt: skip
        self.optdepth = OptionDepth()  # ATM option books (FYERS Prime TBT, recorder stream tbt_opt)
        self.xc: dict[int, tuple[float, float, float, float, float]] = {}  # exchange candles (candle_poller)
        self.xoi: dict[int, float] = {}  # the futures' open interest per minute (candles with oi_flag)
        self.pending: list[tuple[int, str, int, Record]] = []
        self.seen_ns = {"tbt": 0, "data": 0}
        self.max_frames = MAX_FRAMES
        self.seq = 0
        # option quotes from the data socket (symbol → ltp / bid / ask / age): PAPER fills and code stops read
        # these, not the chain, which is seconds older
        self.quotes: dict[str, dict[str, Any]] = {}
        # strategy evaluation (Strategies desk code): the same registry, assembler and guards strat_replay runs
        self.reg = load_registry(float(cfg.exe.MIN_TIME_STOP_MIN), float(cfg.exe.MIN_TARGET_PTS))
        ev = dict(cfg.opt.EVENT_CALENDAR or {})
        self.asm = InputAssembler(int(cfg.exe.PCTILE_MIN_SAMPLES), self.t_open, self.t_close, events=ev,
                                  adx_period=int(cfg.opt.ADX_PERIOD))  # fmt: skip
        # ADX(14) is a continuous 1-minute series, as on any chart: warm it on the previous sessions' bars so it
        # exists from 09:15. Without this it needed ~28 of today's bars (until ~09:43), and the divergence
        # strategies — blocked while ADX is unknown (divergence_in_strong_trend, fail closed) — could not fire
        # before ~09:45 even though entries open at 09:25 (owner 2026-12-07)
        if self.asm.adx is not None:
            for hb in list(self.static.get("history") or [])[-120:]:
                if hb.get("h") is not None and hb.get("l") is not None and hb.get("c") is not None:
                    self.asm.adx.update(float(hb["h"]), float(hb["l"]), float(hb["c"]))
        self._seed_atr(cfg)
        self.eval_ns = int(cfg.exe.ENTRY_EVAL_SEC) * 1_000_000_000
        # trade opportunities for the chart's Buy / Sell tags: fired signals that pass every code entry gate,
        # followed to their outcome (owner 2026-12-06)
        self.key_lv: list[dict[str, Any]] = []
        self.sr_zones: list[dict[str, Any]] = []
        self.sr_struct: list[dict[str, Any]] | None = None
        self.sr_struct_bar: int | None = None
        self.trade_lv: list[dict[str, Any]] = []
        self.fast_lv: list[dict[str, Any]] = []
        # the session's frozen support / resistance map (engine/ind/level_map.py, owner 2026-12-15): ONE source
        # of truth for the chart, the trade plans and the agents — levels with ids and states that never move
        self.lmap = LevelMap()
        # options-based support / resistance (engine/opt/option_levels.py, owner 2026-12-19): the chart's and the
        # battle engine's levels once a chain with gamma has been seen; the level map stays for agents and plans
        self.optlv = OptionLevels()
        self.chain_clean = ChainCleaner()
        self._clean_ts: dt.datetime | None = None
        self.vix_open: float | None = None  # India VIX at the first chain snapshot of the session (expected range)
        # who won each 5-minute touch of a level (engine/ind/touch_analysis.py, owner 2026-12-17): display only
        self.touch = TouchAnalyzer()
        self.battle_ctx: dict[str, Any] | None = None  # built once from static["battle_days"]
        self.noise_rule: dict[str, Any] = {}
        # the S/R battle engine (owner 2026-12-17 23:46): display-only verdicts, dominance and setups over the touches
        o = cfg.opt
        self.battle = SrBattle(battle_path(live_view_path(), self.day), CostSchedule(*(float(getattr(o, k)) for k in (
            "COST_BROKERAGE_PER_ORDER", "COST_STT_SELL_FRAC", "COST_EXCH_TXN_FRAC", "COST_CLEARING_FRAC",
            "COST_SEBI_FRAC", "COST_IPFT_FRAC", "COST_GST_FRAC", "COST_STAMP_BUY_FRAC"))), self.lot)  # fmt: skip
        self.opps = OpportunityTracker(cfg, self.reg, self.day, self.t_open, self.t_close, self.lot)
        self.derived = DerivedInputs(float(fut["tick"]))  # inputs no desk published (engine/strat/derived.py)
        self.next_eval: int | None = None
        self.strat: dict[str, Any] = {"eval_ts": None, "evaluations": 0, "eligible": [], "ineligible": {},
                                      "candidates": [], "conflicts": []}  # fmt: skip
        self.ob.bar_sinks.append(self._on_bar)

    def _seed_atr(self, cfg: Any) -> None:
        """ATRs as charting platforms compute them (owner 2026-12-21 03:42): one continuous Wilder series over the
        earlier sessions' candles and today's, so each ATR exists from 09:15 instead of after 14 of today's bars (5-min
        ATR: ~10:25). Today's first bar takes the overnight gap from yesterday's close — on a futures roll, the old
        contract's close (owner 2026-12-21 03:52).
        Seeds the S/R battle engine's 5-minute ATR(14), the Orderbook Desk's swing ATR and its 1-minute ATR."""
        hist = [hb for hb in list(self.static.get("history") or []) if hb.get("session")]
        sessions = sorted({str(hb["session"]) for hb in hist})[-3:]  # 3 sessions: (13/14)^225 — any older bar weighs 0
        hist = [hb for hb in hist if str(hb["session"]) in sessions]

        def close_for(seed: Mapping[str, Any]) -> float | None:
            return seed.get("close")

        s5 = continuous_seed(hist, 14, 5) if hist else {"value": None}
        set_atr_seed({"value": s5["value"], "close": close_for(s5)} if s5.get("value") else None)
        exe = cfg.exe
        sw = continuous_seed(hist, int(exe.SWING_ATR_WIN), int(exe.SWING_ATR_TF_MIN)) if hist else {}
        if sw.get("value"):
            self.ob.swing_atr.seed(sw["value"], close_for(sw))
        if self.ob.atr_1m is not None and hist:
            s1 = continuous_seed(hist, int(self.ob.atr_1m.period), 1)
            if s1.get("value"):
                self.ob.atr_1m.seed(s1["value"], close_for(s1))
                self.ob.atr_for_traps = self.ob.atr_1m.value
        self.atr_seed = {"atr5": s5.get("value"), "swing": sw.get("value"), "sessions": sessions}
        self._seed_vwap()

    def _seed_vwap(self) -> None:
        """VWAP continuous from the previous session (owner 2026-12-21 03:52, "make VWAP continuous everywhere"):
        the Indicators Desk's VWAP window opens with the last session's 1-minute candles, the S/R battle engine's
        catch-up uses the same window, and the history bars on the chart carry the continuous value (one line
        through every session, no reset at the open)."""
        hist = [hb for hb in list(self.static.get("history") or []) if hb.get("t")]
        size = self.ind.cont_size
        series = continuous_vwap_series(hist, size)
        for hb, v in zip(hist, series, strict=True):
            hb["vwap"] = v
        rows = []
        for hb in hist[-size:]:
            if None in (hb.get("o"), hb.get("h"), hb.get("l"), hb.get("c")) or not hb.get("v"):
                continue
            ts = int(dt.datetime.fromisoformat(str(hb["t"])).timestamp()) * 1_000_000_000
            rows.append((ts, float(hb["o"]), float(hb["h"]), float(hb["l"]), float(hb["c"]), float(hb["v"])))
        self.ind.seed_previous(rows)
        set_vwap_seed(hist[-size:], size)

    def _on_bar(self, b: Any) -> None:
        t = self.ob.tick
        p = (self.last_ind.get("profile") or {}).get("session") or {}
        self.asm.on_bar({"open": b.open * t, "high": b.high * t, "low": b.low * t, "close": b.close * t,
                         "delta": b.delta, "volume": b.volume, "ts": b.bar_ts}, p.get("vah"), p.get("val"))  # fmt: skip
        self.asm.amend(self.xc)  # the exchange's own candle, if it is already recorded

    def _derived(self, now_ns: int) -> dict[str, Any]:
        """The inputs built from the desks' state (engine/strat/derived.py): new closed bars first."""
        ob, d = self.ob, self.derived
        det = ob.last_detections
        p = (self.last_ind.get("profile") or {}).get("session") or {}
        levels = [float(z["price"]) for z in (self.trade_lv or self.key_lv) if z.get("price") is not None]
        atr = self.last_ob.get("atr_1m")
        rank = None if ob.fp.dist_native_vol is None else ob.fp.dist_native_vol.rank
        try:
            for b in ob.fp.bars:
                if b.bar_ts <= d.last_ts:
                    continue
                d.on_bar(b, det if det is not None and det.bar_ts == b.bar_ts else None, rank, atr, p.get("vah"),
                         p.get("val"), levels, int(ob.fp.p.bucket_ticks))  # fmt: skip
            out = d.inputs(now_ns, self.last_ob, self.last_ind, list(ob.zigzag.swings), levels, atr)
            out.update(self._vol())
            return out
        except Exception:  # a derived-input fault leaves those strategies FIELD_NOT_BUILT, never stops the view
            log.exception("derived strategy inputs failed")
            return {}

    def _vol(self) -> dict[str, Any]:
        """``effective_ivp`` and ``vrp_pctile`` (engine/opt/vol_history.py): ATM IV from the Options desk, India VIX
        from the data socket, today's exchange 1-minute candles for the intraday RV."""
        vix = next((q.get("ltp") for k, q in self.quotes.items() if "INDIAVIX" in k and q.get("ltp")), None)
        bars = [(float(v[0]), float(v[1]), float(v[2]), float(v[3])) for _, v in sorted(self.xc.items())
                if self.open_ns <= _ <= self.close_ns]  # fmt: skip
        r = self.volgate.read(self.opt_snap.get("iv_atm"), None if vix is None else float(vix), bars)
        return {"effective_ivp": r["effective_ivp"], "vrp_pctile": r["vrp_pctile"]}

    def _evaluate(self, now_ns: int) -> None:
        """Every ENTRY_EVAL_SEC inside the session: which strategies are eligible, which fired (numbers only;
        deciding is the agents' job)."""
        now = dt.datetime.fromtimestamp(now_ns / 1e9, tz=IST)
        if not self.t_open <= now.time() <= self.t_close:
            return
        x = self.asm.assemble(now, self.last_ob, self.last_ind, self.opt_snap or None, self._derived(now_ns))
        eligible, inelig = [], {}
        for e in self.reg.entry_capable():
            why = eligibility(e, x, self.cfg)
            if why:
                inelig[e.id] = why[0]
            else:
                eligible.append(e)
        cs, _results = candidates(eligible, x, now.isoformat(timespec="seconds"))
        st = self.strat
        # negative-registry / book exclusions whose inputs exist (guards.book_exclusions; audit 2026-12-06)
        excl = st.setdefault("excluded", {})
        kept = []
        for c in cs:
            why_x = book_exclusions(c, x, self.reg, self.cfg)
            if why_x:
                k = f"{c.strategy_id}: {why_x[0]}"
                excl[k] = excl.get(k, 0) + 1
            else:
                kept.append(c)
        cs = kept
        read_score = None
        if len({c.direction for c in cs}) > 1:  # opposite sides at once: settled by the whole-market read
            read_score = market_read(self._read_view(), self._fut_price())["score"]
        res = conflicting_triggers(cs, read_score)
        st["eval_ts"] = now.isoformat(timespec="seconds")
        st["evaluations"] += 1
        st["eligible"] = [e.id for e in eligible]
        st["ineligible"] = inelig
        st["conflicts"] = (st["conflicts"] + list(res.log))[-20:]
        # every strategy that fired, before conflict resolution: the two-sided-market rule reads it
        fired = st.setdefault("fired", [])
        fired.extend({"ts": c.trigger_ts, "strategy": c.strategy_id, "dir": c.direction, "price": c.signal_price,
                      "level_price": c.level_price} for c in cs)  # fmt: skip
        st["fired"] = fired[-STRAT_KEEP:]
        for c in res.candidates:
            st["candidates"].append({"ts": c.trigger_ts, "strategy": c.strategy_id, "dir": c.direction,
                                     "relation": c.relation, "price": c.signal_price, "level": c.level_id,
                                     "level_price": c.level_price, "target": c.target_price,
                                     "agreeing": [o.strategy_id for o in res.candidates if o is not c],
                                     "why": list(c.reasons)})  # fmt: skip
        st["candidates"] = st["candidates"][-STRAT_KEEP:]
        fut = self._fut_price()
        if res.candidates:
            new = st["candidates"][-len(res.candidates) :]
            bars, _, _ = self._bars_view()
            today, profile, _, _ = self._today_profile(bars)
            self._refresh_levels(bars, today, profile, self._chain_view())
            ind_live = {"auction": self.last_ind.get("auction"),
                        "vwap": (self.last_ind.get("vwap") or {}).get("session")}  # fmt: skip
            view = {
                "orderbook": {
                    "last_price": fut,
                    "cvd": self.last_ob.get("cvd"),
                    "atr_1m": self.last_ob.get("atr_1m"),
                    "ofi": (self.last_ob.get("imbalance") or {}).get("ofi_depth3"),
                },
                "options": self._chain_view(),
                "quotes": self.quotes,
                "strategies": {"candidates": new, "fired": st.get("fired") or []},
                "key_levels": self.key_lv,
                "trade_levels": self.trade_lv,
                "sr_zones": self.sr_zones,
                "ind_live": ind_live,
                "bars": bars[-40:],
                "vol_gate": dict(self.volgate.last),
            }  # fmt: skip  (bars: the whole-market read; vol_gate: the VRP size halving, engine.risk.regime)
            if self.simulate:
                self.opps.on_signals(now, view, lambda sym: self._quote_age(sym, now_ns))
        # owner 2026-12-14 10:29: the live system performs ONLY paper trading (the agents' PaperBroker) — no
        # simulated trades; replays (``--check``, the weekly review) still simulate for grading and learning
        if self.simulate:
            self.opps.update(now, fut, lambda sym: self._bid(sym, now_ns), self.last_ob.get("atr_1m"))

    def _read_view(self) -> dict[str, Any]:
        """What ``arbitration.market_read`` reads: ATR, CVD, session VWAP, auction state, the last 1-minute bars."""
        bars, _, _ = self._bars_view()
        return {"orderbook": {"cvd": self.last_ob.get("cvd"), "atr_1m": self.last_ob.get("atr_1m")},
                "ind_live": {"auction": self.last_ind.get("auction"),
                             "vwap": (self.last_ind.get("vwap") or {}).get("session")},
                "bars": bars[-40:]}  # fmt: skip

    def _fut_price(self) -> float | None:
        p = self.last_ob.get("last_price")
        return float(p) if p is not None else None

    def _chain_view(self) -> dict[str, Any]:
        """The chain rows the trade plans read (trade expiry, with symbols) and the desk's ATM strike."""
        if self.chain is None:
            return {"rows": []}
        ch = parse_chain(self.chain.get("resp") or {}, int(self.chain["ns"]), self.chain.get("expiry_epoch"))
        exp = None if ch.expiry is None else ch.expiry.isoformat()
        rows = [{"strike": g.strike, "type": g.kind, "symbol": g.symbol, "bid": g.bid, "ask": g.ask, "ltp": g.ltp,
                 "delta": g.delta, "iv": g.iv, "oi": g.oi, "oi_change": g.oich, "theta": g.theta, "expiry": exp,
                 "gamma": g.gamma}
                for g in ch.legs]  # fmt: skip
        desk = {"atm_strike": self.opt_snap.get("atm_strike"), "basis": self.opt_snap.get("basis")}
        return {"desk": desk, "spot": ch.spot, "rows": rows, "snapshot_ts": _iso(int(self.chain["ns"]))}

    def _quote_age(self, sym: str | None, now_ns: int) -> float | None:
        """Seconds since the price a plan used for ``sym``: the data socket's quote, else the chain's."""
        if not sym:
            return None
        q = self.quotes.get(sym)
        if q and "ns" in q and q.get("ask") is not None:
            return (now_ns - int(q["ns"])) / 1e9
        if self.chain is not None:
            return (now_ns - int(self.chain["ns"])) / 1e9
        return None

    def _bid(self, sym: str | None, now_ns: int) -> float | None:
        """The option's bid now: the data socket's when ≤ 10 s old, else the chain's when ≤ 10 s old."""
        if not sym:
            return None
        q = self.quotes.get(sym)
        if q and q.get("bid") is not None and (now_ns - int(q.get("ns", 0))) / 1e9 <= OPP_QUOTE_MAX_AGE_SEC:
            return float(q["bid"])
        if self.chain is None or (now_ns - int(self.chain["ns"])) / 1e9 > OPP_QUOTE_MAX_AGE_SEC:
            return None
        ch = parse_chain(self.chain.get("resp") or {}, int(self.chain["ns"]), self.chain.get("expiry_epoch"))
        g = next((g for g in ch.legs if g.symbol == sym), None)
        return None if g is None or g.bid is None else float(g.bid)

    # -- feeding ----------------------------------------------------------------------------------
    def poll(self) -> int:
        """Read what has been flushed, process everything up to the holdback watermark. Returns records fed."""
        cut = self.close_ns + CLOSE_SLACK_NS  # after the close nothing reaches the desks or the charts
        streams: tuple[str, ...] = ("tbt", "data")
        if len(self.pending) > PENDING_MAX:
            # enough queued: read only the stream that holds the watermark back, so the queue drains instead
            # of growing (and being re-sorted) every poll
            streams = (min(streams, key=lambda x: self.seen_ns[x]),)
        for s in streams:
            for r in self.tails[s].poll(self.max_frames):
                if r.local_ns > cut:
                    continue
                if s == "data" and r.kind is Kind.JSON and not any(k in r.payload for k in DATA_KEEP):
                    self.seen_ns[s] = max(self.seen_ns[s], r.local_ns)  # read (the merge watermark moves on)
                    continue
                self.seq += 1
                self.pending.append((r.local_ns, s, self.seq, r))
                self.seen_ns[s] = max(self.seen_ns[s], r.local_ns)
        for r in self.tails["tbt_opt"].poll(self.max_frames):
            if r.kind is Kind.META:
                try:
                    self.optdepth.on_meta(r.json())
                except ValueError:
                    log.debug("tbt_opt meta not decoded", exc_info=True)
                continue
            if r.kind is Kind.RAW and r.local_ns <= cut:
                try:
                    _err, ups = decode_depth(r.payload)
                except Exception:  # an undecodable frame is skipped; the futures book never depends on these
                    log.debug("tbt_opt frame not decoded", exc_info=True)
                    continue
                for u in ups:
                    self.optdepth.on_update(u, r.local_ns)
        for r in self.tails["option_candles"].poll(self.max_frames):
            if r.kind is Kind.JSON:
                seed_option_oi(self.opt, r.json())
        for r in self.tails["candles"].poll(self.max_frames):
            if r.kind is Kind.JSON:
                self.xc.update(exchange_candles([r.json()]))
                self.xoi.update(exchange_oi([r.json()]))
                self.asm.amend(self.xc)  # correct the last bar's OHLC and the session extremes (inputs.amend)
        # the chain is read in full even with a long queue: it is sparse (one snapshot every ~3-6 s), and reading one
        # frame per poll while the futures streams raced ahead left it minutes behind the market clock — the Options
        # desk then read DATA UPDATE FAILED and no entry cycle could run (2026-12-12 replay of 8 Dec: 2,105 steps
        # with live plans held by "options data failed" while the recording had a chain every 4.4 s)
        for r in self.tails["chain"].poll(self.max_frames):
            if r.kind is Kind.JSON and r.local_ns <= cut:
                self.seq += 1
                self.pending.append((r.local_ns, "chain", self.seq, r))
        live = [v for v in self.seen_ns.values() if v]
        if not live:
            return 0
        mark = min(live) - HOLDBACK_NS if len(live) == 2 else max(live) - HOLDBACK_NS
        self.pending.sort(key=lambda x: (x[0], x[1], x[2]))
        k = bisect.bisect_right([p[0] for p in self.pending], mark)
        batch, self.pending = self.pending[:k], self.pending[k:]
        t0 = time.monotonic()
        for i, (ns, s, _, r) in enumerate(batch):
            self._feed(s, r, ns)
            if i % 256 == 255 and time.monotonic() - t0 > POLL_BUDGET_SEC:
                # a long catch-up yields so the status file keeps being written (the watchdog restarts a view
                # whose status is > 45 s old: 2026-12-07 10:21-10:33, Prime's 164-symbol data socket made one
                # poll of the morning take longer than that, and the view was restarted before it caught up)
                self.pending = batch[i + 1 :] + self.pending
                return i + 1
        return len(batch)

    def _feed(self, stream: str, rec: Record, ns: int) -> None:
        if self.next_pub is None:
            self.next_pub = ns - ns % self.pub_ns + self.pub_ns
            self.next_ind = ns - ns % self.ind_ns + self.ind_ns
        assert self.next_ind is not None
        while ns >= self.next_ind:
            self.last_ind = self.ind.snapshot(self.next_ind)
            self.ob.profile = self.ind.profile_input(self.next_ind)
            self.next_ind += self.ind_ns
        while ns >= self.next_pub:
            self.last_ob = self.ob.publish_snapshot(self.next_pub)
            if len(self.ob.fp.bars) > self.vwap_n:
                # every bar closed since the last publish — by this snapshot or by a print in between
                # (2026-12-07: bars closed by a print were skipped, so 52 of 96 minutes had no VWAP point)
                vs_ = (self.last_ind.get("vwap") or {}).get("session") or {}
                v, sd_ = vs_.get("value"), vs_.get("stddev")
                for b in self.ob.fp.bars[self.vwap_n :]:
                    self.vwap_at[b.bar_ts] = v
                    self.sd_at[b.bar_ts] = sd_
                self.vwap_n = len(self.ob.fp.bars)
            self.next_pub += self.pub_ns
            self.asm.observe(self.last_ob)
            if self.next_eval is None:
                self.next_eval = ns - ns % self.eval_ns + self.eval_ns
            if self.next_pub > self.next_eval:
                self.next_eval += self.eval_ns
                self._evaluate(self.next_pub - self.pub_ns)
        if stream == "chain":
            obj = rec.json()
            if isinstance(obj, Mapping) and "resp" in obj:
                ch = parse_chain(obj["resp"], rec.local_ns, obj.get("expiry_epoch"))
                if ch.expiry is not None and ch.legs:
                    self.chains[ch.expiry.isoformat()] = {"ns": rec.local_ns, **obj}
                    self.epoch_n[ch.expiry.isoformat()] = self.epoch_n.get(ch.expiry.isoformat(), 0) + 1
                if obj.get("role") != "monthly":  # a display-only monthly chain never reaches the desk
                    if ch.legs:
                        self.fresh_ns["chain"] = max(self.fresh_ns["chain"], rec.local_ns)
                    # only the trade expiry drives the desk and its published snapshot (owner 2026-12-14 05:04: the
                    # next-expiry chain, polled every Nth cycle, briefly replaced it); the secondary feeds OI history
                    primary = obj.get("role") == "primary" or (
                        obj.get("role") is None and ch.expiry is not None
                        and self.epoch_n.get(ch.expiry.isoformat(), 0) == max(self.epoch_n.values() or [0])
                    )  # fmt: skip
                    self.opt.on_chain(ch, rec.local_ns / 1e9, primary=primary)
                    if primary:
                        self.opt_snap = self.opt.snapshot() or {}
                # the main table is the trade expiry: the one polled most (the secondary is every Nth cycle)
                if (
                    ch.expiry is not None
                    and ch.legs
                    and (
                        obj.get("role") == "primary"
                        or (
                            obj.get("role") is None
                            and self.epoch_n[ch.expiry.isoformat()] == max(self.epoch_n.values())
                        )
                    )
                ):
                    self.chain = {"ns": rec.local_ns, **obj}
                    t_ist = dt.datetime.fromtimestamp(rec.local_ns / 1e9, tz=IST)
                    if self.chain_open is None and (t_ist.hour, t_ist.minute) >= (9, 15):
                        self.chain_open = (
                            rec.local_ns,
                            {
                                g.symbol: (float(g.ltp), float(g.oi))
                                for g in ch.legs
                                if g.symbol and g.ltp is not None and g.oi is not None
                            },
                        )
        elif stream == "tbt" and rec.kind is Kind.RAW:
            self.fresh_ns["tbt"] = max(self.fresh_ns["tbt"], rec.local_ns)
            _err, updates = decode_depth(rec.payload)
            for u in updates:
                self.ob.on_depth(u, rec.local_ns)
        elif stream == "data" and rec.kind is Kind.JSON:
            msg = rec.json()
            if isinstance(msg, dict):
                sym, ltp, ts = msg.get("symbol"), msg.get("ltp"), rec.local_ns / 1e9
                if sym == self.spot_sym and ltp:
                    self.opt.on_spot(float(ltp), ts)
                elif sym == self.ob.ticker and ltp:
                    self.opt.on_fut(float(ltp), ts)
                elif sym and msg.get("bid_price") is not None:
                    self.opt.on_quote(str(sym), msg.get("bid_price"), msg.get("ask_price"), ts)
                if sym and sym not in {self.spot_sym, self.ob.ticker}:
                    q = self.quotes.setdefault(str(sym), {})
                    for k_in, k_out in (("ltp", "ltp"), ("bid_price", "bid"), ("ask_price", "ask")):
                        if msg.get(k_in) is not None:
                            q[k_out] = float(msg[k_in])
                    q["ns"] = rec.local_ns
            if isinstance(msg, dict) and msg.get("symbol") == self.ob.ticker:
                self.fresh_ns["fut"] = max(self.fresh_ns["fut"], rec.local_ns)
                self.ind.on_feed(msg.get("avg_trade_price"), msg.get("vol_traded_today"), rec.exch_ns or rec.local_ns)
                self.ob.on_quote(msg, rec.local_ns, rec.exch_ns)
        self.last_ns = max(self.last_ns, ns)
        self.records += 1

    def _events(self, levels: list[dict[str, Any]], last: float | None) -> None:
        """UI_SPEC §1.4 FLOW / LEVELS lines from the published snapshot: state changes only, through the
        desk's own Terminal (dedup, rate cap). Flow prints only near a published level (§1.4 location
        filter, CONTEXT_LEVEL_TOL_PTS). Measured wording only — never who is trading."""
        snap, term, tick = self.last_ob, self.ob.terminal, self.ob.tick
        ts = int(snap.get("ts_receive") or self.last_ns or 0)
        if not ts:
            return
        tol = float(self.cfg.exe.CONTEXT_LEVEL_TOL_PTS)
        lv = [(float(z["low"]), float(z["high"])) for z in levels if z.get("low") is not None]
        lv += [(float(z["low"]), float(z["high"])) for z in self.sr]

        def near(p: float) -> bool:
            return any(lo - tol <= p <= hi + tol for lo, hi in lv)

        add = float(self.cfg.ui.TERM_BIG_ADD_PCT)
        ice_min = float(self.cfg.ob.ICE_CONF_MIN)
        big_prev: dict[str, float] = self.ev_prev.setdefault("big", {})
        ice_prev: set[str] = self.ev_prev.setdefault("ice", set())
        big_now: dict[str, float] = {}
        ice_now: set[str] = set()
        for r in snap.get("per_row") or []:
            p = float(r["price"])
            key = f"{r['side']}:{p:g}"
            who = "Buyers" if r["side"] == "BID" else "Sellers"
            if r.get("big_tag"):
                q = float(r["resting_lots"])
                big_now[key] = q
                old = big_prev.get(key)
                if near(p) and (old is None or q >= old * (1 + add)):
                    if old is None:
                        msg = f"Big {who} resting at {p:,.0f}: {q:,.0f} lots"
                    else:
                        msg = f"{who} adding at {p:,.0f}: {old:,.0f} → {q:,.0f} lots (+{(q / old - 1) * 100:.0f}%)"
                    term.emit(ts, "FLOW", "info", msg)
                elif old is not None:
                    big_now[key] = old  # growth is measured from the size last printed
            sc = r.get("iceberg_score")
            if sc is not None and sc >= ice_min:
                ice_now.add(key)
                if key not in ice_prev and near(p):
                    term.emit(ts, "FLOW", "info", f"Probable iceberg at {p:,.0f} ({r['side'].lower()}), score {sc:.2f}")
        self.ev_prev["big"], self.ev_prev["ice"] = big_now, ice_now
        seen_abs: set[str] = self.ev_prev.setdefault("abs", set())
        for a in snap.get("absorption") or []:
            k = f"{a['label']}@{a['ts']}"
            if k not in seen_abs:
                seen_abs.add(k)
                if near(float(a["price"])):
                    term.emit(
                        ts,
                        "FLOW",
                        "info",
                        f"Absorption confirmed at {float(a['price']):,.0f} ({a['side'].lower()} row)",
                    )
        conf_prev: set[str] = self.ev_prev.setdefault("conf", set())
        for c in snap.get("confirmed") or []:
            k = f"{c['concept']}@{c['band']}"
            if k not in conf_prev:
                conf_prev.add(k)
                if near(float(c["band"])):
                    term.emit(
                        ts,
                        "FLOW",
                        "info",
                        f"{str(c['concept']).replace('_', ' ')} CONFIRMED at {float(c['band']):,.0f}",
                    )
        traps_prev: dict[str, str] = self.ev_prev.setdefault("traps", {})
        traps_now = {}
        for z in snap.get("trap_zones") or []:
            k = f"{z['side']}:{z['low']}"
            traps_now[k] = str(z["state"])
            if traps_prev.get(k) != z["state"] and z["state"] in {"CONFIRMED", "RELEASED"}:
                who = "buyers" if str(z["side"]).upper().startswith("B") else "sellers"
                lo_hi = f"{float(z['low']):,.0f}–{float(z['high']):,.0f}"
                term.emit(ts, "LEVELS", "level", f"Trapped {who} {lo_hi} {str(z['state']).lower()}")
        self.ev_prev["traps"] = traps_now
        zset = {
            f"{z.get('role')}:{float(z['low']):.0f}-{float(z['high']):.0f}"
            for z in levels[:6]
            if z.get("low") is not None
        }
        old_z: set[str] | None = self.ev_prev.get("zones")
        if old_z is not None:
            for z in sorted(zset - old_z):
                term.emit(ts, "LEVELS", "level", f"New level zone {z.split(':')[1]} ({z.split(':')[0].lower()})")
            for z in sorted(old_z - zset):
                term.emit(ts, "LEVELS", "level", f"Level zone removed {z.split(':')[1]}")
        self.ev_prev["zones"] = zset
        st = snap.get("data_state")
        if st is not None:
            self._data_state_event(ts, st, snap)
        _ = (tick, last)

    def _data_state_event(self, ts: int, st: str, snap: dict[str, Any]) -> None:
        """The data-state line in the terminal, debounced (owner 2026-12-04): a new state is reported once it
        has held STATE_HOLD_SEC; flicker shorter than that is not printed. Before 09:15 (pre-open call
        auction) NO_TRADE is a notice, not an error. Recovery to OK is reported too."""
        term = self.ob.terminal
        prev = self.ev_prev.get("state")
        if prev is None:
            term.emit(ts, "SYSTEM", "info", f"Feeds connected: depth and quotes live, data {st}")
            self.ev_prev.update(state=st, pending=None)
            return
        if st == prev:
            self.ev_prev["pending"] = None
            return
        pend = self.ev_prev.get("pending")
        if pend is None or pend[0] != st:
            self.ev_prev["pending"] = (st, ts)
            return
        if ts - pend[1] < STATE_HOLD_SEC * 1_000_000_000:
            return
        fl = ", ".join(f for f in snap.get("data_quality_flags") or [] if f != "TRADE_SIZE_DERIVED") or "none"
        now_t = dt.datetime.fromtimestamp(ts / 1e9, tz=IST).time()
        if st == "NO_TRADE" and now_t < self.t_open:
            term.emit(
                ts, "SYSTEM", "info", f"Pre-open call auction: order book frozen until {self.t_open:%H:%M} ({fl})"
            )
        elif st == "NO_TRADE":
            term.emit(ts, "ERROR", "error", f"Orderbook data NO_TRADE ({fl}): live view keeps displaying, flagged")
        elif st == "DEGRADED":
            # category must be in the UI_SPEC §1.4 catalogue ("WARN" is not: it crashed the view on 2026-12-04)
            term.emit(ts, "SYSTEM", "warn", f"Orderbook data DEGRADED ({fl}): trading continues, flagged")
        else:
            term.emit(ts, "SYSTEM", "info", f"Orderbook data back to {st}")
        self.ev_prev.update(state=st, pending=None)

    def recording_ns(self) -> int:
        """When the recorder last wrote the depth or quote stream (file mtime): the newest data there is."""
        best = 0
        for s in ("tbt", "data"):
            try:
                best = max(best, (self.session / f"{s}.galrec").stat().st_mtime_ns)
            except OSError:
                continue
        return best

    def health(self, now: dt.datetime, rec_ns: int | None = None) -> dict[str, Any]:
        """Each desk checks its own input (owner 2026-12-04): Orderbook the depth stream, Indicators the futures
        quotes, Options the option chain, Strategies its evaluation, Memory the archive. Market hours only;
        a desk whose input is older than its limit shows DATA UPDATE FAILED. ``status`` is the view's:
        PRE_OPEN | LIVE | CATCHING_UP (processed data far behind the recording, after a restart) | STALLED
        (the recording itself is not being written) | CLOSED."""
        rec_ns = self.recording_ns() if rec_ns is None else rec_ns
        now_ns = int(now.timestamp() * 1e9)
        phase = market_phase(now.time(), self.t_open, self.t_close)
        backlog = None if not rec_ns or not self.last_ns else max(0.0, (rec_ns - self.last_ns) / 1e9)
        rec_age = None if not rec_ns else max(0.0, (now_ns - rec_ns) / 1e9)
        lag = None if not self.last_ns else max(0.0, (now_ns - self.last_ns) / 1e9)
        out: dict[str, Any] = {"phase": phase, "lag_sec": None if lag is None else round(lag, 1),
                               "backlog_sec": None if backlog is None else round(backlog, 1),
                               "recording_age_sec": None if rec_age is None else round(rec_age, 1)}  # fmt: skip
        if phase != "OPEN":
            why = f"pre-open: market opens {self.t_open:%H:%M}" if phase == "PRE_OPEN" else "market closed"
            out.update(status=phase, desks={d: {"ok": True, "age_sec": None, "reason": why} for d in DESKS})
            return out
        if backlog is not None and backlog > CATCHUP_LAG_SEC:
            out.update(status="CATCHING_UP",
                       desks=failed_desks(f"catching up after a restart: data {backlog:.0f} s behind"))  # fmt: skip
            return out
        if rec_age is None or rec_age > FEED_STALE_SEC:
            out.update(
                status="STALLED",
                desks=failed_desks(
                    "no market data recorded" if rec_age is None else f"no market data recorded for {rec_age:.0f} s"
                ),
            )
            return out

        def age(ns: int) -> float | None:
            return None if not ns else round(max(0.0, (now_ns - ns) / 1e9), 1)

        def chk(a: float | None, limit: float, what: str) -> dict[str, Any]:
            ok = a is not None and a <= limit
            why = "" if ok else (f"no {what} received" if a is None else f"{what} {a:.0f} s old (limit {limit:.0f} s)")
            return {"ok": ok, "age_sec": a, "reason": why}

        d = {
            "orderbook": chk(age(self.fresh_ns["tbt"]), FEED_STALE_SEC, "order-book depth"),
            "indicators": chk(age(self.fresh_ns["fut"]), FEED_STALE_SEC, "futures quotes"),
            "options": chk(age(self.fresh_ns["chain"]), CHAIN_STALE_SEC, "option chain"),
        }
        ev = self.strat.get("eval_ts")
        ev_age = None if not ev else round(max(0.0, (now - dt.datetime.fromisoformat(str(ev))).total_seconds()), 1)
        d["strategies"] = chk(ev_age, EVAL_STALE_SEC, "strategy evaluation")
        if d["strategies"]["ok"] and not (d["orderbook"]["ok"] and d["indicators"]["ok"]):
            d["strategies"] = {"ok": False, "age_sec": ev_age, "reason": "its inputs (order book / indicators) failed"}
        archived = bool(self.static.get("previous")) or bool(self.static.get("history"))
        d["memory"] = {
            "ok": archived,
            "age_sec": None,
            "reason": "" if archived else "archive of earlier sessions not loaded",
        }
        out.update(status="LIVE", desks=d)
        return out

    def _expiry_tables(self, listed: list[tuple[dt.date, str, str]]) -> list[dict[str, Any]]:
        """Every recorded expiry's newest chain, labelled: the month's last listed expiry is its monthly."""
        month_end: dict[tuple[int, int], dt.date] = {}
        for d, _e, _f in listed:
            if d >= self.day:
                month_end[(d.year, d.month)] = max(d, month_end.get((d.year, d.month), d))
        monthlies = sorted(month_end.values())
        label = {m.isoformat(): ("This month" if i == 0 else "Next month" if i == 1 else "Monthly")
                 for i, m in enumerate(monthlies)}  # fmt: skip
        out = []
        for key in sorted(self.chains):
            rec = self.chains[key]
            c = parse_chain(rec.get("resp") or {}, int(rec["ns"]), rec.get("expiry_epoch"))
            lc_e = _ltpch(rec)
            out.append({
                "expiry": key, "label": label.get(key, "Weekly"), "monthly": key in label,
                "snapshot_ts": _iso(int(rec["ns"])), "spot": c.spot, "vix": c.vix,
                "rows": [{"strike": g.strike, "type": g.kind, "ltp": g.ltp, "bid": g.bid, "ask": g.ask,
                          "volume": g.volume, "oi": g.oi, "oi_change": g.oich, "iv": g.iv, "delta": g.delta,
                          "gamma": g.gamma, "theta": g.theta, "vega": g.vega, "ltp_ch": lc_e.get(g.symbol)}
                         for g in sorted(c.legs, key=lambda x: (x.strike, x.kind))],
            })  # fmt: skip
        listed_only = [m for m in monthlies[:2] if m.isoformat() not in self.chains]
        out.extend({"expiry": m.isoformat(), "label": label[m.isoformat()], "monthly": True, "snapshot_ts": None,
                    "rows": [], "pending": "not polled yet: the recorder polls monthly chains from the next session"}
                   for m in listed_only)  # fmt: skip
        return out

    def drain(self) -> int:
        """End of session: read everything left and feed it, holdback included."""
        n = 0
        while (k := self.poll()) > 0:
            n += k
        self.pending.sort(key=lambda x: (x[0], x[1], x[2]))
        for ns, s, _, r in self.pending:
            self._feed(s, r, ns)
        n += len(self.pending)
        self.pending = []
        return n

    def _bars_view(self) -> tuple[list[dict[str, Any]], list[int], int | None]:
        """Today's 1-minute bars as the chart draws them (09:15-15:30), with the forming bar last."""
        tick, fp = self.ob.tick, self.ob.fp
        bars_src = [*fp.bars, *([fp.current] if fp.current is not None else [])]
        # OHLCV from the exchange's own 1-minute candles wherever one exists (derived prints miss the trades
        # between conflated pushes); delta / cells / CVD stay from the classified prints
        by_ts = {b.bar_ts: b for b in bars_src}
        cur_ts = None if fp.current is None else fp.current.bar_ts
        all_ts = sorted(t for t in set(by_ts) | {t for t in self.xc if cur_ts is None or t < cur_ts}
                        if self.open_ns <= t < self.close_ns)  # fmt: skip
        bars: list[dict[str, Any]] = []
        for t in all_ts:
            b = by_ts.get(t)
            x = None if t == cur_ts else self.xc.get(t)
            row: dict[str, Any] = {"t": _iso(t), "forming": t == cur_ts, "delta": None, "uncl": None, "cells": []}
            if b is not None:
                tot = b.volume - b.auction
                row.update({
                    "o": b.open * tick, "h": b.high * tick, "l": b.low * tick, "c": b.close * tick,
                    "v": float(b.volume), "delta": float(b.delta), "src": "LIVE",
                    "uncl": round(b.unclassified / tot, 4) if tot > 0 else None,
                    # footprint cells (Orderbook §6.5): [price low, sold at bid, bought at ask, unclassified]
                    "cells": [[k * tick, c.bid_vol, c.ask_vol, c.uncl] for k, c in sorted(b.cells.items())],
                })  # fmt: skip
            if x is not None:
                row.update({"o": x[0], "h": x[1], "l": x[2], "c": x[3], "v": x[4], "src": "EXCHANGE"})
            bars.append(row)
        return bars, all_ts, cur_ts

    def _today_profile(
        self, bars: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[tuple[Any, float, float, float]], float | None]:
        vs = (self.last_ind.get("vwap") or {}).get("session") or {}
        ps = (self.last_ind.get("profile") or {}).get("session") or {}
        last: float | None = float(bars[-1]["c"]) if bars else None
        today = {
            "session_date": self.day.isoformat(), "vwap": vs.get("value"), "poc": ps.get("poc"),
            "vah": ps.get("vah"), "val": ps.get("val"), "high": max((float(b["h"]) for b in bars), default=None),
            "low": min((float(b["l"]) for b in bars), default=None), "close": last, "tier": vs.get("tier"),
            "shape": ps.get("shape"),
        }  # fmt: skip
        profile = []
        prof_rows = []
        for bk in ps.get("buckets") or []:
            vol = float(bk.get("volume") or 0.0)
            buy, sell = float(bk.get("buy") or 0.0), float(bk.get("sell") or 0.0)
            profile.append({"price": bk["price_low"], "buy": buy, "sell": sell, "uncl": max(0.0, vol - buy - sell)})
            prof_rows.append((bk["price_low"], buy, sell, max(0.0, vol - buy - sell)))
        return today, profile, prof_rows, last

    def _refresh_levels(
        self, bars: list[dict[str, Any]], today: dict[str, Any], profile: list[dict[str, Any]], options: Any
    ) -> None:
        """The chart's and the agents' key support / resistance (engine/ind/key_levels.py)."""
        from gateway.eod import sr_zones  # noqa: PLC0415

        hist = list(self.static.get("history") or [])
        last = float(bars[-1]["c"]) if bars else None
        if self.last_sr_bars != len(bars) - 1 and len(bars) > 1:  # swing S/R: once per closed bar
            self.last_sr_bars = len(bars) - 1
            self.sr = sr_zones(self.cfg, hist, bars[:-1], last)
        try:
            kb = {"session": {"date": self.day.isoformat()}, "bars": bars, "indicators": today,
                  "previous": list(self.static.get("previous") or []), "profile": profile,
                  "profile_prev": self.static.get("profile_prev") or [], "sr": self.sr, "history": hist,
                  "options": options, "level_context": self.static.get("level_context") or {}}  # fmt: skip
            self.key_lv, self.fast_lv, self.trade_lv = key_levels(kb), fast_zones(kb), trade_levels(kb)
        except Exception:
            log.exception("key levels failed; previous kept")
            return
        try:
            # the frozen level map (engine/ind/level_map.py): new closed bars and the chain folded in; every reader
            # gets its levels from it — the chart's zones, the plans' trade levels, the agents' key levels
            closed = [b for b in bars if not b.get("forming") and b.get("c") is not None]
            self.lmap.update(kb, closed, self.last_ob, self.last_ns or None, self._fut_price() or last)
            if self.lmap.built:
                self.sr_zones = self.lmap.zones()
                self.key_lv = list(self.sr_zones)
                self.trade_lv = self.lmap.active()
                self._option_zones(options, last)
                self._save_levels()
                return
        except Exception:
            log.exception("level map failed; the confluence zones are used")
        try:
            # fallback only (no map yet): confluence zones (engine/ind/sr_zones.py)
            nb = len(bars) - 1
            if self.sr_struct_bar != nb or self.sr_struct is None:
                self.sr_struct_bar = nb
                self.sr_struct = sr_zones_calc(kb, self.last_ob, self.last_ns)["structural"]
            self.sr_zones = sr_zones_calc(kb, self.last_ob, self.last_ns, self.sr_struct)["zones"]
        except Exception:
            log.exception("S/R zones failed; previous kept")

    def _expected_range(self, bars: Sequence[Mapping[str, Any]], options: Mapping[str, Any]) -> dict[str, Any]:
        """Today's expected-range bands and live projection (engine/ind/expected_range.py), plus earlier sessions'."""
        try:
            if self.vix_open is None and options.get("vix") and bars:
                self.vix_open = float(options["vix"])
            today = None
            closed = [b for b in bars if b.get("c") is not None]
            if closed:
                o = float(closed[0]["o"])
                hi = max(float(b["h"]) for b in closed)
                lo = min(float(b["l"]) for b in closed)
                t_last = dt.datetime.fromisoformat(str(closed[-1]["t"]))
                minute = t_last.hour * 60 + t_last.minute - (9 * 60 + 15)
                prev_iv = self.static.get("prev_atm_iv")
                sig, table = sigma_of(self.vix_open, _num(prev_iv))
                today = bands(o, sig, table, self.static.get("expected_calib") or {}, hi, lo, minute)
                if today is not None:  # the battle engine's target when no level lies ahead (owner 2026-12-20)
                    lvx = today.get("live") or {}
                    self.battle.expected = {
                        "proj_high_p80": (lvx.get("proj_high") or {}).get("p80") or today["up"]["p80"],
                        "proj_low_p80": (lvx.get("proj_low") or {}).get("p80") or today["down"]["p80"],
                    }
                if today is not None and self.optlv.band_pts is None:  # the options map's fixed band (p90 moves)
                    self.optlv.band_pts = max(today["up"]["p90"] - o, o - today["down"]["p90"])
                if today is not None:
                    today["day"] = self.day.isoformat()
                    today["vix_open"] = self.vix_open
            return {
                "today": today,
                "days": list(self.static.get("expected_days") or []),
                "calibration": (self.static.get("expected_calib") or {}).get("source"),
            }
        except Exception:
            log.exception("expected range failed")
            return {"today": None, "days": list(self.static.get("expected_days") or [])}

    def _option_zones(self, options: Any, last: float | None) -> None:
        """Replace the drawn zones with the options map (owner 2026-12-19 20:03) once it has levels."""
        try:
            opts = options if isinstance(options, Mapping) else {}
            rows = opts.get("rows") or []
            if rows and any("gamma" in r for r in rows) and opts.get("snapshot_ts"):
                ts = dt.datetime.fromisoformat(str(opts["snapshot_ts"]))
                self.optlv.update(ts, opts, self._fut_price() or last)
                if ts != self._clean_ts:  # the evidence layer's cleaned chain (owner 2026-12-21 01:30), every snapshot
                    self._clean_ts = ts
                    self.chain_clean.update(ts, rows, _num(opts.get("spot")))
                    self.battle.chain_clean = self.chain_clean
            if self.optlv.built:
                self.sr_zones = self.optlv.zones(self._fut_price() or last)
        except Exception:
            log.exception("options level map failed; the level map's zones are drawn")

    def _save_levels(self) -> None:
        """The session's live level map, kept per day (``levels_<date>.json`` beside live_view.json) so the chart of an
        archived session shows the levels the system actually traded on, not a rebuild (owner 2026-12-15 16:52). Live
        only (a replay never writes it); written when a level's id, state or the set shown changes."""
        if self.simulate:
            return
        key = tuple((z["id"], z["state"], z["role"]) for z in self.sr_zones) + tuple(
            (z["id"], z["state"]) for z in self.trade_lv
        )
        if key == getattr(self, "_levels_key", None):
            return
        self._levels_key = key
        try:
            body = {"date": self.day.isoformat(), "sr_zones": self.sr_zones, "key_levels": self.key_lv,
                    "trade_levels": self.trade_lv, "level_map": self.lmap.summary(),
                    "option_levels": self.optlv.summary()}  # fmt: skip
            _write(body, live_view_path().with_name(f"levels_{self.day.isoformat()}.json"))
        except Exception:
            log.exception("level map not saved")

    # -- the view -----------------------------------------------------------------------------------
    def payload(
        self, now: dt.datetime, lag_sec: float | None, health: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        from gateway.eod import level_zones  # noqa: PLC0415

        cfg, ob, tick = self.cfg, self.ob, self.ob.tick
        fp = ob.fp
        bars, all_ts, cur_ts = self._bars_view()
        bars_src = [*fp.bars, *([fp.current] if fp.current is not None else [])]
        vs = (self.last_ind.get("vwap") or {}).get("session") or {}
        vnow = vs.get("value")
        curve = [self.vwap_at.get(t, vnow if t == cur_ts else None) for t in all_ts]
        # a minute with no print-based point (before the recorder started, a gap) gets the candle VWAP:
        # cumulative typical price × volume of the exchange's 1-minute candles from the open
        # continuous like the desk's: the previous session's minutes open the window (owner 2026-12-21 03:52)
        hist_tail = [hb for hb in list(self.static.get("history") or []) if hb.get("t")][-self.ind.cont_size :]
        fb = continuous_vwap_series([*hist_tail, *bars], self.ind.cont_size)[len(hist_tail) :]
        for i in range(len(bars)):
            if curve[i] is None and fb[i] is not None:
                curve[i] = fb[i]
        sigma = [self.sd_at.get(t, vs.get("stddev") if t == cur_ts else None) for t in all_ts]
        today, profile, prof_rows, last = self._today_profile(bars)
        live_lv: list[tuple[float, str, str]] = list(self.static.get("archive_levels") or [])
        for u in fp.unfinished:
            if not u.cleared_ts:
                live_lv.append((u.price_ticks * tick, "FOOTPRINT", f"UNFINISHED_{u.which}"))
        for c in ob.clusters.clusters:
            if c.state in {"ACTIVE", "TESTED"}:
                live_lv.append(((c.lo + c.hi) / 2 * tick, "FOOTPRINT", f"CLUSTER_{str(c.side).upper()}"))
        prev = list(self.static.get("previous") or [])
        levels = level_zones(None, self.day, today, prev, prof_rows, cfg, live_lv, last)
        # the Options desk's own published zones carry the OI / ΔOI / GEX components (Options §4.10)
        for z in (self.opt_snap.get("levels") or {}).get("published") or []:
            if isinstance(z, Mapping) and z.get("zone_low") is not None:
                levels.append({"low": z["zone_low"], "high": z.get("zone_high", z["zone_low"]),
                               "role": z.get("role"), "strength": z.get("strength", 0.0),
                               "class": z.get("klass") or z.get("class"), "sources": list(z.get("sources") or []),
                               "families": list(z.get("families") or [])})  # fmt: skip
        levels.sort(key=lambda z: -float(z.get("strength") or 0.0))
        # the executed ladder from every bar's buckets (the chart's volume bubbles were removed: owner 2026-12-19)
        rows: dict[float, list[float]] = {}
        for b in bars_src:
            for k, cell in b.cells.items():
                px = k * tick
                r = rows.setdefault(px, [0.0, 0.0, 0.0])
                r[0] += cell.ask_vol
                r[1] += cell.bid_vol
                r[2] += cell.uncl
        ladder = [
            {"price": p, "bought": v[0], "sold": v[1], "uncl": v[2]} for p, v in sorted(rows.items(), reverse=True)
        ]
        book = {
            "bids": [{"price": s.price * tick, "qty": s.qty, "orders": s.nord} for s in ob.book.live_bids()],
            "asks": [{"price": s.price * tick, "qty": s.qty, "orders": s.nord} for s in ob.book.live_asks()],
            "valid": ob.book.top_valid(),
        }
        options: dict[str, Any] = {"snapshot_ts": None, "rows": []}
        if self.chain is not None:
            ch = parse_chain(self.chain.get("resp") or {}, int(self.chain["ns"]), self.chain.get("expiry_epoch"))
            o = self.opt_snap
            lvl = o.get("levels") or {}
            lc = _ltpch(self.chain)
            options = {
                "desk": {
                    "iv_atm": o.get("iv_atm"), "atm_strike": o.get("atm_strike"), "expiry": o.get("expiry"),
                    "basis": o.get("basis"), "pcr_oi": lvl.get("pcr_oi"), "pcr_vol": lvl.get("pcr_vol"),
                    "pcr_change": lvl.get("pcr_change"), "max_pain": lvl.get("max_pain"), "gamma": lvl.get("gamma"),
                    "iv_walls": lvl.get("iv_walls"), "writers": o.get("writers"), "oi_walls": o.get("oi_walls"),
                    "straddle_em": o.get("straddle_em"), "filter": o.get("filter"),
                    "quality_flags": o.get("quality_flags"),
                    # additive (owner 2026-12-14): OI / change-in-OI analysis, advisory (engine/opt/oi_analysis.py)
                    "oi_analysis": oi_compact(o.get("oi_analysis") or {}),  # digest (~2 KB); full table in the desk
                },
                "snapshot_ts": _iso(int(self.chain["ns"])), "spot": ch.spot, "vix": ch.vix,
                "rows": [{"expiry": None if ch.expiry is None else ch.expiry.isoformat(), "strike": g.strike,
                          "type": g.kind, "ltp": g.ltp, "bid": g.bid, "ask": g.ask, "volume": g.volume, "oi": g.oi,
                          "oi_change": g.oich, "iv": g.iv, "delta": g.delta, "gamma": g.gamma, "theta": g.theta,
                          "vega": g.vega, "ltp_ch": lc.get(g.symbol), "symbol": g.symbol}
                         for g in sorted(ch.legs, key=lambda x: (x.strike, x.kind))],
                "expiry": None if ch.expiry is None else ch.expiry.isoformat(),
                "expiries": self._expiry_tables(ch.expiries),
            }  # fmt: skip
        if health is not None:
            od = (health.get("desks") or {}).get("options") or {}
            options["stalled"] = not od.get("ok", True)
            options["stalled_reason"] = od.get("reason") or None
        hist = list(self.static.get("history") or [])
        self._refresh_levels(bars, today, profile, options)
        touches: dict[str, Any] | None = None
        pool: list[dict[str, Any]] = list(self.sr_zones)
        try:
            fut_oi = None
            if self.xoi and last is not None:
                fut_oi = (float(last), float(self.xoi[max(self.xoi)]))
            # only the six drawn levels are analysed (owner 2026-12-18 00:41: "we don't need 100s of levels"); the
            # map's other active levels are only the pool the level-quality percentile ranks against
            drawn_ids = {str(z["id"]) for z in self.sr_zones if z.get("id") is not None}
            pool = (list(self.sr_zones) if self.optlv.built else list(self.lmap.active()) if self.lmap.built
                    else list(self.sr_zones))  # fmt: skip
            touches = self.touch.update(
                now, bars, self.sr_zones, options, self.last_ob, today, fut_oi, self.chain_open, drawn_ids
            )
        except Exception:
            log.exception("touch analysis failed")
        battle: dict[str, Any] | None = None
        if touches is not None:
            try:
                if self.simulate:  # a replay / check never writes the live day's battle file
                    self.battle.path = None
                if self.battle_ctx is None:
                    self.battle_ctx = _safe(lambda: _battle_day_ctx(self.static.get("battle_days") or []), {})
                    self.noise_rule = _safe(_noise_rule, {})
                battle = self.battle.update(
                    now, list(self.touch.final.values()), touches.get("live") or [], bars, self.sr_zones, self.last_ob,
                    options, today, float(vnow) if isinstance(vnow, int | float) else None,
                    list(self.static.get("naked_pocs") or []), lag_sec, pool, self.battle_ctx, self.noise_rule,
                    self.static.get("battle_record") or {})  # fmt: skip
                # earlier sessions' signals stay on the chart (owner 2026-12-18 11:40: "keep the signals forever")
                battle["past_signals"] = list(self.static.get("battle_past") or [])
            except Exception:
                log.exception("S/R battle engine failed")
        for z in self.sr:
            z["role"] = "SUPPORT" if last is not None and z["price"] < last else "RESISTANCE"
        snap = self.last_ob
        orderbook = {k: snap.get(k) for k in (
            "ts_receive", "last_price", "best_bid", "best_ask", "spread", "microprice", "imbalance", "cvd", "atr_1m",
            "footprint", "profile_passthrough", "magnets", "per_row", "per_level", "row_window_sec",
            "absorption", "coverage",
            "signals", "fired", "confirmed", "trap_zones", "data_quality_flags", "spec_gaps", "data_state",
            "tick_regime")}  # fmt: skip
        orderbook["bucket"] = float(cfg.ob.BUCKET)
        orderbook["rows_per_side"] = int(cfg.ob.ROWS_PER_SIDE)
        orderbook["recenter_edge_pct"] = float(cfg.ob.RECENTER_EDGE_PCT)
        orderbook["ice_conf_min"] = float(cfg.ob.ICE_CONF_MIN)
        orderbook["bar_scale"] = str(cfg.ob.BAR_SCALE_MODE)
        orderbook["lot_size"] = self.lot
        try:  # terminal lines are display only: a fault there must never stop the live view
            self._events(levels, last)
        except Exception:
            log.exception("terminal events failed; live view continues")
        cvd = self.last_ob.get("cvd")
        flags = list(self.last_ob.get("data_quality_flags") or []) + list(
            (self.last_ind.get("quality") or {}).get("flags") or []
        )
        return {
            "session": {"date": self.day.isoformat(), "type": self.static.get("session_type"), "lot_size": self.lot},
            "bars": bars,
            # who won each completed 5-minute candle on order flow (owner 2026-12-21 12:38; display only)
            "candle_winners": _safe(lambda: candle_winners(bars, 5, self.t_open), []),
            "indicators": today,
            "previous": prev,
            "profile": profile,
            "naked_pocs": list(self.static.get("naked_pocs") or []),
            "options": options,
            "vwap_curve": {"tier": vs.get("tier") or "TICK", "method": "PRINTS", "values": curve, "sigma": sigma,
                           "bands": list(self.cfg.ind.BAND_MULTIPLES or [])},
            "profile_prev": list(self.static.get("profile_prev") or []),
            "vol_gate": dict(self.volgate.last),  # IVP / VRP readings (engine/opt/vol_history.py)
            "ind_live": {
                "profile_vs_prior": ((self.last_ind.get("profile") or {}).get("profile_vs_prior")),
                "rolling": (self.last_ind.get("profile") or {}).get("rolling"),
                "auction": self.last_ind.get("auction"),
                "registry": self.last_ind.get("registry_fields"),
                "vwap": {k: vs.get(k) for k in ("value", "stddev", "bands", "tier", "slope", "band_state",
                                                "z_at_snapshot", "position_at_snapshot")},
                "quality": self.last_ind.get("quality"),
            },
            "levels": levels,
            "ladder": ladder,
            "book": book,
            "orderbook": orderbook,
            "terminal": [
                {"ts": _iso(ln.ts_ns), "mode": "VIEW", "category": ln.category, "severity": ln.severity.upper(),
                 "message": ln.message + (f" ×{ln.count}" if ln.count > 1 else "")}
                for ln in ob.terminal.lines[-200:]
            ],
            "history": hist,
            "sr": self.sr,
            "strategies": self.strat,
            "key_levels": self.key_lv,
            "trade_levels": self.trade_lv,
            "fast_zones": self.fast_lv,
            "sr_zones": self.sr_zones,
            "level_map": self.lmap.summary(),
            "option_levels": self.optlv.summary(),
            "touches": touches,
            "battle": battle,
            "expected_range": self._expected_range(bars, options),
            "fut_buildup": futures_buildup({t: v[3] for t, v in self.xc.items()}, self.xoi, self.last_ob.get("atr_1m")),
            "profile_week": list((self.static.get("level_context") or {}).get("week_profile") or []),
            "signals": list(self.opps.items),
            "signals_summary": self.opps.summary(),
            "quotes": {k: {**{kk: v for kk, v in q.items() if kk != "ns"}, "ts": _iso(int(q["ns"]))}
                       for k, q in self.quotes.items() if "ns" in q},
            "opt_depth": self.optdepth.summaries(self.last_ns or time.time_ns(), self.lot),
            "display": {
                "show_cluster_zones": bool(cfg.ob.SHOW_CLUSTER_ZONES),
            },
            "live": {
                "ts": now.isoformat(timespec="seconds"),
                "data_ts": _iso(self.last_ns) if self.last_ns else None,
                "lag_sec": None if lag_sec is None else round(lag_sec, 1),
                "records": self.records,
                "data_state": self.last_ob.get("data_state"),
                "flags": sorted(set(flags)),
                "cvd": cvd.get("session") if isinstance(cvd, Mapping) else None,
                "price": last,
                **(dict(health) if health is not None else {}),
            },
        }  # fmt: skip


def _write(view: Mapping[str, Any], path: Path) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(view, default=str))
    os.replace(tmp, path)


def _static(cfg: Any, day: dt.date, t_open: dt.time, t_close: dt.time, stype: str) -> dict[str, Any]:
    """Prior context and archived levels, read once at start — exactly as the post-session archive loads them."""
    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        log.warning("ENGINE_DSN missing: no prior context, previous sessions or archived levels")
        return {"session_type": stype}
    import psycopg  # noqa: PLC0415

    from engine.plumbing import ind_archive as ia  # noqa: PLC0415
    from engine.plumbing.ob_archive import load_prior_samples  # noqa: PLC0415
    from gateway.eod import FUT as EOD_FUT  # noqa: PLC0415
    from gateway.eod import archive_levels, eod, history_bars, level_context  # noqa: PLC0415

    bps = max(1, (t_close.hour * 60 + t_close.minute) - (t_open.hour * 60 + t_open.minute))
    with psycopg.connect(dsn, autocommit=True) as conn:
        _pd, ob_prior = load_prior_samples(conn, day, stype, list(cfg.exe.STATS_SESSION_TYPES or ()))
        ind_prior = ia.load_prior(conn, cfg, day, bps)
        row = conn.execute(
            "SELECT max(session_date) FROM galadriel.candles_1m WHERE instrument = %s AND session_date < %s",
            (EOD_FUT, day),
        ).fetchone()
        # the newest archived session BEFORE this day (yesterday live; never a later day in a replay)
        prev = eod(conn, row[0], None) if row and row[0] else {}
        prev_rows = [r for r in [prev.get("indicators"), *(prev.get("previous") or [])] if r]
        return {
            "session_type": stype, "ob_prior": ob_prior, "ind_prior": ind_prior, "previous": prev_rows,
            "naked_pocs": prev.get("naked_pocs") or [], "archive_levels": archive_levels(conn, day),
            "vol_history": _vol_history(conn, day),
            "history": history_bars(conn, day, int(cfg.ind.SR_LOOKBACK_SESSIONS)),
            "profile_prev": prev.get("profile") or [],
            "level_context": level_context(conn, day, cfg),
            # the S/R battle engine's context (owner 2026-12-18 01:01): 14 sessions for the daily ATR and the noise
            # area, and the earlier sessions' signal / verdict grading
            "battle_days": _safe(lambda: history_bars(conn, day, 14), []),
            "battle_record": _safe(lambda: _battle_record(conn, day), {}),
            "expected_days": _safe(lambda: _expected_days(conn, day), []),
            "expected_calib": load_calib(state_dir() / "expected_range_calib.json"),
            "prev_atm_iv": _safe(lambda: _prev_atm_iv(conn, day), None),
            "battle_past": _safe(lambda: _battle_past(conn, day), []),
        }  # fmt: skip


def _safe(fn: Any, default: Any) -> Any:
    try:
        return fn()
    except Exception:
        log.exception("battle context unavailable (left empty: missing, never invented)")
        return default


def _prev_atm_iv(conn: Any, day: dt.date) -> float | None:
    row = conn.execute(
        "SELECT atm_iv FROM galadriel.iv_history_atm WHERE trade_date < %s ORDER BY trade_date DESC LIMIT 1", (day,)
    ).fetchone()
    return None if row is None else _num(row[0])


def _expected_days(conn: Any, day: dt.date, sessions: int = 30) -> list[dict[str, Any]]:
    """Earlier sessions' expected-range bands (engine/ind/expected_range.py) with their actual high / low, for the
    chart's history (owner 2026-12-19): open, India VIX at the open, else the previous close's ATM IV."""
    rows = conn.execute(
        "WITH s AS (SELECT session_date d, (array_agg(open ORDER BY ts))[1] o, max(high) h, min(low) l, count(*) n "
        "FROM galadriel.candles_1m WHERE instrument = 'FUT' AND session_date < %s AND session_date >= %s GROUP BY 1) "
        "SELECT s.d, s.o, s.h, s.l, v.open, (SELECT atm_iv FROM galadriel.iv_history_atm WHERE trade_date < s.d "
        "ORDER BY trade_date DESC LIMIT 1) FROM s LEFT JOIN galadriel.candles_daily v ON v.instrument = 'VIX' "
        "AND v.trade_date = s.d WHERE s.n >= 300 ORDER BY s.d",
        (day, day - dt.timedelta(days=int(sessions * 1.6)))).fetchall()  # fmt: skip
    calib = load_calib(state_dir() / "expected_range_calib.json")
    out = []
    for d, o, h, lo, vix, iv in rows[-sessions:]:
        sig, table = sigma_of(_num(vix), _num(iv))
        b = bands(float(o), sig, table, calib)
        if b is not None:
            out.append({"day": d.isoformat(), **b, "actual": {"high": float(h), "low": float(lo)}})
    return out


def _wilson(k: int, n: int) -> list[float] | None:
    """95 % Wilson interval of a hit rate k / n (phase 2, owner 2026-12-21: no setup is judged on a handful)."""
    if not n:
        return None
    z, p = 1.96, k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return [round(max(0.0, c - h), 3), round(min(1.0, c + h), 3)]


def _battle_record(conn: Any, day: dt.date) -> dict[str, Any]:
    """Earlier sessions' S/R battle grading: signal outcomes per family and the 3-candle verdict checks."""
    fam = {r[0]: {"n": r[1], "target": r[2], "stopped": r[3], "time": r[4], "r": float(r[5]), "sessions": r[6],
                  "hit_ci95": _wilson(r[2], r[1]), "trusted": r[1] >= 20}
           for r in conn.execute(
               "SELECT family, count(*), count(*) FILTER (WHERE result = 'TARGET_REACHED'), "
               "count(*) FILTER (WHERE result = 'CLOSED_BEYOND_INVALIDATION'), "
               "count(*) FILTER (WHERE result = 'TIME'), "
               "coalesce(sum(r_multiple), 0), count(DISTINCT session_date) FROM galadriel.sr_battle_signals "
               "WHERE session_date < %s AND result IS NOT NULL GROUP BY family", (day,))}  # fmt: skip
    chk = dict(conn.execute(
        "SELECT verdict_check->>'result', count(*) FROM galadriel.sr_battle_touches WHERE session_date < %s "
        "AND verdict_check ? 'result' GROUP BY 1", (day,)).fetchall())  # fmt: skip
    return {"by_family": fam, "verdicts": chk}


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def _battle_past(conn: Any, day: dt.date) -> list[dict[str, Any]]:
    """The S/R battle signals of EVERY earlier session (galadriel.sr_battle_signals), with their entry, stop, target,
    exit and exit warning read from the stored history, for the chart (owner 2026-12-18 11:40; all trading days kept
    for good, owner 2026-12-19 20:03)."""
    rows = conn.execute(
        "SELECT signal_id, family, direction, level_id, candle_ts, entry, invalidation, target, rr, score, state, "
        "result, r_multiple, history FROM galadriel.sr_battle_signals WHERE session_date < %s ORDER BY candle_ts",
        (day,)).fetchall()  # fmt: skip
    out = []
    for sid, fam, dirn, lid, ts, en, inv, tg, rr, sc, st, res, rm, hist in rows:
        h = list(hist or [])
        close = next((x for x in reversed(h) if x.get("state") in (
            "SETUP_EXPIRED", "SIGNAL_INVALIDATED", "SIGNAL_CLOSED")), None)  # fmt: skip
        warn = next((x for x in h if x.get("state") == "EXIT_WARNING"), None)
        out.append({
            "id": sid, "family": fam, "direction": dirn, "level_id": lid, "level": None,
            "t": ts.astimezone(IST).isoformat(), "entry": _num(en), "invalidation": _num(inv), "target": _num(tg),
            "rr": _num(rr),
            "score": _num(sc) or 0.0, "state": st, "result": res, "r_multiple": _num(rm), "history": h, "past": True,
            "exit": None if close is None else {"t": close.get("t"), "price": close.get("price"), "result": res},
            "warning": None if warn is None else {"t": warn.get("t"), "action": "CLOSE / TAKE PROFIT",
                                                  "why": [warn.get("why")], "price": warn.get("price"),
                                                  "open_gain_pts": None},
        })  # fmt: skip
    return out


def _noise_rule() -> dict[str, Any]:
    """The noise area's rule (agents/noise_area.py, the lab's choice if it passed, else the defaults), always read in
    NOISE mode: the battle engine has no access to MRTIE's early layer."""
    from agents.noise_area import load_entry_rules  # noqa: PLC0415

    return {**load_entry_rules(state_dir()), "entry": "NOISE"}


def _battle_day_ctx(hist: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """agents/daytype.context_from_days on the stored sessions (daily ATR, previous close, noise σ)."""
    from agents.daytype import context_from_days  # noqa: PLC0415  (pure function; agents builds on engine)

    days: dict[str, list[dict[str, Any]]] = {}
    for b in hist:
        if b.get("session") and b.get("c") is not None:
            days.setdefault(str(b["session"]), []).append({**b, "t": dt.datetime.fromisoformat(str(b["t"]))})
    from engine.ind.sr_battle import vol_slots  # noqa: PLC0415

    ctx = context_from_days([days[k] for k in sorted(days)], 14) if days else {}
    prev = days[sorted(days)[-1]] if days else []
    pdh = max((float(b["h"]) for b in prev if b.get("h") is not None), default=None)
    pdl = min((float(b["l"]) for b in prev if b.get("l") is not None), default=None)
    return {**ctx, "vol_slots": vol_slots(hist), "pdh": pdh, "pdl": pdl}


def _vol_history(conn: Any, day: dt.date) -> dict[str, list[float]]:
    """The IVP / VRP history (engine/opt/vol_history.py); empty on failure — the gates then fail closed, flagged."""
    try:
        return load_vol_history(conn, day)
    except Exception:
        log.exception("IV / VRP history unavailable: the IVP gate blocks new entries until it loads")
        return {}


def run(
    stop_at: dt.datetime | None = None, out: Path | None = None, day: dt.date | None = None, check_only: bool = False
) -> int:
    cfg = startup()
    out = out or live_view_path()
    today = day or dt.datetime.now(IST).date()
    session = recordings_dir() / today.isoformat()
    meta = None
    status_out = out.with_name("live_status.json")
    while meta is None:
        if (session / "data.galrec").exists():
            meta = _scan_meta(session / "data.galrec")
        if meta is None:
            now = dt.datetime.now(IST)
            # alive, waiting for the recording (the Fyers sign-in): the watchdog must not restart this
            ph = "PRE_OPEN" if now.time() < dt.time(9, 15) else "OPEN" if now.time() < dt.time(15, 30) else "CLOSED"
            wait = {"ts": now.isoformat(timespec="seconds"), "status": "WAITING", "phase": ph,
                    "desks": failed_desks("no recording yet today: waiting for the Fyers sign-in"),
                    "lag_sec": None, "backlog_sec": None, "recording_age_sec": None, "data_ts": None}  # fmt: skip
            _write(wait, status_out)
            if stop_at is not None and now >= stop_at:
                log.info("no recording today (no Fyers sign-in, or a holiday): nothing to show")
                return 0
            time.sleep(WAIT_SEC)
    t_open, t_close = _hours(meta)
    stop_at = stop_at or dt.datetime.combine(today, t_close, IST) + dt.timedelta(minutes=CLOSE_GRACE_MIN)
    from engine.plumbing.ob_archive import session_type_for  # noqa: PLC0415

    exp = (meta.get("options") or {}).get("expiry")
    stype = session_type_for(today, [dt.date.fromisoformat(str(exp))] if exp else [])
    fp = checkpoint.code_fingerprint(cfg)
    ck_path = out.with_name("live_checkpoint.pkl")
    lv = None if check_only else checkpoint.load(ck_path, cfg, fp)
    if isinstance(lv, LiveView) and lv.day == today and lv.session == session:
        # restart: resume from the newest checkpoint (≤ CHECKPOINT_SEC old) instead of replaying the day
        log.info("live view for %s resumed from its checkpoint: data to %s, %d records",
                 today, _iso(lv.last_ns) if lv.last_ns else "-", lv.records)  # fmt: skip
    else:
        lv = LiveView(cfg, session, meta, _static(cfg, today, t_open, t_close, stype))
        log.info("live view for %s (%s), catching up on the recording", today, stype)
    lv.simulate = check_only  # live: paper trading only, no simulated trades (owner 2026-12-14 10:29)
    if not check_only:
        lv.opps.items.clear()  # a checkpoint taken before this rule must not carry simulated trades into the view
    last_write = 0.0
    last_ck = time.monotonic()
    ck_child: int | None = None
    while dt.datetime.now(IST) < stop_at:
        fed = lv.poll()
        now = dt.datetime.now(IST)
        lag = None if not lv.last_ns else (now.timestamp() - lv.last_ns / 1e9)
        if time.monotonic() - last_write >= LIVE_VIEW_SEC:
            h = lv.health(now)
            st = {"ts": now.isoformat(timespec="seconds"), "data_ts": _iso(lv.last_ns) if lv.last_ns else None,
                  "records": lv.records, **h}  # fmt: skip
            # catching up after a restart: the dashboard keeps its last view, marked DATA UPDATE FAILED, instead
            # of replaying the morning as if it were live (owner 2026-12-04); building no view also catches up faster
            lv.max_frames = CATCHUP_FRAMES if h["status"] == "CATCHING_UP" else MAX_FRAMES
            if lv.last_ns and h["status"] != "CATCHING_UP":
                try:  # a display fault is logged and reported, never a crash (a crash replays the day)
                    _write(lv.payload(now, lag, h), out)
                except Exception as exc:
                    log.exception("live view payload failed; status still published")
                    st["error"] = repr(exc)[:200]
            _write(st, status_out)
            last_write = time.monotonic()
        ck_child = checkpoint.reap(ck_child)
        if ck_child is None and lv.last_ns and time.monotonic() - last_ck >= checkpoint.CHECKPOINT_SEC:
            ck_child = checkpoint.save_forked(lv, cfg, ck_path, fp)  # a forked copy writes it: no pause here
            last_ck = time.monotonic()
        if fed == 0:
            time.sleep(0.25)
    lv.drain()  # started after the close (or the last seconds): the whole recording, once
    end = dt.datetime.now(IST)
    h = lv.health(end)
    _write(lv.payload(end, None, h), out)
    _write({"ts": end.isoformat(timespec="seconds"), "data_ts": _iso(lv.last_ns) if lv.last_ns else None,
            "records": lv.records, **h}, status_out)  # fmt: skip
    log.info("session over: live view stopped (%d records)", lv.records)
    if check_only:  # live: no simulated trades are recorded (paper trading only)
        write_signals(today.isoformat(), list(lv.opps.items), "REPLAY")
    write_rejects(today.isoformat(), list(lv.opps.reject_log))
    log.info("opportunities %s: %s", today, json.dumps(lv.opps.summary()))
    log.info("book exclusions %s: %s", today, json.dumps(lv.strat.get("excluded") or {}))
    try:  # D / E refitted on every closed trade so far (shadow until the PAPER month ends)
        from engine.strat.learned import refit  # noqa: PLC0415

        doc = refit(today)
        log.info("learned layers refitted on %d trades", doc["trades"])
    except Exception:
        log.exception("refit of the learned layers failed")
    if check_only:  # smoke test: how long a restart takes to save / resume today's full state
        t0 = time.monotonic()
        probe = out.with_name(out.stem + ".ck")
        checkpoint.save_now(lv, cfg, probe, fp)
        t1 = time.monotonic()
        back = checkpoint.load(probe, cfg, fp)
        t2 = time.monotonic()
        log.info("checkpoint: %.1f MB, save %.2f s, load %.2f s, resumed records %s",
                 probe.stat().st_size / 1e6, t1 - t0, t2 - t1, getattr(back, "records", None))  # fmt: skip
    return 0


def main() -> int:
    """No arguments: the service. ``--check <YYYY-MM-DD> <out.json>``: build the final view of a finished
    recording once (drain + payload) and write it to ``out.json`` — a post-session smoke test."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stderr)
    if len(sys.argv) == 4 and sys.argv[1] == "--check":
        return run(stop_at=dt.datetime.now(IST), out=Path(sys.argv[3]), day=dt.date.fromisoformat(sys.argv[2]),
                   check_only=True)  # fmt: skip
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
