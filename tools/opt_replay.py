"""Replay a recorded session through the Options Desk (Options §15 replay harness).

    tools/opt_replay.py /var/lib/galadriel/recordings/2026-12-03 [--runs 2]

Feeds the recorded ``chain`` stream (one options-chain-v3 response per poll) and the data socket's spot
and futures ticks, in local-time order, into an ``OptionsDesk``; hashes every snapshot so two runs prove
determinism; reports filter, level, IV and basis statistics. Sessions recorded before 2026-12-03 have no
chain stream and report so.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.opt.chain import IST, parse_chain
from engine.opt.desk import OptionsDesk
from engine.opt.oi_analysis import compact
from engine.plumbing.recorder import Kind
from engine.plumbing.replay import merged
from shared.config import startup
from tools.ob_replay import _meta

SPOT = "NSE:NIFTY50-INDEX"


def run(session: Path, oi_unit: str | None = None) -> dict[str, Any]:
    cfg = startup()
    meta = _meta(session)
    fut = meta["future"]
    fut_exp = dt.date.fromisoformat(str(fut["expiry"])) if fut.get("expiry") else None
    desk = OptionsDesk(cfg, dt.date.fromisoformat(session.name), int(fut["lot_size"]), fut_exp, oi_unit=oi_unit)
    digest = hashlib.sha256()
    n_chain = 0
    flags: collections.Counter[str] = collections.Counter()
    pub_counts: list[int] = []
    ivs: list[float] = []
    oi_samples: dict[str, Any] = {}  # additive: the OI analysis digest at each half hour (engine/opt/oi_analysis.py)
    oi_events: collections.Counter[str] = collections.Counter()
    oi_status: collections.Counter[str] = collections.Counter()
    if not (session / "chain.galrec").exists():
        return {"session": session.name, "chain_stream": False, "note": "recorded before chain polling began"}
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
            chain = parse_chain(msg["resp"], rec.local_ns, msg.get("expiry_epoch"))
            desk.on_chain(chain, ts, primary=msg.get("role") != "secondary")
            snap = desk.snapshot()
            digest.update(json.dumps(snap, sort_keys=True, default=str).encode())
            n_chain += 1
            for f in snap.get("quality_flags", []):
                flags[f] += 1
            pub_counts.append(len(snap.get("levels", {}).get("published", [])))
            if snap.get("iv_atm") is not None:
                ivs.append(float(snap["iv_atm"]))
            oa = snap.get("oi_analysis") or {}
            oi_status[str(oa.get("status"))] += 1
            hh = dt.datetime.fromtimestamp(ts, IST).strftime("%H:%M")
            slot = hh[:3] + ("00" if hh[3] < "3" else "30")
            if oa.get("status") == "OK" and slot not in oi_samples and chain.expiry == desk.identity_expiry:
                d = compact(oa)
                oi_samples[slot] = {"overall": (d.get("assessment") or {}).get("overall"),
                                    "events": [f"{e.get('event')}:{e.get('stage')}" for e in d.get("events") or []],
                                    "divergences": [x.get("id") for x in d.get("divergences") or []],
                                    "pcr_oi": (d.get("chain") or {}).get("pcr_oi"),
                                    "fut_change": d.get("futures_change_window")}  # fmt: skip
                for e in d.get("events") or []:
                    oi_events[str(e.get("event"))] += 1
    last = desk.snapshot()
    return {
        "session": session.name,
        "chain_stream": True,
        "chains": n_chain,
        "digest": digest.hexdigest(),
        "fp_identity": last.get("fp_identity"),
        "iv_atm_min_med_max": [min(ivs), sorted(ivs)[len(ivs) // 2], max(ivs)] if ivs else None,
        "published_levels_mean": sum(pub_counts) / len(pub_counts) if pub_counts else None,
        "flag_counts": dict(flags.most_common()),
        "last_filter": last.get("filter"),
        "last_levels": last.get("levels"),
        "oi_analysis_status": dict(oi_status),
        "oi_analysis_samples": oi_samples,
        "oi_analysis_event_counts": dict(oi_events),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("session", type=Path)
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--oi-unit", choices=["CONTRACTS", "UNITS"])
    a = ap.parse_args()
    res = [run(a.session, a.oi_unit) for _ in range(a.runs)]
    out = res[0]
    out["deterministic"] = len({r.get("digest") for r in res}) == 1
    print(json.dumps(out, indent=2, default=str))
    return 0 if out["deterministic"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
