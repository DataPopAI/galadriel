"""The coordinated trading system (owner brief 2026-12-12): protocol, central decision, risk approval, broker,
position supervisor, journal, S/R confluence zones, OI buildup, memory."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from agents.approval import RiskApprover
from agents.broker import PaperBroker, reconcile
from agents.decision import MarketBias, decide, specialist_score
from agents.protocol import envelope, make_snapshot, usable
from agents.risk import Quote
from agents.settings import Settings
from agents.store import Store
from agents.strategist import validate_setup
from engine.ind.sr_zones import classify as sr_family
from engine.ind.sr_zones import pivots, sr_zones
from engine.opt.buildup import chain_buildup, classify, futures_buildup
from engine.plumbing.clock import IST
from engine.plumbing.wal import read_wal
from engine.strat.position_rules import breakeven_pts, index_stop, new_position_state, step
from shared.config import startup
from tests.unit.market_pin import market

CFG = startup()
NOW = dt.datetime(2026, 12, 14, 11, 0, 0, tzinfo=IST)
HF = dt.time(15, 15)


def rep(  # noqa: PLR0917
    agent: str, direction: str, conf: int, dq: str = "HIGH", sid: str = "S1", until: dt.datetime | None = None
) -> dict[str, Any]:
    return {
        "agent": agent,
        "direction": direction,
        "confidence": conf,
        "data_quality": dq,
        "status": "SUCCESS",
        "market_snapshot_id": sid,
        "valid_until": (until or NOW + dt.timedelta(minutes=3)).isoformat(),
    }


PLAN = {
    "strategy": "sweep_reversal",
    "side": "CE",
    "strike": 25500,
    "archetype": "REVERSAL",
    "entry_premium": 101.0,
    "stop_premium": 92.5,
    "target_premium": 116.0,
    "management": {"stop_fut": 25515.0},
}
SNAP = {"id": "S1", "stale": False, "price": 25530.0}


def setup(direction: str = "LONG", conf: float = 70, **kw: Any) -> dict[str, Any]:
    return {
        "setup_valid": True,
        "strategy": "sweep_reversal",
        "direction": direction,
        "confidence": conf,
        "mandatory_conditions": [{"condition": "reclaim", "met": True}],
        **kw,
    }


# -- protocol --------------------------------------------------------------------------------------------
def test_snapshot_and_envelope_are_strict() -> None:
    v = {"live": {"data_ts": (NOW - dt.timedelta(seconds=2)).isoformat()}, "orderbook": {"last_price": 25530.0}}
    s = make_snapshot(v, NOW)
    assert s["id"].startswith("S20261214-110000-")
    assert not s["stale"]
    assert make_snapshot({"live": {"data_ts": (NOW - dt.timedelta(seconds=60)).isoformat()}}, NOW)["stale"]
    brief = {"ts": NOW.isoformat(), "bias": "LONG", "conviction": 0.7, "valid": True, "note": "up", "key_levels": []}
    ok = envelope("orderbook", brief, {"evidence": ["bid absorption 25525"], "data_quality": "HIGH"}, s)
    assert (ok["status"], ok["direction"], ok["confidence"], ok["market_snapshot_id"]) == (
        "SUCCESS",
        "LONG",
        70,
        s["id"],
    )
    bad = envelope("orderbook", brief, {"data_quality": "GREAT"}, s)  # malformed field: FAILED, never repaired
    assert bad["status"] == "FAILED"
    assert bad["direction"] == "NEUTRAL"
    assert usable(ok, s["id"], NOW) is None
    assert usable(ok, "other", NOW) == "OTHER_SNAPSHOT"
    assert usable(ok, s["id"], NOW + dt.timedelta(minutes=10)) == "EXPIRED"
    assert usable(None, s["id"], NOW) == "MISSING"


# -- central decision ------------------------------------------------------------------------------------
def test_agreement_with_a_neutral_desk_trades() -> None:
    reps = {
        "orderbook": rep("orderbook", "LONG", 70),
        "options": rep("options", "LONG", 60, "MEDIUM"),
        "indicators": rep("indicators", "NEUTRAL", 40),
    }
    d = decide(SNAP, reps, setup(), [PLAN], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))
    assert d["decision"] == "LONG", d["reasoning"]
    assert d["neutral_agents"] == ["indicators"]
    assert "indicators" not in d["contradicting_agents"]
    assert d["risk_approval_required"]
    assert d["plan"]["management"]["stop_fut"] == 25515.0


def test_critical_contradiction_blocks() -> None:
    reps = {
        "orderbook": rep("orderbook", "LONG", 80),
        "options": rep("options", "SHORT", 70),
        "indicators": rep("indicators", "LONG", 30),  # an independent desk with it: the gate passes, stage 6 decides
    }
    d = decide(SNAP, reps, setup(), [PLAN], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))
    assert d["decision"] == "NO_TRADE"
    assert any("critical contradiction" in r for r in d["reasoning"])


def test_reversal_may_explain_lagging_indicators_only() -> None:
    reps = {
        "orderbook": rep("orderbook", "LONG", 80),
        "options": rep("options", "LONG", 60),
        "indicators": rep("indicators", "SHORT", 70),
    }
    no = decide(SNAP, reps, setup(), [PLAN], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))
    assert no["decision"] == "NO_TRADE"
    yes = decide(
        SNAP,
        reps,
        setup(contradiction_explanation="downtrend structure lags the reclaim"),
        [PLAN],
        MarketBias("BULLISH"),
        NOW,
        market=market("BULLISH", NOW),
    )
    assert yes["decision"] == "LONG", yes["reasoning"]


def test_missing_or_stale_reports_and_invalid_setups_never_trade() -> None:
    reps = {"orderbook": rep("orderbook", "LONG", 80), "options": rep("options", "LONG", 60)}
    assert decide(SNAP, reps, setup(), [PLAN], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))["stages"][
        "1_freshness"
    ] == {"indicators": "MISSING"}
    # fast decisions (2026-12-14 17:30): another snapshot inside its validity is usable; an expired report is not
    reps["indicators"] = rep("indicators", "LONG", 60, sid="S0")
    assert (
        decide(SNAP, reps, setup(), [PLAN], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))["decision"]
        == "LONG"
    )
    reps["indicators"] = rep("indicators", "LONG", 60, until=NOW - dt.timedelta(seconds=1))
    d_exp = decide(SNAP, reps, setup(), [PLAN], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))
    assert d_exp["decision"] == "NO_TRADE"
    assert d_exp["stages"]["1_freshness"] == {"indicators": "EXPIRED"}
    reps["indicators"] = rep("indicators", "LONG", 60)
    assert (
        decide(
            {**SNAP, "stale": True}, reps, setup(), [PLAN], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW)
        )["decision"]
        == "NO_TRADE"
    )
    assert (
        decide(SNAP, reps, setup(direction="SHORT"), [PLAN], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))[
            "decision"
        ]
        == "NO_TRADE"
    )
    assert (
        decide(
            SNAP,
            reps,
            setup(),
            [{**PLAN, "blocked": "NOT_AT_KEY_LEVEL"}],
            MarketBias("BULLISH"),
            NOW,
            market=market("BULLISH", NOW),
        )["decision"]
        == "NO_TRADE"
    )
    unmet = setup(mandatory_conditions=[{"condition": "reclaim", "met": False}])
    assert (
        decide(SNAP, reps, unmet, [PLAN], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))["decision"]
        == "NO_TRADE"
    )
    assert (
        decide(SNAP, reps, setup(conf=40), [PLAN], MarketBias("BULLISH"), NOW, market=market("BULLISH", NOW))[
            "decision"
        ]
        == "NO_TRADE"
    )


def test_bias_hysteresis() -> None:
    b = MarketBias()
    assert b.update(0.5) == "BULLISH"
    assert b.update(0.05) == "BULLISH_WEAKENING"  # temporary weakness
    assert b.update(0.4) == "BULLISH"
    assert b.update(-0.5) == "BULLISH_WEAKENING"  # one strong opposite cycle is not a reversal
    assert b.update(-0.5) == "BEARISH"  # confirmed on the second
    assert b.confirmed() == "PE"
    reps = {a: rep(a, "LONG", 50) for a in ("orderbook", "options", "indicators")}
    assert specialist_score(reps) == 0.5
    d = decide(SNAP, {**reps}, setup(conf=60), [PLAN], b, NOW, market=market("BEARISH", NOW))
    # owner 2026-12-14 16:57: a CE against a confirmed BEARISH trend lifecycle is refused before any threshold
    assert d["decision"] == "NO_TRADE"
    assert d["reason_code"] == "LIFECYCLE_AGAINST_DIRECTION"


def test_setup_validation_refuses_invented_strategies() -> None:
    s = validate_setup({"setup_valid": True, "strategy": "made_up", "direction": "LONG", "confidence": 90}, [PLAN])
    assert not s["setup_valid"]
    assert s["errors"]
    s2 = validate_setup({"setup_valid": "yes"}, [PLAN])
    assert not s2["setup_valid"]


# -- risk approval ---------------------------------------------------------------------------------------
def _book(tmp: Path) -> Any:
    from agents.risk import PaperBook

    return PaperBook(tmp / "book.json", tmp / "journal.jsonl", float(CFG.risk.PAPER_CAPITAL))


def test_risk_approval_verdicts(tmp_path: Path) -> None:
    from agents.risk import RiskGuard

    s = Settings(require_strategy_plan=False)
    g = RiskGuard(CFG, s, 65)
    ap = RiskApprover(g)
    q = Quote("NSE:X", 25500, "CE", 100.0, 101.0, 100.5, 1.0, 0.5)
    dec = {
        "decision": "LONG",
        "decision_id": "D1",
        "decision_expiry": (NOW + dt.timedelta(seconds=60)).isoformat(),
        "plan": PLAN,
    }
    book = _book(tmp_path)
    ok = ap.review(dec, setup(), q, book, NOW, dt.time(9, 15), dt.time(15, 30), True, None, 1.0)
    assert ok["verdict"] == "APPROVE"
    assert ok["approval_id"]
    assert ok["lots"] >= 1
    assert ok["expires"]
    late = {**dec, "decision_expiry": (NOW - dt.timedelta(seconds=1)).isoformat()}
    assert (
        ap.review(late, setup(), q, book, NOW, dt.time(9, 15), dt.time(15, 30), True, None, 1.0)["reason"]
        == "DECISION_EXPIRED"
    )
    worse = {**dec, "plan": {**PLAN, "target_premium": 104.0}}
    r = ap.review(worse, setup(), q, book, NOW, dt.time(9, 15), dt.time(15, 30), True, None, 1.0)
    assert r["verdict"] == "REQUEST_MODIFICATION"
    assert r["reason"] == "RR_BELOW_MIN"
    book.st.update(day=NOW.date().isoformat(), pnl_day=-0.15 * float(book.st["open_day"]))
    r = ap.review(dec, setup(), q, book, NOW, dt.time(9, 15), dt.time(15, 30), True, None, 1.0)
    assert (r["verdict"], r["reason"]) == ("REJECT", "DAILY_LOSS_LIMIT")


def test_no_trade_count_cap_and_entries_not_partial_fills(tmp_path: Path) -> None:
    book = _book(tmp_path)
    book.roll(NOW)
    book.st["trades_today"] = [{"partial": True}, {"reason": "TARGET"}]
    assert book.entries_today() == 1
    assert Settings().max_trades_day == 0  # owner 2026-12-14 14:23: only the 15% daily loss limit ends the day
    assert Settings().time_stop is False


# -- broker ----------------------------------------------------------------------------------------------
def test_broker_idempotency_partial_fills_and_refusals(tmp_path: Path) -> None:
    b = PaperBroker(tmp_path / "broker.json")
    b.roll(NOW)
    q = Quote("NSE:X", 25500, "CE", 100.0, 101.0, 100.5, 1.0, 0.5, ask_qty5=130)
    o = b.place("A1", "NSE:X", "BUY", 5 * 65, 65, q, NOW)
    assert (o.status, o.filled, o.avg_price) == ("PARTIALLY_FILLED", 130, 101.0)  # only 2 lots rest in the book
    again = b.place("A1", "NSE:X", "BUY", 5 * 65, 65, q, NOW)
    assert again.duplicate
    assert b.position("NSE:X") == 130
    stale = Quote("NSE:X", 25500, "CE", 100.0, 101.0, 100.5, 30.0, 0.5)
    assert b.place("A2", "NSE:X", "BUY", 65, 65, stale, NOW).reason == "STALE_QUOTE"
    assert b.place("E1", "NSE:X", "SELL", 195, 65, q, NOW).reason == "SELL_MORE_THAN_HELD"
    sold = b.place("E2", "NSE:X", "SELL", 130, 65, q, NOW)
    assert sold.status == "FILLED"
    assert sold.avg_price == 100.0
    assert b.positions() == {}
    assert reconcile(None, b) is None
    b.st["positions"]["NSE:Y"] = 65
    assert "no position is managed" in str(reconcile(None, b))


# -- the supervisor in the runtime ------------------------------------------------------------------------
def _rt(tmp_path: Path) -> Any:
    from tests.unit.test_agents import runtime

    return runtime(tmp_path)


def test_an_agent_flipping_never_closes_the_position(tmp_path: Path) -> None:
    from tests.unit.test_agents import NOW as T0
    from tests.unit.test_agents import view

    rt = _rt(tmp_path)
    rt.think(T0)
    rt.tick(T0)
    assert rt.book.position is not None
    for d in rt.desks.values():  # every specialist turns SHORT 95
        assert d.brief is not None
        d.brief.update(bias="SHORT", conviction=0.95)
        d.brief["report"].update(direction="SHORT", confidence=95)
    t = T0 + dt.timedelta(minutes=3)
    rt.view = view(t, bid=99.0, ask=100.0)
    rt.think(t)
    rt.tick(t)
    assert rt.book.position is not None  # the thesis (index stop) holds: no ordinary exit on opinion
    assert rt.orch.view()["position_management"]["exit_condition"] == "Not triggered"


def test_reconciliation_mismatch_blocks_entries(tmp_path: Path) -> None:
    from tests.unit.test_agents import NOW as T0

    rt = _rt(tmp_path)
    rt.think(T0)
    rt.tick(T0)
    pos = rt.book.position
    assert pos is not None
    rt.broker.st["positions"][pos["symbol"]] = 65  # someone sold outside the system
    rt.tick(T0 + dt.timedelta(seconds=1))
    assert rt.orch.supervisor.error
    assert "broker 65" in rt.orch.supervisor.error
    assert rt.book.position is not None
    assert rt.book.position["units"] == 65
    assert any(a["kind"] == "RECONCILE" for a in rt.alerts)


def test_journal_records_the_whole_chain(tmp_path: Path) -> None:
    from tests.unit.test_agents import NOW as T0
    from tests.unit.test_agents import view

    rt = _rt(tmp_path)
    rt.store = rt.orch.store = rt.orch.supervisor.store = Store(tmp_path / "wal", CFG.config_hash, None)
    rt.think(T0)
    rt.tick(T0)
    v = view(T0 + dt.timedelta(seconds=40), bid=88.0, ask=89.0)
    v["orderbook"]["last_price"] = 25514.0
    rt.view = v
    rt.tick(T0 + dt.timedelta(seconds=40))
    wal = next((tmp_path / "wal").glob("*.wal.jsonl"))
    tables = [r.table for r in read_wal(wal)]
    for t in (
        "market_snapshots",
        "agent_analysis",
        "decision_log",
        "trade_proposals",
        "trade_log",
        "trade_reasons",
        "trade_events",
        "active_positions",
        "trade_log_close",
        "trading_memory",
        "agent_performance",
    ):
        assert t in tables, (t, tables)
    prop = next(r.row for r in read_wal(wal) if r.table == "trade_proposals")
    assert prop["risk_verdict"] == "APPROVE"
    assert prop["execution"]["status"] == "FILLED"
    assert prop["trade_id"]


# -- position rules ---------------------------------------------------------------------------------------
def test_index_stop_buffer_and_noise_floor() -> None:
    assert index_stop("CE", 25530.0, 25520.0, None, 10.0) == 25515.0  # level − 5
    assert index_stop("CE", 25530.0, 25520.0, 16.0, 10.0) == 25506.0  # level − 0.5 ATR, then ≥ 1.5 ATR from entry
    assert index_stop("PE", 25530.0, 25540.0, 4.0, 10.0) == 25545.0
    assert breakeven_pts(4.0, 1.0, 0.5) == 10.0


def test_breakeven_never_widens_and_backstop() -> None:
    m = new_position_state("CE", 25530.0, 25515.0, 30.0, None, 4, "divergence_reversal", 2.0, 70.0)
    assert step(m, 25540.0, 104.0, 8.0, NOW, HF, 4).kind == "HOLD"
    a = step(m, 25546.0, 108.0, 8.0, NOW, HF, 4)  # +16 ≥ 1R (15)
    assert (a.kind, a.reason, m["stop_fut"]) == ("PROTECT", "BREAKEVEN", 25532.0)
    step(m, 25536.0, 103.0, 8.0, NOW, HF, 4)
    assert m["stop_fut"] == 25532.0  # never loosened
    assert step(m, 25531.0, 100.0, 8.0, NOW, HF, 4).reason == "BREAKEVEN_STOP"
    m2 = new_position_state("CE", 25530.0, 25515.0, 30.0, None, 4, "x", 0.0, 70.0)
    assert step(m2, 25525.0, 69.0, 8.0, NOW, HF, 4).reason == "PREMIUM_BACKSTOP"
    assert step(m2, 25525.0, 99.0, 8.0, NOW.replace(hour=15, minute=16), HF, 4).reason == "HARD_FLAT"


def test_t1_partial_then_t2_and_one_lot() -> None:
    m = new_position_state("PE", 25530.0, 25545.0, 30.0, None, 4, "x", 1.0, None)
    a = step(m, 25499.0, 120.0, 8.0, NOW, HF, 4)
    assert (a.kind, m["stop_fut"]) == ("PARTIAL_EXIT", 25529.0)
    assert step(m, 25469.0, 140.0, 8.0, NOW, HF, 2).reason == "TARGET2"  # T2 = 2 × 30 pts
    one = new_position_state("CE", 25530.0, 25515.0, 30.0, None, 1, "x", 1.0, None)
    assert step(one, 25561.0, 120.0, 8.0, NOW, HF, 1).reason == "TARGET"
    run = new_position_state("CE", 25530.0, 25515.0, 30.0, None, 1, "sweep_reversal", 1.0, None)
    assert step(run, 25561.0, 120.0, 8.0, NOW, HF, 1).kind == "PROTECT"  # a trap reversal's single lot runs


# -- S/R zones ------------------------------------------------------------------------------------------
def _body() -> dict[str, Any]:
    bars = [
        {"t": f"2026-12-14T10:{i:02d}:00+05:30", "o": 25500.0, "h": 25506.0, "l": 25494.0, "c": 25500.0, "v": 1000.0}
        for i in range(30)
    ]
    return {
        "session": {"date": "2026-12-14"},
        "bars": bars,
        "indicators": {"poc": 25500.0, "vah": 25520.0, "val": 25470.0},
        "previous": [
            {
                "session_date": "2026-12-11",
                "high": 25560.0,
                "low": 25440.0,
                "close": 25490.0,
                "poc": 25455.0,
                "vah": 25540.0,
                "val": 25445.0,
            }
        ],
        "profile": [],
        "profile_prev": [],
        "sr": [],
        "history": [],
        "options": {},
        "level_context": {},
    }


def test_sr_zones_three_a_side_and_orderflow_only_confirms() -> None:
    assert sr_family("prev-day high") == "price_action"
    assert sr_family("today POC") == "volume_profile"
    assert sr_family("call OI wall 25600") == "options"
    assert sr_family("pivot S1") == "pivots"
    assert {p["source"] for p in pivots({"high": 10, "low": 4, "close": 7})} == {
        f"pivot {k}" for k in ("P", "R1", "S1", "R2", "S2")
    }
    body = _body()
    out = sr_zones(body)
    zs = out["zones"]
    assert len([z for z in zs if z["role"] == "SUPPORT"]) <= 3
    assert len([z for z in zs if z["role"] == "RESISTANCE"]) <= 3
    sup = next(z for z in zs if z["role"] == "SUPPORT" and z["rank"] == 1)
    assert sup["label"] == "S1"
    assert sup["strength"] in ("Strong", "Medium", "Weak")
    ob = {"atr_1m": 6.0, "absorption": [{"side": "BID", "price": sup["price"], "ts": 10**18}]}
    conf = sr_zones(body, ob, 10**18, out["structural"])["zones"]
    s2 = next(z for z in conf if z["price"] == sup["price"])
    assert s2["price"] == sup["price"]  # order flow never moves a zone
    assert s2["score"] == pytest.approx(sup["score"] + 0.30 * 0.6)
    assert s2["confirmation"]["state"] in ("DEFENDED", "TESTING")


# -- buildup -----------------------------------------------------------------------------------------------
def test_buildup_classes_and_chain_lean() -> None:
    assert [classify(1, 1), classify(-1, 1), classify(1, -1), classify(-1, -1)] == [
        "LONG_BUILDUP",
        "SHORT_BUILDUP",
        "SHORT_COVERING",
        "LONG_UNWINDING",
    ]
    ns = 10**9
    closes = {i * 60 * ns: 25500.0 + i for i in range(61)}
    ois = {i * 60 * ns: 1.0e7 * (1 + 0.0004 * i) for i in range(61)}
    f = futures_buildup(closes, ois, 8.0)
    assert f["15m"]["class"] == "LONG_BUILDUP"
    assert f["15m"]["significant"]
    assert f["day"]["price_change"] == 60.0
    rows = [
        {"strike": 25600, "type": "CE", "ltp_ch": -5.0, "oi_change": 9e5},  # call writing above
        {"strike": 25400, "type": "PE", "ltp_ch": -4.0, "oi_change": 3e5},
    ]  # put writing below
    c = chain_buildup(rows, 25500.0)
    assert c["top"][0]["reading"] == "call writing"
    assert c["lean"] == -0.5
    assert c["bias"] == "BEARISH"


def test_memory_context_ranks_the_setups_own_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agents.memory_ctx import MemoryStore

    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    (tmp_path / "signals").mkdir()
    (tmp_path / "signals" / "2026-12-11.json").write_text(
        json.dumps(
            [
                {"kind": "SIGNAL", "strategy": "sweep_reversal", "status": "STOP", "pnl_net": -900.0},
                {"kind": "SIGNAL", "strategy": "flow_ofi_thin_book", "status": "TARGET", "pnl_net": 1500.0},
            ]
        )
    )
    m = MemoryStore(CFG, 6, dsn="")
    m.preload(NOW.date())
    ctx = m.context_for([{"strategy": "sweep_reversal", "side": "CE"}])
    assert ctx["relevant"][0]["strategy"] == "sweep_reversal"
    assert ctx["relevant"][0]["relevance"] == "HIGH"
    assert any("6 trades a day" in r["text"] for r in ctx["rules"])
    assert ctx["strategy_record"]["sweep_reversal"]["n"] == 1


def test_gate_retries_once_on_an_invalid_or_cut_reply(tmp_path: Path) -> None:
    """2026-12-12 dry run: the Options agent's reply was invalid JSON; one retry with twice the token room."""
    from agents.llm import CallResult, CostMeter, LlmError, LlmGate

    class Flaky:
        def __init__(self, err: Exception) -> None:
            self.err, self.seen = err, []

        def chat(self, model: str, system: str, user: str, *, reasoning: Any, max_tokens: int) -> Any:
            self.seen.append(max_tokens)
            if len(self.seen) == 1:
                raise self.err
            return CallResult({"bias": "LONG"}, 10, 0, 5, 1, model)

    for err in (ValueError("Expecting ',' delimiter"), LlmError("Claude reply cut at max_tokens")):
        c = Flaky(err)
        g = LlmGate(c, CostMeter(tmp_path / "s.json", 5.0, 50.0), tmp_path / "c.jsonl")
        r = g.call("desk:options", "claude-haiku-5-5", "s", "u", reasoning="low", max_tokens=3000, now=NOW)
        assert r is not None
        assert c.seen == [3000, 6000]
    down = Flaky(LlmError("Claude unreachable: ConnectError after 2 tries"))
    g = LlmGate(down, CostMeter(tmp_path / "s2.json", 5.0, 50.0), tmp_path / "c2.jsonl")
    assert g.call("desk:options", "claude-haiku-5-5", "s", "u", reasoning="low", max_tokens=3000, now=NOW) is None
    assert down.seen == [3000]  # an outage is not retried here (the client already retried)
