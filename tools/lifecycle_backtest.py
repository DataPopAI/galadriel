"""Historical check of MRTIE's trend lifecycle (agents/mrtie_lifecycle.py; owner 2026-12-14 16:57) on archived 1-minute
Nifty futures. Nothing is fitted; train and test are reported separately; every evaluation uses only closed bars up to
that moment (no look-ahead: the tracker is stepped bar by bar exactly as live).

History has no order book, chain or agents. The evidence the live tracker reads from MRTIE is replaced by what history
can provide, and labelled: MRTIE direction / health ← the price-only day-trend engine (agents/trend_lifecycle.py, which
MRTIE also uses), ORDER_FLOW ← session delta by bulk volume classification (÷ volume ÷ 0.10, as MRTIE scales the CVD),
OPTIONS ← not available. So the order-flow confirmations are weaker than live and the options confirmation is absent:
these numbers test the STRUCTURE side of the machine.

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python -m tools.lifecycle_backtest 2019-01-01 2022-12-31 2023-01-01 2026-12-08'

Measured (forward = the next 30 minutes, 6 closed 5-minute bars, in the phase's direction, index points):
1. forward move by phase; 2. breakouts: accepted (→ DEVELOPING) vs failed (FAKEOUT) — the fakeout label is right when
the move after it is ≤ 0 in the attempted direction; 3. delay: minutes from the attempt to ESTABLISHED and the share of
the lifecycle's eventual move already made by then; 4. reversals: DEVELOPING → CONFIRMED / FAILED_REVERSAL / back to
the range (false-reversal rate) and the move after CONFIRMED; 5. confirmed-direction changes and transitions per day;
6. maturity: the forward move of with-trend bars by accepted legs (1, 2, 3, ≥ 4) — the check of MATURE_LEGS;
7. eligibility: the forward move when the gate's lifecycle rule allows the side vs when it refuses.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
from collections import defaultdict, deque
from typing import Any

from agents.daytype import bars5, bvc_buy_share, context_from_days
from agents.direction import multi_day
from agents.mrtie_lifecycle import LifecycleTracker, eligibility
from agents.trend_lifecycle import TrendLifecycle
from engine.plumbing.clock import IST
from tools.router_backtest import sessions

FLAT = dt.time(15, 15)
FWD = 6


def _stat(xs: list[float]) -> dict[str, Any]:
    if not xs:
        return {"n": 0}
    n = len(xs)
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / max(n - 1, 1)) or 1e-9
    return {"n": n, "mean_pts": round(m, 2), "t": round(m / (sd / math.sqrt(n)), 2),
            "share_positive": round(sum(1 for x in xs if x > 0) / n, 3)}  # fmt: skip


def run(dsn: str, d0: str, d1: str) -> dict[str, Any]:
    hist: deque[list[dict[str, Any]]] = deque(maxlen=25)
    by_phase: dict[str, list[float]] = defaultdict(list)
    brk_ok: list[float] = []
    brk_fail: list[float] = []
    delay_min: list[float] = []
    share_at_est: list[float] = []
    rev_out: dict[str, int] = defaultdict(int)
    after_conf: list[float] = []
    by_legs: dict[str, list[float]] = defaultdict(list)
    elig: dict[str, list[float]] = defaultdict(list)
    changes: list[int] = []
    trans: list[int] = []
    nd = 0
    for d, bars in sessions(dsn, d0, d1):
        if not (d0 <= d <= d1 and len(hist) >= 21):
            hist.append(bars)
            continue
        nd += 1
        ctx = context_from_days(list(hist))
        md = multi_day(ctx)
        vals = [v for v in md.values() if v is not None]
        prior = sum(vals) / len(vals) if vals else None
        sg = ctx.get("sigma_1m")
        b1 = [{**b, "bvc_buy": (bvc_buy_share(b["o"], b["c"], sg) or 0.5) * b["v"]} for b in bars]
        full5 = bars5(b1)
        tl = TrendLifecycle()
        lc = LifecycleTracker()
        b5: list[dict[str, Any]] = []
        rows: list[tuple[int, str, int, dict[str, Any]]] = []  # (index, phase, u, report)
        cum_d = cum_v = 0.0
        j = 0
        for k in range(len(full5)):
            end = full5[k]["t"] + dt.timedelta(minutes=5)
            if end.time() > FLAT:
                break
            while j < len(b1) and b1[j]["t"] < end:
                cum_d += 2 * b1[j]["bvc_buy"] - b1[j]["v"]
                cum_v += b1[j]["v"]
                j += 1
            f5 = full5[k]
            b5.append({"t": f5["t"].replace(tzinfo=IST).isoformat(), "o": f5["o"], "h": f5["h"], "l": f5["l"],
                       "c": f5["c"], "v": f5["v"]})  # fmt: skip
            if k < 3:
                continue
            sub1 = [{**b, "d": 0.0, "delta": None} for b in b1[:j]]
            rep = tl.update(ctx, sub1, end, prior, None, full5[: k + 1])
            day = rep.get("day") or {}
            of = None if not cum_v else max(-1.0, min(1.0, cum_d / cum_v / 0.10))
            dirn = day.get("direction")
            ev = {"mrtie_direction": dirn,
                  "mrtie_confirmed": dirn in ("BULLISH", "BEARISH") and of is not None
                  and of * (1 if dirn == "BULLISH" else -1) >= 0.15,
                  "strength": day.get("strength"), "health": day.get("health"),
                  "immediate_relation": (rep.get("immediate") or {}).get("relation_to_day"),
                  "order_flow": of, "options": None, "families": {"ORDER_FLOW": of}}  # fmt: skip
            nowt = end.replace(tzinfo=IST)
            lc.step(nowt, b5, None, ev)
            r = lc.report(nowt, ev, None)
            rows.append((len(b5) - 1, str(r["current_lifecycle_phase"]), int(lc.s["u"] or 0), r))
        closes = [float(b["c"]) for b in b5]
        nchg = 0
        prev_conf = None
        for i, ph, u, r in rows:
            if i + FWD >= len(closes):
                break
            fwd = closes[i + FWD] - closes[i]
            if u:
                by_phase[ph].append(u * fwd)
            cf = r.get("confirmed_direction")
            if prev_conf is not None and cf != prev_conf:
                nchg += 1
            prev_conf = cf
            if ph.endswith(("ESTABLISHED", "CONTINUATION")) and u:
                legs = int(r.get("legs") or 0)
                by_legs[str(min(legs, 4))].append(u * fwd)
            for side, sgn in (("CE", 1), ("PE", -1)):
                code, _strict = eligibility(r, side)
                elig["allowed" if code is None else "refused"].append(sgn * fwd)
        changes.append(nchg)
        # transitions: breakouts, delay, reversals
        hist_t = lc.history
        trans.append(len(hist_t))
        idx_of = {str(b["t"]): n for n, b in enumerate(b5)}
        for n, h in enumerate(hist_t):
            ts = str(h["ts"])
            ph = str(h["phase"])
            # the bar evaluated at ts is the one that ended 5 minutes earlier
            t_bar = (dt.datetime.fromisoformat(ts) - dt.timedelta(minutes=5)).isoformat()
            ib = idx_of.get(t_bar)
            if ib is None or ib + FWD >= len(closes):
                continue
            i = ib
            nxt = str(hist_t[n + 1]["phase"]) if n + 1 < len(hist_t) else None
            if ph.endswith("_TRANSITION"):
                sgn = 1 if ph.startswith("BULLISH") else -1
                f = sgn * (closes[i + FWD] - closes[i])
                (brk_ok if nxt and nxt.endswith("DEVELOPING") else brk_fail if nxt and nxt.startswith("FAILED")
                 else []).append(f)  # fmt: skip
                est = next((m for m in hist_t[n + 1:] if str(m["phase"]).endswith("ESTABLISHED")
                            and str(m["phase"]).startswith(ph.split("_")[0])), None)  # fmt: skip
                if est is not None and nxt and nxt.endswith("DEVELOPING"):
                    te = dt.datetime.fromisoformat(str(est["ts"]))
                    delay_min.append((te - dt.datetime.fromisoformat(ts)).total_seconds() / 60)
                    ie = idx_of.get((te - dt.timedelta(minutes=5)).isoformat())
                    if ie is not None:
                        later = closes[ie:]
                        ext = (max(later) if sgn > 0 else min(later)) - closes[i]
                        made = closes[ie] - closes[i]
                        if ext * sgn > 0:
                            share_at_est.append(max(0.0, min(1.0, made / ext)))
            if ph.endswith("REVERSAL_DEVELOPING"):
                rev_out[nxt or "OPEN_AT_CLOSE"] += 1
            if ph.endswith("REVERSAL_CONFIRMED"):
                sgn = 1 if ph.startswith("BULLISH") else -1
                after_conf.append(sgn * (closes[i + FWD] - closes[i]))
        hist.append(bars)
    n_rev = sum(rev_out.values())
    failed_rev = sum(v for k, v in rev_out.items() if k.endswith("WEAKENING"))
    return {
        "period": [d0, d1], "sessions": nd,
        "forward_30min_in_phase_direction": {k: _stat(v) for k, v in sorted(by_phase.items())},
        "breakouts": {"accepted": _stat(brk_ok), "failed_fakeout": _stat(brk_fail),
                      "fakeout_label_right_share": round(sum(1 for x in brk_fail if x <= 0) / len(brk_fail), 3)
                      if brk_fail else None},
        "delay_attempt_to_established_min": _stat(delay_min),
        "share_of_move_made_at_established": _stat(share_at_est),
        "reversal_developing_outcomes": dict(rev_out),
        "false_reversal_rate": round(failed_rev / n_rev, 3) if n_rev else None,
        "after_reversal_confirmed": _stat(after_conf),
        "with_trend_by_legs": {k: _stat(v) for k, v in sorted(by_legs.items())},
        "eligibility": {k: _stat(v) for k, v in elig.items()},
        "confirmed_direction_changes_per_day": round(sum(changes) / max(len(changes), 1), 2),
        "transitions_per_day": round(sum(trans) / max(len(trans), 1), 2),
    }  # fmt: skip


def main() -> int:
    dsn = os.environ["ENGINE_DSN"]
    a = sys.argv[1:]
    print(json.dumps({"train": run(dsn, a[0], a[1]), "test": run(dsn, a[2], a[3])}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
