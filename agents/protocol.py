"""The shared market snapshot and the common report envelope (owner brief 2026-12-12 §6).

Every agent that contributes to one decision cycle reads the SAME snapshot (``market_snapshot_id``) and returns
the same envelope:

```json
{"agent": "orderbook", "timestamp": "...", "market_snapshot_id": "S20261214-101502-3fa9c1", "instrument": "NIFTY",
 "timeframe": "1m/5m", "direction": "LONG|SHORT|NEUTRAL", "confidence": 0-100,
 "evidence": ["observed fact", ...], "interpretation": "...", "recommendation": "...",
 "contradictory_evidence": [...], "key_levels": [...], "invalidation_conditions": [...],
 "data_quality": "HIGH|MEDIUM|LOW", "valid_until": "...", "status": "SUCCESS|FAILED|STALE"}
```

``evidence`` holds observed facts, ``interpretation`` the analysis, ``recommendation`` what the agent would do —
kept apart as the brief asks. Confidence is a 0-100 judgement, never a probability. A report is used only while
``status`` is SUCCESS, its snapshot is the cycle's and ``valid_until`` has not passed (``usable``).
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Mapping
from typing import Any

__all__ = [
    "DATA_QUALITY",
    "DIRECTIONS",
    "REPORT_TTL_SEC",
    "envelope",
    "make_snapshot",
    "usable",
]

DIRECTIONS = ("LONG", "SHORT", "NEUTRAL")
DATA_QUALITY = ("HIGH", "MEDIUM", "LOW")
REPORT_TTL_SEC = 180.0  # a specialist report is valid this long after its snapshot (configurable via Settings)
SNAPSHOT_MAX_AGE_SEC = 15.0  # a live view older than this is a stale snapshot: no entry cycle runs on it


def _iso(x: dt.datetime) -> str:
    return x.isoformat(timespec="seconds")


def make_snapshot(view: Mapping[str, Any] | None, now: dt.datetime) -> dict[str, Any]:
    """One id for everything a decision cycle reads. The id hashes the view's data time and price, so two
    cycles on the same data share an id and a new market moment gets a new one."""
    v = view or {}
    live = v.get("live") or {}
    ob = v.get("orderbook") or {}
    price = ob.get("last_price") or live.get("price")
    data_ts = str(live.get("data_ts") or live.get("ts") or "")
    h = hashlib.sha1(f"{data_ts}|{price}".encode()).hexdigest()[:6]  # noqa: S324 - an id, not security
    try:
        age = (now - dt.datetime.fromisoformat(data_ts)).total_seconds() if data_ts else None
    except ValueError:
        age = None
    return {
        "id": f"S{now:%Y%m%d-%H%M%S}-{h}",
        "ts": _iso(now),
        "data_ts": data_ts or None,
        "price": None if price is None else float(price),
        "age_sec": None if age is None else round(age, 1),
        "stale": view is None or age is None or age > SNAPSHOT_MAX_AGE_SEC,
    }


def _strs(x: Any, n: int, k: int = 140) -> list[str]:
    if not isinstance(x, (list, tuple)):
        return []
    return [" ".join(str(i).split())[:k] for i in list(x)[:n] if str(i).strip()]


def envelope(
    agent: str,
    brief: Mapping[str, Any],
    reply: Mapping[str, Any] | None,
    snapshot: Mapping[str, Any],
    ttl_sec: float = REPORT_TTL_SEC,
) -> dict[str, Any]:
    """The common envelope around a validated brief (agents/briefs.py). Strict: a reply whose optional fields
    have the wrong type or value is FAILED (the brief is then neutral and unusable), never silently repaired."""
    ts = str(brief.get("ts"))
    r = reply or {}
    errors: list[str] = []
    dq = str(r.get("data_quality", "MEDIUM")).upper()
    if dq not in DATA_QUALITY:
        errors.append(f"data_quality {dq!r}")
    for k in ("evidence", "contradictory_evidence", "invalidation_conditions"):
        if k in r and not isinstance(r[k], (list, tuple)):
            errors.append(f"{k} not a list")
    ok = bool(brief.get("valid")) and not errors
    try:
        until = _iso(dt.datetime.fromisoformat(ts) + dt.timedelta(seconds=ttl_sec))
    except ValueError:
        until, ok = ts, False
        errors.append("timestamp")
    status = "SUCCESS" if ok else "FAILED"
    if brief.get("data_failed"):
        status = "FAILED"
    elif brief.get("stale"):
        status = "STALE"
    return {
        "agent": agent,
        "timestamp": ts,
        "market_snapshot_id": snapshot.get("id"),
        "instrument": "NIFTY",
        "timeframe": "1m/5m",
        "direction": brief.get("bias") if ok else "NEUTRAL",
        "confidence": round(100 * float(brief.get("conviction") or 0)) if ok else 0,
        "evidence": _strs(r.get("evidence"), 6),
        "interpretation": str(brief.get("note") or ""),
        "recommendation": " ".join(str(r.get("recommendation") or "").split())[:160],
        "contradictory_evidence": _strs(r.get("contradictory_evidence"), 5),
        "key_levels": list(brief.get("key_levels") or []),
        "invalidation_conditions": _strs(r.get("invalidation_conditions"), 4),
        "data_quality": dq if dq in DATA_QUALITY else "LOW",
        "valid_until": until,
        "status": status,
        "errors": errors + ([] if brief.get("valid") else list(brief.get("warnings") or [])[:2]),
    }


def usable(rep: Mapping[str, Any] | None, snapshot_id: str | None, now: dt.datetime) -> str | None:
    """None when a report may be used in this cycle, else why not (MISSING / FAILED / STALE / OTHER_SNAPSHOT /
    EXPIRED)."""
    if not rep:
        return "MISSING"
    if rep.get("status") != "SUCCESS":
        return str(rep.get("status") or "FAILED")
    if snapshot_id is not None and rep.get("market_snapshot_id") != snapshot_id:
        return "OTHER_SNAPSHOT"
    try:
        if dt.datetime.fromisoformat(str(rep.get("valid_until"))) < now:
            return "EXPIRED"
    except ValueError:
        return "EXPIRED"
    return None
