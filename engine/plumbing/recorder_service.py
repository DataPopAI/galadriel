"""The daily recorder process (BUILD_PLAN 4.4). Started by systemd before the open on weekdays.

    uv run python -m engine.plumbing.recorder_service

1. Wait for today's Fyers token (the owner signs in at https://trade.blemai.app/fyers/login).
2. Read the symbol master: near-month NIFTY future, NIFTY spot, India VIX, and the option strikes
   around the money for the nearest expiry — every symbol string read, none built.
3. Record TBT depth (raw), the data socket and the order socket until the session closes, with
   explicit gap markers, a health line every minute, and a manifest at the end.

Recording never places an order and never needs the dashboard; it runs every trading day from
Phase 4 on, because a session not recorded is lost for good.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from importlib.metadata import version
from pathlib import Path
from typing import Any

import requests
from fyers_apiv3 import fyersModel

from engine.plumbing.budget import RATE_LIMIT_CODES, Category, Priority, RateLimitGuard, chain_refresh_sec, data_budget
from engine.plumbing.candle_poller import CandlePoller
from engine.plumbing.chain_poller import ChainPoller
from engine.plumbing.clock import IST, ist_now
from engine.plumbing.feeds import DataFeed, OrderFeed, TbtFeed
from engine.plumbing.fyers_auth import AuthError, TokenRecord, TokenStore, auth_check, refresh_access
from engine.plumbing.monitors import ClockSync
from engine.plumbing.paths import recordings_dir, refresh_path, sdk_log_dir, state_dir, token_path
from engine.plumbing.recorder import Recorder
from engine.plumbing.supervisor import Backoff, GapTracker, MarketHours
from engine.plumbing.symbols import CM_URL, FO_URL, SymbolMaster, parse_master
from engine.plumbing.watchlist import LiveFlow, QuoteBoard, StockChainPoller, tbt_groups
from engine.plumbing.watchlist import resolve as resolve_watchlist
from shared.config import startup

log = logging.getLogger("galadriel.recorder")
UNDERLYING = "NIFTY"
VIX = "INDIAVIX"
CHAIN_SYMBOL = "NSE:NIFTY50-INDEX"  # options-chain-v3 takes the -INDEX underlying
POST_CLOSE_MIN = 10


def data_end(cfg: Any) -> dt.time:
    """Until when every input is fetched and stored (opt.DATA_END_TIME, 15:45; owner 2026-12-21 03:52)."""
    v = getattr(cfg.opt, "DATA_END_TIME", None)
    return v if isinstance(v, dt.time) else dt.time.fromisoformat(str(v or cfg.opt.CHAIN_POLL_WINDOW[1]))


def chain_window(cfg: Any) -> tuple[dt.time, dt.time]:
    """The option chain is polled from the session open until DATA_END_TIME (never before CHAIN_POLL_WINDOW's end)."""
    a, b = (dt.time.fromisoformat(str(x)) for x in cfg.opt.CHAIN_POLL_WINDOW)
    return a, max(b, data_end(cfg))


TOKEN_POLL_SEC = 20


def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["/usr/bin/git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            cwd=Path(__file__).resolve().parents[2],
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


class RecorderService:
    def __init__(self) -> None:
        self.cfg = startup()
        self.stop_flag = threading.Event()
        self.secret = os.environ.get("DASHBOARD_LOGIN_SECRET", "")
        self.log_dir = str(sdk_log_dir())
        self.budget = data_budget(self.cfg, state_dir() / "api_ledger")
        self.poller: ChainPoller | None = None
        self.candles: CandlePoller | None = None
        self.poll_lock = threading.Lock()  # the chain poller's thread and a Refresh never poll at once
        self.backfill_options: Any = None  # set by the candle poller: option legs' 1-minute OI from the open
        self.backfill_done = False  # once all legs are back-filled today, a refresh never repeats it
        self.spot_ltp: float | None = None  # newest spot LTP from the data socket (option depth re-centring)
        self.data_sink: Any = None
        self.opt_depth: OptionDepthFeeds | None = None  # ATM option TBT depth (FYERS Prime)
        self.tbt_watch: list[TbtFeed] = []  # the watchlist futures' depth connections (owner 2026-12-21)
        self.stock_chains: StockChainPoller | None = None
        self.watch: list[Any] = []
        self.watch_extra: list[Any] = []
        self.guard = RateLimitGuard(self.budget)
        self.clock_sync = ClockSync(
            int(self.cfg.system.CLOCK_DRIFT_WARN_MS),
            int(self.cfg.system.CLOCK_DRIFT_BLOCK_MS),
            int(self.cfg.exe.CLOCK_DRIFT_HALT_MS),
        )

    # -- steps ---------------------------------------------------------------------------------

    def wait_for_token(self, deadline: dt.time) -> TokenRecord:
        store = TokenStore(token_path(), self.secret)
        announced = False
        refused_for: int | None = None  # issued_at of the record whose refresh Fyers refused (never retried)
        while not self.stop_flag.is_set():
            rec = store.load()
            refused_for = self._try_refresh(store, rec, refused_for)
            rec = store.load()
            try:
                name = auth_check(rec, time.time_ns(), log_dir=self.log_dir)
                assert rec is not None
                log.info("Fyers token valid for %s (issued %s)", name, rec.issued_date_ist)
                return rec
            except AuthError as exc:
                if not announced:
                    log.warning("waiting for today's Fyers sign-in: %s", exc)
                    announced = True
            if ist_now().time() >= deadline:
                raise AuthError("no valid Fyers token before the session closed")
            self.stop_flag.wait(TOKEN_POLL_SEC)
        raise AuthError("stopped while waiting for a token")

    def _try_refresh(self, store: TokenStore, rec: TokenRecord | None, refused_for: int | None) -> int | None:
        """After 06:30, an expired access token is renewed from the 15-day refresh token with the owner's
        FYERS_PIN, so the feeds start before the pre-open without a morning sign-in. A refusal is logged
        once and not retried for that record (a wrong PIN must not be hammered)."""
        pin, secret = os.environ.get("FYERS_PIN"), os.environ.get("FYERS_SECRET_ID")
        if rec is None or not rec.refresh_token or not pin or not secret:
            return refused_for
        if refused_for == rec.issued_at_ns or dt.datetime.now(IST) < rec.expires_at:
            return refused_for
        try:
            new = refresh_access(rec, secret, pin)
        except AuthError as exc:
            log.error("Fyers token refresh refused, not retried (sign in at /fyers/login): %s", exc)
            return rec.issued_at_ns
        store.save(new)
        log.info("Fyers access token renewed from the refresh token (valid to %s; refresh token to %s)",
                 new.expires_at, new.refresh_expires_at)  # fmt: skip
        return refused_for

    def load_master(self) -> SymbolMaster:
        insts = []
        for url in (FO_URL, CM_URL):
            r = requests.get(url, timeout=60)
            r.raise_for_status()
            insts += parse_master(r.text)
        return SymbolMaster(insts)

    def reference_price(self, rec: TokenRecord, ticker: str) -> float | None:
        if not self.budget.try_acquire(Category.DATA, Priority.QUOTES, time.monotonic()):
            return None
        model = fyersModel.FyersModel(
            client_id=rec.app_id, token=rec.access_token, is_async=False, log_path=self.log_dir
        )
        resp = model.quotes({"symbols": ticker})
        if isinstance(resp, dict) and resp.get("code") in RATE_LIMIT_CODES:
            log.error("quotes: %s", self.guard.on_http_429())
            return None
        try:
            return float(resp["d"][0]["v"]["lp"])
        except (KeyError, IndexError, TypeError, ValueError):
            log.warning("quotes: no price in %s", str(resp)[:200])
            return None

    # -- main ------------------------------------------------------------------------------------

    def run(self) -> int:
        today = ist_now().date()
        master = self.load_master()
        fut = master.near_future(UNDERLYING, today)
        hours = MarketHours.from_master(fut.trading_session)
        log.info("session hours %s-%s from the symbol master (%s)", hours.open, hours.close, fut.ticker)
        rec = self.wait_for_token(hours.close)
        spot = master.index(UNDERLYING)
        vix = master.index(VIX)
        ref = self.reference_price(rec, fut.ticker)
        options: list[str] = []
        expiries = master.option_expiries(UNDERLYING, today)
        plan = str(self.cfg.system.FYERS_PLAN)
        n_side = int(self.cfg.system.DATA_SOCKET_OPTION_STRIKES[plan])
        n_exp = int(self.cfg.system.DATA_SOCKET_OPTION_EXPIRIES[plan])
        if ref is not None and expiries:
            for exp in expiries[:n_exp]:
                options += [i.ticker for i in master.options_around(UNDERLYING, exp, ref, n_side)]
        log.info("data socket: %d option legs (%s plan: %d strikes each side, %d expiries)",
                 len(options), plan, n_side, n_exp)  # fmt: skip
        # the swing watchlist (owner 2026-12-21 13:55): each stock's future and cash line on the data socket
        self.watch = watch = resolve_watchlist(master, list(getattr(self.cfg.system, "WATCHLIST", []) or []), today)
        log.info("watchlist: %d stocks (%s)", len(watch), ", ".join(i.name for i in watch))
        # Tier B (owner 2026-12-23): no TBT depth — data socket, quotes and option chains only
        names_a = {i.name for i in watch}
        extra_names = [
            n for n in getattr(self.cfg.system, "WATCHLIST_EXTRA", []) or [] if str(n).upper() not in names_a
        ]
        self.watch_extra = extra = resolve_watchlist(master, extra_names, today)
        log.info("watchlist tier B: %d stocks (%s)", len(extra), ", ".join(i.name for i in extra))
        data_symbols = list(dict.fromkeys([fut.ticker, spot.ticker, vix.ticker, *options,
                                           *(x for i in (*watch, *extra) for x in (i.fut, i.eq) if x)]))  # fmt: skip

        recorder = Recorder(recordings_dir(), today.isoformat())
        meta: dict[str, Any] = {
            "session_date": today.isoformat(),
            "started_ist": ist_now().isoformat(),
            "commit": _git_commit(),
            "config_hash": self.cfg.config_hash,
            "fyers_apiv3": version("fyers-apiv3"),
            "app_profile": rec.profile,
            "future": {
                "ticker": fut.ticker,
                "lot_size": fut.lot_size,
                "tick": fut.tick_size,
                "expiry": fut.expiry,
                "trading_session": fut.trading_session,
            },
            "spot": spot.ticker,
            "vix": vix.ticker,
            "options": {
                "expiry": expiries[0] if expiries else None,
                "expiries": expiries[:n_exp],
                "ref_price": ref,
                "tickers": options,
            },
            "hours": [hours.open.isoformat(), hours.close.isoformat()],
            "watchlist": [{**i.meta(), "tier": "A"} for i in watch] + [{**i.meta(), "tier": "B"} for i in extra],
        }
        for stream in ("tbt", "data", "order", "chain", "chain_sw"):
            recorder.meta(stream, time.time_ns(), meta)

        def event(stream: str) -> Any:
            def on_event(kind: str, detail: str) -> None:
                log.info("%s %s %s", stream, kind, detail)
                recorder.meta(stream, time.time_ns(), {"event": kind, "detail": detail})

            return on_event

        def on_tbt(local_ns: int, exch_ns: int, raw: bytes) -> None:
            recorder.raw("tbt", local_ns, exch_ns, raw)
            if exch_ns:
                self.clock_sync.observe(exch_ns, local_ns)

        # Prime: 15 TBT symbols on 3 connections × 5 — the watchlist futures, the Nifty future only in a free slot
        groups = tbt_groups(fut.ticker, watch)
        tbt = TbtFeed(rec.socket_token, groups[0], on_tbt, event("tbt"))
        self.tbt_watch = tbt_watch = [
            TbtFeed(rec.socket_token, g, on_tbt, event("tbt"), channel=str(k + 2)) for k, g in enumerate(groups[1:])
        ]
        log.info("TBT depth: %s", " | ".join(",".join(g) for g in groups))

        quotes = QuoteBoard(
            [*watch, *extra], state_dir() / "swing" / "quotes.json", bar_names=[i.name for i in watch]
        )  # the VWAP signal's live minutes: Tier A
        flow = LiveFlow([*watch, *extra], state_dir() / "swing" / "flow_live.json", hours.open, hours.close)

        def data_sink(local_ns: int, exch_ns: int, msg: Any) -> None:
            recorder.json("data", local_ns, exch_ns, msg)
            quotes.update(msg)
            try:
                flow.update(msg, local_ns)
            except Exception:  # the recording never stops for the chart's flow
                log.exception("live flow")
            if isinstance(msg, dict) and msg.get("symbol") == spot.ticker and msg.get("ltp"):
                self.spot_ltp = float(msg["ltp"])

        self.data_sink = data_sink
        data = DataFeed(rec.socket_token, data_symbols, data_sink, event("data"), self.log_dir)
        n_tbt_opt = int(self.cfg.system.TBT_OPTION_STRIKES[plan])
        trade_exp = next((e for e in expiries if (e - today).days >= int(self.cfg.opt.MIN_DTE)), None)
        self.opt_depth = optd = OptionDepthFeeds(
            rec.socket_token, master, trade_exp, n_tbt_opt, float(self.cfg.system.TBT_OPTION_RECENTER_SEC),
            lambda a, b, r: recorder.raw("tbt_opt", a, b, r), event("tbt_opt"),
        )  # fmt: skip
        order = OrderFeed(
            rec.socket_token, lambda a, b, m: recorder.json("order", a, b, m), event("order"), self.log_dir
        )
        stale = float(self.cfg.ob.STALE_MS) / 1000.0
        gaps = {
            "tbt": GapTracker("tbt", stale, lambda s, st, why: recorder.gap(s, time.time_ns(), st, why)),
            "data": GapTracker("data", stale, lambda s, st, why: recorder.gap(s, time.time_ns(), st, why)),
        }
        backoff = Backoff()
        tbt.start()
        for f in tbt_watch:
            f.start()
        data.start()
        order.start()
        chain_thread = self._start_chain_poller(rec, recorder, today)
        stock_chains = self._start_stock_chains(rec, recorder, watch, extra)
        candle_thread = self._start_candle_poller(rec, recorder, today, fut.ticker, hours)

        # record until DATA_END_TIME (15:45, owner 2026-12-21 03:52) or the close + POST_CLOSE_MIN, whichever is later
        end = max(dt_combine(today, hours.close) + POST_CLOSE_MIN * 60, dt_combine(today, data_end(self.cfg)) + 120)
        last_health = 0.0
        req = refresh_path("request")
        seen_req = _mtime(req)  # a Refresh asked before this process started is not repeated
        try:
            while not self.stop_flag.is_set() and time.time() < end:
                m = _mtime(req)
                if m and m != seen_req:
                    seen_req = m
                    data, chain_thread, candle_thread = self._refresh(
                        rec, recorder, today, hours, tbt, data, data_symbols, event, chain_thread, candle_thread
                    )
                now_m = time.monotonic()
                market_open = hours.is_open(ist_now().time())
                for name, feed in (("tbt", tbt), ("data", data)):
                    silent = None if feed.stats.last_msg_mono is None else now_m - feed.stats.last_msg_mono
                    in_gap = gaps[name].check(market_open, silent, feed.stats.connected)
                    if name == "tbt":
                        if in_gap:
                            backoff.schedule(now_m)
                            if backoff.due(now_m):
                                log.warning("tbt silent/disconnected in session: reconnecting")
                                tbt.restart()
                        else:
                            backoff.reset()
                if self.spot_ltp is not None:
                    optd.ensure(self.spot_ltp, now_m)
                if market_open:
                    optd.heal(now_m, max(30.0, stale * 4))
                    heal_feeds(tbt_watch, now_m, max(30.0, stale * 4), "watchlist depth")
                recorder.flush()
                if now_m - last_health >= 60:
                    last_health = now_m
                    recorder.json("health", time.time_ns(), 0, self._health(tbt, data, order, gaps))
                self.stop_flag.wait(1.0)
        finally:
            feeds: list[Any] = [tbt, *tbt_watch, data, order, *optd.feeds]
            for fd in feeds:
                _bounded_stop(fd, STOP_TIMEOUT_SEC)
            if stock_chains is not None:
                stock_chains.stop.set()
            chain_thread.join(timeout=15)
            candle_thread.join(timeout=15)
            summary = recorder.close()
            manifest: dict[str, Any] = {
                **meta,
                "ended_ist": ist_now().isoformat(),
                "streams": summary,
                "gaps": {k: g.gaps for k, g in gaps.items()},
                "book_resync_pending": sorted(tbt.resync_pending.union(*(f.resync_pending for f in tbt_watch))),
                "stock_chains": None if stock_chains is None else stock_chains.stats,
                "clock_drift_ms": self.clock_sync.drift_ms,
                "chain": None if self.poller is None else {**self.poller.stats, "stopped": self.poller.stopped},
            }
            (recorder.dir / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str))
            log.info("recording closed: %s", json.dumps(summary))
        return 0

    def _refresh(  # noqa: PLR0917
        self, rec: TokenRecord, recorder: Recorder, today: dt.date, hours: Any, tbt: TbtFeed, data: DataFeed,
        data_symbols: list[str], event: Any, chain_thread: threading.Thread, candle_thread: threading.Thread,
    ) -> tuple[DataFeed, threading.Thread, threading.Thread]:  # fmt: skip
        """The dashboard's Refresh (owner 2026-12-04): continue fetching and fetch what was missed.
        Here (fast): reconnect a silent or closed depth / data socket; restart a chain or candle poller whose
        thread ended early (auth error, crash) with the current token. In a background thread (API calls):
        poll the chain now, re-fetch today's 1-minute futures candles (every missed minute) and the option legs'
        1-minute OI history from the open. Option-chain snapshots themselves cannot be fetched for past
        minutes (Fyers has no chain history): those gaps stay, reported."""
        stale = float(self.cfg.ob.STALE_MS) / 1000.0
        now_m = time.monotonic()
        actions: list[str] = []
        a, b = chain_window(self.cfg)
        in_window = a <= ist_now().time() < b
        silent = None if tbt.stats.last_msg_mono is None else now_m - tbt.stats.last_msg_mono
        if hours.is_open(ist_now().time()) and (not tbt.stats.connected or silent is None or silent > stale):
            tbt.restart()
            actions.append("depth socket reconnected")
        silent = None if data.stats.last_msg_mono is None else now_m - data.stats.last_msg_mono
        if hours.is_open(ist_now().time()) and (not data.stats.connected or silent is None or silent > stale):
            _bounded_stop(data, STOP_TIMEOUT_SEC)
            data = DataFeed(rec.socket_token, data_symbols, self.data_sink, event("data"), self.log_dir)
            data.start()
            actions.append("data socket reconnected")
        cur = TokenStore(token_path(), self.secret).load() or rec
        if in_window and not chain_thread.is_alive():
            chain_thread = self._start_chain_poller(cur, recorder, today)
            actions.append("chain poller restarted")
        if ist_now().time() < max(hours.close, data_end(self.cfg)) and not candle_thread.is_alive():
            candle_thread = self._start_candle_poller(cur, recorder, today, recorder_ticker(data_symbols), hours)
            actions.append("candle poller restarted")

        def fetch_missed() -> None:
            done = list(actions)
            try:
                if in_window and self.poller is not None and not self.poller.stopped:
                    with self.poll_lock:
                        self.poller.step(today, time.monotonic())
                    done.append("option chain polled now")
                if self.candles is not None and not self.candles.stopped:
                    self.candles.step(today, time.monotonic())
                    done.append("today's 1-minute futures candles re-fetched (fills missed minutes)")
                if self.backfill_options is not None and not self.backfill_done:
                    n = self.backfill_options()
                    done.append(f"option OI history from the open fetched for {n} legs")
                elif self.backfill_done:
                    done.append("option OI history already back-filled today (not repeated)")
            except Exception as exc:  # a refresh never breaks the recorder
                done.append(f"error: {exc!r}"[:200])
            done.append("chain snapshots of missed minutes cannot be fetched (no chain history at Fyers)")
            recorder.meta("data", time.time_ns(), {"event": "REFRESH", "detail": "; ".join(done)})
            _write_json(refresh_path("recorder"), {"ts": ist_now().isoformat(timespec="seconds"), "actions": done})
            log.info("refresh: %s", "; ".join(done))

        threading.Thread(target=fetch_missed, name="refresh", daemon=True).start()
        return data, chain_thread, candle_thread

    def _health(self, tbt: TbtFeed, data: DataFeed, order: OrderFeed, gaps: dict[str, GapTracker]) -> dict[str, Any]:
        return {
            "ts_ist": ist_now().isoformat(),
            "tbt": {
                "connected": tbt.stats.connected,
                "msgs": tbt.stats.messages,
                "reconnects": tbt.stats.connects,
                "resync_pending": sorted(tbt.resync_pending),
            },
            "data": {"connected": data.stats.connected, "msgs": data.stats.messages},
            "tbt_opt": None if self.opt_depth is None else self.opt_depth.health(),
            "tbt_watch": [
                {
                    "tickers": list(f.tickers),
                    "connected": f.stats.connected,
                    "msgs": f.stats.messages,
                    "reconnects": f.stats.connects,
                    "resync_pending": sorted(f.resync_pending),
                }
                for f in self.tbt_watch
            ],
            "stock_chains": None if self.stock_chains is None else dict(self.stock_chains.stats),
            "order": {"connected": order.stats.connected, "msgs": order.stats.messages},
            "gaps_open": {k: g.in_gap for k, g in gaps.items()},
            "clock": {
                "drift_ms": self.clock_sync.drift_ms,
                "feed_latency_ms": self.clock_sync.feed_latency_ms,
                "state": self.clock_sync.state().value,
            },
            "budget": {
                "sent": self.budget.sent[Category.DATA],
                "refused": self.budget.refused[Category.DATA],
                **self.budget.health(Category.DATA, time.monotonic()),
                "chain_skipped_5m": None if self.poller is None else self.poller.skipped_recent(time.monotonic()),
                "rate_limit_breaches": self.guard.breaches,
            },
            "chain": None if self.poller is None else dict(self.poller.stats),
            "candles": None if self.candles is None else dict(self.candles.stats),
        }

    def _start_stock_chains(
        self, rec: TokenRecord, recorder: Recorder, watch: list[Any], extra: list[Any] | None = None,
    ) -> StockChainPoller | None:  # fmt: skip
        """The watchlist stocks' option chains, round robin (engine/plumbing/watchlist.py): Tier A every
        WATCHLIST_CHAIN_SEC, Tier B (WATCHLIST_EXTRA) every WATCHLIST_CHAIN_SEC_EXTRA."""
        if not watch and not extra:
            self.stock_chains = None
            return None
        model = fyersModel.FyersModel(client_id=rec.app_id, token=rec.access_token, is_async=False,
                                      log_path=self.log_dir)  # fmt: skip
        n = int(getattr(self.cfg.system, "WATCHLIST_CHAIN_STRIKES", 10))
        a, b = chain_window(self.cfg)

        def fetch(sym: str, ts: str) -> Any:
            return model.optionchain({"symbol": sym, "strikecount": n, "timestamp": ts, "greeks": "1"})

        self.stock_chains = p = StockChainPoller(
            watch, fetch, lambda: self.budget.try_acquire(Category.DATA, Priority.CHAIN, time.monotonic()),
            lambda ns, obj: _record_stock_chain(recorder, ns, obj),
            float(getattr(self.cfg.system, "WATCHLIST_CHAIN_SEC", 60)), lambda: a <= ist_now().time() < b,
            extra=extra or [], extra_every_sec=float(getattr(self.cfg.system, "WATCHLIST_CHAIN_SEC_EXTRA", 60)),
        )  # fmt: skip
        p.start()
        return p

    def _start_candle_poller(
        self, rec: TokenRecord, recorder: Recorder, today: dt.date, ticker: str, hours: Any
    ) -> threading.Thread:
        """Exchange 1-minute candles every minute (engine/plumbing/candle_poller.py)."""
        return _start_candle_poller_impl(self, rec, recorder, today, ticker, hours)

    def _start_chain_poller(self, rec: TokenRecord, recorder: Recorder, today: dt.date) -> threading.Thread:
        """Poll the option chain every CHAIN_REFRESH_SEC inside CHAIN_POLL_WINDOW (Options §2.4)."""
        opt = self.cfg.opt
        model = fyersModel.FyersModel(
            client_id=rec.app_id, token=rec.access_token, is_async=False, log_path=self.log_dir
        )
        count = int(opt.STRIKE_COUNT)

        def fetch(epoch: str | None) -> Any:
            return model.optionchain(
                {"symbol": CHAIN_SYMBOL, "strikecount": count, "timestamp": epoch or "", "greeks": "1"}
            )

        refresh = float(chain_refresh_sec(str(self.cfg.system.FYERS_PLAN), opt.CHAIN_REFRESH_SEC))
        self.poller = ChainPoller(
            fetch,
            lambda ns, obj: recorder.json("chain", ns, 0, obj),
            self.budget,
            refresh,
            int(opt.CHAIN_SECONDARY_EVERY),
            int(opt.MIN_DTE),
            self.guard.on_http_429,
            int(opt.CHAIN_MONTHLY_EVERY),
        )
        a, b = chain_window(self.cfg)

        def loop() -> None:
            assert self.poller is not None
            while not self.stop_flag.is_set():
                t = ist_now().time()
                if t >= b or self.poller.stopped:
                    if self.poller.stopped:
                        log.error("chain poller stopped: %s", self.poller.stopped)
                    return
                if t >= a:
                    try:
                        with self.poll_lock:
                            self.poller.step(today, time.monotonic())
                    except Exception as exc:  # a failed poll is skipped and counted, never fatal to the recorder
                        self.poller.stats["errors"] += 1
                        log.warning("chain poll: %r", exc)
                self.stop_flag.wait(refresh)

        th = threading.Thread(target=loop, name="chain-poller", daemon=True)
        th.start()
        return th


CHAIN_RECORD_SEC = 14  # every poll is recorded (Tier A every 15 s, Tier B every 30 s; owner 2026-12-23 11:32)
CHAIN_HIST_SEC = 300  # the intraday OI history kept per expiry: one sample per 5 minutes …
CHAIN_HIST_KEEP = 90  # … for the whole session (7.5 hours)
_chain_rec_last: dict[tuple[str, int], int] = {}


def _record_stock_chain(recorder: Recorder, ns: int, obj: Mapping[str, Any]) -> None:
    """Real-time option tracking (owner 2026-12-21 20:57). Each poll updates ``<state>/swing/chain_<NAME>.json`` —
    per expiry the latest parsed chain and an intraday history of every strike's call / put OI (one sample per
    CHAIN_HIST_SEC), from which the dashboard and the swing levels read OI changes as they happen. The recording
    gets the parsed (compact) chain at most every CHAIN_RECORD_SEC per expiry; raw responses only when unparsable."""
    from engine.plumbing.swing_store import chain_snapshot  # noqa: PLC0415

    name = str(obj.get("underlying"))
    idx = int(obj.get("expiry_index") or 0)
    resp = obj.get("resp")
    if not isinstance(resp, Mapping) or resp.get("s") != "ok":
        recorder.json("chain_sw", ns, 0, obj)
        return
    exp, spot, _summary, strikes = chain_snapshot(resp, obj.get("expiry"))
    exp_s = None if exp is None else exp.strftime("%d-%m-%Y")
    compact = {"underlying": name, "symbol": obj.get("symbol"), "expiry": exp_s, "expiry_index": idx, "spot": spot,
               "strikes": strikes}  # fmt: skip
    key = (name, idx)
    if ns - _chain_rec_last.get(key, 0) >= CHAIN_RECORD_SEC * 1_000_000_000:
        _chain_rec_last[key] = ns
        recorder.json("chain_sw", ns, 0, compact)
    try:
        d = state_dir() / "swing"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"chain_{name}.json"
        try:
            cur = json.loads(p.read_text())
        except (OSError, ValueError):
            cur = {}
        exps = cur.get("expiries") if isinstance(cur.get("expiries"), dict) else {}
        prev_e = exps.get(str(idx))
        prev: dict[str, Any] = prev_e if isinstance(prev_e, dict) else {}
        hist = list(prev.get("hist") or []) if prev.get("expiry") == exp_s else []
        today = time.strftime("%Y-%m-%d", time.localtime(ns / 1e9))
        hist = [h for h in hist if time.strftime("%Y-%m-%d", time.localtime(h[0] / 1e9)) == today]
        if not hist or ns - int(hist[-1][0]) >= CHAIN_HIST_SEC * 1_000_000_000:
            hist.append([ns, {str(k["strike"]): [k.get("ce_oi") or 0, k.get("pe_oi") or 0] for k in strikes}])
            hist = hist[-CHAIN_HIST_KEEP:]
        exps[str(idx)] = {"ns": ns, "expiry": exp_s, "spot": spot, "strikes": strikes, "hist": hist}
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"underlying": name, "expiries": exps}, default=str))
        tmp.replace(p)
    except OSError:
        log.debug("latest stock chain not written", exc_info=True)


def heal_feeds(feeds: list[TbtFeed], now_m: float, silent_max: float, what: str) -> None:
    """Reconnect a depth socket that has gone silent in session (one restart per silent window)."""
    for f in feeds:
        silent = None if f.stats.last_msg_mono is None else now_m - f.stats.last_msg_mono
        if silent is None:
            f.stats.last_msg_mono = now_m  # first look: start its silence clock
            continue
        if silent > silent_max:
            log.warning("%s socket silent: reconnecting %s", what, list(f.tickers))
            f.restart()
            f.stats.last_msg_mono = now_m


class OptionDepthFeeds:
    """TBT depth of the trade expiry's at-the-money options (FYERS Prime: 3 connections × 5 symbols; the
    futures hold connection 1). The ``n`` strikes nearest spot: CE on one connection, PE on another, recorded
    raw to ``tbt_opt``. Re-centred on spot at most every ``recenter_sec`` when the nearest strike changes."""

    def __init__(  # noqa: PLR0917
        self, token: str, master: Any, expiry: dt.date | None, n: int, recenter_sec: float,
        on_raw: Any, on_event: Any,
    ) -> None:  # fmt: skip
        self.token, self.master, self.expiry, self.n = token, master, expiry, n
        self.recenter_sec, self.on_raw, self.on_event = recenter_sec, on_raw, on_event
        self.feeds: list[TbtFeed] = []
        self.center: float | None = None
        self.tickers: list[str] = []
        self.last_change = -1e18  # the first centre waits for the spot LTP (ATM is a spot strike)
        self.recenters = 0

    def pick(self, price: float) -> tuple[float, list[str], list[str]]:
        legs = self.master.options_around(UNDERLYING, self.expiry, price, self.n)
        strikes = sorted({i.strike for i in legs}, key=lambda k: (abs(k - price), k))[: self.n]
        ce = [i.ticker for i in legs if i.kind == "CE" and i.strike in strikes]
        pe = [i.ticker for i in legs if i.kind == "PE" and i.strike in strikes]
        return min(strikes, key=lambda k: abs(k - price)), ce, pe

    def ensure(self, price: float, now_m: float) -> None:
        if self.n <= 0 or self.expiry is None:
            return
        try:
            atm, ce, pe = self.pick(price)
        except Exception as exc:  # no strikes in the master: no option depth, never fatal
            log.warning("option depth: %r", exc)
            self.n = 0
            return
        if atm == self.center or now_m - self.last_change < self.recenter_sec:
            return
        for f in self.feeds:
            _bounded_stop(f, STOP_TIMEOUT_SEC)
        # announced before the sockets open: the live view keeps only these books, and must not drop the
        # snapshot that is each new socket's first frame
        self.on_event("SUBSCRIBED", f"ATM {atm:g} {self.expiry}: {', '.join(ce + pe)}")
        self.feeds = [
            TbtFeed(self.token, syms, self.on_raw, self.on_event, channel=ch)
            for ch, syms in (("2", ce), ("3", pe))
            if syms
        ]
        for f in self.feeds:
            f.start()
        self.center, self.tickers, self.last_change = atm, ce + pe, now_m
        self.recenters += 1

    def heal(self, now_m: float, silent_max: float) -> None:
        for f in self.feeds:
            silent = None if f.stats.last_msg_mono is None else now_m - f.stats.last_msg_mono
            if (silent is None and now_m - self.last_change > silent_max) or (silent or 0) > silent_max:
                log.warning("option depth socket silent: reconnecting %s", f.tickers)
                f.restart()
                f.stats.last_msg_mono = now_m  # one restart per silent window

    def health(self) -> dict[str, Any]:
        return {
            "strikes": self.n,  # 0: off by configuration (TBT_OPTION_STRIKES; Prime's slots go to the watchlist)
            "expiry": None if self.expiry is None else self.expiry.isoformat(),
            "atm": self.center,
            "tickers": self.tickers,
            "connected": [f.stats.connected for f in self.feeds],
            "msgs": sum(f.stats.messages for f in self.feeds),
            "recenters": self.recenters,
        }


CANDLE_LAG_SEC = 4.0  # after a minute closes, before asking for it (the candle is final on the exchange)


def _start_candle_poller_impl(svc: Any, rec: TokenRecord, recorder: Recorder, today: dt.date, ticker: str,  # noqa: PLR0917
                              hours: Any) -> threading.Thread:  # fmt: skip
    model = fyersModel.FyersModel(client_id=rec.app_id, token=rec.access_token, is_async=False, log_path=svc.log_dir)

    def fetch(day: dt.date) -> Any:
        # oi_flag: the futures' open interest per minute (price × OI buildup, engine/opt/buildup.py)
        return model.history({"symbol": ticker, "resolution": "1", "date_format": "1", "oi_flag": "1",
                              "range_from": day.isoformat(), "range_to": day.isoformat()})  # fmt: skip

    svc.candles = CandlePoller(fetch, lambda ns, obj: recorder.json("candles", ns, 0, obj), svc.budget,
                               svc.guard.on_http_429)  # fmt: skip
    t_open = dt_combine(today, hours.open)
    t_end = max(dt_combine(today, hours.close), dt_combine(today, data_end(svc.cfg))) + 120

    late = time.time() > t_open + 60  # started after the open (sign-in after 09:15): back-fill option OI
    backfilled = False

    backfill_lock = threading.Lock()

    def backfill_options() -> int:
        """Late start (and the dashboard's Refresh): one 1-minute history request (with OI) per leg of the
        first trade-expiry chain, recorded in ``option_candles`` — the ΔOI window and OI age then reach back to
        the open. Returns the legs fetched."""
        if not backfill_lock.acquire(blocking=False):  # one back-fill at a time (late start vs refresh)
            return 0
        try:
            return _backfill()
        finally:
            backfill_lock.release()

    def _backfill() -> int:
        syms = list(svc.poller.primary_symbols) if svc.poller is not None else []
        n = 0
        for sym in syms:
            waited = 0.0
            while not svc.budget.try_acquire(Category.DATA, Priority.HISTORY, time.monotonic()):
                if svc.stop_flag.wait(0.5) or waited > 60:
                    return n
                waited += 0.5
            try:
                resp = model.history({"symbol": sym, "resolution": "1", "date_format": "1", "oi_flag": "1",
                                      "range_from": today.isoformat(), "range_to": today.isoformat()})  # fmt: skip
            except Exception as exc:  # one leg missing is reported, never fatal
                log.warning("option OI backfill %s: %r", sym, exc)
                continue
            recorder.json("option_candles", time.time_ns(), 0, {"symbol": sym, "resp": resp})
            n += 1
        log.info("option OI back-filled for %d legs from the open", n)
        svc.backfill_done = bool(syms) and n == len(syms)
        return n

    svc.backfill_options = backfill_options

    def loop() -> None:
        nonlocal backfilled
        poller = svc.candles
        first = True
        while not svc.stop_flag.is_set():
            now = time.time()
            if now >= t_end + 60 or poller.stopped:
                if poller.stopped:
                    log.error("candle poller stopped: %s", poller.stopped)
                return
            if now >= t_open + 60 and (first or now <= t_end + 60):
                try:
                    poller.step(today, time.monotonic())
                    first = False
                except Exception as exc:  # a failed poll is skipped and counted, never fatal to the recorder
                    poller.stats["errors"] += 1
                    log.warning("candle poll: %r", exc)
            if late and not backfilled and svc.poller is not None and svc.poller.primary_symbols:
                backfilled = True
                try:
                    backfill_options()
                except Exception as exc:
                    log.warning("option OI backfill: %r", exc)
            nxt = (int(time.time() // 60) + 1) * 60 + CANDLE_LAG_SEC
            svc.stop_flag.wait(max(1.0, nxt - time.time()))

    th = threading.Thread(target=loop, name="candle-poller", daemon=True)
    th.start()
    return th


STOP_TIMEOUT_SEC = 10.0


def _bounded_stop(feed: Any, timeout: float) -> bool:
    """Stop a feed without letting it hang the close: the Fyers SDK's ``close_connection`` can block on a
    thread join (2026-12-02: the order socket held the recorder open after 15:50, so no manifest was
    written). The stop runs in a daemon thread; past ``timeout`` it is abandoned and logged."""
    name = type(feed).__name__

    def go() -> None:
        try:
            feed.stop()
        except Exception as exc:
            log.warning("stop %s: %r", name, exc)

    th = threading.Thread(target=go, name=f"stop-{name}", daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        log.warning("stop %s: still blocked after %.0f s; abandoned so the manifest is written", name, timeout)
        return False
    return True


def _mtime(p: Path) -> int:
    try:
        return p.stat().st_mtime_ns
    except OSError:
        return 0


def _write_json(p: Path, obj: Any) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, default=str))
    os.chmod(tmp, 0o644)
    os.replace(tmp, p)


def recorder_ticker(data_symbols: list[str]) -> str:
    """The futures ticker: the first data-socket symbol (run() subscribes fut, spot, VIX, options in order)."""
    return data_symbols[0]


def dt_combine(day: dt.date, t: dt.time) -> float:
    return dt.datetime.combine(day, t, tzinfo=IST).timestamp()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stdout)
    svc = RecorderService()
    signal.signal(signal.SIGTERM, lambda *_: svc.stop_flag.set())
    signal.signal(signal.SIGINT, lambda *_: svc.stop_flag.set())
    try:
        return svc.run()
    except AuthError as exc:
        log.error("not recording: %s", exc)
        return 3


if __name__ == "__main__":
    code = main()
    logging.shutdown()
    sys.stdout.flush()
    # The manifest is on disk by now; a socket thread the SDK left non-daemon must not keep the process
    # alive past the session (that is what blocked the 2026-12-02 close), so exit hard.
    os._exit(code)
