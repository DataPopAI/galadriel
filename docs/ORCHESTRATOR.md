# Coordinated trading system: backend orchestrator, central decision, risk approval, position supervisor

Owner request 2026-12-12 01:15 IST (attached design brief). This file is the plan, the as-built record and the
list of what is NOT built. It is updated with every change; "built" below means code + tests + deployed.

## 1. Existing architecture (assessment, before this change)

```
recorder (Fyers sockets, chain poll, candles) ─► live view (code: orderbook, indicators, options, strategies,
key levels, trade plans, SIM tracker) ─► live_view.json
                                              │
agents runner ──────────────────────────────── ┤
  agent thread: 5 desk LLMs (orderbook, indicators, options, strategies, memory) re-brief on their OWN timers
                → Execution LLM (Opus) reads 5 briefs + code trade plans → ENTER / HOLD / EXIT / ADJUST_STOP
  code loop (1 s): RiskGuard.check_entry (after the decision), PaperBook fill, manage(): premium stop on the
                option BID, target, invalidation, time stop, hard flat, daily loss
  state: paper_book.json + agents_journal.jsonl (local files; nothing in the database)
```

Problems found in the code (mapped to the brief):

| Brief | What the code did |
|---|---|
| A, C | Each desk briefed on its own 120–600 s timer, so the five briefs in one Execution call came from different market moments; no shared snapshot id. |
| B | One Opus call decided entries AND exits; an EXIT could follow a desk flipping (prompt: "desks flip against it with conviction ≥ 0.6"). |
| D | Exits mixed code and model; the code stop was on the option **bid** (5 % floor), so spread + IV flicker stopped trades in 20 s – 2 min while the index never reached the thesis invalidation. |
| E | Memory was a directional voting desk (bias LONG/SHORT). |
| Risk late | check_entry ran after the model decided; no APPROVE / REJECT / REQUEST_MODIFICATION record. |
| DB | Agents wrote local JSON only; trade_log / decision_log / trade_events (migration 0002) and the WAL writer existed but nothing wrote to them. |

## 2. New architecture (as built)

```
Fyers data ─► recorder ─► live view (code) ─► shared snapshot (agents/protocol.py: market_snapshot_id)
                                                     │
                        ┌──────── Backend Orchestrator (agents/orchestrator.py; code, not an AI) ─────────┐
                        │ 1 memory context (code retrieval: rules, lessons, strategy record, today's      │
                        │   trades; DB + local) — context only, never a vote                              │
                        │ 2 Orderbook ║ Options ║ Indicators LLMs in parallel on the SAME snapshot          │
                        │   (common envelope, strict validation, valid_until)                             │
                        │ 3 Strategies LLM: reads the 3 reports + memory + code trade plans → setup        │
                        │   (selects a code plan or NONE; it cannot invent prices)                        │
                        │ 4 Central Decision Engine (agents/decision.py; code): 7 stages, weighted        │
                        │   evidence, critical contradictions, hysteresis → LONG / SHORT / NO_TRADE       │
                        └──────────────────────────────────────────────────────────────────────────────────┘
                                                     │ decision (expires 60 s)
                        Risk approval (agents/approval.py; code, existing limits) → APPROVE / REJECT /
                        REQUEST_MODIFICATION (approval expires 20 s)
                                                     │ approval id
                        Execution (agents/broker.py; code): idempotency key, PaperBroker order states
                        (FILLED / PARTIALLY_FILLED / REJECTED), fill verification
                                                     │ fill
                        Position Supervisor (agents/supervisor.py; code, every second): HOLD / PROTECT /
                        PARTIAL_EXIT / CLOSE from the APPROVED plan only; broker reconciliation
                                                     │
                        Journal: WAL (fsync) → Supabase (migration 0020 + existing trade_log / trade_events
                        / decision_log), never blocking a stop
```

## 3. Stops (owner 2026-12-07 19:26: research and a mathematically grounded breakeven rule)

Research used:
* Kaminski & Lo (2014): under a random walk a stop-loss always lowers expected return; it adds value only
  with momentum (positive serial correlation). Optional stopping theorem: on a martingale no stopping rule
  changes the expected P&L — a stop or breakeven rule only reshapes the distribution and caps the loss.
* Osler (NY Fed SR 125, 150): stop orders cluster just beyond round numbers and S/R levels and trigger
  cascades; a stop exactly at a level is where the sweep goes.
* Sweeney (MAE): place the stop beyond the adverse excursion that winners normally take — the noise band.
* Glynn & Iglehart (1995), Warburton & Zhang (2006): trailing / fixed stops on drifted Brownian motion; the
  probability of +a before −b is b / (a + b) with zero drift (gambler's ruin).
* López de Prado (2018) triple barrier; LeBeau chandelier trail (already used for trap reversals).

Rules (engine/strat/position_rules.py; provisional, OPEN_VALUES):
1. **The stop is on the index, not the option bid.** stop_fut = the strategy's level ∓ max(5, 0.5 × ATR);
   never closer than NOISE_ATR 1.5 × ATR(14, 1-min) from entry. The option-bid stop is only a catastrophic
   backstop at PREMIUM_STOP_PCT 35 % (IV crush / gap). Sizing and R/R use the premium expected at the index
   stop (Δ × points + spread), floored at 5 % of the ask.
2. **Breakeven at +1R** (R = entry to stop_fut on the index): the stop moves to entry + costs (round-trip cost
   and spread in index points). Why +1R: the breakeven stop then sits exactly 1R below price — the same
   distance the entry stop was set at to be outside the noise band — so the chance of a noise stop-out is not
   raised, while the worst case falls from −1R to ≈ 0. With zero drift the probability of reaching +1R before
   −1R is ½ (b / (a + b)); the rule does not create edge (optional stopping), it caps loss.
3. **Partial at T1** (the plan target, ≥ MIN_RR × R): sell half (≥ 2 lots); the rest trails the best index
   price by k × ATR (3 → 2 from 2R / 4 ATR → 1.5 from 4R), never below breakeven; full exit at T2 (the
   strategy's thesis target or 2 × T1 distance). One lot: all out at T1 (trap reversals keep their runner).
4. Stops only tighten. No model call can widen a stop or close a position on an opinion change.

## 4. Options concepts (owner 2026-12-07 19:26)

* Option-chain buildup per strike already existed (engine/opt/writers.py: CALL/PUT LONG_BUILDUP, WRITING,
  SHORT_COVERING, LONG_UNWINDING — the price arrow is the strike's IV change relative to ATM). It fed only wall
  credibility. Now summarised for the Options agent near ATM (OI-weighted) and labelled INFERRED.
* Futures price × OI buildup (LONG_BUILDUP ↑↑, SHORT_BUILDUP ↓↑, SHORT_COVERING ↑↓, LONG_UNWINDING ↓↓) was not
  computed: the futures candle poll did not request OI. It now does (oi_flag), and the classification over 15
  minutes and since the open is in the Options agent's facts (INFERRED; observed = price and OI changes).

## 5. Support & resistance confluence zones (engine/ind/sr_zones.py)

Candidates from engine/ind/key_levels.py grouped into families — price action (swings, untouched extremes,
previous-day / week / month / quarter / 52-week highs and lows, IB, order blocks) 25 %, volume profile
(VAH / VAL / HVN; POC at half weight: acceptance, not automatically S/R) 25 %, live order-flow confirmation
(absorption executed at the zone, refilled iceberg rows) 30 %, options (OI walls) 15 %, classic floor pivots
5 %. Clustered within a volatility-adjusted distance, scored, 3 supports + 3 resistances, Strong ≥ 0.55 /
Medium ≥ 0.35 / Weak. Structural part recomputed on each closed bar (prices stable); order flow only changes
a zone's confirmation, never its price. Shown on the chart (S1–S3, R1–R3) and given to the Orderbook,
Options and Strategies agents.

## 6. Not built (honest list; also §10)

* LIVE broker path (Fyers orders, broker-side SL orders, real reconciliation): LIVE stays locked; the
  Broker interface has a PAPER implementation only.
* Options-buying hedges (long straddle / strangle, protective opposite leg): needs two-leg sizing in risk and
  the book — not built.
* Agent-performance weights calibration: rows are recorded; weights are NOT refitted automatically (brief:
  only with enough out-of-sample evidence).

## 7. Built (code + tests + deployed 2026-12-12, commits d186905 … )

| Deliverable | Where | State |
|---|---|---|
| Shared snapshot + common envelope, strict validation | agents/protocol.py, agents/briefs.py, agents/desks.py | built |
| Backend orchestrator (entry workflow / position workflow separate) | agents/orchestrator.py, agents/runner.py | built |
| Specialist prompts (observed vs interpreted, invalidation, data quality, S/R zones, buildup, AMT) | agents/prompts.py | built |
| Strategies agent (selects a code plan or none; mandatory conditions; contradictions) | agents/strategist.py | built |
| Memory: retrieval (rules, lessons, strategy record, DB rows) + Memory agent curation, no vote | agents/memory_ctx.py, agents/strategist.py | built |
| Central decision engine, 7 stages, weighted evidence, hysteresis | agents/decision.py | built |
| Independent risk approval (APPROVE / REJECT / REQUEST_MODIFICATION, expiry) | agents/approval.py | built |
| Execution: idempotent orders, fill verification, partial fills | agents/broker.py (PaperBroker) | built (PAPER) |
| Position supervisor HOLD / PROTECT / PARTIAL_EXIT / CLOSE, reconciliation | agents/supervisor.py, engine/strat/position_rules.py | built |
| Same rules in the SIM tracker / replays | engine/plumbing/opportunities.py | built |
| Supabase: market_snapshots, agent_analysis, trade_proposals, active_positions, trading_rules, trading_memory, agent_performance (+ reuse of trade_log / trade_events / decision_log) | migrations/0020_orchestrator.sql, agents/store.py, engine/plumbing/wal.py | built, applied |
| S/R confluence zones 3 + 3 with order-flow confirmation (absorption, replenishment, fakeout, exhaustion) | engine/ind/sr_zones.py, live view, chart, dashboard | built |
| Futures + option-chain price × OI buildup | engine/opt/buildup.py, candle poll oi_flag, Options agent facts | built |
| Dashboard: market bias, decision status, each desk, setup, memory, risk, execution, position management, journal | web/src/components/AgentsPanel.tsx, Dashboard.tsx | built |
| Tests: protocol, consensus, contradictions, hysteresis, risk verdicts, duplicate orders, partial fills, stop handling, lifecycle, premature-exit prevention, reconciliation, journal to a real Postgres | tests/unit/test_orchestrator.py, tests/unit/test_agents.py, tests/unit/test_opportunities.py, tests/db/test_migrations.py | 973 unit + 44 DB (incl. migration 0020 and the full journal chain on Postgres 16) passing |

### Validation on the VPS (2026-12-12 02:00–02:35 IST, deployed f1b587c)

* Migration 0020 applied on Supabase; the engine role (galadriel_engine) can insert and read every new table
  (`tools/orch_check`); 6 trading rules seeded.
* Replay of 8 Dec 2026 (the last recorded session; expiry day) through the live view on the new code — SIM tracker
  on the shared position rules: **6 trades, 4 won, net +₹6,589** (all-out-at-T1 arm: +₹3,583); 0 errors. S/R zones
  produced 3 + 3 with strengths (e.g. R1 26,101 Strong, DEFENDED); futures buildup NO_OI (no OI in older candles).
* One forced analysis cycle with the real models on that view (`tools/agents_once`): first run, the Options agent's
  reply was cut (invalid JSON) → fixed (3,000-token reports, one retry with twice the room); second run: all three
  specialists SUCCESS on one snapshot, Memory CONTEXT LOADED, Strategies agent "no setup" (15:29, entry window
  closed), decision NO_TRADE at stage 5. Cost ≈ $0.045 a cycle (Opus $0.04), ~7 s specialists in parallel + ~6 s
  Strategies.
* The agents service started on the deployed code in a temp folder (START read from the command queue, journal
  configured, 6 trades a day).
* Not recorded: 9–11 Dec 2026 (no recordings on the VPS for those days).

## 8. How the agents communicate now

Specialists never talk to each other and never to Execution. The orchestrator gives the three specialists the
same snapshot and the same memory context; their envelopes go to the Strategies agent (with the code's plans);
its setup and the envelopes go to the decision engine (code); a LONG / SHORT goes to risk approval (code) and then
to execution (code). Every step writes a row: snapshot → agent_analysis → decision_log → trade_proposals →
trade_log / trade_events → active_positions → trading_memory / agent_performance.

## 9. Why a position is no longer closed prematurely

No model output reaches the supervisor. Exits are only the approved plan's: the index stop (the strategy's level
plus a volatility buffer — not the option bid, whose spread and IV flicker caused the 20-second stop-outs), T1 /
T2, the trail after T1, the unpaid time stop, the hard flat, the daily loss limit, the premium backstop and the
owner's STOP. A specialist flipping (tests/unit/test_orchestrator.py ``test_an_agent_flipping_never_closes_the_
position``) changes the dashboard's bias and the next ENTRY, never the open position.

## 10. Remaining limitations

* LIVE trading is not built (broker-side stop orders, Fyers order / position reconciliation); PAPER only.
* Options-buying hedge structures are not built.
* All weights and thresholds (decision, S/R, buildup, stops) are initial research values; they are recorded with
  every decision and must be calibrated out of sample — nothing is refit automatically.
* Futures OI history exists only from the first session after this deploy (older futures candles were
  backfilled without OI); the futures buildup reads NO_OI until the first minutes of 14 Dec 2026.
* The Memory agent's "historical market patterns" use the recorded SIM / replay / PAPER outcomes and weekend
  lessons; the 8-year price history feeds IV / VRP / levels, not yet a pattern library.

## 11. Deploy and operate

`cd /home/galadriel/galadriel && bash ops/deploy.sh` as root (refused 09:00–15:45 IST on trading days). It
pulls main, applies migrations (0020) and restarts services. Check afterwards (read-only):
`sudo -u galadriel bash -lc 'cd ~/galadriel && set -a && . /etc/galadriel/env && set +a && .venv/bin/python -m tools.orch_check'`.
A dry run of one entry cycle with the real models on a saved view: `python -m tools.agents_once <view.json>`.
