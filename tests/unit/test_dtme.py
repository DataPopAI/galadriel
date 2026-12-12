# ruff: noqa: E501, PLR0917
"""Dynamic Trade Management Engine (owner brief 2026-12-12 09:12, §15 tests 1–15)."""

from __future__ import annotations

import copy
import datetime as dt
import threading
from pathlib import Path
from typing import Any

import pytest

from agents.broker import Order
from engine.plumbing.clock import IST
from engine.strat.dtme import (
    DEFAULTS,
    confirmed_swings,
    continuation,
    decide,
    merge_config,
    new_dtme_state,
    structural_trail,
)
from engine.strat.position_rules import new_position_state

NOW = dt.datetime(2026, 12, 14, 11, 30, 0, tzinfo=IST)
HF = dt.time(15, 15)
CFG = merge_config(None)
ATR = 8.0


def bars(
    path: list[float], delta: float = 300.0, vol: float = 1000.0, start: dt.datetime | None = None
) -> list[dict[str, Any]]:
    """1-min bars whose closes follow ``path``; each bar spans ±2 pts around its open / close."""
    t0 = start or NOW - dt.timedelta(minutes=len(path) + 1)
    out, prev = [], path[0]
    for i, c in enumerate(path):
        o = prev
        out.append({"t": (t0 + dt.timedelta(minutes=i)).isoformat(), "o": o, "h": max(o, c) + 2, "l": min(o, c) - 2,
                    "c": c, "v": vol, "delta": delta if c >= o else -delta, "forming": False})  # fmt: skip
        prev = c
    return out


# an uptrend with confirmed swings: rise, pull back (higher low), rise through the prior high
UP = [25500, 25506, 25512, 25518, 25524, 25520, 25515, 25512, 25516, 25522, 25530, 25536, 25531, 25527, 25524,
      25529, 25536, 25544, 25552, 25560]  # fmt: skip
DOWN = [2 * 25530 - x for x in UP]


def view(path: list[float], *, fi: float = 0.6, buy_x: float = 900, sell_x: float = 200, i5: float = 0.2,
         slope: float = 4.0, div: str | None = None, lean_pe: float = 1e4, lean_ce: float = -1e4,
         reports: bool = False, delta: float = 300.0, vah: float = 25510.0, val: float = 25450.0,
         ltp_ce: float = 5.0) -> dict[str, Any]:  # fmt: skip
    last = path[-1]
    rows = [{"strike": 25500 + 50 * j, "type": t, "ltp": 100, "ltp_ch": ltp_ce if t == "CE" else -ltp_ce,
             "oi_change": lean_ce if t == "CE" else lean_pe, "oi": 1e6} for j in (-1, 0, 1) for t in ("CE", "PE")]  # fmt: skip
    return {
        "live": {"price": last},
        "bars": bars(path, delta),
        "orderbook": {
            "last_price": last,
            "data_state": "LIVE",
            "imbalance": {"flow_FI_60s": fi, "I5": i5},
            "cvd": {"slope": slope, "divergence": div, "quality": "OK"},
            "per_row": [
                {"price": last + 1, "side": "ASK", "executed": buy_x, "resting_lots": 50},
                {"price": last - 1, "side": "BID", "executed": sell_x, "resting_lots": 50},
            ],
            "absorption": [],
        },
        "indicators": {"poc": 25515.0, "vah": 25540.0, "val": 25490.0},
        "previous": [{"vah": vah, "val": val, "poc": 25480.0}],
        "ind_live": {"vwap": {"value": 25520.0, "slope": 0.2}},
        "options": {"desk": {"atm_strike": 25500, "iv_atm": 14.0}, "rows": rows},
    }


def mgmt(
    side: str = "CE", entry: float = 25530.0, stop: float = 25480.0, t1: float = 60.0, lots: int = 4
) -> dict[str, Any]:
    return new_position_state(side, entry, stop, t1, None, lots, "sweep_reversal", 2.0, 40.0)


def run(side: str, v: dict[str, Any], m: dict[str, Any], ds: dict[str, Any], *, lots: int = 4, n: int = 1,
        reports: dict[str, Any] | None = None, now: dt.datetime = NOW, bid: float = 120.0, **kw: Any) -> Any:  # fmt: skip
    fut = float(v["live"]["price"])
    for _ in range(n):
        continuation(side, v, m, ds, CFG, now, ATR, reports, bid, fut, 0.5)
    return decide(m, ds, CFG, side=side, fut=fut, bid=bid, atr=ATR, now=now, hard_flat=HF, lots=lots,
                  opened=now - dt.timedelta(minutes=30), view=v, **kw)  # fmt: skip


def rep(
    direction: str, conf: float, now: dt.datetime = NOW, status: str = "SUCCESS", ttl: float = 120
) -> dict[str, Any]:
    return {"direction": direction, "confidence": conf, "status": status,
            "valid_until": (now + dt.timedelta(seconds=ttl)).isoformat()}  # fmt: skip


def test_swings_are_confirmed_without_look_ahead() -> None:
    b = bars(UP)
    highs, lows = confirmed_swings(b, 3)
    assert highs
    assert lows
    # the last 3 bars can confirm nothing: the rising tail has no confirmed swing high yet
    assert all(h[0] < b[-3]["t"] for h in highs)
    assert confirmed_swings(b[:5], 3) == ([], [])


def test_1_long_breakout_with_volume_delta_and_flow_holds() -> None:
    v, m = view(UP), mgmt(entry=25540.0)
    ds = new_dtme_state(25540.0, v, 110.0)
    d = run("CE", v, m, ds)
    assert ds["band"] in ("CONTINUATION", "STRONG_CONTINUATION"), ds
    assert d.kind in ("HOLD", "PROTECT")
    assert ds["components"]["structure"]["score"] > 0


def test_2_indicators_neutral_but_structure_bullish_holds() -> None:
    v, m = view(UP), mgmt(entry=25540.0)
    ds = new_dtme_state(25540.0, v, 110.0)
    d = run("CE", v, m, ds, reports={"indicators": rep("NEUTRAL", 0), "orderbook": rep("LONG", 70)})
    assert d.kind in ("HOLD", "PROTECT")
    assert ds["band"] in ("CONTINUATION", "STRONG_CONTINUATION", "NEUTRAL")


def test_3_opposing_pending_orders_with_strong_executed_buying_holds() -> None:
    v, m = view(UP, i5=-0.95), mgmt(entry=25540.0)  # the book leans hard against; executions do not
    ds = new_dtme_state(25540.0, v, 110.0)
    d = run("CE", v, m, ds)
    assert d.kind in ("HOLD", "PROTECT")
    assert ds["components"]["orderflow"]["score"] > 25


def test_4_delta_divergence_with_intact_structure_is_a_warning_not_a_close() -> None:
    v, m = view(UP, div="BEARISH"), mgmt(entry=25540.0)
    ds = new_dtme_state(25540.0, v, 110.0)
    d = run("CE", v, m, ds, n=3)
    assert "DELTA_DIVERGENCE" in ds["warnings"]
    assert d.kind != "CLOSE"
    assert any(e["event"] == "EXIT_WARNING" for e in ds["events"]) or ds["warnings"]


def _breakdown() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    # up, a confirmed higher low at ~25510, then a hard break below it on selling
    path = [*UP[:12], 25530, 25522, 25514, 25508, 25500, 25494, 25488, 25482, 25476, 25470]
    v = view(path, fi=-0.7, buy_x=100, sell_x=1200, i5=-0.4, slope=-5.0, lean_pe=1e4, lean_ce=1e4, delta=400,
             vah=25560.0, val=25500.0, ltp_ce=-5.0)  # fmt: skip
    m = mgmt(entry=25530.0, stop=25400.0)  # the approved stop is far below: the structure decides first
    return v, m, new_dtme_state(25530.0, v, 110.0)


def test_5_structural_breakdown_with_selling_and_negative_delta_is_a_close_after_confirmation() -> None:
    v, m, ds = _breakdown()
    first = run("CE", v, m, ds, n=1, bid=85.0)
    assert first.kind != "CLOSE"  # hysteresis: one evaluation is not enough
    d = run("CE", v, m, ds, n=1, bid=85.0)
    assert ds["structure"] == "REVERSING"
    assert ds["band"] == "REVERSAL", ds["score"]
    assert d.kind == "CLOSE"
    assert d.reason == "STRUCTURAL_INVALIDATION"
    assert {"STRUCTURE_BROKEN", "EXECUTED_FLOW_AGAINST", "DELTA_AGAINST"} <= set(d.triggered)


def test_6_short_breakdown_with_selling_holds() -> None:
    v = view(DOWN, fi=-0.6, buy_x=200, sell_x=900, i5=-0.2, slope=-4.0, lean_pe=-1e4, lean_ce=1e4, vah=25560.0,
             val=25550.0)  # fmt: skip
    v["ind_live"]["vwap"] = {"value": 25540.0, "slope": -0.2}
    m = mgmt("PE", entry=25520.0, stop=25580.0)
    ds = new_dtme_state(25520.0, v, 110.0)
    d = run("PE", v, m, ds)
    assert ds["band"] in ("CONTINUATION", "STRONG_CONTINUATION"), ds["components"]
    assert d.kind in ("HOLD", "PROTECT")


def test_7_objective_with_strong_continuation_books_part_and_keeps_the_runner() -> None:
    v, m = view(UP), mgmt(entry=25530.0, t1=20.0)  # T1 25550 < price 25560
    ds = new_dtme_state(25530.0, v, 110.0)
    d = run("CE", v, m, ds, lots=4)
    assert d.kind == "PARTIAL_EXIT"
    assert d.lots == 2
    assert d.reason == "TARGET1"
    assert m["be_done"]
    assert m["stop_fut"] >= m["entry_fut"]
    nxt = decide(m, ds, CFG, side="CE", fut=25562.0, bid=125.0, atr=ATR, now=NOW + dt.timedelta(seconds=5),
                 hard_flat=HF, lots=2, opened=NOW - dt.timedelta(minutes=30), view=v)  # fmt: skip
    assert nxt.kind in ("HOLD", "PROTECT")  # the runner stays
    # one lot with continuation confirmed: not closed at T1 either — it becomes the runner
    m1, ds1 = mgmt(entry=25530.0, t1=20.0, lots=1), new_dtme_state(25530.0, v, 110.0)
    m1["runner_one_lot"] = False
    d1 = run("CE", v, m1, ds1, lots=1)
    assert d1.kind == "PROTECT"
    assert d1.reason == "TARGET1_RUNNER"
    # past T2 with continuation still confirmed: no ceiling
    m["t2_fut"] = 25555.0
    d2 = decide(m, ds, CFG, side="CE", fut=25562.0, bid=125.0, atr=ATR, now=NOW + dt.timedelta(seconds=9),
                hard_flat=HF, lots=2, opened=NOW - dt.timedelta(minutes=30), view=v)  # fmt: skip
    assert d2.kind != "CLOSE"


def test_8_new_confirmed_higher_low_trails_the_stop() -> None:
    v = view(UP)
    m = mgmt(entry=25500.0, stop=25470.0, t1=100.0)
    m["be_done"], m["stop_fut"] = True, 25502.0
    opened = NOW - dt.timedelta(minutes=30)
    cand, why = structural_trail("CE", v, m, CFG, ATR, 25560.0, opened)
    assert cand is not None
    assert "confirmed swing" in why
    _, lows = confirmed_swings(v["bars"], 3)
    assert cand == round(lows[-1][1] - 0.5 * ATR, 2)  # the latest higher low − k × ATR, on the tick
    ds = new_dtme_state(25500.0, v, 100.0)
    d = run("CE", v, m, ds)
    assert d.kind == "PROTECT"
    assert d.reason.startswith("STRUCTURAL_TRAIL")
    assert m["stop_fut"] == cand


def test_9_a_wider_trail_proposal_is_rejected() -> None:
    v = view(UP)
    m = mgmt(entry=25500.0, stop=25470.0, t1=100.0)
    m["be_done"], m["stop_fut"] = True, 25540.0  # already tighter than the swing − buffer
    ds = new_dtme_state(25500.0, v, 100.0)
    d = run("CE", v, m, ds)
    assert d.rejected_stop is not None
    assert d.rejected_stop < 25540.0
    assert m["stop_fut"] == 25540.0
    assert ds["rejected_stops"] == 1


def test_10_hard_loss_is_an_immediate_emergency_close() -> None:
    v, m = view(UP), mgmt(entry=25540.0)
    ds = new_dtme_state(25540.0, v, 110.0)
    ds["band"] = "STRONG_CONTINUATION"  # however strong the trend reads
    d = decide(m, ds, CFG, side="CE", fut=25560.0, bid=50.0, atr=ATR, now=NOW, hard_flat=HF, lots=4,
               opened=NOW, view=v, hard_loss=True)  # fmt: skip
    assert d.kind == "CLOSE"
    assert d.emergency
    assert d.reason == "MAX_LOSS_EMERGENCY"


def test_13_stale_or_failed_reports_are_not_evidence_and_missing_is_not_neutral() -> None:
    v, m = view(UP), mgmt(entry=25540.0)
    ds0 = new_dtme_state(25540.0, v, 110.0)
    continuation("CE", v, m, ds0, CFG, NOW, ATR, None, 120.0, 25560.0, 0.5)
    stale = {"orderbook": rep("SHORT", 95, NOW - dt.timedelta(minutes=10)),
             "indicators": rep("SHORT", 95, status="FAILED")}  # fmt: skip
    ds1 = new_dtme_state(25540.0, v, 110.0)
    continuation("CE", v, m, ds1, CFG, NOW, ATR, stale, 120.0, 25560.0, 0.5)
    assert ds1["components"]["orderflow"]["score"] == ds0["components"]["orderflow"]["score"]
    assert any("not used" in e for e in ds1["components"]["orderflow"]["evidence"])
    # missing options data: reported MISSING and left out of H (not counted as 0)
    v2 = copy.deepcopy(v)
    v2.pop("options")
    ds2 = new_dtme_state(25540.0, v2, None)
    continuation("CE", v2, m, ds2, CFG, NOW, ATR, None, None, 25560.0, None)
    assert ds2["components"]["options"]["quality"] == "MISSING"
    w = CFG["weights"]
    present = {k: c["score"] for k, c in ds2["components"].items() if c["score"] is not None}
    expect = sum(w[k] * s for k, s in present.items()) / sum(w[k] for k in present)
    assert abs(ds2["score"] - round(expect, 1)) <= 0.1
    assert ds2["coverage"] == round(sum(w[k] for k in present), 2)


def test_config_weights_are_normalised_and_overridable() -> None:
    c = merge_config({"weights": {"structure": 2.0, "orderflow": 2.0}, "mode": "SHADOW"})
    assert abs(sum(c["weights"].values()) - 1.0) < 1e-9
    assert c["mode"] == "SHADOW"
    assert DEFAULTS["mode"] == "ACTIVE"


# --- the supervisor: fills, remaining quantity, concurrency, no model --------------------------------------------
def _open(tmp_path: Path) -> Any:
    from tests.unit.test_agents import NOW as T0
    from tests.unit.test_agents import runtime

    rt = runtime(tmp_path)
    rt.think(T0)
    rt.tick(T0)
    pos = rt.book.position
    assert pos is not None
    assert int(pos["lots"]) >= 2
    return rt, T0


def _at(rt: Any, t: dt.datetime, fut: float, bid: float = 130.0) -> None:
    from tests.unit.test_agents import view as aview

    rt.view = aview(t, bid=bid, ask=bid + 1)
    rt.view["orderbook"]["last_price"] = fut
    rt.view["live"]["price"] = fut


def test_11_and_14_partial_fill_updates_the_remaining_quantity_and_never_duplicates(tmp_path: Path) -> None:
    rt, t0 = _open(tmp_path)
    sup, pos = rt.orch.supervisor, rt.book.position
    lots0 = int(pos["lots"])
    real = rt.broker.place
    orders: list[tuple[str, int]] = []

    def one_lot(key: str, symbol: str, side: str, qty: int, lot: int, q: Any, now: dt.datetime) -> Order:
        orders.append((key, qty))
        return real(key, symbol, side, min(qty, lot), lot, q, now)  # the exchange fills only one lot

    rt.broker.place = one_lot
    m = pos["mgmt"]
    t = t0 + dt.timedelta(minutes=2)
    _at(rt, t, float(m["stop_fut"]) - 1)  # through the approved stop: CLOSE all
    rt.tick(t)
    assert rt.book.position is not None
    assert int(rt.book.position["lots"]) == lots0 - 1
    assert rt.book.position["exit_pending"]
    rt.tick(t + dt.timedelta(seconds=1))
    assert int(rt.book.position["lots"]) == lots0 - 2  # the rest, as a new order of the REMAINING quantity
    assert orders[1][1] == (lots0 - 1) * 65
    assert len({k for k, _ in orders}) == len(orders)  # every attempt has its own key: no duplicate order
    rt.broker.place = real
    rt.tick(t + dt.timedelta(seconds=2))
    assert rt.book.position is None
    assert sup.book.st["trades_today"][-1]["lots"] == lots0 - 2


def test_12_model_outage_keeps_the_deterministic_stops(tmp_path: Path) -> None:
    rt, t0 = _open(tmp_path)

    def down(*_a: Any, **_k: Any) -> Any:
        raise ConnectionError("Claude API unavailable")

    rt.gate.client.complete = down  # every model call now fails
    m = rt.book.position["mgmt"]
    t = t0 + dt.timedelta(minutes=4)
    _at(rt, t, float(m["stop_fut"]) - 2)
    rt.think(t)
    rt.tick(t)
    assert rt.book.position is None
    assert rt.book.st["trades_today"][-1]["reason"] == "STOP"


def test_15_two_simultaneous_management_requests_make_one_transition(tmp_path: Path) -> None:
    rt, t0 = _open(tmp_path)
    pos = rt.book.position
    m = pos["mgmt"]
    lots0 = int(pos["lots"])
    t = t0 + dt.timedelta(minutes=3)
    _at(rt, t, float(m["t1_fut"]) + 1, bid=160.0)
    sells: list[str] = []
    real = rt.broker.place

    def rec(key: str, symbol: str, side: str, qty: int, lot: int, q: Any, now: dt.datetime) -> Order:
        if side == "SELL":
            sells.append(key)
        return real(key, symbol, side, qty, lot, q, now)

    rt.broker.place = rec
    ths = [threading.Thread(target=rt.tick, args=(t,)) for _ in range(2)]
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    assert len(sells) == 1  # one partial booking, not two
    assert int(rt.book.position["lots"]) == lots0 - lots0 // 2


def test_supervisor_journals_events_audit_and_the_shadow_comparison(tmp_path: Path) -> None:
    import json

    rt, t0 = _open(tmp_path)
    m = rt.book.position["mgmt"]
    t = t0 + dt.timedelta(minutes=2)
    _at(rt, t, float(m["stop_fut"]) - 1)
    rt.tick(t)
    rows = [json.loads(x) for x in (tmp_path / "journal.jsonl").read_text().splitlines()]
    audit = [r for r in rows if r.get("event") == "DTME_AUDIT"]
    assert audit
    assert audit[-1]["exit_authorized_by"] == "DYNAMIC_TRADE_MANAGEMENT_ENGINE"
    assert audit[-1]["triggered_exit_rule"] == "STOP"
    assert "APPROVED_STOP" in audit[-1]["conditions"]
    cmp = [r for r in rows if r.get("event") == "DTME_COMPARE"]
    assert cmp
    assert cmp[-1]["legacy"]["exits"]
    assert any(r.get("event") == "DTME" and r.get("dtme_event") == "FULL_EXIT_TRIGGERED" for r in rows)


# --- the engine is relative, not tied to any price level (owner 2026-12-12 09:51) ----------------------------------
# The paths above are fixtures only. Here the same market shapes are moved to very different index levels and
# volatilities (every price → base + (price − 25500) × k, ATR × k): the decisions must not change, because every rule
# reads prices relative to the position's entry, confirmed swings, ATR and percentages — never a fixed number.
PRICE_KEYS = {"o", "h", "l", "c", "price", "last_price", "poc", "vah", "val", "value"}


def relocate(x: Any, base: float, k: float) -> Any:
    if isinstance(x, dict):
        return {key: (base + (v - 25500.0) * k if key in PRICE_KEYS and isinstance(v, (int, float)) and v > 10000
                      else relocate(v, base, k)) for key, v in x.items()}  # fmt: skip
    if isinstance(x, list):
        return [relocate(v, base, k) for v in x]
    return x


LEVELS = [(18000.0, 0.7), (25500.0, 1.0), (34000.0, 1.4), (52000.0, 2.0)]


@pytest.mark.parametrize(("base", "k"), LEVELS)
def test_decisions_are_the_same_at_any_index_level_and_volatility(base: float, k: float) -> None:
    def p(x: float) -> float:
        return base + (x - 25500.0) * k

    atr = ATR * k
    opened = NOW - dt.timedelta(minutes=30)
    # 1. a breakout with buying: HOLD (continuation)
    v = relocate(view(UP), base, k)
    m = new_position_state("CE", p(25540), p(25480), 60 * k, None, 4, "sweep_reversal", 2 * k, 40.0)
    ds = new_dtme_state(p(25540), v, 110.0)
    continuation("CE", v, m, ds, CFG, NOW, atr, None, 120.0, v["live"]["price"], 0.5)
    d = decide(m, ds, CFG, side="CE", fut=v["live"]["price"], bid=120.0, atr=atr, now=NOW, hard_flat=HF, lots=4,
               opened=opened, view=v)  # fmt: skip
    assert ds["band"] in ("CONTINUATION", "STRONG_CONTINUATION")
    assert d.kind in ("HOLD", "PROTECT")
    # 2. the structural breakdown: CLOSE after hysteresis
    bv, _, _ = _breakdown()
    bv = relocate(bv, base, k)
    bm = new_position_state("CE", p(25530), p(25400), 60 * k, None, 4, "sweep_reversal", 2 * k, 40.0)
    bds = new_dtme_state(p(25530), bv, 110.0)
    for _ in range(2):
        continuation("CE", bv, bm, bds, CFG, NOW, atr, None, 85.0, bv["live"]["price"], 0.5)
    bd = decide(bm, bds, CFG, side="CE", fut=bv["live"]["price"], bid=85.0, atr=atr, now=NOW, hard_flat=HF, lots=4,
                opened=opened, view=bv)  # fmt: skip
    assert bd.kind == "CLOSE"
    assert bd.reason == "STRUCTURAL_INVALIDATION"
    # 3. the structural trail sits at the latest higher low − 0.5 ATR, whatever the level
    tm = new_position_state("CE", p(25500), p(25470), 100 * k, None, 4, "sweep_reversal", 2 * k, 40.0)
    tm["be_done"], tm["stop_fut"] = True, p(25502)
    cand, _ = structural_trail("CE", v, tm, CFG, atr, v["live"]["price"], opened)
    _, lows = confirmed_swings(v["bars"], 3)
    assert cand is not None
    assert abs(cand - (lows[-1][1] - 0.5 * atr)) <= 0.05  # within one tick (rounded away from price)
