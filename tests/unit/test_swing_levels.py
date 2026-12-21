"""Swing S/R (owner 2026-12-21 13:55): the S/R engine's method on swing inputs, top 5 a side."""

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
    return {"spot": spot, "strikes": strikes, "summary": {"atm_iv": 25.0}}


def test_options_map_and_greeks_feed_the_swing_levels() -> None:
    from engine.ind.swing_levels import option_votes

    votes = option_votes(_chain(1040.0), 24.0)
    src = [v["source"] for v in votes]
    assert any(s.startswith("put OI wall 1020") for s in src)
    assert any(s.startswith("call OI wall 1060") for s in src)
    assert any(s.startswith("gamma flip") for s in src)
    assert sum(s.startswith("IV 1-week move") for s in src) == 2
    assert {classify(s) for s in src} == {"options"}


def test_zigzag_alternates_and_confirms() -> None:
    piv = swing_pivots(_daily(), 60)
    assert len(piv) >= 6
    assert all(a["kind"] != b["kind"] for a, b in itertools.pairwise(piv))


def test_top5_each_side_with_engine_families() -> None:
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


def test_no_history_no_levels() -> None:
    assert swing_levels({"daily": []})["levels"] == []
