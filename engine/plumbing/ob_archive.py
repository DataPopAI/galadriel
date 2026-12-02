"""Orderbook Desk archive: write a session's footprint and levels, load the prior session's samples.

Indicators §8 and Memory §10.B: every row carries ``calc_version``, ``lot_size`` and ``SESSION_TYPE``
where the table has them. Rows are never overwritten (``ON CONFLICT DO NOTHING``): a re-run of the
same session writes nothing new, and a changed calculation needs a new ``calc_version``.

Written after the session from the recording (``tools/ob_archive.py``), so the archive is exactly
what a replay of the recording produces — the same code path the live desk runs.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any

import psycopg

from engine.ob.desk import OrderbookDesk
from engine.plumbing.clock import IST

__all__ = ["OB_CALC_VERSION", "SAMPLE_NAMES", "load_prior_samples", "session_type_for", "write_session"]

OB_CALC_VERSION = 1
SAMPLE_NAMES = ("fp_cell_vol", "fp_native_side_vol", "fp_cell_abs_delta", "bar_vol")


def _ts(ns: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ns / 1e9, tz=IST)


def session_type_for(session_date: dt.date, option_expiries: Sequence[dt.date]) -> str:
    """EXPIRY on an index-option expiry day, else NORMAL. Muhurat and special sessions come from the
    calendar flag (Execution §6.2B.4), never the weekday — not derivable here, so never returned."""
    return "EXPIRY" if session_date in set(option_expiries) else "NORMAL"


def write_session(conn: psycopg.Connection[Any], desk: OrderbookDesk, session_type: str) -> dict[str, int]:
    """Write one replayed session in a single transaction. Returns rows offered per table."""
    sym, day, lot = desk.ticker, desk.session_date, desk.lot_size
    fp = [r for name, r in desk.archive if name == "footprint_1m"]
    ext = [r for name, r in desk.archive if name == "extreme_tick_cells"]
    counts = {"footprint_1m": len(fp), "extreme_tick_cells": len(ext)}
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO galadriel.footprint_1m (symbol, bar_ts, price, buy_vol, sell_vol, unclassified_vol, trades, "
            "session_date, session_type, lot_size, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT DO NOTHING",
            [
                (
                    sym,
                    _ts(r["bar_ts"]),
                    r["price"],
                    r["buy_vol"],
                    r["sell_vol"],
                    r["unclassified_vol"],
                    r["trades"],
                    day,
                    session_type,
                    lot,
                    OB_CALC_VERSION,
                )
                for r in fp
            ],
        )
        cur.executemany(
            "INSERT INTO galadriel.extreme_tick_cells (symbol, bar_ts, side, price, buy_vol, sell_vol, session_date, "
            "calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            [
                (sym, _ts(r["bar_ts"]), r["side"], r["price"], r["buy_vol"], r["sell_vol"], day, OB_CALC_VERSION)
                for r in ext
            ],
        )
        ua = [
            (
                sym,
                _ts(u.origin_ts),
                u.which,
                u.price_ticks * desk.tick,
                "CLEARED" if u.cleared_ts else "OPEN",
                _ts(u.cleared_ts) if u.cleared_ts else None,
                day,
                OB_CALC_VERSION,
            )
            for u in desk.fp.unfinished
        ]
        cur.executemany(
            "INSERT INTO galadriel.unfinished_auctions (symbol, origin_ts, side, price, status, cleared_ts, "
            "session_date, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            ua,
        )
        counts["unfinished_auctions"] = len(ua)
        cz = [
            (
                sym,
                f"{day.isoformat()}-{c.zone_id}",
                c.lo * desk.tick,
                c.hi * desk.tick,
                c.side.lower(),
                c.state,
                day,
                _ts(c.last_state_ts),
                OB_CALC_VERSION,
            )
            for c in desk.clusters.clusters
        ]
        cur.executemany(
            "INSERT INTO galadriel.cluster_zones (symbol, zone_id, lo, hi, side, state, created_session, "
            "last_state_ts, calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            cz,
        )
        counts["cluster_zones"] = len(cz)
        dists = {
            d.name: d
            for d in (desk.fp.dist_cell_vol, desk.fp.dist_native_vol, desk.fp.dist_cell_absdelta, desk.dist_bar_vol)
            if d
        }
        cur.executemany(
            "INSERT INTO galadriel.ob_session_samples (symbol, session_date, session_type, name, n, samples, "
            "calc_version) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            [
                (sym, day, session_type, n, len(dists[n].today), list(dists[n].today), OB_CALC_VERSION)
                for n in SAMPLE_NAMES
                if n in dists
            ],
        )
        counts["ob_session_samples"] = len(dists)
    return counts


def load_prior_samples(
    conn: psycopg.Connection[Any], before: dt.date, session_type: str, stats_types: Sequence[str]
) -> tuple[dt.date | None, dict[str, list[float]]]:
    """§6.10 PRIOR_SESSION: the latest archived session of the SAME type, else the latest in
    ``STATS_SESSION_TYPES``. Muhurat and special sessions are never eligible. Symbols roll monthly,
    so the prior session is chosen by date and type, not by contract."""
    for types in ([session_type] if session_type in stats_types else [], list(stats_types)):
        if not types:
            continue
        row = conn.execute(
            "SELECT max(session_date) FROM galadriel.ob_session_samples WHERE session_date < %s "
            "AND session_type = ANY(%s) AND calc_version = %s",
            (before, types, OB_CALC_VERSION),
        ).fetchone()
        if row and row[0]:
            day = row[0]
            rows = conn.execute(
                "SELECT name, samples FROM galadriel.ob_session_samples WHERE session_date = %s AND calc_version = %s",
                (day, OB_CALC_VERSION),
            ).fetchall()
            return day, {name: [float(x) for x in s] for name, s in rows}
    return None, {}
