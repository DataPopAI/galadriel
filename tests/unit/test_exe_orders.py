"""Phase 10.4 — orders, PAPER only (Execution §6.2B.7, §6.2C, §7.1–§7.5, §7.4A)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

import pytest

from engine.exe import orders as o
from engine.exe.send_order import LiveRefusedError, PaperBook, send_order
from shared.config import startup

CFG = startup()
E = CFG.exe
S = 1_000_000_000  # ns per second
T0 = 1_796_000_000 * S


def q(bid: float, ask: float, size: int = 650, t: int = T0) -> o.Quote:
    return o.Quote(bid, ask, size, size, t)


def test_effective_mode_is_paper_unless_every_condition_holds() -> None:
    mode, why = o.effective_mode(E, True, True, "LIVE", True)
    assert mode == "PAPER"
    assert "LIVE_TRADING_ENABLED=false" in why
    on = E.model_copy(update={"LIVE_TRADING_ENABLED": True})
    assert o.effective_mode(on, True, True, "LIVE_PROBATION", True) == ("LIVE", ())
    assert o.effective_mode(on, True, True, "PAPER", True)[0] == "PAPER"
    assert o.effective_mode(on, False, True, "LIVE", True)[0] == "PAPER"
    assert o.effective_mode(on, True, True, "LIVE", False)[0] == "PAPER"


def test_route_exits_follow_the_group_never_the_switch() -> None:
    assert o.route(True, None, "PAPER") == "PAPER"
    assert o.route(False, "LIVE", "PAPER") == "LIVE"
    with pytest.raises(ValueError, match="group's mode"):
        o.route(False, None, "PAPER")


def test_ids_are_deterministic() -> None:
    assert o.client_order_id("p1", 1) == o.client_order_id("p1", 1)
    assert o.client_order_id("p1", 1) != o.client_order_id("p1", 2)
    assert o.trade_group_id("S", "s1", "L1", "CE", "t") == o.trade_group_id("S", "s1", "L1", "CE", "t")


# --- PAPER_V1 ------------------------------------------------------------------------------------


def _ord(kind: str, side: str, limit: float, trigger: float | None = None, qty: int = 130) -> o.Order:
    return o.Order("c1", "g1", "SYM", side, qty, kind, limit, trigger)


def test_paper_limit_fills_only_when_far_touch_reaches() -> None:
    assert o.paper_fill(_ord("LIMIT", "BUY", 150.0), q(149.5, 150.5), T0, E) is None  # mid, ask above
    f = o.paper_fill(_ord("LIMIT", "BUY", 150.0), q(149.0, 150.0, size=65), T0, E)
    assert f is not None
    assert (f.price, f.qty, f.mode, f.fill_model) == (150.0, 65, "PAPER", "PAPER_V1")  # up to displayed size


def test_paper_marketable_pays_touch_plus_tick_and_respects_cap() -> None:
    f = o.paper_fill(_ord("MARKETABLE", "BUY", 151.0), q(150.0, 150.5), T0, E)
    assert f is not None
    assert f.price == pytest.approx(150.55)
    assert o.paper_fill(_ord("MARKETABLE", "BUY", 150.5), q(150.0, 150.5), T0, E) is None  # cap below ask+tick


def test_paper_sl_l_gap_through_limit_is_no_fill() -> None:
    sl = _ord("SL_L", "SELL", 95.0, trigger=100.0)
    assert o.paper_fill(sl, q(101.0, 101.5), T0, E) is None  # not triggered
    f = o.paper_fill(sl, q(99.0, 99.5), T0, E)
    assert f is not None
    assert f.price == pytest.approx(98.95)
    assert o.paper_fill(sl, q(94.0, 94.5), T0, E) is None  # gapped through the limit


def test_paper_stale_quote_is_no_fill() -> None:
    stale = q(149.0, 150.0, t=T0 - 6 * S)
    assert o.paper_fill(_ord("LIMIT", "BUY", 150.0), stale, T0, E) is None


# --- §7.1 ladder ---------------------------------------------------------------------------------


def _ladder() -> o.EntryLadder:
    return o.EntryLadder("p1", "g1", "SYM", 2, 65, 150.0, 25800.0, "CE", T0)


def test_entry_ladder_sequence_and_abort() -> None:
    lad = _ladder()
    quote = q(149.5, 150.5)
    act, od = lad.step(quote, 25800.0, T0, E)
    assert act == "PLACE"
    assert od is not None
    assert (od.kind, od.limit, od.qty, od.opens_group) == ("LIMIT", 150.0, 130, True)
    assert lad.step(quote, 25800.0, T0 + 1 * S, E) == ("HOLD", None)
    act, od = lad.step(quote, 25800.0, T0 + 3 * S, E)
    assert act == "REPLACE"
    assert od is not None
    assert od.limit == pytest.approx(150.05)
    act, od = lad.step(quote, 25800.0, T0 + 6 * S, E)
    assert od is not None
    assert (act, od.kind) == ("REPLACE", "MARKETABLE")
    assert od.limit == pytest.approx(150.75)  # 150 × 1.005
    assert lad.step(quote, 25800.0, T0 + 10 * S, E) == ("CANCEL", None)
    assert lad.outcome == "ENTRY_ABANDONED"
    ids = {o.client_order_id("p1", i) for i in (1, 2, 3)}
    assert len(ids) == 3


def test_never_chase() -> None:
    lad = _ladder()
    lad.step(q(149.5, 150.5), 25800.0, T0, E)
    assert lad.step(q(149.5, 150.5), 25792.0, T0 + S, E) == ("CANCEL", None)
    assert lad.outcome == "CHASE_ABORT"


def test_partial_fill_accepted_and_thin_flagged() -> None:
    lad = o.EntryLadder("p1", "g1", "SYM", 4, 65, 150.0, 25800.0, "CE", T0)
    lad.step(q(149.5, 150.5), 25800.0, T0, E)
    lad.on_fill(o.Fill("x", 65, 150.0, T0, "PAPER", "PAPER_V1"))
    assert lad.thin_fill(E)
    assert lad.step(q(149.5, 150.5), 25800.0, T0 + 10 * S, E) == ("CANCEL", None)
    assert lad.outcome == "PARTIAL_ACCEPTED"


# --- §7.1E retest --------------------------------------------------------------------------------


def test_entry_path() -> None:
    t = dt.time
    fs = t(15, 23)
    assert o.entry_path("absorption", 10, 0.6, 40, False, t(11, 0), fs, CFG)[0] == "RETEST"
    assert o.entry_path("sweep", 10, 0.6, 40, False, t(11, 0), fs, CFG)[0] == "IMMEDIATE"
    assert o.entry_path("absorption", 20, 0.6, 40, False, t(11, 0), fs, CFG)[0] == "IMMEDIATE"
    assert o.entry_path("absorption", 10, 0.6, 10, False, t(11, 0), fs, CFG)[0] == "IMMEDIATE"
    assert o.entry_path("absorption", 10, 0.6, 40, False, t(14, 58), fs, CFG) == (
        "IMMEDIATE",
        "RETEST_REFUSED_FLAT_WINDOW",
    )


def test_retest_wait_never_rests_and_rechecks_thesis() -> None:
    w = o.RetestWait(25800.0, T0)
    assert w.step(25805.0, True, True, False, T0 + 60 * S, 0.05, E) == "WAIT"
    assert w.step(25805.0, False, True, False, T0 + 60 * S, 0.05, E) == "RETEST_ABANDONED"
    assert w.step(25800.04, True, True, False, T0 + 60 * S, 0.05, E) == "GO"
    assert w.step(25805.0, True, True, False, T0 + 600 * S, 0.05, E) == "RETEST_EXPIRED"


# --- §7.4A groups, §6.2C integrity ----------------------------------------------------------------


def _group(mode: str = "PAPER", level: str = "L1", direction: str = "CE") -> o.TradeGroup:
    return o.TradeGroup("g1", mode, "SYM", "s1", level, direction, 10, 65, 25770.0, 120.0)


def test_group_vwap_mode_immutable_and_resync() -> None:
    g = _group()
    for qty, px in ((390, 150.0), (195, 151.0), (65, 152.0)):
        g.add_fill(o.Fill("e", qty, px, T0, "PAPER", "PAPER_V1"))
    assert g.vwap_entry == pytest.approx((390 * 150 + 195 * 151 + 65 * 152) / 650)
    with pytest.raises(AttributeError, match="immutable"):
        g.mode = "LIVE"
    with pytest.raises(ValueError, match="LIVE fill"):
        g.add_fill(o.Fill("e", 65, 150.0, T0, "LIVE", "BROKER"))
    g.resync_protective("sl1")
    assert o.integrity_check([g]) == []
    g.exited_qty = 130  # a scale-out with a stale stop is the F1 bug
    assert any(x.startswith("PROTECTIVE_QTY") for x in o.integrity_check([g]))
    g.resync_protective("sl2")
    assert o.integrity_check([g]) == []


def test_protective_cascade_exits_whole_group() -> None:
    g = _group()
    g.add_fill(o.Fill("e", 650, 150.0, T0, "PAPER", "PAPER_V1"))
    g.protective = {"a": 390, "b": 195, "c": 65}
    act = o.protective_cascade(g, "a", 390)
    assert act == {"exit_qty": 260, "cancel": ["b", "c"], "log": "PROTECTIVE_PARTIAL_CASCADE"}


def test_integrity_invariants() -> None:
    a, b = _group(level="L1"), _group(level="L1")
    for g in (a, b):
        g.add_fill(o.Fill("e", 65, 150.0, T0, "PAPER", "PAPER_V1"))
        g.resync_protective("s")
    assert "DUPLICATE_LEVEL:CE:L1" in o.integrity_check([a, b])
    assert o.level_occupied([a], "CE", "L1")
    p = _group(level="L2", direction="PE")
    p.add_fill(o.Fill("e", 65, 150.0, T0, "PAPER", "PAPER_V1"))
    p.resync_protective("s")
    assert "OPPOSITE_SIDE_POSITION" in o.integrity_check([a, p])
    orphan = _group(level="L3")
    orphan.protective = {"s": 65}
    assert "ORPHAN_PROTECTIVE:g1" in o.integrity_check([orphan])


def test_classify_reject() -> None:
    assert o.classify_reject("Insufficient funds")[0] == "FUNDS"
    assert o.classify_reject("Price outside circuit band")[0] == "PRICE"
    assert o.classify_reject("connection reset")[0] == "UNKNOWN"


# --- send_order: PAPER never touches the broker -----------------------------------------------------


class RecordingBroker:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def working_order_ids(self) -> Sequence[str]:
        self.calls.append("working_order_ids")
        return []

    def place(self, order: o.Order) -> dict[str, Any]:
        self.calls.append("place")
        return {"id": "B1"}


def test_paper_session_makes_zero_broker_calls() -> None:
    """Build test (§6.2B.7.4): a full PAPER entry → protective → scale-out → exit makes NO broker call."""
    broker = RecordingBroker()
    book = PaperBook()
    lad = _ladder()
    quote = q(149.0, 150.0)
    _, od = lad.step(quote, 25800.0, T0, E)
    assert od is not None
    assert send_order(od, None, "PAPER", book, broker, CFG, "PROD")["status"] == "WORKING"
    assert send_order(od, None, "PAPER", book, broker, CFG, "PROD")["status"] == "DUPLICATE"
    assert o.paper_fill(od, quote, T0, E) is None  # limit at the 149.5 mid: ask 150 has not reached it
    f = o.paper_fill(od, q(149.0, 149.5, t=T0 + S), T0 + S, E)
    assert f is not None
    g = _group()
    g.add_fill(f)
    for purpose, side, kind in (
        ("PROTECTIVE", "SELL", "SL_L"),
        ("SCALE_OUT", "SELL", "LIMIT"),
        ("EXIT", "SELL", "MARKETABLE"),
    ):
        x = o.Order(o.client_order_id("p1", 10 + len(book.sent)), g.group_id, "SYM", side, 65, kind, 140.0, 141.0,
                    purpose=purpose)  # fmt: skip
        assert send_order(x, g.mode, "LIVE", book, broker, CFG, "PROD")["route"] == "PAPER"  # group mode wins
    assert broker.calls == []
    assert len(book.log) == 4


def test_live_route_refused_in_this_build() -> None:
    od = o.Order("c9", "g9", "SYM", "BUY", 65, "LIMIT", 150.0, opens_group=True)
    with pytest.raises(LiveRefusedError, match="PROD"):
        send_order(od, None, "LIVE", PaperBook(), RecordingBroker(), CFG, "DEV")
    with pytest.raises(LiveRefusedError, match="LIVE_TRADING_ENABLED"):
        send_order(od, None, "LIVE", PaperBook(), RecordingBroker(), CFG, "PROD")
    cfg_on = SimpleNamespace(exe=E.model_copy(update={"LIVE_TRADING_ENABLED": True}))
    with pytest.raises(LiveRefusedError, match="PAPER only"):
        send_order(od, None, "LIVE", PaperBook(), None, cfg_on, "PROD")
    b = RecordingBroker()
    assert send_order(od, None, "LIVE", PaperBook(), b, cfg_on, "PROD")["status"] == "SENT"
    assert b.calls == ["working_order_ids", "place"]  # read-before-send (§7.3)
