"""Rule-change proposals from the weekend review, and the owner's decisions on them (owner 2026-12-07).

The weekend review (engine/mem/review.py) scores every entry gate on the setups it refused. When a gate's
refused setups would clearly have won — ≥ 30 refusals and the Wilson 95 % lower bound of their win rate above
the 40 % break-even of a 1.5 R:R trade — it files a PROPOSAL here to relax that gate for that strategy.

* Code never applies a proposal by itself. The owner approves or rejects it on the dashboard
  (Risk & Settings → Rule proposals; dashboard login + TOTP), which is logged with time and source.
* Telegram announces each new proposal and can REJECT or list them, but cannot approve: no Telegram command
  may increase risk (TELEGRAM_SPEC §1 test 4), and relaxing a gate admits more trades.
* An approved proposal is in force from the next plan evaluation (agents/plans.py reads ``relaxed()``) and
  can be revoked the same way; every plan it lets through carries ``relaxed: [gate]`` so the next reviews
  measure the change on real outcomes.
* Only the selection gates are relaxable. Economics and safety gates (reward/risk, spread, liquidity,
  invalidation, stale quotes, distance from the level, limits) are never proposed.

State: ``learning/proposals.json`` (one list, newest last).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from engine.plumbing.paths import state_dir

__all__ = [
    "RELAXABLE",
    "decide",
    "file_proposals",
    "is_relaxable",
    "load",
    "proposals_path",
    "relaxed",
]

RELAXABLE = frozenset({"NOT_AT_KEY_LEVEL", "KEY_LEVEL_BEFORE_MIN_TARGET", "TWO_SIDED_MARKET",
                       "NO_INDEPENDENT_CONFIRMATION"})  # fmt: skip
REOPEN_GROWTH = 1.5  # a rejected proposal comes back only once its evidence has grown by half
_lock = threading.Lock()
_cache: dict[str, Any] = {"mtime": None, "relaxed": frozenset()}


def is_relaxable(gate: str) -> bool:
    return gate in RELAXABLE or gate.startswith("REGIME_")


def proposals_path() -> Path:
    p = state_dir() / "learning"
    p.mkdir(parents=True, exist_ok=True)
    return p / "proposals.json"


def load() -> list[dict[str, Any]]:
    try:
        rows = json.loads(proposals_path().read_text())
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict)]


def _save(rows: list[dict[str, Any]]) -> None:
    p = proposals_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, indent=1, default=str))
    os.chmod(tmp, 0o664)
    os.replace(tmp, p)


def file_proposals(gates: Iterable[Mapping[str, Any]], now: dt.datetime) -> list[dict[str, Any]]:
    """File a PENDING proposal for each PROPOSE_RELAX gate verdict that is relaxable and not already pending or
    approved (a rejected one returns only when its evidence has grown by REOPEN_GROWTH). Returns the new ones."""
    with _lock:
        rows = load()
        new: list[dict[str, Any]] = []
        for g in gates:
            if g.get("verdict") != "PROPOSE_RELAX" or not is_relaxable(str(g.get("gate"))):
                continue
            key = (str(g["gate"]), str(g["strategy"]))
            prev = [r for r in rows if (r["gate"], r["strategy"]) == key]
            last = prev[-1] if prev else None
            if last is not None and last["status"] in ("PENDING", "APPROVED"):
                continue
            if last is not None and int(g["n"]) < REOPEN_GROWTH * int(last["evidence"]["n"]):
                continue
            r = {"id": 1 + max((int(x["id"]) for x in rows), default=0), "gate": key[0], "strategy": key[1],
                 "change": f"stop blocking {key[1]} with {key[0]}", "status": "PENDING",
                 "created": now.isoformat(timespec="seconds"),
                 "evidence": {k: g.get(k) for k in ("n", "blocked_wins", "saved_losses", "timeouts", "win_rate",
                                                    "ci95")}}  # fmt: skip
            rows.append(r)
            new.append(r)
        if new:
            _save(rows)
        return new


def decide(pid: int, decision: str, source: str, now: dt.datetime) -> dict[str, Any]:
    """APPROVE / REJECT a pending proposal, or REVOKE an approved one. ``source`` 'DASHBOARD' or 'TELEGRAM';
    Telegram may only reject or revoke (both reduce risk). Raises ValueError with the reason otherwise."""
    decision = decision.upper()
    if decision not in ("APPROVE", "REJECT", "REVOKE"):
        raise ValueError("decision must be APPROVE, REJECT or REVOKE")
    if decision == "APPROVE" and source != "DASHBOARD":
        raise ValueError("approval only from the dashboard: no Telegram command may increase risk")
    with _lock:
        rows = load()
        r = next((x for x in rows if int(x["id"]) == int(pid)), None)
        if r is None:
            raise ValueError(f"no proposal #{pid}")
        want = {"APPROVE": "PENDING", "REJECT": "PENDING", "REVOKE": "APPROVED"}[decision]
        if r["status"] != want:
            raise ValueError(f"proposal #{pid} is {r['status']}, not {want}")
        r["status"] = {"APPROVE": "APPROVED", "REJECT": "REJECTED", "REVOKE": "REVOKED"}[decision]
        r.setdefault("history", []).append({"ts": now.isoformat(timespec="seconds"), "decision": decision,
                                            "source": source})  # fmt: skip
        _save(rows)
        return r


def relaxed() -> frozenset[tuple[str, str]]:
    """(gate, strategy) pairs the owner approved; re-read when the file changes (cheap on every plan)."""
    p = proposals_path()
    try:
        m = (str(p), p.stat().st_mtime_ns)
    except OSError:
        return frozenset()
    if m != _cache["mtime"]:
        _cache["relaxed"] = frozenset((str(r["gate"]), str(r["strategy"])) for r in load()
                                      if r.get("status") == "APPROVED" and is_relaxable(str(r["gate"])))  # fmt: skip
        _cache["mtime"] = m
    return _cache["relaxed"]  # type: ignore[no-any-return]
