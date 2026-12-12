"""Trade-quality model: expected value, hierarchical Bayesian shrinkage, statistical vetoes, agent calibration and the
Veto Opportunity Cost (owner 2026-12-12 21:05: "change the Strategies Agent from an absolute veto authority into a
statistically calibrated trade-quality evaluator"; spec attachment §2–§5).

Data. One outcome per closed candidate, per LOT, net of costs (₹): the code simulation of every plan the live view
tracked (``signals/<day>.json`` SIGNAL items: entry at the ask, exits on the bid by the shared position rules, the
Options cost schedule) and the counterfactual ledger (agents/counterfactual.py: every candidate an entry cycle
considered, followed forward 1 lot at a time). Only sessions BEFORE the decision day are used (no look-ahead).

Per candidate (strategy, side, regime, setup archetype, session phase, and the Strategies agent's reason code when it
refused), the model estimates:

* the mean net P&L per lot μ by hierarchical normal–normal partial pooling along the chain
  all → strategy → strategy·side → strategy·side·regime → strategy·side·regime·session
  (→ ·reason for the refused candidates of that cell). At each level a child's prior is N(m_parent, τ² + v_parent);
  τ² (between-group variance) is the method-of-moments estimate over the siblings, floored at ``tau_floor_frac``·σ²
  of the parent, and ``tau_default_frac``·σ² when fewer than two siblings have data; σ² (within) is the node's sample
  variance inflated to a Student-t variance (n−1)/(n−3), or the parent's when n < 5. Posterior precision
  = 1/(τ²+v_parent) + n/σ², mean = (m_parent/(τ²+v_parent) + n·x̄/σ²) / precision. A cell with little data stays near
  its parent — low-sample categories cannot produce extreme conclusions (only siblings with ≥ 5 trades estimate τ²,
  and τ² ≤ σ²);
* P(μ < 0) = Φ(−m/√v) — the decision quantity, on the FULL net P&L distribution (sizes, payoff spread, costs);
* the baseline binary decomposition EV = P(win)·W̄ − P(loss)·L̄ − C̄: P(win) from a hierarchical Beta-Binomial
  (prior Beta(κ·p_parent, κ·(1−p_parent)), root Beta(1, 1)), W̄ / L̄ the gross per-lot win / loss and C̄ the costs,
  each shrunk toward the parent with weight n/(n + k); reward-to-risk W̄/L̄; break-even loss probability W̄/(W̄+L̄);
* sample sufficiency: equivalent observations n_eq = σ²/v, divided by the design effect 1 + (m̄ − 1)·ρ (m̄ trades per
  session, ρ the intraday correlation); sufficient when n_eq/deff ≥ max(``n_floor``, (z·σ/|m|)²) and the strategy has
  ≥ ``min_sessions`` independent sessions. 20 observations are never enough by default (``n_floor`` 30);
* out-of-sample check: the sessions split chronologically (oldest 1 − ``oos_frac`` = train); the train-only model must
  also give P(μ < 0) ≥ ``oos_p`` and the held-out cell's mean must be negative (≥ ``oos_min_n`` held-out trades).

Verdicts (spec §4): STATISTICAL_VETO when P(μ < 0) ≥ ``veto_p`` (0.95), sufficient and out-of-sample confirmed;
POSITIVE when m > 0, sufficient and P(μ > 0) ≥ ``positive_p``; otherwise UNCERTAIN — an advisory warning, never a
veto. A wide negative estimate is not proof of a losing setup.

The Strategies agent's probability forecast (``p_win``) gets weight λ = clip(out-of-sample Brier skill, 0, w_max)
only with ≥ ``calib_min_n`` resolved forecasts; it then moves the estimate by λ·(EV(p_agent) − EV(p_model)). An
uncalibrated LLM confidence never vetoes anything.
"""

from __future__ import annotations

import datetime as dt
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from typing import Any

__all__ = [
    "CODES",
    "DIMS",
    "OBJECTIVE_CODES",
    "QualityConfig",
    "QualityModel",
    "calibration",
    "normalize_code",
    "outcome_from_signal",
    "session_phase",
    "voc",
]

DIMS = ("strategy", "side", "regime", "session")
SIB_MIN = 5
# the Strategies agent's refusal reasons — all ADVISORY (spec §1B); objective failures are the code's own checks
CODES = ("ABSORPTION_AGAINST", "FLOW_AGAINST", "OI_WALL_AHEAD", "NO_ROOM", "LATE_CHASE", "CONDITIONS_NOT_MET",
         "LOW_CONFIDENCE", "DATA_DOUBT", "OTHER")  # fmt: skip
# hard vetoes (spec §1A) are machine-verifiable and come from code: plan blocks (agents/plans.py), stage-1 freshness /
# failed desks (agents/decision.py), risk limits (agents/approval.py), duplicate orders (broker idempotency)
OBJECTIVE_CODES = ("STALE_SNAPSHOT", "DESK_DATA_FAILED", "PLAN_BLOCKED", "RISK_LIMIT", "DUPLICATE_ORDER")


def normalize_code(x: Any) -> str:
    c = str(x or "").strip().upper().replace(" ", "_")
    return c if c in CODES else "OTHER"


@dataclass(frozen=True)
class QualityConfig:
    veto_p: float = 0.95
    positive_p: float = 0.80
    n_floor: float = 30.0
    min_sessions: int = 10
    rho: float = 0.2
    z_req: float = 1.645
    oos_frac: float = 0.33
    oos_p: float = 0.80
    oos_min_n: int = 5
    tau_default_frac: float = 0.25
    tau_floor_frac: float = 0.01
    sigma0: float = 5000.0  # ₹ per lot: prior spread of the mean with no data at all
    kappa: float = 10.0
    k_shrink: float = 5.0
    calib_min_n: int = 50
    agent_w_max: float = 0.5
    uncertain_size: float = 0.5  # risk multiplier (≤ 1) for an UNCERTAIN candidate; POSITIVE trades at 1
    lookback_days: int = 90

    @classmethod
    def from_settings(cls, s: Any) -> QualityConfig:
        upd = {f.name: getattr(s, "quality_" + f.name) for f in fields(cls) if hasattr(s, "quality_" + f.name)}
        return replace(cls(), **upd)


def session_phase(ts: Any) -> str:
    try:
        t = dt.datetime.fromisoformat(str(ts)).time()
    except ValueError:
        return "UNKNOWN"
    return "OPEN" if t < dt.time(10, 30) else "MID" if t < dt.time(13, 30) else "LATE"


def outcome_from_signal(o: Mapping[str, Any]) -> dict[str, Any] | None:
    """A closed code-simulated trade (signals file SIGNAL item) as one per-lot outcome; None when open / unusable."""
    if o.get("status") in (None, "OPEN") or o.get("pnl_net") is None or not o.get("strategy"):
        return None
    lots = max(int(o.get("lots") or 1), 1)
    net = float(o["pnl_net"]) / lots
    gross = float(o["pnl_gross"]) / lots if o.get("pnl_gross") is not None else None
    costs = float(o["costs"]) / lots if o.get("costs") is not None else None
    ts = str(o.get("signal_ts") or o.get("ts"))
    return {"day": ts[:10], "ts": ts, "strategy": str(o["strategy"]), "side": o.get("side"),
            "regime": o.get("regime") or "UNKNOWN", "archetype": o.get("archetype"), "session": session_phase(ts),
            "reason": o.get("veto_reason"), "pnl": round(net, 2), "gross": gross, "costs": costs,
            "win": net > 0, "source": o.get("source") or "SIM"}  # fmt: skip


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _mv(xs: Sequence[float]) -> tuple[int, float, float]:
    n = len(xs)
    if n == 0:
        return 0, 0.0, 0.0
    m = sum(xs) / n
    v = sum((x - m) ** 2 for x in xs) / (n - 1) if n > 1 else 0.0
    return n, m, v


class QualityModel:
    def __init__(self, rows: Iterable[Mapping[str, Any]], cfg: QualityConfig | None = None) -> None:
        self.cfg = cfg or QualityConfig()
        self.rows = [dict(r) for r in rows]

    # -- hierarchical mean of net P&L per lot --------------------------------------------------------
    def _chain(self, cand: Mapping[str, Any], reason: str | None) -> list[tuple[str, Any]]:
        ch = [(d, cand.get(d) if cand.get(d) is not None else "UNKNOWN") for d in DIMS]
        return [*ch, ("reason", reason)] if reason else ch

    @staticmethod
    def _match(r: Mapping[str, Any], dims: Sequence[tuple[str, Any]]) -> bool:
        return all((r.get(k) if r.get(k) is not None else "UNKNOWN") == v for k, v in dims)

    def _sigma2(self, xs: Sequence[float], parent: float) -> float:
        n, _, v = _mv(xs)
        if n < 5 or v <= 0:
            return parent
        return v * (n - 1) / (n - 3)

    def posterior(self, cand: Mapping[str, Any], reason: str | None = None,
                  rows: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:  # fmt: skip
        data = self.rows if rows is None else rows
        c = self.cfg
        allx = [float(r["pnl"]) for r in data]
        n0, m0, _ = _mv(allx)
        s2 = self._sigma2(allx, c.sigma0**2)
        prior_v = c.sigma0**2
        prec = 1 / prior_v + (n0 / s2 if n0 else 0.0)
        m, v = (n0 * m0 / s2 if n0 else 0.0) / prec, 1 / prec
        path = [{"level": "all", "n": n0, "mean": round(m0, 1), "post": round(m, 1), "sd": round(math.sqrt(v), 1)}]
        chain = self._chain(cand, reason)
        node = list(data)
        sig = s2
        for i in range(len(chain)):
            dims = chain[: i + 1]
            key, val = chain[i]
            parent_rows = node
            node = [r for r in parent_rows if self._match(r, dims)]
            xs = [float(r["pnl"]) for r in node]
            n, xbar, _ = _mv(xs)
            sig = self._sigma2(xs, sig)
            # siblings: groups of the same parent split on this dimension
            groups: dict[Any, list[float]] = defaultdict(list)
            for r in parent_rows:
                groups[r.get(key) if r.get(key) is not None else "UNKNOWN"].append(float(r["pnl"]))
            # only siblings with ≥ SIB_MIN trades estimate the spread between groups (a two-trade outlier must not
            # define how far groups may differ); τ² is capped at σ² (a group mean differs by at most one trade's sd)
            sib = [(len(g), sum(g) / len(g)) for g in groups.values() if len(g) >= SIB_MIN]
            if len(sib) >= 2:
                gm = sum(x for _, x in sib) / len(sib)
                between = sum((x - gm) ** 2 for _, x in sib) / (len(sib) - 1)
                noise = sum(sig / k for k, _ in sib) / len(sib)
                tau2 = min(sig, max(c.tau_floor_frac * sig, between - noise))
            else:
                tau2 = c.tau_default_frac * sig
            pv = tau2 + v
            prec = 1 / pv + (n / sig if n else 0.0)
            m = (m / pv + (n * xbar / sig if n else 0.0)) / prec
            v = 1 / prec
            path.append({"level": f"{key}={val}", "n": n, "mean": round(xbar, 1) if n else None,
                         "tau": round(math.sqrt(tau2), 1), "post": round(m, 1),
                         "sd": round(math.sqrt(v), 1)})  # fmt: skip
        sd = math.sqrt(v)
        return {"mean": m, "sd": sd, "sigma2": sig, "p_neg": _phi(-m / sd) if sd > 0 else float(m < 0),
                "leaf_rows": node, "path": path}  # fmt: skip

    # -- binary decomposition (baseline) -------------------------------------------------------------
    def decomposition(self, cand: Mapping[str, Any], reason: str | None = None) -> dict[str, Any]:
        c = self.cfg
        p, wbar, lbar, cbar = 0.5, None, None, None
        node = list(self.rows)
        for i in range(len(self._chain(cand, reason)) + 1):
            dims = self._chain(cand, reason)[:i]
            node = [r for r in node if self._match(r, dims)] if i else node
            wins = [r for r in node if r["win"]]
            a0, b0 = (1.0, 1.0) if i == 0 else (c.kappa * p, c.kappa * (1 - p))
            p = (a0 + len(wins)) / (a0 + b0 + len(node))

            def shrink(vals: list[float], par: float | None) -> float | None:
                if par is None:
                    return sum(vals) / len(vals) if vals else None
                return (sum(vals) + c.k_shrink * par) / (len(vals) + c.k_shrink)

            gw = [float(r["gross"]) for r in node if r.get("gross") is not None and float(r["gross"]) > 0]
            gl = [-float(r["gross"]) for r in node if r.get("gross") is not None and float(r["gross"]) <= 0]
            cs = [float(r["costs"]) for r in node if r.get("costs") is not None]
            wbar, lbar, cbar = shrink(gw, wbar), shrink(gl, lbar), shrink(cs, cbar)
        if wbar is None or lbar is None:
            return {"p_win": round(p, 3), "ev": None}
        cc = cbar or 0.0
        ev = p * wbar - (1 - p) * lbar - cc
        return {"p_win": round(p, 3), "avg_win": round(wbar, 1), "avg_loss": round(lbar, 1), "costs": round(cc, 1),
                "ev": round(ev, 1), "reward_risk": round(wbar / lbar, 2) if lbar else None,
                "p_loss_breakeven": round(wbar / (wbar + lbar), 3) if wbar + lbar else None}  # fmt: skip

    # -- the verdict ---------------------------------------------------------------------------------
    def evaluate(self, cand: Mapping[str, Any], reason: str | None = None, agent_p: float | None = None,
                 agent_weight: float = 0.0) -> dict[str, Any]:  # fmt: skip
        c = self.cfg
        post = self.posterior(cand, reason)
        dec = self.decomposition(cand, reason)
        m, sd = post["mean"], post["sd"]
        adj = 0.0
        if agent_p is not None and agent_weight > 0 and dec.get("ev") is not None:
            ev_agent = agent_p * dec["avg_win"] - (1 - agent_p) * dec["avg_loss"] - dec["costs"]
            adj = agent_weight * (ev_agent - dec["ev"])
            m += adj
        p_neg = _phi(-m / sd) if sd > 0 else float(m < 0)
        strat_rows = [r for r in self.rows if r["strategy"] == cand.get("strategy")]
        sessions = len({r["day"] for r in strat_rows})
        per_session = len(strat_rows) / sessions if sessions else 1.0
        deff = 1 + (per_session - 1) * c.rho
        n_eq = post["sigma2"] / (sd**2) if sd > 0 else 0.0
        n_req = (c.z_req * math.sqrt(post["sigma2"]) / abs(m)) ** 2 if m else float("inf")
        sufficient = n_eq / deff >= max(c.n_floor, n_req) and sessions >= c.min_sessions
        oos = self._oos(cand, reason) if sufficient and p_neg >= c.veto_p else None
        if p_neg >= c.veto_p and sufficient and oos and oos["passed"]:
            verdict = "STATISTICAL_VETO"
        elif m > 0 and sufficient and 1 - p_neg >= c.positive_p:
            verdict = "POSITIVE"
        else:
            verdict = "UNCERTAIN"
        lo, hi = m - 1.96 * sd, m + 1.96 * sd
        return {"verdict": verdict, "ev": round(m, 1), "ev_sd": round(sd, 1), "ev_ci95": [round(lo, 1), round(hi, 1)],
                "p_ev_negative": round(p_neg, 4), "agent_adjustment": round(adj, 1), "agent_weight": agent_weight,
                "n_equivalent": round(n_eq, 1), "design_effect": round(deff, 2),
                "n_required": None if math.isinf(n_req) else round(n_req, 1), "sessions": sessions,
                "sufficient": sufficient, "oos": oos, "decomposition": dec, "path": post["path"],
                "reason": reason, "size_factor": 1.0 if verdict == "POSITIVE" else c.uncertain_size,
                "thresholds": {"veto_p": c.veto_p, "positive_p": c.positive_p, "n_floor": c.n_floor,
                               "min_sessions": c.min_sessions}}  # fmt: skip

    def _oos(self, cand: Mapping[str, Any], reason: str | None) -> dict[str, Any]:
        days = sorted({r["day"] for r in self.rows})
        if len(days) < 3:
            return {"passed": False, "why": "fewer than 3 sessions"}
        cut = days[int(len(days) * (1 - self.cfg.oos_frac))]
        train = [r for r in self.rows if r["day"] < cut]
        test = [r for r in self.rows if r["day"] >= cut]
        p_train = self.posterior(cand, reason, rows=train)["p_neg"]
        hold = [float(r["pnl"]) for r in test if self._match(r, self._chain(cand, reason))]
        n, mean, _ = _mv(hold)
        ok = p_train >= self.cfg.oos_p and n >= self.cfg.oos_min_n and mean < 0
        return {"passed": ok, "cut": cut, "p_neg_train": round(p_train, 3), "holdout_n": n,
                "holdout_mean": round(mean, 1) if n else None}  # fmt: skip


# -- agent calibration (spec §5) ---------------------------------------------------------------------
def calibration(rows: Sequence[Mapping[str, Any]], oos_frac: float = 0.33, min_n: int = 50,
                w_max: float = 0.5) -> dict[str, Any]:  # fmt: skip
    """Rows: resolved agent forecasts {p_win, win, refused, strategy, regime, day}. Brier, log loss, buckets, by
    strategy and regime, false-veto (refused winners) and false-accept (accepted losers) rates, and the weight its
    opinion earns from out-of-sample Brier skill."""
    pts = [r for r in rows if r.get("p_win") is not None and r.get("win") is not None]

    def score(xs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        if not xs:
            return {"n": 0}
        ps = [min(max(float(r["p_win"]), 1e-4), 1 - 1e-4) for r in xs]
        ys = [1.0 if r["win"] else 0.0 for r in xs]
        bs = sum((p - y) ** 2 for p, y in zip(ps, ys, strict=True)) / len(xs)
        ll = -sum(y * math.log(p) + (1 - y) * math.log(1 - p) for p, y in zip(ps, ys, strict=True)) / len(xs)
        yb = sum(ys) / len(ys)
        ref = yb * (1 - yb)
        return {"n": len(xs), "brier": round(bs, 4), "log_loss": round(ll, 4), "base_rate": round(yb, 3),
                "skill": round(1 - bs / ref, 3) if ref > 0 else None}  # fmt: skip

    buckets = []
    for lo in range(10):
        xs = [r for r in pts if lo / 10 <= float(r["p_win"]) < (lo + 1) / 10 or (lo == 9 and float(r["p_win"]) == 1)]
        if xs:
            buckets.append({"bucket": f"{lo / 10:.1f}-{(lo + 1) / 10:.1f}", "n": len(xs),
                            "mean_forecast": round(sum(float(r["p_win"]) for r in xs) / len(xs), 3),
                            "win_rate": round(sum(1 for r in xs if r["win"]) / len(xs), 3)})  # fmt: skip
    refused = [r for r in pts if r.get("refused")]
    accepted = [r for r in pts if not r.get("refused")]
    days = sorted({str(r.get("day")) for r in pts})
    oos: dict[str, Any] = {"n": 0}
    if len(days) >= 3:
        cut = days[int(len(days) * (1 - oos_frac))]
        oos = score([r for r in pts if str(r.get("day")) >= cut])
    sk = oos.get("skill")
    weight = round(max(0.0, min(w_max, float(sk))), 3) if oos.get("n", 0) >= min_n and sk is not None else 0.0
    by: dict[str, dict[str, Any]] = {}
    for dim in ("strategy", "regime"):
        g: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for r in pts:
            g[str(r.get(dim))].append(r)
        by[dim] = {k: score(v) for k, v in g.items()}
    return {**score(pts), "buckets": buckets, "by": by, "out_of_sample": oos, "weight": weight,
            "false_veto_rate": round(sum(1 for r in refused if r["win"]) / len(refused), 3) if refused else None,
            "false_accept_rate": round(sum(1 for r in accepted if not r["win"]) / len(accepted), 3) if accepted
            else None, "refused_n": len(refused), "accepted_n": len(accepted)}  # fmt: skip


# -- Veto Opportunity Cost (owner 2026-12-12 21:05) ----------------------------------------------------
def voc(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """VOC = Σ net P&L (per lot) of vetoed setups. + = the veto missed net profit; − = it avoided net losses.
    Rows: resolved ledger records with ``vetoed_by`` (STRATEGIES_AGENT refusal, STATISTICAL veto, …)."""
    out: dict[str, Any] = {"total": 0.0, "n": 0, "by_agent": {}, "by_reason": {}, "by_strategy": {}, "by_regime": {}}
    for r in rows:
        if r.get("pnl") is None or not r.get("vetoed_by"):
            continue
        x = float(r["pnl"])
        out["total"] = round(out["total"] + x, 2)
        out["n"] += 1
        for key, dim in (("by_agent", "vetoed_by"), ("by_reason", "reason"), ("by_strategy", "strategy"),
                         ("by_regime", "regime")):  # fmt: skip
            cell = out[key].setdefault(str(r.get(dim)), {"voc": 0.0, "n": 0, "missed_winners": 0, "avoided_losers": 0})
            cell["voc"] = round(cell["voc"] + x, 2)
            cell["n"] += 1
            cell["missed_winners" if x > 0 else "avoided_losers"] += 1
    return out
