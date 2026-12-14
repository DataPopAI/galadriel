"""Buy / Sell tags (owner 2026-12-06): only signals that pass every code entry gate, followed honestly."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

import agents.plans
from engine.plumbing.clock import IST
from engine.plumbing.opportunities import OpportunityTracker, read_signals, write_signals
from shared.config import startup

DAY = dt.date(2026, 12, 4)


def at(h: int, m: int, s: int = 0) -> dt.datetime:
    return dt.datetime(2026, 12, 4, h, m, s, tzinfo=IST)


def plan(
    sid: str = "divergence_reversal", side: str = "CE", ts: str = "2026-12-04T10:00:00+05:30", **kw: Any
) -> dict[str, Any]:
    p = {"strategy": sid, "name": sid, "side": side, "signal_ts": ts, "signal_price": 25800.0, "nifty_fut": 25800.0,
         "level_price": 25790.0, "thesis_target": 25840.0, "invalidation": 25785.0, "points_to_invalidation": 15.0,
         "points_to_target": 40.0, "time_stop_min": 20, "strike": 25800, "symbol": "NSE:NIFTY25800CE", "delta": 0.5,
         "entry_premium": 100.0, "stop_premium": 92.5, "target_premium": 120.0, "paid_premium": 107.5,
         "reward_risk": 2.67, "spread_pct": 0.5, "why": ["swept 25790, reclaimed"],
         "agreeing": [sid, "sweep_reversal"],
         "management": {"stop_fut": 25785.0, "t1_pts": 40.0, "t2_pts": 80.0, "backstop_premium": 65.0}}  # fmt: skip
    p.update(kw)
    return p


@pytest.fixture
def tr(monkeypatch: pytest.MonkeyPatch) -> tuple[OpportunityTracker, list[list[dict[str, Any]]]]:
    queue: list[list[dict[str, Any]]] = []
    monkeypatch.setattr(agents.plans, "trade_plans", lambda *a: queue.pop(0) if queue else [])
    return OpportunityTracker(startup(), None, DAY, dt.time(9, 15), dt.time(15, 30), 65), queue


# a key support and resistance around the 25,800 futures price of the fixture plans
V: dict[str, Any] = {
    "key_levels": [
        {"price": 25798.0, "low": 25795.0, "high": 25801.0, "role": "SUPPORT", "sources": ["prev-day VAL", "IB low"]},
        {"price": 25802.0, "low": 25799.0, "high": 25805.0, "role": "RESISTANCE", "sources": ["prev-day POC"]},
    ]
}


def fresh(_: str | None) -> float:
    return 2.0


def flat(t: OpportunityTracker, when: dt.datetime) -> None:
    """Take the open item out at T1 (half) and T2 (the rest): flat again."""
    t.update(when, 25841.0, lambda _: 121.0)
    t.update(when + dt.timedelta(seconds=30), 25881.0, lambda _: 140.0)


def test_only_fully_qualified_signals_become_opportunities(tr: Any) -> None:
    t, q = tr
    q += [[plan(blocked="REWARD_RISK_BELOW_MIN_RR")], [plan(ts="a")], [plan(ts="b")], [plan(ts="c")], [plan(ts="d")]]
    t.on_signals(at(10, 0), V, fresh)  # blocked plan
    t.on_signals(at(9, 20), V, fresh)  # open blackout (09:15 + 20 min)
    t.on_signals(at(10, 0), V, lambda _: 25.0)  # quote 25 s old
    t.on_signals(at(10, 0), V, fresh)  # qualifies
    t.on_signals(at(10, 1), V, fresh)  # a position is already open
    assert [o["signal_ts"] for o in t.items] == ["c"]
    o = t.items[0]
    assert o["dir"] == "BUY"
    assert o["strike"] == 25800
    assert o["side"] == "CE"
    assert t.rejected == {
        "REWARD_RISK_BELOW_MIN_RR": 1,
        "OUTSIDE_ENTRY_WINDOW": 1,
        "QUOTE_STALE": 1,
        "POSITION_OPEN": 1,
    }


@pytest.mark.parametrize(
    ("bid", "fut", "minutes", "status"),
    [(88.0, 25784.0, 5, "STOP"), (92.0, 25795.0, 5, "OPEN"), (64.0, 25790.0, 5, "PREMIUM_BACKSTOP"),
     (101.0, 25801.0, 21, "TIME_STOP"), (101.0, 25801.0, 5, "OPEN")],
)  # fmt: skip
def test_outcomes_follow_the_risk_code(tr: Any, bid: float, fut: float, minutes: int, status: str) -> None:
    t, q = tr
    q.append([plan()])
    t.on_signals(at(10, 0), V, fresh)
    t.update(at(10, minutes), fut, lambda _: bid)
    o = t.items[0]
    assert o["status"] == status
    assert o["pnl_per_lot"] == round((bid - 100.0) * 65, 2)
    if status != "OPEN":  # the account's P&L: the risk code's lots, after costs
        assert o["lots"] >= 1
        assert o["pnl_gross"] == round((bid - 100.0) * 65 * o["lots"], 2)
        assert 0 < o["costs"] < 200
        assert o["pnl_net"] == round(o["pnl_gross"] - o["costs"], 2)


def test_hard_flat_closes_and_a_new_signal_can_follow_a_closed_one(tr: Any) -> None:
    t, q = tr
    q += [[plan(ts="x")], [plan(ts="y", side="PE", symbol="NSE:NIFTY25800PE", invalidation=25815.0)]]
    t.on_signals(at(10, 0), V, fresh)
    flat(t, at(10, 3))
    assert t.items[0]["status"] == "TARGET2"
    t.on_signals(at(11, 0), V, fresh)
    assert [o["dir"] for o in t.items] == ["BUY", "SELL"]
    t.update(at(15, 29), 25800.0, lambda _: 103.0)
    assert t.items[1]["status"] == "HARD_FLAT"
    assert t.summary()["closed"] == 2


def test_signals_file_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    write_signals("2026-12-04", [{"kind": "SIGNAL", "ts": "2026-12-04T10:00:00+05:30"}])
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "agents_journal.jsonl").write_text(
        '{"ts": "2026-12-04T11:00:00+05:30", "event": "FILL_BUY", "side": "PE", "strike": 25750, "entry": 80}\n'
        '{"ts": "2026-12-04T11:12:00+05:30", "event": "FILL_SELL", "reason": "TARGET", "exit": 96, "pnl": 1040}\n'
    )
    got = read_signals("2026-12-04")
    assert [g["kind"] for g in got] == ["SIGNAL", "TAKEN"]
    assert got[1]["status"] == "TARGET"
    assert got[1]["pnl"] == 1040


def test_repeat_stale_and_unconfirmed_signals_are_not_opportunities(tr: Any) -> None:
    t, q = tr
    q += [[plan(ts="a")], [plan(ts="b")], [plan(ts="c", age_sec=120)], [plan(ts="d", agreeing=[])],
          [plan(ts="e", agreeing=[], level_price=25790.0)]]  # fmt: skip
    t.on_signals(at(10, 0), V, fresh)
    flat(t, at(10, 2))  # T1 + T2: flat again
    t.on_signals(at(10, 5), V, fresh)  # same setup 5 min later: churn
    t.on_signals(at(10, 30), V, fresh)  # 2-minute-old trigger
    t.on_signals(at(10, 31), {}, fresh)  # not at any key level (another strategy agreeing does not replace it)
    kl = [{"price": 25806.0, "low": 25803.0, "high": 25809.0, "role": "SUPPORT", "sources": ["prev-day VAL", "IB low"]}]
    t.on_signals(at(10, 32), {"key_levels": kl}, fresh)  # at a key support
    assert [o["signal_ts"] for o in t.items] == ["a", "e"]
    assert t.items[1]["confirmation"].startswith("at key support 25806")
    assert t.rejected == {"COOLDOWN_SAME_SETUP": 1, "TRIGGER_NOT_FRESH": 1, "UNCONFIRMED": 1}


def test_tags_are_trades_only_replay_days_show_the_replay() -> None:
    from engine.plumbing.opportunities import trade_tags

    sim = {"kind": "SIGNAL", "source": "LIVE_SIM", "ts": "a"}
    rep = {"kind": "SIGNAL", "source": "REPLAY", "ts": "b"}
    taken = {"kind": "TAKEN", "ts": "c"}
    assert trade_tags([sim, taken]) == [taken]  # a live day: only what was really traded
    assert trade_tags([sim]) == []  # no trade taken: nothing is drawn — simulation is never shown (owner 2026-12-14)
    assert trade_tags([rep, taken]) == [rep]  # a replayed day: the replay's trades


def test_history_sessions_carry_their_own_trade_tags(tmp_path, monkeypatch) -> None:
    """Owner 2026-12-06 03:47: the history drawn left of today shows its sessions' entry / exit tags."""
    import gateway.app as ga
    from engine.plumbing import opportunities as op

    monkeypatch.setattr(op, "read_signals", lambda d: [{"ts": f"{d}T10:07:00+05:30"}] if d == "2026-12-04" else [])
    monkeypatch.setattr(op, "taken_trades", lambda d: [])
    monkeypatch.setattr(op, "trade_tags", lambda xs: [dict(x) for x in xs])
    body = {"session": {"date": "2026-12-05"}, "key_levels": [], "fast_zones": [], "bars": [],
            "history": [{"session": "2026-12-04"}, {"session": "2026-12-03"}]}  # fmt: skip
    ga.finish_body(body)
    assert body["signals"] == [{"ts": "2026-12-04T10:07:00+05:30", "session": "2026-12-04"}]


def test_trap_reversal_scales_out_at_the_first_target_and_trails_the_rest(tr: Any) -> None:
    """Shared position rules: half at T1 with the stop to breakeven + costs, the rest on the ATR trail; the
    fixed-target arm is recorded."""
    t, q = tr
    q.append([plan(sid="sweep_reversal", management={"stop_fut": 25785.0, "t1_pts": 40.0, "t2_pts": 300.0})])
    t.on_signals(at(10, 0), V, fresh)
    o = t.items[0]
    lots = int(o["lots"])
    t.update(at(10, 3), 25820.0, lambda _: 121.0, 10.0)  # the T1 premium: half sold, the rest runs
    assert o["status"] == "OPEN"
    assert o["fixed_arm"]["status"] == "TARGET"
    assert o["runner_lots"] == lots - lots // 2
    m = o["mgmt"]
    assert m["be_done"]
    assert m["stop_fut"] == round(25800.0 + m["be_pts"], 2)
    t.update(at(10, 20), 25900.0, lambda _: 160.0, 10.0)  # +100 pts = 6.7R: trail 1.5 × ATR from the best
    assert m["stop_fut"] == 25885.0
    t.update(at(10, 25), 25884.0, lambda _: 152.0, 10.0)  # through the trail
    assert o["status"] == "TRAIL"
    assert [leg["exit_premium"] for leg in o["legs"]][-1] == 152.0
    assert o["pnl_net"] > o["fixed_arm"]["pnl_net"]  # the runner beat the fixed target on a big move


def test_a_small_trap_reversal_gives_the_runner_back_at_breakeven(tr: Any) -> None:
    t, q = tr
    q.append([plan(sid="sweep_reversal")])
    t.on_signals(at(10, 0), V, fresh)
    o = t.items[0]
    t.update(at(10, 3), 25820.0, lambda _: 121.0, 10.0)
    t.update(at(10, 8), 25800.0, lambda _: 99.0, 10.0)  # back to entry: the runner closes at breakeven
    assert o["status"] == "TRAIL"
    assert o["legs"][0]["why"] == "TARGET1"


def test_breakeven_at_one_r_before_t1(tr: Any) -> None:
    """+1R on the index moves the stop to entry + costs; a return to entry then closes as BREAKEVEN_STOP."""
    t, q = tr
    q.append([plan()])
    t.on_signals(at(10, 0), V, fresh)
    o = t.items[0]
    t.update(at(10, 2), 25816.0, lambda _: 108.0, 8.0)  # +16 pts ≥ 1R (15)
    assert o["mgmt"]["be_done"]
    assert o["status"] == "OPEN"
    t.update(at(10, 4), 25800.0, lambda _: 99.5, 8.0)
    assert o["status"] == "BREAKEVEN_STOP"


def test_a_ranging_day_trades_half_the_lots(tr: Any) -> None:
    t, q = tr
    q += [[plan(ts="p")], [plan(ts="d")]]
    t.on_signals(at(10, 0), V, fresh)
    full = int(t.items[0]["lots"])
    flat(t, at(10, 2))
    t.on_signals(at(10, 30), {**V, "ind_live": {"auction": {"profile_shape": "D"}}}, fresh)
    o = t.items[1]
    assert (o["size_mult"], o["profile_shape"]) == (0.5, "D")
    assert o["lots"] == max(1, full // 2)


def test_taken_trade_shows_each_exit_as_it_happens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A PAPER runner trade: the entry tag appears with FILL_BUY, the first-target half with FILL_SELL_PART,
    the close with FILL_SELL (owner 2026-12-07: entry / exit bubbles in real time)."""
    import json as _json

    from engine.plumbing.opportunities import taken_trades

    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    j = tmp_path / "agents" / "agents_journal.jsonl"
    j.parent.mkdir(parents=True)
    rows = [{"ts": "2026-12-07T10:30:00+05:30", "event": "FILL_BUY", "side": "PE", "strike": 25800, "entry": 100.0,
             "lots": 4, "strategy": "sweep_reversal"}]  # fmt: skip
    j.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")
    (t,) = taken_trades("2026-12-07")
    assert t["status"] == "OPEN"
    assert "exit_ts" not in t
    rows.append({"ts": "2026-12-07T10:40:00+05:30", "event": "FILL_SELL_PART", "lots": 2, "exit": 115.0,
                 "reason": "FIRST_TARGET", "pnl": 1900.0})  # fmt: skip
    j.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")
    (t,) = taken_trades("2026-12-07")
    assert t["status"] == "TRAIL"
    assert t["legs"][0]["exit_premium"] == 115.0
    rows.append({"ts": "2026-12-07T11:05:00+05:30", "event": "FILL_SELL", "lots": 2, "exit": 125.0,
                 "reason": "TRAIL", "pnl": 3200.0})  # fmt: skip
    j.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")
    (t,) = taken_trades("2026-12-07")
    assert (t["status"], t["exit_ts"][11:16], t["exit_premium"], t["pnl"], t["lots"]) == (
        "TRAIL",
        "11:05",
        120.0,
        5100.0,
        4,
    )


def test_vwap_curve_has_a_point_every_minute() -> None:
    """Owner 2026-12-07: minutes the live view did not stamp get the candle VWAP; stamped ones are kept."""
    from gateway.app import fill_vwap_curve

    bars = [{"h": 101.0, "l": 99.0, "c": 100.0, "v": 10.0}, {"h": 103.0, "l": 101.0, "c": 102.0, "v": 30.0},
            {"h": 104.0, "l": 102.0, "c": 103.0, "v": 10.0}]  # fmt: skip
    body = {"bars": bars, "vwap_curve": {"values": [None, 101.7, None]}}
    fill_vwap_curve(body)
    assert body["vwap_curve"]["values"] == [100.0, 101.7, round((1000 + 3060 + 1030) / 50, 2)]


def test_taken_trade_carries_trailing_stop_moves(tmp_path, monkeypatch):
    """Owner 2026-12-14 11:39: every STOP_MOVED row reaches the chart with its futures level and estimated premium."""
    import json as _json

    from engine.plumbing import opportunities as op

    monkeypatch.setattr(op, "state_dir", lambda: tmp_path)
    (tmp_path / "agents").mkdir()
    rows = [
        {"ts": "2026-12-14T10:00:00+05:30", "event": "FILL_BUY", "side": "CE", "strike": 25900, "entry": 100.0,
         "stop": 80.0, "target": 140.0, "lots": 1, "entry_fut": 25950.0, "mgmt": {"stop_fut0": 25910.0}},
        {"ts": "2026-12-14T10:10:00+05:30", "event": "STOP_MOVED", "stop_fut": 25930.0, "reason": "TRAIL"},
        {"ts": "2026-12-14T10:20:00+05:30", "event": "STOP_MOVED", "stop_fut": 25960.0, "reason": "TRAIL"},
        {"ts": "2026-12-14T10:30:00+05:30", "event": "FILL_SELL", "exit": 120.0, "pnl": 1300.0, "reason": "STOP"},
    ]  # fmt: skip
    (tmp_path / "agents" / "agents_journal.jsonl").write_text("\n".join(_json.dumps(r) for r in rows))
    [t] = op.taken_trades("2026-12-14")
    mv = t["stop_moves"]
    assert [m["stop_fut"] for m in mv] == [25930.0, 25960.0]
    # 20 premium over 40 futures points = 0.5/pt: 20 pts adverse → 90; 10 pts in profit → 105
    assert [m["stop_premium"] for m in mv] == [90.0, 105.0]
    assert all(m["estimated"] for m in mv)
