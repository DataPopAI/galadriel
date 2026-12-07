"""IV percentile and VRP percentile gates (owner approval 2026-12-07 18:07)."""

from __future__ import annotations

import datetime as dt

from engine.opt.vol_history import VolGate, pct_points
from engine.risk.regime import regime_size_mult
from engine.strat.guards import Candidate, book_exclusions
from engine.strat.registry import load_registry
from shared.config import startup

CFG = startup()
REG = load_registry(float(CFG.exe.MIN_TIME_STOP_MIN), float(CFG.exe.MIN_TARGET_PTS))


def _bars(n: int, rng: float) -> list[tuple[float, float, float, float]]:
    return [(25000.0, 25000.0 + rng, 25000.0 - rng, 25000.0) for _ in range(n)]


def test_ivp_and_vrp_percentiles() -> None:
    hist = {"iv": [10.0 + i * 0.05 for i in range(252)], "vix": [12.0 + i * 0.05 for i in range(252)],
            "vrp": [i * 0.02 for i in range(252)]}  # fmt: skip
    g = VolGate(hist, 25.0)
    r = g.read(0.215, 23.0, _bars(30, 3.0))  # IV 21.5 pts: top of both windows
    assert r["iv_atm_pts"] == 21.5
    assert r["effective_ivp"] is not None
    assert r["effective_ivp"] > 80
    assert r["vrp_pts"] is not None
    assert r["vrp_pctile"] == 100.0  # far above every stored VRP
    low = g.read(0.10, 12.0, _bars(30, 3.0))
    assert low["effective_ivp"] == 0.0
    assert VolGate({}, 25.0).read(0.15, 14.0, [])["effective_ivp"] is None  # no history: unknown
    assert abs((pct_points(0.145) or 0.0) - 14.5) < 1e-9
    assert pct_points(14.5) == 14.5


def _x(ivp: float | None) -> dict[str, object]:
    return {"now_ist": dt.datetime(2026, 12, 8, 11, 0), "expiry_day": False, "effective_ivp": ivp, "adx": 10.0,
            "session_minutes_remaining": 200.0}  # fmt: skip


def test_ivp_gate_blocks_long_premium_except_jump_driven() -> None:
    c = Candidate("vp_lvn_traversal", "CE", "WITH", "WITH", 25000.0, "t")
    assert book_exclusions(c, _x(85.0), REG, CFG) == ["high_iv_percentile_entry: IVP 85 >= 80"]
    assert book_exclusions(c, _x(60.0), REG, CFG) == []
    assert book_exclusions(c, _x(None), REG, CFG) == ["high_iv_percentile_entry: IVP unknown"]
    jump = Candidate("flow_jump_followthrough", "CE", "WITH", "WITH", 25000.0, "t")
    assert book_exclusions(jump, _x(95.0), REG, CFG) == []


def test_vrp_percentile_halves_the_size() -> None:
    assert regime_size_mult({"vol_gate": {"vrp_pctile": 80.0}}) == 0.5
    assert regime_size_mult({"vol_gate": {"vrp_pctile": 50.0}}) == 1.0
    assert regime_size_mult({"vol_gate": {"vrp_pctile": None}}) == 1.0
    d_day = {"vol_gate": {"vrp_pctile": 90.0}, "ind_live": {"auction": {"profile_shape": "D"}}}
    assert regime_size_mult(d_day) == 0.25
