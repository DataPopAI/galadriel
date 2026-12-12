"""Does the trend-day detector (agents/trend.py) predict the next 30 / 60 minutes? Out-of-sample study on the
archived 1-minute Nifty futures bars (owner 2026-12-12 11:02: catch and ride the big moves).

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python -m tools.trend_study 2024-12-01 2025-12-01 2025-12-02 2026-12-11'

Train window → threshold grid (REGIME_MIN × ER_MIN) chosen by the t-statistic of the mean signed forward return;
test window → that choice evaluated once. Evaluated every 5 minutes 09:45–14:45 on closed bars only (no look-ahead):
the regime at minute i uses bars ≤ i; the forward return is close(i + h) − close(i), signed by the regime, in points
and in ATR(14) units; MFE = the best excursion in the regime's direction within h. Baseline = every evaluated minute.
History has no aggressor delta: the delta part is left out (agents/trend.py renormalises).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
from collections import defaultdict
from typing import Any

from agents.trend import trend_state

STEP = 5
HORIZONS = (30, 60)
GRID_REGIME = (0.45, 0.50, 0.55, 0.60, 0.65, 0.70)
GRID_ER = (0.20, 0.25, 0.30, 0.35)


def _atr(bars: list[dict[str, Any]], n: int = 14) -> float | None:
    if len(bars) < n + 1:
        return None
    trs = [
        max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"]))
        for p, b in zip(bars[-n - 1 : -1], bars[-n:], strict=True)
    ]
    return float(sum(trs) / n)


def load(dsn: str, d0: str, d1: str) -> dict[str, list[dict[str, Any]]]:
    import psycopg  # noqa: PLC0415

    days: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT session_date, ts, open, high, low, close, coalesce(volume, 0) FROM galadriel.candles_1m "
            "WHERE instrument = 'FUT' AND session_date BETWEEN %s AND %s ORDER BY session_date, ts",
            (d0, d1),
        ).fetchall()
    for sd, ts, o, h, lo, c, v in rows:
        days[sd.isoformat()].append({"t": ts.isoformat(), "o": float(o), "h": float(h), "l": float(lo),
                                     "c": float(c), "v": float(v), "delta": 0.0})  # fmt: skip
    return {d: b for d, b in days.items() if len(b) >= 300}


def samples(days: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Every 5 minutes 09:45–14:45: the trend parts (thresholds applied later) and the forward outcomes."""
    out = []
    for d, bars in days.items():
        for i in range(30, len(bars) - max(HORIZONS) - 1, STEP):
            t = dt.datetime.fromisoformat(bars[i]["t"])
            ist = (t + dt.timedelta(hours=5, minutes=30)).time() if t.utcoffset() == dt.timedelta(0) else t.time()
            if not (dt.time(9, 45) <= ist <= dt.time(14, 45)):
                continue
            hist = bars[: i + 1]
            st = trend_state({"bars": hist, "indicators": {}}, None, regime_min=9.0, er_min=9.0)  # parts only
            if st.get("score") is None:
                continue
            a = _atr(hist)
            if not a:
                continue
            c0 = bars[i]["c"]
            rec = {"day": d, "score": st["score"], "er": st["parts"]["er"], "above": st["parts"]["above_vwap"],
                   "atr": a}  # fmt: skip
            for h in HORIZONS:
                fw = bars[i + 1 : i + 1 + h]
                rec[f"r{h}"] = fw[-1]["c"] - c0
                rec[f"up{h}"] = max(b["h"] for b in fw) - c0
                rec[f"dn{h}"] = c0 - min(b["l"] for b in fw)
            out.append(rec)
    return out


def evaluate(xs: list[dict[str, Any]], regime_min: float, er_min: float, h: int) -> dict[str, Any]:
    sig = []
    for x in xs:
        if x["score"] >= regime_min and x["er"] >= er_min and x["above"] > 0.5:
            sig.append((1.0, x))
        elif x["score"] <= -regime_min and x["er"] >= er_min and x["above"] < 0.5:
            sig.append((-1.0, x))
    if len(sig) < 30:
        return {"n": len(sig)}
    r = [s * x[f"r{h}"] / x["atr"] for s, x in sig]
    pts = [s * x[f"r{h}"] for s, x in sig]
    mfe = [(x[f"up{h}"] if s > 0 else x[f"dn{h}"]) for s, x in sig]
    mean = sum(r) / len(r)
    sd = math.sqrt(sum((v - mean) ** 2 for v in r) / (len(r) - 1)) or 1e-9
    days = len({x["day"] for _, x in sig})
    # samples 5 min apart overlap a 30/60-min horizon: t on the per-DAY means is the honest one
    by_day: dict[str, list[float]] = defaultdict(list)
    for (_s, x), v in zip(sig, r, strict=True):
        by_day[x["day"]].append(v)
    dm = [sum(v) / len(v) for v in by_day.values()]
    dmean = sum(dm) / len(dm)
    dsd = math.sqrt(sum((v - dmean) ** 2 for v in dm) / max(len(dm) - 1, 1)) or 1e-9
    return {"n": len(sig), "days": days, "mean_atr": round(mean, 3), "mean_pts": round(sum(pts) / len(pts), 1),
            "hit": round(sum(1 for v in r if v > 0) / len(r), 3), "mfe_pts": round(sum(mfe) / len(mfe), 1),
            "t_days": round(dmean / (dsd / math.sqrt(len(dm))), 2), "sd_atr": round(sd, 3)}  # fmt: skip


def baseline(xs: list[dict[str, Any]], h: int) -> dict[str, Any]:
    r = [x[f"r{h}"] / x["atr"] for x in xs]
    return {
        "n": len(r),
        "mean_atr": round(sum(r) / len(r), 3),
        "abs_mean_atr": round(sum(abs(v) for v in r) / len(r), 3),
    }


def main() -> int:
    tr0, tr1, te0, te1 = sys.argv[1:5]
    dsn = os.environ["ENGINE_DSN"]
    train, test = samples(load(dsn, tr0, tr1)), samples(load(dsn, te0, te1))
    res: dict[str, Any] = {"train": [tr0, tr1, len(train)], "test": [te0, te1, len(test)], "grid": {}}
    best = None
    for rm in GRID_REGIME:
        for em in GRID_ER:
            e = evaluate(train, rm, em, 30)
            res["grid"][f"{rm}/{em}"] = e
            if e.get("t_days") is not None and e["days"] >= 20 and (best is None or e["t_days"] > best[2]):
                best = (rm, em, e["t_days"])
    res["chosen_on_train"] = best
    res["default_0.55_0.30_test"] = {h: evaluate(test, 0.55, 0.30, h) for h in HORIZONS}
    if best:
        res["chosen_test"] = {h: evaluate(test, best[0], best[1], h) for h in HORIZONS}
    res["baseline_test"] = {h: baseline(test, h) for h in HORIZONS}
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
