"""Three-valued logic for every compound gate (SYSTEM_ARCHITECTURE §3.B.3a; FUNCTION_CATALOG §1).

Values are ``True``, ``False`` and ``None`` (UNKNOWN). A result is True or False only when the
known inputs settle it for every possible value of the unknown ones; otherwise it is UNKNOWN,
and the construct's declared ``on_null`` (REFUSE or BLOCK) resolves it. Python's own ``and`` /
``or`` are truthiness, not logic (``None and False`` is ``None``), so gates never use them
(tools/spec_lint.py GAL001).

    AND:  any FALSE -> FALSE;  else any UNKNOWN -> UNKNOWN;  else TRUE
    OR:   any TRUE  -> TRUE;   else any UNKNOWN -> UNKNOWN;  else FALSE
    NOT:  UNKNOWN -> UNKNOWN
    at_least_k_of(xs, k):  count(TRUE) >= k -> TRUE;  count(TRUE) + count(UNKNOWN) < k -> FALSE;
                           otherwise UNKNOWN
    comparison with a null operand -> UNKNOWN, never FALSE
"""

from __future__ import annotations

import math
from collections.abc import Iterable

__all__ = [
    "Tri",
    "at_least_k_of",
    "kleene_and",
    "kleene_eq",
    "kleene_ge",
    "kleene_gt",
    "kleene_le",
    "kleene_lt",
    "kleene_not",
    "kleene_or",
]

Tri = bool | None
Num = float | int | None


def _check(x: object) -> Tri:
    if x is None or isinstance(x, bool):
        return x
    raise TypeError(f"Kleene operands are True, False or None, got {type(x).__name__}")


def kleene_and(*xs: Tri) -> Tri:
    vals = [_check(x) for x in xs]
    if any(v is False for v in vals):
        return False
    if any(v is None for v in vals):
        return None
    return True


def kleene_or(*xs: Tri) -> Tri:
    vals = [_check(x) for x in xs]
    if any(v is True for v in vals):
        return True
    if any(v is None for v in vals):
        return None
    return False


def kleene_not(x: Tri) -> Tri:
    v = _check(x)
    return None if v is None else not v


def at_least_k_of(xs: Iterable[Tri], k: int) -> Tri:
    if k < 0:
        raise ValueError("k must be >= 0")
    vals = [_check(x) for x in xs]
    true_n = sum(1 for v in vals if v is True)
    unknown_n = sum(1 for v in vals if v is None)
    if true_n >= k:
        return True
    if true_n + unknown_n < k:
        return False
    return None


def _known(a: Num, b: Num) -> bool:
    for v in (a, b):
        if v is None or isinstance(v, bool):
            return False
        if isinstance(v, float) and math.isnan(v):
            return False
    return True


def kleene_lt(a: Num, b: Num) -> Tri:
    return a < b if _known(a, b) else None  # type: ignore[operator]


def kleene_le(a: Num, b: Num) -> Tri:
    return a <= b if _known(a, b) else None  # type: ignore[operator]


def kleene_gt(a: Num, b: Num) -> Tri:
    return a > b if _known(a, b) else None  # type: ignore[operator]


def kleene_ge(a: Num, b: Num) -> Tri:
    return a >= b if _known(a, b) else None  # type: ignore[operator]


def kleene_eq(a: Num, b: Num) -> Tri:
    return a == b if _known(a, b) else None
