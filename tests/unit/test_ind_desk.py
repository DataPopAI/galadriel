"""Indicators Desk live wiring: tests 6, 13, 16, 17, the footprint identity, and ob ↔ ind integration."""

from __future__ import annotations

import ast
import datetime as dt
import json
import random
from pathlib import Path

from engine.ind.desk import IndicatorsDesk, PriorContext
from engine.ob.desk import OrderbookDesk
from engine.plumbing.tbt_decode import DepthUpdate, LevelUpdate
from shared.config import startup

ROOT = Path(__file__).resolve().parents[2]
S = 1_000_000_000
MIN = 60 * S
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAY = dt.date(2026, 12, 2)
OPEN = int(dt.datetime(2026, 12, 2, 9, 15, tzinfo=IST).timestamp()) * S


def _ind(prior: PriorContext | None = None) -> IndicatorsDesk:
    return IndicatorsDesk(startup(), "NSE:NIFTY26DECFUT", 0.1, DAY, dt.time(9, 15), dt.time(15, 40), prior=prior)


def test_16_degraded_publication_with_nothing() -> None:
    d = _ind()
    snap = d.snapshot(OPEN + 5 * S)
    assert snap["vwap"]["session"]["value"] is None
    assert snap["vwap"]["session"]["bands"] is None
    assert snap["profile"]["session"]["poc"] is None
    assert snap["auction"]["auction_state"] == "UNDEFINED"
    assert {"PRINTS_UNAVAILABLE", "HISTORY_UNAVAILABLE"} <= set(snap["quality"]["flags"])
    assert snap["quality"]["degraded"] is True
    assert snap["ts_input"] is None
    json.dumps(snap)  # serialisable, no NaN


def test_13_and_17_developing_flag_and_input_timestamps() -> None:
    d = _ind(PriorContext(trailing_full_vols=[1_000_000.0] * 20))
    t = OPEN + 10 * MIN
    for i in range(50):
        d.on_print(260000 + (i % 9) * 10, 65, "BUY" if i % 2 else "SELL", t + i * S)
    snap = d.snapshot(t + 100 * S)
    assert "PROFILE_DEVELOPING" in snap["quality"]["flags"]
    assert snap["ts_input"].startswith("2026-12-02T09:25:49")  # last print, not the publication time
    assert snap["vwap"]["session"]["value"] is not None
    assert snap["vwap"]["session"]["tier"] == "TICK"


def test_6_drift_escalates_when_prints_are_dropped() -> None:
    rng = random.Random(5)
    prints = [(260000 + rng.randint(-300, 300), rng.choice((65, 130)), OPEN + i * S) for i in range(4000)]
    full = _ind()
    for px, q, ts in prints:
        full.on_print(px, q, "BUY", ts)
    atp = full.session.value()
    assert atp is not None
    full.on_feed(atp, full.session.w, prints[-1][2])
    assert full.snapshot(prints[-1][2])["vwap"]["drift"] < 1e-6

    def dropped(frac: float, side_hi: bool) -> list[str]:
        d = _ind()
        for px, q, ts in prints:
            # drop the top (or bottom) frac of prices: a biased loss, which is what moves the VWAP
            if (px > 260000 + 300 * (1 - 2 * frac)) if side_hi else False:
                continue
            d.on_print(px, q, "BUY", ts)
        d.on_feed(atp, full.session.w, prints[-1][2])
        return list(d.snapshot(prints[-1][2])["quality"]["flags"])

    assert "VWAP_DRIFT" in dropped(0.05, True)
    assert "VWAP_UNRELIABLE" in dropped(0.25, True)


def test_profile_equals_the_footprint_summed_over_bars() -> None:
    """§5.1: one store of record — the live profile and the footprint grid agree bucket for bucket."""
    ob = OrderbookDesk(startup(), "NSE:NIFTY26DECFUT", 0.1, 65, DAY, dt.time(9, 15), dt.time(15, 40))
    ind = _ind()
    ind.attach(ob)
    t0 = OPEN + 15 * MIN
    lv = (LevelUpdate("BID", 0, 2606600, 6500, 10), LevelUpdate("ASK", 0, 2606700, 6500, 10))
    ob.on_depth(DepthUpdate(ob.ticker, True, 1, t0, None, None, lv), t0)
    vol = 1_000_000
    ob.on_quote({"symbol": ob.ticker, "ltp": 26067.0, "vol_traded_today": vol, "last_traded_time": t0 // S}, t0, t0)
    rng = random.Random(9)
    for i in range(1, 300):
        t = t0 + i * S
        vol += 65 * rng.randint(1, 5)
        px = 26067.0 + rng.randint(-120, 120) * 0.1
        ob.on_quote({"symbol": ob.ticker, "ltp": px, "vol_traded_today": vol, "last_traded_time": t // S}, t, t)
    ob.publish_snapshot(t0 + 400 * S)  # closes the last bar
    grid: dict[int, float] = {}
    for b in ob.fp.bars:
        for k, c in b.cells.items():
            grid[k // ind.bucket_ticks] = grid.get(k // ind.bucket_ticks, 0.0) + c.bid_vol + c.ask_vol + c.uncl
    prof = {k: ind.profile.vol(k) for k in ind.profile.keys() if ind.profile.vol(k)}  # noqa: SIM118
    assert prof == grid
    assert len(ind.bars) == len(ob.fp.bars)  # every completed bar reached the Indicators Desk
    pi = ind.profile_input(t0 + 400 * S)
    ob.profile = pi
    snap = ob.publish_snapshot(t0 + 401 * S)
    assert snap["profile_passthrough"]["available"] is True
    assert snap["profile_passthrough"]["poc"] == ind.snapshot(t0 + 401 * S)["profile"]["session"]["poc"]


def test_29_scope_boundary_no_adx_atr_or_rv_here() -> None:
    for f in (ROOT / "engine" / "ind").glob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        names = {n.name.lower() for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
        assert not {n for n in names if n.startswith(("adx", "atr", "wilder", "realized_vol", "rv_"))}, f.name
