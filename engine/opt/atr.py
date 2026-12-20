"""Wilder ATR — the fund's single ATR implementation (Options §5.7, FUNCTION_CATALOG ``atr(period, tf)``).

``ATR_PERIOD`` for the Options gates is still a SPEC_GAP; consumers that state their own period (the
swing threshold, Execution §15.2: ATR(14) on 5-minute bars) pass it explicitly. Null until
``period`` true ranges exist — never a partial average presented as the ATR.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = ["WilderAtr", "continuous_seed", "true_range"]


def true_range(high: float, low: float, prev_close: float | None) -> float:
    if prev_close is None:
        return high - low
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


@dataclass
class WilderAtr:
    """Seeded with the mean of the first ``period`` true ranges, then ``ATR = (ATR·(n−1) + TR)/n``."""

    period: int
    value: float | None = None
    _seed: list[float] | None = None
    _prev_close: float | None = None

    def __post_init__(self) -> None:
        if self.period < 1:
            raise ValueError("ATR period must be >= 1")
        self._seed = []

    def seed(self, value: float | None, prev_close: float | None) -> None:
        """Carry the series on from earlier sessions, as every charting platform does (TradingView, NinjaTrader,
        StockCharts: one continuous Wilder series over all bars; owner 2026-12-21 03:42). ``prev_close`` is the last
        close of the same contract (None across a futures roll: the first bar's true range is then its own range)."""
        if value is not None and value > 0:
            self.value = float(value)
        self._prev_close = prev_close

    def update(self, high: float, low: float, close: float) -> float | None:
        tr = true_range(high, low, self._prev_close)
        self._prev_close = close
        if self.value is None:
            assert self._seed is not None
            self._seed.append(tr)
            if len(self._seed) == self.period:
                self.value = sum(self._seed) / self.period
            return self.value
        self.value = (self.value * (self.period - 1) + tr) / self.period
        return self.value


def continuous_seed(
    bars: Sequence[Mapping[str, Any]], period: int, tf_min: int, symbols: Mapping[str, str] | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Wilder ATR(``period``) on ``tf_min``-minute bars built from earlier sessions' 1-minute bars (oldest first, each
    with ``t``, ``h``, ``l``, ``c`` and ``session``), run as one continuous series the way charting platforms do:
    the first bar of a session takes its true range from the previous session's close (the overnight gap), the old
    contract's close across a futures roll (owner 2026-12-21 03:52). Research only: with ``symbols`` (session →
    contract) a roll is not bridged; the live view passes none. Buckets start at each
    session's first minute. Returns {"value", "close", "symbol", "session"} (value None when too few bars)."""
    w = WilderAtr(period)
    last_sess: str | None = None
    cur: list[float] | None = None  # [h, l, c]
    cur_key: tuple[str, int] | None = None
    t0: dt.datetime | None = None

    def flush() -> None:
        if cur is not None:
            w.update(cur[0], cur[1], cur[2])

    for b in bars:
        if b.get("h") is None or b.get("l") is None or b.get("c") is None:
            continue
        sess = str(b.get("session") or str(b["t"])[:10])
        t = dt.datetime.fromisoformat(str(b["t"]))
        if sess != last_sess:
            flush()
            cur, cur_key = None, None
            if last_sess is not None and symbols and symbols.get(sess) != symbols.get(last_sess):
                w._prev_close = None  # a roll: the old contract's close is not this contract's
            last_sess, t0 = sess, t
        assert t0 is not None
        key = (sess, int((t - t0).total_seconds() // 60) // tf_min)
        h, lo, c = float(b["h"]), float(b["l"]), float(b["c"])
        if key != cur_key:
            flush()
            cur, cur_key = [h, lo, c], key
        else:
            assert cur is not None
            cur[0], cur[1], cur[2] = max(cur[0], h), min(cur[1], lo), c
    flush()
    return {"value": w.value, "close": w._prev_close, "session": last_sess,
            "symbol": (symbols or {}).get(last_sess or "")}  # fmt: skip
