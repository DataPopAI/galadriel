"""Capital and the two ledgers, and measured expectancy (Risk §2, §2.2A, §3).

PAPER and LIVE are two ledgers, never one: a paper result never touches live equity, peak, limits,
goal progress, the performance multiplier or the consecutive-loss count, and the reverse. Paper is
EVIDENCE (pooled outcome series for r₁ and calibration), never CAPITAL (Execution §6.2B.7.1).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

MODES = ("PAPER", "LIVE")
Z95 = 1.959963984540054


# --- §2.3 capital ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class CapitalRead:
    capital: float | None
    source: str  # BROKER | LAST_GOOD | OVERRIDE | UNKNOWN
    flags: tuple[str, ...]


def capital_read(broker_balance: float | None, last_good: float | None, last_good_age_h: float | None,
                 cfg_risk: Any) -> CapitalRead:  # fmt: skip
    """§2.3: the account's available balance IS capital. Fallback: last good (< CAPITAL_STALE_HOURS), then
    CAPITAL_OVERRIDE, then CAPITAL_UNKNOWN (a data failure, hard halt). An override above the broker balance
    is rejected — it may ring-fence, never inflate."""
    ov = cfg_risk.CAPITAL_OVERRIDE
    ov_f = None if ov is None else float(ov)
    flags: list[str] = []
    if broker_balance is not None:
        if ov_f is not None:
            if ov_f > broker_balance:
                flags.append("CAPITAL_OVERRIDE_REJECTED_ABOVE_BROKER")
                return CapitalRead(broker_balance, "BROKER", tuple(flags))
            return CapitalRead(ov_f, "OVERRIDE", ("CAPITAL_OVERRIDE_APPLIED",))
        return CapitalRead(broker_balance, "BROKER", ())
    if last_good is not None and last_good_age_h is not None and last_good_age_h < float(cfg_risk.CAPITAL_STALE_HOURS):
        cap = last_good if ov_f is None else min(last_good, ov_f)
        return CapitalRead(cap, "LAST_GOOD", ("CAPITAL_FROM_LAST_GOOD",))
    if ov_f is not None:
        return CapitalRead(ov_f, "OVERRIDE", ("CAPITAL_OVERRIDE_ONLY",))
    return CapitalRead(None, "UNKNOWN", ("CAPITAL_UNKNOWN",))


def ledger_capital(mode: str, broker_balance: float | None, last_good: float | None, last_good_age_h: float | None,
                   cfg_risk: Any) -> CapitalRead:  # fmt: skip
    """PAPER uses PAPER_CAPITAL when set (owner 2026-12-02: ₹50,000 — the funded balance read ₹0.18, which
    would leave paper unable to buy a lot). LIVE always goes through ``capital_read`` (the broker's balance)."""
    if mode == "PAPER" and cfg_risk.PAPER_CAPITAL is not None:
        return CapitalRead(float(cfg_risk.PAPER_CAPITAL), "PAPER_CAPITAL", ("PAPER_CAPITAL",))
    return capital_read(broker_balance, last_good, last_good_age_h, cfg_risk)


# --- §3 expectancy ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Expectancy:
    n: int
    win_rate: float | None
    win_rate_ci: tuple[float, float] | None  # Wilson 95%
    avg_win: float | None
    avg_loss: float | None
    payoff: float | None
    expectancy_r: float | None
    expectancy_r_ci: tuple[float, float] | None  # mean R ± 1.96·s/√n
    expectancy_rupees: float | None
    sample_ok: bool


def _wilson(w: int, n: int) -> tuple[float, float]:
    p = w / n
    den = 1 + Z95**2 / n
    c = (p + Z95**2 / (2 * n)) / den
    h = Z95 * math.sqrt(p * (1 - p) / n + Z95**2 / (4 * n * n)) / den
    return max(0.0, c - h), min(1.0, c + h)


def expectancy(r_multiples: Sequence[float], risks: Sequence[float], min_sample: int) -> Expectancy:
    """§3.1–§3.2 on closed trades, in R. ``r_multiples[i] = pnl_i / risk_i``; win means R > 0."""
    n = len(r_multiples)
    if n == 0:
        return Expectancy(0, None, None, None, None, None, None, None, None, False)
    wins = [r for r in r_multiples if r > 0]
    losses = [-r for r in r_multiples if r <= 0]
    wr = len(wins) / n
    aw = statistics.fmean(wins) if wins else None
    al = statistics.fmean(losses) if losses else None
    b = aw / al if aw is not None and al is not None and al > 0 else None
    exp_r = wr * b - (1 - wr) if b is not None else statistics.fmean(r_multiples)
    ci = None
    if n >= 2:
        s = statistics.stdev(r_multiples)
        m = statistics.fmean(r_multiples)
        ci = (m - Z95 * s / math.sqrt(n), m + Z95 * s / math.sqrt(n))
    avg_risk = statistics.fmean(risks) if risks else None
    return Expectancy(n, wr, _wilson(len(wins), n), aw, al, b, exp_r, ci,
                      exp_r * avg_risk if avg_risk is not None else None, n >= min_sample)  # fmt: skip


# --- §2.1 / §2.2A the ledger -----------------------------------------------------------------------


@dataclass(frozen=True)
class ClosedTrade:
    trade_id: str
    mode: str
    pnl: float  # net of costs, rupees
    risk: float  # rupees at risk at entry (risk_per_lot × lots) — the R denominator
    max_loss_if_filled: float
    manual: bool = False  # §9.3 / §13 q7: owner trades are folded into exposure, kept out of the statistics


@dataclass
class Ledger:
    """One mode's account state (§2.1). Seeded from the broker balance at START (§2.2A)."""

    mode: str
    equity_start_of_month: float
    equity_start_of_week: float
    equity_start_of_day: float
    equity_realised: float
    peak_equity: float
    unrealised: float = 0.0
    deployed_premium: float = 0.0
    trades: list[ClosedTrade] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"mode must be PAPER or LIVE, got {self.mode}")

    @classmethod
    def seed(cls, mode: str, capital: float) -> Ledger:
        return cls(mode, capital, capital, capital, capital, capital)

    @property
    def equity_current(self) -> float:
        return self.equity_realised + self.unrealised

    def sizing_base(self, cfg_risk: Any) -> float:
        """§2.2: never size on unrealised profit."""
        if bool(cfg_risk.SIZE_ON_REALISED_ONLY):
            return min(self.equity_current, self.equity_realised)
        return self.equity_current

    def cash_available(self) -> float:
        return self.equity_realised - self.deployed_premium

    def deployable_cash(self, cfg_risk: Any) -> float:
        """§2.2: CASH_BUFFER_PCT of equity stays unallocated at all times."""
        return max(0.0, self.cash_available() - float(cfg_risk.CASH_BUFFER_PCT) * self.sizing_base(cfg_risk))

    @property
    def drawdown(self) -> float:
        return max(0.0, (self.peak_equity - self.equity_current) / self.peak_equity) if self.peak_equity > 0 else 0.0

    def mark(self, unrealised: float, deployed_premium: float) -> None:
        self.unrealised = unrealised
        self.deployed_premium = deployed_premium
        self.peak_equity = max(self.peak_equity, self.equity_current)

    def close(self, t: ClosedTrade) -> None:
        if t.mode != self.mode:
            raise ValueError(f"{t.mode} trade on the {self.mode} ledger — the ledgers never mix (§2.2A)")
        self.trades.append(t)
        self.equity_realised += t.pnl
        self.peak_equity = max(self.peak_equity, self.equity_current)

    def roll(self, day: bool = True, week: bool = False, month: bool = False) -> None:
        eq = self.equity_current
        if day:
            self.equity_start_of_day = eq
        if week:
            self.equity_start_of_week = eq
        if month:
            self.equity_start_of_month = eq

    def system_trades(self) -> list[ClosedTrade]:
        return [t for t in self.trades if not t.manual and t.risk > 0]

    def outcomes(self) -> list[int]:
        return [1 if t.pnl > 0 else 0 for t in self.system_trades()]

    def expectancy(self, cfg_risk: Any, window: bool = False) -> Expectancy:
        ts = self.system_trades()
        if window:
            ts = ts[-int(cfg_risk.EXPECTANCY_WINDOW) :]
        return expectancy([t.pnl / t.risk for t in ts], [t.risk for t in ts], int(cfg_risk.MIN_SAMPLE))


def pooled_outcomes(paper: Ledger, live: Ledger, order: Sequence[str]) -> list[int]:
    """r₁ uses PAPER + LIVE pooled in trade order (§6.2B.7.1). ``order`` lists trade_ids chronologically."""
    by_id = {t.trade_id: (1 if t.pnl > 0 else 0) for t in [*paper.system_trades(), *live.system_trades()]}
    return [by_id[i] for i in order if i in by_id]
