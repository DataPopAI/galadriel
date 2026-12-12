"""Compare veto mechanisms on replayed days (spec §8): unrestricted, statistical, advisory-only, Risk only — from
replay outputs only (no new data, nothing optimised on these days).

    .venv/bin/python -m tools.veto_compare <new_replay_dir> <old_replay_dir> <day> [<day> ...]

Populations (per lot unless stated; costs included):
* A  unrestricted veto (old run): the agents' actual trades on the earlier architecture, plus the code-simulated
     trades it vetoed (its veto scorecard).
* B  statistical veto (new run): the agents' actual trades now (risk-sized), plus every candidate's 1-lot
     counterfactual outcome and the pipeline verdict that stopped it.
* C  advisory-only: B with any STATISTICAL_VETO candidate allowed — when no statistical veto fired, C = B.
* D  no statistical veto, Risk retained, no Strategies agent: every candidate the code produced that Risk would see —
     approximated by the live view's code simulation (one position at a time, the day cap, the same sizing).
Metrics: trades, wins, net, expectancy and its 95 % t-interval, profit factor, max drawdown, missed winners / prevented
losers of each mechanism's vetoes, false-veto rate (vetoed winners / vetoed).
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

T95 = {1: 12.71, 2: 4.30, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31, 9: 2.26, 10: 2.23, 15: 2.13, 20: 2.09,
       30: 2.04}  # fmt: skip


def _t(df: int) -> float:
    return next((v for k, v in sorted(T95.items()) if df <= k), 1.96)


def stats(pnl: list[float]) -> dict[str, Any]:
    n = len(pnl)
    if n == 0:
        return {"n": 0, "net": 0.0}
    m = sum(pnl) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in pnl) / (n - 1)) if n > 1 else None
    gp, gl = sum(x for x in pnl if x > 0), -sum(x for x in pnl if x <= 0)
    eq = peak = dd = 0.0
    for x in pnl:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    ci = (
        None
        if sd is None
        else [round(m - _t(n - 1) * sd / math.sqrt(n), 1), round(m + _t(n - 1) * sd / math.sqrt(n), 1)]
    )
    return {"n": n, "wins": sum(1 for x in pnl if x > 0), "net": round(sum(pnl), 2), "expectancy": round(m, 1),
            "expectancy_ci95": ci, "pf": round(gp / gl, 2) if gl else None, "max_dd": round(dd, 2)}  # fmt: skip


def vetoes(pnl: list[float]) -> dict[str, Any]:
    w = [x for x in pnl if x > 0]
    lo = [x for x in pnl if x <= 0]
    return {"vetoed": len(pnl), "missed_winners": len(w), "missed_profit": round(sum(w), 2),
            "prevented_losers": len(lo), "prevented_loss": round(-sum(lo), 2),
            "voc": round(sum(pnl), 2), "false_veto_rate": round(len(w) / len(pnl), 3) if pnl else None}  # fmt: skip


def main() -> int:
    new, old, days = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
    rep: dict[str, Any] = {"days": days, "A_unrestricted": {}, "B_statistical": {}, "C_advisory_only": {},
                           "D_no_statistical_veto_risk_only": {}}  # fmt: skip
    a_tr: list[float] = []
    a_vet: list[float] = []
    b_tr: list[float] = []
    b_vet: list[float] = []
    b_stat: list[float] = []
    agent_ref: list[float] = []
    d_sim: list[float] = []
    for day in days:
        o = json.loads((old / f"{day}.json").read_text())
        a_tr += [float(t.get("pnl") or 0) for t in o["agents"]["list"] if t.get("status") not in (None, "OPEN")]
        for s in json.loads((old / f"{day}.signals.json").read_text()):
            if s.get("agents_verdict") == "VETOED":
                a_vet.append(float(s.get("pnl_net") or 0) / max(int(s.get("lots") or 1), 1))
        n = json.loads((new / f"{day}.json").read_text())
        b_tr += [float(t.get("pnl") or 0) for t in n["agents"]["list"] if t.get("status") not in (None, "OPEN")]
        tq = n.get("trade_quality") or {}
        for c in tq.get("candidates") or []:
            if c.get("pnl") is None:
                continue
            x = float(c["pnl"])
            if not c.get("traded"):
                b_vet.append(x)
            if c.get("pipeline_verdict") == "STATISTICAL_VETO":
                b_stat.append(x)
            if c.get("agent_verdict") == "REFUSED":
                agent_ref.append(x)
        d_sim += [float(s.get("pnl_net") or 0) for s in (n.get("code_sim") or {}).get("trades") or []] or [
            float(s.get("pnl_net") or 0) for s in json.loads((new / f"{day}.signals.json").read_text())
            if s.get("source") == "LIVE_SIM" and s.get("pnl_net") is not None]  # fmt: skip
    rep["A_unrestricted"] = {"trades": stats(a_tr), "vetoes_per_lot": vetoes(a_vet)}
    rep["B_statistical"] = {"trades": stats(b_tr), "not_traded_candidates_per_lot": vetoes(b_vet),
                            "statistical_vetoes_per_lot": vetoes(b_stat),
                            "strategies_agent_refusals_if_absolute_per_lot": vetoes(agent_ref)}  # fmt: skip
    rep["C_advisory_only"] = {"same_as_B": not b_stat, "extra_trades_if_statistical_vetoes_allowed": stats(b_stat)}
    rep["D_no_statistical_veto_risk_only"] = {"code_simulation_trades": stats(d_sim)}
    print(json.dumps(rep, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
