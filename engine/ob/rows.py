"""Per-row metrics, the cancel estimator, Big tags, probable icebergs, slices, sweeps and absorption (Orderbook §9).

Every quantity here that infers what happened to resting orders is **estimated** (§13). Pulled
quantity is display and level-reliability only: it is never a signal, and nothing here is ever
described as spoofing, layering or manipulation (§9.4).

Feed limit, stated once: prints are derived per data-socket push (``TRADE_SIZE_DERIVED``), so the
executed volume attributed to a price is the push's volume at its last traded price. Executions at
other levels inside the same push are invisible, which biases ``cancelled_est`` upward at levels a
fast push swept through. Measured on recorded sessions before any of these feed a decision.
"""

from __future__ import annotations

import bisect
import collections
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from engine.core import coef_variation, safe_div
from engine.core.stats import MAD_SCALE

__all__ = [
    "AbsorptionTracker",
    "BigTagger",
    "IcebergTracker",
    "LevelDiff",
    "RollingSums",
    "RowFlow",
    "cancelled_estimate",
    "iceberg_score",
    "slice_detect",
    "sweep_detect",
]


def cancelled_estimate(old_qty: int, new_qty: int, executed: int) -> int:
    """§9.1: on a decrease, ``max(0, |Δ| − executed_at_that_price_since_previous_update)``."""
    d = new_qty - old_qty
    return max(0, -d - executed) if d < 0 else 0


@dataclass(frozen=True, slots=True)
class LevelDiff:
    ts: int
    side: str  # BID | ASK
    price: int  # ticks
    added: int
    executed: int
    cancelled: int
    pulled_orders: int


_FIELDS = ("added", "executed", "cancelled", "pulled")


@dataclass
class RollingSums:
    """Per native level sums of ``LevelDiff`` fields over a fixed trailing window, kept incrementally.

    ``window()`` rescans the event queue; the ladder needs the same sums every second for every row, so
    they are added on arrival and subtracted on expiry instead (O(events) per session, not per publish).
    """

    window_ns: int
    q: collections.deque[LevelDiff] = field(default_factory=collections.deque)
    sums: dict[tuple[str, int], list[int]] = field(default_factory=dict)

    def add(self, d: LevelDiff) -> None:
        if not (d.added or d.executed or d.cancelled or d.pulled_orders):
            return  # an all-zero diff changes no sum
        self.q.append(d)
        s = self.sums.setdefault((d.side, d.price), [0, 0, 0, 0])
        s[0] += d.added
        s[1] += d.executed
        s[2] += d.cancelled
        s[3] += d.pulled_orders

    def expire(self, now_ns: int) -> None:
        cutoff = now_ns - self.window_ns
        while self.q and self.q[0].ts < cutoff:
            d = self.q.popleft()
            key = (d.side, d.price)
            s = self.sums.get(key)
            if s is None:  # every earlier event at this key netted to zero and was dropped; so did this one
                continue
            s[0] -= d.added
            s[1] -= d.executed
            s[2] -= d.cancelled
            s[3] -= d.pulled_orders
            if not any(s):
                del self.sums[key]

    def get(self, now_ns: int) -> dict[tuple[str, int], dict[str, int]]:
        self.expire(now_ns)
        return {k: dict(zip(_FIELDS, v, strict=True)) for k, v in self.sums.items()}


@dataclass
class RowFlow:
    """Price-keyed diffs of the positional book, with executions attributed first (§9.1)."""

    levels: dict[str, dict[int, tuple[int, int]]] = field(default_factory=lambda: {"BID": {}, "ASK": {}})
    executed_since: dict[tuple[str, int], int] = field(default_factory=lambda: collections.defaultdict(int))
    events: collections.deque[LevelDiff] = field(default_factory=collections.deque)
    rolling: list[RollingSums] = field(default_factory=list)

    def on_print(self, price: int, qty: int, side: str | None) -> None:
        """A BUY aggressor executes against asks, a SELL against bids."""
        if side == "BUY":
            self.executed_since[("ASK", price)] += qty
        elif side == "SELL":
            self.executed_since[("BID", price)] += qty

    def on_book(
        self, ts: int, bids: Iterable[tuple[int, int, int]], asks: Iterable[tuple[int, int, int]]
    ) -> list[LevelDiff]:
        """``bids``/``asks``: live ``(price, qty, nord)``. Prices that leave the visible range are not cancels."""
        out = []
        for side, cur_iter in (("BID", bids), ("ASK", asks)):
            cur = {p: (q, n) for p, q, n in cur_iter}
            prev = self.levels[side]
            if cur and prev:
                lo, hi = min(cur), max(cur)
                for p in set(prev) | set(cur):
                    if p not in cur and not lo <= p <= hi:
                        continue  # scrolled out of the 50-level window: unknown, not cancelled
                    oq, on = prev.get(p, (0, 0))
                    nq, nn = cur.get(p, (0, 0))
                    if oq == nq and on == nn:
                        continue
                    ex = self.executed_since.pop((side, p), 0)
                    canc = cancelled_estimate(oq, nq, ex)
                    pulled = (on - nn) if (nn < on and canc > 0) else 0
                    d = LevelDiff(
                        ts, side, p, max(0, nq - oq), min(ex, max(0, oq - nq)) if nq < oq else ex, canc, pulled
                    )
                    out.append(d)
                    self.events.append(d)
                    for r in self.rolling:
                        r.add(d)
            self.levels[side] = cur
        return out

    def window(self, now_ns: int, sec: float | None) -> dict[tuple[str, int], dict[str, int]] | None:
        """Per native level sums over the last ``sec`` seconds; null without a window (SPEC_GAP)."""
        if sec is None:
            return None
        cutoff = now_ns - int(sec * 1e9)
        while self.events and self.events[0].ts < cutoff - int(3600e9):
            self.events.popleft()
        agg: dict[tuple[str, int], dict[str, int]] = collections.defaultdict(
            lambda: {"added": 0, "executed": 0, "cancelled": 0, "pulled": 0}
        )
        for e in reversed(self.events):  # newest first: stop at the window edge
            if e.ts < cutoff:
                break
            a = agg[(e.side, e.price)]
            a["added"] += e.added
            a["executed"] += e.executed
            a["cancelled"] += e.cancelled
            a["pulled"] += e.pulled_orders
        return dict(agg)


@dataclass
class BigTagger:
    """Big Buyers on bid rows, Big Sellers on ask rows (§9.2), with hysteresis and minimum persistence."""

    lookback_ns: int
    big_z: float
    pct_of_side: float
    persist_ns: int
    row_samples: collections.deque[tuple[int, int]] = field(default_factory=collections.deque)
    level_samples: collections.deque[tuple[int, int]] = field(default_factory=collections.deque)
    on: dict[tuple[str, int], bool] = field(default_factory=dict)
    since: dict[tuple[str, int], int] = field(default_factory=dict)

    def sample(self, now_ns: int, row_qtys: Iterable[int], level_qtys: Iterable[int]) -> None:
        self.row_samples.extend((now_ns, q) for q in row_qtys)
        self.level_samples.extend((now_ns, q) for q in level_qtys)
        cutoff = now_ns - self.lookback_ns
        for dq in (self.row_samples, self.level_samples):
            while dq and dq[0][0] < cutoff:
                dq.popleft()

    def evaluate(
        self, now_ns: int, rows: Sequence[tuple[str, int, int, int]], side_depth: dict[str, int]
    ) -> dict[tuple[str, int], bool]:
        """``rows``: ``(side, bucket, qty, max_level_qty)``. Returns the tags currently shown."""
        rs = sorted(q for _, q in self.row_samples)
        ls = sorted(q for _, q in self.level_samples)
        big_min = float(rs[min(len(rs) - 1, int(0.75 * len(rs)))]) if rs else None  # BIG_MIN_LOTS (§9.2)
        # robust_z and percentile_rank of every row against the SAME window: the median, MAD and the
        # sorted level sample are computed once per evaluation, not once per row (identical results).
        z_den = None
        med = 0.0
        if rs:
            med = float(statistics.median(rs))
            mad = float(statistics.median(sorted(abs(v - med) for v in rs)))
            z_den = None if mad == 0.0 else MAD_SCALE * mad
        out = {}
        for side, bucket, qty, max_level in rows:
            key = (side, bucket)
            z = None if z_den is None else (qty - med) / z_den
            share = safe_div(qty, side_depth.get(side, 0))
            lvl_rank = 100.0 * bisect.bisect_left(ls, max_level) / len(ls) if ls else None
            scale = 0.8 if self.on.get(key) else 1.0  # off at 0.8× the threshold
            cond = (
                z is not None
                and big_min is not None
                and share is not None
                and z >= scale * self.big_z
                and qty >= scale * big_min
                and share >= scale * self.pct_of_side
            ) or (lvl_rank is not None and lvl_rank > 97.0)
            if cond:
                self.since.setdefault(key, now_ns)
                self.on[key] = now_ns - self.since[key] >= self.persist_ns or self.on.get(key, False)
            else:
                self.since.pop(key, None)
                self.on[key] = False
            out[key] = self.on[key]
        return out


def iceberg_score(
    refills: int, executed_through: int, max_displayed: int, refill_sizes: Sequence[int], cv_ref: float
) -> float | None:
    """§9.3: ``0.4·min(refills/6,1) + 0.4·min(exec/max_disp/6,1) + 0.2·regularity``; null below 3 refills."""
    if refills < 3 or max_displayed <= 0:
        return None
    cv = coef_variation(refill_sizes)
    if cv is None:
        return None
    regularity = 1.0 - min(max(cv / cv_ref, 0.0), 1.0)
    return 0.4 * min(refills / 6, 1.0) + 0.4 * min(executed_through / max_displayed / 6, 1.0) + 0.2 * regularity


@dataclass
class _Ice:
    refills: int = 0
    executed: int = 0
    max_displayed: int = 0
    refill_sizes: list[int] = field(default_factory=list)
    hit: tuple[int, int] | None = None  # (ts, displayed before the hit)
    low: int = 0


@dataclass
class IcebergTracker:
    """Refill signature per native level (§9.3). ``refill_ns`` None = ``ICE_REFILL_MS`` SPEC_GAP: nothing is tracked."""

    refill_pct: float
    refill_ns: int | None
    levels: dict[tuple[str, int], _Ice] = field(default_factory=dict)

    def on_diff(self, d: LevelDiff, new_qty: int, old_qty: int) -> None:
        if self.refill_ns is None:
            return
        key = (d.side, d.price)
        s = self.levels.setdefault(key, _Ice())
        s.executed += d.executed
        s.max_displayed = max(s.max_displayed, old_qty, new_qty)
        if new_qty == 0 and d.cancelled > 0:
            self.levels.pop(key, None)  # the level did not keep its price: reset
            return
        if d.executed > 0 and new_qty < old_qty and s.hit is None:
            s.hit, s.low = (d.ts, old_qty), new_qty
        elif s.hit is not None:
            s.low = min(s.low, new_qty)
            if d.ts - s.hit[0] > self.refill_ns:
                s.hit = None
            elif new_qty >= self.refill_pct * s.hit[1]:
                s.refills += 1
                s.refill_sizes.append(new_qty - s.low)
                s.hit = None

    def score(self, side: str, price: int, cv_ref: float, min_refills: int, exec_mult: float) -> float | None:
        s = self.levels.get((side, price))
        if s is None or s.refills < min_refills or s.executed < exec_mult * s.max_displayed:
            return None
        return iceberg_score(s.refills, s.executed, s.max_displayed, s.refill_sizes, cv_ref)


@dataclass
class _Absorb:
    start_ns: int
    resting0: int


@dataclass
class AbsorptionTracker:
    """§9.4 ``ABSORBED_AT_<price>`` per display row (side, bucket ticks).

    A row is a candidate when its executed volume over the last second is at least ``mult`` times its
    mean per second over the trailing row window. It is confirmed when, for ``hold_ns`` afterwards,
    the last price never trades through the row (below a bid row's floor, above an ask row's ceiling)
    and its resting quantity is back to at least ``refill_frac`` of what it was at the trigger. A
    confirmed row stays marked for ``show_ns``. Estimated, like every inference about resting orders.
    """

    mult: float
    hold_ns: int
    refill_frac: float
    show_ns: int
    cand: dict[tuple[str, int], _Absorb] = field(default_factory=dict)
    marked: dict[tuple[str, int], int] = field(default_factory=dict)  # key → confirmed at

    def update(  # noqa: PLR0917
        self,
        now_ns: int,
        exec_1s: dict[tuple[str, int], int],
        exec_mean: dict[tuple[str, int], float],
        resting: dict[tuple[str, int], int],
        last_ticks: int | None,
        bucket_ticks: int,
    ) -> list[tuple[str, int]]:
        """Returns the rows confirmed on this call."""
        for key, ex in exec_1s.items():
            mean = exec_mean.get(key, 0.0)
            if key not in self.cand and ex > 0 and mean > 0 and ex >= self.mult * mean:
                self.cand[key] = _Absorb(now_ns, resting.get(key, 0))
        done = []
        for key, c in list(self.cand.items()):
            side, b = key
            through = last_ticks is not None and (last_ticks < b if side == "BID" else last_ticks > b)
            if through:
                del self.cand[key]
            elif now_ns - c.start_ns >= self.hold_ns:
                del self.cand[key]
                if c.resting0 > 0 and resting.get(key, 0) >= self.refill_frac * c.resting0:
                    self.marked[key] = now_ns
                    done.append(key)
        for key, t in list(self.marked.items()):
            if now_ns - t > self.show_ns:
                del self.marked[key]
        _ = bucket_ticks
        return done

    def absorbed(self, key: tuple[str, int]) -> bool:
        return key in self.marked


def slice_detect(prints: Sequence[tuple[int, int]], min_prints: int, cv_max: float) -> bool | None:
    """``ALGO_SLICE_PROBABLE`` at one price: ``(ts_ns, size)`` within the window; CV of sizes and of gaps ≤ max."""
    if len(prints) < min_prints:
        return False
    ps = sorted(prints)
    sizes = [q for _, q in ps]
    gaps = [ps[i + 1][0] - ps[i][0] for i in range(len(ps) - 1)]
    cs, cg = coef_variation(sizes), coef_variation(gaps)
    if cs is None or cg is None:
        return None
    return cs <= cv_max and cg <= cv_max


def sweep_detect(prints: Sequence[tuple[int, int, str]], levels: int | None, window_ns: int | None) -> str | None:
    """``SWEEP_BUY`` / ``SWEEP_SELL`` across ≥ ``SWEEP_LEVELS`` native levels within ``SWEEP_WINDOW_MS``.

    ``prints``: ``(ts_ns, price_ticks, side)``, newest last. Null while either constant is a SPEC_GAP.
    """
    if levels is None or window_ns is None or not prints:
        return None
    t_end = prints[-1][0]
    for side in ("BUY", "SELL"):
        prices = {p for t, p, s in prints if s == side and t >= t_end - window_ns}
        if len(prices) >= levels:
            return f"SWEEP_{side}"
    return "NONE"
