"""Swing S/R (owner 2026-12-21 13:55): the S/R engine's method on swing inputs, top 3 a side."""

from __future__ import annotations

import datetime as dt
import itertools
import math

from engine.ind.swing_levels import PER_SIDE, classify, swing_levels, swing_pivots


def _daily(n: int = 300) -> list[dict]:
    out, d = [], dt.date(2025, 9, 1)
    k = 0
    while len(out) < n:
        if d.weekday() < 5:
            mid = 1000 + 80 * math.sin(k / 12) + 0.2 * k
            out.append({"date": d.isoformat(), "o": mid - 3, "h": mid + 12, "l": mid - 12, "c": mid + 2,
                        "v": 1e6 * (1.5 if k % 17 == 0 else 1.0)})  # fmt: skip
            k += 1
        d += dt.timedelta(days=1)
    return out


def _chain(spot: float) -> dict:
    strikes = []
    for k in range(960, 1130, 10):
        ce = 5e5 if k == 1060 else 1e5
        pe = 6e5 if k == 1020 else 1e5
        g = 0.002 * math.exp(-(((k - spot) / 40) ** 2))
        strikes.append({"strike": float(k), "ce_oi": ce if k >= 1000 else 1e4, "pe_oi": pe if k <= 1080 else 1e4,
                        "ce_gamma": g, "pe_gamma": g * (1.6 if k < spot else 0.6), "ce_iv": 24.0, "pe_iv": 26.0,
                        "ce_oich": 0.0, "pe_oich": 5e4 if k == 1020 else 0.0})  # fmt: skip
    return {"spot": spot, "strikes": strikes, "summary": {"atm_iv": 25.0}, "horizon_iv": 25.0}


def test_options_map_and_greeks_feed_the_swing_levels() -> None:
    from engine.ind.swing_levels import option_votes

    votes = option_votes(_chain(1040.0), 24.0)
    src = [v["source"] for v in votes]
    assert any(s.startswith("put OI wall 1020") for s in src)
    assert any(s.startswith("call OI wall 1060") for s in src)
    assert any(s.startswith("gamma flip") for s in src)
    assert sum(s.startswith("IV 3-week move") for s in src) == 2
    iv_hi = next(v["price"] for v in votes if v["source"].startswith("IV 3-week move high"))
    assert abs(iv_hi - (1040 + 1040 * 0.25 * (15 / 252) ** 0.5)) < 0.05
    assert {classify(s) for s in src} == {"options"}


def test_zigzag_alternates_and_confirms() -> None:
    piv = swing_pivots(_daily(), 60)
    assert len(piv) >= 6
    assert all(a["kind"] != b["kind"] for a, b in itertools.pairwise(piv))


def test_top3_each_side_with_engine_families() -> None:
    daily = _daily()
    chain = _chain(1040.0)
    out = swing_levels({"daily": daily, "minutes": [], "chain": chain, "ob_days": [], "day_delta": {}})
    lv = out["levels"]
    sup = [z for z in lv if z["role"] == "SUPPORT"]
    res = [z for z in lv if z["role"] == "RESISTANCE"]
    assert 0 < len(sup) <= PER_SIDE
    assert 0 < len(res) <= PER_SIDE
    last = out["last"]
    assert all(z["price"] < last for z in sup)
    assert all(z["price"] > last for z in res)
    assert next(z["label"] for z in sorted(sup, key=lambda z: z["rank"])) == "S1"
    fams = {classify(s) for z in lv for s in z["sources"]}
    assert "price_action" in fams
    assert "options" in fams
    s1020 = [z for z in lv if z["low"] <= 1020 <= z["high"]]
    if s1020:
        assert any("put writing" in e for e in s1020[0]["confirmation"]["events"])
    for z in lv:
        assert z["low"] <= z["price"] <= z["high"]
        assert z["strength"] in ("Strong", "Medium", "Weak")
        assert z["confirmation"]["state"] in ("UNTESTED", "TESTED", "CONFIRMED", "BROKEN")


def test_absorption_at_a_level_raises_its_order_flow_family() -> None:
    daily = _daily()
    base = swing_levels({"daily": daily, "minutes": [], "chain": {}, "ob_days": [], "day_delta": {}})
    z = base["levels"][0]
    ob = [{"date": "x", "summary": {"absorption": [{"price": z["price"]}] * 3}}]
    again = swing_levels({"daily": daily, "minutes": [], "chain": {}, "ob_days": ob, "day_delta": {}})
    z2 = next(x for x in again["levels"] if x["price"] == z["price"])
    assert z2["confirmation"]["orderflow"] >= z["confirmation"]["orderflow"]
    assert any("absorption" in e for e in z2["confirmation"]["events"])


def test_order_book_at_the_level_confirms_it() -> None:
    daily = _daily()
    base = swing_levels({"daily": daily, "chain": {}, "ob_days": []})
    z = next(x for x in base["levels"] if x["role"] == "SUPPORT")
    rows = [{"price": z["price"], "side": "BID", "big": 2, "iceberg": 0.8}]
    tz = [{"low": z["low"], "high": z["high"], "side": "BID"}]
    again = swing_levels({"daily": daily, "chain": {}, "ob_days": [{"summary": {"rows": rows, "trap_zones": tz}}]})
    z2 = next(x for x in again["levels"] if x["price"] == z["price"])
    ev = " ".join(z2["confirmation"]["events"])
    assert "big bids" in ev
    assert "iceberg" in ev
    assert "trap zone" in ev


def test_wide_band_lets_far_walls_in() -> None:
    from engine.ind.swing_levels import horizon_band

    sd, band = horizon_band({"horizon_iv": 30.0}, 1000.0, 20.0)
    assert abs(sd - 1000 * 0.30 * (15 / 252) ** 0.5) < 1e-9  # ≈ 73
    assert abs(band - 1.645 * sd) < 1e-9  # ≈ 120: 12 % of price, inside the 15 % cap
    sd2, _ = horizon_band({}, 1000.0, 20.0)
    assert abs(sd2 - 20.0 * 15**0.5 / 1.25) < 1e-9


def test_no_history_no_levels() -> None:
    assert swing_levels({"daily": []})["levels"] == []


def test_session_date_on_monday_and_in_the_evening() -> None:
    from engine.ind.swing_levels import session_date

    fri = [{"date": "2026-12-18", "h": 1, "l": 1, "c": 1}]
    assert session_date(fri, dt.date(2026, 12, 21)) == dt.date(2026, 12, 21)  # Monday session, Friday's candle last
    assert session_date(fri, None) == dt.date(2026, 12, 21)  # next weekday, not Saturday
    mon = [{"date": "2026-12-21", "h": 1, "l": 1, "c": 1}]
    assert session_date(mon, dt.date(2026, 12, 21)) == dt.date(2026, 12, 22)  # evening: archived → next session


def test_live_price_splits_the_sides_and_profile_labels_are_volume() -> None:
    daily = _daily()
    chain = _chain(1040.0)
    base = {"daily": daily, "minutes": [], "chain": chain, "ob_days": [], "day_delta": {}}
    out = swing_levels({**base, "last": daily[-1]["c"] + 40})
    assert out["last"] == daily[-1]["c"] + 40
    assert all((z["price"] < out["last"]) == (z["role"] == "SUPPORT") for z in out["levels"])
    assert classify("20-session POC") == "volume_profile"
    assert classify("prev-week profile VAH") == "volume_profile"


def test_absorption_counts_only_the_defending_side() -> None:
    from engine.ind.swing_levels import _confirm

    daily = _daily(60)
    z = {"price": 900.0, "low": 898.0, "high": 902.0}
    ask = {"ob_days": [{"summary": {"absorption": [{"price": 900.0, "side": "ASK"}]}}], "daily": daily}
    bid = {"ob_days": [{"summary": {"absorption": [{"price": 900.0, "side": "BID"}]}}], "daily": daily}
    assert not any("absorption" in e for e in _confirm(z, "SUPPORT", ask, 20.0)[1])
    assert any("absorption" in e for e in _confirm(z, "SUPPORT", bid, 20.0)[1])


def test_role_reversal_is_confirmation() -> None:
    from engine.ind.swing_levels import _confirm

    rows = []
    d = dt.date(2026, 11, 2)
    closes = [95.0] * 10 + [103.0, 104.0, 105.0, 106.0, 107.0]
    for c in closes:
        while d.weekday() >= 5:
            d += dt.timedelta(days=1)
        rows.append({"date": d.isoformat(), "o": c, "h": c + 0.5, "l": c - 0.5, "c": c, "v": 1e5})
        d += dt.timedelta(days=1)
    z = {"price": 100.0, "low": 99.0, "high": 101.0}
    ev = _confirm(z, "SUPPORT", {"daily": rows}, 2.0)[1]
    assert any(e.startswith("role reversal") for e in ev)


def test_zero_weight_cluster_does_not_divide_by_zero(monkeypatch) -> None:
    import engine.ind.swing_levels as sl

    daily = _daily()
    last = float(daily[-1]["c"])
    real = sl.candidates
    p1, p2 = last * 0.5, last * 0.501  # far from every real candidate: a cluster of its own
    zero = [{"price": p1, "low": p1, "high": p1, "weight": 0.0, "source": "prev-week low"},
            {"price": p2, "low": p2, "high": p2, "weight": 0.0, "source": "20-session VAL"}]  # fmt: skip

    def fake(ctx):
        cands, a = real(ctx)
        return [*cands, *zero], a

    monkeypatch.setattr(sl, "candidates", fake)
    out = swing_levels({"daily": daily, "minutes": [], "chain": {}, "ob_days": [], "day_delta": {}})
    assert out["levels"]  # no ZeroDivisionError
