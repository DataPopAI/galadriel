"""Strategy tester (owner 2026-12-15 07:46): the per-strategy paper ledgers, the options-call scorer and the
keep / eliminate rating."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from agents.options_score import OptionsCallScorer, summarize
from agents.strategy_ledgers import StrategyLedgers, gate_of, options_view
from agents.strategy_rating import EVALUATION_END, catalogue, history_criteria, live_stats, rate
from shared.config import startup

CFG = startup()
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
T0 = dt.datetime(2026, 12, 16, 10, 0, tzinfo=IST)


@dataclass
class Q:
    bid: float | None
    ask: float | None
    symbol: str = "NSE:NIFTY-CE"


def plan(strategy: str = "day_extreme_breakout", side: str = "CE", sig: str = "10:00", **kw: Any) -> dict[str, Any]:
    return {"strategy": strategy, "side": side, "strike": 26000.0, "symbol": "NSE:NIFTY26000CE",
            "signal_ts": f"2026-12-16T{sig}:00+05:30", "nifty_fut": 26050.0, "delta": 0.5,
            "management": {"stop_fut": 26020.0, "t1_pts": 30.0, "t2_pts": 60.0, "backstop_premium": 60.0},
            **kw}  # fmt: skip


def ledgers() -> tuple[StrategyLedgers, list[tuple[str, dict[str, Any]]]]:
    rows: list[tuple[str, dict[str, Any]]] = []
    return StrategyLedgers(CFG, None, 65, sink=lambda t, r, _n: rows.append((t, dict(r)))), rows


def test_gate_classification() -> None:
    assert gate_of(None) == ("SIGNAL", None)
    assert gate_of("ROUTER: RANGE day") == ("SIGNAL", "ROUTER: RANGE day")  # a system gate: traded, recorded
    assert gate_of("NOT_AT_KEY_LEVEL")[0] == "SIGNAL"
    assert gate_of("SPREAD_TOO_WIDE")[0] == "SKIP"  # cannot be filled
    assert gate_of("ORB_FAKEOUT_RISK: close location")[0] == "SKIP"  # the strategy's own rule: not a signal
    assert gate_of("STRADDLE_cheap_iv")[0] == "SKIP"


def test_each_strategy_trades_independently_one_position_each() -> None:
    lg, rows = ledgers()
    quote = lambda side, k: Q(99.0, 100.0)  # noqa: E731
    opened = lg.consider(T0, [plan(), plan("vp_ib_extension", "PE"), plan("tf_trend_pullback", blocked="ROUTER: x")],
                         quote, {"direction": "LONG", "confidence": 60}, 0.4, {})  # fmt: skip
    assert {r["strategy"] for r in opened} == {"day_extreme_breakout", "vp_ib_extension", "tf_trend_pullback"}
    by = {r["strategy"]: r for r in opened}
    assert by["day_extreme_breakout"]["options_agreed"] is True  # chain family +0.4 with a CE
    assert by["vp_ib_extension"]["options_agreed"] is False
    assert by["tf_trend_pullback"]["gate"] == "ROUTER: x"
    # the same signal again, or a new one while the position is open: nothing new
    again = lg.consider(T0 + dt.timedelta(minutes=1), [plan(), plan(sig="10:01")], quote, None, None, {})
    assert again == []
    assert [k for k, _ in rows].count("strategy_ledger_trades") == 3


def test_exit_at_bid_with_costs_and_hard_flat() -> None:
    lg, rows = ledgers()
    lg.consider(T0, [plan()], lambda s, k: Q(99.0, 100.0), None, None, {})
    # index stop hit (26020 for a CE) → closed at the bid less a tick, net of costs
    lg.update(T0 + dt.timedelta(minutes=5), 26010.0, lambda s, k: 90.0, 5.0)
    close = [r for _, r in rows if r["kind"] == "CLOSE"]
    assert len(close) == 1
    c = close[0]
    assert c["exit_reason"] in ("STOP", "BREAKEVEN_STOP")
    assert c["net_pnl"] < (89.95 - 100.05) * 65  # costs make it worse than the gross
    # an ORB (HOLD_TO_CLOSE) ignores the targets and goes to the hard flat
    lg2, rows2 = ledgers()
    p = plan("orb_15m_confirmed", management={"stop_fut": 26000.0, "t1_pts": 10.0, "style": "HOLD_TO_CLOSE",
                                               "backstop_premium": 50.0})  # fmt: skip
    lg2.consider(T0, [p], lambda s, k: Q(99.0, 100.0), None, None, {})
    lg2.update(T0 + dt.timedelta(minutes=30), 26150.0, lambda s, k: 160.0, 5.0)  # far beyond T1: still open
    assert not [r for _, r in rows2 if r["kind"] == "CLOSE"]
    lg2.update(T0.replace(hour=15, minute=15), 26150.0, lambda s, k: 150.0, 5.0)
    assert [r["exit_reason"] for _, r in rows2 if r["kind"] == "CLOSE"] == ["HARD_FLAT"]


def test_options_view_lean() -> None:
    assert options_view({"direction": "SHORT", "confidence": 70}, None)["lean"] == -1
    assert options_view({"direction": "SHORT", "confidence": 70}, 0.3)["lean"] == 1  # the chain family leads
    assert options_view(None, 0.05)["lean"] == 0


def test_options_call_scored_at_15_and_30_minutes() -> None:
    rows: list[dict[str, Any]] = []
    sc = OptionsCallScorer(sink=lambda _t, r, _n: rows.append(dict(r)))
    ms = {
        "fusion": {"families": {"OPTIONS": {"value": 0.5}}},
        "evidence": [{"family": "OPTIONS", "item": "net writer bias (NWB)", "value": 0.6, "reliability": 0.9}],
    }
    sc.observe(T0, 26000.0, ms, {"direction": "LONG", "confidence": 55})
    sc.observe(T0 + dt.timedelta(minutes=15), 26020.0, ms, None)
    sc.observe(T0 + dt.timedelta(minutes=30), 26010.0, ms, None)
    first = rows[0]
    assert (first["call"], first["ret_15_pts"], first["hit_15"], first["hit_30"]) == ("BULLISH", 20.0, True, True)
    assert first["features"]["parts"][0]["item"] == "net writer bias (NWB)"
    s = summarize(rows)
    assert s["h15"]["hit_rate"] == 1.0
    assert s["h15"]["agent_hit_rate"] == 1.0


def _trades(pnls: list[float]) -> list[dict[str, Any]]:
    return [{"pnl": p, "options_agreed": i % 2 == 0} for i, p in enumerate(pnls)]


def test_live_stats_and_elimination_rules() -> None:
    ls = live_stats(_trades([100, -50] * 20))
    assert (ls["n"], ls["win_rate"], ls["pf"]) == (40, 0.5, 2.0)
    today = dt.date(2027, 1, 10)
    # E1: 30+ trades, profit factor < 0.7, net negative
    bad = rate("ENTRY", None, live_stats(_trades([100, -200, -200] * 11)), today)
    assert bad["verdict"] == "ELIMINATE"
    assert any(r.startswith("E1") for r in bad["reasons"])
    good = rate("ENTRY", None, live_stats(_trades([300, -100] * 35)), today)
    assert good["verdict"] == "KEEP"
    assert good["rating"] > 8
    assert rate("ENTRY", None, live_stats([]), today)["verdict"] == "NO_DATA"
    # E3 at the final review: too few trades → paper only, never the main book
    few = rate("ENTRY", None, live_stats(_trades([300, -100] * 20)), EVALUATION_END)
    assert few["verdict"] == "PAPER_ONLY"


def test_history_criteria_and_override() -> None:
    per = {p: {"n": 60, "avg": -50.0} for p in ("DESIGN", "CONFIRM", "FINAL")}
    h = {"n": 180, "pf": 0.8, "net": -9000, "periods": per, "dsr": -0.1, "max_year_share": None}
    hc = history_criteria(h)
    assert hc["failed"]
    assert not hc["passed"]
    today = dt.date(2027, 1, 10)
    assert rate("ENTRY", h, live_stats([]), today)["verdict"] == "ELIMINATE"
    # strong live evidence overrides a failed (reconstructed) history
    live = live_stats(_trades([300, -100] * 20))
    assert rate("ENTRY", h, live, today)["verdict"] != "ELIMINATE"


def test_catalogue_lists_registry_code_book_and_new() -> None:
    c = catalogue()
    groups = {r["group"] for r in c}
    assert groups == {"Registry", "Code plans", "Book setups", "New candidates"}
    assert sum(1 for r in c if r["group"] == "Registry") == 25
    assert next(r for r in c if r["id"] == "flow_ofi_thin_book")["testable"] == "LIVE ONLY"
    assert next(r for r in c if r["id"] == "orb_15m_confirmed")["testable"] == "HISTORY + LIVE"


def test_eliminated_meter_is_capped() -> None:
    per = {p: {"n": 60, "avg": -50.0} for p in ("DESIGN", "CONFIRM", "FINAL")}
    h = {"n": 180, "pf": 0.88045, "net": -9000, "periods": per, "dsr": 0.2, "max_year_share": 0.3,
         "stability": 0.9, "pbo": 0.1}  # fmt: skip
    r = rate("ENTRY", h, live_stats([]), dt.date(2027, 1, 10))
    assert r["verdict"] == "ELIMINATE"
    assert r["rating"] <= 3.0
    assert "0.88 <" in r["reasons"][0]
