"""Read-only study: which moves the system had a chance to trade, and which gate or missing signal stopped it.

    uv run python tools/trend_study.py [YYYY-MM-DD] [MOVE_PTS] [HORIZON_MIN] [VIEW_JSON]

For one session (default today): the 1-minute futures bars (live view, or the archived view for a past day),
the tracker's rejected plans (signals/<day>.rejects.json) and the agents' journal. A "move" is a bar from
which price ran >= MOVE_PTS (default 30) in one direction within HORIZON_MIN (default 15) minutes before
running MOVE_PTS / 2 the other way. For every move start it prints what fired in that direction within 5
minutes, every reject reason for that side, and counts the whole day's rejects by gate x strategy x side.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from engine.plumbing.clock import IST
from engine.plumbing.live_view import live_view_path
from engine.plumbing.opportunities import signals_path


def _load(p: Path) -> Any:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _hm(ts: Any) -> str:
    return str(ts)[11:16]


def moves(bars: list[dict[str, Any]], pts: float, horizon: int) -> list[tuple[str, str, float, float, str]]:
    """(start HH:MM, side, start close, best price, end HH:MM) — side CE for up moves."""
    out = []
    for i, b in enumerate(bars):
        c0 = float(b["c"])
        hi, lo, ok_up, ok_dn = c0, c0, None, None
        for b2 in bars[i + 1 : i + 1 + horizon]:
            hi, lo = max(hi, float(b2["h"])), min(lo, float(b2["l"]))
            if ok_up is None and c0 - lo >= pts / 2:
                ok_up = False
            if ok_dn is None and hi - c0 >= pts / 2:
                ok_dn = False
            if ok_up is None and hi - c0 >= pts:
                ok_up = True
                out.append((_hm(b["t"]), "CE", c0, hi, _hm(b2["t"])))
            if ok_dn is None and c0 - lo >= pts:
                ok_dn = True
                out.append((_hm(b["t"]), "PE", c0, lo, _hm(b2["t"])))
            if ok_up is not None and ok_dn is not None:
                break
    return out


def main(day: str, pts: float, horizon: int, view_path: Path | None = None) -> None:
    view = _load(view_path or live_view_path()) or {}
    bars = [b for b in view.get("bars") or [] if str(b.get("t", ""))[:10] == day and not b.get("forming")]
    rej = _load(signals_path(day).with_suffix(".rejects.json")) or []
    print(f"{day}: {len(bars)} bars, {len(rej)} rejected plans")
    sig = _load(signals_path(day)) or {}
    items = sig.get("signals") if isinstance(sig, dict) else sig
    print("\nOPPORTUNITIES (tracker):")
    for o in items or []:
        read = (o.get("market_read") or {}).get("score") if isinstance(o.get("market_read"), dict) else None
        print(
            f"  {str(o.get('ts'))[11:19]} {o.get('strategy')} {o.get('side')} fut {o.get('fut')} "
            f"{o.get('status')} {o.get('exit_reason') or o.get('outcome') or ''} net {o.get('pnl_net')} "
            f"exit {str(o.get('exit_ts') or '')[11:19]} read {read}"
        )
    print("\nREJECTS BY GATE x SIDE:", dict(Counter((r.get("why"), r.get("side")) for r in rej).most_common()))
    print("\nREJECTS BY STRATEGY x SIDE x GATE:")
    for k, n in Counter((r.get("strategy"), r.get("side"), r.get("why")) for r in rej).most_common(40):
        print(f"  {n:5d} {k}")
    mv = moves(bars, pts, horizon)
    # collapse consecutive starts of the same move
    starts: list[tuple[str, str, float, float, str]] = []
    for m in mv:
        if starts and starts[-1][1] == m[1] and m[0] <= starts[-1][4]:
            continue
        starts.append(m)
    print(f"\nMOVES >= {pts:.0f} pts within {horizon} min (first bar of each): {len(starts)}")
    for t0, side, c0, best, t1 in starts:
        a = dt.datetime.fromisoformat(f"{day}T{t0}:00").replace(tzinfo=IST)
        b = a + dt.timedelta(minutes=5)
        w = [
            r
            for r in rej
            if r.get("side") == side and a.isoformat()[:16] <= str(r.get("ts"))[:16] <= b.isoformat()[:16]
        ]
        opp = [
            r
            for r in rej
            if r.get("side") != side and a.isoformat()[:16] <= str(r.get("ts"))[:16] <= b.isoformat()[:16]
        ]
        print(f"\n  {t0} {side} from {c0:.1f} to {best:.1f} ({abs(best - c0):.0f} pts, by {t1})")
        print(f"    {side} plans rejected: {dict(Counter((r.get('strategy'), r.get('why')) for r in w))}")
        print(f"    opposite plans rejected: {dict(Counter((r.get('strategy'), r.get('why')) for r in opp))}")
        for r in w[:4]:
            keys = ("ts", "strategy", "why", "fut", "level_price", "reward_risk", "detail")
            print("     ", json.dumps({k: r.get(k) for k in keys})[:300])


if __name__ == "__main__":
    a = sys.argv[1:]
    main(a[0] if a else dt.datetime.now(IST).date().isoformat(), float(a[1]) if len(a) > 1 else 30.0,
         int(a[2]) if len(a) > 2 else 15, Path(a[3]) if len(a) > 3 else None)  # fmt: skip
