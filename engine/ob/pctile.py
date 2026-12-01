"""Percentile sources: TODAY, PRIOR_SESSION or NONE (Orderbook §6.10).

Self-calibrating thresholds rank against this session's distribution. Below ``PCTILE_MIN_SAMPLES``
observations the most recent eligible archived session is used (loaded at START); with none, the
answer is **null** — never a guessed threshold. On day one the fund therefore does not trade until
the session itself has enough observations, which is correct.
"""

from __future__ import annotations

import bisect
import enum
from collections.abc import Sequence
from dataclasses import dataclass, field

from engine.core import percentile_rank

__all__ = ["Dist", "PctileSource"]


class PctileSource(enum.StrEnum):
    TODAY = "TODAY"
    PRIOR_SESSION = "PRIOR_SESSION"
    NONE = "NONE"


@dataclass
class Dist:
    """One named distribution, e.g. per-cell footprint volume."""

    name: str
    min_n: int
    today: list[float] = field(default_factory=list)
    prior: Sequence[float] | None = None  # the eligible prior session's sample, loaded at START

    def add(self, x: float) -> None:
        self.today.append(float(x))

    def source(self) -> PctileSource:
        if len(self.today) >= self.min_n:
            return PctileSource.TODAY
        if self.prior is not None and len(self.prior) >= self.min_n:
            return PctileSource.PRIOR_SESSION
        return PctileSource.NONE

    def sample(self) -> Sequence[float] | None:
        s = self.source()
        return self.today if s is PctileSource.TODAY else self.prior if s is PctileSource.PRIOR_SESSION else None

    def rank(self, x: float | None) -> float | None:
        """0–100 rank of ``x``; null under ``NONE``."""
        sample = self.sample()
        if x is None or sample is None:
            return None
        return percentile_rank(x, sample, self.min_n)

    def value_at(self, pct: float) -> float | None:
        """The smallest sample value whose rank reaches ``pct`` — the threshold itself, for display."""
        sample = self.sample()
        if sample is None:
            return None
        vals = sorted(sample)
        n = len(vals)
        for v in vals:
            if 100.0 * bisect.bisect_left(vals, v) / n >= pct:
                return v
        return None

    def reset(self) -> None:
        self.today = []
