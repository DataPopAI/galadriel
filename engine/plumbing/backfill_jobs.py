"""Backfill job runner (BUILD_PLAN 5.2, 5.4). Invoked by ``tools/backfill.py``; see backfill.py for the rules.

Writes through the engine role (ENGINE_DSN). Refuses to run 09:00–15:45 IST so it never competes with
the live session for the Data-API budget.
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import logging
import os
import time
from collections.abc import Callable
from typing import Any

import psycopg
import requests
from fyers_apiv3 import fyersModel
from psycopg.types.json import Jsonb

from engine.core import implied_vol
from engine.plumbing.backfill import (
    CALC_VERSION,
    IV_CALC_VERSION,
    UNDERLYING,
    VIX,
    expiry_for,
    minutes_to_expiry,
    parity_iv,
    parse_option,
    rfr_series,
    snapshot_ts,
)
from engine.plumbing.budget import RateLimitGuard, data_budget
from engine.plumbing.clock import IST, ist_now
from engine.plumbing.fyers_auth import TokenStore, auth_check
from engine.plumbing.history import Candle, HistoryClient, HistoryError
from engine.plumbing.paths import cache_dir, sdk_log_dir, state_dir, token_path
from engine.plumbing.symbols import FO_URL, SymbolMaster, parse_master
from shared.config import startup

log = logging.getLogger("galadriel.backfill")
JOBS = ("daily", "spot_1m", "futures_1m", "rfr", "iv", "greeks", "assumptions")


def _market_window() -> str | None:
    """Backfill stops before 08:45 IST on weekdays: the recorder starts at 08:50 and the Data budget is the session's."""
    now = ist_now()
    if now.weekday() < 5 and dt.time(8, 45) <= now.time() < dt.time(15, 45):
        return "market window 08:45-15:45 IST"
    return None


DAILY_SQL = (
    "INSERT INTO galadriel.candles_daily (symbol, trade_date, instrument, open, high, low, close, volume, oi, "
    "expiry, source, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING"
)


class BackfillRefusedError(RuntimeError):
    pass


class Runner:
    def __init__(self, dsn: str, force: bool = False) -> None:
        now = ist_now()
        if dt.time(9, 0) <= now.time() < dt.time(15, 45) and now.weekday() < 5:
            raise BackfillRefusedError("backfill refused 09:00-15:45 IST: the Data budget belongs to the session")
        self.cfg = startup()
        self.force = force
        self.conn = psycopg.connect(dsn, autocommit=True)
        rec = TokenStore(token_path(), os.environ["DASHBOARD_LOGIN_SECRET"]).load()
        auth_check(rec, time.time_ns(), log_dir=str(sdk_log_dir()))
        assert rec is not None
        self.model = fyersModel.FyersModel(
            client_id=rec.app_id, token=rec.access_token, is_async=False, log_path=str(sdk_log_dir())
        )
        budget = data_budget(self.cfg, state_dir() / "api_ledger")
        caps = {k: int(v) for k, v in self.cfg.system.FYERS_HISTORY_MAX_DAYS.items()}
        self.client = HistoryClient(
            self.model, budget, RateLimitGuard(budget), caps, on_request=self._log_request, stop_check=_market_window
        )
        self.today = now.date()
        self.yesterday = self.today - dt.timedelta(days=1)
        self.rows = 0

    # -- logging and guards ------------------------------------------------------------------------

    def _log_request(self, info: dict[str, Any]) -> None:
        p = info["params"]
        self.conn.execute(
            "INSERT INTO galadriel.history_request_log (symbol, resolution, range_from, range_to, purpose, row_count, "
            "http_status) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                p.get("symbol", ""),
                str(p.get("resolution", "-")),
                p.get("range_from", self.today.isoformat()),
                p.get("range_to", self.today.isoformat()),
                info["purpose"],
                info["rows"],
                info["code"],
            ),
        )

    def run(self, job: str, fn: Callable[[], str]) -> None:
        done = self.conn.execute(
            "SELECT run_id FROM galadriel.backfill_runs WHERE job = %s AND status = 'COMPLETED'", (job,)
        ).fetchone()
        if done and not self.force:
            log.info("%s already completed (run %s); skipping — use --force to re-run", job, done[0])
            return
        if done:
            self.conn.execute(
                "UPDATE galadriel.backfill_runs SET status = 'FAILED', note = 'superseded by --force' "
                "WHERE run_id = %s",
                (done[0],),
            )
        row = self.conn.execute(
            "INSERT INTO galadriel.backfill_runs (job, params, status) VALUES (%s, %s, 'RUNNING') RETURNING run_id",
            (job, Jsonb({"today": self.today.isoformat(), "force": self.force})),
        ).fetchone()
        assert row is not None
        run_id = row[0]
        r0, n0 = self.client.requests, self.rows
        try:
            note = fn()
        except Exception as exc:
            self.conn.execute(
                "UPDATE galadriel.backfill_runs SET status = 'FAILED', finished_at = now(), requests = %s, "
                "rows_written = %s, note = %s WHERE run_id = %s",
                (self.client.requests - r0, self.rows - n0, repr(exc)[:500], run_id),
            )
            raise
        self.conn.execute(
            "UPDATE galadriel.backfill_runs SET status = 'COMPLETED', finished_at = now(), requests = %s, "
            "rows_written = %s, note = %s WHERE run_id = %s",
            (self.client.requests - r0, self.rows - n0, note[:500], run_id),
        )
        log.info("%s completed: %s requests, %s rows. %s", job, self.client.requests - r0, self.rows - n0, note)

    def _insert(self, sql: str, rows: list[tuple[Any, ...]]) -> None:
        if not rows:
            return
        with self.conn.cursor() as cur:
            cur.executemany(sql, rows)
        self.rows += len(rows)

    # -- shared lookups --------------------------------------------------------------------------------

    def start_date(self, years: int) -> dt.date:
        return self.today.replace(year=self.today.year - years) - dt.timedelta(days=10)

    def expiries(self) -> tuple[list[dt.date], list[dt.date]]:
        if not hasattr(self, "_exp"):
            years = int(self.cfg.opt.IV_BACKFILL_YEARS)
            # Fyers refuses range_to >= today: past expiries come from expiry_dates, live ones from the master.
            fut, opt = self.client.expiry_dates(
                UNDERLYING, self.start_date(years) - dt.timedelta(days=40), self.yesterday
            )
            master = self.master()
            live_fut = sorted(
                {
                    i.expiry
                    for i in master.by_ticker.values()
                    if i.kind == "FUT" and i.underlying == "NIFTY" and i.expiry and i.expiry >= self.today
                }
            )
            live_opt = master.option_expiries("NIFTY", self.today)
            self._exp = (sorted(set(fut) | set(live_fut)), sorted(set(opt) | set(live_opt)))
        return self._exp

    def master(self) -> SymbolMaster:
        if not hasattr(self, "_master"):
            r = requests.get(FO_URL, timeout=60)
            r.raise_for_status()
            self._master = SymbolMaster(parse_master(r.text))
        return self._master

    def fut_windows(self) -> list[tuple[str, dt.date, dt.date, dt.date, bool]]:
        """(symbol, window start, window end, contract expiry, expired?) — each future over its near-month span."""
        fut_exp, _ = self.expiries()
        start = self.start_date(int(self.cfg.opt.IV_BACKFILL_YEARS))
        out = []
        prev: dt.date | None = None
        for e in fut_exp:
            a = (prev + dt.timedelta(days=1)) if prev else e - dt.timedelta(days=35)
            prev = e
            if e < start:
                continue
            if e <= self.yesterday:
                futs, _ = self.client.expired_contracts(UNDERLYING, e)
                if futs:
                    out.append((futs[0], max(a, start), e, e, True))
            else:
                live = self.master().near_future("NIFTY", self.today)
                out.append((live.ticker, a, self.yesterday, live.expiry or e, False))
                break
        return out

    def session_type(self, d: dt.date) -> str:
        return "EXPIRY" if d in set(self.expiries()[1]) else "NORMAL"

    # -- jobs ----------------------------------------------------------------------------------------------

    def job_daily(self) -> str:
        years = int(self.cfg.opt.IV_BACKFILL_YEARS)
        start = self.start_date(years)
        sql = DAILY_SQL
        for sym, inst in ((UNDERLYING, "SPOT"), (VIX, "VIX")):
            cs = self.client.candles(sym, "D", start, self.yesterday, "BACKFILL_DAILY")
            self._insert(
                sql,
                [
                    (
                        sym,
                        c.trade_date,
                        inst,
                        c.open,
                        c.high,
                        c.low,
                        c.close,
                        c.volume,
                        c.oi,
                        None,
                        "HISTORY_API",
                        CALC_VERSION,
                    )
                    for c in cs
                ],
            )
        n = 0
        for sym, a, b, e, expired in self.fut_windows():
            cs = self.client.candles(sym, "D", a, b, "BACKFILL_DAILY", oi=not expired, expired=expired)
            self._insert(
                sql,
                [
                    (
                        sym,
                        c.trade_date,
                        "FUT",
                        c.open,
                        c.high,
                        c.low,
                        c.close,
                        c.volume,
                        c.oi,
                        e,
                        "EXPIRED_FNO_API" if expired else "HISTORY_API",
                        CALC_VERSION,
                    )
                    for c in cs
                ],
            )
            n += 1
        return f"index+VIX from {start}, {n} futures contracts"

    def fill_recent(self, since: dt.date) -> dict[str, int]:
        """Gap repair (tools/gap_repair.py): daily SPOT / VIX / near-month future and 1-minute SPOT candles from
        ``since`` to yesterday, through the same requests and inserts as ``job_daily`` / ``job_spot_1m``
        (ON CONFLICT DO NOTHING: nothing stored is changed or deleted)."""
        out: dict[str, int] = {}
        if since > self.yesterday:
            return out
        for sym, inst in ((UNDERLYING, "SPOT"), (VIX, "VIX")):
            cs = self.client.candles(sym, "D", since, self.yesterday, "GAP_REPAIR_DAILY")
            self._insert(DAILY_SQL, [(sym, c.trade_date, inst, c.open, c.high, c.low, c.close, c.volume, c.oi, None,
                                      "HISTORY_API", CALC_VERSION) for c in cs])  # fmt: skip
            out[f"daily_{inst}"] = len(cs)
        live = self.master().near_future("NIFTY", self.today)
        cs = self.client.candles(live.ticker, "D", since, self.yesterday, "GAP_REPAIR_DAILY", oi=True)
        self._insert(DAILY_SQL, [(live.ticker, c.trade_date, "FUT", c.open, c.high, c.low, c.close, c.volume, c.oi,
                                  live.expiry, "HISTORY_API", CALC_VERSION) for c in cs])  # fmt: skip
        out["daily_FUT"] = len(cs)
        cs = self.client.candles(UNDERLYING, "1", since, self.yesterday, "GAP_REPAIR_1M")
        self._insert_1m(UNDERLYING, "SPOT", cs, None, "HISTORY_API")
        out["spot_1m"] = len(cs)
        return out

    def job_spot_1m(self) -> str:
        start = self.start_date(int(self.cfg.opt.IV_BACKFILL_YEARS))
        cs = self.client.candles(UNDERLYING, "1", start, self.yesterday, "BACKFILL_1M")
        self._insert_1m(UNDERLYING, "SPOT", cs, None, "HISTORY_API")
        return f"{len(cs)} bars from {cs[0].ist if cs else '-'}"

    def job_futures_1m(self) -> str:
        n = 0
        for sym, a, b, _e, expired in self.fut_windows():
            cs = self.client.candles(sym, "1", a, b, "BACKFILL_1M", oi=not expired, expired=expired)
            self._insert_1m(sym, "FUT", cs, None, "EXPIRED_FNO_API" if expired else "HISTORY_API")
            n += len(cs)
        return f"{n} bars"

    def _insert_1m(self, sym: str, inst: str, cs: list[Candle], lot: int | None, source: str) -> None:
        sql = (
            "INSERT INTO galadriel.candles_1m (symbol, ts, instrument, session_date, session_type, open, high, low, "
            "close, volume, oi, lot_size, source, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT DO NOTHING"
        )
        rows = []
        for c in cs:
            d = c.ist.date()
            rows.append(
                (
                    sym,
                    c.ist,
                    inst,
                    d,
                    self.session_type(d),
                    c.open,
                    c.high,
                    c.low,
                    c.close,
                    c.volume,
                    c.oi,
                    lot,
                    source,
                    CALC_VERSION,
                )
            )
        self._insert(sql, rows)

    def _daily_maps(self) -> tuple[list[dt.date], dict[dt.date, float], dict[dt.date, tuple[str, float, dt.date]]]:
        spot = {
            d: float(c)
            for d, c in self.conn.execute(
                "SELECT trade_date, close FROM galadriel.candles_daily WHERE symbol = %s ORDER BY trade_date",
                (UNDERLYING,),
            )
        }
        fut: dict[dt.date, tuple[str, float, dt.date]] = {}
        for d, s, c, e in self.conn.execute(
            "SELECT trade_date, symbol, close, expiry FROM galadriel.candles_daily WHERE instrument = 'FUT' "
            "ORDER BY trade_date, expiry"
        ):
            fut.setdefault(d, (s, float(c), e))  # nearest expiry first
        return sorted(spot), spot, fut

    def job_rfr(self) -> str:
        days, spot, fut = self._daily_maps()
        rows = rfr_series(
            days, spot, fut, int(self.cfg.opt.RFR_WINDOW_SESSIONS), int(self.cfg.opt.RFR_MIN_DAYS_TO_EXPIRY)
        )
        self._insert(
            "INSERT INTO galadriel.risk_free_rate_daily (trade_date, carry_rate, rate, method, window_n, fut_symbol, "
            "fut_close, spot_close, t_years, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            [
                (
                    r.trade_date,
                    r.carry,
                    r.rate,
                    "FUTURES_BASIS_MEDIAN",
                    int(self.cfg.opt.RFR_WINDOW_SESSIONS),
                    r.fut_symbol,
                    r.fut_close,
                    r.spot_close,
                    r.t_years,
                    CALC_VERSION,
                )
                for r in rows
            ],
        )
        last = rows[-1] if rows else None
        return f"{len(rows)} days; latest {last.trade_date}: {last.rate:.4f}" if last else "no rows"

    # -- IV ---------------------------------------------------------------------------------------------------

    def _iv_days(
        self, n_days: int
    ) -> tuple[list[dt.date], dict[dt.date, float], dict[dt.date, tuple[str, float, dt.date]], dict[dt.date, float]]:
        days, spot, fut = self._daily_maps()
        rfr = {d: float(r) for d, r in self.conn.execute("SELECT trade_date, rate FROM galadriel.risk_free_rate_daily")}
        days = [d for d in days if d <= self.yesterday][-n_days:]
        return days, spot, fut, rfr

    def _cached_contracts(self, expiry: dt.date) -> list[str]:
        f = cache_dir() / f"contracts_{expiry.isoformat()}.json"
        if f.exists():
            return list(json.loads(f.read_text(encoding="utf-8")))
        _, opts = self.client.expired_contracts(UNDERLYING, expiry)
        f.write_text(json.dumps(opts), encoding="utf-8")
        return opts

    def _cached_1m(self, symbol: str, start: dt.date, end: dt.date) -> list[Candle]:
        """1-minute candles of an EXPIRED contract: immutable, so cached on disk and never fetched twice."""
        f = cache_dir() / f"{symbol.replace(':', '_')}_1_{start.isoformat()}_{end.isoformat()}.json"
        if f.exists():
            return [Candle(*row) for row in json.loads(f.read_text(encoding="utf-8"))]
        got = self.client.candles(symbol, "1", start, end, "IV_BACKFILL", expired=True)
        f.write_text(
            json.dumps([[c.ts, c.open, c.high, c.low, c.close, c.volume, c.oi] for c in got]), encoding="utf-8"
        )
        return got

    def iv_rows(
        self, only_expiries: set[dt.date] | None = None
    ) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]], collections.Counter[str]]:
        """Compute calc_version 2 rows without writing (``only_expiries`` limits the work for a probe)."""
        opt = self.cfg.opt
        days, spot, _fut, rfr = self._iv_days(int(opt.IV_HISTORY_DAYS))
        strike_days = set(days[-int(opt.IV_SKEW_HISTORY_DAYS) :])
        _, opt_exp = self.expiries()
        min_dte = int(opt.MIN_DTE)
        snap_time = opt.IV_SNAPSHOT_TIME
        lag = int(opt.IV_SNAPSHOT_MAX_LAG_MIN) * 60
        by_expiry: dict[dt.date, list[dt.date]] = collections.defaultdict(list)
        for d in days:
            e = expiry_for(opt_exp, d, min_dte)
            if e is not None and e <= self.yesterday and (only_expiries is None or e in only_expiries):
                by_expiry[e].append(d)
        atm_rows: list[tuple[Any, ...]] = []
        strike_rows: list[tuple[Any, ...]] = []
        skipped: collections.Counter[str] = collections.Counter()
        for e, edays in sorted(by_expiry.items()):
            try:
                opts = self._cached_contracts(e)
            except HistoryError as exc:
                # the expired-contract API does not reach every old expiry (2026-12-07, 8-year backfill: "history
                # refused"); those days are skipped and counted, never guessed
                log.warning("expiry %s: contract list refused (%s): %d days skipped", e, exc, len(edays))
                skipped["history_refused"] += len(edays)
                continue
            chain: dict[tuple[float, str], str] = {}
            for tick in opts:
                p = parse_option(tick)
                if p:
                    chain[p] = tick
            strikes = sorted({k for k, _ in chain})
            if len(strikes) < 3:
                skipped["no_chain"] += len(edays)
                continue
            centre: dict[dt.date, int] = {}
            need: set[tuple[float, str]] = set()
            for d in edays:
                if d not in spot or d not in rfr:
                    skipped["no_spot_or_rate"] += 1
                    continue
                i = min(range(len(strikes)), key=lambda j: abs(strikes[j] - spot[d]))
                centre[d] = i
                width = 5 if d in strike_days else 1
                for off in range(-width, width + 1):
                    if 0 <= i + off < len(strikes):
                        for kind in ("CE", "PE"):
                            if (strikes[i + off], kind) in chain:
                                need.add((strikes[i + off], kind))
            bars: dict[tuple[float, str], dict[int, Candle]] = {}
            for key in sorted(need):
                try:
                    bars[key] = {c.ts: c for c in self._cached_1m(chain[key], min(edays), max(edays))}
                except HistoryError as exc:
                    log.warning("%s: 1-minute history refused (%s)", chain[key], exc)
                    skipped["leg_history_refused"] += 1
            for d, i in sorted(centre.items()):
                target = int(dt.datetime.combine(d, snap_time, IST).timestamp())
                kc = strikes[i]
                ts = snapshot_ts(bars.get((kc, "CE"), {}), bars.get((kc, "PE"), {}), target, lag)
                if ts is None:
                    skipped["no_synchronized_bar"] += 1
                    continue
                width = 5 if d in strike_days else 1
                quotes = {}
                for off in range(-width, width + 1):
                    if 0 <= i + off < len(strikes):
                        k = strikes[i + off]
                        ce, pe = bars.get((k, "CE"), {}).get(ts), bars.get((k, "PE"), {}).get(ts)
                        if ce is not None and pe is not None:
                            quotes[k] = (ce.close, pe.close)
                at = dt.datetime.fromtimestamp(ts + 60, IST)  # the bar's close
                t = minutes_to_expiry(at, e)
                piv = parity_iv(quotes, rfr[d], t)
                if piv is None or piv.atm_iv is None:
                    skipped["no_iv"] += 1
                    continue
                snap = dt.datetime.fromtimestamp(ts, IST)
                atm_rows.append(
                    (
                        d,
                        e,
                        piv.atm_strike,
                        piv.ce_iv,
                        piv.pe_iv,
                        piv.atm_iv,
                        piv.forward,
                        rfr[d],
                        "PARITY_FWD_1M",
                        IV_CALC_VERSION,
                        snap,
                        piv.k0,
                        (e - d).days,
                        piv.t_years,
                    )
                )
                if d in strike_days:
                    ia = strikes.index(piv.atm_strike)
                    for off in range(-5, 6):
                        if not 0 <= ia + off < len(strikes):
                            continue
                        k = strikes[ia + off]
                        for kind in ("CE", "PE"):
                            b = bars.get((k, kind), {}).get(ts)
                            if b is None:
                                continue
                            iv = implied_vol("CE" if kind == "CE" else "PE", b.close, piv.forward, k, t, rfr[d])
                            strike_rows.append(
                                (d, e, k, kind, off, b.close, iv, rfr[d], IV_CALC_VERSION, snap, piv.forward)
                            )
        return atm_rows, strike_rows, skipped

    def job_iv(self) -> str:
        """IV history, calc_version 2 (Options §2.6): synchronized 1-minute snapshot + parity forward.

        ATM for ``IV_HISTORY_DAYS``; ATM ±5 for the last ``IV_SKEW_HISTORY_DAYS``. Each day uses the
        expiry the desk could trade, the nearest with ``DTE >= MIN_DTE``. The new series replaces
        version 1 in one transaction, so the archive never holds two calc versions at once.
        """
        atm_rows, strike_rows, skipped = self.iv_rows()
        snap_time = self.cfg.opt.IV_SNAPSHOT_TIME
        with self.conn.transaction():
            self.conn.execute("DELETE FROM galadriel.iv_history_atm")
            self.conn.execute("DELETE FROM galadriel.iv_history_strikes")
            self._insert(
                "INSERT INTO galadriel.iv_history_atm (trade_date, expiry, atm_strike, ce_iv, pe_iv, atm_iv, forward, "
                "risk_free_rate, source, calc_version, snapshot_ts, k0, dte_days, t_years) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                atm_rows,
            )
            self._insert(
                "INSERT INTO galadriel.iv_history_strikes (trade_date, expiry, strike, option_type, atm_offset, close, iv, "
                "risk_free_rate, calc_version, snapshot_ts, forward) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                strike_rows,
            )
        return (
            f"calc_version {IV_CALC_VERSION}: {len(atm_rows)} ATM days, {len(strike_rows)} strike rows; skipped "
            f"{dict(skipped)}; parity forward at {snap_time.strftime('%H:%M')} IST, T in minutes/525600"
        )

    # -- 5.4 assumptions ------------------------------------------------------------------------------------

    def job_greeks(self) -> str:
        """Expired option 1-minute candles WITH Greeks (iv %, delta, gamma, theta, vega) and OI, for backtests on
        real option prices (owner 2026-12-07; Fyers expired-F&O API, data from 10 Oct 2018). For each of the
        last ``IV_SKEW_HISTORY_DAYS`` sessions, the trade expiry (nearest with DTE >= MIN_DTE) and ATM ±2 strikes,
        CE and PE, from each leg's first needed session to its expiry. Immutable, so cached on disk
        (cache/greeks/<symbol>.json) and never fetched twice; a refused leg or expiry is counted, not guessed."""
        opt = self.cfg.opt
        days, spot, _fut, _rfr = self._iv_days(int(opt.IV_SKEW_HISTORY_DAYS))
        _, opt_exp = self.expiries()
        by_expiry: dict[dt.date, list[dt.date]] = collections.defaultdict(list)
        for d in days:
            e = expiry_for(opt_exp, d, int(opt.MIN_DTE))
            if e is not None and e <= self.yesterday:
                by_expiry[e].append(d)
        out_dir = cache_dir() / "greeks"
        out_dir.mkdir(parents=True, exist_ok=True)
        stats: collections.Counter[str] = collections.Counter()
        for e, edays in sorted(by_expiry.items()):
            try:
                chain = {p: t for t in self._cached_contracts(e) if (p := parse_option(t))}
            except HistoryError:
                stats["expiry_refused"] += 1
                continue
            strikes = sorted({k for k, _ in chain})
            legs: set[str] = set()
            for d in edays:
                if d not in spot or not strikes:
                    continue
                i = min(range(len(strikes)), key=lambda j: abs(strikes[j] - spot[d]))
                for off in range(-2, 3):
                    if 0 <= i + off < len(strikes):
                        legs |= {chain[(strikes[i + off], k)] for k in ("CE", "PE") if (strikes[i + off], k) in chain}
            for sym in sorted(legs):
                f = out_dir / f"{sym.replace(':', '_')}.json"
                if f.exists():
                    stats["cached"] += 1
                    continue
                try:
                    rows = self.client.expired_rows(sym, "1", min(edays), e, "GREEKS_BACKFILL", oi=True, greeks=True)
                except HistoryError as exc:
                    log.warning("%s: refused (%s)", sym, exc)
                    stats["leg_refused"] += 1
                    continue
                f.write_text(json.dumps({"symbol": sym, "expiry": e.isoformat(), "rows": rows}), encoding="utf-8")
                stats["legs"] += 1
                stats["rows"] += len(rows)
        return f"{len(by_expiry)} expiries; {dict(stats)}; files in {out_dir}"

    def job_assumptions(self) -> str:
        res: list[tuple[str, str, str, str, dict[str, Any]]] = []
        r = requests.get(FO_URL, timeout=60)
        r.raise_for_status()
        master = SymbolMaster(parse_master(r.text))
        fut = master.near_future("NIFTY", self.today)
        res.append(
            (
                "V1",
                "Nifty lot size is read from the symbol master",
                "VERIFIED",
                f"lot size {fut.lot_size} for {fut.ticker}; never hardcoded",
                {"ticker": fut.ticker, "lot": fut.lot_size},
            )
        )
        _, opt_exp = self.expiries()
        recent = [d for d in opt_exp if self.today - dt.timedelta(days=365) <= d <= self.today + dt.timedelta(days=30)]
        wd = collections.Counter(d.strftime("%A") for d in recent)
        res.append(
            (
                "V2",
                "Expiry weekday is read from the API, never assumed",
                "VERIFIED",
                f"read from expiry_dates; last 12 months by weekday: {dict(wd)}",
                {"weekdays": dict(wd)},
            )
        )
        # V3 / V5: the v3 chain returns greeks only when asked (greeks="1"), nested under "greeks" per leg
        oc = self.model.optionchain({"symbol": UNDERLYING, "strikecount": 2, "timestamp": "", "greeks": "1"})
        self.client.requests += 1
        ocd = oc.get("data") or {} if isinstance(oc, dict) else {}
        legs = [r for r in ocd.get("optionsChain") or [] if r.get("option_type") in ("CE", "PE")]
        greeks = [r.get("greeks") or {} for r in legs]
        ivs = [float(g["iv"]) for g in greeks if g.get("iv") is not None]
        res.append(
            (
                "V3",
                "Fyers greeks: exchange or vendor computed, which model",
                "OPEN" if ivs else "RESOLVED",
                (
                    f"greeks returned with greeks=1 on {len(legs)} legs (delta, gamma, theta, vega, iv); the model, "
                    "rate and dividend inputs are not documented, so §6.6 recomputes Black-76 and compares"
                )
                if ivs
                else "no greek values returned even with greeks=1; greeks are computed in-house (Black-76, §6.6)",
                {
                    "legs": len(legs),
                    "sample": greeks[:2],
                    "has_indiavix": "indiavixData" in ocd,
                    "expiry_fields": (ocd.get("expiryData") or [])[:2],
                },
            )
        )
        unit = None if not ivs else ("PERCENT" if max(ivs) > 1.5 else "DECIMAL")
        res.append(
            (
                "V5",
                "IV unit from Fyers: percent or decimal",
                "RESOLVED",
                f"chain iv is in {unit} (values {sorted(ivs)[:4]}); the fund stores IV as a decimal"
                if unit
                else "no IV values in the chain; IV is computed in-house as a decimal (0.13 = 13%)",
                {"ivs": ivs[:6]},
            )
        )
        res.append(
            (
                "V8",
                "Fyers theta per calendar or trading day",
                "RESOLVED",
                "no feed theta; theta_per_min is computed directly (Execution §8.5)",
                {},
            )
        )
        res.append(("V6", "India VIX symbol from the master", "VERIFIED", f"{VIX} (symbol master, NSE_CM)", {}))
        res.append(
            (
                "V7",
                "Exchange holiday calendar and special sessions",
                "OPEN",
                "trading days are taken from the index's own daily candles (a missing day is a holiday, not a gap); "
                "special/truncated sessions still need a source",
                {},
            )
        )
        res.append(
            (
                "V4",
                "Option-chain rate limits and strikecount",
                "OPEN",
                "the chain counts against the Data-API limits like any call; strikecount effect not measured",
                {},
            )
        )
        res.append(
            (
                "V9",
                "Cost schedule (STT, exchange, GST, SEBI, stamp) in force",
                "OPEN",
                "needs the current official schedule; not derivable from the API",
                {},
            )
        )
        # V10: greeks from the expired-contracts API (parameter include_greeks, per the Fyers docs)
        e = max(d for d in opt_exp if d <= self.yesterday)
        _, opts = self.client.expired_contracts(UNDERLYING, e)
        sym = next((t for t in opts if t.endswith("CE")), None)
        found: dict[str, Any] = {}
        for res_ in ("1D", "1"):
            resp = self.model.fno_historical_data(
                {
                    "symbol": sym,
                    "resolution": res_,
                    "date_format": "1",
                    "range_from": (e - dt.timedelta(days=5)).isoformat(),
                    "range_to": e.isoformat(),
                    "include_greeks": "1",
                }
            )
            self.client.requests += 1
            cols = resp.get("columns") if isinstance(resp, dict) else None
            rows = resp.get("candles") or [] if isinstance(resp, dict) else []
            iv_i = cols.index("implied_volatility") if isinstance(cols, list) and "implied_volatility" in cols else None
            found[res_] = {
                "columns": cols,
                "candles": len(rows),
                "iv_non_null": None if iv_i is None else sum(1 for r in rows if r[iv_i] is not None),
            }
        usable = any((v.get("iv_non_null") or 0) > 0 for v in found.values())
        res.append(
            (
                "V10",
                "Expired-contract API with include_greeks=1 returns IV directly",
                "VERIFIED" if usable else "RESOLVED",
                f"{sym}: {json.dumps(found)}; "
                + (
                    "IV values present"
                    if usable
                    else "greek columns are returned but every value is null for recent weekly contracts; "
                    "older contracts carry Fyers-computed IV that explodes into expiry. IV history is computed "
                    "in-house (calc_version 2: synchronized 1-minute snapshot, parity forward)"
                ),
                {"symbol": sym, "result": found},
            )
        )
        # V11: the chain's `timestamp` selects an EXPIRY (epoch seconds from data.expiryData[].expiry), it is
        # not a point in time — so the chain cannot be read for a past moment at all (Fyers docs; fyers-skills
        # market-data.md). The 2026-12-02 test that passed a past date and got "valid expiry" errors confirms it.
        res.append(
            (
                "V11",
                "Option chain accepts past dates via timestamp",
                "FALSIFIED",
                "timestamp selects an expiry (epoch from expiryData[].expiry), not a past moment; no historical chain "
                "exists in this endpoint — history comes only from expired-contract candles (§2.6)",
                {"expiry_data": (ocd.get("expiryData") or [])[:3]},
            )
        )
        bars = self.conn.execute(
            "SELECT session_date, count(*) FROM galadriel.candles_1m WHERE instrument = 'FUT' GROUP BY 1 ORDER BY 1 DESC LIMIT 5"
        ).fetchall()
        res.append(
            (
                "SESSION_HOURS",
                "Session length is read, never hardcoded (Execution §17 item 8)",
                "VERIFIED",
                f"1-minute futures bars per recent session: {[(str(d), n) for d, n in bars]}",
                {},
            )
        )
        self._insert(
            "INSERT INTO galadriel.assumptions (id, statement, status, finding, evidence) VALUES (%s,%s,%s,%s,%s) "
            "ON CONFLICT (id) DO UPDATE SET status = EXCLUDED.status, finding = EXCLUDED.finding, "
            "evidence = EXCLUDED.evidence, checked_at = now()",
            [(i, s, st, f, Jsonb(ev)) for i, s, st, f, ev in res],
        )
        return "; ".join(f"{i}={st}" for i, _, st, _, _ in res)
