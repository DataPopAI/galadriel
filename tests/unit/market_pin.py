"""Test helper: a usable overall market direction (owner 2026-12-14 16:21 entry gate) for tests that exercise the
mechanics AFTER the gate — the decision stages, risk approval, fills, management. The gate itself is tested in
tests/unit/test_entry_gate.py; here MRTIE and the specialists' bias are pinned to one confirmed direction."""

from __future__ import annotations

import datetime as dt
from typing import Any

from agents.decision import MarketBias


def market(direction: str = "BULLISH", now: dt.datetime | None = None, strength: str = "MODERATE",
           confirmed: bool = True) -> dict[str, Any]:  # fmt: skip
    ts = (now or dt.datetime.now(dt.UTC)).isoformat(timespec="seconds")
    lc = {"current_lifecycle_phase": f"{direction}_ESTABLISHED" if direction in ("BULLISH", "BEARISH") else "SIDEWAYS",
          "confirmed_direction": direction if direction in ("BULLISH", "BEARISH") else None,
          "trend_maturity": "ESTABLISHED", "timeframes": {"15m": "WITH"}}  # fmt: skip
    return {"ts": ts, "day": {"direction": direction, "strength": strength, "health": "CONTINUING",
                              "confirmed": confirmed, "score": 0.5 if direction == "BULLISH" else -0.5,
                              "conflicts": []}, "lifecycle": lc}  # fmt: skip


class PinnedBias(MarketBias):
    """A market bias that keeps its state (the specialists' reports do not move it)."""

    def update(self, score: float | None, ts: str = "") -> str:
        return self.state


def bias(direction: str = "BULLISH") -> MarketBias:
    return MarketBias(direction)


def pin_market(orch: Any, direction: str = "BULLISH") -> None:
    """Pin the orchestrator's MRTIE report and the specialists' bias to one confirmed direction."""
    orch.bias = PinnedBias(direction)
    real = orch.mrtie.update

    def update(now: dt.datetime, *a: Any, **k: Any) -> dict[str, Any]:
        rep = dict(real(now, *a, **k))
        rep.update(market(direction, now))
        return rep

    orch.mrtie.update = update
