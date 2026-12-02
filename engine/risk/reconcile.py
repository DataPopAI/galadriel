"""Three-way reconciliation — internal belief vs broker positions vs broker orders (Risk §9, §7.8 F9;
Execution §6.2C.5).

The broker is the only truth. Never reconcile by adopting our own figure. LIVE only: in PAPER nothing
exists at the broker, so reconciliation is not applicable (Execution §6.2B.7.4) and returns clean.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ReconResult:
    clean: bool
    failures: tuple[str, ...]  # RECONCILIATION_FAILED causes (hard)
    unauthorised: tuple[str, ...]  # §9.3: broker positions no clearance authorised — folded in, flagged
    stop_divergence: tuple[str, ...]  # §7.8 F9 — a hard halt on its own
    detail: tuple[str, ...]


def reconcile_3way(  # noqa: PLR0917
    mode: str,
    internal: Mapping[str, int],
    broker_pos: Mapping[str, int] | None,
    broker_orders: Sequence[Mapping[str, Any]] | None,
    stops: Mapping[str, float],
    cash: tuple[float, float | None],
    realised: tuple[float, float | None],
    lot_size: int,
    cfg_risk: Any,
) -> ReconResult:
    """``internal`` / ``broker_pos``: symbol → net quantity (units). ``broker_orders``: working protective
    orders ``{symbol, qty, trigger}``. ``stops``: symbol → authoritative premium stop. ``cash`` and
    ``realised``: (internal, broker). Tolerance RECONCILE_TOLERANCE = ₹1 or 1 lot (§9.2).

    A broker read that failed (None) is itself unreconcilable — never assumed equal."""
    if mode == "PAPER":
        return ReconResult(True, (), (), (), ("PAPER: nothing exists at the broker — not applicable",))
    tol = float(cfg_risk.RECONCILE_TOLERANCE)
    fails: list[str] = []
    unauth: list[str] = []
    div: list[str] = []
    det: list[str] = []
    if broker_pos is None or broker_orders is None or cash[1] is None or realised[1] is None:
        return ReconResult(False, ("BROKER_UNREADABLE",), (), (), ("a broker read failed",))
    for sym in sorted(set(internal) | set(broker_pos)):
        i, b = int(internal.get(sym, 0)), int(broker_pos.get(sym, 0))
        if i == b:
            continue
        if i == 0 and b != 0:
            unauth.append(sym)
            det.append(f"{sym}: broker {b}, no clearance authorised it — UNAUTHORISED_POSITION")
        elif abs(i - b) >= tol * lot_size:
            fails.append(f"POSITION_MISMATCH:{sym}")
            det.append(f"{sym}: internal {i}, broker {b} (Δ {b - i})")
    prot: dict[str, int] = {}
    for o in broker_orders:
        prot[str(o["symbol"])] = prot.get(str(o["symbol"]), 0) + abs(int(o["qty"]))
        s = str(o["symbol"])
        if s in stops and abs(float(o["trigger"]) - float(stops[s])) > 1e-9:
            div.append(s)
            det.append(f"{s}: live stop {float(o['trigger']):g} ≠ authoritative {float(stops[s]):g}")
    for sym, q in broker_pos.items():
        if q != 0 and prot.get(sym, 0) != abs(int(q)):
            fails.append(f"PROTECTIVE_QTY:{sym}")
            det.append(f"{sym}: protective {prot.get(sym, 0)} ≠ position {abs(int(q))}")
    for sym, q in prot.items():
        if q and not broker_pos.get(sym):
            fails.append(f"ORPHAN_PROTECTIVE:{sym}")
            det.append(f"{sym}: protective order with no position — cancel the orphan")
    if abs(cash[0] - cash[1]) > tol:
        fails.append("CASH_MISMATCH")
        det.append(f"cash internal ₹{cash[0]:,.2f}, broker ₹{cash[1]:,.2f}")
    if abs(realised[0] - realised[1]) > tol:
        fails.append("REALISED_PNL_MISMATCH")
        det.append(f"realised internal ₹{realised[0]:,.2f}, broker ₹{realised[1]:,.2f}")
    return ReconResult(not fails and not div, tuple(fails), tuple(unauth), tuple(div), tuple(det))


@dataclass
class ReconLoop:
    """§9.2: a mismatch refuses all clearances at once; re-query once; persisting → trip the kill switch."""

    pending_requery: bool = False
    history: list[ReconResult] = field(default_factory=list)

    def step(self, r: ReconResult) -> list[str]:
        """Returns the actions: REFUSE_ALL, REQUERY, KILL_SWITCH, HALT_STOP_DIVERGENCE, FOLD_UNAUTHORISED."""
        self.history.append(r)
        acts: list[str] = []
        if r.unauthorised:
            acts.append("FOLD_UNAUTHORISED")
        if r.stop_divergence:
            acts.append("HALT_STOP_DIVERGENCE")
        if r.failures:
            acts.append("REFUSE_ALL")
            if self.pending_requery:
                acts.append("KILL_SWITCH")
                self.pending_requery = False
            else:
                acts.append("REQUERY")
                self.pending_requery = True
        else:
            self.pending_requery = False
        return acts
