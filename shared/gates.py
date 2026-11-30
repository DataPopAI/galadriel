"""Gate and veto declarations (SYSTEM_ARCHITECTURE §3.B.3 – §3.B.3a).

Every gate, veto and limit declares what a null RESULT means:

    on_null = REFUSE   entry gates, arming, context tests, EV and RR checks
    on_null = BLOCK    vetoes, risk limits, position-integrity invariants
    on_null = PASS     forbidden — no construct may treat null as satisfied

`OnNull` has no PASS member, so `on_null=OnNull.PASS` cannot be written, and the decorators
reject anything that is not an `OnNull`. Inside a decorated function the build forbids
Python's `and` / `or` / `not` (tools/spec_lint.py, rule GAL001): compound conditions use the
Kleene functions in `engine.core` (FUNCTION_CATALOG §1), because `None and False` is `None`.
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass
from typing import ParamSpec, TypeVar

__all__ = ["GateSpec", "OnNull", "gate", "gate_spec", "veto"]

P = ParamSpec("P")
R = TypeVar("R")


class OnNull(enum.Enum):
    """Polarity of a null result. Always toward not trading."""

    REFUSE = "REFUSE"
    BLOCK = "BLOCK"


@dataclass(frozen=True, slots=True)
class GateSpec:
    kind: str  # "gate" or "veto"
    on_null: OnNull


_ATTR = "__galadriel_gate__"


def _declare(kind: str, on_null: OnNull) -> Callable[[Callable[P, R]], Callable[P, R]]:
    if not isinstance(on_null, OnNull):
        raise TypeError(f"{kind} on_null must be OnNull.REFUSE or OnNull.BLOCK, got {on_null!r}; PASS is forbidden")

    def wrap(fn: Callable[P, R]) -> Callable[P, R]:
        setattr(fn, _ATTR, GateSpec(kind=kind, on_null=on_null))
        return fn

    return wrap


def gate(*, on_null: OnNull) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Declare an entry-side gate. Its result is TRUE, FALSE or UNKNOWN (None)."""
    return _declare("gate", on_null)


def veto(*, on_null: OnNull = OnNull.BLOCK) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Declare a veto, risk limit or invariant. A null result blocks by default."""
    return _declare("veto", on_null)


def gate_spec(fn: object) -> GateSpec | None:
    """The declaration on a function, or None. DAG validation refuses a gate without one."""
    spec = getattr(fn, _ATTR, None)
    return spec if isinstance(spec, GateSpec) else None
