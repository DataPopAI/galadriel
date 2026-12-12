"""The locked Fyers LIVE broker (agents/live_broker.py) against a fake Fyers client: no network, no real order."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from agents.live_broker import FyersLiveBroker, live_blockers, order_tag, read_authorization
from agents.risk import Quote

NOW = dt.datetime(2026, 12, 14, 10, 0, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
SYM = "NSE:NIFTY26D1525500CE"


class FakeFyers:
    def __init__(self, fill: str = "full", place_raises: bool = False, error: dict[str, Any] | None = None) -> None:
        self.book: list[dict[str, Any]] = []
        self.pos: dict[str, int] = {}
        self.sent: list[dict[str, Any]] = []
        self.fill, self.place_raises, self.error = fill, place_raises, error

    def place_order(self, data: dict[str, Any]) -> dict[str, Any]:
        self.sent.append(data)
        oid = f"2612140000{len(self.sent):04d}"
        qty = int(data["qty"])
        filled = {"full": qty, "half": qty // 2, "none": 0}[self.fill]
        if self.error is not None:
            return self.error
        self.book.append({"id": oid, "orderTag": f"1:{data['orderTag']}", "symbol": data["symbol"], "qty": qty,
                          "filledQty": filled, "status": 2 if filled == qty else 1,
                          "tradedPrice": data["limitPrice"] if filled else 0, "message": ""})  # fmt: skip
        self.pos[data["symbol"]] = self.pos.get(data["symbol"], 0) + filled * int(data["side"])
        if self.place_raises:
            raise TimeoutError("read timed out")  # the order went in, the answer was lost
        return {"s": "ok", "code": 1101, "id": oid}

    def orderbook(self, data: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"s": "ok", "orderBook": list(self.book)}

    def positions(self) -> dict[str, Any]:
        return {"s": "ok", "netPositions": [{"symbol": k, "netQty": v, "productType": "INTRADAY"}
                                            for k, v in self.pos.items()]}  # fmt: skip


def q(bid: float = 100.0, ask: float = 100.5, age: float = 1.0) -> Quote:
    return Quote(SYM, 25500.0, "CE", bid=bid, ask=ask, ltp=100.2, age_sec=age, ask_qty5=6500)


def broker(tmp: Path, c: FakeFyers, **k: Any) -> FyersLiveBroker:
    return FyersLiveBroker(c, tmp / "live_orders.jsonl", kill_file=tmp / "KILL", sleep=lambda _s: None, **k)


def test_ioc_limit_at_the_ask_with_the_key_as_order_tag(tmp_path: Path) -> None:
    c = FakeFyers()
    o = broker(tmp_path, c, max_lots=2).place("A1", SYM, "BUY", 130, 65, q(ask=100.52), NOW)
    assert o.status == "FILLED"
    assert o.filled == 130
    sent = c.sent[0]
    assert sent["validity"] == "IOC"
    assert sent["type"] == 1
    assert sent["productType"] == "INTRADAY"
    assert sent["limitPrice"] == 100.55  # rounded up to the tick: marketable, never below the ask
    assert sent["orderTag"] == order_tag("A1")
    assert sent["orderTag"].isalnum()
    assert len(sent["orderTag"]) <= 20


def test_same_key_twice_never_sends_twice(tmp_path: Path) -> None:
    c = FakeFyers()
    b = broker(tmp_path, c)
    b.place("A1", SYM, "BUY", 65, 65, q(), NOW)
    again = b.place("A1", SYM, "BUY", 65, 65, q(), NOW)
    assert again.duplicate
    assert len(c.sent) == 1


def test_lost_answer_is_settled_from_the_order_book_not_resent(tmp_path: Path) -> None:
    c = FakeFyers(place_raises=True)
    o = broker(tmp_path, c).place("A2", SYM, "BUY", 65, 65, q(), NOW)
    assert o.status == "FILLED"  # found by its tag
    assert len(c.sent) == 1


def test_partial_ioc_and_unfilled_ioc(tmp_path: Path) -> None:
    o = broker(tmp_path, FakeFyers(fill="half"), max_lots=4).place("A3", SYM, "BUY", 260, 65, q(), NOW)
    assert o.status == "PARTIALLY_FILLED"
    assert o.filled == 130
    n = broker(tmp_path, FakeFyers(fill="none")).place("A4", SYM, "BUY", 65, 65, q(), NOW)
    assert n.status == "CANCELLED"
    assert n.filled == 0


def test_broker_rejection(tmp_path: Path) -> None:
    c = FakeFyers(error={"s": "error", "code": -50, "message": "Insufficient funds"})
    o = broker(tmp_path, c).place("A5", SYM, "BUY", 65, 65, q(), NOW)
    assert o.status == "REJECTED"
    assert "Insufficient funds" in str(o.reason)


def test_guards_stale_quote_lot_cap_kill_switch_and_naked_sell(tmp_path: Path) -> None:
    c = FakeFyers()
    b = broker(tmp_path, c, max_lots=1)
    assert b.place("B1", SYM, "BUY", 65, 65, q(age=30.0), NOW).reason == "STALE_QUOTE"
    assert "LOT_CAP" in str(b.place("B2", SYM, "BUY", 130, 65, q(), NOW).reason)
    assert b.place("B3", SYM, "SELL", 65, 65, q(), NOW).reason == "SELL_MORE_THAN_HELD"
    (tmp_path / "KILL").write_text("")
    assert b.place("B4", SYM, "BUY", 65, 65, q(), NOW).reason == "KILL_SWITCH"
    assert c.sent == []  # none of these reached the broker


def test_exit_is_allowed_under_the_kill_switch_and_positions_reconcile(tmp_path: Path) -> None:
    c = FakeFyers()
    b = broker(tmp_path, c)
    b.place("C1", SYM, "BUY", 65, 65, q(), NOW)
    assert b.positions() == {SYM: 65}
    (tmp_path / "KILL").write_text("")
    s = b.place("C1:EXIT:1", SYM, "SELL", 65, 65, q(), NOW)
    assert s.status == "FILLED"
    assert b.positions() == {}


def test_live_is_locked_until_every_gate_passes(tmp_path: Path) -> None:
    class Exe:
        LIVE_TRADING_ENABLED = False

    class Cfg:
        exe = Exe()

    auth = tmp_path / "auth.json"
    out = live_blockers(Cfg(), NOW.date(), 3, auth, env={})
    assert len(out) == 4  # trial, flag, profile, authorisation
    Exe.LIVE_TRADING_ENABLED = True
    auth.write_text(json.dumps({"authorized": True, "by": "owner", "date": "2027-01-05", "max_lots": 1}))
    out = live_blockers(Cfg(), NOW.date(), 22, auth, env={"FYERS_APP_PROFILE": "PROD"})
    assert out == ["owner LIVE authorisation not yet valid (future date or no lot cap)"]
    auth.write_text(json.dumps({"authorized": True, "by": "owner", "date": "2026-12-14", "max_lots": 1}))
    assert live_blockers(Cfg(), NOW.date(), 22, auth, env={"FYERS_APP_PROFILE": "PROD"}) == []
    auth.write_text(json.dumps({"authorized": "yes"}))
    assert read_authorization(auth) is None


def test_available_cash_from_fyers_funds(tmp_path: Path) -> None:
    c = FakeFyers()
    rows = [{"id": 1, "title": "Total Balance", "equityAmount": 90000.0},
            {"id": 10, "title": "Available Balance", "equityAmount": 41234.5}]  # fmt: skip
    c.funds = lambda: {"s": "ok", "fund_limit": rows}  # type: ignore[attr-defined]
    assert broker(tmp_path, c).available_cash() == 41234.5


def test_runner_stays_paper_while_live_is_locked(tmp_path: Path) -> None:
    from agents.runner import make_broker
    from agents.settings import Settings
    from tests.unit.test_agents import runtime

    rt = runtime(tmp_path)
    assert make_broker(rt.cfg, Settings(), tmp_path) is None  # every gate closed in this build → PAPER
    assert rt.mode == "PAPER"
