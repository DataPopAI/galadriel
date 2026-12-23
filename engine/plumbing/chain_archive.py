"""The option-chain archive, the daily IV history and the S/R battle archive (owner 2026-12-18 01:01).

* ``option_chain_snapshots`` — EVERY option-chain poll the recorder made (``chain.galrec``: the trade expiry about
  every 3 s, the next expiry and two monthlies less often), one row per strike × CE/PE, with LTP, bid / ask, volume,
  OI, change in OI, IV and the four greeks as the feed sent them, the expiry's futures price and the spot. Nothing is
  sampled or thinned: a poll the recorder did not make (a refused API slot) cannot be stored, and the gap shows in
  ``polls``. ``follow`` writes them during the session (a separate process: the live view never waits on the
  database); ``reconcile`` after the close re-reads the whole recording and inserts any poll still missing, so the
  table ends the day complete. Rows are keyed (snapshot_ts, expiry, strike, option_type) and inserted ON CONFLICT DO
  NOTHING: running either twice changes nothing.
* ``iv_history_atm`` / ``iv_history_strikes`` — one row a day from the recorded chain, the same calc_version 2 method
  as the backfill (engine/plumbing/backfill_jobs.py job_iv): the trade expiry's chain at IV_SNAPSHOT_TIME (15:29, the
  latest poll at or before it within IV_SNAPSHOT_MAX_LAG_MIN), put-call-parity forward at K0 = argmin |C − P| on the
  LTPs, ATM = the strike nearest the forward, Black-76 IVs (engine/opt/parity.py), T in minutes to the 15:30 expiry
  close / 525,600; ATM ± 5 strikes for the strike table. r = the latest risk-free rate on or before the day
  (``risk_free_rate_daily``; the row records it). source = 'PARITY_FWD_CHAIN' (the backfill wrote 'PARITY_FWD_1M').
* ``sr_battle_touches`` / ``sr_battle_signals`` — the battle engine's day file (sr_battle_<date>.json), upserted.

A size guard pauses the chain inserts when the database passes ``max_db_bytes`` (90 GB: the owner's Supabase disk
is 100 GB, owner 2026-12-23) and says so in the log; it never deletes anything.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from engine.core.black76 import implied_vol
from engine.opt.chain import Chain, parse_chain
from engine.opt.parity import minutes_to_expiry, parity_iv
from engine.plumbing.recorder import Kind, Record, Tail, read_stream

__all__ = ["ChainArchiver", "battle_rows", "chain_rows", "iv_rows_for_day", "sync_battle", "write_iv"]

log = logging.getLogger("galadriel.chain_archive")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
CALC_VERSION = 1
IV_CALC_VERSION = 2
DEFAULT_MAX_DB_BYTES = 90_000_000_000  # the owner's Supabase disk is 100 GB (owner 2026-12-23 12:40; was 7.5 GB)

CHAIN_SQL = (
    "INSERT INTO galadriel.option_chain_snapshots (snapshot_ts, expiry, strike, option_type, ltp, bid, ask, bid_qty, "
    "ask_qty, volume, oi, oi_change, iv, delta, gamma, theta, vega, underlying_ref, fp, spot, basis, session_date, "
    "lot_size, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
    "ON CONFLICT DO NOTHING"
)


def _chain(rec: Record) -> tuple[Chain, str | None] | None:
    if rec.kind in (Kind.META, Kind.GAP_START, Kind.GAP_END, Kind.RAW):
        return None
    try:
        obj = rec.json()
    except ValueError:
        return None
    if not isinstance(obj, Mapping) or "resp" not in obj:
        return None
    ch = parse_chain(obj["resp"], rec.local_ns, obj.get("expiry_epoch"))
    if ch.expiry is None or not ch.legs:
        return None
    return ch, obj.get("role")


def _i(x: float | None) -> int | None:
    return None if x is None else round(x)


def chain_rows(rec: Record, session_date: dt.date, lot: int) -> list[tuple[Any, ...]]:
    """One recorded poll → one row per leg (the feed's values; nothing derived but the basis)."""
    got = _chain(rec)
    if got is None:
        return []
    ch, _role = got
    ts = dt.datetime.fromtimestamp(rec.local_ns / 1e9, tz=IST)
    basis = None if ch.fp is None or ch.spot is None else ch.fp - ch.spot
    return [
        (ts, ch.expiry, g.strike, g.kind, g.ltp, g.bid, g.ask, None, None, _i(g.volume), _i(g.oi), _i(g.oich), g.iv,
         g.delta, g.gamma, g.theta, g.vega, ch.fp, ch.fp, ch.spot, basis, session_date, lot, CALC_VERSION)
        for g in ch.legs
    ]  # fmt: skip


class ChainArchiver:
    """Buffers rows and writes them in batches; pauses (never deletes) when the database passes ``max_db_bytes``.
    The connection must be in autocommit mode: each batch commits in its own transaction."""

    def __init__(self, conn: psycopg.Connection[Any], session_date: dt.date, lot: int,
                 max_db_bytes: int = DEFAULT_MAX_DB_BYTES) -> None:  # fmt: skip
        if not conn.autocommit:
            raise ValueError("ChainArchiver needs an autocommit connection (a batch would never commit otherwise)")
        self.conn, self.day, self.lot, self.max_db = conn, session_date, lot, max_db_bytes
        self.buf: list[tuple[Any, ...]] = []
        self.polls = self.rows = 0
        self.paused = False
        self._size_at = 0.0

    def add(self, recs: Iterable[Record], skip_ts: set[dt.datetime] | None = None) -> None:
        for r in recs:
            rows = chain_rows(r, self.day, self.lot)
            if not rows or (skip_ts is not None and rows[0][0] in skip_ts):
                continue
            self.polls += 1
            self.buf.extend(rows)

    def _size_ok(self) -> bool:
        if time.monotonic() - self._size_at < 300 and not self.paused:
            return True
        self._size_at = time.monotonic()
        size = int(self.conn.execute("SELECT pg_database_size(current_database())").fetchone()[0])  # type: ignore[index]
        if size >= self.max_db:
            if not self.paused:
                log.error("chain archive PAUSED: database %.2f GB ≥ guard %.2f GB (nothing deleted)", size / 1e9,
                          self.max_db / 1e9)  # fmt: skip
            self.paused = True
            return False
        self.paused = False
        return True

    def flush(self) -> int:
        if not self.buf or not self._size_ok():
            return 0
        n = len(self.buf)
        with self.conn.transaction(), self.conn.cursor() as cur:
            cur.executemany(CHAIN_SQL, self.buf)
        self.rows += n
        self.buf = []
        return n


def stored_polls(conn: psycopg.Connection[Any], day: dt.date) -> set[dt.datetime]:
    sql = "SELECT DISTINCT snapshot_ts FROM galadriel.option_chain_snapshots WHERE session_date = %s"
    return {r[0] for r in conn.execute(sql, (day,))}


def reconcile(conn: psycopg.Connection[Any], day_dir: Path, lot: int, max_db_bytes: int = DEFAULT_MAX_DB_BYTES,
              batch: int = 20_000) -> dict[str, int]:  # fmt: skip
    """Every poll in the day's recording that the table does not hold yet."""
    day = dt.date.fromisoformat(day_dir.name)
    have = stored_polls(conn, day)
    arc = ChainArchiver(conn, day, lot, max_db_bytes)
    path = day_dir / "chain.galrec"
    if not path.exists():
        return {"polls": 0, "rows": 0, "already": len(have)}
    for rec in read_stream(path):
        arc.add([rec], have)
        if len(arc.buf) >= batch:
            arc.flush()
            if arc.paused:
                break
    arc.flush()
    return {"polls": arc.polls, "rows": arc.rows, "already": len(have), "paused": int(arc.paused)}


# -- IV history ---------------------------------------------------------------------------------------------------
def _rate(conn: psycopg.Connection[Any], day: dt.date) -> tuple[float, dt.date] | None:
    row = conn.execute("SELECT rate, trade_date FROM galadriel.risk_free_rate_daily WHERE trade_date <= %s "
                       "ORDER BY trade_date DESC LIMIT 1", (day,)).fetchone()  # fmt: skip
    return None if row is None else (float(row[0]), row[1])


def iv_rows_for_day(
    day_dir: Path, rate: float, snap_time: dt.time, max_lag_min: int
) -> tuple[tuple[Any, ...] | None, list[tuple[Any, ...]], str]:
    """(ATM row, strike rows, why) from the day's recording; ATM None with the reason when no row can be made."""
    day = dt.date.fromisoformat(day_dir.name)
    target = dt.datetime.combine(day, snap_time, IST) + dt.timedelta(seconds=59)
    best: Chain | None = None
    path = day_dir / "chain.galrec"
    if not path.exists():
        return None, [], "no chain recording"
    for rec in read_stream(path):
        got = _chain(rec)
        if got is None:
            continue
        ch, role = got
        if role not in ("primary", None):
            continue
        ts = dt.datetime.fromtimestamp(ch.ts_ns / 1e9, tz=IST)
        if ts <= target:
            best = ch
    if best is None:
        return None, [], f"no trade-expiry chain by {snap_time:%H:%M}"
    at = dt.datetime.fromtimestamp(best.ts_ns / 1e9, tz=IST)
    if (target - at).total_seconds() > max_lag_min * 60 + 59:
        return None, [], f"latest chain {at:%H:%M:%S} is more than {max_lag_min} min before {snap_time:%H:%M}"
    assert best.expiry is not None
    quotes: dict[float, tuple[float, float]] = {}
    for k, legs in best.by_strike().items():
        ce, pe = legs.get("CE"), legs.get("PE")
        if ce and pe and ce.ltp and pe.ltp and ce.ltp > 0 and pe.ltp > 0:
            quotes[k] = (float(ce.ltp), float(pe.ltp))
    t = minutes_to_expiry(at, best.expiry)
    piv = parity_iv(quotes, rate, t)
    if piv is None or piv.atm_iv is None:
        return None, [], "parity IV not solvable from the LTPs"
    atm = (day, best.expiry, piv.atm_strike, piv.ce_iv, piv.pe_iv, piv.atm_iv, best.fp, rate, "PARITY_FWD_CHAIN",
           IV_CALC_VERSION, at, piv.forward, piv.k0, (best.expiry - day).days, piv.t_years)  # fmt: skip
    ks = sorted(quotes)
    ia = ks.index(piv.atm_strike)
    srows = []
    for off in range(-5, 6):
        if 0 <= ia + off < len(ks):
            k = ks[ia + off]
            for j, kind in enumerate(("CE", "PE")):
                px = quotes[k][j]
                iv = implied_vol(kind, px, piv.forward, k, t, rate)  # type: ignore[arg-type]
                srows.append((day, best.expiry, k, kind, off, px, iv, rate, IV_CALC_VERSION, at, piv.forward))
    return atm, srows, f"chain {at:%H:%M:%S}, expiry {best.expiry}, ATM {piv.atm_strike:.0f}"


def write_iv(conn: psycopg.Connection[Any], day_dir: Path, snap_time: dt.time, max_lag_min: int) -> str:
    day = dt.date.fromisoformat(day_dir.name)
    r = _rate(conn, day)
    if r is None:
        return f"{day}: no risk-free rate on or before the day; IV not written"
    atm, srows, why = iv_rows_for_day(day_dir, r[0], snap_time, max_lag_min)
    if atm is None:
        return f"{day}: {why}; IV not written"
    with conn.transaction():
        conn.execute(
            "INSERT INTO galadriel.iv_history_atm (trade_date, expiry, atm_strike, ce_iv, pe_iv, atm_iv, fut_close, "
            "risk_free_rate, source, calc_version, snapshot_ts, forward, k0, dte_days, t_years) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (trade_date) DO UPDATE SET "
            "expiry = EXCLUDED.expiry, atm_strike = EXCLUDED.atm_strike, ce_iv = EXCLUDED.ce_iv, "
            "pe_iv = EXCLUDED.pe_iv, "
            "atm_iv = EXCLUDED.atm_iv, fut_close = EXCLUDED.fut_close, risk_free_rate = EXCLUDED.risk_free_rate, "
            "source = EXCLUDED.source, calc_version = EXCLUDED.calc_version, snapshot_ts = EXCLUDED.snapshot_ts, "
            "forward = EXCLUDED.forward, k0 = EXCLUDED.k0, dte_days = EXCLUDED.dte_days, t_years = EXCLUDED.t_years",
            atm,
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO galadriel.iv_history_strikes (trade_date, expiry, strike, option_type, atm_offset, close, "
                "iv, risk_free_rate, calc_version, snapshot_ts, forward) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (trade_date, strike, option_type) DO UPDATE SET expiry = EXCLUDED.expiry, "
                "atm_offset = EXCLUDED.atm_offset, close = EXCLUDED.close, iv = EXCLUDED.iv, "
                "risk_free_rate = EXCLUDED.risk_free_rate, calc_version = EXCLUDED.calc_version, "
                "snapshot_ts = EXCLUDED.snapshot_ts, forward = EXCLUDED.forward",
                srows,
            )
    carried = "" if r[1] == day else f" (rate carried from {r[1]})"
    return f"{day}: ATM IV {atm[5]:.4f} ({why}); {len(srows)} strike rows; r {r[0]:.4f}{carried}"


# -- S/R battle ---------------------------------------------------------------------------------------------------
def battle_rows(body: Mapping[str, Any]) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    day = dt.date.fromisoformat(str(body["day"]))
    touches = []
    for key, r in (body.get("records") or {}).items():
        v = r.get("verdict") or {}
        touches.append((key, day, str(r.get("level_id")), r.get("t"), float(r.get("level") or 0), v.get("side"),
                        r.get("buyer"), r.get("seller"), r.get("D"), r.get("coverage"), bool(r.get("decided_live")),
                        Jsonb(r.get("groups") or {}), Jsonb(r.get("decision") or {}),
                        Jsonb(r.get("check") or {})))  # fmt: skip
    sigs = []
    for sid, s in (body.get("signals") or {}).items():
        sigs.append((sid, day, s.get("family"), s.get("direction"), str(s.get("level_id")), s.get("t"),
                     s.get("entry"), s.get("invalidation"), s.get("target"), s.get("rr"), s.get("score"),
                     s.get("state"), s.get("result"), s.get("r_multiple"), Jsonb(s.get("history") or [])))  # fmt: skip
    return touches, sigs


def sync_battle(conn: psycopg.Connection[Any], path: Path) -> tuple[int, int]:
    if not path.exists():
        return 0, 0
    try:
        body = json.loads(path.read_text())
    except (OSError, ValueError):
        return 0, 0
    touches, sigs = battle_rows(body)
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO galadriel.sr_battle_touches (touch_key, session_date, level_id, candle_ts, level, verdict, "
            "buyer, seller, d, coverage, decided_live, groups, decision, verdict_check) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (touch_key) DO UPDATE SET "
            "decision = EXCLUDED.decision, verdict_check = EXCLUDED.verdict_check, updated_at = now()",
            touches,
        )
        cur.executemany(
            "INSERT INTO galadriel.sr_battle_signals (signal_id, session_date, family, direction, level_id, candle_ts, "
            "entry, invalidation, target, rr, score, state, result, r_multiple, history) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (signal_id) DO UPDATE SET "
            "state = EXCLUDED.state, result = EXCLUDED.result, r_multiple = EXCLUDED.r_multiple, "
            "history = EXCLUDED.history, updated_at = now()",
            sigs,
        )
    return len(touches), len(sigs)


def follow(conn: psycopg.Connection[Any], day_dir: Path, lot: int, battle_path: Path, *,
           stop_at: dt.time = dt.time(15, 50), max_db_bytes: int = DEFAULT_MAX_DB_BYTES, flush_sec: float = 10.0,
           battle_sec: float = 60.0, sleep: float = 2.0) -> dict[str, int]:  # fmt: skip
    """During the session: every new poll in ``chain.galrec`` within ~10 s, the battle file every minute; at the
    end a full reconcile so nothing written while the database was unreachable stays missing."""
    day = dt.date.fromisoformat(day_dir.name)
    arc = ChainArchiver(conn, day, lot, max_db_bytes)
    have = stored_polls(conn, day)  # a restart mid-session does not re-send what is stored
    tail = Tail(day_dir / "chain.galrec")
    last_flush = last_battle = time.monotonic()
    while True:
        arc.add(tail.poll(200), have)
        now = time.monotonic()
        if now - last_flush >= flush_sec:
            try:
                arc.flush()
            except psycopg.Error:
                log.exception("chain archive write failed; the rows stay buffered and are retried")
                conn.rollback()
            last_flush = now
        if now - last_battle >= battle_sec:
            try:
                sync_battle(conn, battle_path)
            except psycopg.Error:
                log.exception("battle archive write failed; retried next minute")
                conn.rollback()
            last_battle = now
        t_now = dt.datetime.now(IST)
        if t_now.date() != day or t_now.time() >= stop_at:
            break
        time.sleep(sleep)
    arc.add(tail.poll(), have)
    arc.flush()
    sync_battle(conn, battle_path)
    out = reconcile(conn, day_dir, lot, max_db_bytes)
    return {"polls": arc.polls + out["polls"], "rows": arc.rows + out["rows"]}


def polls_in(recs: Sequence[Record]) -> int:
    return sum(1 for r in recs if _chain(r) is not None)
