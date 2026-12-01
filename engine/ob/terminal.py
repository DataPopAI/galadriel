"""Templated terminal lines (UI_SPEC §1.4, FUNCTION_CATALOG ``terminal_emit``).

Only the catalogued events print, each filled from logged values — never an LLM. State changes
only; identical messages inside ``TERM_DEDUP_SEC`` collapse into one line with a counter; SYSTEM
info, LEVELS and FLOW are capped at ``TERM_INFO_MAX_PER_MIN``. **TRADE, ORDER and ERROR lines are
never suppressed.** Every line printed is also a ``terminal_log`` row.
"""

from __future__ import annotations

import collections
from dataclasses import dataclass, field

__all__ = ["CATEGORIES", "Line", "Terminal"]

CATEGORIES = ("SYSTEM", "LEVELS", "OPPORTUNITY", "DECISION", "ORDER", "TRADE", "FLOW", "ERROR")
NEVER_SUPPRESSED = frozenset({"TRADE", "ORDER", "ERROR"})
CAPPED = frozenset({"SYSTEM", "LEVELS", "FLOW"})


@dataclass
class Line:
    ts_ns: int
    category: str
    severity: str  # info | level | entry | warn | error
    message: str
    count: int = 1
    source_ids: tuple[str, ...] = ()


@dataclass
class Terminal:
    dedup_ns: int
    info_max_per_min: int
    lines: list[Line] = field(default_factory=list)
    _last: dict[str, Line] = field(default_factory=dict)
    _info_times: collections.deque[int] = field(default_factory=collections.deque)
    suppressed: int = 0

    def emit(
        self, ts_ns: int, category: str, severity: str, message: str, source_ids: tuple[str, ...] = ()
    ) -> Line | None:
        """Returns the line printed (or the earlier line whose counter grew), None when rate-capped."""
        if category not in CATEGORIES:
            raise ValueError(f"terminal category {category!r} is not in the UI_SPEC §1.4 catalogue")
        prev = self._last.get(message)
        if prev is not None and ts_ns - prev.ts_ns <= self.dedup_ns:
            prev.count += 1
            return prev
        if category in CAPPED and category not in NEVER_SUPPRESSED:
            while self._info_times and self._info_times[0] < ts_ns - 60_000_000_000:
                self._info_times.popleft()
            if len(self._info_times) >= self.info_max_per_min:
                self.suppressed += 1
                return None
            self._info_times.append(ts_ns)
        line = Line(ts_ns, category, severity, message, 1, source_ids)
        self.lines.append(line)
        self._last[message] = line
        return line
