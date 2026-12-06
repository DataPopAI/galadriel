"""engine/risk/regime.py: half size on a ranging (D-shaped) day (owner 2026-12-06 12:03)."""

from __future__ import annotations

from engine.risk.regime import apply_size_mult, regime_size_mult


def v(shape: str | None) -> dict[str, object]:
    return {"ind_live": {"auction": {"profile_shape": shape}}}


def test_d_day_halves_and_keeps_one_lot() -> None:
    assert regime_size_mult(v("D")) == 0.5
    assert regime_size_mult(v("P")) == 1.0
    assert regime_size_mult({}) == 1.0
    assert [apply_size_mult(n, 0.5) for n in (0, 1, 2, 3, 4, 5)] == [0, 1, 1, 1, 2, 2]
    assert apply_size_mult(4, 1.0) == 4
