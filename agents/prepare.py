"""Entry preparation on MRTIE's early / developing flags (owner 2026-12-16 09:54: "on an early or developing flag,
strategies in that direction prepare in advance: levels, strike and risk sizing worked out ahead of time. The trade
then goes out on the next cycle once the existing confirmed rules pass").

Nothing here authorises, sizes or sends a trade. On a POTENTIAL_* or *_DEVELOPING flag (agents/mrtie_early.py) the
orchestrator:

1. PREPARES every code plan on the flag's side (CE for bullish, PE for bearish), blocked or not: its levels
   (at_level / level_price / invalidation), strike / symbol / expiry, entry / stop / target premium and reward-risk,
   the live quote, and a DRY-RUN of the Risk desk's own sizing check (``RiskGuard.check_entry`` on the current book,
   read-only, at the regime × allocation × day-context multiplier; the trade-quality verdict may still halve it).
2. WARMS what the decision would otherwise wait for: desk reports that would be past their validity within
   ``REFRESH_MARGIN_SEC`` are re-run in the background (not waited for), and the Strategies agent is asked once for
   the new flag (at most every ``ASK_MIN_GAP_SEC``, inside the daily call cap) with the flag in its payload.
3. ARMS a re-review: a plan the entry gate refused while the direction was unconfirmed is "seen" and normally
   re-reviewed only every FLAT_REVIEW_SEC (300 s). When MRTIE's confirmed direction (layer C: the existing gate —
   confirmed, ≥ MODERATE, fresh ≤ 30 s) turns to a prepared side, those plans are made due on that very cycle
   (still ≥ entry_cycle_min_gap_sec after the last). Every gate, the decision, risk approval and execution run
   unchanged; a prepared value is never used in place of the live re-check.

At approval the decision's plan is matched to its preparation (``match``) so the trace shows the lead time and
whether the strike / premiums changed.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from typing import Any

__all__ = ["ASK_MIN_GAP_SEC", "PREP_STATES", "PREP_TTL_SEC", "REFRESH_MARGIN_SEC", "EntryPreparer"]

PREP_STATES = ("POTENTIAL_BULLISH_TRANSITION", "POTENTIAL_BEARISH_TRANSITION", "BULLISH_DEVELOPING",
               "BEARISH_DEVELOPING")  # fmt: skip
ASK_MIN_GAP_SEC = 30.0  # the Strategies agent is asked for a new flag at most this often (daily call cap applies)
REFRESH_MARGIN_SEC = 30.0  # desk reports expiring within this margin are refreshed in the background
PREP_TTL_SEC = 600.0  # a preparation older than this is not matched at approval (it is re-done every cycle anyway)
PLAN_FIELDS = (
    "strategy", "side", "strike", "symbol", "expiry", "entry_premium", "stop_premium", "target_premium",
    "reward_risk", "at_level", "level_price", "invalidation", "archetype", "blocked", "signal_ts",
)  # fmt: skip


def _side_of(direction: str) -> str | None:
    return "CE" if direction == "BULLISH" else "PE" if direction == "BEARISH" else None


class EntryPreparer:
    """One session. ``update`` every analysis cycle after MRTIE; ``confirmed_wake`` when the gate may fire."""

    def __init__(self) -> None:
        self.reset(None)

    def reset(self, day: dt.date | None) -> None:
        self.day = day
        self.flag_key: str | None = None
        self.flag_since: str | None = None
        self.state: dict[str, Any] = {"status": "IDLE", "authorises_trades": False}
        self.asked_flag: str | None = None
        self.last_ask: dt.datetime | None = None
        self.woken_for: str | None = None  # the flag whose confirmation already woke the plans (once per flag)
        self.prepared_at: dict[str, str] = {}  # strategy → first preparation ts for the current flag

    @staticmethod
    def flag(early: Mapping[str, Any] | None) -> tuple[str | None, str | None, str | None]:
        """(side CE / PE, flag key, early state) of a live early / developing flag, else Nones. The key is the
        event id of the flag's first event in its direction, so a potential → developing step is the same flag."""
        e = early or {}
        st = str(e.get("state") or "")
        direction = str(e.get("direction") or "")
        side = _side_of(direction)
        if st not in PREP_STATES or side is None:
            return None, None, None
        evs = [x for x in e.get("events") or [] if x.get("state") in PREP_STATES]
        key = None
        for x in reversed(evs):
            if direction not in str(x.get("state")):
                break
            key = str(x.get("event_id"))
        return side, key or f"{direction}:{e.get('trigger_price')}", st

    def update(
        self,
        now: dt.datetime,
        early: Mapping[str, Any] | None,
        plans: Sequence[Mapping[str, Any]],
        quote: Callable[[Mapping[str, Any]], Mapping[str, Any] | None],
        size: Callable[[Mapping[str, Any], Mapping[str, Any] | None], Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Re-prepare the flag's side on this cycle. Returns the state (also kept in ``self.state``)."""
        if self.day != now.date():
            self.reset(now.date())
        side, key, st = self.flag(early)
        ts = now.isoformat(timespec="seconds")
        if side is None:
            if self.state.get("status") not in ("IDLE", "ENDED"):
                self.state = {**self.state, "status": "ENDED", "ended": ts}
            self.flag_key = None
            return self.state
        if key != self.flag_key:
            self.flag_key, self.flag_since, self.prepared_at = key, ts, {}
        cands = []
        for p in plans:
            if p.get("side") != side:
                continue
            c: dict[str, Any] = {k: p.get(k) for k in PLAN_FIELDS}
            q = quote(p)
            c["quote"] = q
            c["sizing"] = size(p, q)
            sid = str(p.get("strategy"))
            self.prepared_at.setdefault(sid, ts)
            c["prepared_since"] = self.prepared_at[sid]
            cands.append(c)
        ready = [c["strategy"] for c in cands if not c.get("blocked") and (c["sizing"] or {}).get("ok")]
        self.state = {
            "status": "PREPARED" if cands else "NO_PLAN_ON_SIDE", "side": side, "flag_state": st,
            "flag_key": key, "flag_since": self.flag_since, "updated": ts, "candidates": cands, "ready": ready,
            "strategies_asked_for_flag": self.asked_flag == key, "authorises_trades": False,
        }  # fmt: skip
        return self.state

    def ask_due(self, now: dt.datetime) -> bool:
        """The Strategies agent should be asked now for this flag (once per flag, ≥ ASK_MIN_GAP_SEC apart)."""
        if self.state.get("status") != "PREPARED" or self.flag_key is None or self.asked_flag == self.flag_key:
            return False
        return self.last_ask is None or (now - self.last_ask).total_seconds() >= ASK_MIN_GAP_SEC

    def asked(self, now: dt.datetime) -> None:
        self.asked_flag, self.last_ask = self.flag_key, now
        self.state = {**self.state, "strategies_asked_for_flag": True}

    def confirmed_wake(self, md: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        """The prepared plans to re-review NOW: MRTIE's gate direction (overall_direction: status OK) has turned to
        the prepared side. Once per flag; nothing when the gate is not OK or points the other way."""
        if self.state.get("status") != "PREPARED" or md.get("status") != "OK" or self.woken_for == self.flag_key:
            return []
        if _side_of(str(md.get("direction") or "")) != self.state.get("side"):
            return []
        self.woken_for = self.flag_key
        self.state = {**self.state, "woken_on_confirmation": True}
        return list(self.state.get("candidates") or [])

    def match(self, plan: Mapping[str, Any], now: dt.datetime) -> dict[str, Any] | None:
        """The preparation of the plan a decision is about to approve, for the trace (never used in its place)."""
        c = next((x for x in self.state.get("candidates") or [] if x.get("strategy") == plan.get("strategy")
                  and x.get("side") == plan.get("side")), None)  # fmt: skip
        if c is None or self.state.get("status") != "PREPARED":
            return None
        try:
            lead = (now - dt.datetime.fromisoformat(str(c.get("prepared_since")))).total_seconds()
        except ValueError:
            return None
        if lead > PREP_TTL_SEC:
            return None
        return {"flag_key": self.state.get("flag_key"), "flag_state": self.state.get("flag_state"),
                "prepared_sec_before": round(lead, 1), "strike_same": c.get("strike") == plan.get("strike"),
                "prepared_strike": c.get("strike"), "prepared_entry": c.get("entry_premium"),
                "prepared_lots": (c.get("sizing") or {}).get("lots")}  # fmt: skip
