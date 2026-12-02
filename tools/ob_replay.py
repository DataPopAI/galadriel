"""Replay a recorded session through the Orderbook Desk (Orderbook §16 tests 11 and the Phase 6 exit gate).

    uv run python tools/ob_replay.py /var/lib/galadriel/recordings/2026-12-02 [--runs 2] [--json out.json]

Reports what the gate needs, measured on real data:
  * determinism — two replays produce byte-identical snapshot streams (digest);
  * latency — a snapshot's age if the session were replayed at 10× (backlog model on measured
    processing time per simulated second), which must stay under PUBLISH_MS;
  * the feed assumptions — TBT sequence steps (A1), print derivation (A2/A3), quote-age
    distribution behind classification quality (§5.1), off-tick prints;
  * how often each hard flag held, and the data_state split.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.ind.desk import IndicatorsDesk, PriorContext
from engine.ob.desk import OrderbookDesk
from engine.ob.flow import Quality
from engine.plumbing.recorder import Kind, read_stream
from engine.plumbing.replay import merged
from engine.plumbing.tbt_decode import decode_depth
from shared.config import startup


def _meta(session: Path) -> dict[str, Any]:
    """The LAST session META: a recorder restarted mid-session appends to the same files and writes a
    fresh META, which describes the contracts and hours the rest of the recording actually used."""
    last: dict[str, Any] | None = None
    for rec in read_stream(session / "data.galrec"):
        if rec.kind is Kind.META:
            m = rec.json()
            if "future" in m:
                last = dict(m)
    if last is None:
        raise SystemExit("no session META with the future contract in data.galrec")
    return last


def _hours(meta: dict[str, Any], override: str | None) -> tuple[dt.time, dt.time]:
    spec = override or str(meta["future"].get("trading_session") or "")
    first = spec.split("|")[0].strip(":")
    if len(first) != 9:
        raise SystemExit("trading session unknown: pass --session HHMM-HHMM (read it from the symbol master)")
    a, b = first.split("-")
    return dt.time(int(a[:2]), int(a[2:])), dt.time(int(b[:2]), int(b[2:]))


def run(
    session: Path,
    hours: str | None,
    prior: dict[str, list[float]] | None = None,
    ind_prior: PriorContext | None = None,
    *,
    hook: Callable[[int, dict[str, Any], dict[str, Any]], None] | None = None,
    setup: Callable[[OrderbookDesk, IndicatorsDesk], None] | None = None,
    until_ns: int | None = None,
) -> tuple[dict[str, Any], OrderbookDesk, IndicatorsDesk]:
    """``hook(now_ns, ob_snapshot, last_ind_snapshot)`` runs after every Orderbook publish (the Strategies
    replay drives its trigger layer from it); ``setup`` sees both desks before the first record."""
    cfg = startup()
    meta = _meta(session)
    fut = meta["future"]
    t_open, t_close = _hours(meta, hours)
    desk = OrderbookDesk(
        cfg,
        fut["ticker"],
        float(fut["tick"]),
        int(fut["lot_size"]),
        dt.date.fromisoformat(session.name),
        t_open,
        t_close,
        prior=prior or {},
    )
    ind = IndicatorsDesk(cfg, fut["ticker"], float(fut["tick"]), desk.session_date, t_open, t_close, prior=ind_prior)
    ind.attach(desk)
    if setup is not None:
        setup(desk, ind)
    ind_ns = int(cfg.ind.PUBLISH_SEC) * 1_000_000_000
    rec_ns = int(cfg.ind.RECONCILE_SEC) * 1_000_000_000
    next_ind = next_rec = None
    ind_digest = hashlib.sha256()
    drifts: list[float] = []
    drifts_late: list[float] = []  # IND §4.6 conflation allowance: checks from VWAP_RECONCILE_FROM
    rf = cfg.ind.VWAP_RECONCILE_FROM
    rf_t = rf if isinstance(rf, dt.time) else dt.time.fromisoformat(str(rf))
    reconcile_from_ns = (
        int(dt.datetime.combine(desk.session_date, rf_t, dt.timezone(dt.timedelta(hours=5, minutes=30))).timestamp())
        * 1_000_000_000
    )
    ind_flags: collections.Counter[str] = collections.Counter()
    last_ind: dict[str, Any] = {}
    n_ind = 0
    publish_ns = int(cfg.ob.PUBLISH_MS) * 1_000_000
    digest = hashlib.sha256()
    next_pub = None
    flags: collections.Counter[str] = collections.Counter()
    flags_off: collections.Counter[str] = collections.Counter()  # outside [open, close): reported apart
    states_off: collections.Counter[str] = collections.Counter()
    fp_uncl_curve: list[tuple[int, float | None]] = []
    states: collections.Counter[str] = collections.Counter()
    sec_cost: dict[int, float] = collections.defaultdict(float)
    sec_n: collections.Counter[int] = collections.Counter()
    quote_age_ms: list[float] = []
    decode_errors = 0
    n = 0
    t_start = time.perf_counter()
    for stream, rec in merged(session, ["tbt", "data"]):
        if until_ns is not None and rec.local_ns >= until_ns:
            break
        n += 1
        if next_pub is None:
            next_pub = rec.local_ns - rec.local_ns % publish_ns + publish_ns
        if next_ind is None:
            next_ind = rec.local_ns - rec.local_ns % ind_ns + ind_ns
            next_rec = rec.local_ns - rec.local_ns % rec_ns + rec_ns
        # Cost accounting: a snapshot's cost belongs to the simulated second it is published in, not to
        # the record that happens to trigger it — after the close one record per minute used to carry
        # ~60 catch-up snapshots and read as a 2 s second (2026-12-02: every "costliest second" was
        # 15:40–15:49 with 1–2 records). The hook (calibration/strategy analysis) is not engine work.
        while rec.local_ns >= next_ind:
            t_snap = time.perf_counter()
            last_ind = ind.snapshot(next_ind)
            n_ind += 1
            ind_digest.update(json.dumps(last_ind, sort_keys=True, default=str).encode())
            for f in last_ind["quality"]["flags"]:
                ind_flags[f] += 1
            desk.profile = ind.profile_input(next_ind)
            if next_rec is not None and next_ind >= next_rec:
                d = last_ind["vwap"]["drift"]
                if d is not None:
                    drifts.append(d)
                    if next_ind >= reconcile_from_ns:
                        drifts_late.append(d)
                next_rec += rec_ns
            sec_cost[next_ind // 1_000_000_000] += time.perf_counter() - t_snap
            next_ind += ind_ns
        while rec.local_ns >= next_pub:
            t_snap = time.perf_counter()
            snap = desk.publish_snapshot(next_pub)
            digest.update(json.dumps(snap, sort_keys=True, default=str).encode())
            in_session = desk._open_ns <= next_pub < desk._close_ns
            for f in snap["data_quality_flags"]:
                (flags if in_session else flags_off)[f] += 1
            (states if in_session else states_off)[snap["data_state"]] += 1
            if in_session and next_pub % (1800 * 1_000_000_000) < publish_ns:
                fu = desk.fp.unclassified_pct()
                fp_uncl_curve.append((next_pub // 1_000_000_000, None if fu is None else round(fu, 4)))
            sec_cost[next_pub // 1_000_000_000] += time.perf_counter() - t_snap
            if hook is not None:
                hook(next_pub, snap, last_ind)
            next_pub += publish_ns
        w0 = time.perf_counter()  # the record's own processing, from here
        if stream == "tbt" and rec.kind is Kind.RAW:
            err, updates = decode_depth(rec.payload)
            decode_errors += int(err)
            for u in updates:
                desk.on_depth(u, rec.local_ns)
        elif stream == "data" and rec.kind is Kind.JSON:
            msg = rec.json()
            if isinstance(msg, dict) and msg.get("symbol") == desk.ticker:
                ind.on_feed(msg.get("avg_trade_price"), msg.get("vol_traded_today"), rec.exch_ns or rec.local_ns)
                if desk.book.last_update_ns:
                    quote_age_ms.append((rec.local_ns - desk.book.last_update_ns) / 1e6)
                desk.on_quote(msg, rec.local_ns, rec.exch_ns)
        sec_cost[rec.local_ns // 1_000_000_000] += time.perf_counter() - w0
        sec_n[rec.local_ns // 1_000_000_000] += 1
    wall = time.perf_counter() - t_start
    # 10× replay backlog: each simulated second must be processed within 0.1 s of wall time
    lag = max_lag = 0.0
    worst_at = None
    for s in sorted(sec_cost):
        lag = max(0.0, lag + sec_cost[s] - 0.1)
        if lag > max_lag:
            max_lag, worst_at = lag, s
    costly = sorted(sec_cost.items(), key=lambda kv: -kv[1])[:8]
    q = desk.cvd.session_q
    total = sum(q.values()) + desk.cvd.session_uncl
    ages = sorted(quote_age_ms)
    pubs = max(1, sum(states.values()))
    return (
        {
            "session": session.name,
            "prior_samples": {k: len(v) for k, v in (prior or {}).items()},
            "records": n,
            "wall_sec": round(wall, 2),
            "digest": hashlib.sha256((digest.hexdigest() + ind_digest.hexdigest()).encode()).hexdigest(),
            "snapshots": sum(states.values()),
            "data_state": dict(states),
            "flag_share": {k: round(v / pubs, 4) for k, v in flags.most_common()},  # in-session snapshots only
            "out_of_session": {
                "snapshots": sum(states_off.values()),
                "data_state": dict(states_off),
                "flag_count": dict(flags_off.most_common()),
            },
            "footprint_unclassified_every_30min": fp_uncl_curve,
            "max_lag_at_local_s": worst_at,
            "costliest_seconds": [[k, round(v, 3), sec_n[k]] for k, v in costly],
            "max_snapshot_age_at_10x_ms": round(max_lag * 1000 + 1000 * max(sec_cost.values(), default=0) / 10, 1),
            "A1_tbt_seq_steps": {str(k): v for k, v in sorted(desk.book.seq_jumps.items())},
            "tbt_updates": desk.book.updates,
            "sequence_gaps": desk.book.sequence_gaps,
            "gap_heals": desk.book.heals,
            "heal_ms_p50_p90_max": (
                [sorted(desk.book.heal_ms)[int(f * (len(desk.book.heal_ms) - 1))] for f in (0.5, 0.9, 1.0)]
                if desk.book.heal_ms
                else None
            ),
            "decode_errors": decode_errors,
            "price_unit_errors": desk.book.price_unit_errors,
            "prints_off_tick": desk.deriver.off_tick,
            "volume_regressions": desk.deriver.vol_regressions,
            "bars": len(desk.fp.bars),
            "volume": total,
            "classification": {
                "HIGH": round(q[Quality.HIGH] / total, 4) if total else None,
                "MEDIUM": round(q[Quality.MEDIUM] / total, 4) if total else None,
                "LOW": round(q[Quality.LOW] / total, 4) if total else None,
                "UNCLASSIFIED": round(desk.cvd.session_uncl / total, 4) if total else None,
            },
            "quote_age_ms_p50_p90_p99": [ages[int(f * (len(ages) - 1))] for f in (0.5, 0.9, 0.99)] if ages else None,
            "session_cvd": desk.cvd.session_cvd,
            "confirmed_concepts": len(desk.dev.confirmed()),
            "trap_zones": len(desk.traps.zones),
            "clusters": len(desk.clusters.clusters),
            "unfinished_open": len(desk.fp.open_unfinished()),
            "terminal_lines": len(desk.terminal.lines),
            "tick_regime": desk.tick_regime_diag(),
            "spec_gaps": desk.spec_gaps(),
            "indicators": {
                "digest": ind_digest.hexdigest(),
                "snapshots": n_ind,
                "atp_drift_max": max(drifts) if drifts else None,
                "atp_drift_p50": sorted(drifts)[len(drifts) // 2] if drifts else None,
                "atp_checks": len(drifts),
                "atp_within_warn": sum(1 for x in drifts if x <= float(cfg.ind.VWAP_DRIFT_WARN)) / len(drifts)
                if drifts
                else None,
                "phase7_vwap_gate": {
                    "rule": "every check from VWAP_RECONCILE_FROM <= WARN and session median <= WARN (IND §4.6, §13.5)",
                    "max_from_reconcile_time": max(drifts_late) if drifts_late else None,
                    "session_median": sorted(drifts)[len(drifts) // 2] if drifts else None,
                    "pass": bool(drifts_late)
                    and max(drifts_late) <= float(cfg.ind.VWAP_DRIFT_WARN)
                    and sorted(drifts)[len(drifts) // 2] <= float(cfg.ind.VWAP_DRIFT_WARN),
                },
                "flag_share": dict(ind_flags.most_common()),
                "final": {
                    "vwap": last_ind.get("vwap", {}).get("session", {}).get("value"),
                    "atp": last_ind.get("vwap", {}).get("atp_feed"),
                    "poc": last_ind.get("profile", {}).get("session", {}).get("poc"),
                    "vah": last_ind.get("profile", {}).get("session", {}).get("vah"),
                    "val": last_ind.get("profile", {}).get("session", {}).get("val"),
                    "shape": last_ind.get("profile", {}).get("session", {}).get("shape"),
                    "auction_state": last_ind.get("auction", {}).get("auction_state"),
                    "opening_type": last_ind.get("auction", {}).get("opening_type"),
                    "ib": [
                        last_ind.get("registry_fields", {}).get("ib_high"),
                        last_ind.get("registry_fields", {}).get("ib_low"),
                    ],
                },
                "spec_gaps": ind.spec_gaps(),
            },
        },
        desk,
        ind,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("session", type=Path)
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--session-hours", dest="hours")
    ap.add_argument("--json", type=Path)
    ap.add_argument("--profile", type=Path, help="one cProfile'd run; top functions written to this file")
    ap.add_argument("--until", help="stop at this IST time (HH:MM), e.g. to profile the open only")
    a = ap.parse_args()
    until_ns = None
    if a.until:
        hh, mm = (int(x) for x in a.until.split(":"))
        ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
        day = dt.date.fromisoformat(a.session.name)
        until_ns = int(dt.datetime.combine(day, dt.time(hh, mm), ist).timestamp()) * 1_000_000_000
    if a.profile:
        import cProfile  # noqa: PLC0415
        import io  # noqa: PLC0415
        import pstats  # noqa: PLC0415

        prof = cProfile.Profile()
        prof.enable()
        rep, _, _ = run(a.session, a.hours, until_ns=until_ns)
        prof.disable()
        buf = io.StringIO()
        pstats.Stats(prof, stream=buf).sort_stats("tottime").print_stats(35)
        pstats.Stats(prof, stream=buf).sort_stats("cumulative").print_stats(35)
        a.profile.write_text(
            json.dumps({k: rep[k] for k in ("records", "wall_sec", "max_snapshot_age_at_10x_ms")})
            + "\n"
            + buf.getvalue(),
            encoding="utf-8",
        )
        return 0
    results = [run(a.session, a.hours, until_ns=until_ns)[0] for _ in range(a.runs)]
    out = results[0]
    out["deterministic"] = len({r["digest"] for r in results}) == 1
    text = json.dumps(out, indent=2, default=str)
    print(text)
    if a.json:
        a.json.write_text(text, encoding="utf-8")
    return 0 if out["deterministic"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
