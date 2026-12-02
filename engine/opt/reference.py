"""The underlying reference, chosen per expiry; the basis monitor; FP_IDENTITY (Options §2.3A).

Options are priced off the forward for their own expiry. ``fp`` is right for the monthly that matches
the futures contract; a weekly expiring today prices off spot; anything between is interpolated
(§2.3A). Using ``fp`` everywhere put ATM a strike wrong, rejected the true ATM call as an arbitrage
violation and moved the gamma peak, all on expiry day (§2.3A.1).

What ``fp`` *is* is established at runtime from the first live refresh, never assumed (§2.3A.3); until
then ``FP_IDENTITY = PENDING`` and every reference is null. With ``UNKNOWN`` (or ``SPOT_LIKE``) the
desk stops relying on the field and uses the explicit spot and near-month futures feeds.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from dataclasses import dataclass

__all__ = ["BasisMonitor", "FpIdentity", "fp_identity", "underlying_ref"]

FpIdentity = str  # PENDING | NEAR_MONTH_FUTURE | SPOT_LIKE | FORWARD | UNKNOWN
YEAR_DAYS = 365.0  # t_years is calendar minutes / 525,600, so a day is 1/365 of it


def fp_identity(
    fp: float | None, near_month_ltp: float | None, spot: float | None, match_pts: float, live: bool
) -> FpIdentity:
    """§2.3A.3 — at the FIRST refresh at or after 09:15 and on every expiry change; never at START."""
    if not live:
        return "PENDING"
    if fp is None or near_month_ltp is None or spot is None:
        return "UNKNOWN"
    if abs(fp - near_month_ltp) < match_pts:
        return "NEAR_MONTH_FUTURE"
    if abs(fp - spot) < match_pts:
        return "SPOT_LIKE"
    return "FORWARD"


def underlying_ref(  # noqa: PLR0917
    identity: FpIdentity,
    expiry: dt.date,
    fut_expiry: dt.date | None,
    spot: float | None,
    fp: float | None,
    fut_ltp: float | None,
    t_opt: float,
    t_fut: float | None,
    spot_ref_days: float,
) -> tuple[float | None, str]:
    """(reference price, branch). Null when the branch needs a feed that is missing — fails closed."""
    if identity == "PENDING":
        return None, "PENDING"
    if identity == "FORWARD":
        return fp, "FP_FORWARD"  # the chain's fp is this expiry's own forward
    fut = fp if identity == "NEAR_MONTH_FUTURE" else fut_ltp  # SPOT_LIKE / UNKNOWN: the explicit feed
    if fut_expiry is not None and expiry == fut_expiry:
        return fut, "FUTURE"
    if t_opt * YEAR_DAYS <= spot_ref_days:
        return spot, "SPOT"
    if spot is None or fut is None or not t_fut or t_fut <= 0:
        return None, "INTERP"
    return spot + (fut - spot) * (t_opt / t_fut), "INTERP"


@dataclass
class BasisMonitor:
    """``basis = fut − spot``, published every refresh; ANOMALY against its EWMA, STALE on a quiet feed."""

    jump_pts: float
    max_age_sec: float
    halflife_sec: float
    ewma: float | None = None
    last_ts: float | None = None
    spot_ts: float | None = None
    fut_ts: float | None = None

    def on_spot(self, ts: float) -> None:
        self.spot_ts = ts

    def on_fut(self, ts: float) -> None:
        self.fut_ts = ts

    def update(
        self, basis: float | None, now: float, today: dt.date, scheduled_days: Sequence[dt.date]
    ) -> tuple[float | None, list[str]]:
        """Returns (basis, flags). A jump on a monthly expiry or the roll day is tagged SCHEDULED, not ANOMALY."""
        flags: list[str] = []
        stale = any(t is None or now - t > self.max_age_sec for t in (self.spot_ts, self.fut_ts))
        if stale:
            flags.append("BASIS_STALE")
        if basis is None:
            return None, flags
        if self.ewma is not None and abs(basis - self.ewma) > self.jump_pts:
            flags.append("BASIS_SCHEDULED_MOVE" if today in scheduled_days else "BASIS_ANOMALY")
        if self.ewma is None or self.last_ts is None:
            self.ewma = basis
        else:
            a = 1 - math.exp(-math.log(2) * max(now - self.last_ts, 0.0) / self.halflife_sec)
            self.ewma += a * (basis - self.ewma)
        self.last_ts = now
        return basis, flags
