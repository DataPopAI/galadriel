"""The scored veto of the Strategies agent (owner question 2026-12-12 20:45; SHADOW by default).

Problem: the Strategies agent refuses most level setups (91 of 98 entry cycles on 7-8 Dec) and a refusal is
absolute; on those two days the vetoed code-simulated trades netted −₹3,294 for the veto (6 winners +₹20,460
missed, 4 losers −₹17,166 avoided). Two days prove nothing either way, so the veto is measured, not removed.

Method (deterministic, no model):
1. every refusal of a live plan carries a reason code (CODES) from the agent's reply;
2. each refusal is recorded once per opportunity (strategy, side, level) per day in a ledger and later joined to
   the code simulation's outcome of the same strategy within ±5 min (the OpportunityTracker in the live view —
   costs included, exits by the code's rules);
3. break-even loss rate of a vetoed trade: p_be = W̄ / (W̄ + L̄), W̄ the mean net win and L̄ the mean net loss of
   all resolved vetoed trades (0.5 until both exist). A veto pays when the vetoed trades lose more often than p_be;
4. per reason code, the loss rate has a Beta(1 + losses, 1 + wins) posterior (uniform prior). With n ≥ MIN_N
   resolved vetoes:  P(loss rate > p_be) ≥ CONF → EARNED (the veto saves money);  P(loss rate < p_be) ≥ CONF →
   HARMFUL (the veto costs money); otherwise, and always below MIN_N, UNPROVEN;
5. calibration of the agent's confidence (0-100 read as p(win)) on every resolved record, entries and refusals:
   Brier score BS = mean((p − y)²), reference BS₀ = ȳ(1 − ȳ), skill BSS = 1 − BS / BS₀ (> 0 = better than the base
   rate).

Use: veto_mode ABSOLUTE (default, unchanged behaviour): every refusal stands; the scored verdict is only recorded
(shadow). veto_mode SCORED (owner switch): a refusal whose code is HARMFUL is overruled — the plan is then decided
like a code-primary plan (the same specialist checks, then the unchanged risk approval). DATA_DOUBT is never
overruled; EARNED and UNPROVEN refusals stand. Nothing here touches risk limits, sizing or exits.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

__all__ = ["CODES", "CONF", "MIN_N", "VetoLedger", "beta_cdf", "normalize_code"]

log = logging.getLogger("galadriel.agents.veto")

CODES = ("ABSORPTION_AGAINST", "FLOW_AGAINST", "OI_WALL_AHEAD", "NO_ROOM", "LATE_CHASE", "CONDITIONS_NOT_MET",
         "LOW_CONFIDENCE", "DATA_DOUBT", "OTHER")  # fmt: skip
NEVER_OVERRULED = frozenset({"DATA_DOUBT"})
MIN_N = 20
CONF = 0.8
MATCH_SEC = 300


def normalize_code(x: Any) -> str:
    c = str(x or "").strip().upper().replace(" ", "_")
    return c if c in CODES else "OTHER"


def beta_cdf(x: float, a: int, b: int) -> float:
    """P(Beta(a, b) ≤ x) for integer a, b ≥ 1 — exact: P(Binomial(a + b − 1, x) ≥ a)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    n = a + b - 1
    return sum(math.comb(n, k) * x**k * (1 - x) ** (n - k) for k in range(a, n + 1))


class VetoLedger:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.rows: list[dict[str, Any]] = []
        if path is not None:
            try:
                self.rows = list(json.loads(path.read_text()).get("rows") or [])
            except (OSError, ValueError, AttributeError):
                self.rows = []

    # -- recording --------------------------------------------------------------------------------
    def record(  # noqa: PLR0917
        self,
        now: dt.datetime,
        kind: str,
        strategy: str,
        side: str | None,
        opp: str,
        code: str | None,
        confidence: float | None,
    ) -> dict[str, Any]:
        """kind VETO (a live plan refused) or ENTRY (the agent called the setup valid). Once per opportunity a day;
        later cycles only count."""
        day = now.date().isoformat()
        for r in self.rows:
            if r["day"] == day and r["opp"] == opp and r["kind"] == kind:
                r["cycles"] = int(r.get("cycles") or 1) + 1
                return r
        r = {"day": day, "ts": now.isoformat(timespec="seconds"), "kind": kind, "strategy": strategy, "side": side,
             "opp": opp, "code": code, "confidence": confidence, "cycles": 1, "outcome": None}  # fmt: skip
        self.rows.append(r)
        self._save()
        return r

    def resolve(self, signals: Iterable[Mapping[str, Any]]) -> int:
        """Join closed code-simulated trades to open records of the same strategy within ±5 min of the signal."""
        n = 0
        open_rows = [r for r in self.rows if r.get("outcome") is None]
        if not open_rows:
            return 0
        for o in signals:
            if o.get("kind", "SIGNAL") != "SIGNAL" or o.get("status") in (None, "OPEN") or o.get("pnl_net") is None:
                continue
            try:
                t = dt.datetime.fromisoformat(str(o.get("signal_ts") or o.get("ts")))
            except ValueError:
                continue
            for r in open_rows:
                if r.get("outcome") is None and r["strategy"] == o.get("strategy") and abs(
                        (dt.datetime.fromisoformat(r["ts"]) - t).total_seconds()) <= MATCH_SEC:  # fmt: skip
                    r["outcome"] = {"pnl_net": round(float(o["pnl_net"]), 2), "win": float(o["pnl_net"]) > 0,
                                    "exit_reason": o.get("exit_reason"), "signal_ts": t.isoformat()}  # fmt: skip
                    n += 1
        if n:
            self._save()
        return n

    # -- scoring ----------------------------------------------------------------------------------
    def p_be(self) -> float:
        out = [r["outcome"]["pnl_net"] for r in self.rows if r["kind"] == "VETO" and r.get("outcome")]
        w = [x for x in out if x > 0]
        losses = [-x for x in out if x <= 0]
        if not w or not losses:
            return 0.5
        mw, ml = sum(w) / len(w), sum(losses) / len(losses)
        return mw / (mw + ml) if mw + ml > 0 else 0.5

    def scores(self) -> dict[str, Any]:
        pbe = self.p_be()
        by: dict[str, dict[str, Any]] = {}
        for r in self.rows:
            if r["kind"] != "VETO" or not r.get("outcome"):
                continue
            c = by.setdefault(str(r.get("code") or "OTHER"), {"n": 0, "losers": 0, "winners": 0, "pnl_vetoed": 0.0})
            c["n"] += 1
            c["losers" if not r["outcome"]["win"] else "winners"] += 1
            c["pnl_vetoed"] = round(c["pnl_vetoed"] + r["outcome"]["pnl_net"], 2)
        for code, c in by.items():
            a, b = 1 + c["losers"], 1 + c["winners"]
            p_low = beta_cdf(pbe, a, b)  # P(loss rate ≤ p_be)
            c["loss_rate_mean"] = round(a / (a + b), 3)
            c["p_veto_pays"] = round(1 - p_low, 3)
            c["p_veto_costs"] = round(p_low, 3)
            c["veto_value"] = round(-c["pnl_vetoed"], 2)  # + = money saved by refusing
            if c["n"] >= MIN_N and c["p_veto_pays"] >= CONF:
                c["verdict"] = "EARNED"
            elif c["n"] >= MIN_N and c["p_veto_costs"] >= CONF and code not in NEVER_OVERRULED:
                c["verdict"] = "HARMFUL"
            else:
                c["verdict"] = "UNPROVEN"
        return {"p_be": round(pbe, 3), "min_n": MIN_N, "confidence": CONF, "by_code": by,
                "calibration": self.calibration(),
                "records": len(self.rows), "resolved": sum(1 for r in self.rows if r.get("outcome"))}  # fmt: skip

    def verdict(self, code: str | None) -> str:
        return str((self.scores()["by_code"].get(str(code or "OTHER")) or {}).get("verdict") or "UNPROVEN")

    def calibration(self) -> dict[str, Any]:
        pts = [(float(r["confidence"]) / 100.0, 1.0 if r["outcome"]["win"] else 0.0)
               for r in self.rows if r.get("outcome") and r.get("confidence") is not None]  # fmt: skip
        if not pts:
            return {"n": 0, "brier": None, "brier_ref": None, "skill": None}
        bs = sum((p - y) ** 2 for p, y in pts) / len(pts)
        ybar = sum(y for _, y in pts) / len(pts)
        ref = ybar * (1 - ybar)
        return {"n": len(pts), "brier": round(bs, 4), "brier_ref": round(ref, 4),
                "skill": round(1 - bs / ref, 3) if ref > 0 else None}  # fmt: skip

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"rows": self.rows[-5000:]}, default=str))
            tmp.replace(self.path)
        except OSError:
            log.exception("veto ledger write failed")
