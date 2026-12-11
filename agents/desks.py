"""Step 2: the five desk agents. Each is called only on a material change or every ``brief_every_sec``."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from typing import Any

from agents.briefs import neutral_brief, validate_brief
from agents.llm import LlmGate
from agents.prompts import desk_system
from agents.protocol import envelope
from agents.settings import Settings

__all__ = ["DeskAgent", "material_key"]


def _round_to(x: Any, step: float) -> float | None:
    try:
        return round(float(x) / step) * step
    except (TypeError, ValueError):
        return None


def material_key(desk: str, facts: Mapping[str, Any]) -> tuple[Any, ...]:
    """What, if it changes, is worth a new brief before the timer (a price move is checked separately)."""
    if desk == "orderbook":
        return (
            tuple((a.get("side"), a.get("price")) for a in facts.get("absorption_recent") or []),
            tuple(sorted(str(x.get("concept")) for x in facts.get("confirmed") or [])),
            tuple((z.get("side"), z.get("low"), z.get("state")) for z in facts.get("trap_zones") or []),
            facts.get("data_state"),
        )
    if desk == "indicators":
        v = facts.get("vwap") or {}
        auc = facts.get("auction")
        return (v.get("band_state"), auc.get("state") if isinstance(auc, Mapping) else None,
                len(facts.get("bars_5m") or []))  # fmt: skip
    if desk == "options":
        return (facts.get("snapshot_ts"), facts.get("atm_strike"), _round_to(facts.get("pcr_oi"), 0.05))
    if desk == "strategies":
        return tuple((c.get("ts"), c.get("strategy")) for c in facts.get("candidates_10m") or [])
    if desk == "memory":
        return (facts.get("trades_today"), facts.get("open_position_side"), len(facts.get("recent_decisions") or []))
    return ()


class DeskAgent:
    def __init__(self, desk: str, gate: LlmGate, s: Settings, cards: str = ""):
        self.desk, self.gate, self.s = desk, gate, s
        self.system = desk_system(desk, cards)
        self.brief: dict[str, Any] | None = None
        self.last_at: dt.datetime | None = None
        self.last_price: float | None = None
        self.last_key: tuple[Any, ...] | None = None
        self.last_reply: Mapping[str, Any] | None = None

    def due(self, now: dt.datetime, facts: Mapping[str, Any], price: float | None) -> str | None:
        if self.last_at is None:
            return "first"
        age = (now - self.last_at).total_seconds()
        if age < self.s.brief_min_gap_sec:
            return None
        if age >= self.s.brief_every_sec:
            return "timer"
        if (
            price is not None
            and self.last_price is not None
            and abs(price - self.last_price) >= self.s.material_move_pts
        ):
            return "price_move"
        if material_key(self.desk, facts) != self.last_key:
            return "material_change"
        return None

    def data_failed(self, now: dt.datetime, reason: str) -> dict[str, Any]:
        """The desk's own input check failed (owner 2026-12-04): no model call on stale data. The brief says
        DATA UPDATE FAILED and is invalid; the desk briefs again as soon as its data is back."""
        msg = f"DATA UPDATE FAILED: {reason}"
        if self.brief is not None and self.brief.get("data_failed") == msg:
            return self.brief
        brief = neutral_brief(self.desk, now.isoformat(timespec="seconds"), {}, msg)
        brief.update(warnings=[msg], valid=False, data_failed=msg, trigger="data_check")
        brief["report"] = envelope(self.desk, brief, None, {"id": None}, self.s.report_ttl_sec)
        self.brief, self.last_at, self.last_key = brief, None, None
        return brief

    def run(
        self, now: dt.datetime, facts: Mapping[str, Any], price: float | None, why: str,
        snapshot: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        """One report on ``snapshot`` (agents/protocol.py): the brief plus its common envelope (``report``)."""
        brief = self._run(now, facts, price, why)
        snap = snapshot or {"id": None}
        brief["report"] = envelope(self.desk, brief, self.last_reply, snap, self.s.report_ttl_sec)
        brief["market_snapshot_id"] = snap.get("id")
        self.brief = brief
        return brief

    def _run(self, now: dt.datetime, facts: Mapping[str, Any], price: float | None, why: str) -> dict[str, Any]:
        self.last_reply = None
        ts = now.isoformat(timespec="seconds")
        prev = None
        if self.brief and self.brief.get("valid"):
            prev = {k: self.brief[k] for k in ("ts", "bias", "conviction", "key_levels", "note")}
        user = json.dumps({"now": ts, "trigger": why, "your_previous_brief": prev, "facts": facts},
                          separators=(",", ":"), default=str)  # fmt: skip
        res = self.gate.call(f"desk:{self.desk}", self.s.desk_model, self.system, user,
                             reasoning=self.s.desk_reasoning, max_tokens=self.s.desk_max_tokens, now=now)  # fmt: skip
        self.last_at, self.last_price, self.last_key = now, price, material_key(self.desk, facts)
        if res is None:
            old = self.brief
            age = None if old is None else (now - dt.datetime.fromisoformat(str(old["ts"]))).total_seconds() / 60
            if old is not None and old.get("valid") and age is not None and age <= self.s.keep_brief_min:
                # keep the last good judgement (marked) rather than flipping the desk to NEUTRAL on one failure
                note = f"refresh failed ({self.gate.last_error}); brief from {str(old['ts'])[11:16]} kept"
                brief = {**old, "warnings": [*list(old.get("warnings") or [])[:4], note], "stale": True}
                brief["trigger"] = why
                self.brief = brief
                return brief
            brief = neutral_brief(self.desk, ts, facts, f"agent unavailable: {self.gate.last_error}")
        else:
            self.last_reply = res.obj
            brief = validate_brief(self.desk, ts, res.obj, facts, price)
        brief["trigger"] = why
        self.brief = brief
        return brief
