"""Weekend review: replay the week, grade it, learn (owner 2026-12-06 12:03). Run by galadriel-review.timer
every Saturday 07:13 IST (owner 2026-12-14: Saturday only), as user galadriel from the repo:

    .venv/bin/python tools/weekend_review.py [--days 7] [--parallel 2] [--force]

1. Every session recorded in the last ``--days`` days is replayed through the CURRENT code
   (``engine.plumbing.live_view --check``), two at a time. A day already replayed on this exact commit is
   skipped (a manual re-run only redoes what code changes touched). Replays write to
   ``learning/replays/`` (``GALADRIEL_SIGNALS_DIR``) — never over the chart's record of the trades taken.
2. ``engine.mem.review`` grades every replayed trade and every trade the agents actually took (mistake tags),
   and simulates every refused setup on the recorded futures bars (would it have won?).
3. Results accumulate in ``learning/history.jsonl`` (a re-replayed day replaces its rows), the gate statistics
   and lessons are recomputed over ALL history, and the learned layers D / E are refitted
   (engine/strat/learned.py; they decide trades only after the PAPER month).
4. ``reviews/<date>.json`` and ``reviews/<date>.md`` hold this weekend's report; ``learning/lessons.json`` is
   what the agents read with their memory facts.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.mem.approvals import file_proposals
from engine.mem.review import counterfactual, dedupe_rejects, gate_stats, grade_trade, lessons
from engine.plumbing.paths import state_dir
from engine.strat.learned import refit, review_signals_dir

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _commit() -> str:
    try:
        return subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _sessions(days: int, today: dt.date) -> list[str]:
    rec = state_dir() / "recordings"
    lo = today - dt.timedelta(days=days)
    out = []
    for d in sorted(rec.glob("20??-??-??")) if rec.is_dir() else []:
        try:
            day = dt.date.fromisoformat(d.name)
        except ValueError:
            continue
        if lo <= day < today and (d / "manifest.json").is_file():
            out.append(d.name)
    return out


def _replay(days: list[str], parallel: int, commit: str, force: bool) -> dict[str, str]:
    base = state_dir() / "learning" / "replays"
    base.mkdir(parents=True, exist_ok=True)
    sig = review_signals_dir()
    sig.mkdir(parents=True, exist_ok=True)
    status: dict[str, str] = {}
    todo = []
    for d in days:
        mark = base / f"{d}.done"
        if not force and mark.is_file() and mark.read_text().strip() == commit:
            status[d] = "UP_TO_DATE"
        else:
            todo.append(d)
    env = {**os.environ, "GALADRIEL_SIGNALS_DIR": str(sig)}
    for i in range(0, len(todo), max(1, parallel)):
        batch = todo[i : i + max(1, parallel)]
        procs = []
        for d in batch:
            log = (base / f"{d}.log").open("w")
            cmd = [sys.executable, "-m", "engine.plumbing.live_view", "--check", d, str(base / f"{d}.json")]
            procs.append((d, subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT), log))
        for d, p, log in procs:
            rc = p.wait()
            log.close()
            (base / f"{d}.ck").unlink(missing_ok=True)  # the --check restart probe: ~150 MB, not needed here
            if rc == 0:
                (base / f"{d}.done").write_text(commit)
                status[d] = "REPLAYED"
            else:
                status[d] = f"FAILED rc={rc} (see learning/replays/{d}.log)"
    return status


def _load(p: Path) -> Any:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _day_rows(day: str, commit: str) -> list[dict[str, Any]]:
    from engine.plumbing.opportunities import taken_trades  # noqa: PLC0415

    base = state_dir() / "learning" / "replays"
    payload = _load(base / f"{day}.json") or {}
    bars = [b for b in payload.get("bars") or [] if not b.get("forming")]
    rows: list[dict[str, Any]] = []
    for t in _load(review_signals_dir() / f"{day}.json") or []:
        if t.get("status") not in (None, "OPEN"):
            rows.append({"kind": "TRADE", "source": "REPLAY", "commit": commit, **grade_trade(t)})
    for t in taken_trades(day):
        if t.get("status") not in (None, "OPEN"):
            g = grade_trade({**t, "pnl_net": t.get("pnl"), "entry_premium": t.get("entry"),
                             "stop_premium": t.get("stop")})  # fmt: skip
            rows.append({"kind": "TRADE", "source": "TAKEN", "commit": commit, **g})
    for r in dedupe_rejects(_load(review_signals_dir() / f"{day}.rejects.json") or []):
        cf = counterfactual(r, bars)
        if cf is not None:
            rows.append({"kind": "REFUSED", "day": day, "commit": commit, "ts": r.get("ts"), "why": r.get("why"),
                         "strategy": r.get("strategy"), "side": r.get("side"), "fut": r.get("fut"),
                         "invalidation": r.get("invalidation"), "cf": cf})  # fmt: skip
    return rows


def _md(rep: dict[str, Any]) -> str:
    lines = [f"# Weekend review {rep['date']} (code {rep['commit']})", "", "## Sessions"]
    lines += [f"- {d}: {s}" for d, s in rep["sessions"].items()] or ["- none recorded in the window"]
    lines += ["", "## Trades this week (replay on the current code; TAKEN = the agents' PAPER book)"]
    for t in rep["trades"]:
        lines.append(f"- {t['ts'][:16]} {t['source']} {t['strategy']} BUY {t['strike']} {t['side']} ×{t['lots']}: "
                     f"{t['status']}, net ₹{t['net']:,.0f} ({t['r']:+.2f}R) {' '.join(t['tags'])}")  # fmt: skip
    w = rep["week"]
    lines += ["", f"Week: {w['trades']} trades, {w['wins']} won, net ₹{w['net']:,.0f}", "",
              "## Refused setups this week (simulated on the recorded bars)"]  # fmt: skip
    for k, v in sorted(rep["refused_week"].items()):
        lines.append(f"- {k}: {v}")
    lines += ["", "## Gates over all reviews (≥ 30 refusals before any verdict)"]
    for g in rep["gates"]:
        if g["verdict"] != "COLLECTING":
            lines.append(f"- {g['gate']} / {g['strategy']}: {g['verdict']} — n {g['n']}, blocked wins "
                         f"{g['blocked_wins']}, saved losses {g['saved_losses']}, CI {g['ci95']}")  # fmt: skip
    if rep.get("new_proposals"):
        lines += ["", "## New rule proposals (approve or reject on the dashboard: Risk & Settings → Rule proposals)"]
        lines += [f"- #{p['id']}: {p['change']} — evidence {p['evidence']}" for p in rep["new_proposals"]]
    lines += ["", "## Lessons (the agents read these)"] + [f"{i}. {x}" for i, x in enumerate(rep["lessons"], 1)]
    lines += ["", f"Learned layers refitted on {rep['learned_trades']} closed trades (decide only after 2027-01-04)."]
    return "\n".join(lines) + "\n"


def _notify(props: list[dict[str, Any]], now: dt.datetime) -> None:
    """Each new rule proposal → one Telegram message through the durable outbox (best effort)."""
    dsn = os.environ.get("ENGINE_DSN") or os.environ.get("GATEWAY_DSN")
    if not props or not dsn:
        return
    try:
        import psycopg  # noqa: PLC0415

        from gateway.telegram.outbox import Outbox  # noqa: PLC0415
        from gateway.telegram.render import approval  # noqa: PLC0415

        with psycopg.connect(dsn, autocommit=True) as conn:
            for p in props:
                Outbox(conn, 0.0).enqueue("APPROVAL", approval(p), None, now)
    except Exception as exc:
        print(f"telegram notify failed: {exc}", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    today = dt.datetime.now(IST).date()
    commit = _commit()
    days = _sessions(a.days, today)
    status = _replay(days, a.parallel, commit, a.force)
    learn = state_dir() / "learning"
    hist_p = learn / "history.jsonl"
    old = [json.loads(x) for x in hist_p.read_text().splitlines() if x.strip()] if hist_p.is_file() else []
    redone = {d for d, s in status.items() if s == "REPLAYED"}
    new = [r for d in sorted(redone) for r in _day_rows(d, commit)]
    keep = [r for r in old if r.get("day") not in redone]  # a re-replayed day is replaced whole
    hist = keep + new
    tmp = hist_p.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, default=str) + "\n" for r in hist))
    os.replace(tmp, hist_p)
    week = [r for r in hist if r.get("day") in set(days)]
    trades = [r for r in week if r["kind"] == "TRADE"]
    grades_all = [r for r in hist if r["kind"] == "TRADE"]
    gates = gate_stats(r for r in hist if r["kind"] == "REFUSED")
    les = lessons(grades_all, gates)
    refused_week: dict[str, dict[str, int]] = {}
    for r in week:
        if r["kind"] == "REFUSED":
            c = refused_week.setdefault(f"{r['why']} / {r['strategy']}", {"WIN": 0, "LOSS": 0, "TIMEOUT": 0})
            c[r["cf"]] += 1
    doc = refit(today)
    now = dt.datetime.now(IST)
    new_props = file_proposals(gates, now)
    _notify(new_props, now)
    rep = {"date": today.isoformat(), "commit": commit, "sessions": status, "trades": trades,
           "week": {"trades": len(trades), "wins": sum(1 for t in trades if t["win"]),
                    "net": round(sum(float(t["net"]) for t in trades), 2)},
           "refused_week": refused_week, "gates": gates, "lessons": les, "learned_trades": doc["trades"],
           "new_proposals": new_props}  # fmt: skip
    out = state_dir() / "reviews"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{today.isoformat()}.json").write_text(json.dumps(rep, default=str, indent=1))
    (out / f"{today.isoformat()}.md").write_text(_md(rep))
    (learn / "lessons.json").write_text(json.dumps({"date": today.isoformat(), "commit": commit, "lessons": les}))
    for p in (out / f"{today.isoformat()}.json", out / f"{today.isoformat()}.md", learn / "lessons.json"):
        os.chmod(p, 0o644)
    print(_md(rep))
    return 0 if all(not s.startswith("FAILED") for s in status.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
