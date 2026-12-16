"""The time-of-day noise area as a market-direction source (owner 2026-12-16 11:08: change the rules that lead to late
entries; research: Zarattini, Aziz & Barbon 2024, "Beat the Market: An Effective Intraday Momentum Strategy").

σ_j for each clock minute j = the mean over the previous 14 sessions of |close_j / that session's open − 1|
(agents/daytype.noise_profile, in the daily context). Today:
    UB_j = max(open, previous close) · (1 + b·σ_j)      LB_j = min(open, previous close) · (1 − b·σ_j)
* direction UP when the last closed 1-minute bar closed above UB, DOWN below LB, BALANCE inside — evaluated on the
  check minutes (every ``m`` minutes from 09:15) and held in between, exactly as tools/entry_rules_lab.py tests it;
* LATE (the extension guard) when price is more than ``ext``·ATR_d beyond the session VWAP in that direction — the
  2026-12-16 09:57 entry problem: a with-trend entry after most of the move;
* it never trades; agents/decision.py uses it as the overall direction only in trend-gate mode RULES and only while
  the lab's chosen rule set passed its history test (state/learned/entry_rules.json), else the RECORD rules apply.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = ["DEFAULT_RULE", "LEARNED", "NoiseArea", "load_entry_rules"]

LEARNED = "entry_rules.json"
DEFAULT_RULE = {"m": 30, "b": 1.0, "ext": 9.0}  # the paper's base rule; the lab chooses m, b, ext on 2019–22
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def load_entry_rules(sd: Path | None) -> dict[str, Any]:
    """The lab's chosen rule set and verdict, else the defaults with passes False (the gate then stays RECORD)."""
    out: dict[str, Any] = {"entry": "NOISE", "rule": dict(DEFAULT_RULE), "passes": False, "source": "defaults"}
    if sd is None:
        return out
    try:
        doc = json.loads((Path(sd) / "learned" / LEARNED).read_text())
    except (OSError, ValueError):
        return out
    rule = {k: float(v) for k, v in (doc.get("rule") or {}).items() if k in ("m", "b", "ext")}
    return {"entry": str(doc.get("entry") or "NOISE"), "rule": {**DEFAULT_RULE, **rule},
            "passes": bool(doc.get("passes")), "source": f"lab {doc.get('fitted')}"}  # fmt: skip


def _hm(t: Any) -> str | None:
    if isinstance(t, str):
        try:
            t = dt.datetime.fromisoformat(t)
        except ValueError:
            return None
    if not isinstance(t, dt.datetime):
        return None
    return (t.astimezone(IST) if t.tzinfo is not None else t).strftime("%H:%M")


def _f(x: Any) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


class NoiseArea:
    def __init__(self, cfg: Mapping[str, Any] | None = None) -> None:
        cfg = cfg or {}
        self.rule: dict[str, float] = {**DEFAULT_RULE, **dict(cfg.get("rule") or {})}
        self.entry = str(cfg.get("entry") or "NOISE")
        self.passes = bool(cfg.get("passes"))
        self.source = cfg.get("source")
        self.day: dt.date | None = None
        self.state = "BALANCE"
        self.since: str | None = None
        self.changes: list[dict[str, str]] = []

    def update(self, now: dt.datetime, bars: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any] | None,
               early: Mapping[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
        """bars: today's 1-minute bars (forming excluded here); early: MRTIE's early layer (entry EARLY)."""
        if self.day != now.date():
            self.day, self.state, self.since, self.changes = now.date(), "BALANCE", None, []
        base = {"entry": self.entry, "rule": self.rule, "passed_history_test": self.passes, "source": self.source}
        c = dict(ctx or {})
        prof = c.get("noise_sigma") or {}
        atr, pc = _f(c.get("atr_d")), _f(c.get("prev_close"))
        closed = [b for b in bars if not b.get("forming") and _f(b.get("c")) is not None]
        if not closed:
            return {**base, "status": "WAITING", "why": "no closed bar yet"}
        if not prof or not atr or pc is None:
            return {**base, "status": "UNAVAILABLE", "why": "no noise profile / ATR / previous close in the context"}
        o0 = _f(closed[0].get("o"))
        hm = _hm(closed[0].get("t"))
        if hm != "09:15" or not o0:
            return {**base, "status": "UNAVAILABLE", "why": f"session's first bar is {hm}, not 09:15"}
        last = closed[-1]
        key = _hm(last.get("t")) or ""
        sg = _f(prof.get(key))
        if sg is None:
            return {**base, "status": "UNAVAILABLE", "why": f"no noise σ for {key}"}
        b, m, ext = self.rule["b"], int(self.rule["m"]), self.rule["ext"]
        ub, lb = max(o0, pc) * (1 + b * sg), min(o0, pc) * (1 - b * sg)
        price = float(last["c"])
        # session VWAP from the 1-minute bars (typical price × volume)
        num = den = 0.0
        for x in closed:
            v = _f(x.get("v")) or 0.0
            tp = ((_f(x.get("h")) or price) + (_f(x.get("l")) or price) + float(x["c"])) / 3
            num, den = num + tp * v, den + v
        vwap = num / den if den > 0 else None
        idx = len(closed) - 1  # minutes since 09:15 (bar 0 = 09:15)
        if self.entry == "EARLY":
            st = str((early or {}).get("state") or "")
            new = "UP" if st == "BULLISH_DEVELOPING" else "DOWN" if st == "BEARISH_DEVELOPING" else "BALANCE"
        elif idx % max(m, 1) == 0:
            new = "UP" if price > ub else "DOWN" if price < lb else "BALANCE"
        else:
            new = self.state
        if new != self.state:
            self.state, self.since = new, key
            self.changes = [*self.changes, {"t": key, "to": new}][-20:]
        u = 1 if self.state == "UP" else -1 if self.state == "DOWN" else 0
        extension = None if vwap is None else round((price - vwap) * (u or 1) / atr, 3)
        late = bool(u) and extension is not None and extension > ext
        return {**base, "status": "OK", "direction": self.state, "since": self.since, "late": late,
                "conviction": f"outside the noise area since {self.since}" if u else "inside the noise area",
                "upper": round(ub, 2), "lower": round(lb, 2), "sigma": sg, "vwap": None if vwap is None
                else round(vwap, 2), "price": price, "check_every_min": m,
                "move": {"extension_atr": extension, "legs": None, "age_min": None},
                "changes": self.changes[-6:]}  # fmt: skip
