"""The AI agent layer with a fake model: briefs, the Execution decision, the risk code, PAPER fills, stops."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from agents.briefs import validate_brief
from agents.execution import validate_decision
from agents.facts import desk_facts, five_min_bars
from agents.llm import CostMeter, FakeClient, LlmGate, XaiClient, cost_usd
from agents.risk import PaperBook, RiskGuard, quote_for
from agents.runner import AgentRuntime
from agents.settings import Settings
from engine.plumbing.clock import IST
from shared.config import startup

CFG = startup()
NOW = dt.datetime(2026, 12, 4, 11, 0, 0, tzinfo=IST)
SYM = "NSE:NIFTY26D0825500CE"


def view(now: dt.datetime = NOW, bid: float = 100.0, ask: float = 101.0) -> dict[str, Any]:
    bars = []
    t0 = now.replace(hour=10, minute=30)
    for i in range(30):
        t = t0 + dt.timedelta(minutes=i)
        bars.append({"t": t.isoformat(), "o": 25500 + i, "h": 25503 + i, "l": 25498 + i, "c": 25501 + i,
                     "v": 1000.0, "delta": 50.0, "forming": i == 29})  # fmt: skip
    rows = []
    for k in (25400, 25450, 25500, 25550, 25600):
        for typ in ("CE", "PE"):
            sym = SYM if (k, typ) == (25500, "CE") else f"NSE:X{k}{typ}"
            rows.append({"strike": k, "type": typ, "symbol": sym, "ltp": 100.5, "bid": 99.0, "ask": 102.0,
                         "oi": 1e6, "oi_change": 2e4 if typ == "PE" else 1e4, "iv": 14.0,
                         "delta": 0.5 if typ == "CE" else -0.5})  # fmt: skip
    return {
        "live": {"ts": now.isoformat(), "price": 25530.0},
        # price stands at a key support (PDL + IB low) with room above: entries here are allowed
        "key_levels": [{"price": 25522.0, "low": 25519.0, "high": 25525.0, "role": "SUPPORT", "rank": 1,
                        "score": 5.0, "sources": ["prev-day low", "IB low"]},
                       {"price": 25600.0, "low": 25597.0, "high": 25603.0, "role": "RESISTANCE", "rank": 1,
                        "score": 4.0, "sources": ["prev-day POC"]}],
        "bars": bars,
        "orderbook": {"last_price": 25530.0, "best_bid": 25529.9, "best_ask": 25530.0, "imbalance": {"I5": 0.3},
                      "cvd": {"session": 1200.0, "slope": 3.0}, "per_row": [], "absorption": [
                          {"side": "BID", "price": 25525.0, "ts": 1}]},
        "indicators": {"vwap": 25510.0, "poc": 25505.0},
        "ind_live": {"vwap": {"value": 25510.0, "band_state": "ABOVE_1SD"}},
        "options": {"snapshot_ts": now.isoformat(), "spot": 25480.0, "desk": {"atm_strike": 25500, "iv_atm": 14.0},
                    "rows": rows},
        "quotes": {SYM: {"ltp": (bid + ask) / 2, "bid": bid, "ask": ask,
                         "ts": (now - dt.timedelta(seconds=1)).isoformat()}},
        "strategies": {"eval_ts": now.isoformat(), "eligible": ["sweep_reversal"], "candidates": [
            {"ts": (now - dt.timedelta(seconds=30)).isoformat(), "strategy": "sweep_reversal", "dir": "CE",
             "relation": "AGAINST", "price": 25528.0, "level": "PDL", "level_price": 25520.0, "target": 25560.0,
             "why": ["swept 25520"]}], "ineligible": {"x": "OPEN_BLACKOUT"}},
        "previous": [{"session_date": "2026-12-03", "high": 25600.0, "low": 25400.0}],
    }  # fmt: skip


def brief_reply(_m: str, system: str, _u: str) -> dict[str, Any]:
    if "STRATEGIES AGENT" in system:
        return {"setup_valid": True, "strategy": "sweep_reversal", "direction": "LONG", "confidence": 70,
                "quality": "B", "mandatory_conditions": [{"condition": "sweep of PDL reclaimed", "met": True}],
                "supporting_evidence": ["bid absorption 25525"], "contradictory_evidence": [],
                "contradiction_explanation": None, "thesis": "buyers defend 25525"}  # fmt: skip
    if "MEMORY AGENT" in system:
        return {"context": [{"text": "sweep_reversal worked at PDL", "source": "signals", "date": "2026-12-03",
                             "relevance": "HIGH"}], "warnings": [], "note": "ok"}  # fmt: skip
    if "EXECUTION AGENT" in system:
        return {"action": "ENTER", "strategy": "sweep_reversal", "side": "CE", "strike": 25500, "lots": 3,
                "stop_premium": 93.5, "target_premium": 116.0, "confidence": 0.7, "thesis": "buyers defend 25525",
                "desks_agreeing": ["orderbook", "strategies"]}  # fmt: skip
    return {"bias": "LONG", "conviction": 0.7, "key_levels": [{"price": 25525, "kind": "support", "why": "absorbed"}],
            "changed": "x", "warnings": [], "note": "up", "evidence": ["bid absorption at 25525"],
            "data_quality": "HIGH"}  # fmt: skip


def runtime(tmp_path: Path, responder: Any = brief_reply, budget: float = 5.0) -> AgentRuntime:
    s = Settings()
    gate = LlmGate(FakeClient(responder), CostMeter(tmp_path / "spend.json", budget, 50.0), tmp_path / "calls.jsonl")
    book = PaperBook(tmp_path / "book.json", tmp_path / "journal.jsonl", float(CFG.risk.PAPER_CAPITAL))
    rt = AgentRuntime(CFG, s, gate, book)
    rt.armed = True
    rt.view = view()
    # the mechanics tests size on the full AFFORD limit; the trade-quality and selection multipliers (≤ 1) have
    # their own tests (tests/unit/test_quality.py)
    rt.orch._allocation = lambda _dec: 1.0  # type: ignore[method-assign]
    rt.orch.qcfg = replace(rt.orch.qcfg, uncertain_size=1.0)
    rt.orch.quality.cfg = rt.orch.qcfg
    return rt


def test_facts_are_compact_and_5m_only() -> None:
    v = view()
    f = desk_facts("indicators", v, NOW)
    assert len(f["bars_5m"]) <= 6
    assert all(b["t"].endswith(("0", "5")) for b in f["bars_5m"])
    assert len(five_min_bars(v["bars"], 100)) == 6  # 29 closed minutes from 10:30 → 6 five-minute bars
    s = desk_facts("strategies", v, NOW)
    assert s["candidates_10m"][0]["strategy"] == "sweep_reversal"
    o = desk_facts("options", v, NOW)
    ce = next(r for r in o["near_atm"] if r["symbol"] == SYM)
    assert ce["bid"] == 100.0  # the data socket's live quote wins over the chain
    assert len(json.dumps(desk_facts("orderbook", v, NOW))) < 4000


def test_brief_validation_clips_and_drops_far_levels() -> None:
    b = validate_brief(
        "orderbook",
        "t",
        {
            "bias": "long",
            "conviction": 3,
            "key_levels": [{"price": 25525, "kind": "support"}, {"price": 30000, "kind": "magnet"}],
            "warnings": ["w"],
        },
        {"a": 1},
        25530.0,
    )
    assert b["bias"] == "LONG"
    assert b["conviction"] == 1.0
    assert [lv["price"] for lv in b["key_levels"]] == [25525.0]
    assert b["facts"] == {"a": 1}
    bad = validate_brief("orderbook", "t", {"bias": "UP"}, {}, 25530.0)
    assert bad["bias"] == "NEUTRAL"
    assert bad["conviction"] == 0.0
    assert not bad["valid"]


def test_decision_validation_never_enters_on_malformed() -> None:
    assert validate_decision({"action": "ENTER", "side": "CE"}, False)["action"] == "STAND_ASIDE"
    assert validate_decision({"action": "BUY"}, False)["action"] == "STAND_ASIDE"
    assert validate_decision({"action": "ENTER", "strategy": "x", "side": "CE", "strike": 1, "stop_premium": 1,
                              "target_premium": 2}, True)["action"] == "HOLD"  # fmt: skip
    # no strategy named → never an entry
    assert validate_decision({"action": "ENTER", "side": "CE", "strike": 1, "stop_premium": 1,
                              "target_premium": 2}, False)["action"] == "STAND_ASIDE"  # fmt: skip
    assert validate_decision({"action": "EXIT"}, False)["action"] == "STAND_ASIDE"


def test_full_cycle_enter_then_code_stop(tmp_path: Path) -> None:
    """Orchestrator: 3 specialists on one snapshot → Strategies setup → central decision → risk approval →
    idempotent PAPER order → supervisor. The stop is on the index; a premium dip alone does not stop."""
    rt = runtime(tmp_path)
    rt.think(NOW)
    assert set(rt.desks) == {"orderbook", "indicators", "options"}
    snaps = {a.brief["report"]["market_snapshot_id"] for a in rt.desks.values() if a.brief}
    assert len(snaps) == 1  # every specialist read the same snapshot
    assert rt.orch.decision is not None
    assert rt.orch.decision["decision"] == "LONG", rt.orch.decision
    rt.tick(NOW)
    pos = rt.book.position
    assert pos is not None, (rt.orch.risk, rt.orch.execution)
    assert pos["entry"] == 101.0
    assert pos["stop"] == 92.5  # the premium expected at the index stop (sizing / R:R)
    assert pos["side"] == "CE"
    assert pos["lots"] == 7  # AFFORD (engine/risk/sizing.py): cash binds, ₹6,660 a lot with costs
    assert pos["strategy"] == "sweep_reversal"
    assert pos["mgmt"]["stop_fut"] == 25515.0
    assert pos["approval_id"]
    assert rt.broker.position(SYM) == 7 * 65
    # a premium dip without the index reaching its stop: HOLD (2026-12-07 noise stops)
    rt.view = view(NOW + dt.timedelta(seconds=30), bid=90.0, ask=91.0)  # below the old 5 % / 92.5 premium stops
    rt.tick(NOW + dt.timedelta(seconds=30))
    assert rt.book.position is not None
    # the index through its stop: closed at the bid, no model involved
    v = view(NOW + dt.timedelta(seconds=40), bid=88.0, ask=89.0)
    v["orderbook"]["last_price"] = 25514.0
    rt.view = v
    rt.tick(NOW + dt.timedelta(seconds=40))
    assert rt.book.position is None
    t = rt.book.st["trades_today"][-1]
    assert t["reason"] == "STOP"
    assert t["exit"] == 88.0
    assert rt.broker.positions() == {}
    rows = [json.loads(x) for x in (tmp_path / "journal.jsonl").read_text().splitlines()]
    assert [r["event"] for r in rows if r["event"].startswith("FILL")] == ["FILL_BUY", "FILL_SELL"]


def test_risk_refusals(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    book = rt.book
    g = RiskGuard(CFG, Settings(require_strategy_plan=False), 65)  # the limits alone (plan rules: next test)
    d = {"action": "ENTER", "strategy": "sweep_reversal", "side": "CE", "strike": 25500, "stop_premium": 80.0,
         "target_premium": 140.0, "confidence": 0.7, "lots": None}  # fmt: skip
    q = quote_for(rt.view or {}, "CE", 25500, NOW)
    assert g.check_entry(d, q, book, NOW, rt.t_open, rt.t_close, armed=False).reason == "TRADING_STOPPED"
    early = NOW.replace(hour=9, minute=20)  # entries from 09:25 (owner 2026-12-06)
    assert g.check_entry(d, q, book, early, rt.t_open, rt.t_close, armed=True).reason == "OPEN_BLACKOUT"
    late = NOW.replace(hour=15, minute=15)
    assert g.check_entry(d, q, book, late, rt.t_open, rt.t_close, armed=True).reason == "CLOSE_BLACKOUT"
    assert g.check_entry({**d, "confidence": 0.3}, q, book, NOW, rt.t_open, rt.t_close, True).reason == "LOW_CONFIDENCE"
    assert (
        g.check_entry({**d, "stop_premium": 100.5}, q, book, NOW, rt.t_open, rt.t_close, True).reason
        == "STOP_OUT_OF_RANGE"
    )
    stale = quote_for(view(), "CE", 25500, NOW + dt.timedelta(seconds=60))
    assert g.check_entry(d, stale, book, NOW, rt.t_open, rt.t_close, True).reason == "STALE_QUOTE"
    wide = quote_for(view(bid=90.0, ask=101.0), "CE", 25500, NOW)
    assert g.check_entry(d, wide, book, NOW, rt.t_open, rt.t_close, True).reason == "SPREAD_TOO_WIDE"
    book.st["pnl_day"] = -0.15 * float(book.st["open_day"])
    book.st["day"] = NOW.date().isoformat()
    assert g.check_entry(d, q, book, NOW, rt.t_open, rt.t_close, True).reason == "DAILY_LOSS_LIMIT"


def test_trade_plan_from_registry() -> None:
    from agents.plans import trade_plans
    from engine.strat.registry import load_registry

    reg = load_registry(float(CFG.exe.MIN_TIME_STOP_MIN), float(CFG.exe.MIN_TARGET_PTS))
    (p,) = trade_plans(view(), reg, CFG, NOW)
    assert p["strategy"] == "sweep_reversal"
    assert p["side"] == "CE"
    assert p["strike"] == 25500  # delta 0.50 inside the 0.48-0.62 band, tightest spread
    assert p["invalidation"] == 25515.0  # level 25520 − 5
    assert p["points_to_invalidation"] == 15.0
    assert p["stop_premium"] == 92.5  # 101 − (0.5 × 15 + the 1.0 spread): the premium at the INDEX stop
    assert p["target_premium"] == 116.0  # 101 + 0.5 × max(15, 25560 − 25530)
    assert p["time_stop_min"] == 25.0
    assert p["reward_risk"] == 1.76
    m = p["management"]
    assert m["stop_fut"] == 25515.0
    assert m["t1_pts"] == 30.0
    assert m["t2_pts"] == 60.0
    assert m["backstop_premium"] == 65.65  # 101 × (1 − PREMIUM_STOP_PCT 0.35)
    assert trade_plans(view(), reg, CFG, NOW + dt.timedelta(minutes=11)) == []  # the signal is too old


def test_entry_must_follow_a_strategy_plan(tmp_path: Path) -> None:
    from agents.plans import trade_plans

    rt = runtime(tmp_path)
    v = rt.view or {}
    q = quote_for(v, "CE", 25500, NOW)
    plan = trade_plans(v, rt.reg, CFG, NOW)[0]
    g, book = rt.guard, rt.book
    d = {"strategy": "sweep_reversal", "side": "CE", "strike": 25500, "stop_premium": 93.5,
         "target_premium": 116.0, "confidence": 0.7, "lots": None}  # fmt: skip
    assert g.check_entry(d, q, book, NOW, rt.t_open, rt.t_close, True, None).reason == "NO_STRATEGY_SIGNAL"
    r = g.check_entry({**d, "side": "PE"}, q, book, NOW, rt.t_open, rt.t_close, True, plan)
    assert r.reason == "SIDE_NOT_STRATEGY_SIDE"
    r = g.check_entry({**d, "strike": 25550}, q, book, NOW, rt.t_open, rt.t_close, True, plan)
    assert r.reason == "STRIKE_NOT_PLAN_STRIKE"
    r = g.check_entry({**d, "target_premium": 105.0}, q, book, NOW, rt.t_open, rt.t_close, True, plan)
    assert r.reason == "RR_BELOW_MIN"  # (105 − 101) / (101 − 93.5) = 0.53 < risk.MIN_RR 1.5
    r = g.check_entry({**d, "stop_premium": 85.0}, q, book, NOW, rt.t_open, rt.t_close, True, plan)
    assert r.reason == "STOP_WIDER_THAN_PLAN"
    assert g.check_entry({**d, "stop_premium": 95.0}, q, book, NOW, rt.t_open, rt.t_close, True, plan).ok


def test_code_exits_on_invalidation_and_time_stop(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    rt.think(NOW)
    rt.tick(NOW)
    assert rt.book.position is not None
    t = NOW + dt.timedelta(seconds=20)
    v = view(t, bid=97.0, ask=98.0)
    v["orderbook"]["last_price"] = 25514.0  # futures through the plan's index stop 25515
    rt.view = v
    rt.tick(t)
    assert rt.book.st["trades_today"][-1]["reason"] == "STOP"
    (tmp_path / "b").mkdir()
    rt2 = runtime(tmp_path / "b")
    rt2.think(NOW)
    rt2.tick(NOW)
    t2 = NOW + dt.timedelta(minutes=26)
    rt2.view = view(t2, bid=102.0, ask=103.0)  # above the stop, below paid 108.5, not invalidated
    rt2.tick(t2)
    assert rt2.book.st["trades_today"][-1]["reason"] == "TIME_STOP"


def test_hard_flat_and_target(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    rt.think(NOW)
    rt.tick(NOW)
    assert rt.book.position is not None
    t = NOW.replace(hour=15, minute=29, second=1)
    rt.view = view(t, bid=110.0, ask=111.0)
    rt.tick(t)
    assert rt.book.st["trades_today"][-1]["reason"] == "HARD_FLAT"


def test_stopped_means_no_model_calls(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    rt.armed = False
    rt.think(NOW)
    assert isinstance(rt.gate.client, FakeClient)
    assert rt.gate.client.calls == []


def test_budget_cap_blocks_calls(tmp_path: Path) -> None:
    rt = runtime(tmp_path, budget=0.0)
    rt.think(NOW)
    rt.tick(NOW)
    assert rt.book.position is None
    assert all(a.brief and a.brief["bias"] == "NEUTRAL" for a in rt.desks.values())
    assert rt.gate.last_error == "DAILY_AI_BUDGET"


def test_desks_rebrief_only_when_due(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    rt.think(NOW)
    assert isinstance(rt.gate.client, FakeClient)
    n = len(rt.gate.client.calls)
    rt.think(NOW + dt.timedelta(seconds=20))  # inside brief_min_gap_sec and exec_min_gap_sec
    assert len(rt.gate.client.calls) == n


def test_xai_client_request_shape() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content))
        seen["auth"] = req.headers["Authorization"]
        return httpx.Response(200, json={"model": "grok-4.3", "choices": [{"message": {"content": '{"bias":"LONG"}'}}],
                                         "usage": {"prompt_tokens": 1000, "completion_tokens": 50,
                                                   "prompt_tokens_details": {"cached_tokens": 800}}})  # fmt: skip

    c = XaiClient("k", "https://api.x.ai/v1", 5.0, transport=httpx.MockTransport(handler))
    r = c.chat("grok-4.3", "sys", "usr", reasoning="none", max_tokens=100)
    assert r.obj == {"bias": "LONG"}
    assert r.cached_tokens == 800
    assert seen["response_format"] == {"type": "json_object"}
    assert seen["reasoning_effort"] == "none"
    assert seen["auth"] == "Bearer k"
    assert cost_usd("grok-4.3", 1000, 800, 50) == pytest.approx((200 * 1.25 + 800 * 0.2 + 50 * 2.5) / 1e6)


def test_xai_retries_once_on_read_timeout() -> None:
    n = {"calls": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        n["calls"] += 1
        if n["calls"] == 1:
            raise httpx.ReadTimeout("slow", request=req)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"bias":"LONG"}'}}], "usage": {}})

    c = XaiClient("k", "https://api.x.ai/v1", 5.0, transport=httpx.MockTransport(handler), retries=1)
    assert c.chat("grok-4.7", "s", "u", reasoning="low", max_tokens=10).obj == {"bias": "LONG"}
    assert n["calls"] == 2


def test_failed_refresh_keeps_the_last_good_brief(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    rt.think(NOW)
    good = rt.desks["orderbook"].brief
    assert good is not None
    assert good["bias"] == "LONG"

    class Down:
        def chat(self, *a: Any, **k: Any) -> Any:
            from agents.llm import LlmError

            raise LlmError("xAI unreachable: ReadTimeout after 2 tries")

    rt.gate.client = Down()
    later = NOW + dt.timedelta(minutes=11)
    b = rt.desks["orderbook"].run(later, {}, 25530.0, "timer")
    assert b["bias"] == "LONG"
    assert b["stale"] is True
    assert "brief from 11:00 kept" in b["warnings"][-1]
    b2 = rt.desks["orderbook"].run(NOW + dt.timedelta(minutes=20), {}, 25530.0, "timer")
    assert b2["bias"] == "NEUTRAL"  # older than keep_brief_min (15 min): no longer trusted


def test_stop_flattens_and_rung_follows_start_stop(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    rt.armed = False
    assert rt.rung() == "STOPPED"
    rt.set_armed(True, NOW)
    assert rt.rung() == "ARMED"
    rt.think(NOW)
    rt.tick(NOW)
    assert rt.rung() == "TRADING"
    rt.set_armed(False, NOW + dt.timedelta(seconds=5))  # STOP: "Flatten everything?"
    assert rt.book.position is None
    assert rt.book.st["trades_today"][-1]["reason"] == "STOPPED_BY_OWNER"
    assert rt.rung() == "STOPPED"


def test_claude_request_shape_and_routing() -> None:
    from agents.llm import AnthropicClient, RouterClient

    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content))
        seen["key"] = req.headers["x-api-key"]
        seen["ver"] = req.headers["anthropic-version"]
        return httpx.Response(200, json={
            "model": "claude-haiku-5-5", "stop_reason": "end_turn",
            "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": '{"bias": "SHORT"}'}],
            "usage": {"input_tokens": 900, "cache_read_input_tokens": 600, "output_tokens": 120}})  # fmt: skip

    a = AnthropicClient("ak", 5.0, transport=httpx.MockTransport(handler))
    r = RouterClient(None, a).chat("claude-haiku-5-5", "sys", "usr", reasoning="low", max_tokens=1500)
    assert r.obj == {"bias": "SHORT"}
    assert r.prompt_tokens == 1500
    assert r.cached_tokens == 600
    assert seen["output_config"] == {"effort": "low"}
    assert "temperature" not in seen
    assert seen["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert seen["key"] == "ak"
    assert seen["ver"] == "2023-06-01"
    with pytest.raises(Exception, match="XAI_API_KEY"):
        RouterClient(None, a).chat("grok-4.7", "s", "u", reasoning="low", max_tokens=10)
    assert Settings().desk_model == "claude-haiku-5-5"
    assert Settings().exec_model == "claude-opus-5-5"


def test_claude_failure_falls_back_to_grok() -> None:
    from agents.llm import AnthropicClient, RouterClient

    def bad(req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "not scoped to a workspace"}})

    def ok(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        choice = {"message": {"content": '{"bias":"LONG"}'}}
        return httpx.Response(200, json={"model": body["model"], "choices": [choice], "usage": {}})

    r = RouterClient(XaiClient("k", "https://api.x.ai/v1", 5.0, transport=httpx.MockTransport(ok)),
                     AnthropicClient("ak", 5.0, transport=httpx.MockTransport(bad)))  # fmt: skip
    res = r.chat("claude-haiku-5-5", "s", "u", reasoning="low", max_tokens=1500)
    assert res.obj == {"bias": "LONG"}
    assert res.model == "grok-4.7"


def test_desk_with_failed_data_says_so_and_calls_no_model(tmp_path: Path) -> None:
    """Owner 2026-12-04: after any restart each desk checks its own input; a failed one shows DATA UPDATE
    FAILED, makes no model call, and no new entry is made on it."""
    rt = runtime(tmp_path)
    v = view()
    v["live"]["desks"] = {"options": {"ok": False, "age_sec": 18000.0, "reason": "option chain 18000 s old"}}
    rt.view = v
    rt.think(NOW)
    assert isinstance(rt.gate.client, FakeClient)
    names = [c[0] for c in rt.gate.client.calls] if rt.gate.client.calls else []
    b = rt.desks["options"].brief
    assert b is not None
    assert not b["valid"]
    assert b["warnings"] == ["DATA UPDATE FAILED: option chain 18000 s old"]
    assert rt.orch.decision is None  # no entry cycle while the Options desk's data failed
    assert rt.book.position is None
    assert len(names) == 2  # the other two specialists briefed on their timers
    v["live"]["desks"] = {}
    rt.think(NOW + dt.timedelta(seconds=5))
    assert rt.desks["options"].brief is not None
    assert rt.desks["options"].brief["valid"]


def test_no_view_in_session_fails_every_desk(tmp_path: Path) -> None:
    rt = runtime(tmp_path)
    rt.view = None
    rt.think(NOW)
    assert isinstance(rt.gate.client, FakeClient)
    assert rt.gate.client.calls == []
    for a in rt.desks.values():
        assert a.brief is not None
        assert a.brief["warnings"][0].startswith("DATA UPDATE FAILED")


def test_trap_reversal_scales_out_then_trails_in_the_paper_book(tmp_path: Path) -> None:
    """Position rules in the agents' PAPER book: half at T1 (stop to breakeven + costs), the rest trails and
    closes on its trail."""
    rt = runtime(tmp_path)
    rt.think(NOW)
    rt.tick(NOW)
    pos = rt.book.position
    assert pos is not None
    lots = int(pos["lots"])
    t = NOW + dt.timedelta(minutes=3)
    v = view(t, bid=float(pos["target"]) + 1.0, ask=float(pos["target"]) + 2.0)
    v["orderbook"]["last_price"] = float(pos["mgmt"]["t1_fut"]) + 1.0
    rt.view = v
    rt.tick(t)
    pos = rt.book.position
    assert pos is not None
    m = pos["mgmt"]
    assert m["t1_done"]
    assert m["be_done"]
    assert m["stop_fut"] == round(float(m["entry_fut"]) + float(m["be_pts"]), 2)  # breakeven + costs
    assert int(pos["lots"]) == lots - lots // 2
    t2 = t + dt.timedelta(minutes=2)
    v2 = view(t2, bid=101.0, ask=102.0)
    v2["orderbook"]["last_price"] = float(m["entry_fut"]) - 1.0
    rt.view = v2
    rt.tick(t2)
    assert rt.book.position is None
    assert rt.book.st["trades_today"][-1]["reason"] == "TRAIL"


def test_no_new_entry_after_1505_and_flat_by_1515(tmp_path: Path) -> None:
    """Owner 2026-12-07 15:12: last entry 15:05 (was 14:54), hard flat 15:15 (5 min before the broker's 15:20)."""
    rt = runtime(tmp_path)
    t = NOW.replace(hour=14, minute=56)
    assert rt.guard.window(t, dt.time(9, 15), dt.time(15, 30)) is None
    assert rt.guard.window(t.replace(hour=15, minute=4), dt.time(9, 15), dt.time(15, 30)) is None
    assert rt.guard.window(t.replace(hour=15, minute=5), dt.time(9, 15), dt.time(15, 30)) == "CLOSE_BLACKOUT"


def test_option_book_sets_price_and_caps_size(tmp_path: Path) -> None:
    """FYERS Prime TBT depth (owner 2026-12-07): the option's own book prices the entry and caps the lots to
    what rests in its top 5 ask levels; an empty book refuses the entry."""
    rt = runtime(tmp_path)
    g = RiskGuard(CFG, Settings(require_strategy_plan=False), 65)
    d = {"action": "ENTER", "strategy": "sweep_reversal", "side": "CE", "strike": 25500, "stop_premium": 80.0,
         "target_premium": 145.0, "confidence": 0.7, "lots": None}  # fmt: skip
    v = view()
    v["opt_depth"] = {SYM: {"bid": 100.5, "ask": 100.9, "valid": True, "age_sec": 0.4, "ask_qty5": 130}}
    q = quote_for(v, "CE", 25500, NOW)
    assert q is not None
    assert (q.source, q.bid, q.ask, q.ask_qty5) == ("depth", 100.5, 100.9, 130)
    ok = g.check_entry(d, q, rt.book, NOW, rt.t_open, rt.t_close, True)
    assert ok.ok
    assert ok.lots == 2  # 130 units = 2 lots of 65 rest at the top 5 asks
    v["opt_depth"][SYM]["ask_qty5"] = 40
    thin = quote_for(v, "CE", 25500, NOW)
    assert g.check_entry(d, thin, rt.book, NOW, rt.t_open, rt.t_close, True).reason == "OPTION_BOOK_THIN"
    v["opt_depth"][SYM]["valid"] = False  # a book awaiting its snapshot is never used
    assert quote_for(v, "CE", 25500, NOW).source == "quote"  # type: ignore[union-attr]


def test_option_depth_summary() -> None:
    from engine.opt.depth import OptionDepth
    from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate

    od = OptionDepth()
    lv = [LevelUpdate("BID", i, 10000 - 5 * i, 650, 3) for i in range(6)]
    lv += [LevelUpdate("ASK", i, 10010 + 5 * i, 130, 1) for i in range(6)]
    od.on_update(DepthUpdate("NSE:OPT", True, 1, 0, 9999, 777, tuple(lv)), 1_000_000_000)
    s = od.summary("NSE:OPT", 2_000_000_000, 65)
    assert s is not None
    assert (s["bid"], s["ask"], s["spread"]) == (100.0, 100.1, 0.1)
    assert (s["bid_qty5"], s["ask_qty5"], s["ask_lots5"]) == (3250, 650, 10.0)
    assert s["valid"]
    assert s["age_sec"] == 1.0
    assert s["imbalance5"] == round((3250 - 650) / 3900, 3)


def test_no_agent_sees_a_stale_price() -> None:
    """Owner 2026-12-07: a price older than 10 s is never shown to an agent nor traded on."""
    from agents.facts import near_atm_quotes

    v = view()
    v["options"]["snapshot_ts"] = (NOW - dt.timedelta(seconds=40)).isoformat()  # chain 40 s old
    v["quotes"][SYM]["ts"] = (NOW - dt.timedelta(seconds=25)).isoformat()  # socket quote 25 s old
    legs = {(q["strike"], q["type"]): q for q in near_atm_quotes(v, 2, NOW)}
    ce = legs[(25500, "CE")]
    assert ce["stale"]
    assert ce["bid"] is None
    assert ce["ask"] is None
    assert ce["price_age_sec"] == 25.0
    q = quote_for(v, "CE", 25500, NOW)
    assert q is not None
    assert q.age_sec == 25.0
    v["opt_depth"] = {SYM: {"bid": 100.0, "ask": 100.2, "valid": True, "age_sec": 1.0, "ask_qty5": 650}}
    v["live"]["data_ts"] = NOW.isoformat()
    ce = {(q["strike"], q["type"]): q for q in near_atm_quotes(v, 2, NOW)}[(25500, "CE")]
    # a book with no fresh socket / chain quote to check it against is not trusted (audit 2026-12-13)
    assert ce["stale"]
    v["quotes"][SYM].update(ts=(NOW - dt.timedelta(seconds=2)).isoformat(), bid=100.0, ask=100.3)
    ce = {(q["strike"], q["type"]): q for q in near_atm_quotes(v, 2, NOW)}[(25500, "CE")]
    assert not ce["stale"]
    assert ce["price_src"] == "depth"
    assert ce["book"]["ask"] == 100.2


def test_option_books_follow_the_subscription() -> None:
    """Books of strikes the recorder re-centred away from are dropped (25850–25950 kept 10:02 prices)."""
    from engine.opt.depth import OptionDepth
    from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate

    def snap(sym: str) -> DepthUpdate:
        return DepthUpdate(sym, True, 1, 0, None, None,
                           (LevelUpdate("BID", 0, 10000, 65, 1), LevelUpdate("ASK", 0, 10010, 65, 1)))  # fmt: skip

    od = OptionDepth()
    od.on_meta({"event": "SUBSCRIBED", "detail": "ATM 25900 2026-12-08: NSE:A25900CE, NSE:A25950CE"})
    od.on_update(snap("NSE:A25900CE"), 1)
    od.on_update(snap("NSE:A25950CE"), 1)
    od.on_meta({"event": "SUBSCRIBED", "detail": "ATM 25750 2026-12-08: NSE:A25750CE, NSE:A25800CE"})
    assert set(od.summaries(2, 65)) == set()  # both old books dropped
    od.on_update(snap("NSE:A25950CE"), 3)  # a late frame from the closed socket is ignored
    od.on_update(snap("NSE:A25750CE"), 3)
    assert set(od.summaries(4, 65)) == {"NSE:A25750CE"}


def test_plans_price_from_the_live_views_raw_quotes() -> None:
    """The live view's own plan view carries quotes stamped ``ns`` (not ``ts``): they must count as fresh
    (2026-12-07 10:47: every plan read NO_LIQUID_STRIKE in the opportunity tracker)."""
    from agents.facts import near_atm_quotes

    v = view()
    v.pop("live")
    v["quotes"] = {SYM: {"bid": 100.0, "ask": 101.0, "ltp": 100.5, "ns": int(NOW.timestamp() * 1e9) - 1_000_000_000}}
    ce = {(q["strike"], q["type"]): q for q in near_atm_quotes(v, 2, NOW)}[(25500, "CE")]
    assert not ce["stale"]
    assert ce["ask"] == 101.0


def test_breakout_plan_goes_with_the_break_and_blocks_fades() -> None:
    """Owner 2026-12-07 15:12 (the missed 14:40 move): a confirmed break of the session high is its own key
    level, a lone opposite flow burst does not make the market two-sided, and a PE fade is blocked."""
    from agents.plans import trade_plans
    from engine.strat.registry import load_registry

    reg = load_registry(float(CFG.exe.MIN_TIME_STOP_MIN), float(CFG.exe.MIN_TARGET_PTS))
    v = view()
    v["key_levels"] = [v["key_levels"][1]]  # only the resistance at 25,600: no support under price
    ts = (NOW - dt.timedelta(seconds=30)).isoformat()
    brk = {
        "ts": ts,
        "strategy": "day_extreme_breakout",
        "dir": "CE",
        "relation": "WITH",
        "price": 25528.0,
        "level": "SESSION_HIGH",
        "level_price": 25520.0,
        "target": None,
        "why": ["closed above the high"],
    }
    fade = {
        "ts": ts,
        "strategy": "sweep_reversal",
        "dir": "PE",
        "relation": "AGAINST",
        "price": 25529.0,
        "level": "PDH",
        "level_price": 25535.0,
        "target": 25500.0,
        "why": ["swept 25535"],
    }
    burst = {"ts": ts, "strategy": "flow_ofi_thin_book", "dir": "PE", "price": 25529.0, "level_price": None}
    v["strategies"]["candidates"] = [fade, brk]
    v["strategies"]["fired"] = [brk, fade, burst]
    v["orderbook"]["ofi"] = -50.0  # the burst's own flow still points down
    v["quotes"]["NSE:X25500PE"] = {**v["quotes"][SYM]}  # a tight PE book too
    plans = {p["strategy"]: p for p in trade_plans(v, reg, CFG, NOW)}
    ce, pe = plans["day_extreme_breakout"], plans["sweep_reversal"]
    assert str(ce["at_level"]).startswith("with the confirmed move from 25520")
    assert ce["two_sided"] is None
    assert "not two-sided" in ce["two_sided_ignored"]  # a lone flow burst against a market read leaning up
    assert ce.get("blocked") is None, ce
    assert pe["blocked"] == "NOT_AT_KEY_LEVEL"
    # a fade AT a key resistance is still refused while price holds beyond the broken high
    v["key_levels"] = [{"price": 25532.0, "low": 25530.0, "high": 25534.0, "role": "RESISTANCE", "rank": 1,
                        "score": 4.0, "sources": ["prev-day high"]}]  # fmt: skip
    pe = {p["strategy"]: p for p in trade_plans(v, reg, CFG, NOW)}["sweep_reversal"]
    assert pe["blocked"] == "AGAINST_CONFIRMED_BREAKOUT", pe


def test_a_with_trend_plan_stands_at_its_own_structure() -> None:
    """Owner 2026-12-07 15:30: a continuation in a market read one-sided its way is located at its own structure
    (here a retest's level), not blocked as NOT_AT_KEY_LEVEL; without that read it still needs a key level."""
    from agents.plans import trade_plans
    from engine.strat.registry import load_registry

    reg = load_registry(float(CFG.exe.MIN_TIME_STOP_MIN), float(CFG.exe.MIN_TARGET_PTS))
    v = view()
    v["key_levels"] = [v["key_levels"][1]]  # no support under price
    ts = (NOW - dt.timedelta(seconds=20)).isoformat()
    cand = {"ts": ts, "strategy": "retest_entry", "dir": "CE", "relation": "WITH", "price": 25530.0,
            "level": "RETEST", "level_price": 25512.0, "target": None, "why": ["retest held"]}  # fmt: skip
    v["strategies"]["candidates"] = [cand]
    v["strategies"]["fired"] = [cand]
    (p,) = trade_plans(v, reg, CFG, NOW)
    assert p["market_read"]["score"] > 0.4
    assert str(p["at_level"]).startswith("at its own structure 25512")
    assert p.get("blocked") is None, p
    v["orderbook"]["cvd"]["slope"] = -3.0  # the read no longer leans up as strongly
    for b in v["bars"]:
        b["delta"] = -400.0
    (q,) = trade_plans(v, reg, CFG, NOW)
    assert q["market_read"]["score"] < 0.2
    assert q["blocked"] == "NOT_AT_KEY_LEVEL"


def test_target_floors_at_min_rr_times_the_premium_risk() -> None:
    """2026-12-07: the 5 % premium-stop floor widened tight structural stops, so index-sized targets fell under
    1.5R (806 plans blocked REWARD_RISK_BELOW_MIN_RR). The target now covers MIN_RR × the premium risk."""
    from agents.plans import trade_plans
    from engine.strat.registry import load_registry

    reg = load_registry(float(CFG.exe.MIN_TIME_STOP_MIN), float(CFG.exe.MIN_TARGET_PTS))
    v = view()
    c = v["strategies"]["candidates"][0]
    c.update(level_price=25528.0, target=None)  # invalidation 25523: 7 pts, 3.5 + 1.0 spread < the 5 % floor
    (p,) = trade_plans(v, reg, CFG, NOW)
    assert p["stop_premium"] == 95.95  # 101 × 0.95
    assert p["target_floor"] == "MIN_RR x premium risk"
    assert p["reward_risk"] >= 1.5
    assert p.get("blocked") != "REWARD_RISK_BELOW_MIN_RR"


def test_price_action_counts_as_independent_confirmation() -> None:
    """Owner 2026-12-07 15:30: VWAP side and slope, the 15-minute move and structure agreeing is a confirmation
    from the price family for an order-flow strategy."""
    from agents.plans import trade_plans
    from engine.strat.registry import load_registry

    reg = load_registry(float(CFG.exe.MIN_TIME_STOP_MIN), float(CFG.exe.MIN_TARGET_PTS))
    v = view()
    v["orderbook"]["atr_1m"] = 8.0
    v["ind_live"]["vwap"]["slope"] = 0.4
    (p,) = trade_plans(v, reg, CFG, NOW)
    assert any(str(x).startswith("price action: VWAP, move and structure up") for x in p["evidence"])


def test_a_trap_reversal_needs_a_major_level() -> None:
    """Owner 2026-12-07 18:39: traps happen at every price; a reversal trades only on an important level."""
    from agents.plans import trade_plans
    from engine.strat.registry import load_registry

    reg = load_registry(float(CFG.exe.MIN_TIME_STOP_MIN), float(CFG.exe.MIN_TARGET_PTS))
    v = view()
    v["key_levels"][0]["sources"] = ["today POC", "prev-day HVN", "week HVN"]  # the 12:03 trade's "level"
    v["key_levels"][0]["score"] = 6.0
    (p,) = trade_plans(v, reg, CFG, NOW)
    assert p["blocked"] == "NOT_AT_KEY_LEVEL"
    assert "no major anchor" in p["minor_level"]
    v["key_levels"][0]["sources"] = ["prev-day low", "today HVN"]
    (q,) = trade_plans(v, reg, CFG, NOW)
    assert q.get("blocked") != "NOT_AT_KEY_LEVEL"


def test_leg_quote_rejects_depth_book_that_disagrees_with_socket_and_chain():
    """Trade-price audit 2026-12-13: a depth book carrying another strike's price (age 0) must not price a leg."""
    import datetime as _dt

    from agents.facts import leg_quote

    now = _dt.datetime.fromisoformat("2026-12-08T10:30:01+05:30")
    sym = "NSE:NIFTY26D1526100CE"
    row = {"symbol": sym, "bid": 245.65, "ask": 246.3, "ltp": 246.0}
    view = {
        "live": {"data_ts": "2026-12-08T10:30:00+05:30"},
        "opt_depth": {sym: {"bid": 270.15, "ask": 271.0, "age_sec": 0.0, "valid": True}},
        "quotes": {sym: {"bid": 245.65, "ask": 246.3, "ltp": 246.0, "ts": "2026-12-08T10:29:59+05:30"}},
        "options": {"snapshot_ts": "2026-12-08T10:29:58+05:30"},
    }
    q = leg_quote(view, row, now)
    assert q["src"] == "quote"
    assert q["ask"] == 246.3
    assert q["depth_check"].startswith("DISAGREES")
    view["opt_depth"][sym] = {"bid": 245.7, "ask": 246.2, "age_sec": 0.0, "valid": True}
    q = leg_quote(view, row, now)
    assert q["src"] == "depth"
    assert q["depth_check"] == "AGREES"


STRONG_UP = {"day": {"direction": "BULLISH", "strength": "STRONG"}, "immediate": {"pressure": "BUYING"},
             "fusion": {"families": {"ORDER_FLOW": {"value": 0.4}, "OPTIONS": {"value": 0.3}}}}  # fmt: skip


def test_no_trade_inside_the_opening_range_without_strong_breakout_evidence(tmp_path: Path) -> None:
    """Owner 2026-12-14 01:13: no trade between the opening range's high and low unless strong data and analysis
    evidence of a breakout; outside it the range is a soft sizing input only."""
    rt = runtime(tmp_path)
    v = view()
    now = dt.datetime.fromisoformat(str(v["live"]["ts"]))
    t0 = now.replace(hour=9, minute=15)
    n = int((now - t0).total_seconds() // 60)
    px = float(v["orderbook"]["last_price"])
    v["bars"] = [{"t": (t0 + dt.timedelta(minutes=i)).isoformat(), "o": px, "h": px + 30.0, "l": px - 30.0,
                  "c": px + (i % 3) - 1, "v": 1000.0, "forming": False} for i in range(n)]  # fmt: skip
    rt.orch.reports = {}
    plans = rt.orch._plans(v, now)
    sweep = next(p for p in plans if p.get("strategy") == "sweep_reversal")
    assert str(sweep.get("blocked") or "").startswith("INSIDE_OPENING_RANGE")
    assert rt.orch.inside_range["inside"] is True
    # four independent lines agree, none against: strong evidence → allowed (sized ×0.75 by the soft factor)
    rt.orch.market_state = STRONG_UP
    plans = rt.orch._plans(v, now)
    sweep = next(p for p in plans if p.get("strategy") == "sweep_reversal")
    assert not str(sweep.get("blocked") or "").startswith("INSIDE_OPENING_RANGE")
    assert rt.orch._ctx_factor({"plan": {**sweep, "side": "CE"}}, v) <= 0.75
    # price outside the range: never blocked by it
    rt.orch.market_state = {}
    v["bars"] = [{**b, "h": px - 5.0, "l": px - 60.0, "c": px - 20.0} for b in v["bars"]]
    plans = rt.orch._plans(v, now)
    sweep = next(p for p in plans if p.get("strategy") == "sweep_reversal")
    assert not str(sweep.get("blocked") or "").startswith("INSIDE_OPENING_RANGE")
    assert rt.orch.inside_range["inside"] is False


def test_orb_win_rate_rule_reports_then_removes(tmp_path: Path) -> None:
    from agents.orb_review import evaluate

    def tr(pnl: float, i: int) -> dict[str, Any]:
        return {"strategy": "orb_15m_confirmed", "status": "TARGET" if pnl > 0 else "STOP", "pnl": pnl,
                "mode": "PAPER", "ts": f"2026-12-{i + 1:02d}T09:35:00+05:30"}  # fmt: skip

    path, msgs = tmp_path / "orb_review.json", []
    fri = dt.date(2026, 12, 18)
    assert (
        evaluate(path, fri, "orb_15m_confirmed", [tr(500, i) for i in range(5)], msgs.append)["verdict"] == "COLLECTING"
    )
    six_of_ten = [tr(500, i) for i in range(6)] + [tr(-300, i) for i in range(6, 10)]
    assert evaluate(path, fri, "orb_15m_confirmed", six_of_ten, msgs.append)["verdict"] == "KEEP"  # 60 % passes
    five_of_ten = [tr(900, i) for i in range(5)] + [tr(-300, i) for i in range(5, 10)]
    r = evaluate(path, fri, "orb_15m_confirmed", five_of_ten, msgs.append)
    assert r["verdict"] == "REMOVE"
    assert r["stats"]["win_rate"] == 0.5
    assert r["stats"]["profit_factor"] == 3.0
    assert r["effective_from"] == "2026-12-21"  # the next session (Monday): details first, removal after
    assert msgs
    assert "5/10" in msgs[-1]
    assert "50.0%" in msgs[-1]
    mon = evaluate(path, dt.date(2026, 12, 21), "orb_15m_confirmed", five_of_ten, msgs.append)
    assert mon["verdict"] == "REMOVED"


def test_the_15_minute_opening_range_is_a_soft_input_never_a_block(tmp_path: Path) -> None:
    """Owner 2026-12-14 00:55: the opening range informs decisions (sizing, context); it never blocks an entry."""
    rt = runtime(tmp_path)
    v = view()
    now = dt.datetime.fromisoformat(str(v["live"]["ts"]))
    t0 = now.replace(hour=9, minute=15)
    n = int((now - t0).total_seconds() // 60)
    v["bars"] = [{"t": (t0 + dt.timedelta(minutes=i)).isoformat(), "o": 25500.0, "h": 25503.0, "l": 25497.0,
                  "c": 25500.0 + (i % 3) - 1, "v": 1000.0, "forming": False} for i in range(n)]  # fmt: skip
    rt.orch.market_state = STRONG_UP  # price is inside the range: allowed only with strong breakout evidence
    plans = rt.orch._plans(v, now)
    sweep = next(p for p in plans if p.get("strategy") == "sweep_reversal")
    assert not str(sweep.get("blocked") or "").startswith("OPENING_RANGE")
    assert rt.orch.day_ctx["opening_gate"]["state"] == "INSIDE"
    size = rt.orch._ctx_factor({"plan": {**sweep, "side": "CE"}}, v)
    assert size <= 0.75  # sized down while the range is unbroken
    v["bars"][-10:-5] = [{**b, "h": 25520.0, "c": 25515.0} for b in v["bars"][-10:-5]]
    rt.orch._plans(v, now)
    assert rt.orch.day_ctx["opening_gate"]["state"] == "BROKEN_UP"
