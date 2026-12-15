"""The trend read's live evidence (owner 2026-12-15 11:25): the full option chain since the open and the order flow,
each weighted by its measured accuracy (agents/trend_evidence.py)."""

from __future__ import annotations

import datetime as dt
from typing import Any

from agents.options_score import OptionsCallScorer, summarize
from agents.trend_evidence import KAPPA_START, chain_score, flow_score, kappa, kappas_from_rows
from agents.trend_read import TrendRead
from tests.unit.test_trend_read import CTX, session

BULL_CHAIN = {"options": {"desk": {"oi_analysis": {
    "status": "OK",
    "chain": {"ce_d_oi_open": -200000, "pe_d_oi_open": 600000, "pcr_change_open": 0.15, "positioning_lean": 0.4,
              "migration": {"CE": {"shift_15m_pts": 50.0}, "PE": {"shift_15m_pts": 50.0}}},
    "assessment": {"overall": "BULLISH_POSITIONING_EVIDENCE"}}, "writers": {"nwb": 0.3}}},
    "fut_buildup": {"15m": {"class": "LONG_BUILDUP", "significant": True}}}  # fmt: skip


def test_chain_score_reads_the_whole_chain_since_the_open() -> None:
    c = chain_score(BULL_CHAIN)
    assert c["score"] > 0.5
    assert c["parts"]["since_open"] == 1.0  # puts added, calls cut since the open
    assert c["parts"]["walls"] == 0.5  # both walls moved up one strike
    bear = chain_score(
        {
            "options": {
                "desk": {
                    "oi_analysis": {
                        "status": "OK",
                        "chain": {"ce_d_oi_open": 500000, "pe_d_oi_open": -100000},
                        "assessment": {"overall": "BEARISH_POSITIONING_EVIDENCE"},
                    }
                }
            }
        }
    )
    assert bear["score"] < -0.5
    assert chain_score({})["score"] is None


def test_flow_score() -> None:
    f = flow_score({"orderbook": {"imbalance": {"flow_FI_60s": 0.6}, "cvd": {"slope": 12.0}}},
                   {"ofi": 0.7, "delta": 0.5})  # fmt: skip
    assert f["score"] > 0.5
    assert flow_score({}, None)["score"] is None


def test_weight_is_earned() -> None:
    assert kappa(None, 0) == KAPPA_START  # nothing scored yet: a small fixed influence
    assert kappa(0.70, 5) == KAPPA_START
    assert kappa(0.50, 40) == 0.0  # no better than a coin: ignored
    assert 0.6 < kappa(0.60, 40) <= 1.0
    rows = [{"session_date": f"2026-12-{d:02d}", "ret_15_pts": 10.0 if i % 10 < 6 else -10.0,
             "features": {"chain_score": 0.5, "flow_score": 0.5 if i % 2 else -0.5}}
            for d in range(1, 31) for i in range(10)]  # fmt: skip
    k = kappas_from_rows(rows)
    assert k["chain"]["hit_rate_15"] == 0.6
    assert k["chain"]["kappa"] > 0.5
    assert k["flow"]["kappa"] == 0.0


def test_chain_evidence_moves_the_read_by_its_weight() -> None:
    bars = session([0.0] * 40, seed=21)  # a flat tape: price says nothing
    now = bars[-1]["t"] + dt.timedelta(minutes=1)
    flat = TrendRead().update(CTX, bars, now)
    ev = {"chain": {"score": 0.8, "kappa": 1.0}}
    with_chain = TrendRead().update(CTX, bars, now, evidence=ev)
    zero = TrendRead().update(CTX, bars, now, evidence={"chain": {"score": 0.8, "kappa": 0.0}})
    assert with_chain["p_up"] > flat["p_up"] + 0.05
    assert zero["p_up"] == flat["p_up"]
    assert with_chain["evidence"]["chain"]["kappa"] == 1.0


def test_mrtie_uses_the_chain_and_the_scorer_records_both_streams() -> None:
    from agents.mrtie import MRTIE

    bars = session([0.0] * 30, seed=23)
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    view: dict[str, Any] = {**BULL_CHAIN, "bars": [{**b, "t": b["t"].replace(tzinfo=ist).isoformat()} for b in bars]}
    now = bars[-1]["t"].replace(tzinfo=ist) + dt.timedelta(minutes=1)
    rep = MRTIE().update(now, view, {}, [], {}, {}, ctx=CTX)
    items = [e["item"] for e in rep["evidence"] if e["family"] == "OPTIONS"]
    assert "full option chain since the open" in items
    assert rep["trend_read"]["evidence"]["chain"]["score"] > 0.5
    assert rep["trend_read"]["evidence"]["chain"]["kappa"] == KAPPA_START
    rows: list[dict[str, Any]] = []
    sc = OptionsCallScorer(sink=lambda _t, r, _n: rows.append(dict(r)))
    for m in (0, 15, 30):
        sc.observe(now + dt.timedelta(minutes=m), 26000.0 + m, rep, None)
    assert rows[0]["features"]["chain_score"] > 0.5
    assert "streams" in summarize(rows)
