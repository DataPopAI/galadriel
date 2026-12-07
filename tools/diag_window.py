"""Read-only diagnosis of a trading window: why the system did or did not trade (owner question 2026-12-07).

    python -m tools.diag_window 14:20 14:55

Prints, for today's IST session and the window given: the 1-minute futures bars, every strategy that fired,
every plan the opportunity tracker refused (and why), the agents' decisions and fills, and the live view /
agents status now. Reads files only; changes nothing.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from agents.runner import agents_dir
from engine.plumbing.live_view import live_status_path, live_view_path
from engine.plumbing.opportunities import signals_path

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _load(p: Path) -> Any:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _in(ts: Any, a: str, b: str) -> bool:
    t = str(ts or "")[11:16]
    return a <= t <= b


def main(a: str, b: str) -> None:
    day = dt.datetime.now(IST).date().isoformat()
    st = _load(live_status_path()) or {}
    print("NOW", dt.datetime.now(IST).strftime("%H:%M:%S"), "live status", st.get("status"), "data", st.get("data_ts"),
          "lag", st.get("lag_sec"))  # fmt: skip
    view = _load(live_view_path()) or {}
    print("view ts", (view.get("live") or {}).get("ts"))
    print("\nBARS")
    for x in view.get("bars") or []:
        if _in(x.get("t"), a, b):
            print(" ", str(x["t"])[11:16], x.get("o"), x.get("h"), x.get("l"), x.get("c"), "v", x.get("v"))
    s = view.get("strategies") or {}
    print("\nELIGIBLE", len(s.get("eligible") or []), "INELIGIBLE", s.get("ineligible"), "EXCLUDED", s.get("excluded"))
    fired = Counter((str(f.get("ts"))[11:16], f.get("strategy"), f.get("dir")) for f in s.get("fired") or []
                    if _in(f.get("ts"), a, b))  # fmt: skip
    print("FIRED (kept in view)", dict(fired))
    sig = _load(signals_path(day)) or {}
    rows = sig.get("signals") if isinstance(sig, dict) else sig
    print("\nTRACKER TAGS")
    for o in rows or []:
        if _in(o.get("ts"), a, b):
            print(" ", json.dumps({k: o.get(k) for k in ("ts", "strategy", "side", "strike", "status", "entry_premium",
                                                          "exit_premium", "pnl_net")})[:300])  # fmt: skip
    rej = _load(signals_path(day).with_suffix(".rejects.json")) or []
    win = [r for r in rej if _in(r.get("ts"), a, b)]
    print("\nTRACKER REFUSALS", len(win), dict(Counter((r.get("strategy"), r.get("why")) for r in win)))
    for r in win[:: max(1, len(win) // 12)]:
        print(" ", json.dumps({k: r.get(k) for k in ("ts", "strategy", "side", "why", "fut", "invalidation")})[:250])
    print("\nAGENTS")
    jp = agents_dir() / "agents_journal.jsonl"
    try:
        lines = jp.read_text().splitlines()
    except OSError:
        lines = []
    ev = Counter()
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if not _in(r.get("ts"), a, b):
            continue
        ev[r.get("event")] += 1
        if r.get("event") in {"DECISION", "FILL_BUY", "FILL_SELL", "FILL_SELL_PART", "REFUSED", "ERROR", "STATE"}:
            txt = {k: r.get(k) for k in ("ts", "event", "action", "reason", "strategy", "side", "strike")}
            txt["why"] = str(r.get("thesis") or r.get("detail") or r.get("message") or "")[:220]
            print(" ", json.dumps(txt)[:420])
    print("  events", dict(ev))
    ag = _load(agents_dir() / "agents_view.json") or {}
    print("\nAGENTS STATUS", {k: ag.get(k) for k in ("ts", "rung", "armed", "view_ok", "last_error", "trades_today")})


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "14:20", sys.argv[2] if len(sys.argv) > 2 else "14:55")
