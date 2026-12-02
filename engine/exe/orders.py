"""Orders — effective mode, idempotent ids, the paper fill model, the entry ladder, the retest path, trade
groups and the position-integrity invariants (Execution §6.2B.7, §6.2C, §7.1–§7.5, §7.4A).

Pure state machines: each ``step`` takes the market as observed and returns what to do. Nothing here can
reach the broker — ``engine.exe.send_order`` is the only module that can, and in PAPER it returns before
any broker call (§6.2B.7.4).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

PAPER, LIVE = "PAPER", "LIVE"
LIVE_STATES = frozenset({"LIVE_PROBATION", "LIVE"})


# --- §6.2B.7 effective mode -----------------------------------------------------------------------


def effective_mode(cfg_exe: Any, session_live_confirmed: bool, maturity_ready: bool, strategy_state: str,
                   ecs_calibrated: bool) -> tuple[str, tuple[str, ...]]:  # fmt: skip
    """LIVE only if every condition holds; otherwise PAPER, with the failing conditions named."""
    why: list[str] = []
    if not bool(cfg_exe.LIVE_TRADING_ENABLED):
        why.append("LIVE_TRADING_ENABLED=false")
    if not session_live_confirmed:
        why.append("SESSION_LIVE_NOT_CONFIRMED")
    if not maturity_ready:
        why.append("MATURITY_NOT_READY")
    if strategy_state not in LIVE_STATES:
        why.append(f"STRATEGY_STATE={strategy_state}")
    if not (ecs_calibrated or bool(cfg_exe.LIVE_UNCALIBRATED_ACK)):
        why.append("ECS_NOT_CALIBRATED")
    return (PAPER, tuple(why)) if why else (LIVE, ())


def route(opens_group: bool, group_mode: str | None, mode_now: str) -> str:
    """§6.2B.7: an order that OPENS a group takes ``effective_mode`` now; one that ACTS ON a group takes
    the group's mode, fixed at entry — exits are never gated by entry conditions (§9.3)."""
    if opens_group:
        return mode_now
    if group_mode not in {PAPER, LIVE}:
        raise ValueError("an order acting on a group needs that group's mode")
    return group_mode


# --- §7.3 / §7.4A.2 ids -----------------------------------------------------------------------------


def _h(*parts: object, n: int = 20) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:n]


def client_order_id(proposal_id: str, attempt: int) -> str:
    """§7.3: deterministic — the same proposal and attempt always give the same id, so a resend is caught."""
    return "G" + _h(proposal_id, attempt, n=19)


def trade_group_id(symbol: str, strategy_id: str, level_id: str, direction: str, entry_decision_ts: str) -> str:
    """§7.4A.2: one thesis, one group — set as the Fyers orderTag on every order of the group."""
    return "TG" + _h(symbol, strategy_id, level_id, direction, entry_decision_ts, n=18)


# --- quotes and the paper fill model (§6.2B.7.2, PAPER_V1) ------------------------------------------


@dataclass(frozen=True)
class Quote:
    """The traded strike's LIVE best bid/ask from the data socket — never the chain poll."""

    bid: float
    ask: float
    bid_size: int
    ask_size: int
    ts_ns: int
    tick: float = 0.05

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0


def round_tick(px: float, tick: float, up: bool | None = None) -> float:
    n = px / tick
    k = math.ceil(n - 1e-9) if up is True else math.floor(n + 1e-9) if up is False else round(n)
    return round(k * tick, 10)


@dataclass(frozen=True)
class Order:
    client_id: str
    group_id: str
    symbol: str
    side: str  # BUY | SELL
    qty: int  # units
    kind: str  # LIMIT | MARKETABLE | SL_L
    limit: float
    trigger: float | None = None
    opens_group: bool = False
    purpose: str = "ENTRY"  # ENTRY | EXIT | SCALE_OUT | PROTECTIVE | HARD_FLAT | STOP_FLATTEN


@dataclass(frozen=True)
class Fill:
    client_id: str
    qty: int
    price: float
    ts_ns: int
    mode: str
    fill_model: str


def paper_fill(o: Order, q: Quote | None, now_ns: int, cfg_exe: Any, remaining: int | None = None) -> Fill | None:
    """PAPER_V1. A limit fills only when the FAR touch reaches it (never on an LTP print), up to the displayed
    size; marketable orders pay the touch plus PAPER_SLIP_TICKS (capped at MAX_SLIP_PCT for buys); an SL-L
    triggers on bid ≤ trigger and a gap through its limit is NO fill. A stale quote is no fill this cycle."""
    if q is None or (now_ns - q.ts_ns) / 1e9 > float(cfg_exe.AGE_BROKER):
        return None
    want = o.qty if remaining is None else remaining
    if want <= 0:
        return None
    slip = int(cfg_exe.PAPER_SLIP_TICKS) * q.tick
    model = str(cfg_exe.PAPER_FILL_MODEL)
    px: float | None = None
    size = 0
    if o.kind == "LIMIT":
        if o.side == "BUY" and q.ask <= o.limit:
            px, size = o.limit, q.ask_size
        elif o.side == "SELL" and q.bid >= o.limit:
            px, size = o.limit, q.bid_size
    elif o.kind == "MARKETABLE":
        if o.side == "BUY":
            cand = q.ask + slip
            if cand <= o.limit + 1e-9:  # the order's own cap (entry_ref × (1 + MAX_SLIP_PCT))
                px, size = cand, q.ask_size
        else:
            cand = q.bid - slip
            if cand >= o.limit - 1e-9:
                px, size = max(cand, q.tick), q.bid_size
    elif o.kind == "SL_L" and o.trigger is not None and o.side == "SELL" and q.bid <= o.trigger:
        cand = max(q.bid - slip, o.limit)
        if q.bid >= o.limit:  # gapped through the limit → no fill, exactly as the live SL-L
            px, size = round_tick(cand, q.tick), q.bid_size
    if px is None or size <= 0:
        return None
    return Fill(o.client_id, min(want, size), round(px, 10), now_ns, PAPER, model)


# --- §7.1 the entry ladder --------------------------------------------------------------------------


@dataclass
class EntryLadder:
    """LIMIT at mid → reprice once (mid + REPRICE_TICKS) at REPRICE_SEC → MARKETABLE capped at
    entry_ref × (1 + MAX_SLIP_PCT) at MARKETABLE_SEC → cancel at ENTRY_ABORT_SEC (ENTRY_ABANDONED). Moving
    CHASE_ABORT_PTS against the underlying reference before a fill cancels at once (§7.2). Never a bare
    market order."""

    proposal_id: str
    group_id: str
    symbol: str
    lots: int
    lot_size: int
    entry_ref: float  # premium mid at decision
    underlying_ref: float
    direction: str  # CE (wants underlying up) | PE (wants it down)
    started_ns: int
    attempt: int = 0
    stage: str = "NEW"  # NEW | MID | REPRICED | MARKETABLE | DONE | ABANDONED
    filled: int = 0
    fills: list[Fill] = field(default_factory=list)
    outcome: str | None = None

    @property
    def target_qty(self) -> int:
        return self.lots * self.lot_size

    def _order(self, kind: str, limit: float) -> Order:
        self.attempt += 1
        return Order(client_order_id(self.proposal_id, self.attempt), self.group_id, self.symbol, "BUY",
                     self.target_qty - self.filled, kind, limit, opens_group=self.filled == 0)  # fmt: skip

    def step(self, q: Quote, underlying: float, now_ns: int, cfg_exe: Any) -> tuple[str, Order | None]:
        """Returns (action, order): PLACE / REPLACE / CANCEL / HOLD / DONE."""
        if self.stage in {"DONE", "ABANDONED"}:
            return "DONE", None
        el = (now_ns - self.started_ns) / 1e9
        against = (self.underlying_ref - underlying) if self.direction == "CE" else (underlying - self.underlying_ref)
        if self.filled == 0 and against >= float(cfg_exe.CHASE_ABORT_PTS):
            self.stage, self.outcome = "ABANDONED", "CHASE_ABORT"
            return "CANCEL", None
        if el >= float(cfg_exe.ENTRY_ABORT_SEC):
            self.stage = "ABANDONED" if self.filled == 0 else "DONE"
            self.outcome = "ENTRY_ABANDONED" if self.filled == 0 else "PARTIAL_ACCEPTED"
            return "CANCEL", None
        if self.stage == "NEW":
            self.stage = "MID"
            return "PLACE", self._order("LIMIT", round_tick(q.mid, q.tick))
        if self.stage == "MID" and el >= float(cfg_exe.REPRICE_SEC):
            self.stage = "REPRICED"
            px = round_tick(q.mid + int(cfg_exe.REPRICE_TICKS) * q.tick, q.tick, up=True)
            return "REPLACE", self._order("LIMIT", px)
        if self.stage == "REPRICED" and el >= float(cfg_exe.MARKETABLE_SEC):
            self.stage = "MARKETABLE"
            cap = round_tick(self.entry_ref * (1.0 + float(cfg_exe.MAX_SLIP_PCT)), q.tick, up=False)
            return "REPLACE", self._order("MARKETABLE", cap)
        return "HOLD", None

    def on_fill(self, f: Fill) -> None:
        self.fills.append(f)
        self.filled += f.qty
        if self.filled >= self.target_qty:
            self.stage, self.outcome = "DONE", "FILLED"

    def thin_fill(self, cfg_exe: Any) -> bool:
        """§7.4: below MIN_FILL_PCT of the approved quantity → re-evaluate the thesis."""
        return 0 < self.filled < float(cfg_exe.MIN_FILL_PCT) * self.target_qty


# --- §7.1E IMMEDIATE or RETEST -----------------------------------------------------------------------


def entry_path(  # noqa: PLR0917
    signal: str,
    level_dist_pts: float | None,
    tcs: float | None,
    room_pts: float | None,
    trend_continuation: bool,
    now: dt.time,
    flat_start: dt.time,
    cfg: Any,
) -> tuple[str, str]:
    """§7.1E.1. RETEST only when all three hold (absorption/level_defence, level within RETEST_MAX_DIST_PTS,
    TCS ≥ TCS_HOLD); IMMEDIATE otherwise, and always when the retest could only fill inside the flattening
    window (§7.1E.3)."""
    e = cfg.exe
    if not bool(e.ENTRY_TIMING_ENABLED):
        return "IMMEDIATE", "ENTRY_TIMING_DISABLED"
    if signal in {"sweep", "break"} or trend_continuation:
        return "IMMEDIATE", f"signal {signal}" if not trend_continuation else "trend continuation"
    if room_pts is not None and room_pts < float(cfg.opt.MIN_ROOM_PTS):
        return "IMMEDIATE", "room tight"
    near = level_dist_pts is not None and level_dist_pts <= float(e.RETEST_MAX_DIST_PTS)
    developing = tcs is not None and tcs >= float(e.TCS_HOLD)
    ok = signal in {"absorption", "level_defence"} and near and developing
    if not ok:
        return "IMMEDIATE", "retest conditions not all met"
    d = dt.date(2000, 1, 1)
    latest = (dt.datetime.combine(d, now) + dt.timedelta(minutes=float(e.RETEST_WAIT_MIN) +
                                                         float(e.MIN_TIME_STOP_MIN))).time()  # fmt: skip
    if latest >= flat_start:
        return "IMMEDIATE", "RETEST_REFUSED_FLAT_WINDOW"
    return "RETEST", "absorption/level_defence near level with TCS ≥ TCS_HOLD"


@dataclass
class RetestWait:
    """§7.1E.2: NO order at the broker while waiting; the thesis is re-checked every cycle."""

    level: float
    started_ns: int

    def step(  # noqa: PLR0917
        self,
        price: float,
        ecs_ok: bool,
        gate_ok: bool,
        level_broken: bool,
        now_ns: int,
        tick_pts: float,
        cfg_exe: Any,
    ) -> str:
        if not ecs_ok or not gate_ok or level_broken:
            return "RETEST_ABANDONED"
        if abs(price - self.level) <= int(cfg_exe.RETEST_TOUCH_TICKS) * tick_pts + 1e-9:
            return "GO"
        if (now_ns - self.started_ns) / 60e9 >= float(cfg_exe.RETEST_WAIT_MIN):
            return "RETEST_EXPIRED"
        return "WAIT"


# --- §7.4A trade groups ----------------------------------------------------------------------------


@dataclass
class TradeGroup:
    group_id: str
    mode: str  # immutable after creation
    symbol: str
    strategy_id: str
    level_id: str
    direction: str  # CE | PE
    intended_lots: int
    lot_size: int
    stop_underlying: float
    stop_premium: float  # authoritative (Risk §7.8 F9)
    fills: list[Fill] = field(default_factory=list)
    exited_qty: int = 0
    protective: dict[str, int] = field(default_factory=dict)  # protective client_id → qty

    def __setattr__(self, k: str, v: Any) -> None:
        if k == "mode" and "mode" in self.__dict__ and self.__dict__["mode"] != v:
            raise AttributeError("a trade group's mode is immutable (Execution §6.2B.7)")
        super().__setattr__(k, v)

    @property
    def filled_qty(self) -> int:
        return sum(f.qty for f in self.fills)

    @property
    def open_qty(self) -> int:
        return self.filled_qty - self.exited_qty

    @property
    def vwap_entry(self) -> float | None:
        """Volume-weighted over every fill — never the first fill's price (§7.4A.2)."""
        q = self.filled_qty
        return sum(f.qty * f.price for f in self.fills) / q if q else None

    def add_fill(self, f: Fill) -> None:
        if f.mode != self.mode:
            raise ValueError(f"{f.mode} fill on a {self.mode} group")
        self.fills.append(f)

    def resync_protective(self, client_id: str) -> dict[str, int]:
        """§6.2C.1: after ANY quantity change one aggregate protective order carries exactly the open qty."""
        self.protective = {client_id: self.open_qty} if self.open_qty > 0 else {}
        return self.protective


def protective_cascade(g: TradeGroup, leg_filled: str, qty: int) -> dict[str, Any]:
    """§7.4A.4: any protective-leg fill kills the thesis for the WHOLE group — market-exit the rest now and
    cancel every other leg. Not owner-disableable."""
    g.exited_qty += qty
    cancel = [k for k in g.protective if k != leg_filled]
    rest = g.open_qty
    g.protective = {}
    return {"exit_qty": rest, "cancel": cancel, "log": "PROTECTIVE_PARTIAL_CASCADE" if rest > 0 else None}


# --- §6.2C integrity invariants --------------------------------------------------------------------


def integrity_check(groups: Sequence[TradeGroup], positions: Mapping[str, int] | None = None) -> list[str]:
    """Every publish cycle. Any returned item is a HARD HALT cause (§6.2C). ``positions`` is the broker's
    for LIVE groups; PAPER groups are checked against themselves (the paper ledger)."""
    out: list[str] = []
    seen: dict[tuple[str, str], str] = {}
    directions = {g.direction for g in groups if g.open_qty > 0}
    if len(directions) > 1:
        out.append("OPPOSITE_SIDE_POSITION")
    for g in groups:
        if g.open_qty < 0:
            out.append(f"NET_SHORT:{g.group_id}")
        if g.open_qty > 0 and sum(g.protective.values()) != g.open_qty:
            out.append(f"PROTECTIVE_QTY:{g.group_id}:{sum(g.protective.values())}!={g.open_qty}")
        if g.open_qty == 0 and g.protective:
            out.append(f"ORPHAN_PROTECTIVE:{g.group_id}")
        if g.open_qty > 0:
            key = (g.direction, g.level_id)
            if key in seen:
                out.append(f"DUPLICATE_LEVEL:{g.direction}:{g.level_id}")
            seen[key] = g.group_id
    if positions is not None:
        held: dict[str, int] = {}
        for g in groups:
            if g.mode == LIVE:
                held[g.symbol] = held.get(g.symbol, 0) + g.open_qty
        for sym in sorted(set(held) | set(positions)):
            if held.get(sym, 0) != positions.get(sym, 0):
                out.append(f"POSITION_MISMATCH:{sym}")
    return out


def level_occupied(groups: Sequence[TradeGroup], direction: str, level_id: str) -> bool:
    """§6.2C.4: a second strategy on an occupied (direction, level) is CONFLUENCE_OBSERVED, not sized."""
    return any(g.open_qty > 0 and g.direction == direction and g.level_id == level_id for g in groups)


# --- §7.5 rejects, §7.6 slippage ---------------------------------------------------------------------


def classify_reject(message: str) -> tuple[str, str]:
    """Classify and act, never blind-retry."""
    m = message.lower()
    if any(k in m for k in ("margin", "fund", "insufficient")):
        return "FUNDS", "report to Risk — its capital view is wrong (reconciliation failure)"
    if any(k in m for k in ("price", "band", "circuit", "tick")):
        return "PRICE", "reprice once within the cap, then abandon"
    if any(k in m for k in ("session", "market closed", "instrument", "symbol", "expired")):
        return "SESSION", "abandon; flag the Options Desk's expiry or symbol selection"
    return "UNKNOWN", "query the broker for order state before any retry — never resend"


def slippage(fill_price: float, decision_price: float, qty: int, risk_rupees: float | None) -> dict[str, float | None]:
    rupees = abs(fill_price - decision_price) * qty
    return {"rupees": rupees, "r": rupees / risk_rupees if risk_rupees else None}
