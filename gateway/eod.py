"""End-of-day view for the dashboard when the engine is not running (owner request 2026-12-02).

Everything here is READ from the archive the post-session job wrote — nothing is computed for display
that the desks did not already compute and store, and nothing is simulated (M11). One session at a
time: the newest archived session by default, or ``?date=YYYY-MM-DD``.

Sections:
  session      date, type, lot size
  bars         1-minute futures OHLCV + per-bar footprint delta and unclassified share
  indicators   the session_indicators row (VWAP, POC, VAH, VAL, high/low/close, shape, tier) and the
               previous five sessions
  profile      per-bucket buy/sell volume (profile_buckets)
  naked_pocs   still-naked POCs from earlier sessions
  options      the newest stored option-chain snapshot of that day, per strike (option_chain_snapshots)
  journal      paper/live trade events of that day (none until Phase 10 trades)
  research     the newest retrospective test verdicts and the registry tiers
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import psycopg

FUT = "FUT"


def _f(v: Any) -> Any:
    """numeric → float; leave everything else (None stays None)."""
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def latest_session(conn: psycopg.Connection[Any]) -> dt.date | None:
    row = conn.execute(
        "SELECT max(session_date) FROM galadriel.candles_1m WHERE instrument = %s AND source = 'LIVE_FEED'", (FUT,)
    ).fetchone()
    if row and row[0]:
        return row[0]  # type: ignore[no-any-return]
    row = conn.execute("SELECT max(session_date) FROM galadriel.candles_1m WHERE instrument = %s", (FUT,)).fetchone()
    return None if not row else row[0]


def eod(conn: psycopg.Connection[Any], day: dt.date | None = None, cfg: Any = None) -> dict[str, Any]:
    day = day or latest_session(conn)
    if day is None:
        return {"session": None, "reason": "no archived session yet"}
    bars = conn.execute(
        """SELECT c.ts, c.open, c.high, c.low, c.close, c.volume, c.session_type, c.lot_size, c.source,
                  f.buy, f.sell, f.uncl
           FROM galadriel.candles_1m c
           LEFT JOIN (SELECT bar_ts, sum(buy_vol) buy, sum(sell_vol) sell, sum(unclassified_vol) uncl
                      FROM galadriel.footprint_1m WHERE session_date = %s GROUP BY bar_ts) f ON f.bar_ts = c.ts
           WHERE c.instrument = %s AND c.session_date = %s
           ORDER BY c.ts""",
        (day, FUT, day),
    ).fetchall()
    out_bars = []
    for ts, o, h, lo, c, v, _st, _lot, src, buy, sell, uncl in bars:
        tot = None if buy is None else float(buy) + float(sell) + float(uncl)
        out_bars.append(
            {
                "t": ts.isoformat(),
                "o": _f(o),
                "h": _f(h),
                "l": _f(lo),
                "c": _f(c),
                "v": _f(v),
                "delta": None if buy is None else float(buy) - float(sell),
                "uncl": None if not tot else round(float(uncl) / tot, 4),
                "src": src,
            }
        )
    # footprint cells per bar (same grid as the live view): the chart draws them when zoomed in (owner 2026-12-06:
    # archived sessions had no cells, so the footprint never showed outside market hours)
    fp_cells: dict[str, list[list[float]]] = {}
    for ts, price, buy, sell, uncl in conn.execute(
        "SELECT bar_ts, price, buy_vol, sell_vol, unclassified_vol FROM galadriel.footprint_1m "
        "WHERE session_date = %s ORDER BY bar_ts, price",
        (day,),
    ).fetchall():
        fp_cells.setdefault(ts.isoformat(), []).append([float(price), float(sell), float(buy), float(uncl)])
    for b in out_bars:
        b["cells"] = fp_cells.get(str(b["t"]), [])
    cols = ["session_date", "session_type", "vwap", "vwap_stddev", "poc", "poc_strength", "vah", "val", "shape",
            "high", "low", "close", "total_volume", "tier", "lot_size"]  # fmt: skip
    rows = conn.execute(
        f"SELECT {', '.join(cols)} FROM galadriel.session_indicators "  # noqa: S608 - fixed column list
        "WHERE session_date <= %s ORDER BY session_date DESC LIMIT 6",
        (day,),
    ).fetchall()
    ind = [
        {
            k: (_f(v) if k not in ("session_date", "session_type", "shape", "tier") else v)
            for k, v in zip(cols, r, strict=True)
        }
        for r in rows
    ]
    today_ind = ind[0] if ind and ind[0]["session_date"] == day else None
    prof = conn.execute(
        "SELECT price_low, buy_vol, sell_vol, uncl_vol FROM galadriel.profile_buckets WHERE session_date = %s "
        "ORDER BY price_low",
        (day,),
    ).fetchall()
    prof_prev = (
        conn.execute(
            "SELECT price_low, buy_vol, sell_vol, uncl_vol FROM galadriel.profile_buckets WHERE session_date = %s "
            "ORDER BY price_low",
            (ind[1]["session_date"],),
        ).fetchall()
        if len(ind) > 1
        else []
    )
    npocs = conn.execute(
        "SELECT origin_date, price FROM galadriel.naked_pocs WHERE status = 'NAKED' ORDER BY origin_date DESC LIMIT 10"
    ).fetchall()
    snap = conn.execute(
        "SELECT max(snapshot_ts) FROM galadriel.option_chain_snapshots WHERE snapshot_ts::date = %s", (day,)
    ).fetchone()
    chain: list[dict[str, Any]] = []
    if snap and snap[0]:
        for r in conn.execute(
            """SELECT expiry, strike, option_type, ltp, bid, ask, volume, oi, oi_change, iv, delta, gamma, theta, vega
               FROM galadriel.option_chain_snapshots WHERE snapshot_ts = %s ORDER BY expiry, strike, option_type""",
            (snap[0],),
        ).fetchall():
            keys = (
                "expiry",
                "strike",
                "type",
                "ltp",
                "bid",
                "ask",
                "volume",
                "oi",
                "oi_change",
                "iv",
                "delta",
                "gamma",
                "theta",
                "vega",
            )
            chain.append({k: (_f(v) if k not in ("expiry", "type") else str(v)) for k, v in zip(keys, r, strict=True)})
    events = conn.execute(
        "SELECT trade_id, mode, seq, event, ts, price, lots, stop, target, description FROM galadriel.trade_events "
        "WHERE ts::date = %s ORDER BY ts",
        (day,),
    ).fetchall()
    research = conn.execute(
        """SELECT DISTINCT ON (test_id) test_id, run_at, sessions, verdict, window_from, window_to
           FROM galadriel.retrospective_results ORDER BY test_id, run_at DESC"""
    ).fetchall()
    extra: dict[str, Any] = {}
    if cfg is not None:
        method = str(cfg.ind.CANDLE_VWAP_PRICE)
        extra = {
            "vwap_curve": {"tier": "CANDLE", "method": method, "values": vwap_curve(out_bars, method)},
            "levels": level_zones(conn, day, today_ind, ind[1:], prof, cfg),
            "bubbles": bubbles(conn, day, float(cfg.ob.BUBBLE_MIN_PCTILE)),
            "ladder": ladder(conn, day),
            "history": (hist := history_bars(conn, day, int(cfg.ind.SR_LOOKBACK_SESSIONS))),
            "sr": sr_zones(cfg, hist, out_bars, out_bars[-1]["c"] if out_bars else None),
            "level_context": level_context(conn, day, cfg),
            "display": {
                "show_bubbles": bool(cfg.ob.SHOW_BUBBLES),
                "show_cluster_zones": bool(cfg.ob.SHOW_CLUSTER_ZONES),
            },
        }
    return {
        **extra,
        "session": {
            "date": day.isoformat(),
            "type": bars[0][6] if bars else None,
            "lot_size": bars[0][7] if bars else None,
        },
        "bars": out_bars,
        "indicators": today_ind and {k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in today_ind.items()},
        "previous": [{k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in r.items()} for r in ind[1:]],
        "profile": [{"price": _f(p), "buy": _f(b), "sell": _f(s), "uncl": _f(u)} for p, b, s, u in prof],
        "profile_prev": [{"price": _f(p), "buy": _f(b), "sell": _f(s), "uncl": _f(u)} for p, b, s, u in prof_prev],
        "naked_pocs": [{"origin": o.isoformat(), "price": _f(p)} for o, p in npocs],
        "options": {"snapshot_ts": snap[0].isoformat() if snap and snap[0] else None, "rows": chain},
        "journal": [
            {
                "trade_id": t,
                "mode": m,
                "seq": q,
                "event": e,
                "ts": ts.isoformat(),
                "price": _f(p),
                "lots": lots,
                "stop": _f(st),
                "target": _f(tg),
                "description": d,
            }
            for t, m, q, e, ts, p, lots, st, tg, d in events
        ],
        "research": [
            {
                "test": t,
                "run_at": r.isoformat(),
                "sessions": n,
                "verdict": v,
                "window": [a.isoformat() if a else None, b.isoformat() if b else None],
            }
            for t, r, n, v, a, b in research
        ],
    }


# --- derived views, each computed by the desks' own tested functions -----------------------------


_IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def history_bars(conn: psycopg.Connection[Any], day: dt.date, sessions: int) -> list[dict[str, Any]]:
    """The futures' 1-minute bars of the ``sessions`` sessions before ``day`` (candles only: footprint
    delta where it was recorded live, else null), oldest first, each tagged with its session date."""
    days = [r[0] for r in conn.execute(
        "SELECT DISTINCT session_date FROM galadriel.candles_1m WHERE instrument = %s AND session_date < %s "
        "ORDER BY session_date DESC LIMIT %s", (FUT, day, sessions)).fetchall()]  # fmt: skip
    if not days:
        return []
    rows = conn.execute(
        """SELECT c.session_date, c.ts, c.open, c.high, c.low, c.close, c.volume, f.buy, f.sell
           FROM galadriel.candles_1m c
           LEFT JOIN (SELECT bar_ts, sum(buy_vol) buy, sum(sell_vol) sell FROM galadriel.footprint_1m
                      WHERE session_date = ANY(%s) GROUP BY bar_ts) f ON f.bar_ts = c.ts
           WHERE c.instrument = %s AND c.session_date = ANY(%s) ORDER BY c.ts""",
        (days, FUT, days),
    ).fetchall()
    out = []
    acc: dict[Any, list[float]] = {}  # session → [Σ typical price × volume, Σ volume]
    for d, ts, o, h, lo, c, v, b, sl in rows:
        # each history session's own VWAP from its 1-minute candles (typical price, owner 2026-12-07)
        pv = acc.setdefault(d, [0.0, 0.0])
        hi_, lo_, cl_, vol = _f(h), _f(lo), _f(c), _f(v) or 0.0
        if hi_ is not None and lo_ is not None and cl_ is not None and vol > 0:
            pv[0] += (hi_ + lo_ + cl_) / 3 * vol
            pv[1] += vol
        out.append({"t": ts.astimezone(_IST).isoformat(), "o": _f(o), "h": hi_, "l": lo_, "c": cl_, "v": _f(v),
                    "delta": None if b is None else float(b) - float(sl), "uncl": None, "src": "HISTORY",
                    "session": d.isoformat(), "vwap": round(pv[0] / pv[1], 2) if pv[1] > 0 else None})  # fmt: skip
    return out


def level_context(conn: psycopg.Connection[Any], day: dt.date, cfg: Any = None) -> dict[str, Any]:
    """What the anchored key levels need from before ``day`` (engine/ind/anchors.py, owner 2026-12-06):
    daily OHLC of the last POOL_MAX_SESSIONS sessions, the weekly composite profile (the previous calendar
    week's Monday to yesterday), and anchored-VWAP sums up to yesterday's close for this week's open, the
    highest high / lowest low of the last AVWAP_SWING_SESSIONS sessions and scheduled events in that window."""
    from engine.ind.anchors import AVWAP_SWING_SESSIONS, POOL_MAX_SESSIONS  # noqa: PLC0415

    daily = [
        {"date": d.isoformat(), "o": _f(o), "h": _f(h), "l": _f(lo), "c": _f(c), "v": _f(v)}
        for d, o, h, lo, c, v in reversed(conn.execute(
            """SELECT session_date, (array_agg(open ORDER BY ts))[1], max(high), min(low),
                      (array_agg(close ORDER BY ts DESC))[1], sum(volume)
               FROM galadriel.candles_1m WHERE instrument = %s AND session_date < %s
               GROUP BY session_date ORDER BY session_date DESC LIMIT %s""",
            (FUT, day, POOL_MAX_SESSIONS)).fetchall())
    ]  # fmt: skip
    index_daily = [
        {"date": d.isoformat(), "o": _f(o), "h": _f(h), "l": _f(lo), "c": _f(c)}
        for d, o, h, lo, c in reversed(conn.execute(
            """SELECT trade_date, open, high, low, close FROM galadriel.candles_daily
               WHERE instrument = 'SPOT' AND trade_date < %s ORDER BY trade_date DESC LIMIT 260""",
            (day,)).fetchall())
    ]  # fmt: skip
    monday = day - dt.timedelta(days=day.weekday())
    wk_from = monday - dt.timedelta(days=7)
    week = conn.execute(
        "SELECT price_low, sum(buy_vol + sell_vol + uncl_vol) FROM galadriel.profile_buckets "
        "WHERE session_date >= %s AND session_date < %s GROUP BY price_low ORDER BY price_low",
        (wk_from, day),
    ).fetchall()
    wk_days = [r[0].isoformat() for r in conn.execute(
        "SELECT DISTINCT session_date FROM galadriel.profile_buckets WHERE session_date >= %s AND session_date < %s "
        "ORDER BY 1", (wk_from, day)).fetchall()]  # fmt: skip
    recent = [dt.date.fromisoformat(r["date"]) for r in daily[-AVWAP_SWING_SESSIONS:]]
    anchors: dict[str, tuple[dt.datetime, str]] = {}
    if recent:
        first_this_week = conn.execute(
            "SELECT min(ts) FROM galadriel.candles_1m WHERE instrument = %s "
            "AND session_date >= %s AND session_date < %s",
            (FUT, monday, day),
        ).fetchone()
        if first_this_week and first_this_week[0]:
            anchors["AVWAP week open"] = (first_this_week[0], "week")
        for name, order in (("AVWAP swing high", "high DESC"), ("AVWAP swing low", "low ASC")):
            row = conn.execute(
                f"SELECT ts FROM galadriel.candles_1m WHERE instrument = %s AND session_date >= %s "  # noqa: S608
                f"AND session_date < %s ORDER BY {order} LIMIT 1",
                (FUT, recent[0], day),
            ).fetchone()
            if row:
                anchors[name] = (row[0], "swing")
    events_today: dict[str, str] = {}
    cal = dict((cfg.opt.EVENT_CALENDAR or {}) if cfg is not None else {})
    for ev, spec in cal.items():
        try:
            ed = dt.date.fromisoformat(str(spec["date"]))
            start = dt.datetime.combine(ed, dt.time.fromisoformat(str(spec["start"])), _IST)
        except (KeyError, ValueError, TypeError):
            continue
        if ed == day:
            events_today[f"AVWAP {ev}"] = start.isoformat()
        elif recent and recent[0] <= ed < day:
            anchors[f"AVWAP {ev}"] = (start, "event")
    base = {}
    for name, (ts, kind) in anchors.items():
        pv, v = conn.execute(
            "SELECT sum((high + low + close) / 3 * volume), sum(volume) FROM galadriel.candles_1m "
            "WHERE instrument = %s AND ts >= %s AND session_date < %s",
            (FUT, ts, day),
        ).fetchone() or (None, None)
        if v and pv is not None:
            base[name] = {"ts": ts.astimezone(_IST).isoformat(), "pv": float(pv), "v": float(v), "kind": kind}
    return {"daily": daily, "week_profile": [[float(p), float(v)] for p, v in week], "week_sessions": wk_days,
            "avwap_base": base, "events_today": events_today, "index_daily": index_daily}  # fmt: skip


def sr_zones(
    cfg: Any, history: list[dict[str, Any]], today: list[dict[str, Any]], last: float | None
) -> list[dict[str, Any]]:
    """Major support / resistance (engine/ind/sr.py) over the history bars plus today's."""
    from engine.ind.sr import Bar, major_sr  # noqa: PLC0415

    bars = [
        Bar(dt.datetime.fromisoformat(str(b["t"])), float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]),
            float(b.get("v") or 0.0))
        for b in [*history, *today]
        if b.get("o") is not None
    ]  # fmt: skip
    i = cfg.ind
    return major_sr(bars, last, int(i.SR_TF_MIN), int(i.SR_PIVOT_BARS), float(i.SR_MERGE_PTS),
                    int(i.SR_MIN_TOUCHES), int(i.SR_MAX_PER_SIDE))  # fmt: skip


def vwap_curve(bars: list[dict[str, Any]], method: str) -> list[float | None]:
    """Session VWAP minute by minute from the 1-minute candles (Indicators §4.4 CANDLE tier: each bar
    at its ``CANDLE_VWAP_PRICE`` stand-in). Labelled as an approximation; the archived exact (PRINTS)
    session value is published beside it."""
    from engine.ind.vwap import candle_price  # noqa: PLC0415

    pv = v = 0.0
    out: list[float | None] = []
    for b in bars:
        vol = b.get("v") or 0.0
        if vol > 0:
            pv += candle_price(method, b["o"], b["h"], b["l"], b["c"]) * vol
            v += vol
        out.append(None if v == 0 else round(pv / v, 2))
    return out


def archive_levels(conn: psycopg.Connection[Any], day: dt.date) -> list[tuple[float, str, str]]:
    """(price, family, source) from the archive: naked POCs of earlier sessions, open unfinished auctions
    and live cluster zones up to ``day``."""
    out: list[tuple[float, str, str]] = []
    for (price,) in conn.execute(
        "SELECT price FROM galadriel.naked_pocs WHERE status = 'NAKED' AND origin_date < %s", (day,)
    ).fetchall():
        out.append((float(price), "PROFILE", "NAKED_POC"))
    for side, price in conn.execute(
        "SELECT side, price FROM galadriel.unfinished_auctions WHERE status = 'OPEN' AND session_date <= %s", (day,)
    ).fetchall():
        out.append((float(price), "FOOTPRINT", f"UNFINISHED_{side}"))
    for side, lo, hi in conn.execute(
        "SELECT side, lo, hi FROM galadriel.cluster_zones "
        "WHERE state IN ('ACTIVE', 'TESTED') AND created_session <= %s",
        (day,),
    ).fetchall():
        out.append(((float(lo) + float(hi)) / 2, "FOOTPRINT", f"CLUSTER_{str(side).upper()}"))
    return out


def level_zones(  # noqa: PLR0917
    conn: psycopg.Connection[Any] | None,
    day: dt.date,
    ind: dict[str, Any] | None,
    prev: list[dict[str, Any]],
    profile_rows: list[tuple[Any, ...]],
    cfg: Any,
    extra: list[tuple[float, str, str]] | None = None,
    ref_price: float | None = None,
) -> list[dict[str, Any]]:
    """Support/resistance zones from every price-derived source, merged by the Options Desk's own
    ``publish`` (§4.10: within LEVEL_MERGE_PTS one zone, every source listed). ``conn`` supplies the archived
    sources; ``extra`` adds more (the live view passes them pre-fetched plus today's live ones). Option-chain
    sources (OI walls, GEX, IV walls) join once chain snapshots are stored; without them strengths are
    proximity + confluence only, so zones are returned ranked, all of them."""
    from engine.ind.profile import Profile, hvn_lvn_zones  # noqa: PLC0415
    from engine.opt.levels import ExternalLevel, publish  # noqa: PLC0415

    ext: list[Any] = []

    def add(price: Any, family: str, source: str) -> None:
        if price is not None:
            ext.append(ExternalLevel(float(price), family, f"{source}_{float(price):g}"))

    if ind:
        add(ind.get("poc"), "PROFILE", "POC")
        add(ind.get("vah"), "PROFILE", "VAH")
        add(ind.get("val"), "PROFILE", "VAL")
        add(ind.get("vwap"), "PROFILE", "VWAP")
        add(ind.get("high"), "PROFILE", "SESSION_HIGH")
        add(ind.get("low"), "PROFILE", "SESSION_LOW")
    if prev:
        p = prev[0]
        for k, name in (("poc", "PD_POC"), ("vah", "PD_VAH"), ("val", "PD_VAL"), ("high", "PDH"), ("low", "PDL"),
                        ("close", "PDC")):  # fmt: skip
            add(p.get(k), "PROFILE", name)
    for price, family, source in [*(archive_levels(conn, day) if conn is not None else []), *(extra or [])]:
        add(price, family, source)
    if profile_rows:
        tick = float(cfg.ind.PROFILE_TICK)
        prof = Profile(tick)
        for price, buy, sell, uncl in profile_rows:
            prof.add_bucket(prof.key(float(price)), float(buy), float(sell), float(uncl))
        hvn, _lvn = hvn_lvn_zones(prof, float(cfg.ind.HVN_MULT), float(cfg.ind.LVN_MULT))
        for n in hvn:
            add((n.low + n.high) / 2, "PROFILE", "HVN")
    ref = ref_price if ref_price is not None else (None if not ind else ind.get("close"))
    if ref is None or not ext:
        return []
    o = cfg.opt
    _pub, scored = publish([], ext, float(ref), dict(o.LEVEL_STRENGTH_WEIGHTS), False, float(o.PROXIMITY_DECAY_PTS),
                           int(o.CONFLUENCE_CAP), float(o.LEVEL_MERGE_PTS), float(o.LEVEL_MIN_STRENGTH),
                           float(o.LEVEL_MAJOR_STRENGTH), int(o.MAX_PUBLISHED_LEVELS), {})  # fmt: skip
    return [
        {
            "low": z.zone_low,
            "high": z.zone_high,
            "role": z.role,
            "strength": round(z.strength, 3),
            "class": z.klass,
            "sources": z.sources,
            "families": z.families,
        }
        for z in sorted(scored, key=lambda z: -z.strength)
    ]


def bubbles(conn: psycopg.Connection[Any], day: dt.date, min_pctile: float) -> list[dict[str, Any]]:
    """Orderbook §6.6.3: footprint cells at or above BUBBLE_MIN_PCTILE of the session's per-bucket-per-bar
    classified volumes; side = the dominant aggressor; an exactly balanced cell is not a bubble."""
    import bisect  # noqa: PLC0415

    cells = conn.execute(
        "SELECT bar_ts, price, buy_vol, sell_vol FROM galadriel.footprint_1m WHERE session_date = %s", (day,)
    ).fetchall()
    vols = sorted(float(b) + float(s) for _, _, b, s in cells if float(b) + float(s) > 0)
    if not vols:
        return []
    out = []
    for ts, price, b, s in cells:
        v = float(b) + float(s)
        if v <= 0 or b == s:
            continue
        rank = 100.0 * bisect.bisect_left(vols, v) / len(vols)
        if rank >= min_pctile:
            out.append({"t": ts.isoformat(), "price": float(price), "side": "BUY" if b > s else "SELL", "vol": v})
    return out


def ladder(conn: psycopg.Connection[Any], day: dt.date) -> list[dict[str, Any]]:
    """The day's EXECUTED volume per 5-point row (bought at the ask / sold at the bid / unclassified),
    from the archived footprint. Resting depth is live-only and is not archived, so it is not shown."""
    return [
        {"price": float(p), "bought": float(b), "sold": float(s), "uncl": float(u)}
        for p, b, s, u in conn.execute(
            "SELECT price, sum(buy_vol), sum(sell_vol), sum(unclassified_vol) FROM galadriel.footprint_1m "
            "WHERE session_date = %s GROUP BY price ORDER BY price DESC",
            (day,),
        ).fetchall()
    ]
