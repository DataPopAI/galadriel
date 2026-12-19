"""Rebuild an archived session's options-based level map (engine/ind/../opt/option_levels.py) from the stored chain.

    python -m tools.option_levels_day 2026-12-18

Steps through galadriel.option_chain_snapshots of that day one snapshot a minute (nearest expiry), feeds the map
exactly as the live view does, and writes the result as the session's drawn zones in
``levels_<date>.json`` beside live_view.json (the level map's zones are kept under ``sr_zones_level_map``).
Read-only on market data. Owner 2026-12-19 20:03: the options map replaces the drawn S/R levels on the chart.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.opt.option_levels import OptionLevels
from engine.plumbing.live_view import live_view_path

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def main(argv: list[str]) -> int:
    import psycopg  # noqa: PLC0415

    day = dt.date.fromisoformat(argv[1])
    with psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True, connect_timeout=10) as conn:
        row = conn.execute("SELECT min(expiry) FROM galadriel.option_chain_snapshots WHERE session_date = %s",
                           (day,)).fetchone()  # fmt: skip
        exp = row[0] if row else None
        if exp is None:
            print(json.dumps({"error": f"no chain snapshots for {day}"}))
            return 1
        stamps = [r[0] for r in conn.execute(
            "SELECT min(snapshot_ts) FROM galadriel.option_chain_snapshots WHERE session_date = %s AND expiry = %s "
            "GROUP BY date_trunc('minute', snapshot_ts) ORDER BY 1", (day, exp)).fetchall()]  # fmt: skip
        ol = OptionLevels()
        last_fut = None
        for ts in stamps:
            rows = conn.execute(
                "SELECT strike, option_type, oi, gamma, spot, basis FROM galadriel.option_chain_snapshots "
                "WHERE snapshot_ts = %s AND expiry = %s", (ts, exp)).fetchall()  # fmt: skip
            if not rows:
                continue
            spot = next((float(r[4]) for r in rows if r[4] is not None), None)
            basis = next((float(r[5]) for r in rows if r[5] is not None), None)
            fut = None if spot is None or basis is None else spot + basis
            last_fut = fut or last_fut
            body = {"spot": spot, "rows": [{"expiry": exp.isoformat(), "strike": float(k), "type": str(t),
                                            "oi": None if oi is None else float(oi),
                                            "gamma": None if g is None else float(g)}
                                           for k, t, oi, g, _, _ in rows]}  # fmt: skip
            ol.update(ts.astimezone(IST), body, fut)
    zones = ol.zones(last_fut)
    p = live_view_path().with_name(f"levels_{day.isoformat()}.json")
    saved = json.loads(p.read_text()) if p.exists() else {"date": day.isoformat()}
    if "sr_zones_level_map" not in saved and saved.get("sr_zones"):
        saved["sr_zones_level_map"] = saved["sr_zones"]
    saved["sr_zones"] = zones
    saved["option_levels"] = ol.summary()
    p.write_text(json.dumps(saved, default=str))
    print(json.dumps({"day": day.isoformat(), "snapshots": len(stamps), "zones": [
        {"label": z["label"], "strike": z["strike"], "futures": z["price"], "oi": z["oi"]} for z in zones],
        "changes": ol.changes, "file": str(p)}, indent=1, default=str))  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
