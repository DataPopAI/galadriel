"""Configuration: the constant table (BUILD_PLAN 1.3) and the process secrets.

    from shared.config import startup
    cfg = startup()          # validated and typed; raises ConfigError on any broken rule
    cfg.exe.ECS_MIN          # 0.70

`shared.config.schema` is generated from the YAML (tools/gen_config_schema.py) and imported
lazily, so the generator can run before the file exists.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from shared.config.loader import ConfigError, Constant, ConstantTable, load, load_text

if TYPE_CHECKING:
    from shared.config.schema import Config

__all__ = ["ConfigError", "Constant", "ConstantTable", "load", "load_text", "startup", "typed"]


def typed(table: ConstantTable) -> Config:
    """Build the typed, frozen `Config` from a validated table."""
    from shared.config.schema import Config  # noqa: PLC0415 - generated module, imported lazily

    by_desk: dict[str, dict[str, Any]] = {}
    for c in table.constants.values():
        by_desk.setdefault(c.desk, {})[c.name] = c.value
    return Config.model_validate({"config_hash": table.config_hash, **by_desk})


def startup(path: Path | None = None) -> Config:
    """Load, validate and type the configuration. Any rule broken raises `ConfigError`."""
    return typed(load(path))
