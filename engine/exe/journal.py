"""Journal writes — every trade event with its templated short description (Memory §4.5, §4.5B, §4.6).

Writes go to the synchronous WAL (P2 records), before the state change they describe; the writer process
flushes them to Postgres exactly once. The short description is a TEMPLATE filled with logged values —
never written by a language model — so every word traces to a number and the same event always produces
the same sentence. Refusals are not journal trades: they go to ``decision_log`` only.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

EVENTS = ("ENTRY", "STOP_SET", "STOP_MOVE", "SCALE_OUT", "EXIT")


class WalLike(Protocol):
    def append(self, table: str, row: Mapping[str, Any], ts_ns: int) -> Any: ...


def inr(x: float) -> str:
    """₹ with Indian grouping and paise: 8661.25 → ₹8,661.25."""
    neg = x < 0
    whole, frac = f"{abs(x):.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    s = ",".join([*groups, tail]) if groups else tail
    return ("−" if neg else "") + f"₹{s}.{frac}"


def pts(x: float) -> str:
    """Nifty level with grouping: 25372 → 25,372; 25372.5 → 25,372.5."""
    s = f"{x:,.1f}"
    return s[:-2] if s.endswith(".0") else s


# --- templates (§4.5B) -----------------------------------------------------------------------------


def desc_entry(strike: float, kind: str, lots: int, price: float, reason: str, auction: str | None, ecs: float,  # noqa: PLR0917
               ev_r: float, stop_u: float, stop_p: float) -> str:  # fmt: skip
    a = f"; auction {auction}" if auction else ""
    return (f"Bought {strike:g} {kind} ×{lots} at {inr(price)}. {reason.rstrip('.')}{a}; ECS {ecs:.2f}, "
            f"EV {ev_r:+.2f}R. Stop {pts(stop_u)} ({inr(stop_p)}).")  # fmt: skip


def desc_stop_set(stop_u: float, stop_p: float, binding: str) -> str:
    return f"Stop set at {pts(stop_u)} ({inr(stop_p)}); binding floor {binding}."


def desc_halve(stop_p: float, g_r: float, tcs: float, swing: float | None, swing_kind: str = "low") -> str:
    s = f", new swing {swing_kind} confirmed at {pts(swing)}" if swing is not None else ""
    return f"Stop halved to {inr(stop_p)}: {g_r:+.1f}R, TCS {tcs:.2f}{s}."


def desc_runner(trail_u: float, k: float, g_r: float) -> str:
    return f"Runner trail to Nifty {pts(trail_u)} (k {k:g} at {g_r:+.0f}R open)."


def desc_scale_out(sold: int, held: int, price: float, g_r: float) -> str:
    lot = "lot" if held - sold == 1 else "lots"
    return (f"Sold {sold} of {held} lots at {inr(price)} at {g_r:+.1f}R. Stop on the remaining {lot} unchanged; "
            "runner trail active.")  # fmt: skip


def desc_exit(lots: int, price: float, trigger_text: str, trade_r: float, gross: float, all_lots: int) -> str:  # noqa: PLR0917
    lot = "lot" if lots == 1 else "lots"
    whole = "Trade of both lots" if all_lots == 2 else f"Trade of all {all_lots} lots" if all_lots > 2 else "Trade"
    sign = "+" if gross >= 0 else ""
    return (f"Sold {lots} {lot} at {inr(price)}. {trigger_text.rstrip('.')}. {whole}: {trade_r:+.1f}R gross, "
            f"{sign}{inr(gross)} before costs.")  # fmt: skip


# --- the writer ------------------------------------------------------------------------------------


@dataclass
class Journal:
    """One per engine. ``seq`` per trade is the event order (trade_events primary key)."""

    wal: WalLike
    config_hash: str
    seqs: dict[str, int] = field(default_factory=dict)

    def _ev(self, trade_id: str, mode: str, event: str, ts: dt.datetime, desc: str, *, price: float | None = None,
            lots: int | None = None, stop: float | None = None, target: float | None = None) -> None:  # fmt: skip
        if event not in EVENTS:
            raise ValueError(event)
        if not desc:
            raise ValueError("every journal event carries a short description (§4.5B)")
        n = self.seqs.get(trade_id, 0) + 1
        self.seqs[trade_id] = n
        self.wal.append("trade_events", {"trade_id": trade_id, "mode": mode, "seq": n, "event": event,
                                         "ts": ts.isoformat(), "price": price, "lots": lots, "stop": stop,
                                         "target": target, "description": desc}, _ns(ts))  # fmt: skip

    def entry(self, trade: Mapping[str, Any], reasons: Mapping[str, Any], desc: str) -> None:
        """trade_log row (open), trade_reasons, and the ENTRY event — in that order (FK)."""
        mode = str(trade["mode"])
        if (mode == "PAPER") != (trade.get("fill_model") is not None):
            raise ValueError("PAPER rows carry fill_model; LIVE rows never do")
        ts = trade["entry_ts"]
        row = {**trade, "entry_ts": ts.isoformat(), "config_hash": self.config_hash}
        self.wal.append("trade_log", row, _ns(ts))
        self.wal.append("trade_reasons", {"trade_id": trade["trade_id"], "mode": mode, **reasons}, _ns(ts))
        self._ev(str(trade["trade_id"]), mode, "ENTRY", ts, desc, price=float(trade["entry_price"]),
                 lots=int(trade["lots"]), stop=trade.get("stop_underlying"), target=trade.get("target_t1"))  # fmt: skip

    def stop(self, trade_id: str, mode: str, ts: dt.datetime, stop_u: float, desc: str, first: bool = False) -> None:  # noqa: PLR0917
        self._ev(trade_id, mode, "STOP_SET" if first else "STOP_MOVE", ts, desc, stop=stop_u)

    def scale_out(self, trade_id: str, mode: str, ts: dt.datetime, lots: int, price: float, desc: str) -> None:  # noqa: PLR0917
        self._ev(trade_id, mode, "SCALE_OUT", ts, desc, price=price, lots=lots)

    def exit(self, trade_id: str, mode: str, ts: dt.datetime, lots: int, price: float, trigger: str,  # noqa: PLR0917
             result: Mapping[str, float | None], desc: str) -> None:  # fmt: skip
        """The EXIT event, then the close of the trade_log row (which the DB then freezes)."""
        self._ev(trade_id, mode, "EXIT", ts, desc, price=price, lots=lots)
        close = {"trade_id": trade_id, "mode": mode, "exit_ts": ts.isoformat(), "exit_price": price,
                 "exit_trigger": trigger, **result}  # fmt: skip
        self.wal.append("trade_log_close", close, _ns(ts))

    def decision(self, row: Mapping[str, Any]) -> None:
        """Every decision, refusals included (§4.6). Never a journal trade."""
        ts = row["ts"]
        self.wal.append("decision_log", {**row, "ts": ts.isoformat(), "config_hash": self.config_hash}, _ns(ts))


def _ns(ts: dt.datetime) -> int:
    return int(ts.timestamp() * 1e9)


def trade_result(fills_in: list[tuple[int, float]], fills_out: list[tuple[int, float]], lot_size: int,
                 fees: float, risk_per_lot: float) -> dict[str, float | None]:  # fmt: skip
    """Gross/net P&L and R over every fill, entry VWAP not the first fill (§7.4A.2). (lots, price) pairs."""
    q_in = sum(n for n, _ in fills_in)
    q_out = sum(n for n, _ in fills_out)
    if q_in == 0 or q_in != q_out:
        raise ValueError("a closed trade exits exactly what it entered")
    cost_in = sum(n * p for n, p in fills_in) * lot_size
    val_out = sum(n * p for n, p in fills_out) * lot_size
    gross = val_out - cost_in
    net = gross - fees
    risk = risk_per_lot * q_in
    return {"gross_pnl": round(gross, 2), "net_pnl": round(net, 2), "fees": round(fees, 2),
            "r_multiple": round(net / risk, 4) if risk > 0 else None}  # fmt: skip
