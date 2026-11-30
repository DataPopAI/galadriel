"""Every name in every configuration section of the specs is accounted for in
config/constants.yaml: owned by a desk, read by ref, marked not_config, unowned or retired.

This is the regression test for "every constant from the desk prompts' configuration
sections" (BUILD_PLAN 1.3). When a spec gains a constant, this test names it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "spec"
HEADING = re.compile(r"^(#+)\s+(.*)$")
TOKEN = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
# A configuration section is a heading that names configuration constants.
SECTION_TITLE = re.compile(r"config", re.IGNORECASE)
SECTION_KIND = re.compile(r"constant|introduced|configuration and cost|^\d+\.\s*Configuration", re.IGNORECASE)
# Tokens that appear in those sections but are not constant names.
NOT_NAMES = {"IST"}


def config_section_names() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for f in sorted(SPEC.glob("*.md")):
        lines = f.read_text(encoding="utf-8").splitlines()
        i = 0
        while i < len(lines):
            m = HEADING.match(lines[i])
            if m and SECTION_TITLE.search(m.group(2)) and SECTION_KIND.search(m.group(2)):
                level = len(m.group(1))
                j = i + 1
                while j < len(lines):
                    m2 = HEADING.match(lines[j])
                    if m2 and len(m2.group(1)) <= level:
                        break
                    j += 1
                names = set(TOKEN.findall("\n".join(lines[i + 1 : j]))) - NOT_NAMES
                out[f"{f.name} :: {m.group(2)}"] = names
                i = j
                continue
            i += 1
    return out


def accounted_names() -> set[str]:
    raw = yaml.safe_load((ROOT / "config" / "constants.yaml").read_text(encoding="utf-8"))
    names: set[str] = set()
    for section, body in raw.items():
        if section == "not_config":
            for group in body.values():
                names |= set(group)
        else:
            names |= set(body)
    return names


# Constants whose spec name is a phrase or lowercase table, recorded under an explicit name.
RENAMED = {"STALE_OI": "STALE_OI_PCTILES", "IMBALANCE_MIN_VOL": "IMBALANCE_MIN_VOL_PCTILE"}


def test_spec_sections_found() -> None:
    sections = config_section_names()
    assert len(sections) >= 30, sorted(sections)


@pytest.mark.parametrize("section", sorted(config_section_names()))
def test_every_config_name_is_accounted_for(section: str) -> None:
    names = config_section_names()[section]
    have = accounted_names()
    missing = sorted(n for n in names if n not in have and RENAMED.get(n) not in have)
    assert not missing, f"{section}: not in config/constants.yaml: {missing}"
