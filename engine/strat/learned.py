"""Learned layers — built now, ACTIVE only after the PAPER month (owner 2026-12-06 03:32).

D. Meta-labelling (López de Prado): the strategy decides the side; a second model, fitted on the system's own
   closed trades, estimates the probability that THIS signal reaches its target before its stop, from its
   context. Logistic regression with L2 shrinkage (numpy), standardised features:
     reward/risk, room to the next opposing key level ÷ points to target, key-level score, number of
     independent confirmations, |VWAP z|, time of day, spread %, regime (with / against the imbalance /
     balance / other), archetype (reversal / continuation / magnet).
   Active: a plan whose probability is under ``P_MIN`` is blocked (META_P_BELOW_MIN); the probability is on
   every plan (``p_win``) for the AI Execution agent and the risk code.
E. Per-strategy, per-regime weights: each (strategy, regime) cell's mean R multiple (net P&L ÷ risk at the
   stop), shrunk toward zero by n / (n + ``SHRINK_K``) so a few lucky trades do not count as an edge.
   Active: a cell with ≥ ``MIN_CELL_TRADES`` trades and a negative shrunk mean is blocked
   (STRATEGY_NEGATIVE_IN_REGIME); among candidates the higher weight leads.

Both gate as soon as there are enough labelled trades (``MIN_TRADES_META``) — owner 2026-12-12 21:05: nothing in
shadow mode; the calendar gate ``ACTIVE_FROM`` is kept only as a record. With fewer trades there is no fitted model
to gate with, so the values are computed and logged.
Training data: every closed opportunity the live view simulated (LIVE_SIM), every replay (REPLAY), and the AI
agent's actual PAPER trades (TAKEN), from ``state_dir()/signals``. Refitted after each session.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from engine.plumbing.paths import state_dir

__all__ = ["ACTIVE_FROM", "Learned", "featurize", "fit_meta", "refit", "strategy_weights"]

ACTIVE_FROM = dt.date(2027, 1, 4)  # 22 PAPER sessions from 2026-12-04 (owner: LIVE not before 2027-01-04)
MIN_TRADES_META = 100
MIN_CELL_TRADES = 20
P_MIN = 0.55
SHRINK_K = 10.0
L2 = 1.0
FEATURES = ("reward_risk", "room_ratio", "level_score", "confirmations", "abs_vwap_z", "day_frac", "spread_pct",
            "regime_with", "regime_against", "regime_balance", "arch_reversal", "arch_continuation")  # fmt: skip


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return d
    return d if math.isnan(v) else v


def _regime_cells(item: Mapping[str, Any]) -> tuple[float, float, float]:
    r, side = str(item.get("regime") or ""), str(item.get("side") or "")
    imb = {"IMBALANCE_UP": "CE", "IMBALANCE_DOWN": "PE"}.get(r)
    return (float(imb == side), float(imb is not None and imb != side), float(r == "BALANCE"))


def featurize(item: Mapping[str, Any]) -> list[float]:
    ptt = max(1.0, _f(item.get("points_to_target"), 20.0))
    room = item.get("room_pts")
    ts = str(item.get("ts") or item.get("signal_ts") or "")
    try:
        t = dt.datetime.fromisoformat(ts)
        day = ((t.hour * 60 + t.minute) - (9 * 60 + 15)) / 375.0
    except ValueError:
        day = 0.5
    with_, against, bal = _regime_cells(item)
    arch = str(item.get("archetype") or "")
    return [
        _f(item.get("reward_risk"), 1.5), min(3.0, (200.0 if room is None else _f(room)) / ptt),
        _f(item.get("level_score")), float(len(item.get("evidence") or [])), abs(_f(item.get("vwap_z"))), day,
        _f(item.get("spread_pct")), with_, against, bal, float(arch == "REVERSAL"), float(arch == "CONTINUATION"),
    ]  # fmt: skip


def _r_multiple(item: Mapping[str, Any]) -> float | None:
    entry, stop = _f(item.get("entry_premium")), _f(item.get("stop_premium"))
    exit_ = item.get("exit_premium")
    if exit_ is None or entry <= stop:
        return None
    return (_f(exit_) - entry) / (entry - stop)


def _label(item: Mapping[str, Any]) -> int | None:
    pnl = item.get("pnl_net", item.get("pnl", item.get("pnl_per_lot")))
    return None if pnl is None or item.get("status") in (None, "OPEN") else int(_f(pnl) > 0)


def fit_meta(items: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """D: logistic regression on standardised features (gradient descent, L2). None with < 20 labels."""
    rows = [(featurize(i), _label(i)) for i in items]
    data = [(x, y) for x, y in rows if y is not None]
    if len(data) < 20:
        return None
    x = np.array([d[0] for d in data], dtype=float)
    y = np.array([d[1] for d in data], dtype=float)
    mu, sd = x.mean(axis=0), x.std(axis=0)
    sd[sd == 0] = 1.0
    z = np.hstack([np.ones((len(x), 1)), (x - mu) / sd])
    w = np.zeros(z.shape[1])
    for _ in range(3000):
        p = 1.0 / (1.0 + np.exp(-z @ w))
        g = z.T @ (p - y) / len(y) + L2 / len(y) * np.r_[0.0, w[1:]]
        w -= 0.1 * g
    p = 1.0 / (1.0 + np.exp(-z @ w))
    return {"features": list(FEATURES), "coef": w.tolist(), "mean": mu.tolist(), "std": sd.tolist(),
            "n": len(y), "win_rate": float(y.mean()), "brier": float(np.mean((p - y) ** 2))}  # fmt: skip


def predict(model: Mapping[str, Any] | None, item: Mapping[str, Any]) -> float | None:
    if not model:
        return None
    x = (np.array(featurize(item)) - np.array(model["mean"])) / np.array(model["std"])
    s = float(model["coef"][0] + np.dot(np.array(model["coef"][1:]), x))
    return 1.0 / (1.0 + math.exp(-s))


def strategy_weights(items: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, float]]:
    """E: per "strategy|regime" cell: n, mean R, shrunk weight."""
    cells: dict[str, list[float]] = {}
    for i in items:
        r = _r_multiple(i)
        if r is None or not i.get("strategy"):
            continue
        cells.setdefault(f"{i['strategy']}|{i.get('regime') or 'UNDEFINED'}", []).append(r)
    out = {}
    for k, rs in cells.items():
        n, m = len(rs), sum(rs) / len(rs)
        out[k] = {"n": n, "mean_r": round(m, 3), "w": round(m * n / (n + SHRINK_K), 3)}
    return out


def models_path() -> Path:
    p = state_dir() / "models"
    p.mkdir(parents=True, exist_ok=True)
    return p / "learned.json"


def review_signals_dir() -> Path:
    """Where the weekend review's replays (on the newest code) keep each day's simulated trades."""
    return state_dir() / "learning" / "replays" / "signals"


def training_items() -> list[dict[str, Any]]:
    """Every closed trade: per day, the weekend review's replay on the newest code when there is one, else the
    day's own record (live simulation / replay); plus the trades the agents actually took."""
    from engine.plumbing.opportunities import taken_trades  # noqa: PLC0415

    days: dict[str, Path] = {}
    # the code's own simulations, archived when the whole-system replays replaced them on the chart (owner
    # 2026-12-12), still teach the D / E layers (they win over the replays that took their place); the weekend
    # review's replays on the newest code win over both
    archived = sorted((state_dir() / "signals").glob("archive-*"))
    for d in (state_dir() / "signals", *archived, review_signals_dir()):
        for f in sorted(d.glob("*.json")) if d.is_dir() else []:
            if not f.name.endswith(".rejects.json"):
                days[f.stem] = f
    out: list[dict[str, Any]] = []
    for day, f in sorted(days.items()):
        try:
            rows = json.loads(f.read_text())
        except (OSError, ValueError):
            rows = []
        # the agents' replayed trades are decisions, not the code's signals: they never train the code's layers
        out.extend(r for r in rows if r.get("status") not in (None, "OPEN") and r.get("architecture") != "orchestrator")
        out.extend(t for t in taken_trades(day) if t.get("status") not in (None, "OPEN"))
    return out


def refit(now: dt.date | None = None) -> dict[str, Any]:
    """Refit D and E on every closed trade so far and save them (after each session)."""
    items = training_items()
    doc = {"fitted": (now or dt.date.today()).isoformat(), "trades": len(items), "meta": fit_meta(items),
           "weights": strategy_weights(items)}  # fmt: skip
    p = models_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc))
    os.chmod(tmp, 0o644)
    os.replace(tmp, p)
    return doc


class Learned:
    """The saved D / E layers; reloaded when the file changes."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.mtime = 0
        self.doc: dict[str, Any] = {}

    def _load(self) -> None:
        p = self.path or models_path()
        try:
            m = p.stat().st_mtime_ns
            if m != self.mtime:
                self.doc, self.mtime = json.loads(p.read_text()), m
        except (OSError, ValueError):
            self.doc = {}

    def active(self, day: dt.date) -> bool:
        self._load()
        # owner 2026-12-12 21:05: nothing in shadow mode — the calendar gate is gone; the data gate stays (a model
        # fitted on fewer than MIN_TRADES_META labelled trades does not exist yet, so it cannot gate anything)
        return int(self.doc.get("trades") or 0) >= MIN_TRADES_META

    def score(self, plan: Mapping[str, Any], day: dt.date) -> tuple[float | None, float | None, str | None]:
        """(p_win, strategy weight, block reason when active)."""
        self._load()
        p = predict(self.doc.get("meta"), plan)
        cell = (self.doc.get("weights") or {}).get(f"{plan.get('strategy')}|{plan.get('regime') or 'UNDEFINED'}")
        w = None if cell is None else float(cell["w"])
        if not self.active(day):
            return p, w, None
        if cell is not None and int(cell["n"]) >= MIN_CELL_TRADES and w is not None and w < 0:
            return p, w, "STRATEGY_NEGATIVE_IN_REGIME"
        if p is not None and p < P_MIN:
            return p, w, "META_P_BELOW_MIN"
        return p, w, None
