"""Measure the Orderbook SPEC_GAP thresholds on one recorded session (OB §14, scheduled calibration).

    uv run python tools/ob_calibrate.py /var/lib/galadriel/recordings/2026-12-02 [--json out.json]

One replay through the real Orderbook Desk (``tools.ob_replay.run``) collects raw distributions; pure
functions turn each distribution into one provisional value with the rule written next to it. Values are
provisional: one session is one sample, and every rule is a percentile of THIS market's own behaviour, so a
later session re-runs the same rules and replaces the numbers.

Rules (percentiles are nearest-rank):
  MIN_COVERAGE_PTS   p5 of min(depth reach below mid, above mid) over published seconds → the flag holds in
                     ≤5 % of normal seconds and only on a genuinely thin book.
  MAX_CLOCK_SKEW_MS  p99.9 of |local − exchange| on TBT frames (exchange stamps are ms there), ×1.5, rounded
                     up to 50 ms; the data socket's second-resolution stamps are reported, not used.
  CVD_SLOPE_SEC      FLOW_WINDOW_SEC (the spec's flow horizon) — the regression spans the same minute FI does.
  CVD_SLOPE_N        median print count per CVD_SLOPE_SEC window → both limits cover the same span typically.
  FLOW_MIN_VOL       p10 classified lots per FLOW_WINDOW_SEC window → FI is withheld in the quietest 10 %.
  OFI_WINDOW_SEC     of {5,10,15,30,60} s, the window whose summed level-1 OFI best predicts the next window's
                     mid change (Spearman ρ); Cont–Kukanov–Stoikov's 10 s when none has ρ > 0.
  PERSIST_MIN_SCORE  median selected-magnet score.
  MAGNET_HOLD_SEC    median run length (s) of the same leading magnet price, clamped to [3, 60].
  ICE_REFILL_MS      p90 latency from a ≥50 % drop at an unchanged native level back to ≥ICE_REFILL_PCT of the
                     pre-drop size, within 5 s.
  SWEEP_WINDOW_MS    3 × median TBT inter-update gap, rounded up to 50 ms, at least 100.
  SWEEP_LEVELS       p99 native levels consumed on one side within SWEEP_WINDOW_MS, at least 3.
  ABSORB_MULT        p95 of (1 s volume ÷ trailing 300 s mean per second), rounded to 0.5, at least 2.
  ABSORB_HOLD_SEC    median seconds the last price stays within ±BUCKET of its level after such a second,
                     clamped to [5, 60].
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import sys
from bisect import bisect_left
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NS = 1_000_000_000
MS = 1_000_000


def pct(xs: list[float], p: float) -> float | None:
    """Nearest-rank percentile, ``p`` in [0, 100]."""
    if not xs:
        return None
    s = sorted(xs)
    k = max(0, min(len(s) - 1, math.ceil(p / 100 * len(s)) - 1))
    return float(s[k])


def ceil_to(x: float, step: float) -> float:
    return math.ceil(x / step - 1e-9) * step


def spearman(a: list[float], b: list[float]) -> float | None:
    n = len(a)
    if n < 10:
        return None

    def ranks(v: list[float]) -> list[float]:
        order = sorted(range(n), key=lambda i: v[i])
        r = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r

    ra, rb = ranks(a), ranks(b)
    ma, mb = sum(ra) / n, sum(rb) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb, strict=True))
    va = math.sqrt(sum((x - ma) ** 2 for x in ra))
    vb = math.sqrt(sum((y - mb) ** 2 for y in rb))
    return None if va == 0 or vb == 0 else cov / (va * vb)


def window_sums(events: list[tuple[int, float]], start_ns: int, end_ns: int, w_ns: int) -> list[float]:
    """Sum of event values per consecutive ``w_ns`` window in [start, end)."""
    n = max(0, (end_ns - start_ns) // w_ns)
    out = [0.0] * n
    for t, v in events:
        k = (t - start_ns) // w_ns
        if 0 <= k < n:
            out[k] += v
    return out


def runs(seq: list[Any]) -> list[int]:
    """Lengths of maximal runs of equal, non-None consecutive values."""
    out: list[int] = []
    prev, n = None, 0
    for x in seq:
        if x is not None and x == prev:
            n += 1
            continue
        if prev is not None and n:
            out.append(n)
        prev, n = x, (1 if x is not None else 0)
    if prev is not None and n:
        out.append(n)
    return out


def choose_ofi_window(ofi: list[tuple[int, float]], mids: list[tuple[int, float]]) -> tuple[int, dict[int, Any]]:
    """Window (s) whose summed OFI best predicts the next window's mid change; 10 s when none is positive."""
    if not ofi or len(mids) < 2:
        return 10, {}
    t0, t1 = mids[0][0], mids[-1][0]
    mt = [t for t, _ in mids]

    def mid_at(t: int) -> float:
        i = bisect_left(mt, t)
        return mids[min(i, len(mids) - 1)][1]

    scores: dict[int, Any] = {}
    for w in (5, 10, 15, 30, 60):
        wn = w * NS
        sums = window_sums(ofi, t0, t1, wn)
        x, y = [], []
        for k in range(len(sums) - 1):
            a = t0 + (k + 1) * wn
            x.append(sums[k])
            y.append(mid_at(a + wn) - mid_at(a))
        scores[w] = spearman(x, y)
    best = max((w for w in scores if scores[w] is not None), key=lambda w: scores[w], default=None)
    if best is None or scores[best] <= 0:
        return 10, scores
    return best, scores


def refill_latencies(level_series: dict[tuple[str, int], list[tuple[int, int]]], pct_back: float) -> list[float]:
    """ms from a ≥50 % drop at one native (side, price) back to ≥ ``pct_back`` of the pre-drop size, ≤5 s."""
    out: list[float] = []
    for series in level_series.values():
        drop_at = pre = None
        prev = None
        for t, q in series:
            if prev is not None and drop_at is None and prev > 0 and q <= 0.5 * prev:
                drop_at, pre = t, prev
            elif drop_at is not None and pre is not None:
                if t - drop_at > 5 * NS:
                    drop_at = pre = None
                elif q >= pct_back * pre:
                    out.append((t - drop_at) / MS)
                    drop_at = pre = None
            prev = q
    return out


def sweep_levels(consumed: list[tuple[int, str, int]], w_ns: int) -> list[int]:
    """Native levels consumed on one side inside each ``w_ns`` run that starts at a consuming update."""
    out: list[int] = []
    by_side: dict[str, list[tuple[int, int]]] = collections.defaultdict(list)
    for t, side, k in consumed:
        by_side[side].append((t, k))
    for ev in by_side.values():
        j = 0
        acc = 0
        for i in range(len(ev)):
            while ev[j][0] < ev[i][0] - w_ns:
                acc -= ev[j][1]
                j += 1
            acc += ev[i][1]
            out.append(acc)
    return out


def absorption(sec_vol: dict[int, float], sec_px: dict[int, float], bucket: float) -> tuple[list[float], list[float]]:
    """Per-second volume ratios to the trailing 300 s mean, and hold times after the top-5 % seconds."""
    secs = sorted(sec_vol)
    if not secs:
        return [], []
    lo, hi = secs[0], secs[-1]
    vol = [sec_vol.get(s, 0.0) for s in range(lo, hi + 1)]
    ratios: list[tuple[int, float]] = []
    acc = 0.0
    for i, v in enumerate(vol):
        if i >= 300:
            mean = acc / 300
            if mean > 0 and v > 0:
                ratios.append((lo + i, v / mean))
            acc -= vol[i - 300]
        acc += v
    rs = [r for _, r in ratios]
    cut = pct(rs, 95)
    holds: list[float] = []
    if cut is not None:
        for s, r in ratios:
            p0 = sec_px.get(s)
            if r < cut or p0 is None:
                continue
            h = 0
            for d in range(1, 121):
                p = sec_px.get(s + d)
                if p is not None and abs(p - p0) > bucket:
                    break
                h = d
            holds.append(float(h))
    return rs, holds


def derive(c: dict[str, Any], cfg_ob: dict[str, float]) -> dict[str, dict[str, Any]]:
    """Turn collected distributions into {name: {value, n, measure}}; value None when the sample is too thin."""
    out: dict[str, dict[str, Any]] = {}

    def put(name: str, value: float | None, n: int, measure: str) -> None:
        out[name] = {"value": value, "n": n, "measure": measure}

    cov = c["coverage_min_pts"]
    v = pct(cov, 5)
    put(
        "MIN_COVERAGE_PTS",
        None if v is None else math.floor(v * 10) / 10,
        len(cov),
        f"p5 min-side depth reach; p50 {pct(cov, 50)}",
    )

    sk = c["skew_tbt_ms"]
    v = pct(sk, 99.9)
    put(
        "MAX_CLOCK_SKEW_MS",
        None if v is None else max(100.0, ceil_to(v * 1.5, 50)),
        len(sk),
        f"TBT |local-exch| p50 {pct(sk, 50)} p99.9 {v}; data-socket p50 {pct(c['skew_data_ms'], 50)}",
    )

    flow_w = int(cfg_ob["FLOW_WINDOW_SEC"])
    put("CVD_SLOPE_SEC", float(flow_w), 0, "= FLOW_WINDOW_SEC")
    pc = c["prints_per_flow_window"]
    v = pct(pc, 50)
    put(
        "CVD_SLOPE_N",
        None if v is None or v < 3 else float(round(v)),
        len(pc),
        f"median prints per {flow_w}s; p10 {pct(pc, 10)}",
    )

    cv = c["classified_lots_per_flow_window"]
    v = pct(cv, 10)
    put(
        "FLOW_MIN_VOL",
        None if v is None else float(max(1, math.floor(v))),
        len(cv),
        f"p10 classified lots per {flow_w}s; p50 {pct(cv, 50)}",
    )

    w, scores = choose_ofi_window(c["ofi"], c["mids"])
    put(
        "OFI_WINDOW_SEC",
        float(w),
        len(c["ofi"]),
        "spearman(OFI_w, next-w mid chg) "
        + json.dumps({k: None if s is None else round(s, 3) for k, s in scores.items()}),
    )

    ms = c["magnet_scores"]
    v = pct(ms, 50)
    put(
        "PERSIST_MIN_SCORE",
        None if v is None else round(v, 2),
        len(ms),
        f"median selected-magnet score; p25 {pct(ms, 25)}",
    )

    rl = [float(x) for side in ("buy", "sell") for x in runs(c["magnet_leaders"][side])]
    v = pct(rl, 50)
    put(
        "MAGNET_HOLD_SEC",
        None if v is None else float(min(60, max(3, round(v)))),
        len(rl),
        f"median leader run (s); p75 {pct(rl, 75)}",
    )

    rf = c["refill_ms"]
    v = pct(rf, 90)
    put(
        "ICE_REFILL_MS",
        None if v is None or len(rf) < 30 else max(50.0, ceil_to(v, 50)),
        len(rf),
        f"p90 drop→refill latency; p50 {pct(rf, 50)}",
    )

    gaps = c["tbt_gap_ms"]
    g = pct(gaps, 50)
    sw = None if g is None else max(100.0, ceil_to(3 * g, 50))
    put("SWEEP_WINDOW_MS", sw, len(gaps), f"3 × median TBT gap ({g} ms)")
    if sw is not None:
        lv = sweep_levels(c["consumed"], int(sw * MS))
        v = pct([float(x) for x in lv], 99)
        put(
            "SWEEP_LEVELS",
            None if v is None else float(max(3, math.ceil(v))),
            len(lv),
            f"p99 levels consumed per {sw:.0f} ms; p90 {pct([float(x) for x in lv], 90)}",
        )

    rs, holds = absorption(c["sec_vol"], c["sec_px"], float(cfg_ob["BUCKET"]))
    v = pct(rs, 95)
    put(
        "ABSORB_MULT",
        None if v is None else max(2.0, round(v * 2) / 2),
        len(rs),
        f"p95 1s vol / trailing-300s mean; p99 {pct(rs, 99)}",
    )
    v = pct(holds, 50)
    put(
        "ABSORB_HOLD_SEC",
        None if v is None else float(min(60, max(5, round(v)))),
        len(holds),
        f"median hold within ±BUCKET after top-5% second; p25 {pct(holds, 25)}",
    )
    return out


def collect(session: Path, hours: str | None) -> tuple[dict[str, Any], dict[str, float]]:
    from tools.ob_replay import run  # noqa: PLC0415  (heavy import only when replaying)

    c: dict[str, Any] = {
        "coverage_min_pts": [],
        "skew_tbt_ms": [],
        "skew_data_ms": [],
        "prints_per_flow_window": [],
        "classified_lots_per_flow_window": [],
        "ofi": [],
        "mids": [],
        "magnet_scores": [],
        "magnet_leaders": {"buy": [], "sell": []},
        "refill_ms": [],
        "tbt_gap_ms": [],
        "consumed": [],
        "sec_vol": collections.defaultdict(float),
        "sec_px": {},
    }
    st: dict[str, Any] = {"levels": collections.defaultdict(list), "last_tbt": None, "win": None, "np": 0, "nl": 0.0}
    cfg_ob: dict[str, float] = {}

    def setup(desk: Any, _ind: Any) -> None:
        cfg_ob["FLOW_WINDOW_SEC"] = float(desk.cfg.ob.FLOW_WINDOW_SEC)
        cfg_ob["BUCKET"] = float(desk.cfg.ob.BUCKET)
        cfg_ob["ICE_REFILL_PCT"] = float(desk.cfg.ob.ICE_REFILL_PCT)
        lot = int(desk.lot_size) if getattr(desk, "lot_size", None) else 1
        tick = float(desk.tick)
        fw = int(cfg_ob["FLOW_WINDOW_SEC"]) * NS
        for sel in desk.magnets.values():
            sel.hold_ns = 0  # leader with hysteresis only: its run lengths are what a hold must outlast
        orig_depth = desk.on_depth
        book = desk.book

        def on_depth(u: Any, local_ns: int) -> None:
            if u.ticker != desk.ticker:
                orig_depth(u, local_ns)
                return
            if u.exch_ns:
                c["skew_tbt_ms"].append(abs(local_ns - u.exch_ns) / MS)
            if st["last_tbt"] is not None:
                c["tbt_gap_ms"].append((local_ns - st["last_tbt"]) / MS)
            st["last_tbt"] = local_ns
            pb = [s.price for s in book.bids if s.live()]
            pa = [s.price for s in book.asks if s.live()]
            b0, a0 = book.bids[0], book.asks[0]
            prev = (b0.price, b0.qty, a0.price, a0.qty) if b0.live() and a0.live() else None
            orig_depth(u, local_ns)
            b1, a1 = book.bids[0], book.asks[0]
            if prev and b1.live() and a1.live() and not u.snapshot:
                pbp, pbq, pap, paq = prev
                e = (b1.qty if b1.price >= pbp else 0) - (pbq if b1.price <= pbp else 0)
                e -= (a1.qty if a1.price <= pap else 0) - (paq if a1.price >= pap else 0)
                if e:
                    c["ofi"].append((local_ns, float(e)))
                c["mids"].append((local_ns, (b1.price + a1.price) / 2 * tick))
                nb, na = b1.price, a1.price
                kb = sum(1 for p in pb if p > nb)
                ka = sum(1 for p in pa if p < na)
                if kb:
                    c["consumed"].append((local_ns, "BID", kb))
                if ka:
                    c["consumed"].append((local_ns, "ASK", ka))
            if not u.snapshot:
                for side, slots in (("BID", book.bids), ("ASK", book.asks)):
                    for s in slots[:5]:
                        if s.live():
                            st["levels"][(side, s.price)].append((local_ns, s.qty))

        desk.on_depth = on_depth

        def on_print(pr: Any, _bar: int) -> None:
            s = pr.local_ns // NS
            c["sec_vol"][s] += pr.qty / lot
            c["sec_px"][s] = pr.price_ticks * tick
            w = pr.local_ns // fw
            if st["win"] != w:
                if st["win"] is not None:
                    c["prints_per_flow_window"].append(float(st["np"]))
                    c["classified_lots_per_flow_window"].append(st["nl"])
                st["win"], st["np"], st["nl"] = w, 0, 0.0
            st["np"] += 1
            if pr.side is not None:
                st["nl"] += pr.qty / lot

        desk.print_sinks.append(on_print)

    def hook(_now: int, snap: dict[str, Any], _ind: dict[str, Any]) -> None:
        cov = snap.get("coverage") or {}
        lo, hi = cov.get("depth_low"), cov.get("depth_high")
        bb, ba = snap.get("best_bid"), snap.get("best_ask")
        if lo is not None and hi is not None and bb is not None and ba is not None:
            mid = (bb + ba) / 2
            c["coverage_min_pts"].append(min(mid - lo, hi - mid))
        mags = snap.get("magnets") or {}
        for side in ("buy", "sell"):
            m = mags.get(side)
            c["magnet_leaders"][side].append(None if m is None else m.get("price"))
            if m is not None and m.get("score") is not None:
                c["magnet_scores"].append(float(m["score"]))

    from engine.plumbing.recorder import Kind, read_stream  # noqa: PLC0415

    run(session, hours, hook=hook, setup=setup)
    for rec in read_stream(session / "data.galrec"):
        if rec.kind is Kind.JSON and rec.exch_ns:
            c["skew_data_ms"].append(abs(rec.local_ns - rec.exch_ns) / MS)
    series = {k: sorted(v) for k, v in st["levels"].items()}
    c["refill_ms"] = refill_latencies(series, cfg_ob["ICE_REFILL_PCT"])
    return c, cfg_ob


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("session", type=Path)
    ap.add_argument("--session-hours", dest="hours")
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    c, cfg_ob = collect(a.session, a.hours)
    res = derive(c, cfg_ob)
    text = json.dumps({"session": a.session.name, "values": res}, indent=2, default=str)
    if a.json:
        a.json.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
