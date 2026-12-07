"""Step 3: the Execution agent reads the five briefs and decides entry, exit and size."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from typing import Any

from agents.llm import LlmGate
from agents.prompts import EXEC_SYSTEM
from agents.settings import Settings

__all__ = ["ACTIONS", "ExecutionAgent", "validate_decision"]

ACTIONS = ("ENTER", "HOLD", "EXIT", "ADJUST_STOP", "STAND_ASIDE")
CONVICTION_SHIFT = 0.15


def _num(x: Any) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def validate_decision(reply: Mapping[str, Any], has_position: bool) -> dict[str, Any]:
    """Shape check only (limits are the risk code's job). Anything malformed becomes STAND_ASIDE / HOLD."""
    fallback = "HOLD" if has_position else "STAND_ASIDE"
    act = str(reply.get("action", "")).upper()
    d: dict[str, Any] = {
        "action": act if act in ACTIONS else fallback,
        "strategy": str(reply.get("strategy") or "") or None,
        "side": str(reply.get("side") or "").upper() or None,
        "strike": _num(reply.get("strike")),
        "lots": None,
        "stop_premium": _num(reply.get("stop_premium")),
        "target_premium": _num(reply.get("target_premium")),
        "underlying_invalidation": _num(reply.get("underlying_invalidation")),
        "confidence": min(1.0, max(0.0, _num(reply.get("confidence")) or 0.0)),
        "thesis": " ".join(str(reply.get("thesis") or "").split())[:240],
        "desks_agreeing": [str(x) for x in list(reply.get("desks_agreeing") or [])[:5]],
        "exit_reason": " ".join(str(reply.get("exit_reason") or "").split())[:120] or None,
        "malformed": act not in ACTIONS,
    }
    lots = _num(reply.get("lots"))
    d["lots"] = int(lots) if lots is not None and lots >= 1 else None
    if d["action"] == "ENTER" and (
        d["side"] not in {"CE", "PE"} or None in (d["strategy"], d["strike"], d["stop_premium"], d["target_premium"])
    ):
        d.update(action="STAND_ASIDE", malformed=True)
    if d["action"] in {"EXIT", "ADJUST_STOP", "HOLD"} and not has_position:
        d["action"] = "STAND_ASIDE"
    if d["action"] == "ENTER" and has_position:
        d["action"] = "HOLD"
    if d["action"] == "ADJUST_STOP" and d["stop_premium"] is None:
        d["action"] = "HOLD"
    return d



def _age_sec(ts: Any, now: dt.datetime) -> float | None:
    """How old a desk brief is when Execution reads it (each desk re-briefs on its own cycle)."""
    try:
        return round((now - dt.datetime.fromisoformat(str(ts))).total_seconds())
    except (TypeError, ValueError):
        return None

class ExecutionAgent:
    def __init__(self, gate: LlmGate, s: Settings):
        self.gate, self.s = gate, s
        self.last_at: dt.datetime | None = None
        self.last_sig: dict[str, tuple[str, float]] = {}
        self.last_cands: tuple[Any, ...] = ()
        self.calls_day = 0
        self.day: dt.date | None = None
        self.decision: dict[str, Any] | None = None

    def due(
        self, now: dt.datetime, briefs: Mapping[str, Mapping[str, Any]], cands: tuple[Any, ...], has_position: bool
    ) -> str | None:
        if self.day != now.date():
            self.day, self.calls_day = now.date(), 0
        if self.calls_day >= self.s.exec_max_calls_day:
            return None
        if self.last_at is not None and (now - self.last_at).total_seconds() < self.s.exec_min_gap_sec:
            return None
        if self.last_at is None:
            return "first"
        if cands != self.last_cands and cands:
            return "new_candidate"
        for k, b in briefs.items():
            old = self.last_sig.get(k)
            if (
                old is None
                or old[0] != b.get("bias")
                or abs(old[1] - float(b.get("conviction") or 0)) >= CONVICTION_SHIFT
            ):
                return f"brief_change:{k}"
        age = (now - self.last_at).total_seconds()
        if age >= (self.s.exec_hold_review_sec if has_position else self.s.exec_flat_review_sec):
            return "review"
        return None

    def run(self, now: dt.datetime, why: str, ctx: Mapping[str, Any], briefs: Mapping[str, Mapping[str, Any]],
            cands: tuple[Any, ...]) -> dict[str, Any]:  # fmt: skip
        has_pos = ctx.get("position") is not None
        # the desks' judgement only — their raw facts already shaped the briefs, and the plans carry the prices
        slim = {k: {**{f: v for f, v in b.items() if f not in {"facts", "desk", "valid"}},
                    "age_sec": _age_sec(b.get("ts"), now)} for k, b in briefs.items()}  # fmt: skip
        user = json.dumps({"now": now.isoformat(timespec="seconds"), "trigger": why, **ctx, "briefs": slim},
                          separators=(",", ":"), default=str)  # fmt: skip
        res = self.gate.call("execution", self.s.exec_model, EXEC_SYSTEM, user,
                             reasoning=self.s.exec_reasoning, max_tokens=self.s.exec_max_tokens, now=now)  # fmt: skip
        self.last_at, self.last_cands = now, cands
        self.calls_day += 1
        self.last_sig = {k: (str(b.get("bias")), float(b.get("conviction") or 0)) for k, b in briefs.items()}
        if res is None:
            d = validate_decision({"action": "HOLD" if has_pos else "STAND_ASIDE"}, has_pos)
            d["thesis"] = f"agent unavailable: {self.gate.last_error}"
        else:
            d = validate_decision(res.obj, has_pos)
        d.update(ts=now.isoformat(timespec="seconds"), trigger=why)
        self.decision = d
        return d
