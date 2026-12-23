"""The swing watchlist's daily store (owner 2026-12-21 13:55; migrations/0031_swing.sql; tools/swing_archive.py).

After each session, for every watchlist stock:

1. **Order book and order flow** — one pass over the day's recording drives one Orderbook Desk (with its Indicators
   Desk for the profile input) per stock future: the same code the Nifty desk runs, fed only that ticker's TBT depth
   and data-socket ticks. Stored: per minute the classified volume, delta, cumulative delta and footprint
   (``swing_flow_1m``); per day the order-book summary sampled every ``SAMPLE_SEC`` — imbalance I1–I50 and OFI,
   absorption events, stacked-imbalance clusters, icebergs, big / pulled / cancelled orders, trap zones and signals,
   spread and top-5 depth (``swing_ob_daily``).
2. **Option chains** — one snapshot per ``CHAIN_SNAPSHOT_MIN`` per stock from the recorded polls: per-strike OI, OI
   change, IV, LTP, volume and greeks, and a summary — walls, PCR, max pain, ATM IV (``swing_chain``).
3. **Candles** — futures and cash, 1-minute and daily, from the history API (``swing_candles``; the chart's
   30-minute to weekly bars are built from them).
4. **Liquidity grade** — HIGH / MEDIUM / LOW from the day's futures turnover, the median spread in ticks and the
   top-5 depth value (``swing_liquidity``).

Per-stock settings: the profile / footprint bucket is ~0.05 % of the price on the stock's own tick (the Nifty's
5-point bucket would be 1 % of a 500-rupee stock); everything else is the desks' own (percentile priors calibrate
per symbol)."""

from __future__ import annotations

import datetime as dt
import itertools
import json
import logging
import statistics
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from engine.plumbing.clock import IST

log = logging.getLogger("galadriel.swing")

SAMPLE_SEC = 5  # order-book summary sampling (a swing view needs the day's picture, not every second)
CHAIN_SNAPSHOT_MIN = 5  # owner 2026-12-23 11:32: every 5 minutes (every poll stays in the recording)
IMB_KEYS = ("I1", "I5", "I10", "I20", "I50")
MAX_ITEMS = 200
# liquidity (futures), recalibrated on the first recorded session (21 Dec 2026: watchlist futures traded ₹157 cr –
# ₹4,912 cr and quoted 4–15 ticks wide — a spread in ticks says little across prices from ₹150 to ₹2,000, so it is
# judged in basis points of the price): turnover in rupees per day; spread in bps; top-5 depth (both sides) in rupees
LIQ_HIGH_TURNOVER, LIQ_MED_TURNOVER = 1_000e7, 300e7  # ₹1,000 cr / ₹300 cr
LIQ_MAX_SPREAD_BPS, LIQ_MIN_DEPTH = 8.0, 50e5  # downgrade one step beyond 8 bps or under ₹50 lakh top-5 depth


def profile_tick(price: float, tick: float) -> float:
    """~0.05 % of the price, a whole number of ticks (at least one)."""
    n = max(1, round(price * 0.0005 / tick))
    return round(n * tick, 6)


NIFTY_REF = 25_800.0  # the price the desks' point settings were calibrated at (Nifty futures, Dec 2026)
OB_PTS = ("CLUSTER_BAND_PTS", "CLUSTER_CLEAR_PTS", "MIN_COVERAGE_PTS", "POOL_BUFFER_MIN_PTS", "POOL_MIN_SWING_PTS",
          "ROUND_NUMBER_STEP", "TRAP_DIST_FLOOR_PTS")  # fmt: skip
IND_PTS = ("SR_MERGE_PTS", "GAP_PTS", "SWING_PTS", "VWAP_AT_PTS")


def stock_cfg(cfg: Any, price: float, tick: float) -> Any:
    """The desks' settings for one stock: the bucket at ~0.05 % of its price, and every setting in index points
    scaled by price ÷ NIFTY_REF (at least one tick) — the same distances in percent as on the Nifty."""
    pt = profile_tick(price, tick)
    f = price / NIFTY_REF

    def scale(sec: Any, keys: Sequence[str]) -> dict[str, float]:
        out = {}
        for k in keys:
            v = getattr(sec, k, None)
            if isinstance(v, int | float):
                out[k] = max(tick, round(round(float(v) * f / tick) * tick, 6))
        return out

    ob = cfg.ob.model_copy(update={**scale(cfg.ob, OB_PTS), "FOOTPRINT_TICK": pt, "BUCKET": pt})
    ind = cfg.ind.model_copy(update={**scale(cfg.ind, IND_PTS), "PROFILE_TICK": pt})
    return cfg.model_copy(update={"ob": ob, "ind": ind})


def _ist(ns: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ns / 1e9, tz=IST)


class _Summary:
    """The day's order-book picture from periodic samples of one desk's snapshot."""

    def __init__(self) -> None:
        self.imb: dict[str, list[float]] = defaultdict(list)
        self.ofi: list[float] = []
        self.spread_ticks: list[float] = []
        self.depth5: list[float] = []
        self.items: dict[str, dict[str, Any]] = {k: {} for k in ("absorption", "signals", "trap_zones", "clusters")}
        self.rows: dict[tuple[float, str], dict[str, Any]] = {}

    def sample(self, snap: Mapping[str, Any], desk: Any) -> None:
        imb = snap.get("imbalance") or {}
        for k in IMB_KEYS:
            if isinstance(imb.get(k), int | float):
                self.imb[k].append(float(imb[k]))
        if isinstance(snap.get("ofi_depth3"), int | float):
            self.ofi.append(float(snap["ofi_depth3"]))
        st = desk.book.spread_ticks()
        if st is not None:
            self.spread_ticks.append(float(st))
        top = desk.book._top(5)
        if top:
            self.depth5.append(sum((bq * bp + aq * ap) * desk.tick for bp, bq, ap, aq in top))
        for key in self.items:
            for it in snap.get(key) or []:
                if not isinstance(it, Mapping):
                    continue
                k = str(it.get("zone_id") or it.get("id") or json.dumps(it, sort_keys=True, default=str)[:300])
                if k not in self.items[key] and len(self.items[key]) < MAX_ITEMS:
                    self.items[key][k] = dict(it)
        for r in snap.get("per_row") or []:
            if not isinstance(r, Mapping) or r.get("price") is None:
                continue
            p = float(r["price"])
            zero = dict.fromkeys(("big", "iceberg", "cancelled", "pulled", "executed", "absorbed", "resting_max"), 0.0)
            side = str(r.get("side") or "")
            row = self.rows.setdefault((p, side), {"price": p, "side": side, **zero})
            row["big"] += 1.0 if r.get("big_tag") else 0.0
            row["iceberg"] = max(row["iceberg"], float(r.get("iceberg_score") or 0.0))
            row["cancelled"] = max(row["cancelled"], float(r.get("cancelled_lots") or 0.0))
            row["pulled"] = max(row["pulled"], float(r.get("pulled_est") or 0.0))
            row["executed"] = max(row["executed"], float(r.get("executed") or 0.0))
            row["absorbed"] += 1.0 if r.get("absorbed") else 0.0
            row["resting_max"] = max(row["resting_max"], float(r.get("resting_lots") or 0.0))

    def result(self) -> dict[str, Any]:
        def stats(xs: Sequence[float]) -> dict[str, Any] | None:
            if not xs:
                return None
            return {"mean": round(statistics.fmean(xs), 4), "median": round(statistics.median(xs), 4),
                    "buy_share": round(sum(x >= 0.2 for x in xs) / len(xs), 3),
                    "sell_share": round(sum(x <= -0.2 for x in xs) / len(xs), 3), "n": len(xs)}  # fmt: skip

        notable = sorted(
            (r for r in self.rows.values() if r["big"] or r["iceberg"] >= 0.5 or r["absorbed"] or r["cancelled"]),
            key=lambda r: -(r["big"] + 5 * r["iceberg"] + r["absorbed"] + r["cancelled"] / 10),
        )[:60]
        return {
            "imbalance": {k: stats(v) for k, v in self.imb.items()},
            "ofi_depth3": None
            if not self.ofi
            else {"sum": round(sum(self.ofi)), "mean": round(statistics.fmean(self.ofi), 2)},
            "spread_ticks_median": None if not self.spread_ticks else statistics.median(self.spread_ticks),
            "depth5_value_median": None if not self.depth5 else round(statistics.median(self.depth5)),
            "absorption": list(self.items["absorption"].values()),
            "signals": list(self.items["signals"].values()),
            "trap_zones": list(self.items["trap_zones"].values()),
            "clusters": list(self.items["clusters"].values()),
            "rows": notable,
            "samples": len(self.imb.get("I1", [])),
        }


def replay_watchlist(session: Path, watch: Sequence[Mapping[str, Any]], cfg: Any, t_open: dt.time,
                     t_close: dt.time) -> dict[str, dict[str, Any]]:  # fmt: skip
    """One pass over the session's ``tbt`` and ``data`` streams, one Orderbook + Indicators Desk per stock future.
    Returns per stock: ``bars`` (footprint minutes), ``summary`` (order-book day picture), ``quality``."""
    from engine.ind.desk import IndicatorsDesk  # noqa: PLC0415
    from engine.ob.desk import OrderbookDesk  # noqa: PLC0415
    from engine.plumbing.recorder import Kind  # noqa: PLC0415
    from engine.plumbing.replay import merged  # noqa: PLC0415
    from engine.plumbing.tbt_decode import decode_depth  # noqa: PLC0415

    day = dt.date.fromisoformat(session.name)
    desks: dict[str, Any] = {}
    inds: dict[str, Any] = {}
    sums: dict[str, _Summary] = {}
    names: dict[str, str] = {}
    pending = {str(w["fut"]): w for w in watch}
    sample_ns = SAMPLE_SEC * 1_000_000_000
    ind_ns = int(cfg.ind.PUBLISH_SEC) * 1_000_000_000
    next_s = next_i = None

    def make(ticker: str, price: float) -> None:
        w = pending.pop(ticker)
        tick = float(w["tick"])
        c = stock_cfg(cfg, price, tick)
        d = OrderbookDesk(c, ticker, tick, int(w["lot"]), day, t_open, t_close, prior={})
        i = IndicatorsDesk(c, ticker, tick, day, t_open, t_close)
        i.attach(d)
        desks[ticker], inds[ticker], sums[ticker], names[ticker] = d, i, _Summary(), str(w["name"])

    for stream, rec in merged(session, ["tbt", "data"]):
        if next_s is None:
            next_s = rec.local_ns - rec.local_ns % sample_ns + sample_ns
            next_i = rec.local_ns - rec.local_ns % ind_ns + ind_ns
        assert next_i is not None
        while rec.local_ns >= next_i:
            for t, i in inds.items():
                i.snapshot(next_i)
                desks[t].profile = i.profile_input(next_i)
            next_i += ind_ns
        while rec.local_ns >= next_s:
            for t, d in desks.items():
                if d._open_ns <= next_s < d._close_ns:
                    sums[t].sample(d.publish_snapshot(next_s), d)
            next_s += sample_ns
        if stream == "tbt" and rec.kind is Kind.RAW:
            _err, ups = decode_depth(rec.payload)
            for u in ups:
                if u.ticker in desks:
                    desks[u.ticker].on_depth(u, rec.local_ns)
                elif u.ticker in pending and u.snapshot:
                    lv = [x for x in u.levels if x.price_paise]
                    first = lv[0].price_paise if lv else None
                    if first:
                        make(u.ticker, first / 100.0)
                        desks[u.ticker].on_depth(u, rec.local_ns)
        elif stream == "data" and rec.kind is Kind.JSON:
            msg = rec.json()
            sym = msg.get("symbol") if isinstance(msg, dict) else None
            if sym in desks:
                inds[sym].on_feed(msg.get("avg_trade_price"), msg.get("vol_traded_today"), rec.exch_ns or rec.local_ns)
                desks[sym].on_quote(msg, rec.local_ns, rec.exch_ns)
    out: dict[str, dict[str, Any]] = {}
    for t, d in desks.items():
        q = d.cvd.session_q
        out[names[t]] = {
            "symbol": t,
            "bars": list(d.fp.bars),
            "tick": d.tick,
            "summary": sums[t].result(),
            "quality": {
                "tbt_updates": d.book.updates,
                "sequence_gaps": d.book.sequence_gaps,
                "heals": d.book.heals,
                "unclassified_pct": d.fp.unclassified_pct(),
                "classified": {str(k): v for k, v in q.items()},
                "bars": len(d.fp.bars),
            },
        }
    for t, w in pending.items():
        log.warning("watchlist %s (%s): no TBT snapshot in the recording", w["name"], t)
    return out


def replay_l1(session: Path, watch: Sequence[Mapping[str, Any]], t_open: dt.time,
              t_close: dt.time) -> dict[str, dict[str, Any]]:  # fmt: skip
    """Tier B (owner 2026-12-23: no TBT depth): order flow from the data socket alone, per stock future. Each print
    comes from the cumulative volume (the order-book desk's ``TradeDeriver``) and is classified by the desk's own
    ``Classifier`` against the same message's best bid / ask (quote rule; tick rule between them) — the TBT book's
    top level replaced by the data socket's. Per minute: volume, buy / sell / unclassified, delta and footprint
    cells; per day (sampled every SAMPLE_SEC): the median spread and the level-1 imbalance (I1)."""
    from engine.ob.flow import Classifier, Side, TradeDeriver  # noqa: PLC0415
    from engine.plumbing.recorder import Kind  # noqa: PLC0415
    from engine.plumbing.replay import merged  # noqa: PLC0415

    day = dt.date.fromisoformat(session.name)
    open_ns = int(dt.datetime.combine(day, t_open, IST).timestamp() * 1e9)
    close_ns = int(dt.datetime.combine(day, t_close, IST).timestamp() * 1e9)
    sample_ns = SAMPLE_SEC * 1_000_000_000
    by_t = {str(w["fut"]): w for w in watch if w.get("fut")}
    st: dict[str, dict[str, Any]] = {}
    for t, w in by_t.items():
        tick = float(w.get("tick") or 0.05)
        st[t] = {"name": str(w["name"]), "tick": tick, "der": TradeDeriver(tick), "cls": Classifier(),
                 "bars": {}, "spread": [], "i1": [], "next": None, "bid": None, "ask": None, "bq": None,
                 "aq": None, "prints": 0, "uncl": 0}  # fmt: skip
    for _stream, rec in merged(session, ["data"]):
        if rec.kind is not Kind.JSON:
            continue
        msg = rec.json()
        sym = msg.get("symbol") if isinstance(msg, dict) else None
        x = st.get(str(sym)) if sym else None
        if x is None:
            continue
        tick = x["tick"]
        bid, ask = msg.get("bid_price"), msg.get("ask_price")
        if bid and ask and float(ask) >= float(bid) > 0:
            x["bid"], x["ask"] = round(float(bid) / tick), round(float(ask) / tick)
            x["bq"], x["aq"] = msg.get("bid_size"), msg.get("ask_size")
        ltt = msg.get("last_traded_time")
        trade_ns = int(ltt) * 1_000_000_000 if ltt else (rec.exch_ns or rec.local_ns)
        if open_ns <= rec.local_ns < close_ns:
            if x["next"] is None:
                x["next"] = rec.local_ns - rec.local_ns % sample_ns + sample_ns
            while rec.local_ns >= x["next"]:
                if x["bid"] is not None and x["ask"] is not None:
                    x["spread"].append(float(x["ask"] - x["bid"]))
                    bq, aq = float(x["bq"] or 0), float(x["aq"] or 0)
                    if bq + aq > 0:
                        x["i1"].append((bq - aq) / (bq + aq))
                x["next"] += sample_ns
        rp = x["der"].on_quote(msg, rec.local_ns, trade_ns)
        if rp is None or not open_ns <= trade_ns < close_ns:
            continue
        pr = x["cls"].classify(rp, x["bid"], x["ask"], 0.0 if x["bid"] is not None else None, 1.0)
        m = trade_ns - trade_ns % 60_000_000_000
        b = x["bars"].setdefault(m, {"volume": 0, "buy": 0, "sell": 0, "uncl": 0, "cells": {}})
        cell = b["cells"].setdefault(rp.price_ticks, [0, 0, 0])  # [bid (sell) vol, ask (buy) vol, unclassified]
        b["volume"] += rp.qty
        x["prints"] += 1
        if pr.side is Side.BUY:
            b["buy"] += rp.qty
            cell[1] += rp.qty
        elif pr.side is Side.SELL:
            b["sell"] += rp.qty
            cell[0] += rp.qty
        else:
            b["uncl"] += rp.qty
            cell[2] += rp.qty
            x["uncl"] += 1
    out: dict[str, dict[str, Any]] = {}
    for t, x in st.items():
        if not x["bars"]:
            continue
        i1 = x["i1"]
        out[x["name"]] = {
            "symbol": t, "tick": x["tick"],
            "minutes": [(m, x["bars"][m]) for m in sorted(x["bars"])],
            "summary": {
                "data_tier": "L1", "samples": len(x["spread"]),
                "spread_ticks_median": statistics.median(x["spread"]) if x["spread"] else None,
                "depth5_value_median": None,
                "imbalance": {"I1": None if not i1 else {
                    "mean": round(statistics.fmean(i1), 4), "median": round(statistics.median(i1), 4),
                    "buy_share": round(sum(v >= 0.2 for v in i1) / len(i1), 3),
                    "sell_share": round(sum(v <= -0.2 for v in i1) / len(i1), 3), "n": len(i1)}},
                "absorption": [], "signals": [], "trap_zones": [], "clusters": [], "rows": [],
            },
            "quality": {"data_tier": "L1", "prints": x["prints"],
                        "unclassified_pct": round(100 * x["uncl"] / x["prints"], 1) if x["prints"] else None},
        }  # fmt: skip
    return out


def flow_rows_l1(name: str, res: Mapping[str, Any], day: dt.date) -> list[tuple[Any, ...]]:
    """``replay_l1`` minutes → swing_flow_1m rows (the same columns as the TBT tier)."""
    tick, cvd, rows = float(res["tick"]), 0, []
    for m, b in res["minutes"]:
        delta = int(b["buy"]) - int(b["sell"])
        cvd += delta
        cells = [[round(k * tick, 4), c[0], c[1], c[2]] for k, c in sorted(b["cells"].items())]
        rows.append((name, dt.datetime.fromtimestamp(m / 1e9, tz=IST), day, res["symbol"], int(b["volume"]),
                     int(b["buy"]), int(b["sell"]), int(b["uncl"]), delta, cvd, json.dumps(cells)))  # fmt: skip
    return rows


def flow_rows(name: str, res: Mapping[str, Any], day: dt.date) -> list[tuple[Any, ...]]:
    tick, cvd, rows = float(res["tick"]), 0, []
    for b in res["bars"]:
        buy = sum(c.ask_vol for c in b.cells.values())
        sell = sum(c.bid_vol for c in b.cells.values())
        cvd += int(b.delta)
        cells = [[round(k * tick, 4), c.bid_vol, c.ask_vol, c.uncl] for k, c in sorted(b.cells.items())]
        rows.append((name, _ist(b.bar_ts), day, res["symbol"], int(b.volume), int(buy), int(sell),
                     int(b.unclassified), int(b.delta), cvd, json.dumps(cells)))  # fmt: skip
    return rows


# -- option chains ----------------------------------------------------------------------------------------------


def _ddmmyyyy(x: Any) -> dt.date | None:
    try:
        return dt.datetime.strptime(str(x), "%d-%m-%Y").date()
    except (TypeError, ValueError):
        return None


def chain_snapshot(
    resp: Mapping[str, Any], expiry: Any = None
) -> tuple[dt.date | None, float | None, dict[str, Any], list[dict[str, Any]]]:
    """(expiry, spot, summary, strikes) from one Fyers option-chain response. ``expiry``: the polled expiry
    (dd-mm-yyyy); without it, the nearest in ``expiryData`` (a poll without a timestamp is the nearest)."""
    data = resp.get("data") or {}
    rows = [r for r in data.get("optionsChain") or [] if isinstance(r, Mapping)]
    spot = next((float(r["ltp"]) for r in rows if r.get("option_type") in ("", None) and r.get("ltp")), None)
    exp = _ddmmyyyy(expiry) if expiry else None
    if exp is None:
        for e in data.get("expiryData") or []:
            exp = _ddmmyyyy(e.get("date")) if isinstance(e, Mapping) else None
            if exp is not None:
                break
    by: dict[float, dict[str, Any]] = {}
    for r in rows:
        side = r.get("option_type")
        if side not in ("CE", "PE") or r.get("strike_price") is None:
            continue
        k = float(r["strike_price"])
        e = by.setdefault(k, {"strike": k})
        for f_out, f_in in (("oi", "oi"), ("oich", "oich"), ("prev_oi", "prev_oi"), ("ltp", "ltp"), ("vol", "volume"),
                            ("bid", "bid"), ("ask", "ask"), ("ltpch", "ltpch"), ("oichp", "oichp")):  # fmt: skip
            if r.get(f_in) is not None:
                e[f"{side.lower()}_{f_out}"] = r[f_in]
        # greeks=1: Fyers nests delta, gamma, theta, vega and iv in a "greeks" object per leg (options-chain-v3; the
        # flat fields are read too, in case a response carries them there)
        gr = r.get("greeks")
        g: Mapping[str, Any] = gr if isinstance(gr, Mapping) else {}
        for f in ("iv", "delta", "gamma", "theta", "vega"):
            v = g.get(f, r.get(f))
            if v is not None:
                e[f"{side.lower()}_{f}"] = v
    strikes = [by[k] for k in sorted(by)]
    return exp, spot, chain_summary(strikes, spot), strikes


def chain_summary(strikes: Sequence[Mapping[str, Any]], spot: float | None) -> dict[str, Any]:
    """PCR, the biggest call / put OI strikes, max pain and ATM IV of one expiry's strikes."""
    ce = {s["strike"]: float(s.get("ce_oi") or 0) for s in strikes}
    pe = {s["strike"]: float(s.get("pe_oi") or 0) for s in strikes}
    summary: dict[str, Any] = {"pcr": None, "call_walls": [], "put_walls": [], "max_pain": None, "atm_iv": None,
                               "ce_oi": sum(ce.values()), "pe_oi": sum(pe.values())}  # fmt: skip
    if strikes:
        if summary["ce_oi"]:
            summary["pcr"] = round(summary["pe_oi"] / summary["ce_oi"], 3)
        ref = spot if spot is not None else strikes[len(strikes) // 2]["strike"]
        summary["call_walls"] = [
            k for k, _ in sorted(((k, v) for k, v in ce.items() if k >= ref), key=lambda x: -x[1])[:3]
        ]
        summary["put_walls"] = [
            k for k, _ in sorted(((k, v) for k, v in pe.items() if k <= ref), key=lambda x: -x[1])[:3]
        ]
        pain = {k: sum(max(0.0, k - s) * pe[s] + max(0.0, s - k) * ce[s] for s in ce) for k in ce}
        summary["max_pain"] = min(pain, key=lambda k: pain[k]) if pain else None
        atm = min(strikes, key=lambda s: abs(s["strike"] - ref))
        ivs = [float(v) for v in (atm.get("ce_iv"), atm.get("pe_iv")) if isinstance(v, int | float) and v > 0]
        summary["atm_iv"] = round(statistics.fmean(ivs), 2) if ivs else None
        summary["atm"] = atm["strike"]
    return summary


def chain_rows(objs: Iterable[tuple[int, Mapping[str, Any]]], day: dt.date) -> list[tuple[Any, ...]]:
    """One snapshot per stock and expiry per CHAIN_SNAPSHOT_MIN (the last poll in each window) from ``chain_sw``."""
    last: dict[tuple[str, str, int], tuple[int, Mapping[str, Any], Any]] = {}
    win = CHAIN_SNAPSHOT_MIN * 60 * 1_000_000_000
    for ns, obj in objs:
        resp = obj.get("resp")
        compact = isinstance(obj.get("strikes"), list)
        if not compact and (not isinstance(resp, Mapping) or resp.get("s") != "ok"):
            continue
        last[(str(obj.get("underlying")), str(obj.get("expiry")), ns // win)] = (ns, obj, obj.get("expiry"))
    rows = []
    for (name, _e, _w), (ns, obj, hint) in sorted(last.items()):
        if isinstance(obj.get("strikes"), list):  # the recorder's compact poll (owner 2026-12-21 20:57)
            exp, spot, strikes = _ddmmyyyy(hint), obj.get("spot"), list(obj["strikes"])
            summary = chain_summary(strikes, spot)
        else:
            exp, spot, summary, strikes = chain_snapshot(obj["resp"], hint)
        if exp is None:
            continue
        rows.append(
            (name, exp, _ist(ns), day, spot, json.dumps(summary, default=str), json.dumps(strikes, default=str))
        )
    return rows


# -- three monthly expiries together (owner 2026-12-21 19:42) ---------------------------------------------------

# OI change per strike: since the previous session (Fyers ``oich``), and intraday over 15 / 60 minutes and since the
# session's first poll (engine/plumbing/swing_view.oi_changes)
CHANGE_KEYS = ("ce_oich", "pe_oich", "ce_15m", "pe_15m", "ce_60m", "pe_60m", "ce_open", "pe_open")
HORIZON_DAYS = 21  # calendar days: the swing horizon, three weeks (15 sessions)
HORIZON_SESSIONS = 15
EXPIRY_FLOOR = 0.2  # an expiry inside its last days still pins price until it expires


def expiry_weight(exp: dt.date, today: dt.date, horizon: int = HORIZON_DAYS) -> float:
    """How much of the swing horizon an expiry's positions are alive for: min(1, days to expiry ÷ horizon), at least
    EXPIRY_FLOOR (0 once expired). The current month in its last week counts for little; the next and the month
    after count in full."""
    dte = (exp - today).days
    if dte < 0:
        return 0.0
    return max(EXPIRY_FLOOR, min(1.0, dte / horizon))


def horizon_iv(points: Sequence[tuple[float, float]], days: float = HORIZON_DAYS) -> float | None:
    """ATM IV (%) at ``days`` from the term structure [(days to expiry, ATM IV %)], interpolated in total variance
    (σ²·t linear in t, the standard way to read a vol term structure between expiries); flat beyond the ends."""
    pts = sorted((t, v) for t, v in points if t > 0 and v and v > 0)
    if not pts:
        return None
    if days <= pts[0][0]:
        return pts[0][1]
    if days >= pts[-1][0]:
        return pts[-1][1]
    for (t0, v0), (t1, v1) in itertools.pairwise(pts):
        if t0 <= days <= t1:
            w0, w1 = v0 * v0 * t0, v1 * v1 * t1
            w = w0 + (w1 - w0) * (days - t0) / (t1 - t0)
            return round(float((w / days) ** 0.5), 3)
    return pts[-1][1]


IV_MIN, IV_MAX = 0.03, 3.0  # implied vols outside 3 %..300 % are stale or crossed prices, not volatility
EXPIRY_CLOSE = dt.time(15, 30)


def fill_greeks(strikes: Sequence[dict[str, Any]], spot: float | None, expiry: dt.date, at: dt.datetime) -> bool:
    """Implied vol and gamma for a stock chain that comes without them (Fyers' stock option chains carry OI and LTP
    only, found 2026-12-22). Black-76 on the forward from put-call parity at the strike nearest the spot
    (F = K + C − P, which carries the cost of carry and dividends); the out-of-the-money side's price gives each
    strike's IV (the liquid side; the other side at that strike has the same IV by parity), and gamma — the same for
    the call and the put — follows from it. Vendor values are kept when present. In place; True when filled."""
    from engine.core.black76 import black76_greeks, implied_vol  # noqa: PLC0415

    if not strikes or spot is None or spot <= 0:
        return False
    if any(k.get("ce_iv") or k.get("pe_iv") or k.get("ce_gamma") or k.get("pe_gamma") for k in strikes):
        return False
    t = (dt.datetime.combine(expiry, EXPIRY_CLOSE, IST) - at.astimezone(IST)).total_seconds() / (365.0 * 86400)
    if t <= 0:
        return False
    both = [k for k in strikes if float(k.get("ce_ltp") or 0) > 0 and float(k.get("pe_ltp") or 0) > 0]
    if both:
        ref = min(both, key=lambda k: abs(float(k["strike"]) - spot))
        f = float(ref["strike"]) + float(ref["ce_ltp"]) - float(ref["pe_ltp"])
        if not 0.8 * spot <= f <= 1.2 * spot:
            f = spot
    else:
        f = spot
    filled = False
    for k in strikes:
        kk = float(k["strike"])
        order = ("ce", "pe") if kk >= f else ("pe", "ce")
        iv = None
        for side in order:
            px = float(k.get(f"{side}_ltp") or 0)
            iv = implied_vol("CE" if side == "ce" else "PE", px, f, kk, t) if px > 0 else None
            if iv is not None and IV_MIN <= iv <= IV_MAX:
                break
            iv = None
        if iv is None:
            continue
        g = black76_greeks("CE", f, kk, t, iv)
        if g is None:
            continue
        k["ce_iv"] = k["pe_iv"] = round(iv * 100, 2)
        k["ce_gamma"] = k["pe_gamma"] = g.gamma
        k["greeks"] = "computed"
        filled = True
    return filled


def combine_chains(snaps: Sequence[Mapping[str, Any]], today: dt.date) -> dict[str, Any]:
    """The three expiries as one chain for the swing horizon. ``snaps``: [{expiry, spot, summary, strikes}].
    Per strike: OI (and its change) summed with ``expiry_weight``; gamma the weighted-OI average, so
    OI × gamma = Σ weight × OI × gamma — the dealer gamma exposure summed across expiries, as GEX is
    aggregated across expirations. Also the ATM-IV term structure and the horizon IV."""
    by: dict[float, dict[str, float]] = {}
    weights: dict[str, float] = {}
    term: list[tuple[float, float]] = []
    spot = None
    for s in snaps:
        exp = s.get("expiry")
        exp_d = exp if isinstance(exp, dt.date) else dt.date.fromisoformat(str(exp)[:10]) if exp else None
        if exp_d is None:
            continue
        w = expiry_weight(exp_d, today)
        weights[exp_d.isoformat()] = round(w, 3)
        if s.get("spot") is not None and spot is None:
            spot = float(s["spot"])
        iv = (s.get("summary") or {}).get("atm_iv")
        if isinstance(iv, int | float) and iv > 0:
            term.append(((exp_d - today).days + 0.5, float(iv)))
        if w <= 0:
            continue
        for k in s.get("strikes") or []:
            st = float(k["strike"])
            e = by.setdefault(st, dict.fromkeys(("ce_oi", "pe_oi", "ce_gx", "pe_gx", *CHANGE_KEYS), 0.0))
            for side in ("ce", "pe"):
                oi = float(k.get(f"{side}_oi") or 0.0) * w
                e[f"{side}_oi"] += oi
                e[f"{side}_gx"] += oi * float(k.get(f"{side}_gamma") or 0.0)
            for c in CHANGE_KEYS:
                e[c] += float(k.get(c) or 0.0) * w
    strikes = []
    for st in sorted(by):
        e = by[st]
        strikes.append({
            "strike": st, "ce_oi": round(e["ce_oi"]), "pe_oi": round(e["pe_oi"]),
            "ce_gamma": e["ce_gx"] / e["ce_oi"] if e["ce_oi"] else 0.0,
            "pe_gamma": e["pe_gx"] / e["pe_oi"] if e["pe_oi"] else 0.0,
            **{c: round(e[c]) for c in CHANGE_KEYS},
        })  # fmt: skip
    hiv = horizon_iv(term)
    return {"spot": spot, "strikes": strikes, "weights": weights, "term": term, "horizon_iv": hiv,
            "summary": {"atm_iv": hiv}}  # fmt: skip


# -- liquidity ---------------------------------------------------------------------------------------------------


def liquidity(
    turnover: float | None, spread_ticks: float | None, depth5: float | None, tick: float | None = None,
    price: float | None = None,
) -> tuple[str, dict[str, Any]]:  # fmt: skip
    """HIGH / MEDIUM / LOW from the futures' turnover, then one step down for a wide spread (basis points of the
    price) or a thin top 5."""
    steps = ["LOW", "MEDIUM", "HIGH"]
    t = turnover or 0.0
    k = 2 if t >= LIQ_HIGH_TURNOVER else 1 if t >= LIQ_MED_TURNOVER else 0
    why = [f"turnover ₹{t / 1e7:,.0f} cr"]
    bps = None
    if spread_ticks is not None and tick and price:
        bps = round(spread_ticks * tick / price * 1e4, 1)
        why.append(f"median spread {spread_ticks:g} ticks = {bps:g} bps")
        if bps > LIQ_MAX_SPREAD_BPS:
            k = max(0, k - 1)
            why[-1] += f" (> {LIQ_MAX_SPREAD_BPS:g})"
    if depth5 is not None and depth5 < LIQ_MIN_DEPTH:
        k = max(0, k - 1)
        why.append(f"top-5 depth ₹{depth5 / 1e5:,.0f} lakh (< ₹{LIQ_MIN_DEPTH / 1e5:,.0f} lakh)")
    return steps[k], {"turnover": round(t), "spread_ticks": spread_ticks, "spread_bps": bps, "depth5_value": depth5,
                      "why": "; ".join(why)}  # fmt: skip


def history_client(cfg: Any, *, paced: bool = False) -> Any:
    """A budgeted history client on the dashboard's Fyers token (the SDK stays in engine/plumbing, GAL003).
    ``paced``: the caller holds itself to one request a second, so the market-window stop is lifted (owner
    2026-12-23 11:59: the Tier B backfill during the session)."""
    import os  # noqa: PLC0415
    import time  # noqa: PLC0415

    from fyers_apiv3 import fyersModel  # noqa: PLC0415

    from engine.plumbing.backfill_jobs import _market_window  # noqa: PLC0415
    from engine.plumbing.budget import RateLimitGuard, data_budget  # noqa: PLC0415
    from engine.plumbing.fyers_auth import TokenStore, auth_check  # noqa: PLC0415
    from engine.plumbing.history import HistoryClient  # noqa: PLC0415
    from engine.plumbing.paths import sdk_log_dir, state_dir, token_path  # noqa: PLC0415

    rec = TokenStore(token_path(), os.environ["DASHBOARD_LOGIN_SECRET"]).load()
    auth_check(rec, time.time_ns(), log_dir=str(sdk_log_dir()))
    assert rec is not None
    model = fyersModel.FyersModel(client_id=rec.app_id, token=rec.access_token, is_async=False,
                                  log_path=str(sdk_log_dir()))  # fmt: skip
    budget = data_budget(cfg, state_dir() / "api_ledger")
    caps = {k: int(v) for k, v in cfg.system.FYERS_HISTORY_MAX_DAYS.items()}
    return HistoryClient(model, budget, RateLimitGuard(budget), caps, stop_check=None if paced else _market_window)


# -- database ----------------------------------------------------------------------------------------------------

CANDLE_SQL = (
    "INSERT INTO galadriel.swing_candles (underlying, kind, tf, ts, symbol, open, high, low, close, volume, oi) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (underlying, kind, tf, ts) DO UPDATE SET "
    "open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low, close = EXCLUDED.close, "
    "volume = EXCLUDED.volume, oi = EXCLUDED.oi, symbol = EXCLUDED.symbol"
)
FLOW_SQL = (
    "INSERT INTO galadriel.swing_flow_1m (underlying, ts, session_date, symbol, volume, buy_vol, sell_vol, uncl_vol, "
    "delta, cvd, cells) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (underlying, ts) DO NOTHING"
)
OB_SQL = (
    "INSERT INTO galadriel.swing_ob_daily (underlying, session_date, symbol, summary, quality) VALUES (%s,%s,%s,%s,%s) "
    "ON CONFLICT (underlying, session_date) DO UPDATE SET summary = EXCLUDED.summary, quality = EXCLUDED.quality"
)
CHAIN_SQL = (
    "INSERT INTO galadriel.swing_chain (underlying, expiry, ts, session_date, spot, summary, strikes) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (underlying, expiry, ts) DO NOTHING"
)
LIQ_SQL = (
    "INSERT INTO galadriel.swing_liquidity (underlying, session_date, grade, metrics) VALUES (%s,%s,%s,%s) "
    "ON CONFLICT (underlying, session_date) DO UPDATE SET grade = EXCLUDED.grade, metrics = EXCLUDED.metrics"
)


def candle_rows(name: str, kind: str, tf: str, symbol: str, candles: Iterable[Any]) -> list[tuple[Any, ...]]:
    out = []
    for c in candles:
        ts = dt.datetime.combine(c.trade_date, dt.time(0, 0), IST) if tf == "1d" else c.ist
        out.append((name, kind, tf, ts, symbol, c.open, c.high, c.low, c.close, c.volume, c.oi))
    return out


def last_candle(conn: Any, name: str, kind: str, tf: str) -> dt.datetime | None:
    r = conn.execute("SELECT max(ts) FROM galadriel.swing_candles WHERE underlying = %s AND kind = %s AND tf = %s",
                     (name, kind, tf)).fetchone()  # fmt: skip
    return r[0] if r else None


def day_turnover(conn: Any, name: str, day: dt.date) -> float | None:
    """The futures' traded value on ``day`` (Σ volume × typical price over its 1-minute candles)."""
    r = conn.execute(
        "SELECT sum(volume * (high + low + close) / 3) FROM galadriel.swing_candles WHERE underlying = %s AND "
        "kind = 'FUT' AND tf = '1m' AND ts >= %s AND ts < %s",
        (name, dt.datetime.combine(day, dt.time(0, 0), IST), dt.datetime.combine(day + dt.timedelta(days=1),
                                                                                  dt.time(0, 0), IST)),
    ).fetchone()  # fmt: skip
    return None if r is None or r[0] is None else float(r[0])
