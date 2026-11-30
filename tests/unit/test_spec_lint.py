"""tools/spec_lint.py: each rule fires on a violation, stays quiet otherwise, and the
repository itself is clean."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from tools.spec_lint import ROOT, lint, lint_config, lint_python


def _codes(rel: str, src: str) -> list[str]:
    return [f.code for f in lint_python(Path(rel), rel, textwrap.dedent(src))]


def test_repository_is_clean() -> None:
    findings = lint([ROOT])
    assert findings == [], "\n".join(map(str, findings))


# GAL001 ------------------------------------------------------------------------------------


def test_and_inside_gate_fails() -> None:
    src = """
    from shared.gates import OnNull, gate

    @gate(on_null=OnNull.REFUSE)
    def shape_gate(shape, f_trend):
        return shape == "D" and abs(f_trend) < 0.3
    """
    assert _codes("engine/exe/gates.py", src) == ["GAL001"]


def test_or_and_not_inside_veto_fail() -> None:
    src = """
    import shared.gates as g

    @g.veto(on_null=g.OnNull.BLOCK)
    def halt(a, b):
        return not a or b
    """
    assert sorted(_codes("engine/risk/limits.py", src)) == ["GAL001", "GAL001"]


def test_kleene_inside_gate_passes_and_plain_functions_are_free() -> None:
    src = """
    from shared.gates import OnNull, gate
    from engine.core import kleene_and

    @gate(on_null=OnNull.REFUSE)
    def shape_gate(shape_is_d, trend_weak):
        return kleene_and(shape_is_d, trend_weak)

    def helper(a, b):
        return a and b      # not a gate: allowed
    """
    assert _codes("engine/exe/gates.py", src) == []


# GAL002 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "src",
    [
        "gate(on_null='PASS')",
        "gate(on_null=OnNull.PASS)",
        "spec = {'on_null': 'PASS'}",
        "self.on_null = 'pass'",
    ],
)
def test_on_null_pass_in_code(src: str) -> None:
    assert _codes("engine/x.py", src) == ["GAL002"]


def test_on_null_pass_in_config() -> None:
    assert [f.code for f in lint_config("config/x.yaml", "gate:\n  on_null: PASS\n")] == ["GAL002"]
    assert [f.code for f in lint_config("config/x.json", '{"on_null": "PASS"}')] == ["GAL002"]
    assert lint_config("config/x.yaml", "on_null: REFUSE\non_null: BLOCK\n") == []


# GAL003 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "src",
    [
        "import fyers_apiv3",
        "from fyers_apiv3 import fyersModel",
        "from fyers_apiv3.FyersWebsocket import data_ws",
        "import importlib\nimportlib.import_module('fyers_apiv3')",
    ],
)
def test_broker_sdk_outside_allowed_paths(src: str) -> None:
    assert _codes("engine/opt/chain.py", src) == ["GAL003"]
    assert _codes("gateway/app.py", src) == ["GAL003"]


def test_broker_sdk_allowed_in_send_order_and_plumbing() -> None:
    src = "from fyers_apiv3 import fyersModel"
    assert _codes("engine/exe/send_order.py", src) == []
    assert _codes("engine/plumbing/feed.py", src) == []
    assert _codes("engine/plumbing/auth/token.py", src) == []


# GAL004 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "src",
    ["import openai", "from anthropic import Anthropic", "import xai_sdk", "from langchain_openai import ChatOpenAI"],
)
def test_llm_client_in_engine(src: str) -> None:
    assert _codes("engine/strat/registry.py", src) == ["GAL004"]


def test_llm_endpoint_string_in_engine() -> None:
    assert _codes("engine/mem/recall.py", "URL = 'https://api.x.ai/v1/chat/completions'") == ["GAL004"]


def test_llm_client_allowed_outside_engine() -> None:
    assert _codes("gateway/agents/veto.py", "import openai") == []


def test_allow_comment_suppresses_only_its_code(tmp_path: Path) -> None:
    f = tmp_path / "engine" / "x.py"
    f.parent.mkdir()
    f.write_text(
        "gate(on_null='PASS')  # spec-lint: allow GAL002 test\nimport openai  # spec-lint: allow GAL002\n",
        encoding="utf-8",
    )
    assert [x.code for x in lint([tmp_path], root=tmp_path)] == ["GAL004"]


def test_spec_folder_is_not_linted(tmp_path: Path) -> None:
    spec = tmp_path / "spec"
    spec.mkdir()
    (spec / "notes.yaml").write_text("on_null: PASS\n", encoding="utf-8")
    assert lint([tmp_path], root=tmp_path) == []
