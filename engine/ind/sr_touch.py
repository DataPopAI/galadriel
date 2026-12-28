"""Which side of its S/R a watchlist stock last met (owner 2026-12-28): a green **S** in the watchlist once the price
touches, crosses or comes near one of the stock's support levels, a bold **R** for a resistance level. The letter
holds — through any number of further touches of the same side — and changes only when the price meets a level on the
opposite side.

A level is met when the live price is
  * inside its zone widened by ``NEAR_ATR`` daily ATRs (``low`` − tol ≤ price ≤ ``high`` + tol) — touching or near; or
  * on the other side of the level's price than at the previous sample — crossed (a gap through it counts).
The levels are the S/R engine's current top 3 a side (engine/ind/swing_levels.py, refreshed every minute); a level's
role (SUPPORT / RESISTANCE) is the one it had when it was met. When levels on both sides are met at once (a narrow
range), the nearer one decides. Analysis only: nothing here trades.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

NEAR_ATR = 0.15  # "around": within 0.15 of a daily ATR of the level's zone
NEAR_FRAC_MIN = 0.001  # … and at least 0.1 % of the price (no ATR yet)


class SRTouch:
    """The last side met per stock, kept in ``path`` (state/swing/sr_flags.json) so it survives restarts."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.flags: dict[str, dict[str, Any]] = {}
        self._prev: dict[str, float] = {}
        self._lock = threading.Lock()
        if path is not None:
            try:
                obj = json.loads(path.read_text())
                self.flags = {str(k): v for k, v in (obj.get("stocks") or {}).items() if isinstance(v, dict)}
            except (OSError, ValueError):
                self.flags = {}

    def update(
        self, name: str, price: float, levels: Sequence[Mapping[str, Any]], atr: float | None, now: float | None = None,
    ) -> dict[str, Any] | None:  # fmt: skip
        """Feed one live price; returns the stock's flag (changed or not), or None while it has none."""
        now = time.time() if now is None else now
        if price <= 0:
            return self.flags.get(name)
        prev = self._prev.get(name)
        self._prev[name] = price
        tol = max(NEAR_ATR * atr if atr else 0.0, NEAR_FRAC_MIN * price)
        met: list[tuple[float, str, Mapping[str, Any], str]] = []
        for lv in levels:
            role = str(lv.get("role") or "").upper()
            if role not in ("SUPPORT", "RESISTANCE"):
                continue
            p = float(lv["price"])
            lo = float(lv.get("low") or p)
            hi = float(lv.get("high") or p)
            how = ""
            if lo - tol <= price <= hi + tol:
                how = "touch" if lo <= price <= hi else "near"
            elif prev is not None and (prev - p) * (price - p) < 0:
                how = "cross"
            if how:
                met.append((abs(price - p), role, lv, how))
        if not met:
            return self.flags.get(name)
        _d, role, lv, how = min(met, key=lambda m: m[0])
        letter = "S" if role == "SUPPORT" else "R"
        with self._lock:
            cur = self.flags.get(name)
            changed = cur is None or cur.get("flag") != letter
            self.flags[name] = {
                "flag": letter, "level": round(float(lv["price"]), 2), "label": lv.get("label"), "how": how,
                "price": round(price, 2), "ts": now,
                "since": now if changed else (cur or {}).get("since", now),
                "touches": 1 if changed else int((cur or {}).get("touches", 0)) + (1 if self._fresh(cur, now) else 0),
            }  # fmt: skip
            if changed:
                self.save()
        return self.flags[name]

    @staticmethod
    def _fresh(cur: Mapping[str, Any] | None, now: float) -> bool:
        """A further touch is counted once the previous sample at the level is more than a minute old."""
        return cur is None or now - float(cur.get("ts") or 0) > 60

    def save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"ts": time.time(), "stocks": self.flags}, separators=(",", ":")))
            os.replace(tmp, self.path)
        except OSError:  # the watchlist shows the flags held in memory
            pass


def read_flags(path: Path) -> dict[str, dict[str, Any]]:
    """The saved flags (for the watchlist endpoint)."""
    try:
        obj = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    st = obj.get("stocks") if isinstance(obj, dict) else None
    return {str(k): v for k, v in (st or {}).items() if isinstance(v, dict)}
