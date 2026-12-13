"""The Options Desk on a recorded session: determinism, snapshot shape, and the §2.3A.1 expiry-day fixtures."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from engine.core import black76_greeks
from engine.opt.chain import IST
from engine.plumbing.recorder import Recorder
from tools.opt_replay import run

EXP = dt.date(2026, 12, 8)
EXP_EPOCH = "1765187400"


def chain_resp(spot: float, fp: float, t: float, oi_bump: dict[float, float]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = [{"option_type": "", "strike_price": -1, "ltp": spot, "fp": fp}]
    for k in range(25600, 26450, 50):
        for kind in ("CE", "PE"):
            g = black76_greeks(kind, spot, k, t, 0.12)
            assert g is not None
            px = round(max(g.price, 0.05), 2)
            oi: float = 200_000 + 50_000 * (kind == "CE") * (k >= 26100) + 50_000 * (kind == "PE") * (k <= 25900)
            oi += oi_bump.get(k, 0.0) if kind == "CE" else 0.0
            rows.append({
                "symbol": f"NSE:NIFTY26D08{k}{kind}", "option_type": kind, "strike_price": k, "ltp": px,
                "bid": round(px * 0.998, 2), "ask": round(px * 1.002, 2), "oi": oi, "oich": 0, "prev_oi": 200_000,
                "volume": 80_000, "greeks": {"delta": g.delta, "gamma": g.gamma, "theta": g.theta / 365,
                                             "vega": g.vega / 100, "iv": 12.0},
            })  # fmt: skip
    return {"s": "ok", "data": {"callOi": 1, "putOi": 1, "indiavixData": {"ltp": 13.0},
                                "expiryData": [{"date": "08-12-2026", "expiry": EXP_EPOCH, "expiry_flag": "W"}],
                                "optionsChain": rows}}  # fmt: skip


def make_session(root: Path) -> Path:
    day = dt.date(2026, 12, 3)
    rec = Recorder(root, day.isoformat())
    t0 = dt.datetime(2026, 12, 3, 9, 20, tzinfo=IST)
    meta = {"future": {"ticker": "NSE:NIFTY26DECFUT", "lot_size": 65, "tick": 0.1, "expiry": "2026-12-29",
                       "trading_session": "0915-1540"}}  # fmt: skip
    ns0 = int(t0.timestamp()) * 1_000_000_000
    for s in ("data", "chain"):
        rec.meta(s, ns0, meta)
    for i in range(60):  # 30 minutes of 6-second polls... every 30 s here, with ticks between
        ns = ns0 + i * 30_000_000_000
        spot = 26000.0 + (i % 7) - 3
        rec.json("data", ns - 1, 0, {"symbol": "NSE:NIFTY50-INDEX", "ltp": spot})
        rec.json("data", ns - 1, 0, {"symbol": "NSE:NIFTY26DECFUT", "ltp": spot + 40})
        t = ((dt.datetime.combine(EXP, dt.time(15, 30), IST) - (t0 + dt.timedelta(seconds=30 * i))).total_seconds()
             / 60 / 525_600)  # fmt: skip
        bump = {26200.0: 30_000.0 * (i > 40)}
        rec.json("chain", ns, 0, {"expiry_epoch": EXP_EPOCH, "resp": chain_resp(spot, spot + 40, t, bump)})
    rec.close()
    (root / day.isoformat() / "manifest.json").write_text("{}")
    return root / day.isoformat()


def test_replay_is_deterministic_and_publishes_the_snapshot(tmp_path: Path) -> None:
    s = make_session(tmp_path)
    a, b = run(s), run(s)
    assert a["chain_stream"] is True
    assert a["chains"] == 60
    assert a["digest"] == b["digest"]
    assert a["fp_identity"] == "NEAR_MONTH_FUTURE"
    lo, med, hi = a["iv_atm_min_med_max"]
    assert 0.10 < lo <= med <= hi < 0.14  # parity IV recovers the 12% the quotes were built at
    lv = a["last_levels"]
    assert len(lv["published"]) <= 6
    assert lv["gamma"]["flags"] == ["UNVALIDATED_CONVENTION"]  # OI_UNIT = UNITS from config (verified 2026-12-02)
    assert lv["max_pain"]["label"] == "CONTEXT_ONLY"
    assert a["last_filter"]["strikes_requested"] == 17


def test_old_sessions_without_a_chain_stream_say_so(tmp_path: Path) -> None:
    day = tmp_path / "2026-12-02"
    rec = Recorder(tmp_path, "2026-12-02")
    rec.meta("data", 1, {"future": {"ticker": "X", "lot_size": 65, "tick": 0.1, "expiry": "2026-12-29"}})
    rec.close()
    assert run(day)["chain_stream"] is False


def test_expiry_day_gamma_peak_sits_at_spot_not_fp() -> None:
    """§2.3A.1 case 3: two hours before a weekly expiry, spot 26,000, basis 40 — the gamma peak by the
    per-expiry reference is the 26000 strike; computing it at fp moves it one strike."""
    t = 120 / 525_600

    def gam(ref: float, k: float) -> float:
        g = black76_greeks("CE", ref, k, t, 0.12)
        assert g is not None
        return g.gamma

    def peak(ref: float) -> float:
        return float(max(range(25900, 26150, 50), key=lambda k: gam(ref, k)))

    assert peak(26000.0) == 26000.0
    assert peak(26040.0) == 26050.0
    assert gam(26000.0, 26000) == pytest.approx(max(gam(26000.0, k) for k in (25950, 26000, 26050)))


def test_liquidity_thresholds_are_contracts_scaled_to_the_feed_unit() -> None:
    """§3.2 thresholds are in contracts; Fyers reports units (verified), so the desk multiplies by LOT."""
    from engine.opt.desk import OptionsDesk
    from shared.config import startup

    cfg = startup()
    day = dt.date(2026, 12, 2)
    units = OptionsDesk(cfg, day, 65, None)
    assert units.oi_unit == "UNITS"
    assert units.lp.min_oi == float(cfg.opt.MIN_STRIKE_OI) * 65
    assert units.lp.min_volume == float(cfg.opt.MIN_STRIKE_VOLUME) * 65
    contracts = OptionsDesk(cfg, day, 65, None, oi_unit="CONTRACTS")
    assert contracts.lp.min_oi == float(cfg.opt.MIN_STRIKE_OI)


def test_a_secondary_expiry_chain_never_replaces_the_trade_expiry_snapshot() -> None:
    """Owner 2026-12-14 05:04: the next-expiry chain (every Nth poll) briefly replaced the desk's snapshot."""
    from engine.opt.chain import parse_chain
    from engine.opt.desk import OptionsDesk
    from shared.config import startup

    desk = OptionsDesk(startup(), dt.date(2026, 12, 3), 65, dt.date(2026, 12, 29))
    t0 = dt.datetime(2026, 12, 3, 10, 0, tzinfo=IST).timestamp()
    desk.on_spot(26000.0, t0)
    desk.on_fut(26040.0, t0)
    desk.on_chain(parse_chain(chain_resp(26000.0, 26040.0, 0.01, {}), int(t0 * 1e9), EXP_EPOCH), t0)
    before = dict(desk.snapshot())
    iv_before, ident = desk.iv_atm, desk.identity_expiry
    nxt = chain_resp(26000.0, 26040.0, 0.03, {26200.0: 90_000.0})
    nxt["data"]["expiryData"] = [{"date": "15-12-2026", "expiry": "1765792200", "expiry_flag": "W"}]
    desk.on_chain(parse_chain(nxt, int((t0 + 30) * 1e9), "1765792200"), t0 + 30, primary=False)
    assert desk.snapshot() == before
    assert desk.iv_atm == iv_before
    assert desk.identity_expiry == ident
    assert len(desk.oi_an.exp) == 2  # the next expiry still reaches the cross-expiry OI history
