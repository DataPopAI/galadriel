"""Values set 2026-12-02 on the owner's delegation: event calendar windows, ATR wiring, exit tables."""

from __future__ import annotations

import datetime as dt

from engine.opt.vol import events_in_hold, iv_crush
from shared.config import startup

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def test_rbi_decision_falls_inside_a_hold_that_spans_it() -> None:
    cal = dict(startup().opt.EVENT_CALENDAR)
    assert events_in_hold(cal, dt.datetime(2026, 12, 4, 9, 35, tzinfo=IST), 30) is True  # 09:35 + 30 > 10:00
    assert events_in_hold(cal, dt.datetime(2026, 12, 4, 9, 25, tzinfo=IST), 30) is False
    assert events_in_hold(cal, dt.datetime(2026, 12, 4, 12, 0, tzinfo=IST), 20) is True  # press conference window
    assert events_in_hold(cal, dt.datetime(2026, 12, 4, 12, 31, tzinfo=IST), 20) is False
    assert events_in_hold(None, dt.datetime(2026, 12, 4, 10, 0, tzinfo=IST), 20) is None
    risk, flags = iv_crush(65.0, None, 0.15, True, None, False)
    assert risk is True
    assert "IV_CRUSH_RISK" in flags


def test_exit_tables_keep_the_r_exit_shape() -> None:
    exe = startup().exe
    for name, base in (("ACCEPT_EXIT_TABLE", exe.ACCEPT_EXIT), ("DRYUP_EXIT_TABLE", exe.DRYUP_EXIT)):
        t = getattr(exe, name)
        assert t["AT_LEVEL_IMBALANCE"]["threshold"] == base  # anchored like R_EXIT (§9.2G.6)
        assert t["OPEN_SPACE_IMBALANCE"]["signals"] == 3
        assert all(0 < c["threshold"] < 1 for c in t.values())


def test_atr_period_feeds_the_orderbook_and_indicators() -> None:
    from engine.ind.desk import IndicatorsDesk
    from engine.ob.desk import OrderbookDesk
    from engine.ob.footprint import Bar

    cfg = startup()
    ob = OrderbookDesk(cfg, "X", 0.05, 65, dt.date(2026, 12, 2), dt.time(9, 15), dt.time(15, 40))
    ind = IndicatorsDesk(cfg, "X", 0.05, ob.session_date, dt.time(9, 15), dt.time(15, 40))
    ind.attach(ob)
    t0 = int(dt.datetime(2026, 12, 2, 9, 15, tzinfo=IST).timestamp() * 1e9)
    for i in range(14):
        px = 500_000 + i * 20  # ticks
        ob._on_bar_close(Bar(t0 + i * 60_000_000_000, px, px + 100, px - 100, px))
    assert ob.atr_for_traps is not None
    assert ind.atr_1min == ob.atr_for_traps
