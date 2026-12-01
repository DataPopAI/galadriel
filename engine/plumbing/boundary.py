"""Desk exception boundary (BUILD_PLAN 4.6; SYSTEM_ARCHITECTURE §3.B.4).

A desk that throws becomes a desk that is missing: its nodes publish null with reason EXCEPTION,
the desk is marked DEGRADED with the traceback on the health panel, and the loop continues. An
exception in the Indicators Desk must never stop the Orderbook Desk reading the socket.

The feed client and the execution gateway are the two exceptions to the rule: an unhandled
error in either escalates to HARD_HALT, because neither can be degraded and still be correct.
"""

from __future__ import annotations

import enum
import logging
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field

from engine.plumbing.nodes import NodeRegistry, NodeValue, Outcome

__all__ = ["DeskBoundary", "DeskHealth", "DeskState", "HardHaltError"]

log = logging.getLogger("galadriel.boundary")

NEVER_DEGRADE = frozenset({"feed", "execution_gateway"})


class DeskState(enum.Enum):
    OK = "OK"
    DEGRADED = "DEGRADED"


class HardHaltError(RuntimeError):
    """The feed client or execution gateway failed: flatten and stop (§3.B.4)."""


@dataclass
class DeskHealth:
    state: DeskState = DeskState.OK
    exceptions: int = 0
    last_error: str | None = None
    last_traceback: str | None = field(default=None, repr=False)


class DeskBoundary:
    def __init__(self, registry: NodeRegistry) -> None:
        self.registry = registry
        self.health: dict[str, DeskHealth] = {}

    def run(self, desk: str, now_ns: int, compute: Callable[[], object] | None = None) -> list[NodeValue]:
        """Recompute one desk's nodes inside the boundary. Returns the values published."""
        h = self.health.setdefault(desk, DeskHealth())
        try:
            if compute is not None:
                compute()
            out = self.registry.evaluate_all(now_ns, producer=desk)
        except Exception as exc:
            tb = traceback.format_exc()
            if desk in NEVER_DEGRADE:
                raise HardHaltError(f"{desk}: {exc!r}") from exc
            h.state = DeskState.DEGRADED
            h.exceptions += 1
            h.last_error = repr(exc)
            h.last_traceback = tb
            log.error("desk %s DEGRADED: %r\n%s", desk, exc, tb)
            return [
                self.registry.publish_null(nid, Outcome.EXCEPTION, now_ns)
                for nid, spec in self.registry.specs.items()
                if spec.producer == desk and spec.fn is not None
            ]
        h.state = DeskState.OK
        return out
