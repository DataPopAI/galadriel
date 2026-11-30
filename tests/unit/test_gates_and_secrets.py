"""shared.gates: PASS cannot be declared. shared.config.secrets: never printed."""

from __future__ import annotations

import pytest

from shared.config.secrets import read_secrets
from shared.gates import OnNull, gate, gate_spec, veto


def test_on_null_has_no_pass() -> None:
    assert {m.name for m in OnNull} == {"REFUSE", "BLOCK"}
    with pytest.raises(KeyError):
        OnNull["PASS"]


def test_decorators_record_and_validate() -> None:
    @gate(on_null=OnNull.REFUSE)
    def g() -> bool | None:
        return None

    @veto()
    def v() -> bool | None:
        return None

    def plain() -> None:
        return None

    g_spec, v_spec = gate_spec(g), gate_spec(v)
    assert g_spec is not None
    assert g_spec.on_null is OnNull.REFUSE
    assert v_spec is not None
    assert v_spec.on_null is OnNull.BLOCK
    assert gate_spec(plain) is None
    with pytest.raises(TypeError, match="PASS is forbidden"):
        gate(on_null="PASS")  # type: ignore[arg-type]  # spec-lint: allow GAL002 proves PASS is refused


def test_secrets_read_from_env_and_stay_hidden() -> None:
    env = {"FYERS_APP_PROFILE": "PROD", "FYERS_APP_ID": "ABC-200", "XAI_API_KEY": "xai-supersecret", "SUPABASE_DSN": ""}
    s = read_secrets(env)
    assert s.FYERS_APP_PROFILE == "PROD"
    assert s.XAI_API_KEY is not None
    assert s.XAI_API_KEY.get_secret_value() == "xai-supersecret"
    assert "supersecret" not in repr(s)
    assert "supersecret" not in str(s)
    assert "SUPABASE_DSN" in s.missing()  # empty string counts as missing
    assert "TELEGRAM_BOT_TOKEN" in s.missing()


def test_secrets_reject_a_bad_profile() -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        read_secrets({"FYERS_APP_PROFILE": "STAGING"})
