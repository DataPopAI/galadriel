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

from engine.plumbing.backfill import (
    CALC_VERSION,
    DAY_COUNT,
    UNDERLYING,
    VIX,
    iv_for_day,
    nearest_after,
    parse_option,
    rfr_series,
    underlying_ref,
    year_frac,
)
from engine.plumbing.budget import ApiBudget, Category, Limits, RateLimitGuard
from engine.plumbing.clock import ist_now
from engine.plumbing.fyers_auth import TokenStore, auth_check
from engine.plumbing.history import Candle, HistoryClient
from engine.plumbing.paths import sdk_log_dir, token_path
from engine.plumbing.symbols import FO_URL, SymbolMaster, parse_master
from shared.config import startup

log = logging.getLogger("galadriel.backfill")
JOBS = ("daily", "spot_1m", "futures_1m", "rfr", "iv_atm", "iv_strikes", "assumptions")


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
        plan = str(self.cfg.system.FYERS_PLAN)
        budget = ApiBudget(
            {Category.DATA: Limits.from_table(self.cfg.system.FYERS_DATA_LIMITS[plan])},
            float(self.cfg.system.API_BUDGET_FRAC),
        )
        caps = {k: int(v) for k, v in self.cfg.system.FYERS_HISTORY_MAX_DAYS.items()}
        self.client = HistoryClient(self.model, budget, RateLimitGuard(budget), caps, on_request=self._log_request)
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
        sql = (
            "INSERT INTO galadriel.candles_daily (symbol, trade_date, instrument, open, high, low, close, volume, oi, "
            "expiry, source, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING"
        )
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

    def _iv_job(self, n_days: int, offsets: range, store: str) -> str:
        days, spot, fut, rfr = self._iv_days(n_days)
        _, opt_exp = self.expiries()
        spot_ref_days = int(self.cfg.opt.SPOT_REF_DAYS)
        by_expiry: dict[dt.date, list[dt.date]] = collections.defaultdict(list)
        for d in days:
            e = nearest_after(opt_exp, d, strictly=True)
            if e is not None and e <= self.yesterday:
                by_expiry[e].append(d)
        written = skipped = 0
        for e, edays in sorted(by_expiry.items()):
            _, opts = self.client.expired_contracts(UNDERLYING, e)
            chain: dict[tuple[float, str], str] = {}
            for tick in opts:
                p = parse_option(tick)
                if p:
                    chain[p] = tick
            strikes = sorted({k for k, _ in chain})
            if len(strikes) < 2:
                skipped += len(edays)
                continue
            # the reference per day, then which (strike, kind) are needed this expiry
            refs: dict[dt.date, tuple[float, str, float]] = {}
            need: set[tuple[float, str]] = set()
            for d in edays:
                f = fut.get(d)
                if d not in spot or f is None or d not in rfr:
                    continue
                got_ref = underlying_ref(d, e, spot[d], f[1], f[2], spot_ref_days)
                if got_ref is None:
                    continue
                ref, how = got_ref
                i = min(range(len(strikes)), key=lambda j: abs(strikes[j] - ref))
                refs[d] = (ref, how, strikes[i])
                for off in offsets:
                    if 0 <= i + off < len(strikes):
                        for kind in ("CE", "PE"):
                            if (strikes[i + off], kind) in chain:
                                need.add((strikes[i + off], kind))
            candles: dict[tuple[float, str], dict[dt.date, Candle]] = {}
            first = min(edays) - dt.timedelta(days=7)
            for key in sorted(need):
                got = self.client.candles(chain[key], "D", first, e, "IV_BACKFILL", expired=True)
                candles[key] = {c.trade_date: c for c in got}
            for d in edays:
                if d not in refs:
                    skipped += 1
                    continue
                ref, how, atm = refs[d]
                i = strikes.index(atm)
                prev_d = max((x for x in spot if x < d), default=None)
                ref_prev = None
                if prev_d is not None and prev_d in fut:
                    prev_ref = underlying_ref(prev_d, e, spot[prev_d], fut[prev_d][1], fut[prev_d][2], spot_ref_days)
                    ref_prev = None if prev_ref is None else prev_ref[0]
                t = year_frac(d, e)
                if store == "atm":
                    ivs = {}
                    for kind in ("CE", "PE"):
                        cs = candles.get((atm, kind), {})
                        ivs[kind] = iv_for_day(
                            kind, cs.get(d), cs.get(prev_d) if prev_d else None, ref, ref_prev, atm, t, rfr[d]
                        )
                    ce, pe = ivs["CE"], ivs["PE"]
                    vals = [v for v in (ce, pe) if v is not None]
                    if not vals:
                        skipped += 1
                        continue
                    self._insert(
                        "INSERT INTO galadriel.iv_history_atm (trade_date, expiry, atm_strike, ce_iv, pe_iv, atm_iv, "
                        "fut_close, risk_free_rate, source, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                        "ON CONFLICT DO NOTHING",
                        [
                            (
                                d,
                                e,
                                atm,
                                ce,
                                pe,
                                sum(vals) / len(vals),
                                fut[d][1],
                                rfr[d],
                                f"BS_INVERSION:{how}",
                                CALC_VERSION,
                            )
                        ],
                    )
                    written += 1
                else:
                    rows = []
                    for off in offsets:
                        if not 0 <= i + off < len(strikes):
                            continue
                        k = strikes[i + off]
                        for kind in ("CE", "PE"):
                            cm = candles.get((k, kind), {})
                            c = cm.get(d)
                            iv = iv_for_day(kind, c, cm.get(prev_d) if prev_d else None, ref, ref_prev, k, t, rfr[d])
                            if c is not None:
                                rows.append((d, e, k, kind, off, c.close, iv, rfr[d], CALC_VERSION))
                    self._insert(
                        "INSERT INTO galadriel.iv_history_strikes (trade_date, expiry, strike, option_type, atm_offset, "
                        "close, iv, risk_free_rate, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                        "ON CONFLICT DO NOTHING",
                        rows,
                    )
                    written += 1
        return f"{written} days written, {skipped} skipped (no data, stale or no rate); day count {DAY_COUNT}"

    def job_iv_atm(self) -> str:
        return self._iv_job(int(self.cfg.opt.IV_HISTORY_DAYS), range(0, 1), "atm")

    def job_iv_strikes(self) -> str:
        return self._iv_job(int(self.cfg.opt.IV_SKEW_HISTORY_DAYS), range(-5, 6), "strikes")

    # -- 5.4 assumptions ------------------------------------------------------------------------------------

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
        oc = self.model.optionchain({"symbol": UNDERLYING, "strikecount": 1, "timestamp": ""})
        self.client.requests += 1
        rows = (oc.get("data") or {}).get("optionsChain") or []
        keys = sorted({k for row in rows for k in row})
        has_greeks = any(k in keys for k in ("iv", "delta", "gamma", "theta", "vega"))
        res.append(
            (
                "V3",
                "Fyers greeks: exchange or vendor computed, which model",
                "RESOLVED",
                "the v3 option chain returns no greeks at all; greeks are computed in-house (Black-76, §6.6)"
                if not has_greeks
                else "greek fields present: compare against Black-76",
                {"chain_fields": keys},
            )
        )
        res.append(
            (
                "V5",
                "IV unit from Fyers: percent or decimal",
                "RESOLVED",
                "no IV field in the chain; IV is computed in-house as a decimal (0.13 = 13%)"
                if not has_greeks
                else "IV field present: unit to be checked",
                {"chain_fields": keys},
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
        # V10: greeks from the expired-contracts API, at daily and at 1-minute resolution
        e = max(d for d in opt_exp if d <= self.yesterday)
        _, opts = self.client.expired_contracts(UNDERLYING, e)
        sym = next((t for t in opts if t.endswith("CE")), None)
        found: dict[str, Any] = {}
        for res_ in ("D", "1"):
            resp = self.model.fno_historical_data(
                {
                    "symbol": sym,
                    "resolution": res_,
                    "date_format": 1,
                    "range_from": e.isoformat(),
                    "range_to": e.isoformat(),
                    "greeks": 1,
                }
            )
            self.client.requests += 1
            found[res_] = resp.get("columns") if isinstance(resp, dict) else str(resp)[:200]
        iv_cols = {k: v for k, v in found.items() if isinstance(v, list) and any("iv" in str(c).lower() for c in v)}
        res.append(
            (
                "V10",
                "Expired-contract API with greeks=1 returns IV directly",
                "VERIFIED" if iv_cols else "FALSIFIED",
                f"columns returned for {sym}: {json.dumps(found)}; "
                + ("IV present: inversion unnecessary" if iv_cols else "no IV column: Black-76 inversion is required"),
                {"symbol": sym, "columns": found},
            )
        )
        past = (self.today - dt.timedelta(days=30)).isoformat()
        oc2 = self.model.optionchain({"symbol": UNDERLYING, "strikecount": 1, "timestamp": past})
        self.client.requests += 1
        ok = isinstance(oc2, dict) and oc2.get("s") == "ok"
        res.append(
            (
                "V11",
                "Option chain accepts past dates via timestamp",
                "VERIFIED" if ok else "FALSIFIED",
                f"timestamp={past}: s={oc2.get('s') if isinstance(oc2, dict) else oc2}, "
                f"message={oc2.get('message') if isinstance(oc2, dict) else ''}",
                {},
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
