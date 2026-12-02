"""Option-chain polling inside the recorder (Options §2.4, §3.1; recorded from day one, §2.6).

One ``options-chain-v3`` request per ``CHAIN_REFRESH_SEC`` (6 s on Standard) for the **trade expiry** —
the nearest with ``DTE ≥ MIN_DTE`` — and the other relevant expiry every ``CHAIN_SECONDARY_EVERY``-th
cycle: on an expiry day that is the expiring series (spot reference, levels, settlement), otherwise the
next weekly. Every request goes through the shared DATA budget at ``Priority.CHAIN``; a refused slot is
skipped, never queued, because a late chain is a stale chain. Every response is recorded verbatim (the
``chain`` stream) so the Options Desk replays exactly what it saw.
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine.plumbing.budget import AUTH_ERROR_CODES, RATE_LIMIT_CODES, ApiBudget, Category, Priority

__all__ = ["ChainPoller", "pick_expiries"]


def pick_expiries(
    expiries: Sequence[tuple[dt.date, str]], today: dt.date, min_dte: int
) -> tuple[str | None, str | None]:
    """(primary epoch, secondary epoch) from ``expiryData`` (date, epoch) pairs."""
    fut = sorted(e for e in expiries if e[0] >= today)
    if not fut:
        return None, None
    trade = next((e for e in fut if (e[0] - today).days >= min_dte), None)
    if trade is None:
        return fut[0][1], None
    other = fut[0] if fut[0] != trade else next((e for e in fut if e[0] > trade[0]), None)
    return trade[1], None if other is None else other[1]


@dataclass
class ChainPoller:
    fetch: Callable[[str | None], Mapping[str, Any]]  # epoch (None = nearest) -> raw response
    record: Callable[[int, Mapping[str, Any]], None]  # (local_ns, {"expiry_epoch", "resp"}) -> None
    budget: ApiBudget
    refresh_sec: float
    secondary_every: int
    min_dte: int
    on_rate_limit: Callable[[], str]
    cycle: int = 0
    primary: str | None = None
    secondary: str | None = None
    stats: dict[str, int] = field(default_factory=lambda: {"sent": 0, "skipped_budget": 0, "errors": 0})
    stopped: str | None = None

    def _call(self, epoch: str | None, now_mono: float) -> Mapping[str, Any] | None:
        if not self.budget.try_acquire(Category.DATA, Priority.CHAIN, now_mono):
            self.stats["skipped_budget"] += 1
            return None
        resp = self.fetch(epoch)
        self.stats["sent"] += 1
        self.record(time.time_ns(), {"expiry_epoch": epoch, "resp": resp})
        code = resp.get("code") if isinstance(resp, Mapping) else None
        if code in RATE_LIMIT_CODES:
            self.stats["errors"] += 1
            self.on_rate_limit()
        elif code in AUTH_ERROR_CODES:
            self.stopped = f"auth error {code}: sign in again"
        elif not isinstance(resp, Mapping) or resp.get("s") != "ok":
            self.stats["errors"] += 1
        return resp

    def step(self, today: dt.date, now_mono: float) -> None:
        """One cycle. The first call (and any call before expiries are known) asks for the nearest expiry
        and reads ``expiryData`` to choose the primary and secondary."""
        if self.stopped:
            return
        if self.primary is None:
            resp = self._call(None, now_mono)
            data = (resp or {}).get("data") or {}
            exps = []
            for e in data.get("expiryData") or []:
                try:
                    exps.append((dt.datetime.strptime(str(e["date"]), "%d-%m-%Y").date(), str(e["expiry"])))
                except (KeyError, ValueError):
                    continue
            self.primary, self.secondary = pick_expiries(exps, today, self.min_dte)
            return
        self.cycle += 1
        use_secondary = (
            self.secondary is not None and self.secondary_every > 0 and self.cycle % self.secondary_every == 0
        )
        self._call(self.secondary if use_secondary else self.primary, now_mono)
