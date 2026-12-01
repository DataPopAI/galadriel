"""Node registry, dependency DAG and depends_on enforcement (BUILD_PLAN 4.5; SYSTEM_ARCHITECTURE §2-3.B).

Every datum, inference and signal is a node with exactly one producer and at most one ECS family.
``depends_on`` is load-bearing: a node's function is never called unless every upstream node has
a value; otherwise the node publishes null with ``missing`` naming the absent inputs (§3.B.1).
A function that raises is the desk boundary's business (``boundary.py``), not this module's.

The graph is validated at deploy, at START preparation and at the 08:45 dry run — never first
inside the pre-open window (§3.A.2). The validated graph hash is cached so START compares
hashes instead of traversing again.
"""

from __future__ import annotations

import enum
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "DagError",
    "Kind",
    "NodeRegistry",
    "NodeSpec",
    "NodeValue",
    "Outcome",
]


class Kind(enum.Enum):
    DATUM = "DATUM"
    DERIVED = "DERIVED"
    INFERENCE = "INFERENCE"
    RESEARCH = "RESEARCH"
    DECISION = "DECISION"


class Outcome(enum.Enum):
    """Three typed outcomes, and null is one of them (§3.B.2). Zero is never a stand-in."""

    VALUE = "VALUE"
    MISSING = "MISSING"  # an input is absent
    DEGENERATE = "DEGENERATE"  # inputs present, result undefined (zero denominator, empty bucket)
    EXCEPTION = "EXCEPTION"  # the producing desk raised (boundary)


@dataclass(frozen=True)
class NodeValue:
    node_id: str
    outcome: Outcome
    value: Any = None
    missing: tuple[str, ...] = ()
    computed_ns: int = 0

    @property
    def present(self) -> bool:
        return self.outcome is Outcome.VALUE


@dataclass(frozen=True)
class NodeSpec:
    node_id: str
    producer: str
    kind: Kind
    depends_on: tuple[str, ...]
    family: str | None
    fn: Callable[..., Any] | None = field(default=None, compare=False, hash=False)


class DagError(ValueError):
    """The graph is invalid. START is refused with this message; the fund does not trade."""


class NodeRegistry:
    def __init__(self) -> None:
        self._specs: dict[str, NodeSpec] = {}
        self._values: dict[str, NodeValue] = {}
        self._order: list[str] | None = None
        self.validated_hash: str | None = None

    # -- registration ------------------------------------------------------------------------

    def register(
        self,
        node_id: str,
        producer: str,
        kind: Kind,
        depends_on: Iterable[str] = (),
        family: str | None = None,
        fn: Callable[..., Any] | None = None,
    ) -> NodeSpec:
        if node_id in self._specs:
            raise DagError(f"{node_id}: already registered by {self._specs[node_id].producer}; one producer per node")
        spec = NodeSpec(node_id, producer, kind, tuple(depends_on), family, fn)
        self._specs[node_id] = spec
        self._order = None
        self.validated_hash = None
        return spec

    def node(
        self,
        node_id: str,
        producer: str,
        kind: Kind = Kind.DERIVED,
        depends_on: Iterable[str] = (),
        family: str | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Decorator form of :meth:`register` (SYSTEM_ARCHITECTURE §3.B.1)."""

        def wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.register(node_id, producer, kind, depends_on, family, fn)
            return fn

        return wrap

    @property
    def specs(self) -> Mapping[str, NodeSpec]:
        return dict(self._specs)

    # -- validation ------------------------------------------------------------------------------

    def validate(self) -> str:
        """Check the graph and return its hash. Raises DagError naming the first failing check."""
        for spec in self._specs.values():
            unknown = [d for d in spec.depends_on if d not in self._specs]
            if unknown:
                raise DagError(f"{spec.node_id}: depends on unregistered node(s) {unknown}")
            if spec.node_id in spec.depends_on:
                raise DagError(f"{spec.node_id}: depends on itself")
        self._order = self._toposort()
        self.validated_hash = self.graph_hash()
        return self.validated_hash

    def _toposort(self) -> list[str]:
        indeg = dict.fromkeys(self._specs, 0)
        children: dict[str, list[str]] = {n: [] for n in self._specs}
        for spec in self._specs.values():
            for d in spec.depends_on:
                indeg[spec.node_id] += 1
                children[d].append(spec.node_id)
        ready = sorted(n for n, k in indeg.items() if k == 0)
        order: list[str] = []
        while ready:
            n = ready.pop(0)
            order.append(n)
            for c in sorted(children[n]):
                indeg[c] -= 1
                if indeg[c] == 0:
                    ready.append(c)
            ready.sort()
        if len(order) != len(self._specs):
            cyclic = sorted(n for n, k in indeg.items() if k > 0)
            raise DagError(f"cycle among: {cyclic}")
        return order

    def graph_hash(self) -> str:
        body = [
            {"id": s.node_id, "p": s.producer, "k": s.kind.value, "d": sorted(s.depends_on), "f": s.family}
            for s in sorted(self._specs.values(), key=lambda s: s.node_id)
        ]
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()

    def assert_unchanged(self, deploy_hash: str) -> None:
        """START-time check: a hash comparison, not a traversal, when nothing changed (§3.A.2)."""
        current = self.graph_hash()
        if current != deploy_hash:
            raise DagError(f"graph changed since deploy ({deploy_hash[:12]} -> {current[:12]}); re-validate")

    # -- evaluation --------------------------------------------------------------------------------

    def set_datum(self, node_id: str, value: Any, now_ns: int) -> NodeValue:
        """Publish a DATUM. ``None`` is recorded as MISSING, never as a value."""
        outcome = Outcome.MISSING if value is None else Outcome.VALUE
        nv = NodeValue(node_id, outcome, value, (node_id,) if value is None else (), now_ns)
        self._values[node_id] = nv
        return nv

    def get(self, node_id: str) -> NodeValue | None:
        return self._values.get(node_id)

    def evaluate(self, node_id: str, now_ns: int) -> NodeValue:
        """Run one node: its function is called only when every input is present (§3.B.1)."""
        spec = self._specs[node_id]
        if spec.fn is None:
            raise DagError(f"{node_id}: has no function (a DATUM is set, not evaluated)")
        inputs = [self._values.get(d) for d in spec.depends_on]
        missing = tuple(sorted({m for d, v in zip(spec.depends_on, inputs, strict=True) for m in _missing_of(d, v)}))
        if missing:
            nv = NodeValue(node_id, Outcome.MISSING, None, missing, now_ns)
        else:
            result = spec.fn(*(v.value for v in inputs if v is not None))
            if result is None:
                nv = NodeValue(node_id, Outcome.DEGENERATE, None, (), now_ns)
            else:
                nv = NodeValue(node_id, Outcome.VALUE, result, (), now_ns)
        self._values[node_id] = nv
        return nv

    def evaluate_all(self, now_ns: int, producer: str | None = None) -> list[NodeValue]:
        if self._order is None:
            self.validate()
        assert self._order is not None
        out = []
        for nid in self._order:
            spec = self._specs[nid]
            if spec.fn is None or (producer is not None and spec.producer != producer):
                continue
            out.append(self.evaluate(nid, now_ns))
        return out

    def publish_null(self, node_id: str, outcome: Outcome, now_ns: int) -> NodeValue:
        nv = NodeValue(node_id, outcome, None, (), now_ns)
        self._values[node_id] = nv
        return nv


def _missing_of(dep: str, v: NodeValue | None) -> tuple[str, ...]:
    if v is None:
        return (dep,)
    if v.present:
        return ()
    return v.missing or (dep,)
