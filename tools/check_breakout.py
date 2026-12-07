"""Read-only: where day_extreme_breakout would have fired on today's 1-minute futures bars (live view).

    uv run python tools/check_breakout.py [HH:MM HH:MM] [view.json]

Uses the registered parameters (spec/strategy_registry.yaml) and the same session-percentile rule as the
live inputs (engine.ob.pctile.Dist, PCTILE_MIN_SAMPLES). The CVD-slope term is approximated by the bar's own
delta sign (the slope is not stored per bar), so this shows where the bar conditions held, not a replay.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

from engine.ob.pctile import Dist
from engine.plumbing.live_view import live_view_path
from engine.strat.registry import load_registry
from shared.config import startup


def main(a: str, b: str, path: Path) -> None:
    cfg = startup()
    e = load_registry(float(cfg.exe.MIN_TIME_STOP_MIN), float(cfg.exe.MIN_TARGET_PTS)).get("day_extreme_breakout")
    m, vpc, frac, open_min = (float(e.param(k)) for k in ("BRK_MIN_PTS", "BRK_VOL_PCTILE", "BRK_DELTA_FRAC",
                                                          "BRK_MIN_SESSION_MIN"))  # fmt: skip
    bars: list[dict[str, Any]] = [x for x in json.loads(path.read_text()).get("bars") or [] if not x.get("forming")]
    vol = Dist("bar_volume", int(cfg.exe.PCTILE_MIN_SAMPLES))
    hi = lo = None
    t0 = None
    for x in bars:
        t = dt.datetime.fromisoformat(str(x["t"]))
        t0 = t0 or t.replace(hour=9, minute=15, second=0)
        v, d, c = float(x["v"]), float(x.get("delta") or 0.0), float(x["c"])
        vp = vol.rank(v)
        vol.add(v)
        hm = t.strftime("%H:%M")
        if hi is not None and lo is not None and a <= hm <= b:
            ratio = d / v if v else 0.0
            up, dn = c > hi + m, c < lo - m
            surge = vp is not None and vp >= vpc
            late = (t - t0).total_seconds() / 60 >= open_min
            fire = late and surge and ((up and ratio >= frac) or (dn and ratio <= -frac))
            print(f"{hm} c {c:9.1f} hi {hi:9.1f} lo {lo:9.1f} vol {v:9.0f} pctile {vp if vp is None else round(vp)}"
                  f" delta {ratio:+.0%} {'BREAK UP' if up else 'BREAK DOWN' if dn else ''}"
                  f"{'  <-- FIRES ' + ('CE' if up else 'PE') if fire else ''}")  # fmt: skip
        hi = float(x["h"]) if hi is None else max(hi, float(x["h"]))
        lo = float(x["l"]) if lo is None else min(lo, float(x["l"]))


if __name__ == "__main__":
    args = sys.argv[1:]
    main(args[0] if args else "09:15", args[1] if len(args) > 1 else "15:30",
         Path(args[2]) if len(args) > 2 else live_view_path())  # fmt: skip
