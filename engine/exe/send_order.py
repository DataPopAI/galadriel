"""The single place an order leaves the system (Execution Desk §6.2B.7, §6.2B.7.4, §7.3, §7.5).

``send_order`` decides the route itself, before every call. In PAPER it records the order in the paper book
and returns **before any broker call** — a build test asserts a full PAPER session makes zero calls to any
Fyers order, smart-order, GTT, position-leg or exit endpoint. LIVE additionally refuses when
FYERS_APP_PROFILE is not PROD (TELEGRAM_SPEC §0.1) and when LIVE_TRADING_ENABLED is false, and checks the
broker's working orders for the deterministic client id before sending (§7.3).

Phase 10.4 is PAPER only: the broker is reached through an injected ``BrokerPort`` and no production port
is wired yet. Together with engine/plumbing, this is the only module allowed to import the broker SDK.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from engine.exe.orders import LIVE, PAPER, Order, route


class BrokerPort(Protocol):
    """What LIVE needs from the broker. Read-before-send is mandatory (§7.3)."""

    def working_order_ids(self) -> Sequence[str]: ...

    def place(self, order: Order) -> dict[str, Any]: ...


class LiveRefusedError(RuntimeError):
    """A LIVE route was refused at the last gate before the irreversible action."""


@dataclass
class PaperBook:
    """Working PAPER orders — filled by ``engine.exe.orders.paper_fill`` on live quotes, never sent."""

    working: dict[str, Order] = field(default_factory=dict)
    sent: list[str] = field(default_factory=list)  # every client id ever recorded (idempotency)
    log: list[dict[str, Any]] = field(default_factory=list)

    def cancel(self, client_id: str) -> bool:
        return self.working.pop(client_id, None) is not None


def send_order(  # noqa: PLR0917
    order: Order,
    group_mode: str | None,
    mode_now: str,
    paper: PaperBook,
    broker: BrokerPort | None,
    cfg: Any,
    app_profile: str | None,
) -> dict[str, Any]:
    """Route, then act. Returns ``{route, status, client_id, …}``; ``status`` DUPLICATE means the id was
    already sent and nothing was done (§7.3: a duplicate send is the most expensive bug this desk can have)."""
    r = route(order.opens_group, group_mode, mode_now)
    if r == PAPER:
        if order.client_id in paper.sent:
            return {"route": PAPER, "status": "DUPLICATE", "client_id": order.client_id}
        paper.sent.append(order.client_id)
        paper.working[order.client_id] = order
        paper.log.append({"event": "PAPER_ORDER", "client_id": order.client_id, "group_id": order.group_id,
                          "purpose": order.purpose, "kind": order.kind, "qty": order.qty, "limit": order.limit,
                          "fill_model": str(cfg.exe.PAPER_FILL_MODEL)})  # fmt: skip
        return {"route": PAPER, "status": "WORKING", "client_id": order.client_id}
    assert r == LIVE
    if app_profile != "PROD":
        raise LiveRefusedError(f"FYERS_APP_PROFILE is {app_profile!r}: only PROD may place orders (TG §0.1)")
    if not bool(cfg.exe.LIVE_TRADING_ENABLED) and order.opens_group:
        raise LiveRefusedError("LIVE_TRADING_ENABLED is false")
    if broker is None:
        raise LiveRefusedError("no broker port wired — Phase 10.4 is PAPER only")
    if order.client_id in set(broker.working_order_ids()):
        return {"route": LIVE, "status": "DUPLICATE", "client_id": order.client_id}
    resp = broker.place(order)
    return {"route": LIVE, "status": "SENT", "client_id": order.client_id, "broker": resp}
