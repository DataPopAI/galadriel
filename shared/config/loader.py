"""Load and validate config/constants.yaml (BUILD_PLAN 1.3).

The file holds every constant from the desk prompts' configuration sections, each under the
one desk that owns it. This module turns it into an immutable, validated `ConstantTable` and
refuses to start when the table breaks a rule the spec states:

* every ``*_PCT`` value is a fraction in [0, 1] (FUNCTION_CATALOG §13);
* every ``*_PCTILE`` value is a percentile rank in [0, 100] (FUNCTION_CATALOG §13);
* every weight vector sums to 1 within 1e-9;
* no constant is defined twice: no duplicate key in the YAML, no name owned by two desks,
  every ``ref`` points at an owned value, and no retired name reappears;
* a value is present exactly when its status says it should be;
* enum values are among their declared choices and times parse as ``HH:MM[:SS]``.

`config_hash` is a SHA-256 over the canonical JSON of every resolved value, so two processes
can prove they run the same configuration.

Secrets are never read here. They come from ``/etc/galadriel/env`` through the process
environment (see `shared.config.secrets`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml

__all__ = [
    "DESKS",
    "STATUSES",
    "ConfigError",
    "Constant",
    "ConstantTable",
    "default_path",
    "load",
    "load_text",
]

DESKS: tuple[str, ...] = ("system", "tg", "ui", "exe", "ind", "opt", "ob", "risk", "strat", "mem")

# Status vocabulary (header of config/constants.yaml).
STATUSES: frozenset[str] = frozenset(
    {"set", "provisional", "calibrated", "derived", "runtime", "secret", "spec_gap", "override"}
)
# Statuses whose value must be filled in the file.
_VALUED: frozenset[str] = frozenset({"set", "provisional"})

_ENTRY_KEYS: frozenset[str] = frozenset(
    {"value", "unit", "src", "status", "status_note", "note", "ref", "choices", "weights", "expr", "expected"}
)
_REF_RE = re.compile(r"^(?P<desk>[a-z]+)\.(?P<name>[A-Za-z0-9_]+)$")
_TIME_RE = re.compile(r"^(?P<h>[01]\d|2[0-3]):(?P<m>[0-5]\d)(?::(?P<s>[0-5]\d))?$")
_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
WEIGHT_TOLERANCE = 1e-9


class ConfigError(ValueError):
    """Raised when the constant table breaks a spec rule. Startup must halt on it."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("config rejected:\n  - " + "\n  - ".join(problems))


@dataclass(frozen=True, slots=True)
class Constant:
    """One resolved constant. `owner` differs from `desk` when `desk` reads it by ref."""

    desk: str
    name: str
    owner: str
    value: Any
    unit: str | None
    status: str
    src: str
    note: str | None = None
    choices: tuple[Any, ...] | None = None
    expr: str | None = None
    expected: Any = None
    is_weights: bool = False

    @property
    def key(self) -> str:
        return f"{self.desk}.{self.name}"

    @property
    def is_ref(self) -> bool:
        return self.owner != self.desk


@dataclass(frozen=True)
class ConstantTable:
    """Immutable view of every constant, keyed ``desk.NAME``."""

    constants: Mapping[str, Constant]
    config_hash: str
    retired: Mapping[str, str] = field(default_factory=dict)
    unowned: Mapping[str, str] = field(default_factory=dict)

    def __getitem__(self, key: str) -> Any:
        return self.constants[key].value

    def __contains__(self, key: object) -> bool:
        return key in self.constants

    def __iter__(self) -> Iterator[str]:
        return iter(self.constants)

    def __len__(self) -> int:
        return len(self.constants)

    def get(self, desk: str, name: str) -> Constant:
        return self.constants[f"{desk}.{name}"]

    def owned(self) -> list[Constant]:
        return [c for c in self.constants.values() if not c.is_ref]

    def by_status(self, status: str) -> list[Constant]:
        return [c for c in self.owned() if c.status == status]

    def spec_gaps(self) -> list[Constant]:
        """Constants the spec names without a value: the SPEC_GAP build flag (M26.11)."""
        return self.by_status("spec_gap")

    def provisional(self) -> list[Constant]:
        """Constants that keep their consumers in PAPER until the Training Desk fits them."""
        return self.by_status("provisional")


def default_path() -> Path:
    return Path(__file__).resolve().parents[2] / "config" / "constants.yaml"


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate mapping keys (PyYAML silently keeps the last)."""


def _construct_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    seen: dict[Any, int] = {}
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"duplicate key {key!r} (first at line {seen[key] + 1})",
                key_node.start_mark,
            )
        seen[key] = key_node.start_mark.line
    return dict(loader.construct_mapping(node, deep=deep))


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def load(path: Path | None = None) -> ConstantTable:
    p = path or default_path()
    return load_text(p.read_text(encoding="utf-8"), source=str(p))


def load_text(text: str, source: str = "<string>") -> ConstantTable:
    try:
        raw = yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError as exc:
        raise ConfigError([f"{source}: {exc}"]) from exc
    if not isinstance(raw, dict):
        raise ConfigError([f"{source}: top level must be a mapping"])
    return _build(raw)


def _build(raw: dict[str, Any]) -> ConstantTable:
    problems: list[str] = []
    retired = raw.get("retired") or {}
    not_config = raw.get("not_config") or {}
    unowned = raw.get("unowned") or {}
    unknown = set(raw) - set(DESKS) - {"retired", "not_config", "unowned"}
    problems += [f"unknown top-level section {k!r}" for k in sorted(unknown)]

    not_config_names = {n for names in not_config.values() for n in (names or [])}
    owned: dict[str, dict[str, Any]] = {}  # "desk.NAME" -> entry
    refs: dict[str, str] = {}  # "desk.NAME" -> "owner.NAME"
    owners_by_name: dict[str, list[str]] = {}

    for desk in DESKS:
        section = raw.get(desk) or {}
        if not isinstance(section, dict):
            problems.append(f"{desk}: must be a mapping")
            continue
        for name, entry in section.items():
            key = f"{desk}.{name}"
            if not isinstance(name, str) or not _NAME_RE.match(name):
                problems.append(f"{key}: constant names are UPPER_SNAKE_CASE")
            if not isinstance(entry, dict):
                problems.append(f"{key}: entry must be a mapping")
                continue
            extra = set(entry) - _ENTRY_KEYS
            if extra:
                problems.append(f"{key}: unknown field(s) {sorted(extra)}")
            if name in retired:
                problems.append(f"{key}: {name} is retired ({retired[name]})")
            if name in not_config_names:
                problems.append(f"{key}: {name} is listed under not_config")
            if name in unowned:
                problems.append(f"{key}: {name} is listed under unowned; remove it there once a desk owns it")
            if "ref" in entry:
                if set(entry) - {"ref", "note"}:
                    problems.append(f"{key}: a ref entry carries only 'ref' (and an optional note)")
                m = _REF_RE.match(str(entry["ref"]))
                if not m:
                    problems.append(f"{key}: ref must look like desk.NAME")
                    continue
                if m.group("name") != name:
                    problems.append(f"{key}: ref {entry['ref']} must name the same constant")
                refs[key] = str(entry["ref"])
            else:
                owned[key] = entry
                owners_by_name.setdefault(name, []).append(desk)

    for name, desks in sorted(owners_by_name.items()):
        if len(desks) > 1:
            problems.append(f"{name}: defined by more than one desk ({', '.join(desks)}); one owns it, the rest ref it")

    for key, target in sorted(refs.items()):
        if target in refs:
            problems.append(f"{key}: ref {target} is itself a ref; point at the owner")
        elif target not in owned:
            problems.append(f"{key}: ref {target} does not exist")

    constants: dict[str, Constant] = {}
    for key, entry in owned.items():
        desk, name = key.split(".", 1)
        c, errs = _make_constant(desk, name, entry)
        problems += errs
        if c is not None:
            constants[key] = c
    for key, target in refs.items():
        if target in constants:
            desk, name = key.split(".", 1)
            o = constants[target]
            constants[key] = Constant(
                desk=desk,
                name=name,
                owner=o.owner,
                value=o.value,
                unit=o.unit,
                status=o.status,
                src=o.src,
                note=o.note,
                choices=o.choices,
                expr=o.expr,
                expected=o.expected,
                is_weights=o.is_weights,
            )

    if problems:
        raise ConfigError(problems)
    ordered = dict(sorted(constants.items()))
    return ConstantTable(
        constants=MappingProxyType(ordered),
        config_hash=_hash(ordered),
        retired=MappingProxyType(dict(retired)),
        unowned=MappingProxyType(dict(unowned)),
    )


def _make_constant(desk: str, name: str, e: dict[str, Any]) -> tuple[Constant | None, list[str]]:
    key = f"{desk}.{name}"
    errs: list[str] = []
    status = str(e.get("status", "set"))
    value = e.get("value")
    unit = e.get("unit")
    if "value" not in e:
        errs.append(f"{key}: missing 'value' (use null with a status for an absent value)")
    if not e.get("src"):
        errs.append(f"{key}: missing 'src' (source section)")
    if status not in STATUSES:
        errs.append(f"{key}: unknown status {status!r}")
    if status in _VALUED and value is None:
        errs.append(f"{key}: status {status} needs a value")
    if status not in _VALUED and value is not None:
        errs.append(f"{key}: status {status} must have value null, got {value!r}")
    if status == "derived" and not (e.get("expr") or e.get("note")):
        errs.append(f"{key}: a derived constant states how it is derived (expr or note)")

    choices = e.get("choices")
    if choices is not None and value is not None and value not in choices:
        errs.append(f"{key}: {value!r} is not one of {choices}")

    if value is not None:
        errs += _check_value(key, name, value, unit, bool(e.get("weights")))

    if errs:
        return None, errs
    frozen = _freeze(value)
    if unit == "time" and isinstance(value, str):
        frozen = _parse_time(value)
    return (
        Constant(
            desk=desk,
            name=name,
            owner=desk,
            value=frozen,
            unit=unit,
            status=status,
            src=str(e["src"]),
            note=e.get("note"),
            choices=tuple(choices) if choices else None,
            expr=e.get("expr"),
            expected=e.get("expected"),
            is_weights=bool(e.get("weights")),
        ),
        [],
    )


def _numbers(value: Any) -> list[float]:
    """Every numeric leaf of a value (scalars, lists and nested tables)."""
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, dict):
        return [x for v in value.values() for x in _numbers(v)]
    if isinstance(value, (list, tuple)):
        return [x for v in value for x in _numbers(v)]
    return []


def _check_value(key: str, name: str, value: Any, unit: str | None, weights: bool) -> list[str]:
    errs: list[str] = []
    nums = _numbers(value)
    if any(not math.isfinite(x) for x in nums):
        errs.append(f"{key}: non-finite number")
    if name.endswith("_PCT") or unit == "frac":
        bad = [x for x in nums if not 0.0 <= x <= 1.0]
        if bad:
            errs.append(f"{key}: {name} must be a fraction in [0, 1], got {bad[0]:g} (FUNCTION_CATALOG §13)")
    if name.endswith("_PCTILE") or unit == "pctile":
        bad = [x for x in nums if not 0.0 <= x <= 100.0]
        if bad:
            errs.append(f"{key}: {name} must be a percentile rank in [0, 100], got {bad[0]:g}")
    if weights:
        if not isinstance(value, dict) or not value:
            errs.append(f"{key}: a weight vector is a non-empty table")
        else:
            total = math.fsum(float(v) for v in value.values())
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 for v in value.values()):
                errs.append(f"{key}: weights must be non-negative numbers")
            elif abs(total - 1.0) > WEIGHT_TOLERANCE:
                errs.append(f"{key}: weights sum to {total!r}, not 1 within {WEIGHT_TOLERANCE}")
    if unit == "time" and (not isinstance(value, str) or not _TIME_RE.match(value)):
        errs.append(f"{key}: time must be 'HH:MM' or 'HH:MM:SS' (IST), got {value!r}")
    if unit == "bool" and not isinstance(value, bool):
        errs.append(f"{key}: expected true/false, got {value!r}")
    if (
        unit
        in {"s", "ms", "min", "hours", "bars", "sessions", "days", "trades", "lots", "count", "ticks", "px", "tokens"}
        and nums
    ) and any(x < 0 for x in nums):
        errs.append(f"{key}: a {unit} value cannot be negative")
    return errs


def _parse_time(v: str) -> dt.time:
    m = _TIME_RE.match(v)
    assert m is not None
    return dt.time(int(m.group("h")), int(m.group("m")), int(m.group("s") or 0))


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, dt.time):
        return value.isoformat()
    return value


def _hash(constants: Mapping[str, Constant]) -> str:
    body = {k: {"value": _jsonable(c.value), "status": c.status, "owner": c.owner} for k, c in constants.items()}
    canon = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canon.encode("ascii")).hexdigest()
