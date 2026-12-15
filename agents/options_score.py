"""The Options view as a measured source of direction (owner 2026-12-15 07:37: "analyzing options chain in real time
also give markets directional bias, tells who is winning or waiting to win … using options data just to decide which
strike … decreases the power of trading system").

Once a minute the options read of that moment is recorded — the MRTIE fused OPTIONS family (chain buildup lean,
net writer bias, PCR change since the open, futures OI buildup, the Options agent's report), its parts and the
Options agent's own call — with the futures price. 15 and 30 minutes later the futures move is filled in and the call
scored: a BULLISH call (fused value ≥ +LEAN) is a hit when the futures rose, BEARISH when they fell; NEUTRAL is not
scored. Only completed rows are written (galadriel.options_call_scores), so a row is never edited.

Over the sessions this gives the hit rate and the information coefficient (rank correlation of the signed call with
the forward move) of the options view as a whole and of each part — the evidence for how much weight options deserve
as a directional input (docs/STRATEGY_TESTER.md: weight is earned, not assumed).
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any

__all__ = ["LEAN", "OptionsCallScorer", "summarize"]

LEAN = 0.15  # |fused OPTIONS family| that counts as a call (MRTIE's own agreement threshold)
HORIZONS = (15, 30)


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


class OptionsCallScorer:
    def __init__(self, sink: Callable[[str, Mapping[str, Any], dt.datetime], None] | None = None) -> None:
        self.sink = sink
        self.pending: list[dict[str, Any]] = []
        self.last_minute: dt.datetime | None = None

    def observe(self, now: dt.datetime, fut: float | None, market_state: Mapping[str, Any] | None,
                opt_report: Mapping[str, Any] | None) -> None:  # fmt: skip
        """Every cycle: fill due horizons; once a minute, record a new call."""
        fut = _f(fut)
        if fut is None:
            return
        self._fill(now, fut)
        minute = now.replace(second=0, microsecond=0)
        if self.last_minute == minute or not dt.time(9, 15) <= now.time() < dt.time(15, 30):
            return
        self.last_minute = minute
        ms = market_state or {}
        ev = {k: (x or {}).get("score") for k, x in ((ms.get("trend_read") or {}).get("evidence") or {}).items()}
        fam = ((ms.get("fusion") or {}).get("families") or {}).get("OPTIONS") or {}
        v = _f(fam.get("value"))
        call = "NEUTRAL" if v is None or abs(v) < LEAN else ("BULLISH" if v > 0 else "BEARISH")
        r = opt_report or {}
        parts = [{"item": i.get("item"), "value": i.get("value"), "reliability": i.get("reliability")}
                 for i in ((market_state or {}).get("evidence") or [])
                 if i.get("family") == "OPTIONS" and i.get("horizon", "day") == "day"]  # fmt: skip
        self.pending.append({
            "t": minute, "call": call, "value": v, "fut": fut,
            "features": {"family_value": v, "parts": parts, "agent_direction": r.get("direction"),
                         "agent_confidence": r.get("confidence"), "agent_status": r.get("status"),
                         # the trend read's live streams (agents/trend_evidence.py), scored here so their weight
                         # is earned: the full option chain since the open and the order flow
                         "chain_score": ev.get("chain"), "flow_score": ev.get("flow"),
                         "trend_read": (ms.get("trend_read") or {}).get("direction")},
        })  # fmt: skip

    def _fill(self, now: dt.datetime, fut: float) -> None:
        keep: list[dict[str, Any]] = []
        for p in self.pending:
            if p["t"].date() != now.date():  # the session ended before +30 min: horizons beyond the close stay empty
                self._emit(p, now)
                continue
            for h in HORIZONS:
                if f"fut_{h}" not in p and now >= p["t"] + dt.timedelta(minutes=h):
                    p[f"fut_{h}"] = fut
            if all(f"fut_{h}" in p for h in HORIZONS) or now.time() >= dt.time(15, 30):
                self._emit(p, now)
            else:
                keep.append(p)
        self.pending = keep

    def _emit(self, p: Mapping[str, Any], now: dt.datetime) -> None:
        if self.sink is None:
            return
        up = {"BULLISH": 1, "BEARISH": -1}.get(p["call"], 0)
        row: dict[str, Any] = {"event_key": f"{p['t'].isoformat()}", "ts": p["t"].isoformat(),
                               "session_date": p["t"].date().isoformat(), "call": p["call"],
                               "confidence": None if p["value"] is None else round(abs(float(p["value"])), 3),
                               "signed": None if p["value"] is None else round(float(p["value"]), 3),
                               "fut": p["fut"], "features": p["features"]}  # fmt: skip
        for h in HORIZONS:
            fx = p.get(f"fut_{h}")
            ret = None if fx is None else round(float(fx) - float(p["fut"]), 2)
            row[f"fut_{h}"], row[f"ret_{h}_pts"] = fx, ret
            row[f"hit_{h}"] = None if not up or ret is None or ret == 0 else (ret > 0) == (up > 0)
        try:
            self.sink("options_call_scores", row, now)
        except Exception:  # never disturbs the trading loop
            import logging  # noqa: PLC0415

            logging.getLogger("galadriel.agents.options_score").exception("options call row")


def load_rows(dsn: str | None, day: dt.date, sessions: int = 60) -> list[dict[str, Any]]:
    """The scored minutes of the last ``sessions`` sessions before ``day`` ([] without a database)."""
    if not dsn:
        return []
    try:
        import psycopg  # noqa: PLC0415

        with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as conn:
            rows = conn.execute(
                "SELECT session_date, signed, hit_15, ret_15_pts, features FROM galadriel.options_call_scores "
                "WHERE session_date < %s AND session_date >= %s::date - %s ORDER BY ts",
                (day, day, int(sessions * 1.6)),
            ).fetchall()
    except Exception:
        return []
    return [{"session_date": d, "signed": sg, "hit_15": h, "ret_15_pts": r, "features": f} for d, sg, h, r, f in rows]


def _spearman(xs: list[float], ys: list[float]) -> float | None:
    from engine.core.stats import spearman_rho  # noqa: PLC0415

    return None if len(xs) < 10 else spearman_rho(xs, ys)


def summarize(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Hit rate and information coefficient per horizon, for the fused options view and the Options agent's call."""
    out: dict[str, Any] = {"rows": len(rows), "sessions": len({str(r.get("session_date")) for r in rows})}
    for h in HORIZONS:
        hits = [r[f"hit_{h}"] for r in rows if r.get(f"hit_{h}") is not None]
        pairs = [(float(r["signed"]), float(r[f"ret_{h}_pts"])) for r in rows
                 if r.get("signed") is not None and r.get(f"ret_{h}_pts") is not None]  # fmt: skip
        ag = []
        for r in rows:
            d = str(((r.get("features") or {}).get("agent_direction")) or "").upper()
            u = 1 if d in ("LONG", "BULLISH") else -1 if d in ("SHORT", "BEARISH") else 0
            ret = r.get(f"ret_{h}_pts")
            if u and ret not in (None, 0):
                ag.append((float(ret) > 0) == (u > 0))
        ic = _spearman([a for a, _ in pairs], [b for _, b in pairs])
        out[f"h{h}"] = {
            "calls": len(hits), "hit_rate": round(sum(hits) / len(hits), 3) if hits else None,
            "ic": None if ic is None else round(ic, 3),
            "agent_calls": len(ag), "agent_hit_rate": round(sum(ag) / len(ag), 3) if ag else None,
        }  # fmt: skip
    from agents.trend_evidence import kappas_from_rows  # noqa: PLC0415

    out["streams"] = kappas_from_rows(rows)
    return out
