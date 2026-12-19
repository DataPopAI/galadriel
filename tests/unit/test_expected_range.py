"""engine/ind/expected_range.py: σ from VIX or IV, bands from the open, the live projection (owner 2026-12-19)."""

from __future__ import annotations

import math

import pytest

from engine.ind.expected_range import VIX_DAYS, bands, sigma_of


def test_sigma_prefers_vix_then_iv() -> None:
    sig, src = sigma_of(13.0, 12.0)
    assert src == "vix"
    assert sig == pytest.approx(0.13 / VIX_DAYS)
    sig, src = sigma_of(None, 12.0)
    assert src == "iv"
    assert sig == pytest.approx(0.12 / math.sqrt(365.0))
    assert sigma_of(None, None) == (None, None)


def test_bands_from_the_open_use_the_default_table() -> None:
    o, sig = 25600.0, 0.13 / VIX_DAYS
    b = bands(o, sig, "vix", {})
    assert b is not None
    pts = o * sig
    assert b["up"]["p50"] == pytest.approx(o + 0.49 * pts, abs=0.1)
    assert b["down"]["p90"] == pytest.approx(o - 1.43 * pts, abs=0.1)
    assert b["up"]["p50"] < b["up"]["p80"] < b["up"]["p90"]
    assert b["down"]["p50"] > b["down"]["p80"] > b["down"]["p90"]
    assert bands(None, sig, "vix", {}) is None


def test_live_projection_never_below_the_extremes_so_far() -> None:
    o, sig = 25600.0, 0.13 / VIX_DAYS
    b = bands(o, sig, "vix", {}, 25660.0, 25585.0, 60)
    assert b is not None
    lv = b["live"]
    assert lv["proj_high"]["p80"] >= 25660.0
    assert lv["proj_low"]["p80"] <= 25585.0
