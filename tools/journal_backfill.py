# ruff: noqa: E501
"""Put the agents' PAPER trades that predate the journal wiring into the Trading Journal (owner 2026-12-12 09:51:
"Trading journal does not register paper or live trades").

The agents traded PAPER from 2026-12-04, but only ``agents_journal.jsonl`` recorded those fills; ``trade_log``
(what the Journal page reads) was wired with the orchestrator on 2026-12-12. This replays every closed trade of the
file through the same journal path the supervisor now uses (entry → stop → scale-outs → exit, original timestamps,
mode PAPER, fill model PAPER_V1). Idempotent: a trade already in ``trade_log`` is skipped.

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        .venv/bin/python -m tools.journal_backfill [--dry-run]'
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from engine.exe.journal import inr, pts
from engine.plumbing.paths import state_dir

LOT = 65
MONTH = {**{str(i): i for i in range(1, 10)}, "O": 10, "N": 11, "D": 12}


def expiry_of(symbol: str, fallback: dt.date) -> dt.date:
    """NSE weekly option symbol NIFTY<YY><M><DD><strike><CE|PE> (M = 1-9, O, N, D); monthly NIFTY<YY><MON>..."""
    m = re.search(r"NIFTY(\d{2})([1-9OND])(\d{2})\d+(CE|PE)$", symbol)
    if m:
        try:
            return dt.date(2000 + int(m.group(1)), MONTH[m.group(2)], int(m.group(3)))
        except ValueError:
            return fallback
    return fallback


def trades_from(lines: Iterable[str]) -> list[dict[str, Any]]:
    """Closed trades from the agents' journal rows (FILL_BUY, FILL_SELL_PART*, FILL_SELL)."""
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        ev = r.get("event")
        if ev == "FILL_BUY":
            cur = {"buy": r, "parts": []}
        elif ev == "FILL_SELL_PART" and cur is not None:
            cur["parts"].append(r)
        elif ev == "FILL_SELL" and cur is not None:
            cur["sell"] = r
            out.append(cur)
            cur = None
    return out


def rows_for(t: Mapping[str, Any], config_hash: str) -> dict[str, Any] | None:
    b, s, parts = t["buy"], t["sell"], t["parts"]
    if not b.get("structure") and (b.get("side") not in ("CE", "PE") or not b.get("symbol")):
        return None
    if b.get("structure"):  # a straddle is two legs: journalled live by the supervisor, not backfilled here
        return None
    opened = dt.datetime.fromisoformat(str(b.get("opened") or b["ts"]))
    closed = dt.datetime.fromisoformat(str(s.get("closed") or s["ts"]))
    lots = int(s.get("lots") or 0) + sum(int(p.get("lots") or 0) for p in parts)
    if lots <= 0 or float(b.get("entry") or 0) <= 0:
        return None
    exp = (
        dt.date.fromisoformat(str(b["expiry"])[:10]) if b.get("expiry") else expiry_of(str(b["symbol"]), opened.date())
    )
    tid = str(b.get("trade_id") or f"A{opened:%Y%m%d-%H%M%S}-{b.get('strategy') or 'agent'}")[:60]
    mode = "LIVE" if str(b.get("mode") or "PAPER").upper() == "LIVE" else "PAPER"  # the broker that filled it
    mg = b.get("mgmt") or {}
    entry, stop = float(b["entry"]), float(b.get("stop") or 0)
    net = round(sum(float(p.get("pnl") or 0) for p in parts) + float(s.get("pnl") or 0), 2)
    fees = round(sum(float(p.get("costs") or 0) for p in parts) + float(s.get("costs") or 0), 2)
    risk_lot = round((entry - stop) * LOT, 2) if stop and entry > stop else None
    return {
        "trade": {
            "trade_id": tid, "mode": mode, "fill_model": "PAPER_V1" if mode == "PAPER" else "BROKER_FILL",
            "trade_group_id": tid,
            "session_date": opened.date(), "session_type": "EXPIRY" if exp == opened.date() else "NORMAL",
            "strategy_id": str(b.get("strategy") or "agent"), "strategy_version": 1,
            "decision_id": str(b.get("decision_id") or f"agents-journal:{tid}"), "symbol": b["symbol"],
            "option_type": b["side"], "strike": b["strike"], "expiry": exp.isoformat(), "lots": lots,
            "lot_size": LOT, "quantity": lots * LOT, "entry_ts": opened, "entry_price": entry,
            "entry_ref_price": None, "stop_underlying": mg.get("stop_fut0") or b.get("invalidation"),
            "stop_premium": stop or None, "target_t1": mg.get("t1_fut"), "scale_out_r": None,
            "risk_per_lot": risk_lot,
        },
        "reasons": {"entry_reason": str(b.get("thesis") or "AI agents (PAPER)")[:500],
                    "scores_entry": {"confidence": b.get("confidence"), "desks": b.get("desks"),
                                     "source": "agents_journal.jsonl backfill"},
                    "regime_entry": {}},
        "opened": opened, "closed": closed, "parts": parts, "sell": s, "net": net, "fees": fees,
        "r": round(net / (risk_lot * lots), 2) if risk_lot else None, "stop_fut": mg.get("stop_fut0"),
        "config_hash": config_hash,
    }  # fmt: skip


def backfill(dsn: str, journal_path: Path, wal_dir: Path, config_hash: str, dry: bool = False) -> dict[str, Any]:
    import psycopg  # noqa: PLC0415

    from agents.store import Store  # noqa: PLC0415

    trades = trades_from(journal_path.read_text().splitlines()) if journal_path.exists() else []
    with psycopg.connect(dsn, autocommit=True) as conn:
        have = {r[0] for r in conn.execute("SELECT trade_id FROM galadriel.trade_log")}
    done, skipped = [], 0
    store = Store(wal_dir, config_hash, None if dry else dsn)
    for t in trades:
        x = rows_for(t, config_hash)
        if x is None or x["trade"]["trade_id"] in have:
            skipped += 1
            continue
        tr = x["trade"]
        done.append({"trade_id": tr["trade_id"], "date": tr["session_date"].isoformat(), "net_pnl": x["net"]})
        if dry:
            continue
        j = store.journal_for(x["opened"])
        j.entry(tr, x["reasons"], f"Bought {float(tr['strike']):g} {tr['option_type']} ×{tr['lots']} at "
                                  f"{inr(float(tr['entry_price']))} ({tr['strategy_id']}; {tr['mode']}, AI agents).")  # fmt: skip
        if x["stop_fut"] is not None:
            j.stop(tr["trade_id"], tr["mode"], x["opened"], float(x["stop_fut"]),
                   f"Stop set at Nifty {pts(float(x['stop_fut']))}.", first=True)  # fmt: skip
        elif tr["stop_premium"]:
            j.stop(tr["trade_id"], tr["mode"], x["opened"], float(tr["stop_premium"]),
                   f"Premium stop {inr(float(tr['stop_premium']))}.", first=True)  # fmt: skip
        for p in x["parts"]:
            pts_ts = dt.datetime.fromisoformat(str(p.get("closed") or p["ts"]))
            j.scale_out(tr["trade_id"], tr["mode"], pts_ts, int(p["lots"]), float(p["exit"]),
                        f"Sold {p['lots']} lots at {inr(float(p['exit']))} ({str(p.get('reason') or '').lower()}).")  # fmt: skip
        s = x["sell"]
        j.exit(tr["trade_id"], tr["mode"], x["closed"], int(s["lots"]), float(s["exit"]), str(s.get("reason") or "EXIT"),
               {"fees": x["fees"], "gross_pnl": round(x["net"] + x["fees"], 2), "net_pnl": x["net"],
                "r_multiple": x["r"]},
               f"Sold {s['lots']} lots at {inr(float(s['exit']))} ({s.get('reason')}). Trade {inr(x['net'])}.")  # fmt: skip
    flushed = 0 if dry else store.flush()
    failed = {} if dry or store.writer is None else dict(store.writer.failed)
    # per-day check (owner 2026-12-14: every day's paper and live trades must be in the journal): closed single-leg
    # trades in the file vs trade_log rows of that day, after this run's writes
    by_day: dict[str, dict[str, int]] = {}
    with psycopg.connect(dsn, autocommit=True) as conn:
        have_now = {r[0]: str(r[1]) for r in conn.execute("SELECT trade_id, session_date FROM galadriel.trade_log")}
    for t in trades:
        x = rows_for(t, config_hash)
        if x is None:
            continue
        d = x["trade"]["session_date"].isoformat()
        c = by_day.setdefault(d, {"in_file": 0, "in_journal": 0})
        c["in_file"] += 1
        c["in_journal"] += int(x["trade"]["trade_id"] in have_now)
    missing = {d: c for d, c in by_day.items() if c["in_journal"] < c["in_file"]}
    return {"trades_in_file": len(trades), "written": done, "skipped": skipped, "rows_flushed": flushed,
            "failed": failed, "by_day": by_day, "days_with_missing": missing}  # fmt: skip


def main() -> int:
    from shared.config import startup  # noqa: PLC0415

    dsn = os.environ.get("ENGINE_DSN")
    if not dsn:
        print("ENGINE_DSN missing")
        return 1
    cfg = startup()
    with tempfile.TemporaryDirectory() as tmp:
        res = backfill(dsn, state_dir() / "agents" / "agents_journal.jsonl", Path(tmp), cfg.config_hash,
                       dry="--dry-run" in sys.argv)  # fmt: skip
    print(json.dumps(res, indent=1, default=str))
    return 0 if not res["failed"] and ("--dry-run" in sys.argv or not res["days_with_missing"]) else 2


if __name__ == "__main__":
    sys.exit(main())
