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
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from engine.ind.desk import IndicatorsDesk
from engine.ob.desk import OrderbookDesk
from engine.opt.chain import parse_chain
from engine.opt.desk import OptionsDesk
from engine.plumbing.clock import IST
from engine.plumbing.paths import recordings_dir, state_dir
from engine.plumbing.recorder import Kind, Record, Tail
from engine.plumbing.tbt_decode import decode_depth
from shared.config import startup

__all__ = ["LiveView", "live_view_path", "main", "read_live_view"]

log = logging.getLogger("galadriel.live")

LIVE_VIEW_SEC = 1.0
HOLDBACK_NS = 1_500_000_000  # streams flush once a second: merge only up to the slower stream's last record
CLOSE_GRACE_MIN = 15
WAIT_SEC = 5.0
MAX_AGE_SEC = 30.0
MAX_FRAMES = 40  # per stream per poll: about 40 s of live data, so catch-up never holds the day in memory


def live_view_path() -> Path:
    p = state_dir() / "engine"
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p / "live_view.json"


def read_live_view(
    now: dt.datetime, path: Path | None = None, max_age_sec: float = MAX_AGE_SEC
) -> dict[str, Any] | None:
    """The newest live view, or None when absent, unreadable, stale or from another day."""
    try:
        v = json.loads((path or live_view_path()).read_text())
        ts = dt.datetime.fromisoformat(str(v["live"]["ts"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if ts.date() != now.date() or (now - ts).total_seconds() > max_age_sec:
        return None
    return dict(v)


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


def _hours(meta: Mapping[str, Any]) -> tuple[dt.time, dt.time]:
    first = str(meta["future"].get("trading_session") or "0915-1530").split("|")[0].strip(":")
    a, b = first.split("-")
    return dt.time(int(a[:2]), int(a[2:])), dt.time(int(b[:2]), int(b[2:]))


class LiveView:
    """Desks fed incrementally from the recording; ``payload`` builds the dashboard view."""

    def __init__(self, cfg: Any, session: Path, meta: Mapping[str, Any], static: Mapping[str, Any] | None = None):
        self.cfg = cfg
        self.session = session
        self.day = dt.date.fromisoformat(session.name)
        fut = meta["future"]
        self.t_open, self.t_close = _hours(meta)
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
        self.lot = int(fut["lot_size"])
        self.ind_ns = int(cfg.ind.PUBLISH_SEC) * 1_000_000_000
        self.pub_ns = int(cfg.ob.PUBLISH_MS) * 1_000_000
        self.next_ind: int | None = None
        self.next_pub: int | None = None
        self.last_ind: dict[str, Any] = {}
        self.last_ob: dict[str, Any] = {}
        self.vwap_at: dict[int, float | None] = {}  # bar_ts → session VWAP when that minute closed
        self.chain: dict[str, Any] | None = None
        self.last_ns = 0
        self.records = 0
        self.tails = {s: Tail(session / f"{s}.galrec") for s in ("tbt", "data", "chain")}
        self.pending: list[tuple[int, str, int, Record]] = []
        self.seen_ns = {"tbt": 0, "data": 0}
        self.seq = 0

    # -- feeding ----------------------------------------------------------------------------------
    def poll(self) -> int:
        """Read what has been flushed, process everything up to the holdback watermark. Returns records fed."""
        for s in ("tbt", "data"):
            for r in self.tails[s].poll(MAX_FRAMES):
                self.seq += 1
                self.pending.append((r.local_ns, s, self.seq, r))
                self.seen_ns[s] = max(self.seen_ns[s], r.local_ns)
        for r in self.tails["chain"].poll(MAX_FRAMES):
            if r.kind is Kind.JSON:
                self.seq += 1
                self.pending.append((r.local_ns, "chain", self.seq, r))
        live = [v for v in self.seen_ns.values() if v]
        if not live:
            return 0
        mark = min(live) - HOLDBACK_NS if len(live) == 2 else max(live) - HOLDBACK_NS
        self.pending.sort(key=lambda x: (x[0], x[1], x[2]))
        k = bisect.bisect_right([p[0] for p in self.pending], mark)
        batch, self.pending = self.pending[:k], self.pending[k:]
        for ns, s, _, r in batch:
            self._feed(s, r, ns)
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
            n_before = len(self.ob.fp.bars)
            self.last_ob = self.ob.publish_snapshot(self.next_pub)
            if len(self.ob.fp.bars) > n_before:
                v = ((self.last_ind.get("vwap") or {}).get("session") or {}).get("value")
                for b in self.ob.fp.bars[n_before:]:
                    self.vwap_at[b.bar_ts] = v
            self.next_pub += self.pub_ns
        if stream == "chain":
            obj = rec.json()
            if isinstance(obj, Mapping) and "resp" in obj:
                self.chain = {"ns": rec.local_ns, **obj}
                self.opt.on_chain(parse_chain(obj["resp"], rec.local_ns, obj.get("expiry_epoch")), rec.local_ns / 1e9)
                self.opt_snap = self.opt.snapshot() or {}
        elif stream == "tbt" and rec.kind is Kind.RAW:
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
            if isinstance(msg, dict) and msg.get("symbol") == self.ob.ticker:
                self.ind.on_feed(msg.get("avg_trade_price"), msg.get("vol_traded_today"), rec.exch_ns or rec.local_ns)
                self.ob.on_quote(msg, rec.local_ns, rec.exch_ns)
        self.last_ns = max(self.last_ns, ns)
        self.records += 1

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

    # -- the view -----------------------------------------------------------------------------------
    def payload(self, now: dt.datetime, lag_sec: float | None) -> dict[str, Any]:
        from gateway.eod import level_zones  # noqa: PLC0415

        cfg, ob, tick = self.cfg, self.ob, self.ob.tick
        fp = ob.fp
        bars_src = [*fp.bars, *([fp.current] if fp.current is not None else [])]
        bars: list[dict[str, Any]] = []
        for b in bars_src:
            tot = b.volume - b.auction
            uncl = round(b.unclassified / tot, 4) if tot > 0 else None
            bars.append({
                "t": _iso(b.bar_ts), "o": b.open * tick, "h": b.high * tick, "l": b.low * tick, "c": b.close * tick,
                "v": float(b.volume), "delta": float(b.delta), "uncl": uncl, "src": "LIVE", "forming": b is fp.current,
            })  # fmt: skip
        vs = (self.last_ind.get("vwap") or {}).get("session") or {}
        vnow = vs.get("value")
        curve = [self.vwap_at.get(b.bar_ts, vnow if b is fp.current else None) for b in bars_src]
        ps = (self.last_ind.get("profile") or {}).get("session") or {}
        last: float | None = bars_src[-1].close * tick if bars_src else None
        today = {
            "session_date": self.day.isoformat(), "vwap": vnow, "poc": ps.get("poc"), "vah": ps.get("vah"),
            "val": ps.get("val"), "high": max((b.high * tick for b in bars_src), default=None),
            "low": min((b.low * tick for b in bars_src), default=None), "close": last, "tier": vs.get("tier"),
            "shape": ps.get("shape"),
        }  # fmt: skip
        profile = []
        prof_rows = []
        for bk in ps.get("buckets") or []:
            vol = float(bk.get("volume") or 0.0)
            buy, sell = float(bk.get("buy") or 0.0), float(bk.get("sell") or 0.0)
            profile.append({"price": bk["price_low"], "buy": buy, "sell": sell, "uncl": max(0.0, vol - buy - sell)})
            prof_rows.append((bk["price_low"], buy, sell, max(0.0, vol - buy - sell)))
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
        # bubbles and the executed ladder from every bar's buckets
        cells = []
        rows: dict[float, list[float]] = {}
        for b in bars_src:
            for k, cell in b.cells.items():
                px = k * tick
                r = rows.setdefault(px, [0.0, 0.0, 0.0])
                r[0] += cell.ask_vol
                r[1] += cell.bid_vol
                r[2] += cell.uncl
                if cell.vol > 0 and cell.ask_vol != cell.bid_vol:
                    cells.append((b.bar_ts, px, cell.ask_vol, cell.bid_vol))
        vols = sorted(a + s for _, _, a, s in cells)
        pct = float(cfg.ob.BUBBLE_MIN_PCTILE)
        bub = []
        for ts, px, a, s in cells:
            if vols and 100.0 * bisect.bisect_left(vols, a + s) / len(vols) >= pct:
                bub.append({"t": _iso(ts), "price": px, "side": "BUY" if a > s else "SELL", "vol": float(a + s)})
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
            options = {
                "desk": {
                    "iv_atm": o.get("iv_atm"), "atm_strike": o.get("atm_strike"), "expiry": o.get("expiry"),
                    "basis": o.get("basis"), "pcr_oi": lvl.get("pcr_oi"), "pcr_vol": lvl.get("pcr_vol"),
                    "pcr_change": lvl.get("pcr_change"), "max_pain": lvl.get("max_pain"), "gamma": lvl.get("gamma"),
                    "iv_walls": lvl.get("iv_walls"), "writers": o.get("writers"), "oi_walls": o.get("oi_walls"),
                    "straddle_em": o.get("straddle_em"), "filter": o.get("filter"),
                    "quality_flags": o.get("quality_flags"),
                },
                "snapshot_ts": _iso(int(self.chain["ns"])), "spot": ch.spot, "vix": ch.vix,
                "rows": [{"expiry": None if ch.expiry is None else ch.expiry.isoformat(), "strike": g.strike,
                          "type": g.kind, "ltp": g.ltp, "bid": g.bid, "ask": g.ask, "volume": g.volume, "oi": g.oi,
                          "oi_change": g.oich, "iv": g.iv, "delta": g.delta, "gamma": g.gamma, "theta": g.theta,
                          "vega": g.vega} for g in sorted(ch.legs, key=lambda x: (x.strike, x.kind))],
            }  # fmt: skip
        cvd = self.last_ob.get("cvd")
        flags = list(self.last_ob.get("data_quality_flags") or []) + list(
            (self.last_ind.get("quality") or {}).get("flags") or []
        )
        return {
            "session": {"date": self.day.isoformat(), "type": self.static.get("session_type"), "lot_size": self.lot},
            "bars": bars,
            "indicators": today,
            "previous": prev,
            "profile": profile,
            "naked_pocs": list(self.static.get("naked_pocs") or []),
            "options": options,
            "vwap_curve": {"tier": vs.get("tier") or "TICK", "method": "PRINTS", "values": curve},
            "levels": levels,
            "bubbles": bub,
            "ladder": ladder,
            "book": book,
            "display": {
                "show_bubbles": bool(cfg.ob.SHOW_BUBBLES),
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
    from gateway.eod import archive_levels, eod  # noqa: PLC0415

    bps = max(1, (t_close.hour * 60 + t_close.minute) - (t_open.hour * 60 + t_open.minute))
    with psycopg.connect(dsn, autocommit=True) as conn:
        _pd, ob_prior = load_prior_samples(conn, day, stype, list(cfg.exe.STATS_SESSION_TYPES or ()))
        ind_prior = ia.load_prior(conn, cfg, day, bps)
        prev = eod(conn, None, None)  # the newest archived session (yesterday) and the ones before it
        prev_rows = [r for r in [prev.get("indicators"), *(prev.get("previous") or [])] if r]
        return {
            "session_type": stype, "ob_prior": ob_prior, "ind_prior": ind_prior, "previous": prev_rows,
            "naked_pocs": prev.get("naked_pocs") or [], "archive_levels": archive_levels(conn, day),
        }  # fmt: skip


def run(stop_at: dt.datetime | None = None, out: Path | None = None) -> int:
    cfg = startup()
    out = out or live_view_path()
    today = dt.datetime.now(IST).date()
    session = recordings_dir() / today.isoformat()
    meta = None
    while meta is None:
        if (session / "data.galrec").exists():
            meta = _meta(list(Tail(session / "data.galrec").poll()))
        if meta is None:
            now = dt.datetime.now(IST)
            if stop_at is not None and now >= stop_at:
                log.info("no recording today (no Fyers sign-in, or a holiday): nothing to show")
                return 0
            time.sleep(WAIT_SEC)
    t_open, t_close = _hours(meta)
    stop_at = stop_at or dt.datetime.combine(today, t_close, IST) + dt.timedelta(minutes=CLOSE_GRACE_MIN)
    from engine.plumbing.ob_archive import session_type_for  # noqa: PLC0415

    exp = (meta.get("options") or {}).get("expiry")
    stype = session_type_for(today, [dt.date.fromisoformat(str(exp))] if exp else [])
    lv = LiveView(cfg, session, meta, _static(cfg, today, t_open, t_close, stype))
    log.info("live view for %s (%s), catching up on the recording", today, stype)
    last_write = 0.0
    while dt.datetime.now(IST) < stop_at:
        fed = lv.poll()
        now = dt.datetime.now(IST)
        lag = None if not lv.last_ns else (now.timestamp() - lv.last_ns / 1e9)
        if time.monotonic() - last_write >= LIVE_VIEW_SEC and lv.last_ns:
            _write(lv.payload(now, lag), out)
            last_write = time.monotonic()
        if fed == 0:
            time.sleep(0.25)
    lv.drain()  # started after the close (or the last seconds): the whole recording, once
    _write(lv.payload(dt.datetime.now(IST), None), out)
    log.info("session over: live view stopped (%d records)", lv.records)
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stderr)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
