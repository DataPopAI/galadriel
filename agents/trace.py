"""Central event and decision trace (owner 2026-12-12 18:14: "every market-data event should be traceable through
the desks, agents, strategy decision, risk approval and simulated order").

One trace id per analysed market snapshot (``market_snapshot_id``). Every stage of a cycle is timed and every hand-off
is written as one JSON line to ``<state>/agents/trace/<date>.jsonl``:

    CYCLE.inputs the market-data → desk leg (``view_inputs``): each desk's own input time (order book receive, option
                chain snapshot, strategy evaluation, OI analysis), the newest record, the view's write time, and the
                ingest → view and view → agent delays — so a decision is traceable back to the market event
    CYCLE       the analysis stages' durations (price state, plans, MRTIE, selection, specialists, Strategies agent,
                decision), the reports used (desk, snapshot id, status, why rejected), MRTIE and selection results
    DECISION    decision id, side, strategy, consensus — enqueued for risk approval
    RISK        decision id → approval id, verdict, reason, queue wait
    ORDER       approval id → order id, status, filled units, duplicate flag
    NOT_SENT    why an approved or decided entry did not become an order (expired, state changed, no quote)

Latency statistics (p50 / p95 / p99 / max over the last ``KEEP`` samples per stage) and loss / duplication counters
(decisions enqueued vs processed, duplicate orders, stale snapshots, rejected reports by reason) are kept in memory and
published in the orchestrator's view and in replay summaries. Tracing never raises into the trading path.
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import logging
import math
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

__all__ = ["KEEP", "Tracer", "pct", "view_inputs"]

log = logging.getLogger("galadriel.trace")
KEEP = 5000


def pct(xs: list[float], q: float) -> float | None:
    """Nearest-rank percentile (q in 0..100); None for no samples."""
    if not xs:
        return None
    s = sorted(xs)
    k = max(0, min(len(s) - 1, math.ceil(q / 100 * len(s)) - 1))
    return s[k]


class Tracer:
    def __init__(
        self, directory: Path | None, sink: Callable[[str, Mapping[str, Any], dt.datetime], None] | None = None
    ) -> None:
        self.directory = directory
        self.sink = sink  # the journal (Store.put → WAL → galadriel.decision_trace), when configured
        self._seq: collections.Counter[tuple[str | None, str]] = collections.Counter()
        self.lock = threading.Lock()
        self.samples: dict[str, collections.deque[float]] = collections.defaultdict(
            lambda: collections.deque(maxlen=KEEP)
        )
        self.counters: collections.Counter[str] = collections.Counter()
        self._day: str | None = None
        self._fh: Any = None

    # -- latency ----------------------------------------------------------------------------------
    def sample(self, stage: str, ms: float | None) -> None:
        if ms is None:
            return
        with self.lock:
            self.samples[stage].append(float(ms))

    @contextmanager
    def span(self, stage: str, out: dict[str, float] | None = None) -> Iterator[None]:
        t0 = time.perf_counter()
        try:
            yield
        finally:
            ms = (time.perf_counter() - t0) * 1000
            self.sample(stage, ms)
            if out is not None:
                out[stage] = round(ms, 1)

    def count(self, name: str, n: int = 1) -> None:
        with self.lock:
            self.counters[name] += n

    # -- events -----------------------------------------------------------------------------------
    def event(self, now: dt.datetime, kind: str, trace_id: str | None, **fields: Any) -> None:
        self.count(f"event.{kind}")
        if self.sink is not None:
            try:
                with self.lock:
                    self._seq[(trace_id, kind)] += 1
                    n = self._seq[(trace_id, kind)]
                self.sink("decision_trace", {
                    "event_key": f"{kind}:{trace_id}:{fields.get('decision_id') or ''}:{n}",
                    "ts": now.isoformat(), "session_date": now.date().isoformat(), "kind": kind,
                    "trace_id": trace_id, "decision_id": fields.get("decision_id"),
                    "approval_id": fields.get("approval_id"), "order_id": fields.get("order_id"),
                    "detail": json.loads(json.dumps(fields, default=str)),
                }, now)  # fmt: skip
            except Exception:
                log.exception("trace journal write failed")
        if self.directory is None:
            return
        try:
            rec = {"ts": now.isoformat(timespec="milliseconds"), "kind": kind, "trace_id": trace_id, **fields}
            line = json.dumps(rec, default=str, separators=(",", ":"))
            with self.lock:
                d = now.date().isoformat()
                if self._fh is None or self._day != d:
                    if self._fh is not None:
                        self._fh.close()
                    self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                    self._fh = (self.directory / f"{d}.jsonl").open("a", buffering=1)
                    self._day = d
                self._fh.write(line + "\n")
        except Exception:  # the trace never stops trading
            log.exception("trace write failed")

    # -- reporting --------------------------------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        with self.lock:
            lat = {
                k: {"n": len(v), "p50": _r(pct(list(v), 50)), "p95": _r(pct(list(v), 95)),
                    "p99": _r(pct(list(v), 99)), "max": _r(max(v) if v else None)}
                for k, v in sorted(self.samples.items())
            }  # fmt: skip
            c = dict(self.counters)
        enq, done = c.get("decisions_enqueued", 0), c.get("decisions_processed", 0)
        return {
            "latency_ms": lat,
            "counters": c,
            "integrity": {
                "decisions_enqueued": enq,
                "decisions_processed": done,
                "decisions_lost": max(0, enq - done - c.get("decisions_pending", 0)),
                "decisions_failed": c.get("decisions_failed", 0),  # processing raised: traced NOT_SENT, no order
                "duplicate_orders_blocked": c.get("orders_duplicate", 0),
            },
        }


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 1)


def report_status(rep: Mapping[str, Any] | None) -> dict[str, Any]:
    """A report's trace line: who, which snapshot, status, quality."""
    if not rep:
        return {"status": "MISSING"}
    return {k: rep.get(k) for k in ("market_snapshot_id", "status", "direction", "confidence", "data_quality",
                                     "timestamp")}  # fmt: skip


def _ts(x: Any) -> dt.datetime | None:
    if x is None:
        return None
    if isinstance(x, (int, float)) and x > 1e15:  # nanoseconds
        return dt.datetime.fromtimestamp(float(x) / 1e9, dt.UTC)
    try:
        t = dt.datetime.fromisoformat(str(x))
    except ValueError:
        return None
    return t if t.tzinfo else None


def view_inputs(view: Mapping[str, Any] | None, now: dt.datetime) -> dict[str, Any]:
    """The market-data → desk → view → agent leg of one snapshot (owner 2026-12-14 05:04: every market event
    traceable through the desks). Times are ISO; ages are milliseconds before ``now`` (None when absent)."""
    v = view or {}
    live = v.get("live") or {}
    opt = v.get("options") or {}
    pts = {
        "newest_record": live.get("data_ts"),
        "view_written": live.get("ts"),
        "orderbook_received": (v.get("orderbook") or {}).get("ts_receive"),
        "option_chain": opt.get("snapshot_ts"),
        "oi_analysis": ((opt.get("desk") or {}).get("oi_analysis") or {}).get("ts"),
        "strategy_eval": (v.get("strategies") or {}).get("eval_ts"),
    }
    out: dict[str, Any] = {}
    for k, x in pts.items():
        t = _ts(x)
        out[k] = None if t is None else t.isoformat(timespec="milliseconds")
        out[f"{k}_age_ms"] = None if t is None else round((now - t).total_seconds() * 1000)
    rec, wrote = _ts(pts["newest_record"]), _ts(pts["view_written"])
    out["ingest_to_view_ms"] = None if rec is None or wrote is None else round((wrote - rec).total_seconds() * 1000)
    out["view_to_agent_ms"] = None if wrote is None else round((now - wrote).total_seconds() * 1000)
    return out
