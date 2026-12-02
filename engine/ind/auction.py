"""Auction state: efficiency ratio, opening type, today's and the early-session state (Indicators §6.7).

This desk measures and publishes; it does not interpret (§6.7). Every unknown is ``UNDEFINED``, never a
default: an ER of 0 would assert balance and 1 would assert trend (§6.7.1b). ER is guarded by the
session's own 1-minute ATR before it is computed, because ER is scale-free and maximal on a dead feed
(§6.7.1a); without ATR there is no ER, and the state fails closed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from engine.core import percentile_rank

__all__ = [
    "AuctionState",
    "OpenBar",
    "OpeningType",
    "auction_state",
    "early_auction_state",
    "efficiency_ratio",
    "er_percentile",
    "opening_type",
]


def efficiency_ratio(
    closes: Sequence[float], n: int, atr_1min: float | None, path_atr_mult: float, net_atr_mult: float
) -> tuple[float | None, float | None]:
    """(ER, signed net) over the last ``n`` 1-minute closes; ER null below either guard or without ATR."""
    if atr_1min is None or len(closes) < n + 1:
        return None, None
    w = closes[-(n + 1) :]
    path = sum(abs(b - a) for a, b in pairwise(w))
    net = w[-1] - w[0]
    if path < path_atr_mult * atr_1min * n or abs(net) < net_atr_mult * atr_1min:
        return None, net
    return abs(net) / path, net


def er_percentile(er: float | None, same_minute_sample: Sequence[float], min_n: int) -> float | None:
    """Rank against ER at the same minute of the session over the trailing sessions (§6.7.1)."""
    return None if er is None else percentile_rank(er, same_minute_sample, min_n)


@dataclass(frozen=True, slots=True)
class AuctionState:
    state: str  # IMBALANCE_UP | IMBALANCE_DOWN | BALANCE | TRANSITION | UNDEFINED
    state_source: str  # TODAY_PROFILE | PRIOR_PROFILE
    er: float | None
    er_pctile: float | None
    profile_shape: str | None
    maturity: float | None
    value_migration_pts: float | None
    lvn_decision_price: float | None
    opening_type: str | None = None
    flags: tuple[str, ...] = ()


def auction_state(  # noqa: PLR0917
    er: float | None,
    er_p: float | None,
    net: float | None,
    shape: str | None,
    price: float | None,
    val: float | None,
    vah: float | None,
    maturity: float | None,
    min_maturity: float,
    imbalance_pctile: float,
    balance_pctile: float,
    poc: float | None,
    pd_poc: float | None,
    lvn_decision_price: float | None,
) -> AuctionState:
    """§6.7.2, from today's profile."""
    migr = None if poc is None or pd_poc is None else poc - pd_poc

    def out(s: str) -> AuctionState:
        lvn = lvn_decision_price if s == "TRANSITION" else None
        return AuctionState(s, "TODAY_PROFILE", er, er_p, shape, maturity, migr, lvn)

    if maturity is None or maturity < min_maturity or shape is None or price is None:
        return out("UNDEFINED")
    if shape == "B":
        return out("TRANSITION") if lvn_decision_price is not None else out("UNDEFINED")
    if er_p is None or net is None or val is None or vah is None:
        return out("UNDEFINED")
    if er_p >= imbalance_pctile and net > 0 and shape in ("TREND", "P") and price >= vah:
        return out("IMBALANCE_UP")
    if er_p >= imbalance_pctile and net < 0 and shape in ("TREND", "b") and price <= val:
        return out("IMBALANCE_DOWN")
    if er_p <= balance_pctile and shape == "D" and val <= price <= vah:
        return out("BALANCE")
    return out("UNDEFINED")


@dataclass(frozen=True, slots=True)
class OpenBar:
    ts_min: int  # minutes since the session open (0 = 09:15 bar)
    high: float
    low: float
    close: float


@dataclass(frozen=True, slots=True)
class OpeningType:
    kind: str  # OPEN_DRIVE | OPEN_TEST_DRIVE | OPEN_REJECTION_REVERSE | OPEN_AUCTION | INDETERMINATE
    direction: str | None  # UP | DOWN for the drives
    provisional: bool = True


def _drive(bars: Sequence[OpenBar], o: float, drive: float, tol: float, settle: int, up: bool) -> bool:  # noqa: PLR0917
    exc = max(b.high for b in bars) - o if up else o - min(b.low for b in bars)
    after = [b for b in bars if b.ts_min >= settle]
    held = all((b.low >= o - tol) if up else (b.high <= o + tol) for b in after)
    return exc >= drive and held


def _test_drive(  # noqa: PLR0917
    bars: Sequence[OpenBar],
    o: float,
    drive: float,
    probe: float,
    tol: float,
    levels: Sequence[float],
    level_tol: float,
    up: bool,
) -> bool:
    """Probe the other way to a prior-session level, reject it, then drive without recrossing O by > tol."""
    if up:
        i = min(range(len(bars)), key=lambda j: (bars[j].low, j))
        ext = bars[i].low
        probed = o - ext >= probe
    else:
        i = max(range(len(bars)), key=lambda j: (bars[j].high, -j))
        ext = bars[i].high
        probed = ext - o >= probe
    if not probed or not any(abs(ext - lv) <= level_tol for lv in levels):
        return False
    rest = bars[i + 1 :]
    if not rest:
        return False
    exc = max(b.high for b in rest) - o if up else o - min(b.low for b in rest)
    started = False
    for b in rest:
        if (b.high > o + tol) if up else (b.low < o - tol):
            started = True
        elif started and ((b.low < o - tol) if up else (b.high > o + tol)):
            return False
    return exc >= drive


def opening_type(  # noqa: PLR0917
    bars: Sequence[OpenBar],
    o: float | None,
    atr_prior: float | None,
    window_min: int,
    drive_atr: float,
    probe_atr: float,
    tol_atr: float,
    settle_min: int,
    auction_crosses: int,
    prior_levels: Sequence[float],
    level_tol_pts: float,
    price: float | None,
    pd_val: float | None,
    pd_vah: float | None,
) -> OpeningType | None:
    """§6.7.4, evaluated on the first ``OPEN_WINDOW_MIN`` 1-minute bars; null before the window closes."""
    win = [b for b in bars if b.ts_min < window_min]
    if o is None or len(win) < window_min:
        return None
    if atr_prior is None:
        return OpeningType("INDETERMINATE", None)
    drive, probe, tol = drive_atr * atr_prior, probe_atr * atr_prior, tol_atr * atr_prior
    for up in (True, False):
        if _drive(win, o, drive, tol, settle_min, up):
            return OpeningType("OPEN_DRIVE", "UP" if up else "DOWN")
    for up in (True, False):
        if _test_drive(win, o, drive, probe, tol, prior_levels, level_tol_pts, up):
            return OpeningType("OPEN_TEST_DRIVE", "UP" if up else "DOWN")
    first_up = next((b.ts_min for b in win if b.high - o >= probe), None)
    first_dn = next((b.ts_min for b in win if o - b.low >= probe), None)
    if first_up is not None and first_dn is not None and first_up != first_dn:
        return OpeningType("OPEN_REJECTION_REVERSE", None)
    up_exc, dn_exc = max(b.high for b in win) - o, o - min(b.low for b in win)
    crosses, last = 0, 0
    for b in win:
        s = (b.close > o) - (b.close < o)
        if s and last and s != last:
            crosses += 1
        last = s or last
    inside = None not in (price, pd_val, pd_vah) and pd_val <= price <= pd_vah  # type: ignore[operator]
    if up_exc < drive and dn_exc < drive and crosses >= auction_crosses and inside:
        return OpeningType("OPEN_AUCTION", None)
    return OpeningType("INDETERMINATE", None)


def early_auction_state(  # noqa: PLR0917
    ot: OpeningType | None,
    er: float | None,
    er_p: float | None,
    price: float | None,
    pd_val: float | None,
    pd_vah: float | None,
    imbalance_pctile: float,
    bump: float,
    shape: str | None,
    maturity: float | None,
) -> AuctionState:
    """§6.7.4 prior-profile path, **including ``IMBALANCE_DOWN``**; ``state_source = PRIOR_PROFILE``."""

    def out(s: str) -> AuctionState:
        return AuctionState(
            s, "PRIOR_PROFILE", er, er_p, shape, maturity, None, None,
            None if ot is None else ot.kind, ("EARLY_SESSION",),
        )  # fmt: skip

    if ot is None or ot.kind == "INDETERMINATE" or price is None:
        return out("UNDEFINED")
    strong = er_p is not None and er_p >= imbalance_pctile + bump
    if ot.kind in ("OPEN_DRIVE", "OPEN_TEST_DRIVE") and strong:
        if ot.direction == "UP" and pd_vah is not None and price > pd_vah:
            return out("IMBALANCE_UP")
        if ot.direction == "DOWN" and pd_val is not None and price < pd_val:
            return out("IMBALANCE_DOWN")
    if ot.kind == "OPEN_AUCTION" and pd_val is not None and pd_vah is not None and pd_val <= price <= pd_vah:
        return out("BALANCE")
    if ot.kind == "OPEN_REJECTION_REVERSE":
        return out("TRANSITION")
    return out("UNDEFINED")
