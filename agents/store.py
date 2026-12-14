"""The agents' journal to Supabase (owner brief 2026-12-12 §11, §15): every record goes to an fsync'd local
write-ahead log first (engine/plumbing/wal.py), and a background flusher writes it to the database exactly once
(``galadriel.wal_applied``). A slow or unreachable database delays the journal, never a stop or an order; a row
the database refuses is skipped and reported (``failed``), never retried in a loop.

What is written (migration 0020 + the reused 0002 tables):
  market_snapshots, agent_analysis   — every decision cycle and every report used in it
  trade_proposals                    — decision + setup + risk verdict + execution request, one row per proposal
  decision_log                       — every central decision (ENTER / REFUSE with the failing stage)
  trade_log, trade_reasons, trade_events (+ trade_log_close) — each PAPER trade from entry to exit
  active_positions                   — the supervisor's current state of each position (upserted)
  trading_memory, agent_performance  — one outcome note per closed trade, and each agent's call on it
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from engine.exe.journal import Journal
from engine.plumbing.wal import Wal, WalWriter

__all__ = ["Store"]

log = logging.getLogger("galadriel.agents.store")
FLUSH_SEC = 5.0


def _ns(ts: str | dt.datetime) -> int:
    t = ts if isinstance(ts, dt.datetime) else dt.datetime.fromisoformat(str(ts))
    return int(t.timestamp() * 1e9)


class Store:
    def __init__(self, directory: Path, config_hash: str, dsn: str | None) -> None:
        self.directory, self.dsn = directory, dsn
        self.config_hash = config_hash
        self.day: str | None = None
        self.wal: Wal | None = None
        self.journal: Journal | None = None
        self.writer = WalWriter(dsn) if dsn else None
        self.lock = threading.Lock()
        self.flushed = 0
        self.last_error: str | None = None
        self.seen_snapshots: set[str] = set()
        self.logged: set[str] = set()

    def _wal(self, now: dt.datetime) -> Wal:
        d = now.date().isoformat()
        if self.wal is None or self.day != d:
            if self.wal is not None:
                self.wal.close()
            self.day = d
            # the WAL id is "<stem>:<seq>" and the database lands each id once: the stem names the folder too,
            # so two journals of the same day (a replay, a test) never collide in galadriel.wal_applied
            tag = hashlib.sha1(str(self.directory.resolve()).encode()).hexdigest()[:6]  # noqa: S324 - an id
            self.wal = Wal(self.directory, f"agents-{d}-{tag}")
            self.journal = Journal(self.wal, self.config_hash)
            self.seen_snapshots = set()
        return self.wal

    def put(self, table: str, row: Mapping[str, Any], now: dt.datetime) -> None:
        try:
            with self.lock:
                self._wal(now).append(table, row, _ns(now))
        except Exception:  # the journal never stops the trading loop
            log.exception("journal write failed: %s", table)

    def journal_for(self, now: dt.datetime) -> Journal:
        with self.lock:
            self._wal(now)
            assert self.journal is not None
            return self.journal

    # -- records -------------------------------------------------------------------------------------
    def snapshot(self, snap: Mapping[str, Any], now: dt.datetime) -> None:
        sid = str(snap["id"])
        with self.lock:
            self._wal(now)  # a new day's WAL resets the seen set first
        if sid in self.seen_snapshots:
            return
        self.seen_snapshots.add(sid)
        self.put(
            "market_snapshots",
            {
                "snapshot_id": sid,
                "ts": snap["ts"],
                "data_ts": snap.get("data_ts"),
                "price": snap.get("price"),
                "age_sec": snap.get("age_sec"),
                "stale": bool(snap.get("stale")),
                "session_date": now.date().isoformat(),
            },
            now,
        )

    def report(self, rep: Mapping[str, Any], model: str | None, now: dt.datetime) -> None:
        self.put(
            "agent_analysis",
            {
                "snapshot_id": rep["market_snapshot_id"],
                "agent": rep["agent"],
                "ts": rep["timestamp"],
                "direction": rep.get("direction"),
                "confidence": rep.get("confidence"),
                "data_quality": rep.get("data_quality"),
                "status": rep.get("status"),
                "model": model,
                "report": dict(rep),
            },
            now,
        )

    def decision(self, dec: Mapping[str, Any], now: dt.datetime) -> None:
        stage = next((str(x) for x in dec.get("reasoning") or [] if str(x).startswith("stage")), "")
        self.put(
            "decision_log",
            {
                "decision_id": dec["decision_id"],
                "ts": now.isoformat(),
                "session_date": now.date().isoformat(),
                "action": "ENTER" if dec.get("decision") in ("LONG", "SHORT", "STRADDLE") else "REFUSE",
                "strategy_id": dec.get("strategy"),
                "strategy_version": None,
                "failing_gate": None
                if dec.get("decision") in ("LONG", "SHORT", "STRADDLE")
                else (dec.get("reason_code") or stage[:120] or None),
                "scores": {
                    k: (
                        {kk: vv for kk, vv in dec[k].items() if kk != "lifecycle"}
                        if k == "market_direction_detail" and isinstance(dec.get(k), Mapping)
                        else dec.get(k)
                    )
                    for k in (
                        "consensus_score",
                        "supporting_agents",
                        "contradicting_agents",
                        "neutral_agents",
                        "stages",
                        "market_bias",
                        "market_direction",
                        "market_direction_detail",
                        "evidence_record",
                        "reason_code",
                        "weights",
                        "market_snapshot_id",
                    )
                },
                "switch_position": "PAPER",
                "effective_mode": "PAPER",
                "config_hash": self.config_hash,
            },
            now,
        )

    def proposal(self, row: Mapping[str, Any], now: dt.datetime) -> None:
        self.put("trade_proposals", row, now)

    def position_state(self, pos: Mapping[str, Any], now: dt.datetime, closed: Mapping[str, Any] | None = None) -> None:
        m = pos.get("mgmt") or {}
        row = {
            "trade_id": pos["trade_id"],
            "mode": "PAPER",
            "approval_id": pos.get("approval_id"),
            "snapshot_id": pos.get("snapshot_id"),
            "symbol": pos["symbol"],
            "side": pos["side"],
            "strike": pos["strike"],
            "lots": 0 if closed else int(pos["lots"]),
            "lot_size": int(pos["lot"]),
            "entry_price": pos["entry"],
            "entry_fut": m.get("entry_fut"),
            "stop_fut": m.get("stop_fut"),
            "stop_fut0": m.get("stop_fut0"),
            "t1_fut": m.get("t1_fut"),
            "t2_fut": m.get("t2_fut"),
            "state": "CLOSED" if closed else str(m.get("state") or "OPEN"),
            "last_action": pos.get("last_action"),
            "plan": dict(pos.get("management") or {}),
            "opened_at": pos["opened"],
            "updated_at": now.isoformat(),
            "closed_at": None if not closed else closed.get("closed"),
            "exit_reason": None if not closed else closed.get("reason"),
            "realized_pnl": None if not closed else closed.get("pnl_total"),
            "structure": pos.get("structure"),
        }
        ds = pos.get("dtme")
        if ds is not None:  # the trade-management engine's state (migration 0022)
            row.update({
                "thesis": pos.get("thesis"),
                "fill": {"order_id": pos.get("order_id"), "status": pos.get("order_status"),
                         "lots": int(m.get("lots0") or pos["lots"]), "price": pos["entry"]},
                "targets": {"t1_fut": m.get("t1_fut"), "t2_fut": m.get("t2_fut"), "premium": pos.get("target")},
                "partial_exits": list(pos.get("partial_exits") or []),
                "continuation_score": ds.get("score"),
                "component_scores": ds.get("components") or {},
                "score_coverage": ds.get("coverage"),
                "market_structure": ds.get("structure"),
                "management_state": ds.get("band"),
                "last_management_decision": pos.get("last_decision"),
                "exit_warnings": list(ds.get("warnings") or []),
                "exit_audit": None if not closed else closed.get("audit"),
            })  # fmt: skip
        self.put("active_positions", row, now)

    # -- the flusher ---------------------------------------------------------------------------------
    def flush(self) -> int:
        if self.writer is None or self.wal is None:
            return 0
        try:
            n = self.writer.flush(self.wal.path, skip_errors=True)
            self.flushed += n
            self.last_error = None
        except Exception as exc:  # database down: the WAL keeps everything; the next flush retries
            self.last_error = repr(exc)[:200]
            return 0
        for wid, err in self.writer.failed.items():
            if wid not in self.logged:  # each refused row is reported once
                self.logged.add(wid)
                log.warning("journal row refused %s: %s", wid, err)
        return n

    def status(self) -> dict[str, Any]:
        return {
            "wal": None if self.wal is None else str(self.wal.path),
            "flushed": self.flushed,
            "refused": len(self.writer.failed) if self.writer else 0,
            "db": bool(self.dsn),
            "last_error": self.last_error,
        }
