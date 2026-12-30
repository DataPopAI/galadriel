"""Buyer and seller traps on 15-minute bars from the footprint (owner 2026-12-30: a bold **T** on the stock's 15-minute
chart — green for a buyer trap, red for a seller trap).

The footprint is the bar's traded volume at each price, split by aggressor — bought at the ask / sold at the bid —
as classified against the order book (the 50-level TBT book for the 15 Tier-A stocks after the session, the best
bid / ask of the data socket for the rest and for today's live minutes; swing_flow_1m.cells).

**Buyer trap** — buyers chased the high and got stuck:
  1. *Aggression at the top*: of the bar's aggressive buying, at least ``ZONE_SHARE`` traded in the top ``ZONE_FRAC``
     of the bar's footprint range, and the buyers out-hit the sellers there by at least ``ZONE_DELTA_FRAC`` of the
     bar's classified volume (offers were lifted at the highs);
  2. *Rejection*: the bar closed in its lower ``CLOSE_FRAC`` (the lifted offers held — absorbed — and price fell
     back below the buyers' entries);
  3. *No escape*: the next completed bar did not trade above the trap bar's high (while it is still forming, the
     trap is shown as provisional).
**Seller trap** — the mirror: aggressive selling hitting bids in the bottom zone, a close in the upper half, and the
next bar not trading below the low.

Bars too small to mean anything are skipped: a range under ``MIN_RANGE_MED`` × the median range of the loaded bars,
or classified volume under ``MIN_VOL_MED`` × the median. The bar that is still forming is never marked. Analysis
only: nothing here trades.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

ZONE_FRAC = 0.25  # the top / bottom quarter of the bar's footprint range
ZONE_SHARE = 0.35  # of the bar's aggressive buys (sells), traded in that zone
ZONE_DELTA_FRAC = 0.10  # the zone's delta, as a share of the bar's classified volume
CLOSE_FRAC = 0.5  # the close in the bar's lower (upper) half
MIN_RANGE_MED = 0.8  # × the median bar range
MIN_VOL_MED = 0.5  # × the median classified volume


def footprint(cells_lists: Iterable[Sequence[Sequence[float]]]) -> dict[float, list[float]]:
    """Minutes' cells ``[price, sold at bid, bought at ask, unclassified]`` → price → [sold, bought]."""
    out: dict[float, list[float]] = {}
    for cells in cells_lists:
        for c in cells:
            if len(c) < 3:
                continue
            a = out.setdefault(round(float(c[0]), 4), [0.0, 0.0])
            a[0] += float(c[1])
            a[1] += float(c[2])
    return out


def bar_trap(fp: Mapping[float, Sequence[float]], o: float, h: float, lo: float, c: float) -> dict[str, Any] | None:
    """The trap a bar's footprint shows (conditions 1 and 2), or None."""
    if not fp or h <= lo:
        return None
    prices = sorted(fp)
    top, bot = prices[-1], prices[0]
    span = top - bot
    if span <= 0:
        return None
    sold = sum(v[0] for v in fp.values())
    bought = sum(v[1] for v in fp.values())
    vol = sold + bought
    if vol <= 0:
        return None
    pos = (c - lo) / (h - lo)  # where the bar closed in its own range
    hi_cut, lo_cut = top - ZONE_FRAC * span, bot + ZONE_FRAC * span
    up_b = sum(v[1] for p, v in fp.items() if p >= hi_cut)
    up_s = sum(v[0] for p, v in fp.items() if p >= hi_cut)
    dn_b = sum(v[1] for p, v in fp.items() if p <= lo_cut)
    dn_s = sum(v[0] for p, v in fp.items() if p <= lo_cut)
    if bought > 0 and up_b / bought >= ZONE_SHARE and (up_b - up_s) / vol >= ZONE_DELTA_FRAC and pos <= CLOSE_FRAC:
        return {"kind": "BUYER", "zone_share": round(up_b / bought, 3), "zone_delta": int(up_b - up_s),
                "close_pos": round(pos, 3), "why": (
                    f"{up_b / bought * 100:.0f}% of the bar's aggressive buying hit offers in its top quarter "
                    f"(delta {up_b - up_s:+,.0f} there), then it closed in its lower half ({pos * 100:.0f}% of the "
                    "range): buyers at the high are trapped")}  # fmt: skip
    if sold > 0 and dn_s / sold >= ZONE_SHARE and (dn_s - dn_b) / vol >= ZONE_DELTA_FRAC and pos >= 1 - CLOSE_FRAC:
        return {"kind": "SELLER", "zone_share": round(dn_s / sold, 3), "zone_delta": int(dn_b - dn_s),
                "close_pos": round(pos, 3), "why": (
                    f"{dn_s / sold * 100:.0f}% of the bar's aggressive selling hit bids in its bottom quarter "
                    f"(delta {dn_b - dn_s:+,.0f} there), then it closed in its upper half ({pos * 100:.0f}% of the "
                    "range): sellers at the low are trapped")}  # fmt: skip
    return None


def mark_traps(bars: list[dict[str, Any]], fps: Sequence[Mapping[float, Sequence[float]] | None], forming: int) -> int:
    """Sets ``trap`` on each completed bar with one (``bars`` oldest first, ``fps`` aligned, ``forming`` the index of
    the bar still forming or −1); returns how many were marked."""
    ranges = [b["h"] - b["l"] for b in bars if b["h"] > b["l"]]
    vols = [sum(v[0] + v[1] for v in fp.values()) for fp in fps if fp]
    if not ranges or not vols:
        return 0
    r_med, v_med = statistics.median(ranges), statistics.median(vols)
    n = 0
    for i, (b, fp) in enumerate(zip(bars, fps, strict=True)):
        b.pop("trap", None)
        if fp is None or i == forming or (forming < 0 and i == len(bars) - 1 and b.get("live")):
            continue
        if b["h"] - b["l"] < MIN_RANGE_MED * r_med or sum(v[0] + v[1] for v in fp.values()) < MIN_VOL_MED * v_med:
            continue
        t = bar_trap(fp, b["o"], b["h"], b["l"], b["c"])
        if t is None:
            continue
        nxt = bars[i + 1] if i + 1 < len(bars) else None
        if nxt is not None and (i + 1 != forming):
            if (t["kind"] == "BUYER" and nxt["h"] > b["h"]) or (t["kind"] == "SELLER" and nxt["l"] < b["l"]):
                continue  # they escaped: no trap
            t["confirmed"] = True
        else:
            t["confirmed"] = False  # the next bar has not closed yet
        b["trap"] = t
        n += 1
    return n
