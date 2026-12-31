"""What the dashboard's swing view shows (owner 2026-12-21 13:55): the watchlist with its liquidity meter, a stock's
chart at 5, 15 or 30 minutes, 1 hour, 4 hours, 1 day or 1 week, its option chain and its order-book picture.

Bars are built from the stored candles (``swing_candles``; migrations/0031_swing.sql): 5-, 15- and 30-minute,
1-hour and 4-hour bars from the 1-minute candles, aligned on the session open (09:15 — so 4-hour bars are
09:15–13:15 and 13:15–15:30, as on NSE charts); daily bars as stored; weekly bars from the daily ones, Monday to
Friday. Today's minutes, before the post-session store has them, come from the history API (cached a minute).

Order flow per bar (owner 2026-12-25: delta, volume coloured by bar delta and CVD, as on the Nifty chart): the stock
future's classified minutes — stored (``swing_flow_1m``: the TBT replay for Tier A, the data-socket replay for Tier
B) and, for today, the recorder's live minutes (``state/swing/flow_live.json``, engine/plumbing/watchlist.LiveFlow).
Expected range per session (engine/ind/expected_range.py, the Nifty chart's method): σ from the previous session's
ATM IV of the stock's options (``swing_chain``), bands from the session's open. Read-only: nothing here writes."""

from __future__ import annotations

import datetime as dt
import itertools
import json
import logging
import os
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from engine.plumbing.clock import IST
from engine.plumbing.watchlist import cash_symbol, is_index

TF_MIN = {"5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240}  # 5m and 15m: owner 2026-12-25
TFS = ("5m", "15m", "30m", "1h", "4h", "1d", "1w")
LOOKBACK_DAYS = {"5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 90, "1d": 400, "1w": 1500}
OPEN_MIN = 9 * 60 + 15
LIVE_TTL_SEC = 60.0
_cache: dict[str, tuple[float, list[tuple[dt.datetime, float, float, float, float, float]]]] = {}

log = logging.getLogger(__name__)

Bar = tuple[dt.datetime, float, float, float, float, float]  # start, o, h, l, c, v


def aggregate(rows: Iterable[Bar], tf: str) -> list[dict[str, Any]]:
    """1-minute rows (oldest first) → ``tf`` bars aligned on 09:15 (intraday) / daily rows → weekly bars."""
    out: list[dict[str, Any]] = []
    key_prev = None
    for ts, o, h, lo, c, v in rows:
        t = ts.astimezone(IST)
        if tf == "1w":
            monday = t.date() - dt.timedelta(days=t.weekday())
            key: Any = monday
            start = dt.datetime.combine(monday, dt.time(0, 0), IST)
        elif tf == "1d":
            key, start = t.date(), dt.datetime.combine(t.date(), dt.time(0, 0), IST)
        else:
            m = TF_MIN[tf]
            k = (t.hour * 60 + t.minute - OPEN_MIN) // m
            key = (t.date(), k)
            start = dt.datetime.combine(t.date(), dt.time(0, 0), IST) + dt.timedelta(minutes=OPEN_MIN + k * m)
        if out and key == key_prev:
            b = out[-1]
            b["h"], b["l"], b["c"] = max(b["h"], h), min(b["l"], lo), c
            b["v"] = (b["v"] or 0) + (v or 0)
        else:
            out.append({"t": start.isoformat(), "o": o, "h": h, "l": lo, "c": c, "v": v})
            key_prev = key
    return out


def stored(conn: Any, name: str, kind: str, tf: str, since: dt.datetime, *, symbol: str | None = None) -> list[Bar]:
    """``symbol``: only that contract's bars (NIFTYFUT: the current month's future, owner 2027-01-01)."""
    base = "1d" if tf in ("1d", "1w") else "1m"
    rows = conn.execute(
        "SELECT ts, open, high, low, close, volume FROM galadriel.swing_candles WHERE underlying = %s AND kind = %s "
        "AND tf = %s AND ts >= %s AND (%s::text IS NULL OR symbol = %s) ORDER BY ts",
        (name, kind, base, since, symbol, symbol),
    ).fetchall()
    return [(r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5] or 0)) for r in rows]


def today_minutes(symbol: str, fetch: Callable[[str, dt.date], Any] | None, now: dt.datetime) -> list[Bar]:
    """Today's 1-minute candles from the history API, cached LIVE_TTL_SEC (none without a token)."""
    if fetch is None:
        return []
    hit = _cache.get(symbol)
    if hit is not None and time.time() - hit[0] < LIVE_TTL_SEC:
        return hit[1]
    try:
        resp = fetch(symbol, now.date())
    except Exception:  # the chart still draws the stored bars
        return hit[1] if hit else []
    out: list[Bar] = []
    for c in (resp or {}).get("candles") or [] if isinstance(resp, Mapping) else []:
        try:
            out.append((dt.datetime.fromtimestamp(int(c[0]), tz=IST), float(c[1]), float(c[2]), float(c[3]),
                        float(c[4]), float(c[5] or 0)))  # fmt: skip
        except (TypeError, ValueError, IndexError):
            continue
    _cache[symbol] = (time.time(), out)
    return out


def chart(
    conn: Any, name: str, tf: str, symbol: str | None, *, kind: str = "EQ",
    fetch: Callable[[str, dt.date], Any] | None = None, now: dt.datetime | None = None,
    vol_symbol: str | None = None, only_symbol: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """``vol_symbol``: today's minutes take their volume from it (an index trades none); ``only_symbol``: the stored
    bars of that contract only (NIFTYFUT's current-month future)."""
    now = now or dt.datetime.now(IST)
    since = now - dt.timedelta(days=LOOKBACK_DAYS[tf])
    rows = stored(conn, name, kind, tf, since, symbol=only_symbol)
    live = today_minutes(symbol, fetch, now) if symbol and now.weekday() < 5 else []
    if live and vol_symbol:
        fv = {b[0]: b[5] for b in today_minutes(vol_symbol, fetch, now)}
        live = [(t, o, h, lo, c, fv.get(t, v)) for t, o, h, lo, c, v in live]
    if live:
        if tf in TF_MIN:
            last = rows[-1][0] if rows else None
            rows += [b for b in live if last is None or b[0] > last]
        else:  # today's daily bar from its minutes, replacing a stored one for today
            d0 = live[0][0].date()
            day_bar = (dt.datetime.combine(d0, dt.time(0, 0), IST), live[0][1], max(b[2] for b in live),
                       min(b[3] for b in live), live[-1][4], sum(b[5] for b in live))  # fmt: skip
            rows = [r for r in rows if r[0].astimezone(IST).date() != d0] + [day_bar]
    bars = aggregate(rows, tf)
    try:  # the fund's continuous VWAP on every bar (owner 2026-12-28)
        add_vwap(conn, name, tf, bars, kind=kind, rows=rows, since=since, live=live)
    except Exception as exc:  # the chart draws without VWAP
        logging.getLogger("galadriel.swing").warning("swing vwap %s: %r", name, exc)
    return {"underlying": name, "tf": tf, "kind": kind, "bars": bars, "live_minutes": len(live)}


TRAP_TF = "15m"


def add_traps(conn: Any, state: Path, name: str, bars: list[dict[str, Any]], now: dt.datetime) -> int:
    """Marks each 15-minute bar's buyer / seller trap (engine/ob/traps.py) from the stock future's footprint: the
    stored minutes (swing_flow_1m.cells: TBT-classified for Tier A, data-socket for Tier B) and, for today before
    the post-session store, the recorder's completed live minutes (state/swing/flow_cells_<day>.jsonl). The bar
    still forming is never marked. Returns how many bars carry a trap."""
    from engine.ob.traps import footprint, mark_traps  # noqa: PLC0415

    if not bars:
        return 0
    since = dt.datetime.fromisoformat(bars[0]["t"])
    by_bar: dict[str, list[Any]] = {}
    rows = conn.execute(
        "SELECT ts, cells FROM galadriel.swing_flow_1m WHERE underlying = %s AND ts >= %s ORDER BY ts", (name, since)
    ).fetchall()
    today = now.astimezone(IST).date()
    have_today = False
    for ts, cells in rows:
        by_bar.setdefault(_bucket(ts, TRAP_TF), []).append(cells or [])
        have_today = have_today or ts.astimezone(IST).date() == today
    if not have_today:
        try:
            with (state / "swing" / f"flow_cells_{today.isoformat()}.jsonl").open() as fh:
                key = f'"{name}"'
                for line in fh:
                    if key not in line:  # a cheap filter before parsing
                        continue
                    rec = json.loads(line)
                    if rec.get("n") != name:
                        continue
                    t = dt.datetime.fromtimestamp(int(rec["m"]), tz=IST)
                    by_bar.setdefault(_bucket(t, TRAP_TF), []).append(rec.get("c") or [])
        except (OSError, ValueError):
            pass
    fps = [footprint(by_bar[b["t"]]) if b["t"] in by_bar else None for b in bars]
    last = dt.datetime.fromisoformat(bars[-1]["t"])
    forming = len(bars) - 1 if now < last + dt.timedelta(minutes=TF_MIN[TRAP_TF]) else -1
    return mark_traps(bars, fps, forming)


VWAP_WINDOW_MIN = 375  # one session of traded minutes: engine/ind/vwap.WindowVwap, as on the Nifty chart


def add_vwap(
    conn: Any, name: str, tf: str, bars: list[dict[str, Any]], *, kind: str, rows: Sequence[Bar],
    since: dt.datetime, live: Sequence[Bar],
) -> None:  # fmt: skip
    """Each bar's ``vwap``: the standard session VWAP, as Fyers and NSE charts draw it (owner 2026-12-30, replacing
    the rolling 375-minute VWAP of 2026-12-28, which did not match): typical price (H+L+C)/3 × volume accumulated
    from 09:15 and reset at each open, read at each bar's last minute; the chart draws one connected line, stepping
    to the new session's value at the open. Intraday charts: from the chart's 1-minute candles (today's live
    minutes included). Daily / weekly charts: each session's VWAP from its stored minutes; a week takes its last
    session's. None where no minute was recorded."""
    if tf in TF_MIN:
        # the standard session VWAP, as Fyers draws it (owner 2026-12-30: the rolling 375-minute VWAP did not
        # match): typical price × volume, accumulated from 09:15 each day and reset at every open
        at: dict[str, float | None] = {}
        day: dt.date | None = None
        pv = vol = 0.0
        for ts, _o, h, lo, c, v in sorted(rows, key=lambda r: r[0]):
            d = ts.astimezone(IST).date()
            if d != day:
                day, pv, vol = d, 0.0, 0.0
            if v and v > 0:
                pv += (h + lo + c) / 3 * v
                vol += v
            at[_bucket(ts, tf)] = round(pv / vol, 2) if vol > 0 else None  # the bar's last minute wins
        for b in bars:
            b["vwap"] = at.get(b["t"])
        return
    days = conn.execute(
        "SELECT (ts AT TIME ZONE 'Asia/Kolkata')::date AS d, sum((high + low + close) / 3 * volume) / "
        "nullif(sum(volume), 0) FROM galadriel.swing_candles WHERE underlying = %s AND kind = %s AND tf = '1m' "
        "AND ts >= %s AND volume > 0 GROUP BY d ORDER BY d",
        (name, kind, since),
    ).fetchall()
    by_day: dict[dt.date, float] = {r[0]: round(float(r[1]), 2) for r in days if r[1] is not None}
    if live:  # today, before the post-session store has its minutes
        pv = sum((h + lo + c) / 3 * v for _, _o, h, lo, c, v in live)
        vol = sum(v for *_, v in live)
        if vol > 0:
            by_day[live[0][0].astimezone(IST).date()] = round(pv / vol, 2)
    at2: dict[str, float] = {}
    for d in sorted(by_day):
        at2[_bucket(dt.datetime.combine(d, dt.time(12, 0), IST), tf)] = by_day[d]  # a week: its last session's
    for b in bars:
        b["vwap"] = at2.get(b["t"])


def _bucket(t: dt.datetime, tf: str) -> str:
    """The start of the ``tf`` bar holding ``t``, as ``aggregate`` names it."""
    t = t.astimezone(IST)
    if tf == "1w":
        return dt.datetime.combine(t.date() - dt.timedelta(days=t.weekday()), dt.time(0, 0), IST).isoformat()
    if tf == "1d":
        return dt.datetime.combine(t.date(), dt.time(0, 0), IST).isoformat()
    m = TF_MIN[tf]
    k = (t.hour * 60 + t.minute - OPEN_MIN) // m
    return (dt.datetime.combine(t.date(), dt.time(0, 0), IST) + dt.timedelta(minutes=OPEN_MIN + k * m)).isoformat()


FlowMin = tuple[
    dt.datetime, int, int, int, int
]  # minute start, volume, bought at the ask, sold at the bid, unclassified


def flow_minutes(
    conn: Any, state: Path, name: str, since: dt.datetime, now: dt.datetime, *, daily: bool = False,
) -> tuple[list[FlowMin], str]:  # fmt: skip
    """The stock future's classified minutes since ``since``: stored ones, then today's live ones from the recorder
    when the store has none for today. Returns (minutes oldest first, today's source: "stored" / "live" / "none")."""
    sql = (  # daily and weekly charts: one row a session (min(ts) keeps it inside the session)
        "SELECT min(ts), sum(volume), sum(buy_vol), sum(sell_vol), sum(uncl_vol) FROM galadriel.swing_flow_1m "
        "WHERE underlying = %s AND ts >= %s GROUP BY session_date ORDER BY 1"
        if daily
        else "SELECT ts, volume, buy_vol, sell_vol, uncl_vol FROM galadriel.swing_flow_1m WHERE underlying = %s "
        "AND ts >= %s ORDER BY ts"
    )
    rows = conn.execute(sql, (name, since)).fetchall()
    out: list[FlowMin] = [(r[0], int(r[1]), int(r[2]), int(r[3]), int(r[4])) for r in rows]
    today = now.astimezone(IST).date()
    if out and out[-1][0].astimezone(IST).date() == today:
        return out, "stored"
    try:
        body = json.loads((state / "swing" / "flow_live.json").read_text())
    except (OSError, ValueError):
        return out, "none"
    if body.get("day") != today.isoformat():
        return out, "none"
    live = ((body.get("stocks") or {}).get(name) or {}).get("m") or []
    for m in live:
        try:
            out.append((dt.datetime.fromtimestamp(int(m[0]), tz=IST), int(m[1]), int(m[2]), int(m[3]), int(m[4])))
        except (TypeError, ValueError, IndexError):
            continue
    return out, "live" if live else "none"


def add_flow(bars: list[dict[str, Any]], minutes: Iterable[FlowMin], tf: str) -> int:
    """Each bar's futures order flow: ``fv`` (classified volume), ``buy``, ``sell``, ``delta`` = buy − sell;
    ``delta`` None where no minute was recorded. Returns how many bars carry flow."""
    acc: dict[str, list[int]] = {}
    for ts, v, bv, sl, _u in minutes:
        a = acc.setdefault(_bucket(ts, tf), [0, 0, 0])
        a[0] += v
        a[1] += bv
        a[2] += sl
    n = 0
    for bar in bars:
        got = acc.get(bar["t"])
        if got is None:
            bar["delta"] = None
            continue
        bar["fv"], bar["buy"], bar["sell"], bar["delta"] = got[0], got[1], got[2], got[1] - got[2]
        n += 1
    return n


def prev_atm_iv(conn: Any, name: str, since: dt.date) -> dict[dt.date, float]:
    """Each session's closing ATM IV (the last snapshot of the nearest expiry, swing_chain) since ``since``."""
    rows = conn.execute(
        "SELECT DISTINCT ON (session_date) session_date, (summary->>'atm_iv')::float FROM galadriel.swing_chain "
        "WHERE underlying = %s AND session_date >= %s AND summary ? 'atm_iv' AND summary->>'atm_iv' IS NOT NULL "
        "ORDER BY session_date, expiry, ts DESC",
        (name, since),
    ).fetchall()
    return {r[0]: float(r[1]) for r in rows if r[1]}


def expected_ranges(
    minutes: Sequence[Bar], ivs: Mapping[dt.date, float], calib: Mapping[str, Any], now: dt.datetime,
    sessions: int = 30,
) -> dict[str, Any]:  # fmt: skip
    """Each session's expected-range bands (engine/ind/expected_range.bands: the Nifty chart's method) from its
    open and the PREVIOUS session's ATM IV; today's with the live projection from its high / low so far. A session
    without a previous ATM IV has none. The calibration table is the Nifty one ("iv"): it is not yet calibrated on
    the stocks, and the bands say so."""
    from engine.ind.expected_range import bands, sigma_of  # noqa: PLC0415

    by_day: dict[dt.date, list[Bar]] = {}
    for b in minutes:
        by_day.setdefault(b[0].astimezone(IST).date(), []).append(b)
    days = sorted(by_day)
    today = now.astimezone(IST).date()
    out: list[dict[str, Any]] = []
    cur = None
    for d in days[-sessions:]:
        prev = [k for k in ivs if k < d]
        if not prev:
            continue
        sig, table = sigma_of(None, ivs[max(prev)])
        rows = by_day[d]
        o, h, lo = rows[0][1], max(r[2] for r in rows), min(r[3] for r in rows)
        live = d == today
        t_now = now.astimezone(IST)
        minute = t_now.hour * 60 + t_now.minute - OPEN_MIN
        eb = bands(o, sig, table, calib, h if live else None, lo if live else None, minute if live else None)
        if eb is None:
            continue
        eb |= {"day": d.isoformat(), "iv_prev": round(ivs[max(prev)], 2), "iv_day": max(prev).isoformat()}
        if live:
            cur = eb
        else:
            eb["actual"] = {"high": round(h, 2), "low": round(lo, 2)}
            out.append(eb)
    return {"today": cur, "days": out, "calibration": "Nifty ATM-IV table (8 years); not yet calibrated on stocks"}


def chart_line(conn: Any, state: Path, name: str) -> tuple[str, str | None]:
    """The instrument a watchlist chart draws: the cash line for a stock; for an index entry the **current month's
    future** (owner 2027-01-01: NIFTY FUT JAN, then FEB, …) — the recorder's contract of the day (it rolls to the next
    month once the current one has expired), else the latest stored one."""
    if not is_index(name):
        return "EQ", cash_symbol(name)
    try:
        st = (json.loads((state / "swing" / "quotes.json").read_text()).get("stocks") or {}).get(name) or {}
        if st.get("fut_symbol"):
            return "FUT", str(st["fut_symbol"])
    except (OSError, ValueError):
        pass
    r = conn.execute(
        "SELECT symbol FROM galadriel.swing_candles WHERE underlying = %s AND kind = 'FUT' ORDER BY ts DESC LIMIT 1",
        (name,),
    ).fetchone()
    return "FUT", (str(r[0]) if r else None)


def line_quote(entry: Mapping[str, Any] | None, name: str) -> dict[str, Any]:
    """The live quote of the chart's instrument (quotes.json entry): the future for an index entry, else the cash."""
    q = (entry or {}).get("FUT" if is_index(name) else "EQ")
    return dict(q) if isinstance(q, Mapping) else {}


def chart_with_levels(conn: Any, state: Path, name: str, tf: str, **kw: Any) -> dict[str, Any]:
    kind, sym = chart_line(conn, state, name)
    if kind == "FUT":
        body = chart(conn, name, tf, sym, kind="FUT", only_symbol=sym, **kw)
        body["contract"] = sym
    else:
        body = chart(conn, name, tf, sym, **kw)
    now = kw.get("now") or dt.datetime.now(IST)
    bars = body["bars"]
    try:  # order flow per bar (owner 2026-12-25)
        since = dt.datetime.fromisoformat(bars[0]["t"]) if bars else now - dt.timedelta(days=LOOKBACK_DAYS[tf])
        mins, src = flow_minutes(conn, state, name, since, now, daily=tf not in TF_MIN)
        body["flow"] = {"bars": add_flow(bars, mins, tf), "today": src, "instrument": "FUT"}
    except Exception as exc:  # the chart draws without flow
        log.warning("swing flow %s: %r", name, exc)
        body["flow"] = {"bars": 0, "today": "none", "note": f"order flow failed: {exc!r}"[:200]}
    if tf == TRAP_TF:
        try:  # buyer / seller traps from the footprint (owner 2026-12-30): the 15-minute chart only
            body["traps"] = add_traps(conn, state, name, bars, now)
        except Exception as exc:
            log.warning("swing traps %s: %r", name, exc)
    if tf in TF_MIN:
        try:  # the expected range of each session, as on the Nifty chart
            from engine.ind.expected_range import load_calib  # noqa: PLC0415

            d0 = dt.datetime.fromisoformat(bars[0]["t"]).date() if bars else now.date()
            day_rows = [(dt.datetime.fromisoformat(b["t"]), b["o"], b["h"], b["l"], b["c"], b["v"] or 0) for b in bars]
            ivs = prev_atm_iv(conn, name, d0 - dt.timedelta(days=7))
            body["expected_range"] = expected_ranges(day_rows, ivs, load_calib(state / "expected_range_calib.json"),
                                                     now)  # fmt: skip
        except Exception as exc:
            log.warning("swing expected range %s: %r", name, exc)
            body["expected_range"] = None
    try:
        lv = levels(conn, state, name)
    except Exception as exc:  # the chart draws without levels
        lv = {"levels": [], "note": f"swing levels failed: {exc!r}"[:200]}
    body["levels"] = lv.get("levels") or []
    body["levels_at"] = lv.get("computed_at")
    body["levels_chain"] = lv.get("chain_source")
    body["levels_note"] = lv.get("note")
    body["atr_daily"] = lv.get("atr")
    return body


_levels_cache: dict[str, tuple[float, dict[str, Any]]] = {}
LEVELS_TTL_SEC = 55.0  # levels follow the options as they change (owner 2026-12-21 20:57)
_option_maps: dict[str, tuple[dt.date, Any]] = {}  # one options map per stock and session: hold / replace rules apply


def levels(conn: Any, state: Path, name: str) -> dict[str, Any]:
    """The stock's swing support / resistance (engine/ind/swing_levels.py: the S/R engine's method on swing inputs,
    top 3 a side), cached LEVELS_TTL_SEC."""
    from engine.ind.swing_levels import swing_levels  # noqa: PLC0415

    hit = _levels_cache.get(name)
    if hit is not None and time.time() - hit[0] < LEVELS_TTL_SEC:
        return hit[1]
    now = dt.datetime.now(IST)
    from engine.ind.swing_levels import SWING_WALL_RANGE  # noqa: PLC0415
    from engine.opt.option_levels import OptionLevels  # noqa: PLC0415

    om = _option_maps.get(name)
    if om is None or om[0] != now.date():
        om = (now.date(), OptionLevels(wall_range=SWING_WALL_RANGE))
        _option_maps[name] = om
    kind, sym = chart_line(conn, state, name)
    only = sym if kind == "FUT" else None
    d_rows = stored(conn, name, kind, "1d", now - dt.timedelta(days=400), symbol=only)
    daily = [{"date": t.astimezone(IST).date().isoformat(), "o": o, "h": h, "l": lo, "c": c, "v": v}
             for t, o, h, lo, c, v in d_rows]  # fmt: skip
    minutes = stored(conn, name, kind, "1m", now - dt.timedelta(days=90), symbol=only)
    obs = conn.execute(
        "SELECT session_date, summary FROM galadriel.swing_ob_daily WHERE underlying = %s ORDER BY session_date DESC "
        "LIMIT 20",
        (name,),
    ).fetchall()
    dd = conn.execute(
        "SELECT session_date, sum(volume), sum(delta) FROM galadriel.swing_flow_1m WHERE underlying = %s AND "
        "session_date >= %s GROUP BY session_date",
        (name, (now - dt.timedelta(days=90)).date()),
    ).fetchall()
    opt = options(conn, state, name)
    comb = opt.get("combined") or {}
    basis = index_basis(conn, state, name, sym) if kind == "FUT" else 0.0
    if basis:  # the chain is in index points: the levels are drawn on the future, so its strikes move by the basis
        comb = shift_chain(comb, basis)
    ctx = {
        "daily": daily,
        "today": now.date(),
        # the live spot splits supports from resistances while the session runs (stored chains: the last close)
        "last": comb.get("spot") if opt.get("source") == "LIVE" else None,
        "minutes": [(t.astimezone(IST), o, h, lo, c, v) for t, o, h, lo, c, v in minutes],
        "chain": comb,
        "option_map": om[1],
        "ob_days": [{"date": r[0].isoformat(), "summary": r[1]} for r in obs],
        "day_delta": {r[0].isoformat(): {"volume": float(r[1] or 0), "delta": float(r[2] or 0)} for r in dd},
    }
    out = swing_levels(ctx)
    exps = opt.get("expiries") or []
    try:  # each level's GEX from the nearest expiry (owner 2027-01-01)
        g0 = exps[0].get("gex") if exps else None
        if g0 and basis:
            g0 = {
                **g0,
                "per": [[k + basis, v] for k, v in g0.get("per") or []],
                **{k: (g0[k] + basis if g0.get(k) is not None else None) for k in ("flip", "call_wall", "put_wall")},
            }
        level_gex(out.get("levels") or [], g0)
        out["gex_expiry"] = str(exps[0].get("expiry"))[:10] if exps else None
        out["gex"] = None if not g0 else {k: g0.get(k) for k in ("regime", "net_cr", "flip", "call_wall", "put_wall")}
    except Exception as exc:  # the levels show without it
        logging.getLogger("galadriel.swing").warning("level gex %s: %r", name, exc)
    # which order-book evidence the confirmation had: TBT (50-level depth) or L1 (Tier B: data socket only)
    out["data_tier"] = "TBT" if any((r[1] or {}).get("data_tier") != "L1" for r in obs if r[1]) else "L1"
    out["computed_at"] = now.isoformat(timespec="seconds")  # when these levels were computed (the table shows it)
    out["chain_source"] = opt.get("source")  # LIVE: from the live chains; STORED: the last stored snapshot
    out["instrument"], out["contract"], out["basis"] = kind, sym, round(basis, 2)
    _levels_cache[name] = (time.time(), out)
    return out


QUOTE_MAX_AGE_SEC = 30.0


def index_basis(conn: Any, state: Path, name: str, fut_symbol: str | None) -> float:
    """Future − index for an index entry: from the live quotes when fresh, else the last stored minute of both."""
    try:
        q = json.loads((state / "swing" / "quotes.json").read_text())
        st = (q.get("stocks") or {}).get(name) or {}
        f, e = st.get("FUT") or {}, st.get("EQ") or {}
        if f.get("ltp") and e.get("ltp") and time.time() - min(float(f.get("ts") or 0), float(e.get("ts") or 0)) < 120:
            return float(f["ltp"]) - float(e["ltp"])
    except (OSError, ValueError):
        pass
    r = conn.execute(
        "SELECT f.close - e.close FROM galadriel.swing_candles f JOIN galadriel.swing_candles e ON e.underlying = "
        "f.underlying AND e.kind = 'EQ' AND e.tf = '1m' AND e.ts = f.ts WHERE f.underlying = %s AND f.kind = 'FUT' "
        "AND f.tf = '1m' AND (%s::text IS NULL OR f.symbol = %s) ORDER BY f.ts DESC LIMIT 1",
        (name, fut_symbol, fut_symbol),
    ).fetchone()
    return float(r[0]) if r and r[0] is not None else 0.0


def shift_chain(comb: Mapping[str, Any], basis: float) -> dict[str, Any]:
    """The combined chain with its strikes and spot moved by ``basis`` points (index → future terms)."""
    out = dict(comb)
    out["strikes"] = [{**k, "strike": float(k["strike"]) + basis} for k in comb.get("strikes") or []]
    if comb.get("spot") is not None:
        out["spot"] = float(comb["spot"]) + basis
    return out


def quote(state: Path, name: str, now: float | None = None) -> dict[str, Any]:
    """The stock's live price from the recorder's data socket (state/swing/quotes.json): the cash line and the future,
    each with its age; null while the recorder is not streaming (or the quote is older than QUOTE_MAX_AGE_SEC)."""
    now = time.time() if now is None else now
    try:
        d = json.loads((state / "swing" / "quotes.json").read_text())
    except (OSError, ValueError):
        return {"underlying": name, "EQ": None, "FUT": None, "lot": None}
    st = (d.get("stocks") or {}).get(name) or {}
    out: dict[str, Any] = {"underlying": name, "lot": st.get("lot"), "tick": st.get("tick")}
    for kind in ("EQ", "FUT"):
        q = st.get(kind)
        fresh = (
            isinstance(q, dict) and isinstance(q.get("ts"), int | float) and now - float(q["ts"]) <= QUOTE_MAX_AGE_SEC
        )
        out[kind] = {**q, "age": round(now - float(q["ts"]), 1)} if fresh and isinstance(q, dict) else None
    out["chart"] = out["FUT"] if is_index(name) else out["EQ"]  # the chart's instrument (NIFTYFUT: the future)
    return out


def picks(conn: Any, state: Path, name: str) -> dict[str, Any]:
    """Which call or put to buy for the swing (engine/opt/swing_picks.py): the levels, the chain and its greeks."""
    from engine.opt.swing_picks import swing_picks  # noqa: PLC0415

    lv = levels(conn, state, name)
    opt = options(conn, state, name)
    q = quote(state, name)
    spot = (q.get("EQ") or {}).get("ltp") or lv.get("last")
    out = swing_picks(
        None if spot is None else float(spot), lv.get("atr"), lv.get("levels") or [], opt.get("expiries") or [],
        at=dt.datetime.now(IST), lot=q.get("lot"),
    )  # fmt: skip
    out["underlying"] = name
    out["source"] = opt.get("source")
    return out


def watchlist(conn: Any, names: Sequence[str], state: Path | None = None) -> list[dict[str, Any]]:
    """Each stock's latest liquidity grade and its last two daily closes; the live price and change from the data
    socket (state/swing/quotes.json) while the recorder streams."""
    live: dict[str, Any] = {}
    if state is not None:
        try:
            q = json.loads((state / "swing" / "quotes.json").read_text())
            if time.time() - float(q.get("ts") or 0) <= QUOTE_MAX_AGE_SEC:
                live = q.get("stocks") or {}
        except (OSError, ValueError):
            live = {}
    from engine.ind.sr_touch import read_flags  # noqa: PLC0415

    flags = read_flags(state / "swing" / SR_FLAGS_FILE) if state is not None else {}
    bias = read_bias(state) if state is not None else {}
    picks_ = read_shortlist(state) if state is not None else {}
    tmarks = read_trap_marks(state) if state is not None else {}
    out = []
    for n in names:
        liq = conn.execute(
            "SELECT grade, metrics, session_date FROM galadriel.swing_liquidity WHERE underlying = %s "
            "ORDER BY session_date DESC LIMIT 1",
            (n,),
        ).fetchone()
        px = conn.execute(
            "SELECT close FROM galadriel.swing_candles WHERE underlying = %s AND kind = %s AND tf = '1d' "
            "ORDER BY ts DESC LIMIT 2",
            (n, "FUT" if is_index(n) else "EQ"),
        ).fetchall()
        last = float(px[0][0]) if px else None
        prev = float(px[1][0]) if len(px) > 1 else None
        eq = line_quote(live.get(n), n)
        if eq.get("ltp"):  # in the session: the live price against the previous close
            prev = float(eq["prev_close"]) if eq.get("prev_close") else last
            last = float(eq["ltp"])
        out.append({
            "name": n,
            "liquidity": None if liq is None else liq[0],
            "liquidity_why": None if liq is None else (liq[1] or {}).get("why"),
            "liquidity_date": None if liq is None else liq[2].isoformat(),
            "last": last,
            "change_pct": None if last is None or not prev else round((last / prev - 1) * 100, 2),
            # the side of its S/R the price last met (owner 2026-12-28): "S" / "R" until the opposite side is met
            "sr": flags.get(n),
            # the side whose option premiums hold up (owner 2026-12-28): "CE" / "PE" / None (balanced)
            "bias": bias.get(n),
            # the day-trade shortlist (owner 2026-12-30): selected ✓, its score and the checks behind it
            "pick": picks_.get(n),
            # traps at a support / resistance zone today (owner 2026-12-30): the S / R letter is boxed, for the day
            "trap_marks": tmarks.get(n) or [],
        })  # fmt: skip
    return out


def live_chain(state: Path, name: str, max_age_sec: float = 120.0) -> dict[str, Any] | None:
    """The recorder's latest poll of the stock's chain (``<state>/swing/chain_<NAME>.json``), if fresh."""
    p = state / "swing" / f"chain_{name}.json"
    try:
        if time.time() - p.stat().st_mtime > max_age_sec:
            return None
        obj = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


CHANGE_WINDOWS_MIN = (15, 60)


def oi_changes(hist: Sequence[Any], strikes: Sequence[Mapping[str, Any]], ns: int) -> dict[str, Any]:
    """Each strike's call / put OI change over the last 15 and 60 minutes and since the session's first poll, from
    the recorder's intraday OI history (owner 2026-12-21 20:57: options tracked as they change)."""
    out: dict[str, Any] = {}
    if not hist:
        return out
    for mins in (*CHANGE_WINDOWS_MIN, 0):
        ref = next((h for h in reversed(hist) if ns - int(h[0]) >= mins * 60 * 1000000000), None) if mins else hist[0]
        if ref is None:
            continue
        base = ref[1]
        tag = f"{mins}m" if mins else "open"
        for k in strikes:
            b = base.get(str(k["strike"]))
            if b is None:
                continue
            d = out.setdefault(str(k["strike"]), {})
            d[f"ce_{tag}"] = float(k.get("ce_oi") or 0) - float(b[0] or 0)
            d[f"pe_{tag}"] = float(k.get("pe_oi") or 0) - float(b[1] or 0)
    return out


def live_snaps(state: Path, name: str, max_age_sec: float = 120.0) -> list[dict[str, Any]]:
    """The recorder's live chains of the stock (state/swing/chain_<NAME>.json), one snapshot per expiry, with
    their intraday OI changes; [] when there is no live chain file at most ``max_age_sec`` old."""
    from engine.plumbing.swing_store import _ddmmyyyy, chain_snapshot, chain_summary  # noqa: PLC0415

    out: list[dict[str, Any]] = []
    live = live_chain(state, name, max_age_sec)
    exps = live.get("expiries") if isinstance(live, dict) else None
    if isinstance(exps, dict):
        for e in exps.values():
            if not isinstance(e, Mapping):
                continue
            if isinstance(e.get("strikes"), list):
                exp, spot, strikes = _ddmmyyyy(e.get("expiry")), e.get("spot"), list(e["strikes"])
                summary = chain_summary(strikes, spot)
            elif isinstance(e.get("resp"), Mapping):
                exp, spot, summary, strikes = chain_snapshot(e["resp"], e.get("expiry"))
            else:
                continue
            if exp is None:
                continue
            ns = int(e.get("ns") or 0)
            ch = oi_changes(e.get("hist") or [], strikes, ns)
            for k in strikes:
                k.update(ch.get(str(k["strike"]), {}))
            ts = dt.datetime.fromtimestamp(ns / 1e9, tz=IST).isoformat() if ns else None
            out.append({"expiry": exp, "spot": spot, "summary": summary, "strikes": strikes, "ts": ts,
                        "source": "LIVE"})  # fmt: skip
    return sorted(out, key=lambda x: x["expiry"])


def chain_set(conn: Any, state: Path, name: str) -> list[dict[str, Any]]:
    """The stock's three monthly expiries (current, next, the month after; owner 2026-12-21 19:42): the recorder's
    live chains (polled every WATCHLIST_CHAIN_SEC) with their intraday OI changes when fresh, else the latest stored
    snapshot of each live expiry."""
    out = live_snaps(state, name)
    if out:
        return out
    today = dt.datetime.now(IST).date()
    rows = conn.execute(
        "SELECT DISTINCT ON (expiry) expiry, ts, spot, summary, strikes FROM galadriel.swing_chain "
        "WHERE underlying = %s AND expiry >= %s ORDER BY expiry, ts DESC LIMIT 3",
        (name, today),
    ).fetchall()
    return [{"expiry": r[0], "ts": r[1].isoformat(), "spot": None if r[2] is None else float(r[2]),
             "summary": r[3], "strikes": r[4], "source": "STORED"} for r in rows]  # fmt: skip


def options(conn: Any, state: Path, name: str) -> dict[str, Any]:
    """Each expiry's chain and the three combined for the swing horizon (swing_store.combine_chains)."""
    from engine.plumbing.swing_store import chain_summary, combine_chains, fill_greeks  # noqa: PLC0415

    snaps = chain_set(conn, state, name)
    now = dt.datetime.now(IST)
    today = now.date()
    for sn in snaps:  # stock chains come without IV and greeks: compute them (swing_store.fill_greeks)
        exp = sn.get("expiry")
        exp_d = exp if isinstance(exp, dt.date) else dt.date.fromisoformat(str(exp)[:10]) if exp else None
        at = dt.datetime.fromisoformat(sn["ts"]) if sn.get("ts") else now
        if exp_d is not None and fill_greeks(sn.get("strikes") or [], sn.get("spot"), exp_d, at):
            sn["summary"] = {**(sn.get("summary") or {}), **chain_summary(sn["strikes"], sn.get("spot"))}
        try:
            sn["gex"] = chain_gex(sn.get("strikes") or [], sn.get("spot"), exp_d, at)
        except Exception:  # the chain still shows without it
            sn["gex"] = None
    comb = combine_chains(snaps, today) if snaps else None
    return {"underlying": name, "expiries": snaps, "combined": comb,
            "source": snaps[0]["source"] if snaps else None}  # fmt: skip


GEX_SCAN_FRAC = 0.05  # the flip scan: ± this share of the spot
GEX_TOP = 5


def chain_gex(
    strikes: Sequence[Mapping[str, Any]], spot: Any, expiry: dt.date | None, at: dt.datetime
) -> dict[str, Any] | None:
    """One expiry's gamma exposure (engine/opt/gex.py, owner 2027-01-01): rupees of delta per 1 % move of the
    underlying, γ recomputed at the spot (Black-76) × OI (Fyers OI is in units, so no lot multiplier) × spot² × 0.01,
    calls + and puts − (the GEX_SIGN_CONVENTION, dealers long calls and short puts — a modelling convention, not an
    observed position: flagged UNVALIDATED_CONVENTION). Net GEX, the flip (the price where net GEX changes sign,
    within ± GEX_SCAN_FRAC), the call wall (the biggest + GEX above), the put wall (the biggest − GEX below) and the
    strikes with the most GEX either way."""
    from engine.core import black76_greeks  # noqa: PLC0415
    from engine.opt.gex import Strike, gex_reading  # noqa: PLC0415
    from engine.plumbing.swing_store import EXPIRY_CLOSE  # noqa: PLC0415

    if not strikes or spot is None or expiry is None or float(spot) <= 0:
        return None
    px = float(spot)
    t = (dt.datetime.combine(expiry, EXPIRY_CLOSE, IST) - at.astimezone(IST)).total_seconds() / (365.0 * 86400)
    if t <= 0:
        return None
    legs: list[Any] = []
    for k in strikes:
        for side, kind in (("ce", "CE"), ("pe", "PE")):
            oi, iv = float(k.get(f"{side}_oi") or 0), float(k.get(f"{side}_iv") or 0)
            if oi > 0 and iv > 0:
                legs.append(Strike(float(k["strike"]), kind, oi, iv / 100 if iv > 3 else iv, None))
    if not legs:
        return None
    ks = sorted({x.strike for x in legs})
    step = min((b - a for a, b in itertools.pairwise(ks) if b > a), default=px * 0.01)
    conv = "DEALER_LONG_CALLS_SHORT_PUTS"
    r = gex_reading(legs, px, t, 1.0, step, px * GEX_SCAN_FRAC, conv, False, None, 300.0)
    per: dict[float, float] = {}
    for x in legs:
        g = black76_greeks(x.kind, px, x.strike, t, x.iv)
        if g is not None:
            per[x.strike] = per.get(x.strike, 0.0) + g.gamma * x.oi * px * px * 0.01 * (1 if x.kind == "CE" else -1)
    net = r.net.get(conv)
    top = sorted(per.items(), key=lambda kv: -abs(kv[1]))[:GEX_TOP]
    return {
        "net": None if net is None else round(net), "net_cr": None if net is None else round(net / 1e7, 2),
        "regime": None if net is None else "POSITIVE" if net > 0 else "NEGATIVE",
        "flip": None if r.flip.get(conv) is None else round(float(r.flip[conv]), 2),  # type: ignore[arg-type]
        "call_wall": r.call_wall, "put_wall": r.put_wall, "convention": conv, "flags": list(r.flags),
        "top": [{"strike": k, "gex_cr": round(v / 1e7, 2)} for k, v in top],
        "step": step, "per": [[k, round(v / 1e7, 3)] for k, v in sorted(per.items())],
    }  # fmt: skip


def level_gex(zones: Sequence[dict[str, Any]], gex: Mapping[str, Any] | None) -> None:
    """Each level's gamma exposure (owner 2027-01-01): the nearest expiry's GEX of the strikes inside the level's
    zone (± half a strike step; the nearest strike within one step when none falls inside), ₹ crore per 1 % move,
    set as ``gex_cr`` (None without a chain). Positive: dealers' hedging tends to damp moves at the level (price
    tends to stall or pin there); negative: it tends to amplify them (price tends to move fast through it)."""
    per = [(float(k), float(v)) for k, v in (gex or {}).get("per") or []]
    step = float((gex or {}).get("step") or 0)
    for z in zones:
        z["gex_cr"] = None
        if not per or step <= 0:
            continue
        lo = float(z.get("low") or z["price"]) - step / 2
        hi = float(z.get("high") or z["price"]) + step / 2
        inside = [v for k, v in per if lo <= k <= hi]
        if not inside:
            near = min(per, key=lambda kv: abs(kv[0] - float(z["price"])))
            inside = [near[1]] if abs(near[0] - float(z["price"])) <= step else []
        if inside:
            z["gex_cr"] = round(sum(inside), 2)


def orderbook(conn: Any, name: str) -> dict[str, Any]:
    """The latest session's order-book picture and its order flow (delta, CVD, volume shares)."""
    r = conn.execute(
        "SELECT session_date, symbol, summary, quality FROM galadriel.swing_ob_daily WHERE underlying = %s "
        "ORDER BY session_date DESC LIMIT 1",
        (name,),
    ).fetchone()
    if r is None:
        return {"underlying": name, "session_date": None}
    f = conn.execute(
        "SELECT sum(volume), sum(buy_vol), sum(sell_vol), sum(uncl_vol), sum(delta) FROM galadriel.swing_flow_1m "
        "WHERE underlying = %s AND session_date = %s",
        (name, r[0]),
    ).fetchone()
    flow = None
    if f and f[0]:
        flow = {"volume": int(f[0]), "buy": int(f[1] or 0), "sell": int(f[2] or 0), "uncl": int(f[3] or 0),
                "delta": int(f[4] or 0)}  # fmt: skip
    return {"underlying": name, "session_date": r[0].isoformat(), "symbol": r[1], "summary": r[2], "quality": r[3],
            "flow": flow}  # fmt: skip


SR_FLAGS_FILE = "sr_flags.json"
BIAS_FILE = "premium_bias.json"
BIAS_EVERY_SEC = 15.0
BIAS_MAX_AGE_SEC = 18 * 3600.0


def bias_all(state: Path, names: Sequence[str]) -> dict[str, Any]:
    """Every watchlist stock's stronger premium side from its live chain (engine/opt/premium_bias.py), saved to
    state/swing/premium_bias.json so the last session's reading shows after hours. Stocks without a live chain keep
    their saved reading."""
    from engine.opt.premium_bias import premium_bias  # noqa: PLC0415

    path = state / "swing" / BIAS_FILE
    try:
        out: dict[str, Any] = dict(json.loads(path.read_text()).get("stocks") or {})
    except (OSError, ValueError):
        out = {}
    today = dt.datetime.now(IST).date()
    for n in names:
        snaps = live_snaps(state, n, BIAS_MAX_AGE_SEC)  # after the close: the session's last poll
        b = premium_bias(snaps, today)
        if b is not None:
            out[n] = b
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"ts": time.time(), "stocks": out}, separators=(",", ":")))
        os.replace(tmp, path)
    except OSError:
        pass
    return out


def read_bias(state: Path) -> dict[str, Any]:
    try:
        return dict(json.loads((state / "swing" / BIAS_FILE).read_text()).get("stocks") or {})
    except (OSError, ValueError):
        return {}


def sr_loop(state: Path, names: Sequence[str], stop: Any, every: float = 3.0) -> None:
    """The watchlist's S / R letters (owner 2026-12-28; engine/ind/sr_touch.py): every ``every`` seconds in the
    session (09:15–15:30 IST, weekdays) each stock's live price (state/swing/quotes.json) against its current
    levels (the minute refresh's cache) — gateway background thread."""
    from engine.ind.sr_touch import SRTouch  # noqa: PLC0415

    tracker = SRTouch(state / "swing" / SR_FLAGS_FILE)
    lg = logging.getLogger("galadriel.swing")
    last_bias = 0.0
    try:  # the CE / PE marks (owner 2026-12-28): once at start, then every BIAS_EVERY_SEC in the session
        bias_all(state, names)
        last_bias = time.time()
    except Exception:
        lg.warning("premium bias failed", exc_info=True)
    while not stop.is_set():
        now = dt.datetime.now(IST)
        if now.weekday() < 5 and dt.time(9, 15) <= now.time() <= dt.time(15, 30) and \
                time.time() - last_bias >= BIAS_EVERY_SEC:  # fmt: skip
            try:
                bias_all(state, names)
            except Exception:
                lg.warning("premium bias failed", exc_info=True)
            last_bias = time.time()
        if now.weekday() < 5 and dt.time(9, 15) <= now.time() <= dt.time(15, 30):
            try:
                q = json.loads((state / "swing" / "quotes.json").read_text())
                fresh = time.time() - float(q.get("ts") or 0) <= QUOTE_MAX_AGE_SEC
                stocks = (q.get("stocks") or {}) if fresh else {}
                for n in names:
                    hit = _levels_cache.get(n)
                    eq = line_quote(stocks.get(n), n)
                    if hit is None or not eq.get("ltp"):
                        continue
                    lv = hit[1]
                    tracker.update(n, float(eq["ltp"]), lv.get("levels") or [], lv.get("atr"))
            except (OSError, ValueError):
                pass  # the recorder is not streaming: nothing to compare
            except Exception:
                lg.warning("swing S/R letters failed", exc_info=True)
        stop.wait(every)


SHORTLIST_FILE = "shortlist.json"
_day_stats: dict[str, tuple[dt.date, float, float, str | None]] = {}  # name → (day, ATR14, avg vol 20, grade)


_or: dict[str, tuple[dt.date, float, float]] = {}  # name → (day, first-15-minute high, low)
_sticky: dict[str, dict[str, Any]] = {}  # name → {"day", "side", "since"}: shortlisted at some point today
_fvw: dict[str, list[float]] = {}  # name → [Σ price × qty, Σ qty] of today's futures prints
_fvw_state: dict[str, Any] = {"day": None, "offset": 0}


def futures_vwap(state: Path, today: dt.date) -> dict[str, float]:
    """Each stock future's VWAP today from the recorder's completed-minute footprints (flow_cells_<day>.jsonl),
    read incrementally from where the last call stopped."""
    if _fvw_state["day"] != today:
        _fvw.clear()
        _fvw_state.update(day=today, offset=0)
    path = state / "swing" / f"flow_cells_{today.isoformat()}.jsonl"
    try:
        with path.open() as fh:
            fh.seek(int(_fvw_state["offset"]))
            for line in fh:
                if not line.endswith("\n"):
                    break  # a line still being written
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                a = _fvw.setdefault(str(rec.get("n")), [0.0, 0.0])
                for c in rec.get("c") or []:
                    q = float(c[1]) + float(c[2]) + float(c[3])
                    a[0] += float(c[0]) * q
                    a[1] += q
                _fvw_state["offset"] = int(_fvw_state["offset"]) + len(line.encode())
    except OSError:
        pass
    return {n: a[0] / a[1] for n, a in _fvw.items() if a[1] > 0}


def _tick(p: dict[str, Any], st: dict[str, Any] | None, eq: Mapping[str, Any], orr: Any) -> None:
    """The ✓ colour (owner 2026-12-30 10:47): a stock shortlisted at any point today stays listed. Green: ready;
    amber: in play but wait; red: its momentum has faded (no longer in play for the side it was shortlisted on);
    gray: it has given up its opening move (back past the first-15-minute range or the wrong side of VWAP).
    Momentum returning turns it back."""
    if st is None:
        p["tick"] = ("green" if p.get("ready") else "amber") if p["selected"] else None
        return
    side, ltp, atp = st["side"], float(eq.get("ltp") or 0), eq.get("atp")
    gone = []
    if orr is not None:
        if side == "CE" and ltp < orr[2]:
            gone.append(f"back below the first-15-min low {orr[2]:,.2f}")
        if side == "PE" and ltp > orr[1]:
            gone.append(f"back above the first-15-min high {orr[1]:,.2f}")
    if atp is not None:
        if side == "CE" and ltp < float(atp):
            gone.append(f"below VWAP {float(atp):,.2f}")
        if side == "PE" and ltp > float(atp):
            gone.append(f"above VWAP {float(atp):,.2f}")
    since = dt.datetime.fromisoformat(st["since"]).strftime("%H:%M")
    if gone:
        p["tick"], note = "gray", f"OPENING MOVE GIVEN UP ({'; '.join(gone)})"
    elif p["selected"] and p["side"] == side:
        p["tick"], note = ("green", "READY") if p.get("ready") else ("amber", "in play, wait")
    else:
        p["tick"], note = "red", f"MOMENTUM FADED (no longer in play for {side})"
    p["sticky"] = {"side": side, "since": st["since"]}
    p["why"] = f"Shortlisted at {since} for {side} — now {note}. " + p["why"]


def _load_sticky(state: Path, today: dt.date) -> None:
    """Today's sticky shortlist from the saved file (survives restarts), plus any names added by hand in
    state/swing/shortlist_add_<day>.json ({name: {"side": "CE" | "PE", "since": iso}})."""
    try:
        added = json.loads((state / "swing" / f"shortlist_add_{today.isoformat()}.json").read_text())
    except (OSError, ValueError):
        added = {}
    for k, v in added.items() if isinstance(added, dict) else []:
        if k not in _sticky and isinstance(v, dict) and v.get("side") in ("CE", "PE"):
            since = str(v.get("since") or dt.datetime.now(IST).isoformat(timespec="seconds"))
            _sticky[k] = {"day": today.isoformat(), "side": v["side"], "since": since}
    if _sticky and all(v["day"] == today.isoformat() for v in _sticky.values()) and "_loaded" in _fvw_state:
        return
    _fvw_state["_loaded"] = True
    for k in [k for k, v in _sticky.items() if v["day"] != today.isoformat()]:
        del _sticky[k]
    try:
        saved = json.loads((state / "swing" / SHORTLIST_FILE).read_text()).get("sticky") or {}
    except (OSError, ValueError):
        saved = {}
    for k, v in saved.items():
        if k not in _sticky and isinstance(v, dict) and v.get("day") == today.isoformat():
            _sticky[k] = v


OR_PER_RUN = 12  # history calls a minute for the opening ranges, paced 1 a second (market-hours rule)


def _opening_ranges(names: Sequence[str], fetch: Callable[[str, dt.date], Any] | None, now: dt.datetime,
                    syms: Mapping[str, str] | None = None) -> None:  # fmt: skip
    """Each stock's first-15-minute high / low (09:15–09:29 candles from the history API), once a day after 09:30,
    a few stocks a minute at 1 request a second."""
    if fetch is None or now.time() < dt.time(9, 31):
        return
    today = now.date()
    done = 0
    for n in names:
        if done >= OR_PER_RUN:
            break
        if (_or.get(n) or (None,))[0] == today:
            continue
        done += 1
        try:
            resp = fetch((syms or {}).get(n) or cash_symbol(n), today)
            hi = lo = None
            for c in (resp or {}).get("candles") or [] if isinstance(resp, Mapping) else []:
                t = dt.datetime.fromtimestamp(int(c[0]), tz=IST).time()
                if dt.time(9, 15) <= t < dt.time(9, 30):
                    hi = float(c[2]) if hi is None else max(hi, float(c[2]))
                    lo = float(c[3]) if lo is None else min(lo, float(c[3]))
            if hi is not None and lo is not None:
                _or[n] = (today, hi, lo)
        except Exception:  # retried next minute
            logging.getLogger("galadriel.swing").warning("opening range %s failed", n, exc_info=True)
        time.sleep(1.0)


def shortlist_all(
    conn: Any, state: Path, names: Sequence[str], now: dt.datetime | None = None,
    fetch: Callable[[str, dt.date], Any] | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Every stock's day-trade shortlist reading (engine/opt/shortlist.py) from the live quotes, the levels just
    refreshed, the CE / PE marks and its daily history (read once a day); saved to state/swing/shortlist.json."""
    from engine.opt.shortlist import pick  # noqa: PLC0415

    now = now or dt.datetime.now(IST)
    today = now.date()
    try:
        q = json.loads((state / "swing" / "quotes.json").read_text())
    except (OSError, ValueError):
        return {}
    if time.time() - float(q.get("ts") or 0) > QUOTE_MAX_AGE_SEC:
        return {}
    bias = read_bias(state)
    syms = {n: (str((((q.get("stocks") or {}).get(n) or {}).get("fut_symbol")) or cash_symbol(n))
                if is_index(n) else cash_symbol(n)) for n in names}  # fmt: skip
    _opening_ranges(names, fetch, now, syms)
    _load_sticky(state, today)
    fvw = futures_vwap(state, today)
    eqs = {n: line_quote((q.get("stocks") or {}).get(n), n) for n in names}
    chgs = sorted(float(e["chp"]) for e in eqs.values() if e.get("chp") is not None)
    market = chgs[len(chgs) // 2] if chgs else None
    out: dict[str, Any] = {}
    for n in names:
        eq = line_quote((q.get("stocks") or {}).get(n), n)
        st = _day_stats.get(n)
        if st is None or st[0] != today:
            d = conn.execute(
                "SELECT high, low, volume FROM galadriel.swing_candles WHERE underlying = %s AND kind = 'EQ' AND "
                "tf = '1d' AND ts < %s ORDER BY ts DESC LIMIT 20",
                (n, dt.datetime.combine(today, dt.time(0, 0), IST)),
            ).fetchall()
            g = conn.execute(
                "SELECT grade FROM galadriel.swing_liquidity WHERE underlying = %s ORDER BY session_date DESC LIMIT 1",
                (n,),
            ).fetchone()
            if len(d) < 10:
                continue
            atr = sum(float(a) - float(b) for a, b, _v in d[:14]) / min(14, len(d))
            st = (today, atr, sum(float(r[2] or 0) for r in d) / len(d), g[0] if g else None)
            _day_stats[n] = st
        hit = _levels_cache.get(n)
        orr = _or.get(n)
        orr = orr if orr and orr[0] == today else None
        fut = ((q.get("stocks") or {}).get(n) or {}).get("FUT") or {}
        if not is_index(n) and eq.get("atp") is None and n in fvw and fut.get("ltp") and eq.get("ltp"):
            # the day's VWAP for the cash line: the future's VWAP from its prints, less the futures premium
            eq = {**eq, "atp": round(fvw[n] - (float(fut["ltp"]) - float(eq["ltp"])), 2)}
        p = pick(eq, atr=st[1], avg_vol=st[2], grade=st[3], bias=(bias.get(n) or {}).get("strong"),
                 levels=(hit[1].get("levels") or []) if hit else [], now=now, market_chg=market,
                 or_hi=orr[1] if orr else None, or_lo=orr[2] if orr else None)  # fmt: skip
        if p is not None:
            if p["selected"] and n not in _sticky and now.time() >= dt.time(9, 30):
                _sticky[n] = {"day": today.isoformat(), "side": p["side"], "since": now.isoformat(timespec="seconds")}
            _tick(p, _sticky.get(n), eq, orr)
            out[n] = p
    try:
        path = state / "swing" / SHORTLIST_FILE
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"ts": time.time(), "stocks": out, "sticky": _sticky}, separators=(",", ":"),
                                  default=str))  # fmt: skip
        os.replace(tmp, path)
    except OSError:
        pass
    return out


TRAP_MARKS_FILE = "trap_marks.json"
TRAP_MARKS_VERSION = 3  # v1 today-only bars, v2 range-filtered: older marks are dropped and rebuilt
TRAP_LEVEL_NEAR_ATR = 0.15  # a trap "at" a level: its extreme within this many daily ATRs of the level's zone
_trap_marks: dict[str, Any] = {"day": None, "stocks": {}, "done": None}


def trap_marks_scan(conn: Any, state: Path, names: Sequence[str], fetch: Callable[[str, dt.date], Any] | None,
                    now: dt.datetime) -> None:  # fmt: skip
    """The watchlist's boxed S / R (owner 2026-12-30 10:59): once each 15-minute bar has completed, every stock's
    15-minute traps today (engine/ob/traps.py, confirmed ones only), kept for the day when the trap bar's extreme —
    the high of a buyer trap, the low of a seller trap — reached a support or resistance zone (± TRAP_LEVEL_NEAR_ATR
    daily ATRs). Permanent for the day: saved to state/swing/trap_marks.json. One history request per stock per bar,
    paced 1 a second."""
    today = now.date()
    path = state / "swing" / TRAP_MARKS_FILE
    if _trap_marks["day"] != today.isoformat():
        try:
            saved = json.loads(path.read_text())
        except (OSError, ValueError):
            saved = {}
        same = saved.get("day") == today.isoformat() and saved.get("v") == TRAP_MARKS_VERSION
        _trap_marks.update(day=today.isoformat(), stocks=saved.get("stocks") or {} if same else {}, done=None)
    mins_in = now.hour * 60 + now.minute - (9 * 60 + 15)
    if fetch is None or mins_in < 16 or now.time() > dt.time(15, 50):
        return
    last_bar = min(mins_in - 1, 375) // 15  # the bar that completed most recently (a minute's grace for the cells)
    if _trap_marks["done"] == last_bar:
        return
    for n in names:
        try:
            # the chart's own 15-minute view (owner 2026-12-30 11:30: boxes appeared where the chart showed no T —
            # the scan judged today's bars alone, the chart against 15 days, so the size / volume filters differed)
            body = chart_with_levels(conn, state, n, TRAP_TF, fetch=fetch, now=now)
            atr = float(body.get("atr_daily") or 0)
            tol = TRAP_LEVEL_NEAR_ATR * atr if atr else 0.0
            marks = _trap_marks["stocks"].setdefault(n, [])
            seen = {m["t"] for m in marks}
            for b in body.get("bars") or []:
                t = b.get("trap")
                if not b["t"].startswith(today.isoformat()) or not t or not t.get("confirmed") or b["t"] in seen:
                    continue
                ext = b["h"] if t["kind"] == "BUYER" else b["l"]
                for z in body.get("levels") or []:
                    lo, hi = float(z.get("low") or z["price"]), float(z.get("high") or z["price"])
                    if lo - tol <= ext <= hi + tol:
                        role = str(z.get("role") or "").upper()
                        letter = "S" if role == "SUPPORT" else "R"
                        marks.append({"t": b["t"], "kind": t["kind"], "pattern": t.get("pattern"),
                                      "level": round(float(z["price"]), 2), "label": z.get("label"),
                                      "letter": letter, "why": t.get("why")})  # fmt: skip
                        break
        except Exception:
            logging.getLogger("galadriel.swing").warning("trap marks %s failed", n, exc_info=True)
        time.sleep(1.0)
    _trap_marks["done"] = last_bar
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"day": _trap_marks["day"], "v": TRAP_MARKS_VERSION, "stocks": _trap_marks["stocks"]},
                                  separators=(",", ":")))  # fmt: skip
        os.replace(tmp, path)
    except OSError:
        pass


def read_trap_marks(state: Path) -> dict[str, Any]:
    try:
        obj = json.loads((state / "swing" / TRAP_MARKS_FILE).read_text())
    except (OSError, ValueError):
        return {}
    if obj.get("day") != dt.datetime.now(IST).date().isoformat() or obj.get("v") != TRAP_MARKS_VERSION:
        return {}
    return {k: v for k, v in (obj.get("stocks") or {}).items() if v}


def read_shortlist(state: Path) -> dict[str, Any]:
    try:
        return dict(json.loads((state / "swing" / SHORTLIST_FILE).read_text()).get("stocks") or {})
    except (OSError, ValueError):
        return {}


def refresh_loop(
    connect: Callable[[], Any], state: Path, names: Sequence[str], stop: Any, *, every: float = 60.0,
    fetch_factory: Callable[[dt.datetime], Any] | None = None,
) -> None:  # fmt: skip
    """Keep every watchlist stock's levels current during the session (09:10–15:50 IST, weekdays) so the options
    map's hold / replace history builds whether or not the stock is on screen (gateway background thread)."""
    while not stop.is_set():
        now = dt.datetime.now(IST)
        if now.weekday() < 5 and dt.time(9, 10) <= now.time() <= dt.time(15, 50):
            try:
                with connect() as conn:
                    for n in names:
                        _levels_cache.pop(n, None)
                        try:
                            levels(conn, state, n)
                        except Exception:  # one stock's failure never stops the others
                            logging.getLogger("galadriel.swing").warning("swing levels %s failed", n, exc_info=True)
                    fetch = fetch_factory(now) if fetch_factory else None
                    try:  # the watchlist's ✓ (owner 2026-12-30), on the levels just refreshed
                        shortlist_all(conn, state, names, fetch=fetch)
                    except Exception:
                        logging.getLogger("galadriel.swing").warning("swing shortlist failed", exc_info=True)
                    try:  # the boxed S / R: traps at levels, once each 15-minute bar completes
                        trap_marks_scan(conn, state, names, fetch, now)
                    except Exception:
                        logging.getLogger("galadriel.swing").warning("swing trap marks failed", exc_info=True)
            except Exception:  # the database is briefly unreachable: try again next minute
                logging.getLogger("galadriel.swing").warning("swing levels refresh failed", exc_info=True)
        stop.wait(every)
