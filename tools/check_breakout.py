"""Read-only: where day_extreme_breakout and flow_surge_momentum would have fired on today's 1-minute futures
bars (live view).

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
    sg = load_registry(float(cfg.exe.MIN_TIME_STOP_MIN), float(cfg.exe.MIN_TARGET_PTS)).get("flow_surge_momentum")
    s_vp, s_df, s_pos, s_rng = (float(sg.param(k)) for k in ("SURGE_VOL_PCTILE", "SURGE_DELTA_FRAC",
                                                              "SURGE_CLOSE_POS", "SURGE_RANGE_ATR"))  # fmt: skip
    atr: float | None = None
    prev_c: float | None = None
    n_atr = 0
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
        h_, l_, o_ = float(x["h"]), float(x["l"]), float(x["o"])
        tr = h_ - l_ if prev_c is None else max(h_ - l_, abs(h_ - prev_c), abs(l_ - prev_c))
        n_atr += 1  # noqa: SIM113
        atr_prev = atr
        atr = tr if atr is None else (atr * 13 + tr) / 14 if n_atr > 14 else (atr * (n_atr - 1) + tr) / n_atr
        prev_c = c
        rng = h_ - l_
        pos = (c - l_) / rng if rng > 0 else 0.5
        rd = d / v if v else 0.0
        surge = (vp is not None and vp >= s_vp and atr_prev is not None and rng >= s_rng * atr_prev
                 and (t - (t0 or t)).total_seconds() / 60 >= 30)  # fmt: skip
        sg_dir = ("CE" if surge and c > o_ and pos >= s_pos and rd >= s_df else
                  "PE" if surge and c < o_ and pos <= 1 - s_pos and rd <= -s_df else "")  # fmt: skip
        if hi is not None and lo is not None and a <= hm <= b:
            ratio = d / v if v else 0.0
            up, dn = c > hi + m, c < lo - m
            surge = vp is not None and vp >= vpc
            late = (t - t0).total_seconds() / 60 >= open_min
            fire = late and surge and ((up and ratio >= frac) or (dn and ratio <= -frac))
            print(f"{hm} c {c:9.1f} hi {hi:9.1f} lo {lo:9.1f} vol {v:9.0f} pctile {vp if vp is None else round(vp)}"
                  f" delta {ratio:+.0%} {'BREAK UP' if up else 'BREAK DOWN' if dn else ''}"
                  f"{'  <-- FIRES ' + ('CE' if up else 'PE') if fire else ''}"
                  f"{'  <-- SURGE ' + sg_dir if sg_dir else ''}")  # fmt: skip
        hi = float(x["h"]) if hi is None else max(hi, float(x["h"]))
        lo = float(x["l"]) if lo is None else min(lo, float(x["l"]))


if __name__ == "__main__":
    args = sys.argv[1:]
    main(args[0] if args else "09:15", args[1] if len(args) > 1 else "15:30",
         Path(args[2]) if len(args) > 2 else live_view_path())  # fmt: skip
