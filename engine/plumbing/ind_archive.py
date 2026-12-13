"""Indicators archive: compute once, then append (Indicators §7, §8, §11).

* ``row_from_desk`` finalises today's live accumulators (TICK tier); ``row_from_candles`` rebuilds a
  missed session from 1-minute candles (CANDLE tier, ``delta: null`` per bucket). Neither ever touches
  a session that already has a row unless ``force_recompute`` is passed, and every override is logged.
* The watermark is the single source of truth for what is computed (§8.3). Gap repair computes only
  sessions after it, from stored candles; the one history request it may need is the caller's, and a
  span with no bars is a holiday, never a gap (§8.6).
* ``load_prior`` assembles the START context; ``close_analysis`` and ``morning_digest_inputs`` are the
  §11 row and digest — ``usage: ANALYSIS_ONLY`` is a permanent owner rule.
* No value here is computed by a model; everything is arithmetic on stored rows (§8.9).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

import psycopg

from engine.ind.auction import OpenBar, opening_type
from engine.ind.desk import IB_WINDOW_MIN, R1_TIME, IndicatorsDesk, PriorContext
from engine.ind.extras import ib_range
from engine.ind.profile import Profile, candle_profile, hvn_lvn_zones, maturity, poc, shape, value_area
from engine.ind.vwap import VwapAcc, candle_price
from engine.opt.atr import WilderAtr
from shared.config.schema import Config

__all__ = [
    "IND_SYMBOL",
    "SessionRow",
    "calc_version_mismatch",
    "candle_bars",
    "close_analysis",
    "load_prior",
    "maturity_register",
    "morning_digest_inputs",
    "pending_sessions",
    "read_live_state",
    "read_watermark",
    "repair_pending",
    "row_from_candles",
    "row_from_desk",
    "set_watermark",
    "update_naked",
    "write_live_bars",
    "write_live_state",
    "write_row",
]

IND_SYMBOL = "NIFTY_FUT_NEAR"  # the continuous near-month series; each row names its contract (A7)
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
NS = 1_000_000_000


@dataclass
class SessionRow:
    session_date: dt.date
    session_type: str
    contract: str | None
    vwap: VwapAcc
    profile: Profile
    poc: float | None
    poc_strength: float | None
    poc_weak: bool | None
    vah: float | None
    val: float | None
    shape: str | None
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    lot_size: int | None
    opening_type: str | None = None
    ib_high: float | None = None
    ib_low: float | None = None
    r1_return: float | None = None

    @property
    def tier(self) -> str | None:
        return self.vwap.tier()

    def input_hash(self) -> str:
        """Over the inputs that produced the row, so a recompute can tell whether anything changed (§8.7)."""
        payload = {
            "d": self.session_date.isoformat(),
            "c": self.contract,
            "src": self.profile.source,
            "vw": [self.vwap.p0, self.vwap.w, round(self.vwap.mean, 9), round(self.vwap.m2, 6)],
            "b": sorted((k, self.profile.vol(k)) for k in self.profile.keys()),  # noqa: SIM118
            "ohlc": [self.open, self.high, self.low, self.close],
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _levels(cfg: Config, p: Profile, trailing_vols: Sequence[float]) -> dict[str, Any]:
    ind = cfg.ind
    pc = poc(p, None, float(ind.POC_MIN_STRENGTH))
    va = (
        None
        if pc is None
        else value_area(p, pc.key, float(ind.VA_PCT), int(ind.VA_STEP_BUCKETS), str(ind.VA_TIE_PREFER))
    )
    hvn, lvn = hvn_lvn_zones(p, float(ind.HVN_MULT), float(ind.LVN_MULT))
    mat = maturity(p.total(), trailing_vols)
    sh = shape(
        p, None if pc is None else pc.volume, hvn, lvn, mat, float(ind.PROFILE_MIN_MATURITY),
        float(ind.SHAPE_TREND_POC_MAX), float(ind.SHAPE_SKEW_MIN),
    )  # fmt: skip
    unc = p.unclassified_pct()
    null = pc is None or (unc is not None and unc > float(ind.MAX_UNCLASSIFIED_PCT))
    return {
        "poc": None if null or pc is None else pc.price,
        "poc_strength": None if pc is None else pc.strength,
        "poc_weak": None if pc is None else pc.weak,
        "vah": None if null or va is None else va.vah,
        "val": None if null or va is None else va.val,
        "shape": sh.shape,
    }


def row_from_candles(  # noqa: PLR0917
    cfg: Config,
    session_date: dt.date,
    session_type: str,
    contract: str | None,
    bars: Sequence[tuple[dt.datetime, float, float, float, float, float]],
    trailing_vols: Sequence[float],
    prev_close: float | None,
    lot_size: int | None,
    session_open: dt.time,
) -> SessionRow | None:
    """A missed session, from 1-minute (ts, o, h, l, c, v) bars: CANDLE tier, no delta."""
    if not bars:
        return None
    ind = cfg.ind
    method = str(ind.CANDLE_VWAP_PRICE)
    acc = VwapAcc()
    for ts, o, h, lo, c, v in bars:
        acc.add(candle_price(method, o, h, lo, c), v, int(ts.timestamp() * NS), candle=True)
    prof = candle_profile(
        float(ind.PROFILE_TICK), [(h, lo, c, v) for _, _, h, lo, c, v in bars], str(ind.CANDLE_PROFILE_METHOD)
    )
    lv = _levels(cfg, prof, trailing_vols)
    open_s = session_open.hour * 3600 + session_open.minute * 60
    idx = [((ts.hour * 3600 + ts.minute * 60) - open_s) // 60 for ts, *_ in bars]
    ib = ib_range([(i, b[2], b[3]) for i, b in zip(idx, bars, strict=True)], IB_WINDOW_MIN)
    r1_idx = ((R1_TIME.hour * 3600 + R1_TIME.minute * 60) - open_s) // 60 - 1
    r1_bar = next((b for i, b in zip(idx, bars, strict=True) if i == r1_idx), None)
    r1 = None if not prev_close or r1_bar is None else r1_bar[4] / prev_close - 1
    return SessionRow(
        session_date, session_type, contract, acc, prof, lv["poc"], lv["poc_strength"], lv["poc_weak"], lv["vah"],
        lv["val"], lv["shape"], bars[0][1], max(b[2] for b in bars), min(b[3] for b in bars), bars[-1][4], lot_size,
        None, None if ib is None else ib[0], None if ib is None else ib[1], r1,
    )  # fmt: skip


def row_from_desk(cfg: Config, ind_desk: IndicatorsDesk, session_type: str, lot_size: int | None) -> SessionRow:
    """Today's live accumulators, finalised: no API call, no recomputation (§8.5 step 1)."""
    p = ind_desk.prior
    lv = _levels(cfg, ind_desk.profile, p.trailing_full_vols if p else [])
    ib = ib_range([(b.ts_min, b.high, b.low) for b in ind_desk.bars], IB_WINDOW_MIN)
    o = ind_desk.session_open
    r1_idx = ((R1_TIME.hour - o.hour) * 60 + R1_TIME.minute - o.minute) - 1
    r1_bar = next((b for b in ind_desk.bars if b.ts_min == r1_idx), None)
    r1 = None if p is None or not p.close or r1_bar is None else r1_bar.close / p.close - 1
    return SessionRow(
        ind_desk.session_date, session_type, ind_desk.ticker, ind_desk.session.copy(), ind_desk.profile.copy(),
        lv["poc"], lv["poc_strength"], lv["poc_weak"], lv["vah"], lv["val"], lv["shape"], ind_desk.first_px,
        None if ind_desk.high is None else ind_desk.high[0], None if ind_desk.low is None else ind_desk.low[0],
        ind_desk.last_px, lot_size, None if ind_desk.opening is None else ind_desk.opening.kind,
        None if ib is None else ib[0], None if ib is None else ib[1], r1,
    )  # fmt: skip


def _vwap_state(a: VwapAcc) -> dict[str, Any]:
    return {k: getattr(a, k) for k in ("p0", "w", "mean", "m2", "tick_vol", "candle_vol", "candle_bars", "last_ts")}


def _vwap_from_state(s: Mapping[str, Any]) -> VwapAcc:
    return VwapAcc(**{k: s[k] for k in ("p0", "w", "mean", "m2", "tick_vol", "candle_vol", "candle_bars", "last_ts")})


def write_row(
    conn: psycopg.Connection, cfg: Config, row: SessionRow, force: bool = False, reason: str | None = None
) -> bool:
    """Insert one immutable session row and its buckets. An existing row is never overwritten unless
    ``force`` (with a logged reason). Returns True when something was written."""
    ver = int(cfg.ind.CALC_VERSION)
    h = row.input_hash()
    with conn.transaction():
        old = conn.execute(
            "SELECT input_hash FROM galadriel.session_indicators WHERE symbol = %s AND session_date = %s",
            (IND_SYMBOL, row.session_date),
        ).fetchone()
        if old is not None:
            if not force:
                return False
            if not reason:
                raise ValueError("force_recompute requires a reason (§8.7)")
            conn.execute(
                "INSERT INTO galadriel.ind_overwrite_log (symbol, session_date, old_hash, new_hash, reason) "
                "VALUES (%s,%s,%s,%s,%s)",
                (IND_SYMBOL, row.session_date, old[0], h, reason),
            )
            conn.execute(
                "DELETE FROM galadriel.profile_buckets WHERE symbol = %s AND session_date = %s",
                (IND_SYMBOL, row.session_date),
            )
            conn.execute(
                "DELETE FROM galadriel.session_indicators WHERE symbol = %s AND session_date = %s",
                (IND_SYMBOL, row.session_date),
            )
        v, sd = row.vwap.value(), row.vwap.std()
        bands = row.vwap.bands([float(k) for k in cfg.ind.BAND_MULTIPLES])
        conn.execute(
            "INSERT INTO galadriel.session_indicators (symbol, session_date, session_type, vwap, vwap_stddev, "
            "band_edges, poc, poc_strength, vah, val, shape, high, low, close, total_volume, tier, lot_size, "
            "calc_version, input_hash, computed_at, contract, profile_source, vwap_state, open, unclassified_pct, "
            "opening_type, ib_high, ib_low, r1_return, bucket_count, poc_weak) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,"
            "%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                IND_SYMBOL, row.session_date, row.session_type, v, sd, json.dumps(bands), row.poc, row.poc_strength,
                row.vah, row.val, row.shape, row.high, row.low, row.close, round(row.profile.total()), row.tier,
                row.lot_size, ver, h, row.contract, row.profile.source, json.dumps(_vwap_state(row.vwap)), row.open,
                row.profile.unclassified_pct(), row.opening_type, row.ib_high, row.ib_low, row.r1_return,
                len(row.profile.keys()), row.poc_weak,
            ),
        )  # fmt: skip
        p = row.profile
        conn.cursor().executemany(
            "INSERT INTO galadriel.profile_buckets (symbol, session_date, price_low, buy_vol, sell_vol, uncl_vol, "
            "calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            [
                (
                    IND_SYMBOL,
                    row.session_date,
                    k * p.tick,
                    round(p.buy.get(k, 0)),
                    round(p.sell.get(k, 0)),
                    round(p.uncl.get(k, 0)),
                    ver,
                )
                for k in p.keys()  # noqa: SIM118
                if p.vol(k)
            ],
        )
    return True


def update_naked(conn: psycopg.Connection, cfg: Config, row: SessionRow) -> dict[str, list[Any]]:
    """§8.5 step 3: consume naked POCs this session traded through; add its own POC as a candidate."""
    out: dict[str, list[Any]] = {"consumed": [], "created": []}
    if row.high is not None and row.low is not None:
        for origin, price in conn.execute(
            "SELECT origin_date, price FROM galadriel.naked_pocs WHERE symbol = %s AND status = 'NAKED' "
            "AND origin_date < %s AND price BETWEEN %s AND %s",
            (IND_SYMBOL, row.session_date, row.low, row.high),
        ).fetchall():
            conn.execute(
                "UPDATE galadriel.naked_pocs SET status = 'CONSUMED', consumed_date = %s WHERE symbol = %s "
                "AND origin_date = %s",
                (row.session_date, IND_SYMBOL, origin),
            )
            out["consumed"].append([origin.isoformat(), float(price)])
    if row.poc is not None:
        conn.execute(
            "INSERT INTO galadriel.naked_pocs (symbol, origin_date, price, status, calc_version) "
            "VALUES (%s,%s,%s,'NAKED',%s) ON CONFLICT DO NOTHING",
            (IND_SYMBOL, row.session_date, row.poc, int(cfg.ind.CALC_VERSION)),
        )
        out["created"].append([row.session_date.isoformat(), row.poc])
    return out


def read_watermark(conn: psycopg.Connection) -> tuple[dt.date | None, bool, int | None]:
    r = conn.execute(
        "SELECT last_computed_session_date, backfill_completed, calc_version FROM galadriel.compute_watermark "
        "WHERE symbol = %s",
        (IND_SYMBOL,),
    ).fetchone()
    return (None, False, None) if r is None else (r[0], bool(r[1]), int(r[2]))


def set_watermark(conn: psycopg.Connection, cfg: Config, d: dt.date, backfill_completed: bool | None = None) -> None:
    conn.execute(
        "INSERT INTO galadriel.compute_watermark (symbol, last_computed_session_date, last_run_at, calc_version, "
        "backfill_completed) VALUES (%s,%s,now(),%s,%s) ON CONFLICT (symbol) DO UPDATE SET "
        "last_computed_session_date = GREATEST(galadriel.compute_watermark.last_computed_session_date, "
        "EXCLUDED.last_computed_session_date), last_run_at = now(), "
        "backfill_completed = galadriel.compute_watermark.backfill_completed OR EXCLUDED.backfill_completed",
        (IND_SYMBOL, d, int(cfg.ind.CALC_VERSION), bool(backfill_completed)),
    )


def calc_version_mismatch(conn: psycopg.Connection, cfg: Config) -> int:
    """§8.10: rows under another calc_version. Never silently recomputed; the caller reports and stops."""
    r = conn.execute(
        "SELECT count(*) FROM galadriel.session_indicators WHERE symbol = %s AND calc_version <> %s",
        (IND_SYMBOL, int(cfg.ind.CALC_VERSION)),
    ).fetchone()
    return int(r[0]) if r else 0


def candle_bars(
    conn: psycopg.Connection, d: dt.date
) -> tuple[str | None, int | None, str, list[tuple[dt.datetime, float, float, float, float, float]]]:
    """(contract, lot_size, session_type, bars) for the session's near-month future (the most-traded one)."""
    rows = conn.execute(
        "SELECT symbol, sum(volume) FROM galadriel.candles_1m WHERE instrument = 'FUT' AND session_date = %s "
        "GROUP BY symbol ORDER BY sum(volume) DESC NULLS LAST, symbol LIMIT 1",
        (d,),
    ).fetchone()
    if rows is None:
        return None, None, "NORMAL", []
    sym = rows[0]
    bars = conn.execute(
        "SELECT ts, open, high, low, close, coalesce(volume, 0), lot_size, session_type FROM galadriel.candles_1m "
        "WHERE symbol = %s AND session_date = %s ORDER BY ts",
        (sym, d),
    ).fetchall()
    lot = next((int(b[6]) for b in bars if b[6] is not None), None)
    st = bars[0][7] if bars else "NORMAL"
    return (
        sym,
        lot,
        st,
        [(b[0].astimezone(IST), float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5])) for b in bars],
    )


def pending_sessions(conn: psycopg.Connection, after: dt.date | None, until: dt.date) -> list[dt.date]:
    """Sessions with stored futures candles after the watermark and without a row: the gaps (§8.6)."""
    return [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT c.session_date FROM galadriel.candles_1m c WHERE c.instrument = 'FUT' "
            "AND c.session_date > coalesce(%s, '1900-01-01'::date) AND c.session_date <= %s AND NOT EXISTS ("
            "SELECT 1 FROM galadriel.session_indicators s WHERE s.symbol = %s AND s.session_date = c.session_date) "
            "ORDER BY 1",
            (after, until, IND_SYMBOL),
        ).fetchall()
    ]


def repair_pending(  # noqa: PLR0917
    conn: psycopg.Connection, cfg: Config, after: dt.date | None, until: dt.date, bps: int, t_open: dt.time,
    t_close: dt.time,
) -> list[str]:  # fmt: skip
    """Rebuild every pending session (stored futures candles, no row) from candles, oldest first (§8.6). Shared by
    the post-session archive (tools/ob_archive.py) and the pre-session gap repair (tools/gap_repair.py)."""
    repaired = []
    for d in pending_sessions(conn, after, until):
        prior = load_prior(conn, cfg, d, bps)
        sym, slot, st, cb = candle_bars(conn, d)
        row = row_from_candles(cfg, d, st, sym, cb, prior.trailing_full_vols, prior.close, slot, t_open)
        if row is not None and write_row(conn, cfg, row):
            update_naked(conn, cfg, row)
            write_close_analysis(conn, close_analysis(conn, cfg, row, None, t_close, None))
            set_watermark(conn, cfg, d)
            repaired.append(d.isoformat())
    return repaired


def write_live_bars(
    conn: psycopg.Connection,
    contract: str,
    bars: Sequence[tuple[int, float, float, float, float, int]],
    session_type: str,
    lot_size: int | None,
) -> int:
    """Today's completed 1-minute bars from the live footprint into ``candles_1m`` (source LIVE_FEED),
    so the archive stays current with **zero** history requests on a normal day (§8.5)."""
    rows = []
    for ts_ns, o, h, lo, c, v in bars:
        t = dt.datetime.fromtimestamp(ts_ns / NS, tz=IST)
        rows.append((contract, t, "FUT", t.date(), session_type, o, h, lo, c, v, None, lot_size, "LIVE_FEED", 1))
    conn.cursor().executemany(
        "INSERT INTO galadriel.candles_1m (symbol, ts, instrument, session_date, session_type, open, high, low, "
        "close, volume, oi, lot_size, source, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT DO NOTHING",
        rows,
    )
    return len(rows)


def _f(x: Any) -> float | None:
    return None if x is None else float(x)


def load_prior(conn: psycopg.Connection, cfg: Config, today: dt.date, bars_per_session: int) -> PriorContext:
    """Everything the desk needs from history, for START (Execution §6.2B.1.1 steps 6–10)."""
    rows = conn.execute(
        "SELECT session_date, poc, vah, val, vwap, tier, high, low, close, total_volume, r1_return, vwap_state "
        "FROM galadriel.session_indicators WHERE symbol = %s AND session_date < %s ORDER BY session_date DESC "
        "LIMIT %s",
        (IND_SYMBOL, today, int(cfg.exe.CALIB_SESSIONS)),
    ).fetchall()
    ctx = PriorContext()
    # ER at the same minute over the trailing sessions (Indicators §6.7.1), from tools/derive_archive.py
    er = conn.execute(
        "SELECT payload FROM galadriel.calibration_tables WHERE name = 'er_tod' ORDER BY computed_at DESC LIMIT 1"
    ).fetchone()
    if er is not None:
        ctx.er_tod = {int(k): [float(x) for x in v] for k, v in er[0].items()}
    if not rows:
        return ctx
    last = rows[0]
    ctx.session_date, ctx.poc, ctx.vah, ctx.val, ctx.vwap = last[0], _f(last[1]), _f(last[2]), _f(last[3]), _f(last[4])
    ctx.vwap_tier, ctx.high, ctx.low, ctx.close = last[5], _f(last[6]), _f(last[7]), _f(last[8])
    ctx.trailing_full_vols = [float(r[9]) for r in rows[:20] if r[9]]
    ctx.trailing_r1 = [float(r[10]) for r in rows if r[10] is not None]
    week = today.isocalendar()[:2]
    wk = VwapAcc()
    for r in rows:
        if r[0].isocalendar()[:2] == week and r[11]:
            wk.merge(_vwap_from_state(r[11]))
    ctx.weekly = wk if wk.w else None
    lookback = int(cfg.ind.NAKED_POC_LOOKBACK)
    ctx.session_dates = [
        r[0]
        for r in conn.execute(
            "SELECT session_date FROM galadriel.session_indicators WHERE symbol = %s AND session_date < %s "
            "ORDER BY session_date DESC LIMIT %s",
            (IND_SYMBOL, today, lookback),
        ).fetchall()
    ]
    ctx.naked = [
        (r[0], float(r[1]))
        for r in conn.execute(
            "SELECT origin_date, price FROM galadriel.naked_pocs WHERE symbol = %s AND status = 'NAKED' "
            "AND origin_date < %s ORDER BY origin_date",
            (IND_SYMBOL, today),
        ).fetchall()
    ]
    # trailing within-session 1-minute log returns for the Lee–Mykland window (never across a session gap)
    k = math.ceil(math.sqrt(252 * bars_per_session))
    rets: list[float] = []
    for d in sorted(r[0] for r in rows[:3]):
        _, _, _, bars = candle_bars(conn, d)
        cl = [b[4] for b in bars]
        rets += [math.log(b / a) for a, b in pairwise(cl) if a > 0 and b > 0]
    ctx.returns_1m = rets[-k:]
    # the prior session's closing 1-minute ATR(opt.ATR_PERIOD), for the opening-type test (§6.7.4)
    if cfg.opt.ATR_PERIOD is not None:
        atr = WilderAtr(int(cfg.opt.ATR_PERIOD))
        for b in candle_bars(conn, last[0])[3]:
            atr.update(b[2], b[3], b[4])
        ctx.atr_1min = atr.value
    return ctx


def _pctile(x: float | None, sample: Sequence[float]) -> float | None:
    if x is None or len(sample) < 2:
        return None
    return 100.0 * sum(1 for s in sample if s <= x) / len(sample)


def _signed_pctile(x: float | None, sample: Sequence[float]) -> float | None:
    """§11.4 "SIGNED": the rank of a signed delta mapped onto −100…+100 (−82 = heavy net selling)."""
    p = _pctile(x, sample)
    return None if p is None else (p - 50.0) * 2


def close_analysis(  # noqa: PLR0917
    conn: psycopg.Connection,
    cfg: Config,
    row: SessionRow,
    footprint_minutes: Sequence[tuple[int, int, int]] | None,
    session_close: dt.time,
    unclassified_pct: float | None,
) -> dict[str, Any]:
    """The §11.4 row. ``footprint_minutes`` = (bar_ts_ns, delta, volume) for a live session; None for a
    candle-rebuilt one, whose flow fields are null (candles carry no aggressor side). Settlement-window
    fields stay null until the exchange config supplies the window — it is never hardcoded (§11.2)."""
    win = int(cfg.ind.CLOSE_WINDOW_MIN)
    end = dt.datetime.combine(row.session_date, session_close, IST)
    start_ns = int((end - dt.timedelta(minutes=win)).timestamp()) * NS
    close_delta = close_vol = None
    if footprint_minutes is not None:
        last = [m for m in footprint_minutes if m[0] >= start_ns]
        close_delta = sum(m[1] for m in last)
        close_vol = sum(m[2] for m in last)
    hist = conn.execute(
        "SELECT close_delta, close_volume FROM galadriel.session_close_analysis WHERE session_date < %s "
        "ORDER BY session_date DESC LIMIT %s",
        (row.session_date, int(cfg.exe.CALIB_SESSIONS)),
    ).fetchall()
    deltas = [float(r[0]) for r in hist if r[0] is not None]
    vols = [float(r[1]) for r in hist if r[1] is not None]
    v = row.vwap.value()
    rng = (
        None
        if row.high is None or row.low is None or row.high == row.low or row.close is None
        else (100.0 * (row.close - row.low) / (row.high - row.low))
    )
    unfinished = [
        [r[0], float(r[1])]
        for r in conn.execute(
            "SELECT side, price FROM galadriel.unfinished_auctions WHERE status = 'OPEN' AND session_date = %s",
            (row.session_date,),
        ).fetchall()
    ]
    zones = [
        {"lo": float(r[0]), "hi": float(r[1]), "side": r[2], "state": r[3]}
        for r in conn.execute(
            "SELECT lo, hi, side, state FROM galadriel.cluster_zones WHERE created_session = %s "
            "AND state IN ('ACTIVE', 'TESTED')",
            (row.session_date,),
        ).fetchall()
    ]
    return {
        "session_date": row.session_date,
        "close_cvd": close_delta,
        "close_delta": close_delta,
        "close_delta_pctile": _signed_pctile(close_delta, deltas),
        "close_volume": close_vol,
        "close_volume_pctile": _pctile(close_vol, vols),
        "settle_window_cvd": None,
        "settle_vwap": None,
        "close_price": row.close,
        "close_vs_vwap_pts": None if row.close is None or v is None else row.close - v,
        "close_vs_poc_pts": None if row.close is None or row.poc is None else row.close - row.poc,
        "close_in_value_area": (
            None if row.close is None or row.val is None or row.vah is None else row.val <= row.close <= row.vah
        ),
        "close_range_pctile": rng,
        "unfinished_levels": json.dumps(unfinished),
        "naked_pocs_created": json.dumps([] if row.poc is None else [row.poc]),
        "cluster_zones_open": json.dumps(zones),
        "profile_shape": row.shape,
        "close_oi_change": None,  # Options Desk (Phase 8)
        "max_pain_close": None,
        "ivp_close": None,
        "unclassified_pct": unclassified_pct,
        "profile_source": row.profile.source,
        "calc_version": int(cfg.ind.CALC_VERSION),
    }


def write_close_analysis(conn: psycopg.Connection, r: Mapping[str, Any]) -> bool:
    cols = list(r)
    res = conn.execute(
        f"INSERT INTO galadriel.session_close_analysis ({', '.join(cols)}, computed_at) VALUES "  # noqa: S608
        f"({', '.join(['%s'] * len(cols))}, now()) ON CONFLICT (session_date) DO NOTHING",
        [r[c] for c in cols],
    )
    return res.rowcount == 1


def morning_digest_inputs(conn: psycopg.Connection, today: dt.date) -> dict[str, Any] | None:
    """§11.5: deterministic inputs to the AJ morning brief. Levels to watch and context — never direction."""
    r = conn.execute(
        "SELECT session_date, close_delta_pctile, close_volume_pctile, close_in_value_area, close_vs_vwap_pts, "
        "close_price, unfinished_levels, cluster_zones_open, profile_shape FROM galadriel.session_close_analysis "
        "WHERE session_date < %s ORDER BY session_date DESC LIMIT 1",
        (today,),
    ).fetchone()
    if r is None:
        return None
    s = conn.execute(
        "SELECT vah, val FROM galadriel.session_indicators WHERE symbol = %s AND session_date = %s",
        (IND_SYMBOL, r[0]),
    ).fetchone()
    loc = None
    if s is not None and None not in (s[0], s[1], r[5]):
        loc = "above_vah" if r[5] > s[0] else "below_val" if r[5] < s[1] else "inside_va"
    naked = [
        float(x[0])
        for x in conn.execute(
            "SELECT price FROM galadriel.naked_pocs WHERE symbol = %s AND status = 'NAKED' ORDER BY origin_date DESC",
            (IND_SYMBOL,),
        ).fetchall()
    ]
    dp = None if r[1] is None else float(r[1])
    flags = []
    if dp is not None and abs(dp) >= 80:
        flags.append("CLOSE_ONE_SIDED_BUY" if dp > 0 else "CLOSE_ONE_SIDED_SELL")
    return {
        "prior_session": r[0].isoformat(),
        "close_delta_pctile": dp,
        "close_volume_pctile": None if r[2] is None else float(r[2]),
        "close_location": loc,
        "close_vs_vwap_pts": None if r[4] is None else float(r[4]),
        "unfinished": [x[1] for x in (r[6] or [])],
        "naked_pocs": naked,
        "cluster_zones": r[7] or [],
        "profile_shape": r[8],
        "flags": flags,
        "usage": "ANALYSIS_ONLY",  # permanent owner rule: never an input to entry, sizing or exits (§11.5)
    }


def write_live_state(conn: psycopg.Connection, cfg: Config, desk: IndicatorsDesk, now_ns: int) -> None:
    """Every ``STATE_SNAPSHOT_SEC``: the accumulators, so a restart resumes instead of rebuilding (§3)."""
    conn.execute(
        "INSERT INTO galadriel.live_state (symbol, session_date, snapshot_ts, state, calc_version) "
        "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (symbol, session_date) DO UPDATE SET snapshot_ts = EXCLUDED.snapshot_ts, "
        "state = EXCLUDED.state, calc_version = EXCLUDED.calc_version",
        (
            IND_SYMBOL,
            desk.session_date,
            dt.datetime.fromtimestamp(now_ns / NS, tz=IST),
            json.dumps(desk.to_state()),
            int(cfg.ind.CALC_VERSION),
        ),
    )


def read_live_state(
    conn: psycopg.Connection, cfg: Config, session_date: dt.date, now: dt.datetime
) -> dict[str, Any] | None:
    """The snapshot to resume from, only if it is at most ``STATE_SNAPSHOT_SEC`` old and of this calc_version
    (test 26); otherwise None and the caller takes the late-start path from candles (MIXED tier)."""
    r = conn.execute(
        "SELECT snapshot_ts, state, calc_version FROM galadriel.live_state WHERE symbol = %s AND session_date = %s",
        (IND_SYMBOL, session_date),
    ).fetchone()
    if r is None or int(r[2]) != int(cfg.ind.CALC_VERSION):
        return None
    if (now - r[0]).total_seconds() > float(cfg.ind.STATE_SNAPSHOT_SEC):
        return None
    return dict(r[1])


# §7.0.2 — every derived feature declares its history needs
MATURITY_FEATURES: tuple[tuple[str, int, str, tuple[str, ...]], ...] = (
    ("previous_session_levels", 1, "BACKFILLABLE", ()),
    ("closing_hour_row", 1, "BACKFILLABLE", ()),
    ("profile_maturity_median", 20, "BACKFILLABLE", ()),
    ("naked_pocs", 60, "BACKFILLABLE", ("conf_absorption_at_naked_poc", "vp_naked_poc_magnet")),
    ("r1_sigma", 60, "BACKFILLABLE", ("seas_intraday_momentum",)),
    ("footprint_sessions", 20, "LIVE_ONLY", ("fp_unfinished_auction_return", "fp_delta_divergence_reversal")),
    ("ob_prior_percentiles", 1, "LIVE_ONLY", ()),
)


def maturity_register(conn: psycopg.Connection, today: dt.date) -> list[dict[str, Any]]:
    """Recount ``data_maturity`` from the stored rows; a feature below its threshold is IMMATURE."""
    have = {
        "previous_session_levels": "SELECT count(*) FROM galadriel.session_indicators WHERE session_date < %s",
        "closing_hour_row": "SELECT count(*) FROM galadriel.session_close_analysis WHERE session_date < %s",
        "profile_maturity_median": "SELECT count(*) FROM galadriel.session_indicators WHERE session_date < %s",
        "naked_pocs": "SELECT count(*) FROM galadriel.session_indicators WHERE session_date < %s",
        "r1_sigma": "SELECT count(r1_return) FROM galadriel.session_indicators WHERE session_date < %s",
        "footprint_sessions": "SELECT count(*) FROM galadriel.session_indicators WHERE profile_source = 'FOOTPRINT' "
        "AND session_date < %s",
        "ob_prior_percentiles": "SELECT count(DISTINCT session_date) FROM galadriel.ob_session_samples "
        "WHERE session_date < %s",
    }
    out = []
    for feat, need, cls, blocks in MATURITY_FEATURES:
        r = conn.execute(have[feat], (today,)).fetchone()
        n = int(r[0]) if r else 0
        status = "READY" if n >= need else "IMMATURE"
        conn.execute(
            "INSERT INTO galadriel.data_maturity (feature, min_sessions, have_sessions, source_class, status, blocks, "
            "last_checked) VALUES (%s,%s,%s,%s,%s,%s,now()) ON CONFLICT (feature) DO UPDATE SET "
            "min_sessions = EXCLUDED.min_sessions, have_sessions = EXCLUDED.have_sessions, "
            "source_class = EXCLUDED.source_class, status = EXCLUDED.status, blocks = EXCLUDED.blocks, "
            "last_checked = now()",
            (feat, need, n, cls, status, list(blocks)),
        )
        out.append({"feature": feat, "min_sessions": need, "have": n, "status": status, "blocks": list(blocks)})
    return out


def bucket_validation(conn: psycopg.Connection, cfg: Config) -> dict[str, Any]:
    """§5.1.1, once after the backfill: median bucket count per session and the POC_WEAK rate."""
    rows = conn.execute(
        "SELECT bucket_count, poc_weak FROM galadriel.session_indicators WHERE symbol = %s ORDER BY session_date DESC "
        "LIMIT %s",
        (IND_SYMBOL, int(cfg.exe.CALIB_SESSIONS)),
    ).fetchall()
    counts = [int(r[0]) for r in rows if r[0] is not None]
    weak = [bool(r[1]) for r in rows if r[1] is not None]
    med = statistics.median(counts) if counts else None
    rate = sum(weak) / len(weak) if weak else None
    verdict = (
        None if med is None or rate is None
        else "DROP_TO_2.5" if med < 30 else "RAISE_TO_10" if rate > 1 / 3 else "KEEP_5"
    )  # fmt: skip
    return {"sessions": len(rows), "median_bucket_count": med, "poc_weak_rate": rate, "verdict": verdict}


def opening_type_from_candles(
    cfg: Config,
    bars: Sequence[tuple[dt.datetime, float, float, float, float, float]],
    session_open: dt.time,
    prior: PriorContext | None,
) -> str | None:
    """A candle-rebuilt session's opening type — only with a prior 1-minute ATR (Options Desk)."""
    if not bars or prior is None or prior.atr_1min is None:
        return None
    o_s = session_open.hour * 60 + session_open.minute
    ob = [OpenBar(b[0].hour * 60 + b[0].minute - o_s, b[2], b[3], b[4]) for b in bars]
    ind = cfg.ind
    levels = [x for x in (prior.poc, prior.vah, prior.val, prior.vwap, prior.high, prior.low, prior.close) if x]
    ot = opening_type(
        ob, bars[0][1], prior.atr_1min, int(ind.OPEN_WINDOW_MIN), float(ind.OPEN_DRIVE_ATR), float(ind.OPEN_PROBE_ATR),
        float(ind.OPEN_RETURN_TOL_ATR), int(ind.OPEN_SETTLE_MIN), int(ind.OPEN_AUCTION_CROSSES), levels,
        float(cfg.exe.CONTEXT_LEVEL_TOL_PTS), ob[min(len(ob), int(ind.OPEN_WINDOW_MIN)) - 1].close,
        prior.val, prior.vah,
    )  # fmt: skip
    return None if ot is None else ot.kind
