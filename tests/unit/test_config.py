"""Config loader: the startup checks of BUILD_PLAN 1.3 and the values the specs fix."""

from __future__ import annotations

import datetime as dt
import re
import textwrap

import pytest

from shared.config import ConfigError, load, load_text, startup, typed


def _yaml(body: str) -> str:
    return textwrap.dedent(body)


def _reject(body: str, needle: str) -> None:
    with pytest.raises(ConfigError) as exc:
        load_text(_yaml(body))
    assert any(needle in p for p in exc.value.problems), exc.value.problems


# --- the real file -------------------------------------------------------------------------


def test_real_config_loads_and_types() -> None:
    cfg = startup()
    assert len(cfg.config_hash) == 64
    assert cfg.exe.ECS_MIN == 0.70
    assert dt.time(15, 15, 0) == cfg.exe.HARD_FLAT_TIME  # owner 2026-12-07: MIS square-off at 15:20
    sq = dt.datetime.combine(dt.date.today(), cfg.exe.BROKER_SQUAREOFF_TIME)
    assert dt.datetime.combine(dt.date.today(), cfg.exe.HARD_FLAT_TIME) <= sq - dt.timedelta(minutes=5)


def test_hash_is_deterministic() -> None:
    assert load().config_hash == load().config_hash


def test_hash_changes_with_a_value() -> None:
    from shared.config.loader import default_path

    text = default_path().read_text(encoding="utf-8")
    changed = re.sub(r"(\n  ECS_MIN: \{value: )0\.70?,", r"\g<1>0.71,", text, count=1)
    assert changed != text
    assert load_text(changed).config_hash != load().config_hash


@pytest.mark.golden
@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("exe.ECS_MIN", 0.70),
        ("exe.VETO_SUP", 0.20),
        ("exe.EV_MIN_R", 0.25),
        ("exe.SCALE_OUT_R", 2.0),  # owner rule, M32
        ("exe.SCALE_OUT_PCT", 0.50),
        ("exe.OPEN_BLACKOUT_MIN", 10),  # owner 2026-12-06: entries from 09:25 (was 20)
        ("exe.CALIB_SESSIONS", 60),
        ("exe.NORM_CALIB_SESSIONS", 20),
        ("exe.MIN_TIME_STOP_MIN", 15),
        ("exe.MIN_GAIN_COST_MULT", 5.0),
        ("exe.ER_WINDOW", 30),
        ("exe.LIVE_TRADING_ENABLED", False),
        ("exe.MODE_SWITCH", "PAPER"),
        ("exe.MAX_SLIP_PCT", 0.005),
        ("risk.MIN_RR", 1.1),  # owner 2026-12-21 00:08
        ("risk.DAILY_LOSS_PCT", 0.15),  # owner decision 2026-12-02 (spec default 0.04, Risk §4.5)
        ("risk.KILL_SWITCH", False),
        ("risk.CLOSE_BLACKOUT_MIN", 20),
        ("opt.SPREAD_HARD_MAX", 0.025),
        ("opt.MAX_THETA_PCT_PER_DAY", 0.25),
        ("opt.IVP_MAX_FOR_BUYING", 75),
        ("opt.DELTA_MIN", 0.35),
        ("ind.PROFILE_TICK", 5),
        ("ind.NAKED_POC_LOOKBACK", 60),
        ("ob.MAX_UNCLASSIFIED_PCT", 0.10),
        ("system.VETO_TTL_SEC", 120),
        ("system.FYERS_PLAN", "PRIME"),
        ("tg.TG_TRANSPORT", "LONG_POLL"),
        ("mem.EMBED_MODEL", "text-embedding-3-small"),  # owner choice; xAI has no embedding model
        ("mem.EMBED_DIM", 1536),
    ],
)
def test_spec_values(key: str, expected: object) -> None:
    assert load()[key] == expected


def test_times_parse_as_ist_clock_times() -> None:
    t = load()
    assert t["exe.AUTO_STOP_TIME"] == dt.time(15, 45)
    assert t["exe.READY_DEADLINE"] == dt.time(9, 14, 0)
    assert t["exe.EXPIRY_FLAT_TIME"] == dt.time(15, 0)


def test_refs_resolve_to_the_owner_value() -> None:
    t = load()
    for desk in ("opt", "ob", "risk"):
        c = t.get(desk, "OPEN_BLACKOUT_MIN")
        assert c.is_ref
        assert c.owner == "exe"
        assert c.value == 10
    assert t["opt.MIN_RR"] == t["risk.MIN_RR"] == 1.1
    assert t["opt.HARD_FLAT_TIME"] == t["exe.HARD_FLAT_TIME"]
    assert t["ind.MAX_UNCLASSIFIED_PCT"] == t["ob.MAX_UNCLASSIFIED_PCT"]


def test_every_weight_vector_sums_to_one() -> None:
    weights = [c for c in load().owned() if c.is_weights and c.value is not None]
    assert {c.name for c in weights} >= {
        "FAMILY_WEIGHTS",
        "TCS_WEIGHTS",
        "STRIKE_SCORE_WEIGHTS",
        "LEVEL_STRENGTH_WEIGHTS",
    }
    for c in weights:
        assert abs(sum(c.value.values()) - 1.0) <= 1e-9, c.key


def test_symbol_master_values_are_never_hardcoded() -> None:
    t = load()
    for key in ("exe.LOT_SIZE", "exe.TICK_SIZE", "exe.SESSION_MINUTES"):
        c = t.constants[key]
        assert c.status == "runtime", key
        assert c.value is None, key


def test_secrets_are_not_in_the_file() -> None:
    for c in load().by_status("secret"):
        assert c.value is None


def test_spec_gaps_are_reported_not_invented() -> None:
    # MAGNET_HOLD_SEC / PERSIST_MIN_SCORE filled provisionally 2026-12-04 (their null kept magnets from ever
    # existing); whatever stays a gap must stay null, never an invented value
    for c in load().spec_gaps():
        assert c.value is None


def test_typed_config_is_frozen() -> None:
    cfg = typed(load())
    with pytest.raises(Exception):  # noqa: B017, PT011 - pydantic raises ValidationError on frozen models
        cfg.exe.ECS_MIN = 0.5  # type: ignore[misc]


# --- each startup rule rejects what it should -----------------------------------------------


def test_exit_gate_rejects_a_wrong_pct() -> None:
    """BUILD_PLAN Phase 1 exit gate: a deliberately wrong _PCT value is rejected."""
    _reject(
        """
        opt:
          OI_CONCENTRATION_PCT: {value: 12, unit: frac, src: "OPT §4.2"}
        """,
        "OI_CONCENTRATION_PCT must be a fraction in [0, 1], got 12",
    )


def test_pct_rule_applies_by_name_even_without_unit() -> None:
    _reject(
        """
        exe:
          MIN_FILL_PCT: {value: 50, src: "EXE §14"}
        """,
        "MIN_FILL_PCT must be a fraction",
    )


def test_real_file_with_a_wrong_pct_halts() -> None:
    from shared.config.loader import default_path

    text = default_path().read_text(encoding="utf-8")
    broken = re.sub(r"(\n  MAX_SLIP_PCT: \{value: )0\.005,", r"\g<1>5,", text, count=1)
    assert broken != text
    with pytest.raises(ConfigError, match="MAX_SLIP_PCT must be a fraction"):
        load_text(broken)


def test_pctile_range() -> None:
    _reject(
        """
        ob:
          BUBBLE_MIN_PCTILE: {value: 0.9, unit: pctile, src: "OB §6.6.8"}
          OTHER_PCTILE: {value: 190, unit: pctile, src: "OB §6.6.8"}
        """,
        "OTHER_PCTILE must be a percentile rank in [0, 100], got 190",
    )


def test_weights_must_sum_to_one() -> None:
    _reject(
        """
        exe:
          FAMILY_WEIGHTS: {value: {a: 0.5, b: 0.4}, unit: table, weights: true, src: "EXE §14"}
        """,
        "weights sum to",
    )


def test_duplicate_yaml_key() -> None:
    _reject(
        """
        exe:
          ECS_MIN: {value: 0.70, unit: ratio, src: "EXE §14"}
          ECS_MIN: {value: 0.75, unit: ratio, src: "EXE §14"}
        """,
        "duplicate key 'ECS_MIN'",
    )


def test_constant_owned_by_two_desks() -> None:
    _reject(
        """
        exe:
          OPEN_BLACKOUT_MIN: {value: 20, unit: min, src: "EXE §3.A.7"}
        risk:
          OPEN_BLACKOUT_MIN: {value: 15, unit: min, src: "RISK §11"}
        """,
        "defined by more than one desk",
    )


def test_ref_must_exist_and_point_at_owner() -> None:
    _reject(
        """
        opt:
          MIN_RR: {ref: risk.MIN_RR}
        """,
        "ref risk.MIN_RR does not exist",
    )
    _reject(
        """
        risk:
          MIN_RR: {value: 1.5, unit: ratio, src: "RISK §11"}
        opt:
          MIN_RR: {ref: risk.MIN_RR}
        ob:
          MIN_RR: {ref: opt.MIN_RR}
        """,
        "is itself a ref",
    )


def test_retired_name_is_refused() -> None:
    _reject(
        """
        exe:
          STOP_FLOOR_PTS: {value: 8, unit: pts, src: "EXE §8.5B.8"}
        retired:
          STOP_FLOOR_PTS: "EXE §8.5B.8"
        """,
        "STOP_FLOOR_PTS is retired",
    )


def test_status_and_value_must_agree() -> None:
    _reject(
        """
        exe:
          CVD_SLOPE_SCALE: {value: 1.5, status: calibrated, src: "EXE §14"}
        """,
        "status calibrated must have value null",
    )
    _reject(
        """
        exe:
          ECS_MIN: {value: null, unit: ratio, src: "EXE §14"}
        """,
        "status set needs a value",
    )


def test_bad_time_and_bad_choice() -> None:
    _reject(
        """
        exe:
          HARD_FLAT_TIME: {value: "15:61", unit: time, src: "EXE §15.12"}
        """,
        "time must be",
    )
    _reject(
        """
        tg:
          TG_TRANSPORT: {value: SMOKE_SIGNAL, unit: enum, choices: [LONG_POLL, WEBHOOK], src: "TG §7"}
        """,
        "is not one of",
    )


def test_missing_src_and_unknown_field() -> None:
    _reject(
        """
        exe:
          ECS_MIN: {value: 0.70, unit: ratio}
        """,
        "missing 'src'",
    )
    _reject(
        """
        exe:
          ECS_MIN: {value: 0.70, unit: ratio, src: "EXE §14", default: 0.7}
        """,
        "unknown field",
    )


def test_not_config_names_cannot_get_a_value() -> None:
    _reject(
        """
        exe:
          TRADING_ARMED: {value: true, unit: bool, src: "EXE §6.2B.8"}
        not_config:
          state: [TRADING_ARMED]
        """,
        "listed under not_config",
    )


def test_only_1_and_5_minute_bars() -> None:
    """Owner rule 2026-12-03: 1-minute bars for signals, 5-minute for context; no other timeframe."""
    cfg = startup()
    assert int(cfg.exe.SWING_ATR_TF_MIN) == 5
    assert int(cfg.ind.SR_TF_MIN) in {1, 5}
