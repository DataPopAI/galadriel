"""Readiness ladder, START preparation and session control (BUILD_PLAN 4.10).

SYSTEM_ARCHITECTURE §3.B.5 (rungs) and Execution §6.2B.1 (START). The rung is derived from state,
never typed. START runs the sixteen preparation steps of §6.2B.1.1; each publishes
``{step, status, duration_ms, missing[]}``. A failed **blocking** step refuses START with the step
named; a failed non-blocking step leaves its features IMMATURE. Steps not built yet report
NOT_BUILT — honestly — and a NOT_BUILT blocking step refuses START, so nothing can arm on
machinery that does not exist.
"""

from __future__ import annotations

import enum
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

__all__ = [
    "STEPS",
    "PrepReport",
    "PrepStatus",
    "Rung",
    "SessionControl",
    "StepResult",
    "StepSpec",
    "derive_rung",
    "prepare_session",
]


class Rung(enum.IntEnum):
    BOOT = 0
    PREPARING = 1
    READY = 2
    ACCUMULATING = 3
    ARMED = 4
    TRADING = 5


class PrepStatus(enum.Enum):
    OK = "OK"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"  # not applicable now (e.g. pre-open analysis after 09:12)
    NOT_BUILT = "NOT_BUILT"  # the machinery for this step arrives in a later phase


@dataclass(frozen=True)
class StepSpec:
    n: int
    name: str
    owner: str
    blocking: bool
    ingest_only: bool  # runs in INGEST_ONLY sessions (MUHURAT / SPECIAL), §6.2B.1.2


# Execution §6.2B.1.1, verbatim order and blocking classification.
STEPS: tuple[StepSpec, ...] = (
    StepSpec(1, "fyers_auth", "Execution", True, True),
    StepSpec(2, "calendar_and_market_status", "Execution", True, True),
    StepSpec(3, "symbol_master", "Execution", True, True),
    StepSpec(4, "preflight_gates", "Execution", True, False),
    StepSpec(5, "broker_reconciliation", "Execution, Risk", True, False),
    StepSpec(6, "watermark_and_gap_repair", "Indicators", False, True),
    StepSpec(7, "prior_session_levels", "Indicators, Orderbook", False, True),
    StepSpec(8, "calibration_tables", "Indicators, Orderbook, Execution, Strategies", False, True),
    StepSpec(9, "options_history", "Options", False, True),
    StepSpec(10, "closing_hour_and_digest_inputs", "Indicators", False, True),
    StepSpec(11, "risk_state", "Risk", True, False),  # blocking when capital is unreadable
    StepSpec(12, "strategies", "Strategies", True, False),  # blocking only if the registry is unreadable
    StepSpec(13, "session_mode", "Owner", True, False),  # no implicit LIVE
    StepSpec(14, "connect_feeds", "Orderbook, Execution", True, True),
    StepSpec(15, "preopen_analysis", "Orderbook", False, False),
    StepSpec(16, "morning_read", "Memory", False, False),
)


@dataclass(frozen=True)
class StepResult:
    step: int
    name: str
    status: PrepStatus
    duration_ms: float
    missing: tuple[str, ...] = ()
    detail: str = ""


@dataclass
class PrepReport:
    results: list[StepResult] = field(default_factory=list)
    ingest_only: bool = False

    @property
    def refused_by(self) -> StepResult | None:
        """The first blocking step that did not succeed, or None when START may proceed."""
        by_n = {s.n: s for s in STEPS}
        for r in self.results:
            spec = by_n[r.step]
            if spec.blocking and r.status in (PrepStatus.FAILED, PrepStatus.NOT_BUILT):
                return r
        return None

    @property
    def ready(self) -> bool:
        return self.refused_by is None


StepFn = Callable[[], tuple[PrepStatus, tuple[str, ...], str]]


def prepare_session(
    impl: Mapping[str, StepFn],
    *,
    ingest_only: bool = False,
    clock: Callable[[], float] = time.monotonic,
) -> PrepReport:
    """Run the §6.2B.1.1 sequence. Unimplemented steps report NOT_BUILT; nothing is faked."""
    report = PrepReport(ingest_only=ingest_only)
    for spec in STEPS:
        if ingest_only and not spec.ingest_only:
            report.results.append(StepResult(spec.n, spec.name, PrepStatus.SKIPPED, 0.0, (), "INGEST_ONLY"))
            continue
        fn = impl.get(spec.name)
        t0 = clock()
        missing: tuple[str, ...] = ()
        if fn is None:
            status, detail = PrepStatus.NOT_BUILT, "arrives in a later build phase"
        else:
            try:
                status, missing, detail = fn()
            except Exception as exc:  # a step that throws has failed, it does not crash START
                status, missing, detail = PrepStatus.FAILED, (), repr(exc)
        report.results.append(StepResult(spec.n, spec.name, status, (clock() - t0) * 1000.0, missing, detail))
        if spec.blocking and status is PrepStatus.FAILED:
            break  # START is refused; later steps would only waste the budget
    return report


@dataclass(frozen=True)
class LadderInputs:
    start_pressed: bool
    prepared: bool
    trading_armed: bool
    feeds_connected: bool
    ticks_arriving: bool
    er_bars: int
    er_window: int
    auction_state_known: bool
    feeds_healthy: bool
    all_preconditions: bool
    ingest_only: bool = False


def derive_rung(x: LadderInputs) -> Rung:
    """The rung is derived, never typed (§3.B.5). INGEST_ONLY sessions stop at ACCUMULATING."""
    if not x.start_pressed:
        return Rung.BOOT
    if not (x.prepared and x.feeds_connected):
        return Rung.PREPARING
    if not x.ticks_arriving:
        return Rung.READY if (x.trading_armed or x.ingest_only) else Rung.PREPARING
    if x.ingest_only or not x.trading_armed:
        return Rung.ACCUMULATING
    if x.er_bars < x.er_window or not x.auction_state_known or not x.feeds_healthy:
        return Rung.ACCUMULATING
    if not x.all_preconditions:
        return Rung.ARMED
    return Rung.TRADING


class SessionControl:
    """START / STOP state. STOP is P0 and latches KILL_SWITCH until the owner clears it."""

    def __init__(self) -> None:
        self.start_pressed = False
        self.trading_armed = False
        self.kill_switch = False
        self.last_report: PrepReport | None = None

    def start(self, run_prep: Callable[[], PrepReport]) -> PrepReport | str:
        if self.kill_switch:
            return "REFUSED: KILL_SWITCH latched; owner must clear it"
        self.start_pressed = True
        report = run_prep()
        self.last_report = report
        self.trading_armed = report.ready and not report.ingest_only
        return report

    def stop(self) -> None:
        self.trading_armed = False
        self.kill_switch = True

    def clear_kill_switch(self) -> None:
        self.kill_switch = False

    def after_restart(self) -> None:
        """A process restart drops to BOOT with TRADING_ARMED false; new entries need START again."""
        self.start_pressed = False
        self.trading_armed = False
