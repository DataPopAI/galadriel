"""Replay a recorded session through the WHOLE coordinated system (owner 2026-12-12 02:49: "tests run using the
latest architecture for the last 4 trading sessions").

    sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && \
        GALADRIEL_STATE_DIR=/tmp/ar-<day> .venv/bin/python -m tools.agents_replay <YYYY-MM-DD> <out_dir>'

The recording is fed to the live view in data-time order; at each strategy candidate and every
``PERIODIC_SEC`` (``POSITION_SEC`` while a position is open) of DATA time the view is built and the agents
runtime runs exactly as live: the orchestrator (memory, the three specialists on one snapshot, the Strategies
agent — REAL model calls —, the central decision engine), risk approval, the PAPER broker, the position
supervisor. Trading is armed (as if START was pressed at the open); the book starts at risk.PAPER_CAPITAL.
Nothing is written to the database (no journal store) and the live services' state is untouched (run it with a
temporary GALADRIEL_STATE_DIR).

Writes to ``out_dir``: ``<day>.json`` — the day's summary (the agents' trades, decisions by outcome, the
NO_TRADE reasons, the code-only SIM tracker on the same day, model calls and cost) — and ``<day>.signals.json``
— the agents' trades as REPLAY trade tags for the chart.
"""

from __future__ import annotations

import collections
import contextlib
import datetime as dt
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from agents.llm import CostMeter, LlmGate, client_from_env
from agents.risk import PaperBook
from agents.runner import AgentRuntime, agents_dir
from agents.settings import Settings
from engine.plumbing.clock import IST
from engine.plumbing.live_view import LiveView, _hours, _meta, _static
from engine.plumbing.opportunities import taken_trades
from engine.plumbing.paths import recordings_dir
from engine.plumbing.recorder import Tail
from shared.config import startup

log = logging.getLogger("galadriel.agents_replay")

PERIODIC_SEC = 60.0  # flat: the agents look at the market this often (their own timers decide model calls)
POSITION_SEC = 5.0  # in a position: the supervisor's view this often (live: every second)


def _commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              check=False, cwd=Path(__file__).resolve().parents[1]).stdout.strip()  # fmt: skip
    except OSError:
        return ""


def _scan_meta(path: Path) -> dict[str, Any] | None:
    """The session's newest META record, read in chunks: loading a whole Prime day's data stream at once took
    ~3.9 GB and two replays in parallel were killed by the kernel (OOM, 2026-12-12 09:31)."""
    tail, last = Tail(path), None
    while recs := tail.poll(max_frames=2000):
        m = _meta(recs)
        if m is not None:
            last = m
    return last


def trade_management_metrics(closed: list[dict[str, Any]]) -> dict[str, Any]:
    """The brief's §14 measures for the Dynamic Trade Management Engine vs the previous exit rules, on the SAME
    entries (the previous rules ran as the shadow arm). Small samples: descriptive, not proof."""
    if not closed:
        return {"trades": 0}
    pnl = [float(t.get("pnl") or 0) for t in closed]
    leg = [float((t.get("legacy_arm") or {}).get("pnl_net") or 0) for t in closed if t.get("legacy_arm")]
    wins, losses = [x for x in pnl if x > 0], [x for x in pnl if x <= 0]
    holds, mfe, mae, cap = [], [], [], []
    for t in closed:
        with contextlib.suppress(KeyError, ValueError):
            holds.append((dt.datetime.fromisoformat(str(t["exit_ts"])) - dt.datetime.fromisoformat(str(t["ts"])))
                         .total_seconds() / 60)  # fmt: skip
        last = (t.get("exit_audits") or [{}])[-1]
        fe, ae = last.get("mfe_pts"), last.get("mae_pts")
        if fe is not None:
            mfe.append(float(fe))
        if ae is not None:
            mae.append(float(ae))
        if fe and float(fe) > 0 and last.get("fut") is not None and t.get("fut") is not None:
            up = 1.0 if t.get("side") == "CE" else -1.0
            cap.append((float(last["fut"]) - float(t["fut"])) * up / float(fe))

    def avg(x: list[float]) -> float | None:
        return round(sum(x) / len(x), 2) if x else None

    return {
        "trades": len(closed), "win_rate": round(len(wins) / len(closed), 2),
        "pnl_net": round(sum(pnl), 2), "avg_pnl": avg(pnl),
        "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
        "avg_hold_min": avg(holds), "avg_mfe_pts": avg(mfe), "avg_mae_pts": avg(mae),
        "avg_share_of_favourable_move_captured": avg(cap),
        "partial_exits": sum(1 for t in closed for a in t.get("exit_audits") or []
                             if a.get("action") == "PARTIAL_EXIT"),
        "exit_rules": dict(collections.Counter(str((t.get("exit_audits") or [{}])[-1].get("triggered_exit_rule"))
                                               for t in closed)),
        "previous_rules_pnl_net": round(sum(leg), 2) if leg else None,
        "difference_vs_previous_rules": round(sum(pnl) - sum(leg), 2) if leg else None,
        "note": "costs included (the PAPER cost schedule); the previous rules' exits are marked at the bid without "
                "depth; a handful of trades proves nothing",
    }  # fmt: skip


def veto_scorecard(items: list[dict[str, Any]], trace: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Each closed code-simulated trade, matched to the agents' entry cycles that had its strategy live within ±5 min
    of its signal: DECIDED_ENTRY (the agents decided LONG / SHORT on it — risk approval may still
    have refused), VETOED (a cycle saw it and decided NO_TRADE — the reason kept) or
    NOT_EVALUATED (no entry cycle saw it). Vetoed winners are missed opportunities; vetoed losers are avoided false
    signals. Descriptive only: two days are not evidence."""
    cyc: list[tuple[dt.datetime, list[str], str, str]] = []
    try:
        ev = [json.loads(x) for x in trace.read_text().splitlines()]
    except (OSError, ValueError):
        ev = []
    dec = {e.get("trace_id"): e for e in ev if e.get("kind") == "DECISION"}
    for e in ev:
        if e.get("kind") == "CYCLE":
            d = dec.get(e.get("trace_id")) or {}
            cyc.append((dt.datetime.fromisoformat(e["ts"]), list(e.get("live_plans") or []),
                        str(d.get("decision")), "; ".join(d.get("why") or [])))  # fmt: skip
    out: list[dict[str, Any]] = []
    card = {"vetoed_winners": 0, "vetoed_losers": 0, "decided_entry": 0, "not_evaluated": 0,
            "vetoed_winners_pnl": 0.0, "vetoed_losers_pnl": 0.0}  # fmt: skip
    for o in items:
        if o.get("kind") != "SIGNAL" or o.get("status") in (None, "OPEN"):
            continue
        try:
            t = dt.datetime.fromisoformat(str(o.get("signal_ts") or o.get("ts")))
        except ValueError:
            continue
        seen = [c for c in cyc if o.get("strategy") in c[1] and abs((c[0] - t).total_seconds()) <= 300]
        pnl = float(o.get("pnl_net") or 0)
        if any(c[2] in ("LONG", "SHORT", "STRADDLE") for c in seen):
            verdict, why = "DECIDED_ENTRY", ""
            card["decided_entry"] += 1
        elif seen:
            verdict, why = "VETOED", seen[0][3]
            key = "vetoed_winners" if pnl > 0 else "vetoed_losers"
            card[key] += 1
            card[key + "_pnl"] = round(card[key + "_pnl"] + pnl, 2)
        else:
            verdict, why = "NOT_EVALUATED", "no entry cycle saw it"
            card["not_evaluated"] += 1
        out.append({**o, "source": "LIVE_SIM", "agents_verdict": verdict, "agents_reason": why[:200]})
    return out, card


def _quality_summary(o: Any) -> dict[str, Any]:
    """The trade-quality evaluator on the replayed day: the model it used (walk-forward), each candidate's pipeline
    verdict and simulated outcome, VOC of the actual vetoes and of the Strategies agent's (advisory) refusals."""
    from agents.quality import voc  # noqa: PLC0415

    rows = o.ledger.rows
    res = o.ledger.outcomes()
    return {
        "model_outcomes": len(o.quality.rows), "model_sessions": len({r["day"] for r in o.quality.rows}),
        "agent_calibration_weight": o.calib.get("weight"),
        "candidates": [{k: r.get(k) for k in ("ts", "strategy", "side", "regime", "pipeline_verdict", "vetoed_by",
                                               "traded", "reason", "agent_verdict", "agent_p_win", "quality",
                                               "entry_premium", "exit_premium", "status", "pnl", "mfe", "mae",
                                               "mfe_pts", "mae_pts", "veto_effect", "evidence")} for r in rows],
        "voc_actual": voc(res),
        "voc_agent_refusals": voc([{**r, "vetoed_by": "STRATEGIES_AGENT (advisory)"} for r in res if r["refused"]]),
        "open_at_end": sum(1 for r in rows if r.get("status") == "OPEN"),
    }  # fmt: skip


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stderr)
    day = dt.date.fromisoformat(sys.argv[1])
    out_dir = Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = startup()
    session = recordings_dir() / day.isoformat()
    meta = _scan_meta(session / "data.galrec")
    if meta is None:
        print(f"no recording for {day}")
        return 1
    t_open, t_close = _hours(meta)
    from engine.plumbing.ob_archive import session_type_for  # noqa: PLC0415

    exp = (meta.get("options") or {}).get("expiry")
    stype = session_type_for(day, [dt.date.fromisoformat(str(exp))] if exp else [])
    lv = LiveView(cfg, session, meta, _static(cfg, day, t_open, t_close, stype))
    s = Settings.from_env()
    d = agents_dir()
    # each replayed day gets the owner's live daily AI budget (AGENTS_DAILY_BUDGET_USD), no more
    meter = CostMeter(d / "ai_spend.json", s.daily_budget_usd, s.daily_budget_usd * 2)
    gate = LlmGate(client_from_env(s.base_url, s.timeout_sec, s.retries_on_timeout), meter, d / "llm_calls.jsonl")
    book = PaperBook(d / "paper_book.json", d / "agents_journal.jsonl", float(cfg.risk.PAPER_CAPITAL))
    rt = AgentRuntime(cfg, s, gate, book)
    rt.orch.tracer.directory = out_dir / f"{day}.trace"  # the decision trace of the replayed day (agents/trace.py)
    # trade-quality evaluator, walk-forward: the counterfactual ledger of the replayed day in the output folder (never
    # the live ledger, no database), and the EV model fitted only on the recorded sessions BEFORE the day — the live
    # history's signals files (code simulation), read-only
    from agents.counterfactual import CounterfactualLedger  # noqa: PLC0415

    hist = Path(os.environ.get("GALADRIEL_HISTORY_SIGNALS_DIR", "/var/lib/galadriel/signals"))

    def history(d_: str) -> list[dict[str, Any]]:
        if d_ >= day.isoformat():
            return []
        try:
            return [o for o in json.loads((hist / f"{d_}.json").read_text()) if isinstance(o, dict)]
        except (OSError, ValueError):
            return []

    (out_dir / f"{day}.ledger.json").unlink(missing_ok=True)
    rt.orch.ledger = CounterfactualLedger(cfg, out_dir / f"{day}.ledger.json", rt.orch.lot)
    rt.orch.signals_reader = history
    rt.orch.quality_day = None
    rt.armed = True
    state: dict[str, Any] = {"next": None, "cands": (0, None), "steps": 0, "decisions": collections.Counter(),
                             "reasons": collections.Counter(), "seen": set(),
                             "status": collections.Counter(), "held": collections.Counter(),
                             "sel": [], "sel_fp": None, "sel_steps": collections.Counter(),
                             "ms": [], "ms_key": None, "ms_states": collections.Counter(), "views": set()}  # fmt: skip
    feed = lv._feed
    t_wall = time.monotonic()

    def step(ns: int) -> None:
        now = dt.datetime.fromtimestamp(ns / 1e9, IST)
        if not (t_open <= now.time() <= t_close):
            return
        # the recording "now" is this record, not the file's end (else every desk reads CATCHING_UP)
        rt.view = lv.payload(now, 0.0, lv.health(now, rec_ns=ns))
        for cp in ("10:30", "13:30"):  # the view the agents read, kept for the contract check (tools/view_contract)
            if now.strftime("%H:%M") >= cp and cp not in state["views"]:
                state["views"].add(cp)
                vdir = out_dir / f"{day}.views"  # a subfolder: the gateway lists only <day>.json summaries
                vdir.mkdir(exist_ok=True)
                (vdir / f"{cp.replace(':', '')}.json").write_text(json.dumps(rt.view, default=str))
        rt.think(now)
        state["status"][rt.orch.status] += 1
        ms = rt.orch.market_state or {}
        if ms.get("day"):
            md = ms["day"]
            key = (md.get("direction"), md.get("strength"), md.get("health"), (ms.get("immediate") or {}).get(
                "relation_to_day"))  # fmt: skip
            state["ms_states"][" ".join(str(x) for x in key[:3])] += 1
            if key != state["ms_key"]:  # every MRTIE state change, with the reasons, for the shadow review
                state["ms_key"] = key
                state["ms"].append({"ts": now.strftime("%H:%M:%S"), "price": rt.view.get("price") if isinstance(
                    rt.view, dict) else None, "state": key, "score": md.get("score"),
                    "price_only": (rt.orch.lifecycle.get("day") or {}).get("direction"),
                    "conflicts": md.get("conflicts"), "explanation": ms.get("explanation")})  # fmt: skip
        sel = rt.orch.selection or {}
        if sel.get("result"):
            pick = sel.get("selected") or {}
            state["sel_steps"][f"{pick.get('strategy')} {pick.get('direction')}" if pick else "NO_TRADE"] += 1
            if sel.get("fingerprint") != state["sel_fp"]:
                state["sel_fp"] = sel.get("fingerprint")
                state["sel"].append({"ts": now.strftime("%H:%M:%S"), "result": sel["result"],
                                     "selected": pick.get("strategy"), "direction": pick.get("direction"),
                                     "score": pick.get("score"), "why": sel.get("no_trade_reason"),
                                     "regime": sel.get("regime"), "dir": sel.get("direction_score"),
                                     "candidates": [(c["strategy"], c["side"], c["score"]) for c in
                                                    sel.get("candidates") or []][:6]})  # fmt: skip
        g = rt.orch.gate
        if g and g.get("live_plans") and not g.get("entry_due"):
            why = g.get("block") or ("STALE_SNAPSHOT" if g.get("stale_snapshot") else
                  f"DESK_DATA_FAILED:{','.join(g['failed_desks'])}" if g.get("failed_desks") else
                  "NO_NEW_PLAN_AND_REVIEW_NOT_DUE")  # fmt: skip
            state["held"][why] += 1
        rt.tick(now)
        dec = rt.orch.decision
        if dec is not None and dec.get("decision_id") not in state["seen"]:
            state["seen"].add(dec.get("decision_id"))
            state["decisions"][dec["decision"]] += 1
            if dec["decision"] == "NO_TRADE":
                why = next((str(x)[:70] for x in dec.get("reasoning") or [] if str(x).startswith("stage")), "?")
                state["reasons"][why] += 1
        state["steps"] += 1

    def hooked(stream: str, rec: Any, ns: int) -> None:
        feed(stream, rec, ns)
        cs = (lv.strat or {}).get("candidates") or []
        n = (len(cs), cs[-1].get("ts") if cs else None)  # the list is capped: the newest candidate marks a new one
        gap = POSITION_SEC if rt.book.position is not None else PERIODIC_SEC
        if state["next"] is None:
            state["next"] = ns
        if ns >= state["next"] or n != state["cands"]:
            state["cands"] = n
            state["next"] = ns + int(gap * 1e9)
            try:
                step(ns)
            except Exception:  # one bad step is logged, the replay goes on
                log.exception("agents step failed at %s", ns)

    lv._feed = hooked  # type: ignore[method-assign]
    lv.drain()
    end = dt.datetime.combine(day, t_close, IST) + dt.timedelta(minutes=1)
    rt.view = lv.payload(end, 0.0, lv.health(end, rec_ns=int(end.timestamp() * 1e9)))
    rt.tick(end)  # the hard flat closes anything left
    trades = taken_trades(day.isoformat())
    for t in trades:
        t.update(kind="SIGNAL", source="REPLAY", architecture="orchestrator",
                 dir="BUY" if t.get("side") == "CE" else "SELL" if t.get("side") == "PE" else "STRADDLE",
                 pnl_net=t.get("pnl"), lot=65)  # fmt: skip
    calls = [json.loads(x) for x in (d / "llm_calls.jsonl").read_text().splitlines()] if (
        d / "llm_calls.jsonl").exists() else []  # fmt: skip
    closed = [t for t in trades if t.get("status") not in (None, "OPEN")]
    sim = lv.opps.summary()
    dtme = trade_management_metrics(closed)
    sim_items, scorecard = veto_scorecard(list(lv.opps.items), out_dir / f"{day}.trace" / f"{day}.jsonl")
    summary = {
        "day": day.isoformat(), "session_type": stype, "commit": _commit(),
        "ran_at": dt.datetime.now(IST).isoformat(timespec="seconds"),
        "wall_min": round((time.monotonic() - t_wall) / 60, 1), "steps": state["steps"],
        "agents": {
            "trades": len(trades), "wins": sum(1 for t in closed if float(t.get("pnl") or 0) > 0),
            "pnl_net": round(sum(float(t.get("pnl") or 0) for t in closed), 2),
            "capital_end": round(float(book.st["capital"]), 2),
            "decisions": dict(state["decisions"]), "status_steps": dict(state["status"].most_common(10)),
            "no_trade_reasons": dict(state["reasons"].most_common(8)),
            "live_plan_but_no_cycle": dict(state["held"].most_common(8)),
            "list": [{**{k: t.get(k) for k in ("ts", "side", "strike", "strategy", "lots", "entry_premium",
                                                "exit_premium", "status", "exit_ts", "pnl")},
                      "legacy_pnl": (t.get("legacy_arm") or {}).get("pnl_net"),
                      "exits": [(a.get("triggered_exit_rule"), a.get("filled_lots"), a.get("continuation_score"))
                                for a in t.get("exit_audits") or []]} for t in trades],
        },
        "trade_management": dtme,
        "selection_shadow": {"steps": dict(state["sel_steps"].most_common(12)), "changes": len(state["sel"]),
                             "selected_changes": [x for x in state["sel"] if x["result"] == "SELECTED"][:40],
                             "first_changes": state["sel"][:25]},
        "trace": rt.orch.tracer.summary(),
        "market_state_shadow": {"steps": dict(state["ms_states"].most_common(15)), "changes": len(state["ms"]),
                                "timeline": state["ms"][:80]},
        "code_sim": {"opportunities": sim.get("opportunities"), "wins": sim.get("wins"),
                     "pnl_net": sim.get("pnl_net"), "trades": [{k: o.get(k) for k in (
                         "signal_ts", "strategy", "side", "strike", "entry_premium", "lots", "status", "pnl_net",
                         "exit_reason", "agents_verdict", "agents_reason")} for o in sim_items]},
        # every code-simulated setup against what the agents decided in the cycles that saw it (audit 2026-12-12)
        "veto_scorecard": scorecard,
        "trade_quality": _quality_summary(rt.orch),
        "model_calls": len([c for c in calls if c.get("in") is not None]),
        "model_errors": len([c for c in calls if c.get("error")]),
        "cost_usd": round(sum(float(c.get("usd") or 0) for c in calls), 3),
    }  # fmt: skip
    (out_dir / f"{day}.json").write_text(json.dumps(summary, indent=1, default=str))
    # the chart: the agents' trades (REPLAY) and the code simulation's trades (LIVE_SIM, drawn "SIM" when the agents
    # took none — engine/plumbing/opportunities.trade_tags), each simulated trade marked with the agents' verdict
    (out_dir / f"{day}.signals.json").write_text(json.dumps([*trades, *sim_items], default=str))
    os.chmod(out_dir / f"{day}.json", 0o644)
    os.chmod(out_dir / f"{day}.signals.json", 0o644)
    print(json.dumps({k: summary[k] for k in ("day", "agents", "code_sim", "cost_usd", "wall_min")}, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
