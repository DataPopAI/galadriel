"""Calibrate the measured gamma regime (engine/opt/gamma_regime.py) from history — read-only on market data.

    python -m tools.gamma_calibrate [--vr-from 2018-11-27] [--no-vr] [--no-chain]

1. Historical variance-ratio distribution: every session of 1-minute Nifty futures in galadriel.candles_1m
   (instrument FUT), windows of 60 closed bars stepped by 30, VR(5) → median, terciles, IQR.
2. Convention evidence: every recorded session with a chain stream (state/recordings/<day>/chain.galrec) is replayed
   through the Options desk; every 5 minutes each convention's net-GEX sign is compared with the realised regime of
   the next 30 minutes (VR of that session's 1-minute futures bars beyond the historical terciles). Sessions already
   scored live (``live_days``) are skipped. Results replace ``conventions_history`` in
   state/agents/gamma_calibration.json (live scores kept).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.opt.chain import parse_chain
from engine.opt.desk import OptionsDesk
from engine.opt.gamma_regime import HORIZON_SEC, SAMPLE_EVERY_SEC, GammaCalibration, variance_ratio
from engine.plumbing.clock import IST
from engine.plumbing.paths import state_dir
from engine.plumbing.recorder import Kind
from engine.plumbing.replay import merged
from shared.config import startup
from tools.ob_replay import _meta

SPOT = "NSE:NIFTY50-INDEX"


def _bars(conn: Any, frm: str | None, day: str | None = None) -> dict[str, list[tuple[dt.datetime, float]]]:
    q = "SELECT session_date, ts, close FROM galadriel.candles_1m WHERE instrument = 'FUT'"
    args: list[Any] = []
    if day:
        q += " AND session_date = %s"
        args.append(day)
    elif frm:
        q += " AND session_date >= %s"
        args.append(frm)
    by: dict[str, list[tuple[dt.datetime, float]]] = {}
    for sd, ts, c in conn.execute(q + " ORDER BY session_date, ts", args):
        if c is not None:
            by.setdefault(sd.isoformat(), []).append((ts.astimezone(IST), float(c)))
    return by


def vr_distribution(by: dict[str, list[tuple[dt.datetime, float]]]) -> dict[str, Any]:
    vrs = []
    for rows in by.values():
        cl = [c for _, c in rows]
        for i in range(0, max(0, len(cl) - 60) + 1, 30):
            v, _ = variance_ratio(cl[i : i + 60])
            if v is not None:
                vrs.append(v)
    vrs.sort()
    q = statistics.quantiles(vrs, n=100)
    return {"median": round(statistics.median(vrs), 4), "p25": round(q[24], 4), "p33": round(q[32], 4),
            "p67": round(q[66], 4), "p75": round(q[74], 4), "iqr": round(q[74] - q[24], 4), "n_windows": len(vrs),
            "sessions": len(by), "from": min(by), "to": max(by), "window_bars": 60, "k": 5}  # fmt: skip


def chain_samples(session: Path) -> list[tuple[dt.datetime, dict[str, float]]]:
    cfg = startup()
    meta = _meta(session)
    fut = meta["future"]
    fut_exp = dt.date.fromisoformat(str(fut["expiry"])) if fut.get("expiry") else None
    desk = OptionsDesk(cfg, dt.date.fromisoformat(session.name), int(fut["lot_size"]), fut_exp,
                       oi_unit=str(cfg.opt.OI_UNIT))  # fmt: skip
    out: list[tuple[dt.datetime, dict[str, float]]] = []
    last = None
    for stream, rec in merged(session, ["data", "chain"]):
        if rec.kind is not Kind.JSON:
            continue
        msg = rec.json()
        ts = rec.local_ns / 1e9
        if stream == "data" and isinstance(msg, dict):
            sym, ltp = msg.get("symbol"), msg.get("ltp")
            if sym == SPOT and ltp:
                desk.on_spot(float(ltp), ts)
            elif sym == fut["ticker"] and ltp:
                desk.on_fut(float(ltp), ts)
            elif sym and msg.get("bid_price") is not None:
                desk.on_quote(str(sym), msg.get("bid_price"), msg.get("ask_price"), ts)
        elif stream == "chain" and isinstance(msg, dict) and "resp" in msg and msg.get("role") != "monthly":
            desk.on_chain(
                parse_chain(msg["resp"], rec.local_ns, msg.get("expiry_epoch")),
                ts,
                primary=msg.get("role") != "secondary",
            )
            t = dt.datetime.fromtimestamp(ts, tz=IST)
            if not dt.time(9, 15) <= t.time() <= dt.time(15, 0):
                continue
            if last is not None and ts - last < SAMPLE_EVERY_SEC:
                continue
            g = desk.gex
            if g is None:
                continue
            nets = {c: float(v) for c, v in g.net.items() if v not in (None, 0.0)}
            if nets:
                out.append((t, nets))
                last = ts
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vr-from", default=None)
    ap.add_argument("--no-vr", action="store_true")
    ap.add_argument("--no-chain", action="store_true")
    a = ap.parse_args()
    import psycopg  # noqa: PLC0415

    path = state_dir() / "agents" / "gamma_calibration.json"
    cal = GammaCalibration(path)
    report: dict[str, Any] = {}
    with psycopg.connect(os.environ["ENGINE_DSN"], autocommit=True, connect_timeout=10) as conn:
        if not a.no_vr:
            cal.d["vr"] = vr_distribution(_bars(conn, a.vr_from))
            report["vr"] = cal.d["vr"]
        if not a.no_chain:
            hist: dict[str, dict[str, int]] = {}
            days = []
            live = set(cal.d.get("live_days") or [])
            for sess in sorted((state_dir() / "recordings").glob("20*")):
                if not (sess / "chain.galrec").exists() or sess.name in live:
                    continue
                bars = _bars(conn, None, sess.name).get(sess.name) or []
                if len(bars) < 60:
                    continue
                n0 = sum(v["n"] for v in hist.values())
                for t0, nets in chain_samples(sess):
                    cl = [c for t, c in bars if t0 <= t < t0 + dt.timedelta(seconds=HORIZON_SEC)]
                    vr, _ = variance_ratio(cl)
                    rs = cal.regime_sign(vr)
                    if rs is None:
                        continue
                    for c, v in nets.items():
                        st = hist.setdefault(c, {"n": 0, "hits": 0})
                        st["n"] += 1
                        st["hits"] += int((1.0 if v > 0 else -1.0) == rs)
                days.append({"day": sess.name, "scored": sum(v["n"] for v in hist.values()) - n0})
            cal.d["conventions_history"], cal.d["history_days"] = hist, [d["day"] for d in days]
            report["days"] = days
    cal.dirty = True
    cal.save()
    report["weights"] = cal.weights()
    print(json.dumps(report, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
