"""Halt taxonomy, the resume protocol, probation and repeat-halt escalation (Risk §7.5–§7.7).

One ``HaltBook`` per ledger (§2.2A): a paper halt halts paper entries, a live halt live entries — and a
HARD halt on either is a hard halt on both, which the caller enforces with ``any_hard``. Sessions are
counted by an integer index (trading sessions, from the exchange calendar), never by wall-clock days.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

SOFT_COOLING = {"DAILY_LOSS": 0, "GIVEBACK": 0, "WEEKLY_LOSS": 3, "CONSECUTIVE_LOSS": 2, "ADVERSE_REGIME": 2,
                "SCALPING_CHURN": 2}  # fmt: skip
AUTO_NEXT_SESSION = {"DAILY_LOSS", "GIVEBACK"}  # §7.5: clear automatically at the next session open
HARD = {"MONTHLY_LOSS", "MAX_DRAWDOWN", "NEGATIVE_EXPECTANCY", "RECONCILIATION_FAILED", "CAPITAL_UNKNOWN",
        "KILL_SWITCH", "HARD_FLAT_BREACH", "STOP_DIVERGENCE"}  # fmt: skip

# §8.3 reason code returned to a clearance while the halt is active
CLEARANCE_CODE = {
    "DAILY_LOSS": "DAILY_LIMIT_REACHED", "GIVEBACK": "DAILY_LIMIT_REACHED", "WEEKLY_LOSS": "WEEKLY_LIMIT_REACHED",
    "CONSECUTIVE_LOSS": "CONSECUTIVE_LOSS_HALT", "SCALPING_CHURN": "CONSECUTIVE_LOSS_HALT",
    "ADVERSE_REGIME": "ADVERSE_REGIME_HALT", "MONTHLY_LOSS": "MONTHLY_LIMIT_REACHED", "MAX_DRAWDOWN": "DRAWDOWN_HALT",
    "NEGATIVE_EXPECTANCY": "NEGATIVE_EXPECTANCY", "RECONCILIATION_FAILED": "RECONCILIATION_FAILED",
    "STOP_DIVERGENCE": "RECONCILIATION_FAILED", "HARD_FLAT_BREACH": "RECONCILIATION_FAILED",
    "CAPITAL_UNKNOWN": "CAPITAL_UNKNOWN", "KILL_SWITCH": "KILL_SWITCH_ACTIVE",
}  # fmt: skip
# order in which an active halt names the refusal (most structural first)
PRIORITY = ("KILL_SWITCH", "RECONCILIATION_FAILED", "STOP_DIVERGENCE", "HARD_FLAT_BREACH", "CAPITAL_UNKNOWN",
            "MAX_DRAWDOWN", "MONTHLY_LOSS", "NEGATIVE_EXPECTANCY", "WEEKLY_LOSS", "CONSECUTIVE_LOSS",
            "SCALPING_CHURN", "ADVERSE_REGIME", "DAILY_LOSS", "GIVEBACK")  # fmt: skip


@dataclass
class Halt:
    kind: str
    hard: bool
    imposed_session: int
    imposed_at: str
    cooling: int
    detail: str = ""


@dataclass
class HaltBook:
    active: dict[str, Halt] = field(default_factory=dict)
    resumed_at: dict[str, int] = field(default_factory=dict)  # kind → session of last resume
    recurrences: dict[str, list[int]] = field(default_factory=dict)  # kind → sessions imposed since a resume
    probation_left: int = 0
    probation_mult: float = 1.0
    log: list[dict[str, Any]] = field(default_factory=list)

    # -- imposing --------------------------------------------------------------------------------
    def impose(self, kind: str, session: int, at: str, detail: str, cfg_risk: Any) -> Halt:
        """§7.5 / §7.7 step 5. A soft halt recurring within REHALT_WINDOW_SESSIONS of a resume doubles its
        cooling and drops RESUME_RISK_MULT to 0.25; a third occurrence escalates to HARD."""
        if kind in self.active:
            return self.active[kind]
        hard = kind in HARD
        cooling = SOFT_COOLING.get(kind, 0)
        if not hard and kind not in AUTO_NEXT_SESSION:
            last = self.resumed_at.get(kind)
            window = int(cfg_risk.REHALT_WINDOW_SESSIONS)
            if last is not None and session - last <= window:
                occ = [s for s in self.recurrences.get(kind, []) if session - s <= window] + [session]
                self.recurrences[kind] = occ
                if len(occ) >= 2:
                    hard = True
                    detail = f"ESCALATED_TO_HARD_HALT ({len(occ) + 1} occurrences in {window} sessions); {detail}"
                else:
                    cooling *= 2
                    detail = f"REHALT: cooling doubled to {cooling}; {detail}"
            else:
                self.recurrences[kind] = []
        h = Halt(kind, hard, session, at, cooling, detail)
        self.active[kind] = h
        self.log.append({"event": "IMPOSE", "kind": kind, "hard": hard, "session": session, "at": at, "detail": detail})
        return h

    # -- queries --------------------------------------------------------------------------------
    def any_hard(self) -> bool:
        return any(h.hard for h in self.active.values())

    def blocking(self) -> Halt | None:
        if not self.active:
            return None
        return sorted(self.active.values(), key=lambda h: (not h.hard, PRIORITY.index(h.kind) if h.kind in
                                                            PRIORITY else 99))[0]  # fmt: skip

    def clearance_code(self) -> str | None:
        h = self.blocking()
        if h is None:
            return None
        if h.hard and h.detail.startswith("ESCALATED_TO_HARD_HALT"):
            return CLEARANCE_CODE.get(h.kind, h.kind)
        return CLEARANCE_CODE.get(h.kind, h.kind)

    # -- clearing --------------------------------------------------------------------------------
    def on_session_open(self, session: int, at: str) -> list[str]:
        """DAILY_LOSS and GIVEBACK clear automatically at the next session's open (§7.5, §7.2.2)."""
        cleared = [k for k, h in self.active.items() if k in AUTO_NEXT_SESSION and session > h.imposed_session]
        for k in cleared:
            del self.active[k]
            self.log.append({"event": "AUTO_CLEAR", "kind": k, "session": session, "at": at})
        return cleared

    def capital_read_ok(self, session: int, at: str) -> bool:
        """CAPITAL_UNKNOWN is the one hard halt that clears itself: when the balance reads again (§7.5)."""
        if "CAPITAL_UNKNOWN" in self.active:
            del self.active["CAPITAL_UNKNOWN"]
            self.log.append({"event": "AUTO_CLEAR", "kind": "CAPITAL_UNKNOWN", "session": session, "at": at})
            return True
        return False

    def owner_clear(self, kind: str, session: int, at: str, note: str) -> bool:
        """§7.7: the owner may lift any halt, hard included. Logged with its timestamp."""
        if kind not in self.active:
            return False
        del self.active[kind]
        self.log.append({"event": "OWNER_CLEAR", "kind": kind, "session": session, "at": at, "note": note})
        return True

    def resume_request(  # noqa: PLR0917
        self,
        kind: str,
        assessment: Mapping[str, Any],
        session: int,
        now: dt.datetime,
        recon_clean: bool,
        drawdown: float,
        cfg_risk: Any,
    ) -> tuple[str, str]:
        """§7.7 steps 1–4. Returns (code, detail). Never approves on the score alone."""
        h = self.active.get(kind)
        if h is None:
            return "NO_SUCH_HALT", kind
        if self.any_hard() or h.hard:
            hk = next(k for k, x in self.active.items() if x.hard)
            return "HARD_HALT_ACTIVE", f"{hk} is a hard halt — human only"
        elapsed = session - h.imposed_session
        if elapsed < h.cooling:
            return "COOLING_PERIOD_ACTIVE", f"{h.cooling - elapsed} sessions remaining of {h.cooling}"
        try:
            at = dt.datetime.fromisoformat(str(assessment["assessed_at"]))
        except (KeyError, ValueError):
            return "ASSESSMENT_STALE", "assessed_at missing or unreadable"
        age = (now - at).total_seconds() / 60.0
        if age > float(cfg_risk.ASSESSMENT_STALE_MIN):
            return "ASSESSMENT_STALE", f"{age:.0f} min old, limit {float(cfg_risk.ASSESSMENT_STALE_MIN):g}"
        if not assessment.get("inputs"):
            return "SCORE_BELOW_MINIMUM", "assessment carries no inputs — a score alone is not acceptable"
        score = float(assessment.get("favourability_score") or 0.0)
        if score < float(cfg_risk.RESUME_MIN_SCORE):
            return "SCORE_BELOW_MINIMUM", f"{score:.2f} < {float(cfg_risk.RESUME_MIN_SCORE):g}"
        if bool((assessment.get("inputs") or {}).get("options", {}).get("sideways_detector")):
            return "SIDEWAYS_DETECTED", "Options Desk sideways detector firing"
        if not recon_clean:
            return "RECONCILIATION_UNCLEAN", "reconciliation not clean"
        if drawdown >= float(cfg_risk.RESUME_MAX_DD):
            return "DRAWDOWN_TOO_DEEP", f"{drawdown:.2%} ≥ {float(cfg_risk.RESUME_MAX_DD):.0%}"
        del self.active[kind]
        self.resumed_at[kind] = session
        rehalted = bool(self.recurrences.get(kind))
        self.probation_mult = 0.25 if rehalted else float(cfg_risk.RESUME_RISK_MULT)
        self.probation_left = int(cfg_risk.RESUME_PROBATION_TRADES)
        self.log.append({"event": "RESUME", "kind": kind, "session": session, "at": now.isoformat(),
                         "score": score, "probation_mult": self.probation_mult})  # fmt: skip
        return "RESUME_APPROVED", f"probation ×{self.probation_mult:g} for {self.probation_left} closed trades"

    def resume_mult(self) -> float:
        return self.probation_mult if self.probation_left > 0 else 1.0

    def on_trade_closed(self) -> None:
        """§7.7 step 4: probation counts CLOSED trades; at zero the normal chain returns, no residue."""
        if self.probation_left > 0:
            self.probation_left -= 1
            if self.probation_left == 0:
                self.probation_mult = 1.0
