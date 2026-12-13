"""Replay a recorded session through the Strategies trigger layer (BUILD_PLAN Phase 9 exit gate).

    uv run python tools/strat_replay.py /var/lib/galadriel/recordings/2026-12-03 [--json out.json]

Drives the Orderbook and Indicators desks from the recording (and the Options desk when the session
has a chain stream), assembles the registry inputs every ``ENTRY_EVAL_SEC``, builds the ready list and
runs every eligible trigger. Reports, per strategy: how often it was eligible and why not, how often its
trigger fired / did not / lacked an input (FIELD_NOT_BUILT vs INPUT_NULL, with the fields), and every
candidate with its time, direction, level and price — the list to hand-check against the chart.
Deterministic: two runs give the same digest.
"""

from __future__ import annotations

import argparse
import bisect
import collections
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.ind.desk import IndicatorsDesk
from engine.ob.desk import OrderbookDesk
from engine.ob.footprint import Bar
from engine.opt.chain import parse_chain
from engine.opt.desk import OptionsDesk
from engine.plumbing.live_view import seed_option_oi
from engine.plumbing.recorder import Kind, read_stream
from engine.plumbing.replay import merged
from engine.strat.guards import candidates, conflicting_triggers
from engine.strat.inputs import InputAssembler
from engine.strat.ready import eligibility
from engine.strat.registry import load_registry
from shared.config import startup
from tools.ob_replay import _hours, _meta
from tools.ob_replay import run as ob_run

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
SPOT = "NSE:NIFTY50-INDEX"


def options_timeline(session: Path, cfg: Any) -> tuple[list[int], list[dict[str, Any]]]:
    """The Options desk's snapshot after every recorded chain poll (local ns), fed exactly as
    tools/opt_replay does; empty for sessions recorded before the chain stream existed."""
    if not (session / "chain.galrec").exists():
        return [], []
    meta = _meta(session)
    fut = meta["future"]
    fut_exp = dt.date.fromisoformat(str(fut["expiry"])) if fut.get("expiry") else None
    desk = OptionsDesk(cfg, dt.date.fromisoformat(session.name), int(fut["lot_size"]), fut_exp)
    ts_list: list[int] = []
    snaps: list[dict[str, Any]] = []
    oc = session / "option_candles.galrec"
    if oc.exists():  # late-start OI back-fill: earlier minutes, seeded before the replay
        for r in read_stream(oc):
            if r.kind is Kind.JSON:
                seed_option_oi(desk, r.json())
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
            snap = desk.snapshot()
            if snap:
                ts_list.append(rec.local_ns)
                snaps.append(snap)
    return ts_list, snaps


def run(session: Path, hours: str | None = None) -> dict[str, Any]:
    cfg = startup()
    reg = load_registry(float(cfg.exe.MIN_TIME_STOP_MIN), float(cfg.exe.MIN_TARGET_PTS))
    meta = _meta(session)
    t_open, t_close = _hours(meta, hours)
    asm = InputAssembler(int(cfg.exe.PCTILE_MIN_SAMPLES), t_open, t_close,
                         events=dict(cfg.opt.EVENT_CALENDAR or {}), adx_period=int(cfg.opt.ADX_PERIOD))  # fmt: skip
    opt_ts, opt_snaps = options_timeline(session, cfg)
    eval_ns = int(cfg.exe.ENTRY_EVAL_SEC) * 1_000_000_000
    state: dict[str, Any] = {"next": None, "tick": 0.05, "ind": {}}
    status: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    missing: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    inelig: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    cands: list[dict[str, Any]] = []
    conflicts: list[str] = []
    digest = hashlib.sha256()
    evals = 0

    def setup(desk: OrderbookDesk, ind: IndicatorsDesk) -> None:
        state["tick"] = desk.tick

        def on_bar(b: Bar) -> None:
            t = desk.tick
            p = state["ind"].get("profile", {}).get("session", {}) if state["ind"] else {}
            asm.on_bar(
                {
                    "open": b.open * t,
                    "high": b.high * t,
                    "low": b.low * t,
                    "close": b.close * t,
                    "delta": b.delta,
                    "volume": b.volume,
                },
                p.get("vah"),
                p.get("val"),
            )

        desk.bar_sinks.append(on_bar)

    def hook(now_ns: int, ob: dict[str, Any], ind: dict[str, Any]) -> None:
        nonlocal evals
        state["ind"] = ind
        asm.observe(ob)
        if state["next"] is None:
            state["next"] = now_ns - now_ns % eval_ns + eval_ns
        if now_ns < state["next"]:
            return
        state["next"] += eval_ns
        now = dt.datetime.fromtimestamp(now_ns / 1e9, tz=IST)
        if not t_open <= now.time() <= t_close:
            return
        evals += 1
        k = bisect.bisect_right(opt_ts, now_ns) - 1
        x = asm.assemble(now, ob, ind, opt_snaps[k] if k >= 0 else None)
        eligible = []
        for e in reg.entry_capable():
            why = eligibility(e, x, cfg)
            if why:
                inelig[e.id][why[0]] += 1
            else:
                eligible.append(e)
        cs, results = candidates(eligible, x, now.isoformat(timespec="seconds"))
        for r in results:
            status[r.strategy_id][r.status] += 1
            for m in r.missing:
                missing[r.strategy_id][m] += 1
        res = conflicting_triggers(cs)
        conflicts.extend(res.log)
        for c in res.candidates:
            row = {"ts": c.trigger_ts, "strategy": c.strategy_id, "dir": c.direction, "relation": c.relation,
                   "price": c.signal_price, "level": c.level_id, "level_price": c.level_price,
                   "target": c.target_price, "agreeing": list(res.agreeing), "why": list(c.reasons)}  # fmt: skip
            cands.append(row)
            digest.update(json.dumps(row, sort_keys=True, default=str).encode())

    ob_run(session, hours, hook=hook, setup=setup)
    return {
        "session": session.name,
        "registry_hash": reg.registry_hash,
        "n_trials": reg.n_trials,
        "evaluations": evals,
        "options_snapshots": len(opt_snaps),
        "candidates": len(cands),
        "conflicts": len(conflicts),
        "digest": digest.hexdigest(),
        "per_strategy": {
            e.id: {
                "ineligible": dict(inelig[e.id].most_common(3)),
                "trigger": dict(status[e.id]),
                "missing": dict(missing[e.id].most_common(5)),
                "fired": sum(1 for c in cands if c["strategy"] == e.id),
            }
            for e in reg.entry_capable()
        },
        "candidate_list": cands,
        "conflict_log": conflicts[:50],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("session", type=Path)
    ap.add_argument("--session-hours")
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    res = [run(a.session, a.session_hours) for _ in range(a.runs)]
    out = res[0]
    out["deterministic"] = len({r["digest"] for r in res}) == 1
    text = json.dumps(out, indent=2, default=str)
    if a.json:
        a.json.write_text(text)
    print(json.dumps({k: v for k, v in out.items() if k != "candidate_list"}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
