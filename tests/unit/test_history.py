"""Phase 5 tests (BUILD_PLAN 5.1-5.2). Market values are real: copied from Fyers responses on 2026-12-02."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

import pytest

from engine.core import black76_price
from engine.plumbing.backfill import (
    carry_rate,
    expiry_for,
    minutes_to_expiry,
    nearest_after,
    parity_forward,
    parity_iv,
    parse_option,
    rfr_series,
    round_to_strike,
    snapshot_ts,
    underlying_ref,
)
from engine.plumbing.budget import ApiBudget, Category, Limits, RateLimitGuard
from engine.plumbing.history import Candle, HistoryClient, HistoryError, pages, parse_candles

# Real responses (fno_historical_data, daily) for 26-29 Feb 2024.
FEB_FUT = {
    "candles": [
        [1708905600, 22195.0, 22230.6, 22088.0, 22141.65, 119614],
        [1708992000, 22120.0, 22229.3, 22095.1, 22203.05, 123409],
        [1709078400, 22196.85, 22225.0, 21890.0, 21921.35, 147189],
        [1709164800, 21902.0, 22029.95, 21843.0, 21982.8, 143145],
    ],
    "columns": ["timestamp", "open", "high", "low", "close", "volume"],
    "resolution": "1D",
    "s": "ok",
    "schema_version": 1,
    "symbol": "NSE:NIFTY24FEBFUT",
}
FEB_21900CE = {
    "candles": [
        [1708905600, 345.4, 366.65, 260.15, 290.5, 52690],
        [1708992000, 265.0, 346.75, 245.7, 321.15, 123887],
        [1709078400, 315.0, 343.0, 79.65, 96.15, 968774],
        [1709164800, 85.0, 158.4, 18.3, 45.85, 9219055],
    ],
    "s": "ok",
    "symbol": "NSE:NIFTY24FEB21900CE",
}


def test_parse_candles_and_daily_dates() -> None:
    cs = parse_candles(FEB_FUT)
    assert [c.trade_date for c in cs] == [dt.date(2024, 2, d) for d in (26, 27, 28, 29)]
    assert cs[0].close == 22141.65
    assert cs[0].volume == 119614
    assert cs[0].oi is None


def test_intraday_bars_take_their_ist_date() -> None:
    c = Candle(1709091900, 1, 1, 1, 1, 0, None)  # first 1-minute bar of 28 Feb 2024
    assert c.ist.time() == dt.time(9, 15)
    assert c.trade_date == dt.date(2024, 2, 28)


def test_parse_candles_refuses_an_error_response() -> None:
    with pytest.raises(HistoryError, match="Invalid input"):
        parse_candles({"code": -50, "message": "Invalid input", "s": "error"})


def test_pages_respect_the_cap_and_cover_the_range() -> None:
    ps = list(pages(dt.date(2024, 1, 1), dt.date(2024, 12, 31), 100))
    assert ps[0] == (dt.date(2024, 1, 1), dt.date(2024, 4, 9))
    assert all((b - a).days + 1 <= 100 for a, b in ps)
    assert ps[-1][1] == dt.date(2024, 12, 31)
    assert all(ps[i][1] + dt.timedelta(days=1) == ps[i + 1][0] for i in range(len(ps) - 1))
    assert list(pages(dt.date(2024, 2, 1), dt.date(2024, 1, 1), 100)) == []


class _Model:
    """Stands in for FyersModel: returns canned responses and records the parameters it was given."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.calls: list[dict[str, Any]] = []
        self._responses = responses

    def history(self, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(params)
        return self._responses.pop(0) if self._responses else {"s": "ok", "candles": []}

    fno_historical_data = history


def test_client_paginates_logs_and_deduplicates() -> None:
    model = _Model([FEB_FUT, FEB_FUT])
    budget = ApiBudget({Category.DATA: Limits(5, 50, 5000)}, 0.8)
    logged: list[dict[str, Any]] = []
    client = HistoryClient(
        model, budget, RateLimitGuard(budget), {"minute": 100, "daily": 366}, logged.append, sleep=lambda s: None
    )
    cs = client.candles("NSE:NIFTY24FEBFUT", "1", dt.date(2024, 1, 1), dt.date(2024, 5, 1), "TEST", expired=True)
    assert len(model.calls) == 2  # 122 days -> two 100-day pages
    assert len(cs) == 4  # the same four bars twice, de-duplicated
    assert [x["purpose"] for x in logged] == ["TEST", "TEST"]


def test_client_backs_off_on_429_and_halts_on_a_second() -> None:
    # Fyers returns -360 on the Standard plan and -429 otherwise (rate-limits.md); a bare 429 never arrives
    model = _Model([{"code": -360, "s": "error"}, FEB_FUT, {"code": -429, "s": "error"}])
    budget = ApiBudget({Category.DATA: Limits(5, 50, 5000)}, 0.8)
    guard = RateLimitGuard(budget)
    slept: list[float] = []
    client = HistoryClient(model, budget, guard, {"minute": 100, "daily": 366}, sleep=slept.append)
    assert len(client.candles("X", "D", dt.date(2024, 2, 26), dt.date(2024, 2, 29), "T")) == 4
    assert guard.events == ["RATE_LIMIT_HIT"]
    assert slept[-1] == 5.0
    with pytest.raises(HistoryError, match="halted"):
        client.candles("X", "D", dt.date(2024, 2, 26), dt.date(2024, 2, 29), "T")


@pytest.mark.parametrize(
    ("ticker", "expected"),
    [
        ("NSE:NIFTY24FEB21900CE", (21900.0, "CE")),
        ("NSE:NIFTY24FEB17150PE", (17150.0, "PE")),
        ("NSE:NIFTY26D0825850PE", (25850.0, "PE")),  # weekly code: YY + month code + DD
        ("NSE:NIFTY26D0117550CE", (17550.0, "CE")),
        ("NSE:NIFTY24FEBFUT", None),
        ("NSE:BANKNIFTY24FEB46000CE", None),
    ],
)
def test_parse_option_reads_strike_and_kind(ticker: str, expected: tuple[float, str] | None) -> None:
    assert parse_option(ticker) == expected


def test_nearest_after_and_rounding() -> None:
    exp = [dt.date(2024, 2, 22), dt.date(2024, 2, 29), dt.date(2024, 3, 7)]
    assert nearest_after(exp, dt.date(2024, 2, 29), strictly=True) == dt.date(2024, 3, 7)  # not on expiry day
    assert nearest_after(exp, dt.date(2024, 2, 29), strictly=False) == dt.date(2024, 2, 29)
    assert nearest_after(exp, dt.date(2024, 3, 8), strictly=True) is None
    assert round_to_strike(22141.65, 50) == 22150


def test_underlying_reference_per_expiry() -> None:
    """Options §2.3A: futures when expiries coincide; spot within SPOT_REF_DAYS; else interpolated forward."""
    d, fut_e = dt.date(2024, 2, 26), dt.date(2024, 2, 29)
    assert underlying_ref(d, fut_e, 22100.0, 22141.65, fut_e, 1) == (22141.65, "FUT")
    assert underlying_ref(d, dt.date(2024, 2, 27), 22100.0, 22141.65, fut_e, 1) == (22100.0, "SPOT")
    assert underlying_ref(fut_e, dt.date(2024, 3, 7), 21980.0, 21982.8, fut_e, 1) is None  # future's expiry day
    got = underlying_ref(dt.date(2024, 2, 1), dt.date(2024, 2, 8), 21700.0, 21800.0, fut_e, 1)
    assert got is not None
    ref, how = got
    assert how == "FORWARD_INTERP"
    assert ref == pytest.approx(21700.0 + 100.0 * 7 / 28)


def test_carry_rate_and_trailing_median() -> None:
    assert carry_rate(22141.65, 22100.0, 30 / 365) == pytest.approx(math.log(22141.65 / 22100.0) / (30 / 365))
    assert carry_rate(0, 1, 1) is None
    days = [dt.date(2024, 1, d) for d in (1, 2, 3, 4)]
    e = dt.date(2024, 1, 31)
    spot = dict.fromkeys(days, 21000.0)
    fut = {
        days[0]: ("F", 21100.0, e),
        days[1]: ("F", 21110.0, e),
        days[2]: ("F", 21090.0, e),
        days[3]: ("F", 21100.0, dt.date(2024, 1, 10)),
    }  # last: inside the min-days window, excluded
    rows = rfr_series(days, spot, fut, window=2, min_days=10)
    assert len(rows) == 4
    assert rows[3].carry is None
    c1, c2 = rows[1].carry, rows[2].carry
    assert c1 is not None
    assert c2 is not None
    assert rows[3].rate == pytest.approx((c1 + c2) / 2)  # median of the last two valid


def test_parity_forward_recovers_the_forward_and_one_iv_for_both_legs() -> None:
    """Black-76 prices at F = 26,110, σ = 14%, one day to expiry: parity gives back F, and CE and PE agree."""
    f, r, sigma = 26110.0, 0.065, 0.14
    at = dt.datetime(2026, 11, 30, 15, 30, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
    t = minutes_to_expiry(at, dt.date(2026, 12, 1))
    assert t == pytest.approx(1440 / 525_600)
    quotes = {}
    for k in (26050.0, 26100.0, 26150.0):
        c = black76_price("CE", f, k, t, sigma, r)
        p = black76_price("PE", f, k, t, sigma, r)
        assert c is not None
        assert p is not None
        quotes[k] = (c, p)
    piv = parity_iv(quotes, r, t)
    assert piv is not None
    assert piv.k0 == 26100.0
    assert piv.forward == pytest.approx(f, abs=1e-6)
    assert piv.atm_strike == 26100.0
    assert piv.ce_iv == pytest.approx(sigma, abs=1e-6)
    assert piv.pe_iv == pytest.approx(sigma, abs=1e-6)
    assert parity_forward(26100.0, 30.0, 20.0, 0.0, t) == 26110.0


def test_snapshot_needs_both_legs_in_the_same_minute_within_the_lag() -> None:
    def bars(*ts: int) -> dict[int, Candle]:
        return {x: Candle(x, 1, 1, 1, 1, 0, None) for x in ts}

    target = 1_000_000
    assert snapshot_ts(bars(target, target - 60), bars(target - 60), target, 900) == target - 60
    assert snapshot_ts(bars(target), bars(target - 1200), target, 900) is None  # no common bar inside the lag
    assert snapshot_ts(bars(target + 60), bars(target + 60), target, 900) is None  # after the snapshot time


def test_expiry_for_respects_min_dte() -> None:
    exp = [dt.date(2026, 12, 1), dt.date(2026, 12, 8)]
    assert expiry_for(exp, dt.date(2026, 11, 30), 1) == dt.date(2026, 12, 1)
    assert expiry_for(exp, dt.date(2026, 11, 30), 2) == dt.date(2026, 12, 8)
    assert expiry_for(exp, dt.date(2026, 12, 1), 1) == dt.date(2026, 12, 8)  # never the expiry day itself


def test_history_stops_before_the_market_window() -> None:
    model = _Model([FEB_FUT])
    budget = ApiBudget({Category.DATA: Limits(5, 50, 5000)}, 0.8)
    client = HistoryClient(
        model,
        budget,
        RateLimitGuard(budget),
        {"minute": 100, "daily": 366},
        sleep=lambda s: None,
        stop_check=lambda: "market window 08:45-15:45 IST",
    )
    with pytest.raises(HistoryError, match="market window"):
        client.candles("X", "D", dt.date(2024, 2, 26), dt.date(2024, 2, 29), "T")
    assert model.calls == []  # nothing was sent


def test_an_expired_token_is_never_retried() -> None:
    model = _Model([{"code": -17, "s": "error", "message": "token invalid or expired"}, FEB_FUT])
    budget = ApiBudget({Category.DATA: Limits(5, 50, 5000)}, 0.8)
    client = HistoryClient(model, budget, RateLimitGuard(budget), {"minute": 100, "daily": 366}, sleep=lambda s: None)
    with pytest.raises(HistoryError, match="sign in again"):
        client.candles("X", "D", dt.date(2024, 2, 26), dt.date(2024, 2, 29), "T")
    assert len(model.calls) == 1


def test_parse_candles_widens_an_inconsistent_bar() -> None:
    """2026-12-07 8-year backfill: an old vendor bar with low above its open broke candles_daily_check."""
    (c,) = parse_candles({"s": "ok", "candles": [[1500000000, 100.0, 105.0, 101.0, 104.0, 10]]})
    assert (c.open, c.high, c.low, c.close) == (100.0, 105.0, 100.0, 104.0)


def test_expired_no_data_is_an_empty_result() -> None:
    """Fyers expired-F&O docs: s == no_data with an empty candles array is a valid empty result, not a failure
    (it was raised as 'history refused: None' and failed the 8-year IV job)."""
    assert parse_candles({"s": "no_data", "candles": [], "columns": ["timestamp"]}) == []


def test_expired_rows_read_columns_by_name() -> None:
    from engine.plumbing.history import parse_expired_rows

    resp = {
        "s": "ok",
        "columns": [
            "timestamp",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "open_interest",
            "iv",
            "delta",
            "gamma",
            "theta",
            "vega",
        ],
        "candles": [
            [1742960700, 730.0, 750.0, 645.0, 706.0, 359100, 5131225, 17.84, 0.8127, 0.0006, -38.5, 4.2],
            [1742964300, 706.0, 760.0, 651.3, 680.5, 246225, 5019500, None, None, None, None, None],
        ],
    }
    a, b = parse_expired_rows(resp)
    assert (a["ts"], a["close"], a["open_interest"], a["iv"], a["delta"]) == (1742960700, 706.0, 5131225, 17.84, 0.8127)
    assert b["iv"] is None  # a null Greek stays null
    assert parse_expired_rows({"s": "no_data", "candles": []}) == []
    cols = ["timestamp", "open", "high", "low", "close", "volume", "open_interest"]
    (c,) = parse_candles({"s": "ok", "columns": cols, "candles": [[1, 1.0, 2.0, 0.5, 1.5, 10, 77]]})
    assert c.oi == 77
