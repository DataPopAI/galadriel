"""Phase 4 plumbing tests (BUILD_PLAN 4.1-4.10). No market data is simulated: recorder and replay
tests carry opaque bytes, and the symbol-master test uses rows copied from the live Fyers file."""

from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from engine.plumbing.boundary import DeskBoundary, DeskState, HardHaltError
from engine.plumbing.budget import ApiBudget, Category, Limits, Priority, RateLimitGuard, chain_refresh_sec
from engine.plumbing.bus import EventBus
from engine.plumbing.clock import IST
from engine.plumbing.feeds import decode_tbt, to_ns
from engine.plumbing.fyers_auth import AuthError, LoginState, TokenRecord, TokenStore, auth_check
from engine.plumbing.monitors import ClockState, ClockSync, Heartbeat, LoopBudget, LoopState
from engine.plumbing.nodes import DagError, Kind, NodeRegistry, Outcome
from engine.plumbing.recorder import Kind as RecKind
from engine.plumbing.recorder import Recorder, read_stream
from engine.plumbing.replay import merged, replay
from engine.plumbing.session import (
    STEPS,
    LadderInputs,
    PrepStatus,
    Rung,
    SessionControl,
    derive_rung,
    prepare_session,
)
from engine.plumbing.supervisor import Backoff, GapTracker, MarketHours
from engine.plumbing.symbols import SymbolError, SymbolMaster, parse_master
from engine.plumbing.wal import Wal, read_wal

# --- 4.2 budget ------------------------------------------------------------------------------------

STANDARD = Limits(5, 50, 5000)


def _budget() -> ApiBudget:
    return ApiBudget({Category.DATA: STANDARD}, 0.80)


def test_budget_runs_at_80_percent_of_the_plan() -> None:
    assert STANDARD.scaled(0.8) == Limits(4, 40, 4000)


def test_budget_refuses_the_request_that_would_breach_a_window() -> None:
    b = _budget()
    assert all(b.try_acquire(Category.DATA, Priority.CHAIN, 0.0) for _ in range(4))
    assert not b.try_acquire(Category.DATA, Priority.CHAIN, 0.5)  # 5th in the same second: never sent
    assert b.wait_hint(Category.DATA, Priority.CHAIN, 0.5) == pytest.approx(0.5)
    assert b.try_acquire(Category.DATA, Priority.CHAIN, 1.01)  # the second rolled over


def test_minute_window_binds_after_per_second_room() -> None:
    b = _budget()
    sent = sum(b.try_acquire(Category.DATA, Priority.QUOTES, t * 0.26) for t in range(200))
    assert sent == 40  # 40/min at 80% of 50


def test_lower_priority_yields_to_a_waiting_higher_one() -> None:
    b = _budget()
    b.mark_waiting(Category.DATA, Priority.ENTRY, +1)
    assert not b.try_acquire(Category.DATA, Priority.HISTORY, 0.0)
    assert b.try_acquire(Category.DATA, Priority.ENTRY, 0.0)
    b.mark_waiting(Category.DATA, Priority.ENTRY, -1)
    assert b.try_acquire(Category.DATA, Priority.HISTORY, 0.0)


def test_first_429_halves_non_protective_and_a_second_stops_all_but_protective() -> None:
    b = _budget()
    g = RateLimitGuard(b)
    assert g.on_http_429() == "RATE_LIMIT_HIT"
    assert sum(b.try_acquire(Category.DATA, Priority.CHAIN, 0.0) for _ in range(10)) == 2  # 4 halved
    assert b.try_acquire(Category.DATA, Priority.PROTECTIVE, 0.0)  # protective keeps its full window
    assert g.on_http_429() == "RATE_LIMIT_HALT"
    assert not b.try_acquire(Category.DATA, Priority.ENTRY, 5.0)
    assert b.try_acquire(Category.DATA, Priority.PROTECTIVE, 5.0)


def test_chain_refresh_is_derived_from_the_plan() -> None:
    table = {"STANDARD": 6, "PRIME": 3}
    assert chain_refresh_sec("STANDARD", table) == 6
    assert chain_refresh_sec("PRIME", table) == 3


# --- 4.5 nodes, DAG, bus ---------------------------------------------------------------------------


def test_function_never_runs_without_its_inputs() -> None:
    reg = NodeRegistry()
    calls: list[int] = []
    reg.register("cvd.slope", "ob", Kind.DATUM)
    reg.register("flow.fi", "ob", Kind.DATUM)

    @reg.node("flow.F", "exe", depends_on=["cvd.slope", "flow.fi"], family="FLOW")
    def f(slope: float, fi: float) -> float:
        calls.append(1)
        return slope + fi

    reg.validate()
    reg.set_datum("cvd.slope", 0.4, 1)
    reg.set_datum("flow.fi", None, 1)
    out = reg.evaluate("flow.F", 2)
    assert out.outcome is Outcome.MISSING
    assert out.missing == ("flow.fi",)
    assert calls == []
    reg.set_datum("flow.fi", 0.1, 3)
    assert reg.evaluate("flow.F", 4).value == pytest.approx(0.5)


def test_degenerate_is_null_not_zero() -> None:
    reg = NodeRegistry()
    reg.register("a", "ob", Kind.DATUM)
    reg.register("ratio", "ob", Kind.DERIVED, ["a"], fn=lambda a: None)
    reg.set_datum("a", 0.0, 1)
    assert reg.evaluate("ratio", 2).outcome is Outcome.DEGENERATE


def test_dag_rejects_cycles_unknown_inputs_and_double_producers() -> None:
    reg = NodeRegistry()
    reg.register("x", "ob", Kind.DERIVED, ["y"], fn=lambda y: y)
    reg.register("y", "ind", Kind.DERIVED, ["x"], fn=lambda x: x)
    with pytest.raises(DagError, match="cycle"):
        reg.validate()
    reg2 = NodeRegistry()
    reg2.register("x", "ob", Kind.DERIVED, ["nope"], fn=lambda n: n)
    with pytest.raises(DagError, match="unregistered"):
        reg2.validate()
    with pytest.raises(DagError, match="one producer"):
        reg2.register("x", "ind", Kind.DATUM)


def test_graph_hash_lets_start_compare_instead_of_traverse() -> None:
    reg = NodeRegistry()
    reg.register("a", "ob", Kind.DATUM)
    h = reg.validate()
    reg.assert_unchanged(h)
    reg.register("b", "ob", Kind.DERIVED, ["a"], fn=lambda a: a)
    with pytest.raises(DagError, match="changed since deploy"):
        reg.assert_unchanged(h)


def test_bus_drops_oldest_and_discards_stale_events_and_counts_both() -> None:
    bus = EventBus(max_age_ms=500)
    sub = bus.subscribe("exe", {"ob.absorption"}, maxlen=3)
    for i in range(5):
        bus.publish("ob.absorption", i * 1_000_000, i)
    assert sub.dropped_overflow == 2
    fresh = sub.drain(now_ns=300_000_000 + 2_000_000)  # 0.3 s later: everything fresh
    assert [e.payload for e in fresh] == [2, 3, 4]
    bus.publish("ob.absorption", 0, "old")
    assert sub.drain(now_ns=600_000_000) == []
    assert sub.dropped_stale == 1
    assert bus.drops() == {"exe": 3}


# --- 4.6 boundary ------------------------------------------------------------------------------------


def test_a_desk_exception_degrades_that_desk_only() -> None:
    reg = NodeRegistry()
    reg.register("ob.price", "ob", Kind.DATUM)
    reg.register("ind.vwap", "ind", Kind.DERIVED, ["ob.price"], fn=lambda p: 1 / 0)
    reg.register("ob.mid", "ob", Kind.DERIVED, ["ob.price"], fn=lambda p: p)
    reg.set_datum("ob.price", 25500.0, 1)
    b = DeskBoundary(reg)
    out = b.run("ind", 2)
    assert [v.outcome for v in out] == [Outcome.EXCEPTION]
    assert b.health["ind"].state is DeskState.DEGRADED
    assert "ZeroDivisionError" in (b.health["ind"].last_error or "")
    ob = b.run("ob", 3)
    assert ob[0].value == 25500.0  # the orderbook desk kept working
    assert b.health["ob"].state is DeskState.OK


def test_feed_and_execution_gateway_failures_are_a_hard_halt() -> None:
    reg = NodeRegistry()
    with pytest.raises(HardHaltError):
        DeskBoundary(reg).run("feed", 1, compute=lambda: 1 / 0)


# --- 4.7 WAL -------------------------------------------------------------------------------------------


def test_wal_is_fsynced_jsonl_and_survives_a_torn_line(tmp_path: Path) -> None:
    wal = Wal(tmp_path, "2026-12-02-engine")
    wal.append("decision_log", {"decision_id": "D-1", "action": "REFUSE"}, 10)
    wal.append("decision_log", {"decision_id": "D-2", "action": "REFUSE"}, 11)
    wal.close()
    with wal.path.open("ab") as fh:
        fh.write(b'{"seq": 3, "ts_ns": 12, "tab')  # crash mid-write
    recs = list(read_wal(wal.path))
    assert [r.wal_id for r in recs] == ["2026-12-02-engine:1", "2026-12-02-engine:2"]
    assert oct(os.stat(wal.path).st_mode & 0o777) == "0o600"


def test_wal_refuses_unknown_tables(tmp_path: Path) -> None:
    wal = Wal(tmp_path, "w")
    with pytest.raises(ValueError, match="not a WAL table"):
        wal.append("pg_authid", {"x": 1}, 1)


def test_wal_sequence_continues_after_restart(tmp_path: Path) -> None:
    w1 = Wal(tmp_path, "w")
    w1.append("terminal_log", {"message": "a"}, 1)
    w1.close()
    w2 = Wal(tmp_path, "w")
    assert w2.append("terminal_log", {"message": "b"}, 2).wal_id == "w:2"


# --- 4.8 monitors -----------------------------------------------------------------------------------


def test_clock_sync_thresholds() -> None:
    c = ClockSync(250, 1000, 2000)
    assert c.state() is ClockState.UNKNOWN
    for i in range(5):
        c.observe(exchange_ns=i * 10**9, local_ns=i * 10**9 + 100_000_000)  # +100 ms
    assert c.state() is ClockState.OK
    for i in range(50):  # the local clock 1.2 s fast: EVERY message, the fastest included, is +1.2 s
        c.observe(exchange_ns=i * 10**9, local_ns=i * 10**9 + 1_200_000_000)
    assert c.state() is ClockState.BLOCK
    for i in range(50):  # clock 2.5 s slow: a negative envelope
        c.observe(exchange_ns=i * 10**9, local_ns=i * 10**9 - 2_500_000_000)
    assert c.state() is ClockState.HALT


def test_feed_delay_is_not_clock_drift() -> None:
    """2026-12-03: Fyers TBT feed_time a median ~1.09 s behind receipt while the VPS was on NTP to 0.3 ms
    (whole-second timestamps + conflated frames). That is feed latency, not a wrong clock."""
    c = ClockSync(250, 1000, 2000)
    for i in range(50):
        c.observe(exchange_ns=i * 10**9, local_ns=i * 10**9 + 60_000_000 + (i * 37 % 50) * 40_000_000)
    assert c.feed_latency_ms is not None
    assert c.feed_latency_ms > 900  # median ~1 s of delay
    assert c.drift_ms == 60.0  # the fastest message: latency floor, clock fine
    assert c.state() is ClockState.OK


def test_loop_budget_throttles_the_ui_then_flags_overload() -> None:
    lb = LoopBudget(200)
    assert lb.record(250, 0.0) is LoopState.OK
    assert lb.record(250, 10.0) is LoopState.UI_THROTTLED
    assert lb.record(250, 20.0) is LoopState.ENGINE_OVERLOADED
    assert lb.record(150, 21.0) is LoopState.OK


def test_heartbeat_absence_blocks_entries_then_flattens() -> None:
    hb = Heartbeat(timeout_sec=60, absent_flat_min=30)
    assert not hb.present(0.0)
    hb.beat(100.0)
    assert hb.present(150.0)
    assert not hb.present(161.0)
    assert not hb.flat_due(161.0 + 29 * 60)
    assert hb.flat_due(160.0 + 30 * 60)


# --- 4.10 readiness ladder and START preparation ------------------------------------------------------


def test_sixteen_steps_in_spec_order_with_the_spec_blocking_set() -> None:
    assert [s.n for s in STEPS] == list(range(1, 17))
    assert {s.n for s in STEPS if s.blocking} == {1, 2, 3, 4, 5, 11, 12, 13, 14}


def test_unbuilt_blocking_steps_refuse_start_honestly() -> None:
    ok = lambda: (PrepStatus.OK, (), "")  # noqa: E731
    report = prepare_session({"fyers_auth": ok, "symbol_master": ok, "connect_feeds": ok})
    assert not report.ready
    assert report.refused_by is not None
    assert report.refused_by.name == "calendar_and_market_status"
    assert report.refused_by.status is PrepStatus.NOT_BUILT


def test_a_failing_blocking_step_stops_preparation_and_names_itself() -> None:
    def bad() -> tuple[PrepStatus, tuple[str, ...], str]:
        raise RuntimeError("profile call 401")

    report = prepare_session({"fyers_auth": bad})
    assert report.refused_by is not None
    assert report.refused_by.name == "fyers_auth"
    assert "401" in report.refused_by.detail
    assert len(report.results) == 1


def test_ingest_only_skips_trading_steps() -> None:
    report = prepare_session({}, ingest_only=True)
    skipped = {r.name for r in report.results if r.status is PrepStatus.SKIPPED}
    assert skipped == {
        "preflight_gates",
        "broker_reconciliation",
        "risk_state",
        "strategies",
        "session_mode",
        "preopen_analysis",
        "morning_read",
    }


def test_rung_is_derived() -> None:
    base = LadderInputs(
        start_pressed=True,
        prepared=True,
        trading_armed=True,
        feeds_connected=True,
        ticks_arriving=True,
        er_bars=30,
        er_window=30,
        auction_state_known=True,
        feeds_healthy=True,
        all_preconditions=True,
    )
    assert derive_rung(replace(base, start_pressed=False)) is Rung.BOOT
    assert derive_rung(replace(base, prepared=False)) is Rung.PREPARING
    assert derive_rung(replace(base, ticks_arriving=False)) is Rung.READY
    assert derive_rung(replace(base, er_bars=18)) is Rung.ACCUMULATING
    assert derive_rung(replace(base, all_preconditions=False)) is Rung.ARMED
    assert derive_rung(base) is Rung.TRADING
    assert derive_rung(replace(base, ingest_only=True)) is Rung.ACCUMULATING


def test_stop_latches_kill_switch_and_restart_disarms() -> None:
    sc = SessionControl()
    sc.stop()
    assert sc.start(lambda: prepare_session({})) == "REFUSED: KILL_SWITCH latched; owner must clear it"
    sc.clear_kill_switch()
    sc.start(lambda: prepare_session({}))
    assert not sc.trading_armed  # unbuilt blocking steps: not armed
    sc.after_restart()
    assert not sc.start_pressed


# --- 4.4 recorder and 4.9 replay -----------------------------------------------------------------------


def test_recorder_round_trip_with_gaps_and_meta(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, "2026-12-02")
    rec.meta("tbt", 1, {"future": "NSE:NIFTY26DECFUT"})
    rec.raw("tbt", 2, 1_000, b"\x00\x01opaque")
    rec.gap("tbt", 3, True, "disconnected")
    rec.flush()
    rec.raw("tbt", 4, 2_000, b"\xff")
    rec.gap("tbt", 5, False, "data resumed")
    summary = rec.close()
    got = list(read_stream(tmp_path / "2026-12-02" / "tbt.galrec"))
    assert [r.kind for r in got] == [RecKind.META, RecKind.RAW, RecKind.GAP_START, RecKind.RAW, RecKind.GAP_END]
    assert got[1].payload == b"\x00\x01opaque"
    assert got[1].exch_ns == 1_000
    assert got[2].json() == {"reason": "disconnected"}
    assert summary["tbt"]["records"] == 5


def test_a_truncated_final_frame_does_not_lose_earlier_frames(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, "d")
    rec.raw("tbt", 1, 0, b"a")
    rec.flush()
    rec.raw("tbt", 2, 0, b"b")
    rec.close()
    path = tmp_path / "d" / "tbt.galrec"
    data = path.read_bytes()
    path.write_bytes(data[:-3])  # crash mid-frame
    assert [r.payload for r in read_stream(path)] == [b"a"]


def test_replay_merges_streams_deterministically(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, "d")
    for ns, stream in ((1, "tbt"), (3, "data"), (3, "tbt"), (5, "data"), (9, "order")):
        rec.json(stream, ns, 0, {"ns": ns, "s": stream})
    rec.close()
    order = [(s, r.local_ns) for s, r in merged(tmp_path / "d")]
    assert order == [("tbt", 1), ("data", 3), ("tbt", 3), ("data", 5), ("order", 9)]  # ties: stream name

    def run() -> list[tuple[str, int, int]]:
        seen: list[tuple[str, int, int]] = []
        replay(tmp_path / "d", lambda s, r, clock: seen.append((s, r.local_ns, clock.now_ns())))
        return seen

    assert run() == run()


def test_replay_speed_sleeps_by_the_recorded_gaps(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, "d")
    rec.json("data", 0, 0, {})
    rec.json("data", 2_000_000_000, 0, {})
    rec.close()
    slept: list[float] = []
    replay(tmp_path / "d", lambda *a: None, speed=10.0, sleep=slept.append)
    assert slept == [pytest.approx(0.2)]


# --- 4.3 feeds and supervisor -----------------------------------------------------------------------


def test_decode_tbt_reads_snapshot_flag_ticker_and_exchange_time() -> None:
    from fyers_apiv3.FyersWebsocket import msg_pb2  # spec-lint: allow GAL003 builds a protocol frame to decode

    msg = msg_pb2.SocketMessage()
    msg.snapshot = True
    feed = msg.feeds["NSE:NIFTY26DECFUT"]
    feed.ticker = "NSE:NIFTY26DECFUT"
    feed.feed_time.value = 1_796_200_000_123  # ms
    frame = decode_tbt(msg.SerializeToString())
    assert frame.snapshot
    assert frame.tickers == ("NSE:NIFTY26DECFUT",)
    assert frame.exch_ns == 1_796_200_000_123_000_000
    err = msg_pb2.SocketMessage()
    err.error = True
    err.msg = "invalid token"
    assert decode_tbt(err.SerializeToString()).error == "invalid token"


@pytest.mark.parametrize(
    ("t", "ns"),
    [(1_796_200_000, 1_796_200_000_000_000_000), (1_796_200_000_123, 1_796_200_000_123_000_000), (0, 0)],
)
def test_exchange_time_units_are_normalised(t: int, ns: int) -> None:
    assert to_ns(t) == ns


def test_market_hours_come_from_the_master_field() -> None:
    h = MarketHours.from_master("0915-1540|1815-1915:")
    assert (h.open, h.close) == (dt.time(9, 15), dt.time(15, 40))
    assert h.is_open(dt.time(9, 15))
    assert not h.is_open(dt.time(15, 40))


def test_gaps_only_open_in_market_hours_and_close_on_data() -> None:
    events: list[tuple[str, bool, str]] = []
    g = GapTracker("tbt", 2.0, lambda s, st, why: events.append((s, st, why)))
    assert not g.check(False, None, False)  # before the open silence is normal
    assert g.check(True, 5.0, True)
    assert g.check(True, 6.0, True)  # still the same gap
    assert not g.check(True, 0.1, True)
    assert [e[1] for e in events] == [True, False]
    assert g.gaps == 1


def test_backoff_doubles_to_a_cap_and_resets() -> None:
    b = Backoff(1.0, 4.0)
    b.schedule(0.0)
    assert not b.due(0.5)
    assert b.due(1.0)
    b.schedule(1.0)
    assert b.due(3.0)  # 2 s
    b.schedule(3.0)
    assert not b.due(6.9)
    assert b.due(7.0)  # 4 s cap
    b.reset()
    b.schedule(10.0)
    assert b.due(11.0)


# Rows copied verbatim from https://public.fyers.in/sym_details/NSE_FO.csv and NSE_CM.csv on 2026-12-02.
MASTER_ROWS = """\
101126122958875,NIFTY 29 Dec 26 FUT,11,65,0.1,,0915-1540|1815-1915:,2026-11-30,1798539000,NSE:NIFTY26DECFUT,10,11,58875,NIFTY,26000,-1.0,XX,101000000026000,None,0,0.0
101127012554749,NIFTY 25 Jan 27 FUT,11,65,0.1,,0915-1540|1815-1915:,2026-11-30,1800871800,NSE:NIFTY27JANFUT,10,11,54749,NIFTY,26000,-1.0,XX,101000000026000,None,0,0.0
101126120135036,NIFTY 01 Dec 26 17550 CE,14,65,0.05,,0915-1540|1815-1915:,2026-11-30,1796119800,NSE:NIFTY26D0117550CE,10,11,35036,NIFTY,26000,17550.0,CE,101000000026000,None,0,0.0
101126120135038,NIFTY 01 Dec 26 17600 CE,14,65,0.05,,0915-1540|1815-1915:,2026-11-30,1796119800,NSE:NIFTY26D0117600CE,10,11,35038,NIFTY,26000,17600.0,CE,101000000026000,None,0,0.0
101000000026017,INDIAVIX-INDEX,10,0,0.01,,0915-1530|1815-1915:,2018-10-29,,NSE:INDIAVIX-INDEX,10,10,26017,INDIAVIX,26017,-1.0,XX,101000000026017,None,0,0.0
101000000026000,NIFTY50-INDEX,10,0,0.05,,0915-1530|1815-1915:,2026-11-30,,NSE:NIFTY50-INDEX,10,10,26000,NIFTY,26000,-1.0,XX,101000000026000,None,0,0.0
"""


def test_symbol_master_reads_lot_tick_expiry_and_symbols() -> None:
    m = SymbolMaster(parse_master(MASTER_ROWS))
    fut = m.near_future("NIFTY", dt.date(2026, 12, 2))
    assert fut.ticker == "NSE:NIFTY26DECFUT"
    assert fut.lot_size == 65
    assert fut.tick_size == 0.1
    assert fut.expiry == dt.date(2026, 12, 29)
    assert m.near_future("NIFTY", dt.date(2026, 12, 30)).ticker == "NSE:NIFTY27JANFUT"
    assert m.index("NIFTY").ticker == "NSE:NIFTY50-INDEX"
    assert m.index("INDIAVIX").ticker == "NSE:INDIAVIX-INDEX"
    opt = m.get("NSE:NIFTY26D0117550CE")
    assert (opt.kind, opt.strike, opt.tick_size, opt.expiry) == ("CE", 17550.0, 0.05, dt.date(2026, 12, 1))
    assert m.option_expiries("NIFTY", dt.date(2026, 12, 2)) == []  # the 1 Dec weekly has expired
    with pytest.raises(SymbolError):
        m.index("BANKNIFTY")


# --- 4.1 auth ------------------------------------------------------------------------------------------


def test_token_is_encrypted_at_rest_with_mode_600(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "t.enc", "s" * 64)
    rec = TokenRecord("APPID-200", "secret-token-value", 1_796_190_000_000_000_000, "PROD")
    store.save(rec)
    raw = (tmp_path / "t.enc").read_bytes()
    assert b"secret-token-value" not in raw
    assert oct(os.stat(tmp_path / "t.enc").st_mode & 0o777) == "0o600"
    assert store.load() == rec
    assert TokenStore(tmp_path / "t.enc", "x" * 64).load() is None  # wrong key: unreadable, not an error


def test_auth_check_honours_the_0630_ist_daily_expiry() -> None:
    def ns(y: int, mo: int, d: int, h: int, mi: int) -> int:
        return int(dt.datetime(y, mo, d, h, mi, tzinfo=IST).timestamp() * 1e9)

    rec = TokenRecord("APPID-200", "t", ns(2026, 12, 2, 8, 40), "PROD")
    assert rec.expires_at == dt.datetime(2026, 12, 3, 6, 30, tzinfo=IST)
    assert auth_check(rec, ns(2026, 12, 2, 15, 0), live_probe=False)
    assert auth_check(rec, ns(2026, 12, 3, 0, 5), live_probe=False)  # the night job after midnight
    with pytest.raises(AuthError, match="expired at 2026-12-03 06:30"):
        auth_check(rec, ns(2026, 12, 3, 8, 0), live_probe=False)
    early = TokenRecord("APPID-200", "t", ns(2026, 12, 2, 1, 15), "PROD")  # issued before 06:30
    assert early.expires_at == dt.datetime(2026, 12, 2, 6, 30, tzinfo=IST)
    with pytest.raises(AuthError, match="expired"):
        auth_check(early, ns(2026, 12, 2, 8, 50), live_probe=False)
    with pytest.raises(AuthError, match="no Fyers token"):
        auth_check(None, ns(2026, 12, 2, 15, 0), live_probe=False)


def test_login_state_is_single_use_and_expires() -> None:
    ls = LoginState()
    s = ls.issue(now=0.0)
    assert ls.consume(s, now=10.0)
    assert not ls.consume(s, now=11.0)
    s2 = ls.issue(now=0.0)
    assert not ls.consume(s2, now=601.0)
    assert not ls.consume("forged", now=1.0)


def test_gateway_login_redirects_with_state_and_refuses_forged_callbacks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.setenv("GALADRIEL_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("FYERS_APP_ID", "TESTAPP-200")
    monkeypatch.setenv("FYERS_REDIRECT_URL", "https://trade.blemai.app/fyers/callback")
    monkeypatch.setenv("DASHBOARD_LOGIN_SECRET", "k" * 64)
    from gateway.app import app

    client = TestClient(app)
    r = client.get("/fyers/login", follow_redirects=False)
    assert r.status_code == 302
    loc = r.headers["location"]
    assert "client_id=TESTAPP-200" in loc
    assert "state=" in loc
    assert "redirect_uri=https%3A%2F%2Ftrade.blemai.app%2Ffyers%2Fcallback" in loc
    bad = client.get("/fyers/callback", params={"auth_code": "x", "state": "forged", "s": "ok"})
    assert bad.status_code == 400
    assert "refused" in bad.text
    # a real sign-in returns to the dashboard itself (owner 2026-12-12: no blank page after the PIN)
    import gateway.app as ga

    st = ga._states.issue()
    monkeypatch.setattr(ga, "exchange_auth_code", lambda *a: (_ for _ in ()).throw(ga.AuthError("nope")))
    r = client.get("/fyers/callback", params={"auth_code": "x", "state": st, "s": "ok"}, follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (303, "/?fyers=exchange_failed")
    st = ga._states.issue()
    r = client.get("/fyers/callback", params={"state": st, "s": "fail"}, follow_redirects=False)
    assert r.headers["location"] == "/?fyers=no_code"
    health = client.get("/health").json()
    assert health == {"status": "ok", "fyers_token_today": False}
    assert json.loads(json.dumps(health))  # plain JSON, nothing secret
