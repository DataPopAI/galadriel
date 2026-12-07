"""BUILD_PLAN 9.1 — registry loader: trial count, relation declarations, anti-scalping at registration."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from engine.core.stats import bh_threshold, expected_max_sharpe
from engine.strat.registry import SPEC_DIR, Registry, RegistryError, load_registry
from engine.strat.triggers import TRIGGERS, assert_trigger_coverage


def _reg() -> Registry:
    return load_registry(15, 15)


def test_trial_count_is_the_full_31() -> None:
    r = _reg()
    assert r.n_trials == 31  # 25 registry entries + 6 book setups (Strategies §5.0.1)
    assert sum(1 for e in r.entries.values() if e.source == "BOOK") == 6
    assert bh_threshold(1, r.n_trials, 0.10) == pytest.approx(0.00323, abs=1e-5)
    assert expected_max_sharpe(r.n_trials, 1.0) == pytest.approx(2.087, abs=0.002)


def test_every_entry_declares_its_relation_and_each_entry_strategy_has_one_trigger() -> None:
    r = _reg()
    assert all(e.auction_relation in ("WITH", "AGAINST", "PER_TRADE", "NOT_AN_ENTRY") for e in r.entries.values())
    assert_trigger_coverage(list(r.entries.values()))
    assert len(TRIGGERS) == 22  # 16 registry entry strategies + 6 book setups


def _write(tmp: Path, mutate) -> tuple[Path, Path]:  # type: ignore[no-untyped-def]
    reg = yaml.safe_load((SPEC_DIR / "strategy_registry.yaml").read_text())
    mutate(reg)
    rp = tmp / "reg.yaml"
    rp.write_text(yaml.safe_dump(reg))
    return rp, SPEC_DIR / "orderflow_knowledge.yaml"


def test_missing_relation_halts_startup(tmp_path: Path) -> None:
    def drop(reg):  # type: ignore[no-untyped-def]
        del reg["strategies"][0]["auction_relation"]

    rp, kp = _write(tmp_path, drop)
    with pytest.raises(RegistryError, match="auction_relation"):
        load_registry(15, 15, rp, kp)


def test_a_seven_minute_time_stop_is_refused_at_registration(tmp_path: Path) -> None:
    """Strategies test 23e: a scalp is rejected before any evaluation and consumes no trial."""

    def scalp(reg):  # type: ignore[no-untyped-def]
        reg["strategies"][0]["options_translation"]["time_stop_min"] = 7

    rp, kp = _write(tmp_path, scalp)
    with pytest.raises(RegistryError, match="MIN_TIME_STOP_MIN"):
        load_registry(15, 15, rp, kp)


def test_a_changed_rule_changes_the_content_hash(tmp_path: Path) -> None:
    """No silent revision (§16.D): the identity hash moves with the rule, so a tweak is a new strategy."""

    def tweak(reg):  # type: ignore[no-untyped-def]
        reg["strategies"][0]["params"]["OFI_PCTILE_ENTRY"]["value"] = 80

    base = _reg().get("flow_ofi_thin_book").content_hash
    rp, kp = _write(tmp_path, tweak)
    # the edited file also changes the declared total? no — only the hash of the edited entry moves
    assert load_registry(15, 15, rp, kp).get("flow_ofi_thin_book").content_hash != base
    assert (
        load_registry(15, 15, rp, kp).get("vp_lvn_traversal").content_hash
        == _reg().get("vp_lvn_traversal").content_hash
    )


def test_translations_parse() -> None:
    r = _reg()
    assert r.get("tf_trend_pullback").delta_band == (0.50, 0.60)
    assert r.get("sweep_reversal").delta_band == (0.48, 0.62)
    assert r.get("absorption_breakout").min_target_pts == 15.0  # "max(15, 1.5 * stop_distance)"
    assert r.get("opt_gamma_regime").blocked
