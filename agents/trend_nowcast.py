"""Live trend NOWCAST (owner 2026-12-15 23:17: "Deploy the anti flicker version of the trend model now").

The model fitted by tools/trend_nowcast_lab.py (multinomial logistic regression on past-only 1-minute features, fitted
on 2019–2022; anti-flicker labels: a switch needs the new side to hold ``confirm`` minutes, a minimum hold since the
last switch, and — when chosen — price on that side of SMA10 and SMA20). Loaded from state/learned/trend_nowcast.json.

Computed every MRTIE cycle on the session's closed 1-minute bars, published as
``market_state.trend_nowcast`` (dashboard, decision log). It drives the entry gate (Settings.trend_gate NOWCAST,
owner 2026-12-15 23:43) only while the fitted model passed the history test; otherwise it is recorded only.
Recomputed only when a new 1-minute bar has closed (the whole day's path is re-derived, so the label is identical to
the history test's).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from tools.trend_nowcast_lab import MA_COLS, features, label_path_af, predict

__all__ = ["TrendNowcast", "load_nowcast"]

NAMES = {1: "UP", 0: "BALANCE", -1: "DOWN"}


def load_nowcast(state: Path | str) -> dict[str, Any] | None:
    p = Path(state) / "learned" / "trend_nowcast.json"
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return d if d.get("model") and d.get("anti_flicker") else None


class TrendNowcast:
    def __init__(self, params: Mapping[str, Any] | None) -> None:
        self.params = dict(params) if params else None
        self._n = -1
        self._out: dict[str, Any] = {"status": "NO_MODEL"} if not params else {"status": "WAITING"}

    def update(self, ctx: Mapping[str, Any] | None, bars: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        if self.params is None:
            return self._out
        if not ctx or not ctx.get("atr_d"):
            return {"status": "NO_DATA", "why": "no day context"}
        if len(bars) < 5:
            return {"status": "WAITING", "why": "fewer than 5 closed 1-minute bars"}
        if len(bars) == self._n:
            return self._out
        self._n = len(bars)
        x = features(bars, ctx)
        cols = list(self.params.get("cols") or range(x.shape[1]))
        p = predict(self.params["model"], x[:, cols])
        path = label_path_af(p, x[:, MA_COLS], self.params["anti_flicker"])
        cur = path[-1]
        since = len(path) - 1
        while since > 0 and path[since - 1] == cur:
            since -= 1
        t_since = bars[since].get("t")
        changes = [
            {"t": str(bars[i].get("t"))[11:16], "to": NAMES[path[i]]}
            for i in range(1, len(path))
            if path[i] != path[i - 1]
        ]
        self._out = {
            "status": "OK",
            "mode": "RECORD",
            "direction": NAMES[cur],
            "since": str(t_since)[11:16],
            "p_up": round(float(p[-1, 0]), 3),
            "p_balance": round(float(p[-1, 1]), 3),
            "p_down": round(float(p[-1, 2]), 3),
            "changes_today": len(changes),
            "changes": changes[-12:],
            "passed_history_test": bool(self.params.get("passes")),
            "fitted": self.params.get("fitted"),
            "ma_aligned": _aligned(float(x[-1, MA_COLS[0]]), float(x[-1, MA_COLS[1]]), cur),
        }
        return self._out


def _aligned(ma10: float, ma20: float, side: int) -> bool:
    """Price on the label's side of both SMA10 and SMA20 (for BALANCE: the two averages disagree)."""
    if side > 0:
        return ma10 > 0 and ma20 > 0
    if side < 0:
        return ma10 < 0 and ma20 < 0
    return (ma10 > 0) != (ma20 > 0)
