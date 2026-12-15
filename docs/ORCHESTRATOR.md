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

* ~~LIVE broker path~~ — Fyers orders, fill checks and position reconciliation built 2026-12-12 behind locks
  (`agents/live_broker.py`, §22); never enabled. Not built: broker-side stop orders (stops stay in code).
* ~~Options-buying hedges~~ — the long ATM straddle is BUILT (2026-12-12, §12). Not built: the strangle and a
  protective opposite leg on an open single-leg position.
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

* LIVE trading is locked (§22: the Fyers order path is built but never enabled; no broker-side stop orders); PAPER only.
* Hedged structures: only the long ATM straddle is built (§12); strangles and protective legs are not.
* The whole-system replay (§13) gives the models no wall-clock delay (data time stands still while a model
  answers), uses the memory / rules tables and naked-POC status as they are NOW (not as of the replayed day),
  and the futures buildup reads NO_OI on those days (older candles carry no OI).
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

## 12. Hedged option buying: the long straddle (owner 2026-12-12 02:49, item 2)

Built in `agents/straddle.py`, `agents/risk.py` (`RiskGuard.check_structure`), `agents/approval.py`
(`review_structure`), `agents/supervisor.py` (`open_structure` / `tick_structure` / `sell_structure`),
`agents/decision.py` (`_decide_structure`), migration 0021. Tests: `tests/unit/test_straddle.py` (7) and
`tests/db/test_migrations.py::test_straddle_journal_lands_in_the_database`.

* **Plan** `long_straddle` (side BOTH, structure STRADDLE: buy the ATM CE and the ATM PE together). Every
  condition is recorded on the plan and shown on the Trading System page: time 09:45–14:30; not the expiry day;
  both legs liquid; IVP ≤ 40 (cheap volatility); |market read| ≤ 0.20 (no direction); a catalyst — a scheduled
  event within 45 min, or compression (30-bar range ≤ 0.3 × mean daily range); reachable — the move needed to
  pay both premiums ≤ 0.5 × the mean daily range.
* **Decision**: STRADDLE only when the Strategies agent picks `long_straddle` with a valid setup, the
  specialists' weighted lean is ≤ 0.25 in size (STRADDLE_MAX_LEAN) and no specialist is directional at
  confidence ≥ 70 (STRADDLE_STRONG). The Strategies prompt says: NEUTRAL only, needs a catalyst, and prefer a
  single leg whenever the evidence has a direction.
* **Two-leg sizing (capital division)**: equal lots on both legs (a straddle is only hedged when both sides are
  the same size); the AFFORD sizing runs on the PAIR premium (CE ask + PE ask) × 65 per lot, so the risk budget
  covers both legs; the capital is split between CE and PE in proportion to their premiums (example in the
  test: CE 0.526 / PE 0.474) and shown on the position card; lots are capped by the thinner leg's top-5 ask
  depth (else OPTION_BOOK_THIN). No new capital or risk limit was introduced: the existing daily-loss, trades /
  day (6) and AFFORD rules apply to the pair as one trade.
* **Execution**: two PAPER orders with idempotent keys `<approval>:CE` and `<approval>:PE`; if fills differ the
  excess is sold (`<approval>:<SIDE>:BALANCE`); if one leg does not fill, the other is sold at once and the
  trade is recorded LEG_FAILED_UNWOUND.
* **Management** on the combined bid of both legs: target +30 %, stop −20 %, breakeven armed at +15 %, then a
  10 % trail from the best; time stop 30 min unless the pair is up ≥ 10 %; hard flat; the owner's STOP sells
  both legs.
* **Journal**: one active_positions row (structure STRADDLE, side NULL) and two trade_log rows (`<id>-CE`,
  `<id>-PE`) with the same trade_group_id.

## 13. Trading System page, replays, START / STOP, Fyers sign-in (owner 2026-12-12 02:49, items 1, 3, 4, 5)

* **Item 1 — UI**: a new page "Trading System" (`/system`, `web/src/pages/SystemPage.tsx`) shows every stage:
  market bias, decision status, ARMED / STOPPED, trades n/6, capital and day P&L; the Orderbook, Options and
  Indicators reports (direction, confidence, data quality, snapshot id, evidence, contradictions, invalidation);
  the Memory agent (status, items, database, curated items); the Strategies setup with its mandatory conditions;
  the central decision with its stages and supporting / contradicting / neutral agents; risk verdict and
  execution; the position supervisor (index stop and its initial value, breakeven, T1 ✓, T2, ATR trail,
  MAE / MFE — or, for a straddle, the two legs, stop / target premium and the capital split); every plan on the
  table with what blocks it (straddle conditions ✓ / ✕); futures and chain buildup; recent decisions; the
  permanent rules; the 3 + 3 S/R zones with strength, score and live confirmation; and the whole-system replays.
* **Item 3 — tests on the latest architecture**: `tools/agents_replay.py <day> <out>` feeds a recorded session
  to the live view in data-time order and runs the WHOLE system on it (orchestrator, the three specialists with
  real model calls, Strategies agent, central decision, risk approval, PAPER broker, supervisor) — armed, no
  database writes, in a temporary state directory. `ops/agents_replays.sh` runs the last four recorded
  sessions two at a time and moves the previous architecture's signals files (and their `.rejects`) to
  `signals/archive-<stamp>/` (not deleted); the replays' trades take their place on the chart and the summaries
  are served by `/api/replays`. The archived code simulations still train the learned D / E layers; the agents'
  replayed trades never do. The prior session loaded for a replayed day is now the one BEFORE it (was: the
  newest archived session — a look-ahead for replays).
* **Item 4 — data without START; STOP halts and closes**: market data never depended on START — the recorder
  starts on a valid Fyers token and the live view, charts and S/R follow it on their own timers. Now the
  orchestrator also keeps computing the code-only analysis while STOPPED (plans incl. the straddle, buildup,
  memory preload, S/R) and makes no model call and no trade. STOP (dashboard or Telegram) closes every open
  position — both straddle legs included — and halts trading for the day until the owner presses START.
* **Item 5 — blank page after the Fyers PIN**: `/fyers/callback` returned a plain "you can close this tab" page
  (seen 6, 7, 8 and 12 Dec). It now answers 303 → `/?fyers=signed_in` (or `exchange_failed` / `no_code`); the
  dashboard shows a banner and clears the query. A forged or expired state still gets a 400 page. When the
  dashboard session has expired, the login keeps the `?fyers=` query (`next=` now carries it) and only accepts
  a same-site path.

## 14. Dynamic Trade Management Engine (owner brief 2026-12-12 09:12)

**Inspection first (what existed).** The position supervisor (agents/supervisor.py) already managed every PAPER
position from code only — no agent's opinion reached it (test `test_an_agent_flipping_never_closes_the_position`).
The premature exits came from the RULES: a 1-lot position closed in full at T1, T2 was a fixed ceiling, the trail was
k × ATR from the best price (not structure), and a full exit that filled only partly was recorded as fully closed.
Reused, not duplicated: the supervisor, PaperBook / PaperBroker, the agents' reports (as evidence), active_positions,
the WAL journal. There is no separate "Risk agent" or "Execution agent" process to call: risk is code
(RiskGuard, RiskApprover) and execution is the broker module; the DTME sits inside the supervisor between them.

**Built** (`engine/strat/dtme.py`, wired in `agents/supervisor.py`; migration 0022; 17 tests in
`tests/unit/test_dtme.py` covering the brief's tests 1–15, DB check in `tests/db/test_migrations.py`):

* **A. Trend Continuation Engine** — six component scores in [−100, +100], each relative to the position's direction,
  each with a data-quality status: futures structure (confirmed swing highs / lows — a swing needs 3 closed 1-min bars
  on each side, so no look-ahead —, displacement in ATR, pullback depth, acceptance beyond the broken swing, close
  beyond the protective swing), live order flow (EXECUTED aggressor imbalance 45 %, executions at rows near price
  25 %, absorption with the price response 15 %, PENDING book imbalance only 10 %, the Orderbook report 5 %),
  delta / CVD (5-bar delta share, acceleration, delta during pullbacks, CVD slope; divergence = warning −25 only),
  volume profile (acceptance outside the previous value area, rejection back into it, price vs developing POC, POC
  migration since entry, LVN = fast discovery), options (chain buildup lean, the held option's premium efficiency
  vs Δ × index move — the option's own profitability kept apart from the thesis —, IV change since entry, the Options
  report), indicators (VWAP side and slope, the Indicators report). An agent report that is FAILED, expired
  (valid_until) or stale is not evidence. A component without data is MISSING and leaves the weighted sum —
  `H = Σ wᵢSᵢ / Σ wᵢ (present)` — with the coverage reported beside it; coverage < 0.60 = LOW quality, which cannot
  confirm a structural exit.
* **Bands** STRONG ≥ +60, CONTINUATION ≥ +25, NEUTRAL ≥ −24, WEAKENING ≥ −59, else REVERSAL; **hysteresis**: upgrades
  at once; a drop of more than one band or into a negative band needs 2 consecutive evaluations and ≥ 2 independent
  components at ≤ −25 (else held at NEUTRAL). Evaluated every 15 s and at once on each newly closed bar; never a model
  call. Hard stops, the daily loss limit and the hard flat have NO delay.
* **B. Profit-taking** — stage 1: breakeven (+costs) at +1R; stage 2: at T1 sell floor(lots × 0.5) (≥ 1, leaving ≥ 1)
  and move to breakeven; one lot with continuation confirmed (≥ +25), a trap-reversal runner or breakout mode keeps
  running; stage 3: the runner has no ceiling — T2 closes only if continuation is no longer ≥ +25 and no breakout
  mode; on confirmed WEAKENING in profit (≥ 1R, ≥ 2 lots) one more partial is booked once.
* **Structural trail** — latest confirmed higher low − 0.5 × ATR (long) / lower high + 0.5 × ATR (short), only swings
  confirmed after entry, only when the latest swing is a higher low (lower high), never within 0.5 × ATR of price,
  rounded away from price to the 0.05 tick, moves only to reduce risk; a wider proposal is refused and logged
  (STOP_MODIFICATION_REJECTED); never beyond the approved stop0. The premium backstop (35 %) stays the option-side
  catastrophe stop: the index stop is not used as a premium stop.
* **C. Exit decisions** — precedence: hard flat → hard loss (emergency) → approved index stop → premium backstop →
  STRUCTURAL_INVALIDATION (close beyond the protective swing AND hysteresis-confirmed REVERSAL ≤ −60 AND executed flow
  ≤ −25 AND delta ≤ −25 AND quality not LOW) → T1 (partial / runner) → T2 without continuation → weakening partial →
  protection → the strategy's time stop (unpaid) → HOLD. The score alone never closes; one agent never closes.
* **Mode** ACTIVE (manages the PAPER position; default, `galadriel.dtme_config.mode`) or SHADOW (records
  recommendations while the previous rules manage). In ACTIVE the previous rules run beside it on a copy as the
  comparison arm; at the exit both results are journalled (DTME_COMPARE) and shown on the chart.
* **Execution safety** — every sell order of a trade has its own key (`trade:EXIT|T1|PART:seq`), the position changes
  only by the broker-confirmed fill, a partial fill of a full exit books what filled and retries the REMAINING quantity
  as a new order; one lock per position serialises ticks and the owner's STOP (test 15). Bug fixed on the way: a
  retry after a partial fill reused an order key, and the broker's idempotency then made the book count a fill twice.
* **Persisted** — active_positions gains thesis, fill, targets, partial_exits, continuation_score, component_scores,
  score_coverage, market_structure, management_state, last_management_decision, exit_warnings, exit_audit;
  `trade_management_events` (CONTINUATION_CONFIRMED, MOMENTUM_WEAKENING, STRUCTURAL_INVALIDATION,
  TRAILING_STOP_UPDATED, PARTIAL_PROFIT_BOOKED, POSITION_HELD, EXIT_WARNING, FULL_EXIT_TRIGGERED,
  STOP_MODIFICATION_REJECTED, SHADOW_RECOMMENDATION; unique decision_key) with the §13 exit audit in `detail`;
  `dtme_config` holds weights, bands, hysteresis, trail k, partial fraction, mode.
* **Shown** — Trading System page (continuation score, band, the six components, warnings, recent events, the
  previous rules' would-be exits) and the chart's trade card (objectives, every exit decision with its rule and
  evidence, what the previous rules would have made).

**Not built / limits (honest).** No Fyers broker-side protective orders: the fund is PAPER only and the LIVE order
path does not exist, so "broker-side protective orders continue operating" (test 12) is met by the deterministic code
stops running without any model (tested), not by an exchange order. The weights and bands are the brief's initial
values — NOT calibrated: two to four recorded sessions cannot be split into training / validation / out-of-sample
sets; calibration needs the PAPER month. The comparison arm's exits are marked at the bid without order-book depth.

## 15. One dashboard, journal, real-time (owner 2026-12-12 09:51)

* **Formulas, not prompts.** Everything that decides or manages a trade is deterministic Python: the central decision
  engine (weights, consensus, contradiction rules), risk approval and sizing, index stops / breakeven / partials /
  trail, the trade-management engine (continuation score, bands, hysteresis, structural trail, exit precedence), S/R
  zones, price × OI buildup, the straddle plan. The language models (Claude Haiku specialists, Claude Opus Strategies
  agent, Memory curation) only WRITE REPORTS (direction, confidence, evidence) that the code weighs as one input; no
  model can open, size, move a stop on or close a position. `engine/strat/dtme.py` makes no model call.
* **No fixed prices.** The engine reads every level relative to the position's entry, confirmed swings, ATR and
  percentages. The fixed paths in `tests/unit/test_dtme.py` are test fixtures; `test_decisions_are_the_same_at_any_
  index_level_and_volatility` replays the same market shapes at Nifty 18,000 / 25,500 / 34,000 / 52,000 with ATR ×0.7
  … ×2 and gets the same HOLD, structural CLOSE and trail-at-swing decisions.
* **Test file vs engine.** `tests/unit/test_dtme.py` is never deployed for trading; it is the automated check. The
  engine `engine/strat/dtme.py` is deployed (97a1cc3 → cdd11be) and manages every single-leg PAPER position from the
  next session. LIVE trading stays locked: no Fyers order path exists, the PAPER month (not before 2027-01-04) is not
  done, and switching needs the owner's explicit authorisation.
* **Dashboard = the one screen.** The separate Trading System page is merged into the Dashboard: one position card
  (supervisor + trade-management engine) in the right column, one trading-system panel (status, AI spend, PAPER/LIVE
  switch, the three specialists with DATA UPDATE FAILED, memory, strategies setup, decision, risk → execution, plans,
  buildup, recent decisions, rules, 3 + 3 S/R zones, replays). Removed as duplicates: the old AI-agents commentary
  panel (legacy desk briefs and the retired Execution-agent decision), the second S/R list, the session numbers above
  the archived ladder, "Major S/R" and "Naked POCs" on the session card, and two unused page components (JournalEod,
  SettingsEod). The AI-agents diagram now shows the coordinated system: Orderbook / Indicators / Options → Strategies
  and Decision; Memory → Strategies and Decision; Strategies → Decision → Risk → Execution → Supervisor; IT = health.
  Each section has an error boundary: one faulty section can no longer blank the app (START / STOP stay usable).
* **Journal.** The Journal reads `trade_log`. The agents' file (`agents_journal.jsonl`, 2026-12-04 … 12-08) holds 457
  decisions — every one STAND_ASIDE — and no fill: no PAPER trade was ever taken, so there was nothing to register.
  The trades drawn on the charts were the code's simulation (LIVE_SIM) and replays, which are not trades. From the
  coordinated system on, every PAPER fill is journalled (entry, stop, scale-outs, exit) and the page opens on ALL
  (it opened on LIVE, always empty in a PAPER-only fund) and refreshes every 15 s. `tools/journal_backfill.py` would
  load any older fills idempotently (ran 2026-12-12: 0 trades in the file).
* **Real time.** Agents state every 3 s, the live view on its own stream, Journal and Risk & Settings every 15 s
  (they loaded once before), IT desk every 15 s, PAPER/LIVE mode every 60 s, replays every 60 s.

## 16. Big trend days: why 7 / 8 Dec were missed, what was built, what the evidence says (owner 2026-12-12 11:02)

**The two days (Nifty futures, IST).** 8 Dec: gap to 26,034, a steady climb of higher highs / higher lows above VWAP to
26,300 at 11:32 (+266 pts), fade to 26,095. 7 Dec: opening drive 25,780 → 25,916 by 09:45, chop until 14:45, late
breakout 25,890 → 26,013 by 15:07.

**Whole-system replays on the coordinated architecture (real models, PAPER, no DB writes).**
| Day | Entry cycles | Agents' trades | Why none | Code-only simulation on the same plans | Model cost |
|---|---|---|---|---|---|
| 7 Dec | 53 | 0 | every cycle: "stage 5: strategies agent: no valid setup" | 6 trades, 3 won, −₹3,402 | $3.07 (513 calls) |
| 8 Dec | 20 (all 09:33–10:06) | 0 | every cycle: no valid setup — the agent cited opposing order flow at the level (R1 26,100 offers absorbed 441 vs 28, OFI −4,810, CVD −6,305, "breakout not yet") | 6 trades, 5 won, +₹5,999 | $1.38 (359 calls) |
The Strategies agent's veto saved money on 7 Dec and cost it on 8 Dec: two days cannot say whether the veto is too
strict. After 10:06 on 8 Dec no entry cycle ran; the replay now records the entry gate step by step
(`live_plan_but_no_cycle`, dashboard "no entry cycle: …") to show which condition held it.

**Built (code, deterministic; agents/trend.py, tests/unit/test_trend.py).** A trend-day engine — regime from the price
path: Kaufman efficiency ratio (30 bars), OLS trend t-statistic, VWAP persistence and σ distance, confirmed swing
structure, aggressor-delta share (left out, renormalised, when absent); a trend-following plan `trend_day_momentum`
(pullback to the 9-bar EMA holding the 20-bar EMA / VWAP then resumption, or continuation breakout; never > 1.5 ATR
beyond the 9-bar EMA; structural index stop 1.5–5 ATR; T1 1.5 R partial, runner managed by the trade-management
engine; ≤ 3 a day, 15 min apart, 09:30–14:45); a decision path where the trend is decided from the price path with the
specialists as checks (Indicators against at ≥ 60, or the three together ≤ −0.30, stop it; the Strategies agent's view
is recorded, not a veto); risk approval on the trend's confidence. The dashboard shows the regime live.

**Evidence (archived 1-minute Nifty futures; train 2024-06-01 … 2025-05-31, test 2025-06-01 … 2026-12-11).**
* `tools/trend_study.py` — does the regime predict the next 30 / 60 min? Test: hit 50 %, mean +0.05 ATR (30 min)
  vs a −0.03 ATR baseline; per-day mean t −3.6 (slight mean reversion most days, a few large trend days). No edge.
* `tools/trend_backtest.py` — entry + the engine's exits, costs 2 pts / trade, entry next bar + 0.5 pt:
  baseline train 483 trades, PF 0.95, −0.06 R; test 726 trades, PF 0.86, −0.11 R, −1,670 pts; on 49 big-move days
  (|close − open| ≥ 1 %) it captured ~7 % of the move. 7 Dec: one PE at 10:14 into the chop (−47 pts); 8 Dec: one CE
  at 11:17 near the top (−40 pts).
* Seven variants declared before running, judged on TRAIN only: strong regime 0.70 (PF 0.89), breakout-only (1 trade),
  pullback-only (0.95), trend-day session ER ≥ 0.35 (1.06, 57 trades, t 0.2), morning only (0.91), wide 3-ATR stop +
  3-ATR chandelier (1.00). The only train PF > 1 (session ER) was run once on TEST: 81 trades, PF 0.83, −0.19 R.

**Verdict.** On 1-minute Nifty futures none of these trend-following rules has positive expectancy out of sample, so
the trend engine runs in **SHADOW** (`AGENTS_TREND_MODE`, default SHADOW): its regime and signals are computed and
shown, never traded. Switching it to ACTIVE before evidence would have lost money on both test periods. Not tried yet
(research directions that are testable on the same data): option-premium-aware exits (the backtest is in index
points), 5-minute bars for the regime (owner rule: 1 and 5 minute bars only), first-half-hour → last-half-hour
intraday momentum (Gao, Han, Li & Zhou 2018), volatility-breakout from the opening range scaled by the prior day's
range, and letting the code's level plans through with the Strategies agent advisory (needs many more sessions of
the live simulation to judge — 7 + 8 Dec: −₹3,402 / +₹5,999).

**Why no entry cycle ran after 10:06 on 8 Dec — a real bug, fixed (18d79d8).** The instrumented replay
(`live_plan_but_no_cycle`) showed live plans held for 2,105 steps by `DESK_DATA_FAILED:options` (217 by the close
blackout, 196 waiting for a new plan, 15 the open blackout). The recording had a chain snapshot every ~4.4 s all day.
Cause: with more than PENDING_MAX (20,000) records queued, the live view read the option chain ONE frame per poll
while the futures streams kept advancing, so the chain fell minutes behind the market clock and the Options desk read
DATA UPDATE FAILED — and no entry cycle runs while a specialist's data has failed. It hits replays and every catch-up
after a restart (e.g. 7 Dec 10:21–10:41 live); steady live running keeps the queue short. Fix: the sparse chain stream is
read in full every poll (tests/unit/test_live_view_chain.py fails before, passes after). 7 / 8 Dec re-run on the fixed
code (commit d21006c, finished 2026-12-12 14:00 / 14:09 IST): **0 trades on both days.**
* 7 Dec: 101 entry cycles, all NO_TRADE — 75 "strategies agent: no valid setup", 21 desks FAILED, 5 STALE; model
  calls 588 (184 failed), $3.72; code simulation 6 trades, 3 won, −₹3,402.
* 8 Dec: 120 entry cycles (the day's cap `exec_max_calls_day` = 120 was reached: 785 steps held by MAX_CYCLES_DAY),
  105 "no valid setup", 10 + 3 desks stale / failed, one LONG decided that never filled; model calls 609 (228 failed),
  $5.12; code simulation 6 trades, 5 won, +₹8,537.
* Every failed call from 12:47 replay time on 8 Dec (and the 7 Dec failures) is the providers refusing: Anthropic
  "You have reached your specified API usage limits" (HTTP 400) and the xAI fallback "Your team has either used all
  available credits or reached its monthly spending limit" (HTTP 403). `tools.xai_check` at 15:25 IST on 12 Dec: both
  models FAIL. The owner must raise the limits / add credits before the next session — with no model, every desk fails
  and no entry cycle can run.
* So with the chain bug fixed, the Strategies agent still refused every setup through the 8 Dec climb.

**ORB on Nifty futures (tools/orb_backtest.py, 5-minute bars, train 2024-06-01 … 2025-05-31, test 2025-06-01 …
2026-12-11, costs 2 pts + 0.5 slippage, out at 15:15).** Train PF: O1 (Zarattini et al. direction-from-first-bar,
10 % ATR stop) 0.54, O2 (O1 + relative volume 1.5) 1.12, O3 (5-min range, close beyond, stop the other side) 1.08,
O4 (O3 + relative volume) 1.49 — chosen, O5 (15-min range) 1.03, O6 (30-min range) 1.01. Test: O4 PF 0.94, −200 pts
(fails); for transparency O3 1.09 (+1,337, t 0.63), O6 1.17 (+2,023, t 1.09), O1 0.77, O2 0.61, O5 1.02. 8 Dec: O3
long at 09:30, +55 pts held to the close (the day peaked at 11:32 and faded); 7 Dec: O3 +80.5.

## 17. Strategy conflicts, day-type routing, 5-minute direction, confirmed ORB (owner 2026-12-12 15:22)

**Owner's instructions.** Trade the 5-minute ORB only after a 5-minute candle CLOSES outside the first 5-minute candle's
range, with high confidence backed by every desk: order flow, options (are call writers or put writers waiting at and
beyond the breakout level), breakout volume, delta, a fakeout check, indicators. Use all timeframes for analysis, 5-minute
bars for entries (this replaces the 2026-12-03 rule "1-minute signals, 5-minute context"). Build day-type routing with a
5-minute direction filter and test it the same way before it trades. Research how to settle the Strategies agent's
conflicts; is weighting each strategy by the desks' evidence and executing the highest weight the best method?

**Research → design.**
* Regime first, then strategy: decide WHAT KIND OF DAY it is and let only the families that suit it speak (a reversal
  setup on a trend day is switched off, not outvoted); the higher timeframe sets direction, the lower one times entries
  (Elder's triple screen). Statistical regime models (HMM) are sensitive to mis-estimation; robust alternatives (jump
  models) or simple deterministic rules are preferred — here deterministic rules on closed bars.
* Weighting strategies by evidence: the forecast-combination literature finds that estimated weights usually do NOT beat
  equal weights out of sample (the "forecast combination puzzle": estimation error in the weights). The desks read the
  same price data, so their votes are correlated and double-count; a weighted vote also always picks a "best" option even
  when none has an edge. So weights should come from OUTCOMES per regime (not from desk agreement), be shrunk toward
  equal, sit behind an absolute bar (expected R > 0), and be updated online — multiplicative weights / discounted
  Thompson sampling for non-stationary choice. Until there are enough outcomes (≈ 100 paper trades), routing + each
  strategy's own tested trigger is the decision; the desks' weighted score (0.30 / 0.25 / 0.20 / 0.25) is a
  confirmation gate, not the selector.
* Meta-labeling (López de Prado): the primary rule picks the side; a secondary model, trained on the primary's outcomes
  with features the primary does not use (desk readings, regime), decides take / skip and the size. It raises precision,
  but needs outcomes to train — planned once paper trades accumulate.
* ORB fakeouts: most false breakouts happen on thin volume; the time-of-day relative volume (same clock slot over past
  sessions) is the stricter read because the open is always loud. Option writers: a breakout is stronger when call OI at
  the resistance strikes falls (writers covering) and premiums expand; price acceptance beyond the level decides.
  Delta in history: bulk volume classification Φ(ΔP/σ) (Easley, López de Prado & O'Hara) — a proxy only (Andersen &
  Bondarenko found it weaker than the tick rule), so live uses the exchange's delta.

**Built (code; agents/daytype.py, agents/orb.py, agents/decision.py, agents/supervisor.py; tests/unit/test_daytype_orb.py).**
* 5-minute bars by clock bucket from closed 1-minute bars; opening range = 09:15–09:20 bar.
* Day type per closed 5-minute bar: TREND_UP / TREND_DOWN (close beyond the OR, session ER₅ ≥ 0.35, ≥ 70 % of closes
  on the trade's side of the running VWAP, ≥ 3 bars after the OR), RANGE (both OR sides traded, a failed breakout, or
  ER₅ < 0.20 after 10:15), EARLY / NEUTRAL; opening prior WIDE_OPEN when OR width > 0.5 × daily ATR(14).
* 5-minute direction: close vs VWAP and EMA9₅ vs EMA21₅ (warm-up from the previous session's 5-minute closes).
* Router: TREND_DAY plans only on a TREND day in their direction with the 5-minute direction agreeing (enforced; the
  trend engine is SHADOW anyway); level / reversal plans get a `router_shadow` verdict (logged, not enforced — untested).
* Confirmed ORB `orb_5m_confirmed`: first 5-minute close beyond the OR (09:20–11:00, one a day); fakeout checks (close
  location ≥ 0.6, relative volume ≥ 1.2 × the slot's 14-session mean, aggressor share ≥ 0.55, risk ≤ 0.6 × daily
  ATR); desk checks live (call / put writers' OI at and beyond the level since the 09:20 baseline — writers adding
  > 5 % against the trade or support unwinding > 5 % block; an OI wall within 1 R blocks; breakout-bar delta share
  ≥ 0.10; CVD slope not against; no absorption against at the level; no active trap zone; no chain → block); the three
  specialist agents' weighted score ≥ 0 and none against at ≥ 60; the Strategies agent's view recorded (advisory) for
  this code-primary plan; exit HOLD_TO_CLOSE (index stop at the other side of the OR, premium backstop, daily loss
  limit, 15:15), the DTME's recommendations logged beside it.
* Dashboard: day type, opening range, ER₅, 5-minute direction, the ORB's ✓ / ✗ per check; a Day-type router node in
  the agents diagram.

**Evidence (tools/router_backtest.py; 1-minute Nifty futures archive from 2018-11-27; variants and periods declared
16:00 IST before running).** TRAIN 2019-01-01 … 2022-12-31 (988 sessions, never used before):

| Variant | Trades | Win % | Avg pts | PF | Avg R | t |
|---|---|---|---|---|---|---|
| R0 plain 5-min ORB, hold to 15:15 | 939 | 40.0 | 1.55 | 1.05 | 0.056 | 0.51 |
| **R1 + fakeout checks** (chosen) | 394 | 42.9 | 3.10 | 1.09 | 0.061 | 0.69 |
| R2 R1 + 5-min direction | 272 | 44.1 | 3.63 | 1.11 | 0.043 | 0.67 |
| R3 R2 + day-type router | 140 | 40.7 | −4.97 | 0.86 | −0.086 | −0.73 |
| R4 R2 + managed exits | 272 | 43.8 | −1.35 | 0.93 | −0.036 | −0.42 |
| R5 R3 + managed exits | 140 | 42.1 | −4.67 | 0.79 | −0.074 | −1.04 |
| R6 R5 + two-bar hold | 116 | 41.4 | −2.98 | 0.84 | −0.056 | −0.67 |
| T0 trend engine alone | 2,134 | 39.4 | −2.00 | 0.85 | −0.09 | −2.7 |
| T1 trend engine, routed | 388 | 39.7 | −1.96 | 0.83 | −0.091 | −1.36 |

R1 run once on TEST 2023-01-01 … 2026-12-08: **348 trades, win 44 %, +8.35 pts a trade, +2,907 pts, PF 1.23, avg R
+0.113, t 1.47, max drawdown 1,655 pts**; by year 2023 −38, 2024 +2,054, 2025 +911, 2026 −21. Untouched part
2023-01 … 2024-05: 143 trades, PF 1.23, +0.131 R (t 0.92); part used by earlier tests 2024-06 … 2026-12: 205 trades,
PF 1.22, +0.101 R (t 1.14). It passes the go-live bar (test PF > 1 and avg R > 0) → **ORB ACTIVE in paper**
(`AGENTS_ORB_MODE`, default ACTIVE). t 1.47 is not significant at 5 %: paper results are the next test.
Findings: the volume / close-location / flow filters roughly halve the trades and raise the edge; the 5-minute direction
filter adds nothing measurable; the day-type router as defined HURTS the ORB (it removes early breakouts that later look
like ranges) and does not rescue the trend engine (routed PF 0.83) — so both are computed, shown and logged for the
ORB, not enforced. The managed exits (partial / trail / 45-min time stop) cut ORB winners: the ORB holds to the close.
7 / 8 Dec (`--why`): the plain ORB went long both days (7 Dec 09:35, 8 Dec 09:25); the confirmed ORB took neither — the
breakout bars' volume was 0.65 × and 0.30 × the slot's normal (the archive's 09:20 slot on 7 / 8 Dec holds 54,535 /
~73,000 contracts vs 100,000–440,000 on 20 Nov … 4 Dec; both days have 390 one-minute rows instead of 385 — to verify).
The live desk checks (writers' OI, real delta, absorption) have no history before the 2026-12-02 Prime recordings and
are NOT part of this evidence.

**Recommendation on the Strategies agent's veto (owner decision pending).** Keep code-primary, tested plans (ORB now)
decided by their checks + all desks, with the Strategies agent advisory; for the level plans, give the agent a
*specific* veto only — it must name a checkable fact (absorption at price X, an OI wall at strike Y) that code verifies —
and score every veto against the code simulation's outcome; after ~20 sessions keep the veto only if vetoed setups lose
more often than they win. Strategy selection among several live plans: routing first, then per-regime expected R from
outcomes, shrunk toward equal, traded only when > 0; meta-label sizing after ~100 paper trades.

## 18. Institutional-style strategy selection and orchestration engine; market direction; 15-minute ORB (owner 2026-12-12 16:13)

**Asked.** (1) Decide the market's direction from previous sessions and today's live data from all desks, from 09:15.
(2) ORB: which direction, fakeouts (break, come back, reverse / re-break / stay inside), the range = the first
15-minute candle, proof from all desks, support / resistance right at the breakout and whether the move can break it.
(3) Yes / no: does the system identify the trend / direction correctly? (4) Build the attached engine brief: strategy
inventory, regime classifier, compatibility matrix, eligibility, ranking, conflict resolution, clustering, selection,
Supabase, performance learning, the ten test scenarios, shadow deployment.

**Answer to (3): No.** Measured on 1-minute Nifty futures since 2019 (tools/direction_backtest.py; history has no
book / chain / agents, so the live group is VWAP, 5-minute EMAs, the 15-minute OR and bulk-classified delta), the new
direction score calls the rest of the day right 52–57 % of the time when it makes a call (|D| ≥ 0.25):

| Checkpoint | Train 2019–2022 (988 days; 52.4 % up days) | Test 2023-01 … 2026-12-08 (966 days; 51.6 % up) |
|---|---|---|
| 09:15 (previous sessions + the open) | 650 calls, 53.1 %, z 1.57, +1.3 pts | 601 calls, 53.6 %, z 1.75, +9.4 pts |
| 09:30 | 650, 52.2 %, z 1.10, −4.5 pts | 601, 53.9 %, z 1.92, +4.6 pts |
| 10:00 | 635, 53.9 %, z 1.94, −4.3 pts | 610, 56.2 %, z 3.08, +3.9 pts |
| 11:00 | 633, 51.5 %, z 0.76, +0.3 pts | 632, 52.5 %, z 1.27, +1.5 pts |
| 12:00 | 593, 56.8 %, z 3.33, +4.9 pts | 597, 52.8 %, z 1.35, +1.0 pts |

The multi-day group alone is ~50 % (no information); the live group adds a little (test 10:00: 53.8 %, z 2.09). A small
statistical lean, not a reliable call — which is why the engine never trades on direction alone: direction is one
filter on strategies that have their own tested edge.

**Built (code; tests/unit/test_selection.py 15 tests incl. the brief's 10 scenarios; tests/unit/test_daytype_orb.py).**
* `agents/direction.py` — D = equal-weight groups (multi-day: 20-day trend, 5-day return, yesterday's close location,
  value migration; opening: gap, open vs yesterday's value area; live: VWAP, EMA9/21₅, opening range, executed delta,
  option-chain buildup, futures OI buildup, book imbalance at half weight, the desks' score), the live group's weight
  ramping 0 → 2 from 09:15 to 09:45; missing components left out and listed; UP ≥ +0.25, DOWN ≤ −0.25.
* `agents/regime.py` — six regimes with softmax probabilities from D, trend strength T (ER₃₀, OLS t, ER₅, structure),
  volatility V (range vs √time expectation, recent ATR, realised σ, slot volume, ATM IV change), balance B (inside
  yesterday's value, rotation, both OR sides, near VWAP), disagreement U; MIXED below 0.40; hysteresis (switch at
  once on a 0.25 lead, else after 2 bars with a 0.10 lead); data quality from coverage.
* `agents/compat.py` — side-aware compatibility (trend_with / trend_against / range / vol_expansion / compression /
  transition) for all 25 entry strategies from their archetype, overridden where the registry's regime_filter states
  a rule (quoted); seeded into galadriel.strategy_regime_compat (150 rows) — the database row wins.
* `agents/selection.py` — eligibility (only fired strategies; HARD veto: invalid / expired setup, missing or stale
  data, own invalidation, risk, liquidity, prohibited time, regime incompatibility C < 0.35 / 0.45 mixed); ranking
  (compatibility 25 %, signal confidence 20 %, out-of-sample performance in the regime 20 %, order flow 15 %, net
  profitability 10 %, data quality 10 %; missing left out with coverage); SOFT disagreement (opposite signals,
  two-sided market, no independent confirmation, regime-label objections) only lowers scores; clusters of the same
  opportunity with one primary and correlation-discounted support; NO TRADE below 55, coverage < 0.6 or an unresolved
  two-sided conflict (within 5 points). Configurable in galadriel.selection_config. **Mode SHADOW**: computed every
  cycle, journalled on change, shown on the dashboard; the decision path is unchanged. ACTIVE (selection_config
  mode) would decide the selected plan through the central decision's specialist checks with the Strategies agent
  advisory — not switched on.
* `agents/perf.py` — rolling chronological stats per strategy × regime × volatility (n, win rate, expectancy, PF,
  max drawdown, average / recent R, costs, slippage), used only at n ≥ 20, shrunk n/(n+10); CSCV probability of
  backtest overfitting. Stored daily in galadriel.strategy_performance.
* Migration 0023: strategy_regime_compat, selection_config, strategy_selection (append-only history),
  strategy_selection_execution (link to the decision and trade), strategy_performance, view strategy_selection_outcomes
  (joined to trade_log for the outcome). Applied on Supabase 2026-12-12.
* `docs/STRATEGY_INVENTORY.md` (tools/strategy_inventory.py): 34 strategies — 25 entry strategies (17 registry
  entries incl. one IDEA-blocked and one RETIRED, 6 book setups, 3 code plans) and 9 NOT_AN_ENTRY filters / exits —
  every field copied from its source, with its compatibility row.

**15-minute ORB (tools/router_backtest.py; variants declared 16:45 IST; train 2019–2022, test 2023-01 … 2026-12-08).**

| Variant (15-min range, 5-min close entry, 09:30–11:30, hold to 15:15) | Train trades | Train PF | Avg R | t |
|---|---|---|---|---|
| F0 plain | 900 | 1.07 | 0.043 | 0.79 |
| F1 + fakeout checks | 426 | 1.24 | 0.121 | 1.65 |
| **F2 F1 + market direction (chosen)** | 280 | 1.36 | 0.167 | 1.91 |
| F3 F2 + S/R room within 1 R | 188 | 1.35 | 0.158 | 1.58 |
| F4 F3 + re-break after a fakeout | 202 | 1.26 | 0.132 | 1.29 |
| F5 F2 + re-break | 301 | 1.31 | 0.146 | 1.73 |
| F6 F3 + OR-mid stop + re-break | 205 | 1.22 | 0.124 | 1.03 |

F2 on test: **237 trades, win 48.9 %, +11.8 pts a trade, +2,787 pts, PF 1.30, +0.158 R, t 1.58, max drawdown 1,116
pts, every year positive** (2023 +855, 2024 +695, 2025 +1,165, 2026 +71); untouched 2023-01 … 2024-05 PF 1.32,
later part PF 1.29. Better than the 5-minute R1 (PF 1.23, drawdown 1,655, 2023 −38). PBO across the seven train
variants = 0.72: WHICH filter variant is best is not reliable (they are close), though every filtered variant beat
the plain range. Live ORB is now `orb_15m_confirmed` = F2 + the live desk checks, ACTIVE in paper. Fakeouts are
handled by the close-beyond rule plus the fakeout checks; the re-break and the S/R room rule tested worse and are
shown, not enforced. 7 / 8 Dec: no 15-minute ORB trade (8 Dec 09:30 CE: relative volume 0.77 < 1.2, direction +0.62
passed; 7 Dec 09:35 CE: relative volume 0.65 and the previous high 25,919 within 1 R).

**Completed per the owner's SOE note (2026-12-12 16:56; deployed 81383b8).**
* Memory → ranking: the Memory store computes the strategy × regime performance every session and hands the ranking
  engine each candidate's record, performance by regime and the lessons / mistakes written about it
  (`MemoryStore.strategy_evidence`); the performance component comes from it. Memory never selects or vetoes.
* Breakout / breakdown behaviour Bk (share of the last three 5-minute closes accepted beyond the opening range or
  yesterday's high / low) feeds the regime classifier: VOL_EXPANSION + 1.5·Bk·(1 − B), RANGE × (1 − ½Bk),
  COMPRESSION × (1 − Bk).
* Portfolio level: risk allocation risk_fraction = max(0.5, min(1, 0.5 + 0.5·(S − 55)/45)) × 0.75 when mixed — a
  multiplier on the EXISTING risk limit (never above it), applied to sizing only when the engine runs ACTIVE; exposure
  limit one open position, so independent opportunities (other clusters ≥ 55) are listed as QUEUED, never stacked.
* Performance adds trade frequency (trades per session) and signal reliability (mean predicted win probability −
  realised win rate, once trades carry a prediction).
* Claude explains, code decides: the Strategies agent receives the engine's ranking (`selection_engine`) and must
  explain where it agrees or disagrees (prompt rule 7); neither out-votes the other.
* Live strategy selection monitor on the Dashboard: detected regime and its probability, all six probabilities, the
  market direction, a leaderboard of every strategy this cycle (score bar, status SELECTED / SUPPORTING / ELIGIBLE /
  INELIGIBLE, the reason or the six component scores, soft disagreements, coverage) and the final engine decision
  with its risk fraction, queued alternatives and "risk approval still required".

**Not built / limits.** Signal-correlation from co-firing history (the rule-based family ρ is used: too few recorded
sessions); performance by regime for the 22 non-code strategies (only a handful of recorded sessions — their
performance component is MISSING, explicitly); live-only desk evidence has no history.

**Shadow replays of 7 / 8 Dec on the §18 code (before §19 / §20; finished 17:44 / 17:48 IST; most model calls refused by
the providers: 7 Dec 280 calls / 492 errors, 8 Dec 258 / 580, $2.61 / $2.42).** Selection steps (one per replay step):
7 Dec NO_TRADE 6,314; trapped_reversal SHORT 652, LONG 125; sweep_reversal SHORT 80; vp_ib_extension LONG 78;
day_extreme_breakout LONG 58; flow_ofi_thin_book SHORT 48; retest_entry LONG 47; absorption_breakout LONG 33;
flow_ofi_thin_book LONG 32; flow_surge_momentum LONG 32; fp_delta_divergence_reversal SHORT 26 — picks on both sides of
a chop day. 8 Dec NO_TRADE 6,673; flow_ofi_thin_book LONG 457; absorption_breakout LONG 415; sweep_reversal LONG 276;
vp_value_area_acceptance LONG 254; retest_entry LONG 159; trapped_reversal LONG 95; trend_day_momentum LONG 30;
vp_ib_extension LONG 6 — every pick LONG on the up day. Code simulation unchanged (−₹3,402 / +₹8,537). The MRTIE re-runs
started at 17:52 were stopped (superseded); the final replays on the audited code (7c246a6, working models) are in §21 /
docs/AUDIT_2026-12-12.md §8: agents 0 trades on 7 Dec, 1 trade +₹522 on 8 Dec; selection (shadow) mostly LONG on 8 Dec.

## 19. Daily trend vs immediate pressure; trend lifecycle (owner 2026-12-12 17:08)

**Asked.** Make 5- and 15-minute futures structure the backbone of the day's trend and 1-minute order flow the
immediate pressure; keep three independent classifications — direction (bullish / neutral / bearish), strength (very
strong … no directional strength), health (accelerating, continuing, slowing, fading, exhausted, reversing,
consolidating); never confuse an immediate bearish move with a bearish trend for the day.

**Built** (`agents/trend_lifecycle.py`, tests/unit/test_trend_lifecycle.py, dashboard panel):
* Day direction score = 0.30 structure (confirmed swings on 15-minute k = 1 and 5-minute k = 2) + 0.20 displacement
  from the open (÷ 0.5·ATR_d) + 0.20 VWAP persistence (running VWAP) + 0.15 the 15-minute EMA8 slope + 0.15 the
  previous sessions (direction engine's multi-day group); missing parts left out.
* Direction hysteresis: BULLISH at ≥ +0.30 (not before two complete 15-minute bars); it ends only when the score is
  ≤ +0.05 AND the 5-/15-minute structure breaks (→ NEUTRAL), or the score reverses to ≤ −0.30 (→ BEARISH). Mirrored.
* Strength = |score| · (0.5 + 0.5·ER₅): very strong ≥ 0.70, strong ≥ 0.50, moderate ≥ 0.30, weak ≥ 0.15, else none.
* Health from acceleration (OLS slope of the last six 5-minute closes vs the six before), extension from VWAP, the
  pullback share of the last leg, delta divergence, climax bars, range contraction / expansion and structure breaks
  (precedence REVERSING → EXHAUSTED → FADING → CONSOLIDATING → ACCELERATING → SLOWING → CONTINUING).
* Immediate pressure: last five 1-minute bars' delta share, their return in 1-minute ATRs, and OFI (Cont, Kukanov &
  Stoikov 2014) scaled by the session's median |OFI| → BUYING / SELLING / BALANCED, related to the day trend as
  WITH_TREND, PULLBACK (against it, structure intact) or COUNTER_TREND_THREAT (against it while the day trend is
  FADING / REVERSING).
* Wiring: the day-trend score is averaged into the regime classifier's D and its strength into T (never the 1-minute
  pressure); the selection engine adds SOFT codes from the lifecycle (below); the Strategies agent receives the
  lifecycle; it is stored with each selection record; the dashboard shows the three dimensions as in the owner's
  picture plus the immediate pressure and its relation.

**Evidence (tools/trend_lifecycle_backtest.py, 1-minute Nifty futures; history has no OFI / book, so immediate
pressure there = bulk-classified delta + 1-minute return).**

| | Train 2019–2022 (988 days) | Test 2023-01 … 2026-12-08 (966 days) |
|---|---|---|
| Day direction vs rest of day, 10:30 | 837 calls, 52.4 %, z 1.42 | 805, 52.0 %, z 1.16 |
| 12:00 | 847, 54.8 %, z 2.78 | 862, 53.7 %, z 2.18 |
| 13:30 | 830, 52.8 %, z 1.60 | 820, 51.0 %, z 0.56 |
| Direction changes per day (incl. the first call) | 2.75 | 2.57 |
| 1-minute counter-moves / of them flipping the day | 22,842 / 561 (2.5 %) | 22,192 / 454 (2.0 %) |

Forward 30-minute move in the day-trend direction after each health label (mean points, t): train — accelerating
+1.9 (1.75), continuing +0.1 (0.7), slowing +1.2 (5.1), consolidating +0.2, fading −1.7 (−4.0), reversing −2.2
(−3.1), exhausted +5.7 (1.5, n 176); test — accelerating −4.5 (−2.1), continuing +0.9 (3.7), slowing +0.9 (3.2),
consolidating +1.4 (2.1), fading −1.5 (−2.6), reversing −1.5 (−1.5), exhausted +2.4 (0.4, n 224).

**Reading.** (1) The separation works: about 98 % of 1-minute counter-moves leave the day's direction unchanged.
(2) The day direction itself is only slightly better than chance at calling the rest of the day (51–55 %) — like the
direction engine, it is context, not a signal. (3) FADING and REVERSING reliably precede weaker follow-through in both
periods, and CONTINUING / SLOWING precede positive drift; ACCELERATING flipped sign out of sample (late-move chasing)
and EXHAUSTED showed no negative drift — so only FADING / REVERSING (warnings on with-trend entries) and CONTINUING /
SLOWING of a STRONG+ trend (against-trend and fade warnings) feed the selection engine's soft codes. The labels'
thresholds are research defaults and are not tuned to these results.

## 20. MRTIE — trend from all desks, evidence fusion, MRTIE-driven strategy selection (owner 2026-12-12 17:36)

**Request.** Trend determination from the combined intelligence of ALL desks, not mainly 5-/15-minute price; price action (1/5/15/30 min) an important input that never decides alone; a central evidence-fusion mechanism (reliability, freshness, confidence; agreement / conflict; no double counting; direction / strength / immediate pressure / health kept apart; continuation, acceleration, slowing, fading, exhaustion, consolidation, reversal from combined evidence; every decision explained); the unified report shared with every agent and the Strategy Selection Engine; ACCELERATING and EXHAUSTED used in selection; architecture MRTIE → eligibility filter → ranking → Risk approval → Execution; shadow first.

**What was inspected before building** (only fields that exist are used; none invented):
- Orderbook desk view: `cvd` {session, slope, quality OK/LOW}, `imbalance` {I1…I50, flow_FI_60s, ofi_window, ofi_depth2/3}, `absorption` events {side BID/ASK, price, ts ns}, per-row resting/added/executed/cancelled; the Orderbook agent report.
- Options desk view: `desk` {writers.nwb (null until fitted), pcr_change, iv_atm, atm_strike, gamma.validated…}, chain `rows` (→ `chain_buildup` lean, existing engine/opt/buildup.py), `fut_buildup` 15m class + significant, `vol_gate` {effective_ivp, vrp_pctile}; the Options agent report.
- Indicators: `ind_live.vwap` {band_state "INSIDE_1" / "±1_2" / "±2_3" / "±BEYOND_3", slope}; the Indicators agent report; the price lifecycle (agents/trend_lifecycle.py) 5/15-minute swings, displacement, VWAP persistence, 15-minute EMA slope, and now also the 30-minute swing structure (`bars_n(b5, 6)`), recent slope and range expansion / contraction.
- Strategies: the code's live plans (archetype, side, blocked code). Memory: the direction engine's previous-sessions group; the measured base rate per price-health label (§19). Risk: vol_gate, D-shaped profile (`profile_shape`), the day's loss used against DAILY_LOSS_PCT, the regime's MIXED flag. The scheduled-release calendar opt.EVENT_CALENDAR (±15 min, the existing `_event_near`).

**Built — `agents/mrtie.py`** (formulas in its docstring):
- Evidence items per desk in [−1, +1] with reliability (report quality / CVD quality / base) and horizon (day vs immediate). An expired, failed or missing input is listed under `excluded` with the reason, never read as 0 (agent reports: status SUCCESS and `valid_until` ≥ now).
- Families PRICE, INDICATORS, ORDER_FLOW, OPTIONS, STRATEGIES, MEMORY; family value = reliability-weighted mean of its day-horizon items. Fusion weights w = Σ⁻¹·r over families (Σ: price–indicators 0.8, price–strategies 0.6, indicators–strategies 0.5, price–order flow 0.4, order flow–strategies 0.4, price–options / order flow–options / indicators–order flow / indicators–options / options–strategies 0.3, others 0.2), negatives clipped, normalised; base reliability PRICE 1.0, ORDER_FLOW 1.0, OPTIONS 0.9, INDICATORS 0.7, STRATEGIES 0.6, MEMORY 0.3. Reported: weights, N_eff = (Σw)²/(wᵀΣw), agreement = |Σwᵢsᵢ| / Σwᵢ|sᵢ|, per-family contributions. Agent reports enter at half weight inside their family (echo control).
- RISK never votes direction: uncertainty U = min(1, Σ parts / 3) over IVP ≥ 80, VRP percentile ≥ 75, D-day, loss used (0–1), regime MIXED, a scheduled release ±15 min; it scales strength.
- Day direction: enter BULLISH / BEARISH at fused D ≥ ±0.30 only with PRICE plus ORDER_FLOW or OPTIONS agreeing (≥ 0.15, same sign) and neither against at ≤ −0.30, from 2 complete 15-minute bars; price-only lean → NEUTRAL with `unconfirmed_lean`. Held until D ≤ +0.05 with a structure break or order flow AND options both ≤ −0.25 against; flipped at ∓0.30 confirmed. A conflict during a held trend feeds health, not an immediate exit.
- Strength = |D| · agreement · (0.5 + 0.5·ER₅) · (1 − 0.5·U): 0.60 / 0.42 / 0.26 / 0.12; capped at WEAK when unconfirmed.
- Immediate pressure: fast items (1-min return, OFI, 1-min delta share, flow_FI_60s, CVD slope sign, I5 half weight), BUYING / SELLING at ±0.25; relation WITH_TREND / BALANCED / PULLBACK / COUNTER_TREND_THREAT (threat only when health is FADING / REVERSING / EXHAUSTED).
- Health precedence: REVERSING (5/15-min structure broken + back through VWAP + ≥ 2 non-price confirmations: immediate flow ≤ −0.25, options ≤ −0.15, reversal plans against the trend) → EXHAUSTED (extension ≥ 0.6·ATR_d + delta divergence / climax bar / absorption against within 5 min + immediate flow ≤ +0.10) → FADING (momentum ≤ 0 with ≥ 50 % pullback, a price-only structure break, or day flow and options both ≤ 0 with acceleration < 0.6) → CONSOLIDATING (range ≤ 0.6× and immediate |flow| < 0.25 with pullback < 38.2 %, or only magnet / straddle plans) → ACCELERATING (acceleration ≥ 1.5 + range ≥ 1.2× + immediate flow with the trend ≥ 0.25 + options not against) → SLOWING → CONTINUING.
- Explanation lines: confirmation sources, fused score / agreement / N_eff, top contributions, the health rule that fired with its numbers, the immediate relation, conflicts, unconfirmed lean, uncertainty parts.

**Integration (agents/orchestrator.py).** `_price_state` (before the plans, as before: router, direction, lifecycle) → plans → `_market_state` (MRTIE, then the regime classifier on the MRTIE day: D = mean(direction score, fused score), T includes the fused strength) → `_select(trend=market_state)` → central decision → Risk approval → execution (unchanged; ACTIVE selection would still only feed `decide(selected=...)` and the risk multiplier). The report reaches: the three specialists (`market_state_context`, context only), the Strategies agent (`market_state`, prompt rule 8), the strategy_selection journal (`regime_report.market_state`), the dashboard (`market_state`; Day-trend block shows fused direction / strength / health, desk contributions, conflicts, explanation, price-only health), and replays (`market_state_shadow` timeline). Desk prompts' COMMON text now states the owner's timeframe rule (all timeframes for analysis, 5-minute closes for entries).

**Selection changes (agents/selection.py).** Two components added (relative weights, starting parameters, `selection_config`): MRTIE trend 0.15 = 50 ± 50·(side · fused D)·agreement (½ for an unconfirmed lean, mirrored for fades) + health points — ACCELERATING +15 with-trend moves / −25 moves against or fades; EXHAUSTED −20 with-trend moves / +15 fades; REVERSING −25 / +20; FADING −15 / +10; CONTINUING +5 / −10…−15; CONSOLIDATING −10 for moves; magnets +20 when CONSOLIDATING, −20 when ACCELERATING; straddles +15 when ACCELERATING, −10 when CONSOLIDATING. MRTIE options 0.10 = 50 + 50·side·fused OPTIONS value. Soft codes now include DAY_TREND_EXHAUSTED, AGAINST_ / FADING_AN_ACCELERATING_DAY_TREND, DAY_TREND_UNCONFIRMED_BY_ORDER_FLOW_OR_OPTIONS; they are shown always and cost SOFT_PENALTY only when the trend component is missing (no double count). Without an MRTIE report the two weights leave the coverage denominator. Eligibility unchanged: a strategy competes only when its own entry conditions fired (trade confirmation); hard vetoes unchanged.

**Honest status.** ACCELERATING / EXHAUSTED were excluded in §19 because their price-only versions failed out of sample (ACCELERATING +1.9 → −4.5 pts; EXHAUSTED no negative drift). The fused versions now used require order flow / options agreement, which the price archive cannot test (order book and chain exist only in recordings). They are therefore **unvalidated**: the selection engine stays SHADOW, its weights and points are starting values, and the evidence comes from shadow replays of recorded sessions and paper sessions (strategy_selection_outcomes) before any ACTIVE switch. Tests: tests/unit/test_mrtie.py (9: correlated desks share a vote, price alone never sets direction, order-flow confirmation, options conflict, risk scales strength only, ACCELERATING / EXHAUSTED / FADING vs REVERSING rules, selection use of ACCELERATING / EXHAUSTED).

## 21. Full-system audit (owner brief 2026-12-12 18:14)

Record: `docs/AUDIT_2026-12-12.md` (architecture and communication maps, formula audit, findings C1 / H1 / H2 / M1–M5 / L1
with fixes and regression tests, data availability, replays of 7 / 8 Dec, latency, readiness). New in code: the central
decision trace (`agents/trace.py`, migration 0024), the read-only approval re-check, the slow-cycle NO_TRADE rule, the
command-queue fail-safe, the opportunity key, fee-only costs on PAPER exits; tools `view_contract`, `recording_coverage`,
`replay_report`.

## 22. Scored veto and the locked LIVE path (owner 2026-12-12 20:45)
Owner: "Do not build or use SMC concepts in trading system." … "Suggest mathematical, logical and statistically based
solution … for Strategies agent to avoid loss making trades and embrace profit making trades. Develop and keep the
platform ready for live candidacy."

Scored veto (`agents/veto.py`, SHADOW; **superseded the same evening by §23 and removed**): the Strategies agent's reply gained `veto_reason_code` (prompt rule 9) and its
raw confidence is kept on refusals. Each refusal of a live plan is recorded once per opportunity and joined (±5 min,
same strategy) to the code simulation's closed trade. Per code: Beta(1+L, 1+W) on the loss rate vs p_be = W̄/(W̄+L̄);
n ≥ 20 and P ≥ 0.8 decide EARNED / HARMFUL, else UNPROVEN; DATA_DOUBT never overruled. ABSOLUTE (default): recorded in
the decision (`scored_veto`), the CYCLE trace event and the view (`veto`). SCORED (owner switch): a HARMFUL refusal
naming a live plan sends that plan to `decide(selected=…)` — the same specialist checks as a code-primary plan — then
the unchanged risk approval. Replays write `<day>.veto.json` and a `scored_veto` summary.

LIVE path (`agents/live_broker.py`): `FyersLiveBroker` implements the Broker protocol (place / position / positions /
roll) plus `available_cash`; `live_blockers()` is the one gate list for the runner and the dashboard. Built, tested
with a fake client, never enabled.

## 23. The Strategies agent becomes a calibrated trade-quality evaluator; nothing in shadow (owner 2026-12-12 21:05)
Owner: "change the Strategies Agent from an absolute veto authority into a statistically calibrated trade-quality
evaluator … Never let an LLM's subjective disagreement be a final trading veto … make sure nothing is in shadow mode and
all trading actions are taken on paper trade for now and later when required on live trading." Spec: the attached
"REENGINEER THE STRATEGIES AGENT'S VETO MECHANISM" (§1–§9). Its "run shadow mode first" (§9) is overridden by the owner's
message: paper trading is the proving stage; LIVE stays locked (§22).

**Pipeline (as built).** Code-generated plans → strategy evaluation (selection engine, ACTIVE; the Strategies agent an
advisory contributor) → statistical expected-value evaluation (`agents/quality.py`) → desk evidence aggregation
(`decision._decide_trend`: the specialists' weighted score and no strong desk against; a conflict → CONFIRMATION_REQUESTED,
re-checked next cycle, ≤ 3 times) → Risk approval (unchanged; final authority) → execution (PaperBroker).

1. **Hard vetoes** are code only and machine-verifiable: plan block codes, stage-1 staleness / failed desks, risk limits,
   duplicate orders. The agent's reasons — including DATA_DOUBT — are advisory.
2. **EV model** per candidate, per lot, net of costs: hierarchical normal–normal partial pooling of mean net P&L along
   all → strategy → side → regime → session (→ the agent's reason); P(EV < 0) = Φ(−m/√v); the binary decomposition
   EV = P(win)·W̄ − P(loss)·L̄ − C̄ (Beta-Binomial with parent prior, shrunk W̄ / L̄ / C̄), reward-to-risk and the
   break-even loss rate W̄/(W̄+L̄) as the baseline; sufficiency from equivalent observations ÷ design effect vs
   (z·σ/|m|)² and ≥ 10 sessions; an out-of-sample chronological split.
3. **Policy**: STATISTICAL_VETO at P(EV<0) ≥ 0.95 with sufficiency and out-of-sample confirmation; POSITIVE (size ×1)
   when m > 0, sufficient, P(EV>0) ≥ 0.80; UNCERTAIN otherwise — advisory warning, size ×0.5, never a veto. A statistically
   vetoed selection falls to the next queued alternative. Positive EV never bypasses Risk.
4. **Agent calibration**: the agent now gives p_win, a reason code, measurable evidence and expected_impact_r; Brier,
   log loss, probability buckets, by strategy and regime, false-veto / false-accept rates; its opinion moves the EV only
   by λ·(EV(p_agent) − EV(p_model)) with λ = out-of-sample Brier skill (≤ 0.5, ≥ 50 forecasts) — 0 today.
5. **Counterfactual ledger** (`agents/counterfactual.py`, migration 0025): every live candidate of every entry cycle,
   recorded with the decision-time state (quote, futures, MRTIE, regime, every agent's output, the agent's reason and
   evidence, the EV verdict, the pipeline verdict) and simulated forward 1 lot (ask + 1 tick in, bid − 1 tick out, shared
   position rules, stop checked before target within a tick, costs, MFE / MAE). Risk's verdict is marked on it.
6. **VOC** = Σ net P&L of vetoed setups, by agent, reason, strategy, regime — for the actual vetoes and for the agent's
   refusals as if they were absolute. Dashboard: "Trade quality" block; replays: `trade_quality` summary.
7. **Nothing in shadow (paper)**: selection engine ACTIVE; trend engine ACTIVE (history PF 0.86 — traded on the owner's
   instruction, sized ×0.5 while UNCERTAIN); day-type router enforced on level / reversal plans; learned D / E gate once
   ≥ 100 labelled trades exist. Kept on evidence: the 15-minute ORB's tested check set.

**Validation.** 20 new tests (`tests/unit/test_quality.py`): no data → UNCERTAIN; strong negative → veto with
out-of-sample confirmation; 20 observations insufficient; a wide negative estimate is not proof; positive → full size;
small cells shrunk; a losing reason lowers the estimate; decomposition formula; uncalibrated agent weight 0; calibration
metrics; VOC; the counterfactual simulation (ask entry, bid exit, stop sequencing, costs, persistence); the decision
policy (statistical veto blocks, the agent's refusal alone never blocks, desk conflict → confirmation); vetoed selection
→ next alternative; nothing in shadow. DB test: counterfactual_ledger rows land in Postgres. 1,168 tests pass.

**Replays of 7 / 8 Dec on 9279c1d (finished 22:51 IST; walk-forward model: 8 outcomes / 2 sessions for 7 Dec, 14 / 3
for 8 Dec — `tools/veto_compare.py`, `/var/lib/galadriel/replays/VETO_COMPARE.json`).** Per lot net of costs unless stated.

| Mechanism | Trades | Won | Net ₹ | Expectancy ₹ (95 % CI) | PF | Max DD ₹ | Vetoed: missed winners / prevented losers | VOC ₹ | False-veto rate |
|---|---|---|---|---|---|---|---|---|---|
| A unrestricted veto (7c246a6) | 1 | 1 | +522 | — | — | 0 | 6 (+8,315) / 4 (−5,576) | **+2,738** | 0.60 |
| B statistical veto (new) | 12 | 6 | **+4,666** | +389 (−672 … +1,450) | 1.84 | 4,229 | 1 (+1,891) / 4 (−1,722) not traded; 0 statistical vetoes | +169 | 0.20 |
| C advisory-only | = B (no statistical veto fired) | | | | | | | | |
| D code simulation (no agent, tracker gates; position-sized) | 12 | 8 | +5,134 | +428 (−2,215 … +3,071) | 1.30 | 15,108 | — | — | — |

B by day: 7 Dec 6 trades +₹2,785 (flow_ofi_thin_book PE +1,869 TARGET; retest_entry CE −1,224 TIME_STOP and +985;
trapped_reversal CE +1,281 TRAIL; absorption_breakout PE −63 / −63); 8 Dec 6 trades +₹1,881 (absorption_breakout CE
+2,156 TARGET and +3,644 TARGET2; flow_ofi_thin_book CE +310 / −920; vp_value_area_acceptance CE −2,800 TIME_STOP;
trend_day_momentum CE −509). Candidates: 7 Dec RISK_APPROVE 5, NOT_SELECTED 3, RISK_REQUEST_MODIFICATION 1; 8 Dec
RISK_APPROVE 4, RISK_REQUEST_MODIFICATION 1. Risk kept the final word (2 modification requests, no order).

The Strategies agent's refusals on the new candidate set, had they been absolute: 12 refused, 5 winners (+₹5,417), 7
losers (−₹6,078), **VOC −₹660** (they would have saved money here), false-veto rate 0.42 — the opposite sign of the
earlier run (+₹2,738). Two days, 12–14 candidates: no conclusion either way; the agent's calibration accumulates in
the ledger and earns weight only out of sample.

Reading: B made 12 trades vs 1 and +₹4,666 vs +₹522, with a far smaller drawdown than the code simulation (₹4,229 vs
₹15,108). The expectancy interval includes zero (n 12): not evidence of edge. Thresholds were not tuned on these days.

**Correction 2026-12-13 (trade-price audit, docs/AUDIT_2026-12-12.md):** the agents' fills above were priced on option
depth books that carried another strike's price (agents/facts.py `leg_quote` now uses a book only when it agrees with
the socket / chain quote). Re-run on ca95096 with every fill verified at the recorded ask / bid (max gap ₹0.00): B =
12 trades, 5 won, **+₹4,024**, expectancy +₹335 (−1,154 … +1,825), PF 1.64, max drawdown ₹4,388; not-traded candidates
5 winners (+₹4,669) / 6 losers (−₹6,397), VOC −₹1,728. The +₹4,666 row is superseded.

## 24. Day context (India VIX range, 15-minute opening-range gate, gamma regime) and the structure-first exit engine (owner 2026-12-14 00:05)

Owner: "How approximately big move could be for the day is … indicated by India VIX … Divide VIX by 19 where the result
will be in % … Integrate this information in trading system for it to plan and trade strategies using all available data
sources. In this specific case wait for the price/candle to close above or below high and low of the first 15 minutes
candle and then trade strategies." / "make 5-minute price structure (HH, HL, LH, LL) the primary decision input for HOLD
versus EXIT, with orderflow, options data and indicators acting as secondary confirmation … a single lower high or lower
low should not automatically trigger an exit … Keep hard stop-loss, maximum loss and emergency risk rules independent …
use the 15-minute chart for broader context and the 1-minute/live feed for early warnings" / "confirm that gamma regime is
playing important part in trading decisions or not. If not then make sure gamma regime plays an important mathematical
role". Built and deployed 8787e21 (PAPER).

**Gamma before this change: NOT a decision input.** `opt_gamma_regime` was inert (×1, flagged GAMMA_UNVALIDATED,
engine/strat/guards.py); the GEX walls were excluded from level scoring (v3 = 0) and the gamma-pin regime was advisory —
because the dealer-sign convention cannot be observed on Fyers (no dealer positioning data).

**Day context** (`engine/strat/day_context.py`, computed every agent cycle in `Orchestrator._plans`, on the dashboard as
"Day context", in the Strategies agent's payload as `day_context`):
1. Expected range: R = open × (VIX / 19) % (VIX at the first quote from 09:15); consumed (H − L)/R, projections L + R_eff
   and H − R_eff, gap vs the previous close. A gap / trend day may exceed it: context and sizing, never a block.
2. Opening range — **soft since 2026-12-14 00:55** (owner: "not a hard rule but just a simple part of trading system
   which can be used in taking trading decisions"): state FORMING / INSIDE / BROKEN_UP / BROKEN_DOWN (first CLOSED
   5-minute bar beyond the 09:15–09:30 high / low) / NO_OPENING_RANGE_DATA; never blocks; sizes ×0.75 before the break
   and ×0.75 for a directional trade against the break side (fades not penalised); shown to the agents. (00:05–00:55 it
   was a hard block, `OPENING_RANGE_NOT_BROKEN` — withdrawn.)
   **Inside the range — hard rule 2026-12-14 01:13, WITHDRAWN 02:07** (owner: "Remove no trade inside the opening range
   rule"; the range stays the soft sizing factor above). Record of the withdrawn rule — (owner: "Do not take any trades between the opening range
   except there is strong data and analysis evidence of breakout either upside or downside"): while price is between the
   09:15–09:30 high and low (or the range is still forming) every plan — registry, trend, ORB, straddle — is blocked
   `INSIDE_OPENING_RANGE` unless strong breakout evidence: five independent lines in the trade's direction (MRTIE day
   trend BULLISH / BEARISH at STRONG or VERY_STRONG; immediate pressure BUYING / SELLING; MRTIE order-flow family ≥ 0.15;
   MRTIE options family ≥ 0.15; the specialists' weighted score ≥ 0.30), ≥ 4 agreeing and none against (a straddle
   needs it in either direction). Outside the range the soft factor above applies. Dashboard: per-plan evidence.
3. Gamma regime — **measured, no assumed sign (2026-12-14 00:55; `engine/opt/gamma_regime.py`)**. Owner: "from options
   data live feed and if required from historical data calculate gamma regime and use it. Do not use assumptions."
   (00:05–00:55 it used the configured dealer convention flagged ASSUMED — withdrawn.)
   - *Realised gamma* (the effect, always measured): VR(5) of the last 60 closed 1-minute futures bars and lag-1
     autocorrelation; r = clip((median − VR)/IQR, −1, 1) against the 8-year distribution of the same statistic
     (`tools/gamma_calibrate.py`, galadriel.candles_1m FUT). VR < 1 = moves revert (positive-gamma behaviour).
   - *Positioning gamma* (the chain, live): net GEX at the reference under four conventions — dealers long calls /
     short puts, dealers short both, the short-window OI-flow classification, and new **OI_SESSION_INFERRED** (OI added
     since the previous session per strike, classified by the premium move since the session's first chain). Each is
     scored once per non-overlapping 30-minute window against the realised regime of the next 30 minutes (VR beyond the historical terciles);
     history from the recorded chain sessions, then every live / paper session (`live_days`, no double counting).
     Weight |2p̂ − 1| only with n ≥ 30 and the Wilson 95 % interval excluding ½ (orientation by the side it beats);
     otherwise 0. GEX walls / flip are used only when their convention has positive evidence.
   - g = (r + Σ w_c·o_c·sign(net_c)·|tanh((ref − flip_c)/(0.5 R))|) / (1 + Σ w_c); POSITIVE ≥ 0.2, NEGATIVE ≤ −0.2,
     NEUTRAL, UNKNOWN (nothing measurable → no gamma effect anywhere). Its mathematical roles:
   - **sizing**: f_gamma = 1 − 0.5 × max(0, need × g) (need +1 for breakout / continuation / trend-day / long straddle,
     −1 for reversal / magnet): a breakout in strong positive gamma trades at ½ size, a fade in strong negative gamma at ½;
   - **range**: R_eff = R × (1 − 0.25 g), clipped [0.75 R, 1.25 R];
   - **room sizing**: f_room = clip(room to L + R_eff (CE) or H − R_eff (PE) ÷ T1 distance, 0.5, 1);
   - **exits**: positive gamma with the wall in the trade's direction within 0.15 R → confirmation −20·g (pin); negative
     gamma beyond the flip in the trade's direction → +10·|g| (moves extend).
   The entry multiplier is f_gamma × f_room (≤ 1; never raises size; one lot minimum as before) on top of the regime,
   selection-allocation and trade-quality multipliers.

**Structure-first exit** (`engine/strat/dtme.py`):
- *Structure Engine* `structure5`: confirmed 5-minute swings (2 closed 5-minute bars each side, no look-ahead), volatility
  buffer 0.3 × ATR5 (ATR5 = ATR1 × √5). Long states (mirrored for PE): INTACT (HH + HL) → HOLD; COUNTER_SWING (LH, the
  protective HL intact) → HOLD / MONITOR; FADING (HL probed ≥ 2 times without a close below) → MONITOR; BREAK_PENDING (one
  5-minute close below HL − buffer) → MONITOR; BROKEN (the next close fails to reclaim, or the break bar displaced ≥ 1 ATR5)
  → EXIT candidate; REVERSED (LH + LL confirmed) → strong EXIT evidence; BUILDING (not enough swings) → HOLD (approved stop
  protects). 15-minute swings give context WITH / AGAINST / MIXED only.
- *Confirmation Engine* `confirmation`: order flow, delta / CVD, options, indicators, volume profile (the continuation
  components without structure, renormalised) ± the gamma evidence above.
- *Trade Exit Engine* (in `decide`, after the unchanged hard rules: hard flat, max-loss emergency, approved stop, premium
  backstop): REVERSED and C ≤ +25 → CLOSE `STRUCTURE_REVERSED_5M`; BROKEN and (C ≤ −25, or C ≤ 0 with 15-minute context
  against) → CLOSE `STRUCTURE_BROKEN_5M`; BROKEN otherwise → book half once with ≥ 2 lots (`STRUCTURE_BROKEN_5M_PARTIAL`,
  stop to breakeven only when in profit), else monitor. The old 1-minute structural invalidation may close only when the
  5-minute structure is NOT intact (INTACT / COUNTER_SWING / FADING block it); the weakening partial needs FADING or worse.
  Deterioration stage on the dashboard: CONTINUING / SLOWING / FADING / REVERSAL_DEVELOPING / REVERSED; display blend
  E = 0.55·S + 0.45·C (decisions follow the hierarchy, not E).
- *Trail*: the structural trail now follows confirmed 5-MINUTE higher lows (lower highs) − max(0.5 × ATR1, the 5-minute
  buffer), only swings confirmed after entry; a 1-minute swing no longer moves the stop (a 1-minute trail was an ordinary
  exit on 1-minute structure). Never wider than the current stop (unchanged).
- **ORB win-rate rule — WITHDRAWN 2026-12-14 02:07** (owner: "Keep and use the ORB strategy in trading system as its
  winning rate is 48.9%"); `agents/orb_review.py` now only reports the ORB's paper statistics. Record of the withdrawn
  rule (owner 01:13; `agents/orb_review.py`): at every session start the closed PAPER trades of
  `orb_15m_confirmed` are counted (wins = net P&L > 0, Wilson 95 % interval, net, PF, average win / loss, expectancy,
  every trade listed). Judged from 10 closed trades; win rate < 60 % → the details go out at once (Telegram / dashboard
  "ORB win-rate rule") and the ORB is blocked `RETIRED_BY_WIN_RATE_RULE` from the next session; deleting
  `<state>/agents/orb_review.json` restores it. Note for the owner: the ORB's history test won 48.9 % of 237 trades
  (PF 1.30 — it earns through larger wins, not a high win rate), so it is likely to fail a 60 % bar even if it stays
  profitable.
- Unchanged by design: the 15-minute ORB keeps its tested HOLD_TO_CLOSE exit (opening-range stop, backstop, hard flat);
  strategy time stops and targets; the straddle's own management.

Tests: tests/unit/test_dtme.py (states, BREAK_PENDING monitor, BROKEN close / partial, REVERSED close, a 1-minute reversal
read held by an intact 5-minute structure, hard stop overrides structure, gamma confirmation, 5-minute trail at any index
level), tests/unit/test_day_context.py (VIX/19 = owner's 0.8 % → 200 pts example, gamma-scaled range, the gate incl. a wick,
missing opening bars, gamma regime, size factor), tests/unit/test_agents.py (orchestrator blocks plans before the
break). 1,188 tests pass. Every constant is a starting value (OPEN_VALUES "Day context").

## 25. Continuous learning and calibration in paper and live trading (owner 2026-12-14 02:01 / 02:07)

Owner: "keep on paper trading and instruct the trading system to keep on learning and improving and calibrating these
values in paper and live trading for improving and getting better and better every day … Not just starting values but
values required to trade strategy efficiency and improving its accuracy." The same code runs in PAPER and (when the owner
authorises it) LIVE: every learner reads outcomes, not the broker.

**The data every learner uses.** The counterfactual ledger (§23): every live candidate of every entry cycle — taken or
not — simulated forward 1 lot (ask in, bid out, costs), with the decision-time context (desk reports, market state,
regime, session, the quality verdict and now the day context: opening-range state, strategy group, gamma g and mismatch,
room ratio, every size factor). Because it includes candidates that were NOT traded, a factor's effect can be measured
without the factor censoring its own evidence. Plus each session's realised range and the closed PAPER / LIVE trades.

**What learns, every session (one bounded, evidence-gated step at most):**

| Value | Learner | Evidence rule | Bounds / step |
|---|---|---|---|
| Opening range not broken (size) | agents/learning.py | Welch z of mean net P&L/lot in vs out of the condition, ≥ 30 each; |z| ≥ 1.645 | 0.5–1.0, ±0.05 |
| Trade against the opening-range break (size) | same | same | 0.5–1.0, ±0.05 |
| Gamma mismatch floor (1 − κ) | same | same, mismatch ≥ 0.3 vs not | 0.25–1.0, ±0.05 |
| Range-room floor (T1 beyond the expected range) | same | same, room/T1 < 1 vs ≥ 1 | 0.25–1.0, ±0.05 |
| Expected-range multiplier on VIX / 19 | same | realised (H − L) ÷ (open × VIX/19 %): 8-year archive seed (`tools/learn_seed.py`) + every session; shrunk to 1 by n/(n+20) | 0.5–1.5 |
| Specialist desk weights (orderbook / options / indicators) | same | directional accuracy on closed candidates, shrunk to ½ with 30 pseudo-calls, ≥ 30 calls | prior × 0.5–1.5, renormalised, ±0.03 |
| Gamma sign conventions | engine/opt/gamma_regime.py | scored every non-overlapping 30-min window live; Wilson 95 % excludes ½, n ≥ 30 | weight |2p̂ − 1| |
| Strategy EV / statistical veto / size ×0.5–1 | agents/quality.py | hierarchical posterior, out-of-sample split (§23) | refit daily |
| Strategies agent's weight | agents/quality.py | out-of-sample Brier skill, ≥ 50 forecasts | 0–0.5 |
| Strategy × regime performance (selection ranking) | agents/perf.py / memory | n ≥ 20 per cell, shrunk n/(n+10) | refit daily |
| Meta-label P(win) and strategy × regime blocks | engine/strat/learned.py | ≥ 100 labelled trades | refit daily |

Every change is written to `<state>/agents/learned_values.json` (history with z, means and counts), sent as a
"LEARNED" alert, shown on the dashboard ("Learning"), and copied (never written back) into replays.

**Never learned automatically (owner rules):** risk limits, capital, daily / weekly / monthly loss limits, stop placement
beyond tightening, trades per day, LIVE permissions. A learned size factor never exceeds 1 (it can only reduce size
relative to the existing risk limit or restore it).

**Not yet learning (honest; data being collected):** the Structure Engine's thresholds (buffer k, BROKEN / REVERSED
confirmation levels) and per-strategy targets / time stops need each closed trade's path after the exit to score
alternative exits; the DTME already journals every exit audit (DTME_AUDIT) and the recordings hold the paths — an
exit-parameter learner on those is the next step once ≥ 30 closed trades exist.


## 26. Dashboard: option chart window and the real agent-flow diagram (owner 2026-12-14 02:28 / 03:25)

**Option prices (02:28).** The wrong paper prices came from TBT option depth books that keep stale price levels while
their quantities still update (so their age reads 0). `agents/facts.leg_quote` uses a depth book only when its mid
agrees with a fresh (≤ 10 s) socket quote or chain row within half the spread + 0.5 % (minimum ₹0.10); otherwise it
prices from the socket / chain, and a book with no fresh reference is not trusted (`depth_check` on the quote).
Checked on 7 / 8 Dec: max |booked − recorded quote| = ₹0.00 (`tools/verify_trades.py --flagged`). The stale levels
are guarded, not fixed at their source.

**Option chart window (02:28, 03:25).** Under the futures chart, a card of the same size (both 640 px rows of
`.main-grid`; the network card and lower rows moved down) lists the option contracts the system used that day
(paper / live trades, replay / simulation trades, evaluated candidates — `GET /api/options/contracts`). Selecting one
loads `GET /api/options/candles`: Fyers' own 1-minute history candles (`engine/plumbing/option_chart.py`, cached in
`<state>/option_candles/<day>/`, 30 s TTL in session; recorded-tick candles labelled RECORDED_TICKS only when Fyers
returns none), aggregated in the browser to **5-minute candles only** (open first, high max, low min, close last,
volume sum; `toFive` in `web/src/components/OptionsPanel.tsx`). Trades are drawn as numbered bubbles: green
**B n price** under the buy fill, red **S n price** over each sell (every partial-exit leg carries the same n);
n = the trade's place in the day's sequence for its source (paper / live / replay / sim), by entry time. Stop and
target are dashed lines. Fills are at ask (buy) / bid (sell); the candles plot last traded price, so a fill can sit
up to one spread away from a candle — the same as on Fyers.

**Agent diagram (03:25).** The old diagram was partly wrong: Memory → Decision does not exist (`decide()` takes no
memory), Indicators → Router does not exist (the router reads price bars), MRTIE, the selection engine, the
trade-quality model, day context and learning were missing, and the lines had no direction. It now shows every call
path, as directed arrows (`web/src/components/AgentNetwork.tsx`):

| From | To | Path in code |
|---|---|---|
| Specialists (Orderbook, Indicators, Options — never to each other) | MRTIE, Selection, Strategies, Decision, Supervisor | `mrtie.update(…reports…)`, `select(…reports…)`, Strategies payload, `decide(snap, reports, …)`, `supervisor.reports` (exit evidence, never orders) |
| MRTIE | specialists (context), Strategies, Selection | `market_state_context`, payload, `select(trend=…)` |
| Memory | specialists, Strategies, Selection | `memory_context`, payload `memory`, `select(memory=…)` + `perf_stats` |
| Day-type router | Strategies, Selection | blocks plans (`blocked = "ROUTER: …"`) before either sees them |
| Day context (VIX range, measured gamma, opening range) | Strategies, Risk, Supervisor | payload `day_context`, `_ctx_factor` sizing, `supervisor.day_ctx` exit engine |
| Selection | Strategies, Decision | payload `selection_engine`, `decide(selected=…)` |
| Strategies | Trade quality, Decision | its p_win into `quality.evaluate`, `decide(setup)` |
| Trade quality | Decision | `decide(quality=…)`; a STATISTICAL_VETO skips that choice |
| Decision → Risk → Execution → Supervisor ⇄ Execution | | approval → PAPER broker → supervisor; exits go back through Execution |
| Supervisor (closed trades, counterfactual ledger) | Learning → Decision, Day context | desk weights (`WEIGHTS`), day-context factors and the expected-range multiplier |

IT shows system health only and has no data edge. Edge styles: solid = reports / plans, dashed = context (no vote),
thick green = order path, dotted amber = learning from outcomes.

## 27. Missed sessions, the replay schedule, a structure-exit defect, and the OI analysis module (owner 2026-12-14 04:24)

### 27.1 Missed sessions 9–11 Dec and what live data recalculates
The live view computes today's levels from today's streamed bars on every closed bar (VWAP, profile, IB, swing
S/R, key levels, confluence zones, OI walls from the live chain). Everything "previous" is read **once at start**
from the database: the previous session (PDH / PDL / PDC, VWAP, POC / VAH / VAL, naked POCs, previous profile)
is the newest stored session before today; swing S/R uses the last `SR_LOOKBACK_SESSIONS` = 5 stored sessions;
the indicators prior (trailing volumes, R1 returns) uses `session_indicators`; daily ATR / VIX history use
`candles_daily`. With 9–11 Dec missing, Monday would have treated **8 Dec as "yesterday"** (wrong PDH / PDL /
PDC, gap, VWAP / POC references, ORB / day-context previous close) and the 5-session window would have been
2–8 Dec. `tools/data_gaps.py` (read-only) found, at 04:20 IST: futures 1-minute, footprint and session rows
missing 9–11 Dec; spot 1-minute and daily SPOT / VIX / FUT candles missing 7–11 Dec (no daily job writes them —
a pre-existing gap); ATM IV history last 30 Nov.

`tools/gap_repair.py` (new; existing paths only, nothing changed or deleted) ran at ~04:35 IST: futures 1-minute
1,170 bars (NIFTY26DECFUT, `ind_backfill.gap_fetch`), daily SPOT / VIX / FUT 5 rows each and spot 1-minute 1,925
bars from 5 Dec (`Runner.fill_recent`, ON CONFLICT DO NOTHING), and session rows **9, 10, 11 Dec rebuilt**
(`ind_archive.repair_pending`, the loop now shared with `tools/ob_archive.py`). Coverage after: every store
complete to 11 Dec except (a) footprint buy / sell volume 9–11 Dec — not recoverable for a day that was not
recorded (those rows are CANDLE tier: profile volume without the buy / sell split; order-book depth and intraday
option-chain snapshots for those days do not exist either) and (b) `iv_history_atm` after 30 Nov — the only job
that writes it deletes and rebuilds the whole table, so it was **not** run; the IVP / VRP gate's history is
therefore ~2 weeks short (owner decision whether to run `tools/backfill.py iv --force` outside market hours).

### 27.2 Replay schedule (as configured — unchanged)
No replay runs after a trading day. `galadriel-postsession.timer` (Mon–Fri 16:00 IST) archives the day (order
book, indicators session row, candle gap repair, calibration tables) and uploads recordings. `galadriel-review.
timer` (**Saturday and Sunday 07:13 IST**) runs `tools/weekend_review.py --days 7`: every session recorded in the
last 7 days is replayed through the current code (two at a time; a day already replayed on that commit is
skipped), graded, and the learned layers refitted. Replays write only to `learning/replays/`. The ad-hoc
`ops/agents_replays.sh` runs only when started by hand; none is running (owner 04:24: do not replay the trades
after these changes — no replay was started).

### 27.3 Structure-exit defect (fixed, e41a26b)
The 32a7e3f replay (7–8 Dec) returned 12 trades, 3 won, −₹722.70, PF 0.86, max DD ₹4,847.83 against archive
ca95096's +₹4,023.75, PF 1.64, DD ₹4,387.82 (7 Dec −₹3,608 vs −₹4,388; 8 Dec +₹2,886 vs +₹8,412). Cause: the 8 Dec
09:40:04 absorption_breakout CE, held to 10:33 for +₹7,131 before, was closed at 09:42:02 for −₹536 as
`STRUCTURE_REVERSED_5M` — two minutes after entry, before a 5-minute bar had closed — because `structure5`
read LH + LL from swings that had formed **before** the entry (a turn entry is taken against the prior structure
by design). Fix: with the position's open time, a break counts only on 5-minute bars of the entry bucket or later,
and REVERSED needs its new adverse extreme to be a swing at or after the entry bucket; a pre-entry pattern is
reported as `prior_structure_against` (context). Approved stop, premium backstop and hard-loss rules are
untouched and still come first. Not re-replayed (owner instruction); the first paper session will show it.
verify_trades on that replay: max |booked − quote| ₹0.00; 3 flags, all LIVE_SIM, as before.

### 27.4 OI / change-in-OI analysis — additive Options Desk module
**Audit of what already existed (all preserved, unchanged):** `engine/opt/desk.py` per chain refresh (3 s Prime /
6 s): basis and per-expiry reference, liquidity / sanity filters, parity ATM IV (EWMA), smile fit and IV
outliers, the aggressor-arrow flow per strike over the 15-minute OI window (`writers.classify`: ΔIV relative to
ATM, mid fallback) feeding the writer book (inventory, stress, cover rate), net writer bias, writer walls, OI
level candidates with lifecycle (`levels.py`), GEX and gamma walls (`gex.py`), max pain, PCR OI / volume and PCR
change since the open, IV walls, RR25 / BF25, straddle expected move, OI age; `engine/opt/buildup.py`: futures
price × OI buildup (15 / 60 min, day) and near-ATM chain buildup with a ΔOI-weighted lean; `agents/facts._options`
publishes these to the Options agent, whose report reaches MRTIE, selection, the Strategies agent, the Decision
engine and the Supervisor through the existing channels; the gamma regime (§24) uses the desk's chain.

**Added (engine/opt/oi_analysis.py; one new snapshot key `oi_analysis`, digest `compact()`):** per-expiry OI
snapshot history (a chain whose OIs equal the last stored state is a duplicate, counted, not stored — NSE refreshes
OI ~once a minute); per contract ΔOI and ΔOI % vs the previous snapshot, the session open, the previous session
and the 15-minute window (undefined when the base is 0 — never fabricated), premium change and %, IV change,
interval volume, session RVOL, volume / OI and |ΔOI| / volume (descriptive only), OI rate and acceleration per
minute (normalised for irregular intervals), persistence ratio / run / direction changes, distance, distance %,
moneyness and distance weight, the class (`buildup.classify`, reused) gated by OI and premium significance with
supporting / contradicting / missing evidence and a rule-based confidence, Greek-weighted ΔOI (delta, gamma, vega)
and delta-OI proxy change, theta-OI proxy, and a Taylor premium decomposition (underlying, IV, time, residual);
chain level: CE / PE OI and ΔOI totals (positive / negative), PCR OI / volume (`vol.pcr`, reused), near-ATM and
OTM PCR, PCR change vs the last snapshot and the open with attribution, PCR(ΔOI) only when both sides are
positive, top concentrations with share, share change, state (STRENGTHENING / WEAKENING / STABLE) and duration,
centroid migration (`writers.centroid`, reused) toward / away from spot, largest additions / reductions / %
changes, distance-weighted ΔOI, change distribution and spread; events: call / put short covering
(DEVELOPING / STRENGTHENING / ACCELERATING / FADING / INSUFFICIENT_EVIDENCE — futures must move the right way),
possible squeeze (rapid OI cut at a concentration + futures + RVOL; falling OI alone never), long unwinding,
possible writing (resistance / support building beyond spot), possible buying, concentration weakening; the
divergence scenarios 1–13 of the brief; cross-expiry per expiry (never summed) with possible rollover;
data-quality flags (stale, irregular, greeks missing, invalid IV, strike universe changed, expired, OI unit
unverified; local-receive timestamp — the optionchain response has none); an overall assessment
(BULLISH / BEARISH / MIXED / NEUTRAL / INSUFFICIENT_DATA) with its relation to the futures move, confirmation
requirements and the explicit unknowns (who opened / closed, participant type, hedges / spreads / rolls).

**Integration (additive):** the live view publishes the ~2 KB digest as `options.desk.oi_analysis` (the ~120 KB
contract table stays in the desk); the Options agent's facts gain `oi_analysis` and its prompt one paragraph; the
Orderbook and Indicators agents' facts gain `options_oi_context` (strikes with futures equivalents = strike +
basis, events, concentrations, divergences) with one prompt sentence each — context to confirm or contradict, not
their evidence. MRTIE, selection, the Strategies agent, the Decision engine, Risk and the Supervisor receive it only
through the Options agent's existing report: no weight, gate, veto, size or exit was added or changed. The module
runs inside a try / except: a failure publishes `{"status": "ERROR"}` and leaves every existing field as it was.

**Verification:** 24 new unit tests (the eight CE / PE classes; zero previous OI / premium / volume; missing
greeks; invalid IV; duplicate, stale and irregular snapshots; acceleration, deceleration, reversal, persistence;
per-minute normalisation; Greek exposures and OI units; PCR, attribution and the PCR(ΔOI) guard; concentration
weakening and migration; call covering with and without futures confirmation; both-sides buildup / unwinding;
put writing below spot; cross-expiry rollover; expiry-day / expired; the digest) and a regression test proving
every existing desk snapshot field is identical whether the module works or raises; full suite 1,225 passed.
Report cost ~23 ms at a full day of history (82 legs), recomputed only when a new OI snapshot is stored (~once a minute); between snapshots the cached report has its age and staleness refreshed.

**Not done yet (stated, not claimed):** outcome storage and calibration of the classifications (§17–§18 of the
brief) — the recordings keep every raw chain, so outcomes can be computed later without a new pipeline; RVOL against
comparable time-of-day history (session baseline used meanwhile); a dashboard panel. No trade replay was run.

**Historical check on real data (8 Dec recording, options desk only — no trades, no database writes;
`tools/opt_replay.py`, now also reporting the module's half-hourly digest):** 6,564 chains, status OK 6,559,
BUILDING 5 (the first minutes), ERROR 0. The assessment followed the day: 09:30 MIXED; 10:00–11:30 BULLISH
evidence (call short covering strengthening, put writing accelerating, a possible call squeeze at 10:30; futures
+37 / +39 pts over the window at 11:00 / 11:30); 12:00–14:00 BEARISH evidence after the 11:32 top (call long
unwinding, call writing strengthening, put short covering, put buying; futures −41 pts at 13:30); 14:30 BULLISH
on the late bounce; 15:00 MIXED. Event counts over the half-hour samples: possible put writing 9, possible call
buying 8, possible put buying 7, call short covering 6, call writing 5, put short covering 5, call concentration
weakening 4, put long unwinding 4, possible call squeeze 1. One rule was corrected on this evidence: divergence 13
compared the two expiries' PCR **levels** (always different) and fired in most samples; it now needs their PCR
**changes** since the open to move in opposite directions (each ≥ 0.05). These are descriptions of one day, not a
validation: the module's predictive value is unmeasured until outcomes are stored (§27.4).

## 28. Overnight 13→14 Dec (owner 05:04): IV history, expiry isolation, option chart navigation, journal, sign-in status, audit

**ATM IV history** — `tools/backfill.py rfr iv --force` at 05:05 IST (owner-approved; refused 08:45–15:45): risk-free
rate 1,992 days to 11 Dec; IV calc_version 2 rebuilt in one transaction (delete + insert): 1,923 ATM days, 5,372
strike rows, 48 Fyers requests, 23 days skipped (no synchronised bar). The first attempt failed on Fyers'
expiry-dates call (code −99) before any write; the retry succeeded. Coverage now to **7 Dec**: the job uses expired
contracts only, so days whose trade expiry is 15 Dec fill after that expiry.

**Secondary-expiry isolation (owner: the desk summary showed the next expiry for ~3 s).** The next-expiry chain
(polled every Nth cycle) ran the whole Options Desk and replaced its published snapshot — which also feeds the
strategy inputs (`asm.assemble`), the IVP / VRP gate and key levels — and mixed the two expiries inside the desk's
shared state (ATM-IV EWMA, smile and level trackers keyed by strike, expiry identity). Now `OptionsDesk.on_chain
(…, primary=False)` feeds only the OI module's cross-expiry history; the live view, opt_replay, strat_replay and
gamma_calibrate pass `primary` from the chain's role. Test: a secondary chain leaves the snapshot, IV and identity
unchanged and still reaches the OI history.

**Option chart navigation** — the futures chart's controls: drag in the plot pans time and price; wheel zooms time
around the cursor; wheel over the price axis (or shift + wheel) and dragging it scale price; dragging the time axis
scales time; double-click or ↺ resets (the home view follows new candles); crosshair with price tag and OHLC
readout. Checked in a browser (zoom, pan, readout; no errors).

**Trading journal, every day, paper and live.** Live path unchanged (supervisor → WAL → `trade_log`), but every
journal row was hard-coded `PAPER`: a LIVE fill would have been journalled as paper. Now the mode comes from the
broker that fills (`PaperBroker.mode` PAPER, `FyersLiveBroker` / `LiveBroker` LIVE; fill model PAPER_V1 or
BROKER_FILL; the book's FILL rows carry the same mode). `ops/postsession.sh` (Mon–Fri 16:00) now runs
`tools.journal_backfill` every trading day: idempotent by trade_id (same id as the supervisor's), mode from the
file, and a per-day check (closed trades in `agents_journal.jsonl` vs `trade_log` rows) — exit 2 when a day still
misses trades. Straddles (two legs) are journalled live only.

**Sign-in status.** Fyers ends every access token at 06:30 IST; the stored token was issued at 00:05, so it dies at
06:30 and cannot pass START (valid through 15:45) — that message was correct. "WAITING FOR FYERS SIGN-IN" was not:
the live view reports WAITING whenever today's recording has not started (recorder 08:50). The top bar now says
"SIGNED IN · DATA STARTS AT 08:50" (token lasts the session), "TOKEN ENDS 06:30 · SIGN IN AGAIN AFTER 06:30", or
"SIGNED IN · TOKEN ENDS 06:30 · AUTO-RENEWS 08:35" (refresh token + PIN). Auto-renewal needs the owner's FYERS_PIN
in /etc/galadriel/env (a secret: the owner adds it; the dashboard shows only whether it is present).

**Audit findings fixed (with regression tests):**
- *Trace gap:* the market-data → desk leg was not linked per trace id (the VIEW stage existed only in the
  docstring). Every traced CYCLE now carries `inputs`: newest record, view write time, order-book receive time,
  option-chain snapshot, OI-analysis time, strategy evaluation time and their ages, plus the samples
  `ingest_to_view_ms` and `view_to_agent_ms` in the latency table.
- *Lost decision:* a dequeued decision whose approval raised an exception vanished (no event, no counter) and held up
  the rest of the queue for that tick. Each decision now fails alone, is traced `NOT_SENT` with
  `PROCESSING_ERROR`, and is counted in `integrity.decisions_failed`.
- *Misread data:* the secondary-expiry snapshot (above); the journal mode (above).
- *Replay script:* its end-of-run sweep moved every other day's signals file out of the live signals folder — a
  replay finishing during or after a live session would have taken that day's real trades off the chart. It now
  sweeps only days before 2026-12-14 and never today.
- Code map: graphify, 7,475 nodes / 19,761 edges; the OI module's consumers are the desk, the live view, the agents'
  facts, opt_replay and its tests only.

Tests: 1,231 pass. Deployed 475b383 at ~05:19 IST (health 302); f9bca14 (replay script) pulled.

## 29. Owner 2026-12-14 10:13 — chart tags, option list, time stop, journal, weekly review

- **Live day findings (10:20 IST):** the agents decided 5 SHORT entries (09:25–09:40); Risk rejected all five
  (PLAN_BLOCKED_KEY_LEVEL_BEFORE_MIN_TARGET ×2, PLAN_BLOCKED_NOT_AT_KEY_LEVEL, STRIKE_NOT_PLAN_STRIKE,
  PLAN_BLOCKED_WAITING_FOR_PULLBACK_OR_BREAKOUT): **no paper order**, so the journal is correctly empty. The chart's
  bubbles were the live view's code simulation (SIM): flow_ofi_thin_book PE 26000 09:25:02→09:26:50 TARGET2,
  absorption_breakout PE 26000 09:26:52→09:27:44 BREAKEVEN_STOP, trapped_reversal PE 25900 09:37:10→09:57:10
  TIME_STOP (20 min, paid ₹117.35).
- **Tags hidden on 5-minute bars:** the first two SIM trades' four tags fall in the 09:25 five-minute bar and were
  drawn at the same spot. Tags sharing a bar now stack (18 px per tag, one stack above and one below).
- **Option list vs bubbles:** on a live day the bubbles are the live view's SIM trades, but the option list read only
  the signals file (written at the 16:00 archive) plus every evaluated candidate. The list now adds the live view's
  SIM trades for the live day and shows only candidates the decision selected (pipeline verdict ≠ NOT_SELECTED).
- **Time stop** (per strategy: `time_stop_min` in the registry, 15–40 min; `paid_premium` = entry ask + |Δ| × the
  strategy's minimum target in points): if the first target has not paid and the option bid is still below the paid
  premium after that many minutes, the trade closes as TIME_STOP. Not every trade has one; it no longer applies once
  T1 has paid; the hard flat 15:15 still applies.
- **Agent circles not blinking:** by the owner's rule of 2026-12-12 10:18 a circle blinks only when that desk is at
  fault (red) or degraded (amber) during market hours; steady green = healthy.
- **Weekly review: Saturday only** (`galadriel-review.timer` OnCalendar Sat 07:13). The learning loop (unchanged):
  every session start learns from the counterfactual ledger — mistakes (losers), correct decisions (winners) and missed
  opportunities (refused candidates that would have won), simulated 1 lot with costs — into the trade-quality model,
  strategy × regime performance, the Strategies agent's calibration, desk weights and the day-context factors; the
  Saturday review replays the week, grades every trade with mistake tags, simulates every refused setup, writes the
  lessons the agents read and files gate-relax proposals for the owner. Risk limits, capital and LIVE permissions are
  never learned.
- **Trading journal:** only Month and Year filters (default this month); every paper and live trade of that month,
  summaries side by side, never summed.

## 30. Paper trading only — no simulation (owner 2026-12-14 10:29)

The live view no longer runs the opportunity tracker's simulated trades (`LiveView.simulate` False in the live run; a
checkpoint's earlier simulated trades are cleared), writes no LIVE_SIM signals file at the close, and the dashboard
never draws or lists simulated trades (`trade_tags` returns only PAPER / LIVE trades taken or whole-system replay
trades; the option list drops SIM). The only trading is the agents' PaperBroker. Kept, because they are analysis and
learning, not trading, and are never shown as trades: replays (`live_view --check`, the Saturday review, the
whole-system agent replays) and the counterfactual ledger (each candidate simulated 1 lot forward for learning).

**Would today's simulated trades have been paper trades?** flow_ofi_thin_book PE 26000 (SIM +₹5,337, 5 lots, T2 in
1 m 48 s): the agents decided it at 09:25:45 but by Risk's approval (09:26:15) price had left the level
(PLAN_BLOCKED_NOT_AT_KEY_LEVEL) — taking it then would have been a chase. absorption_breakout PE 26000 (SIM −₹1,262)
and trapped_reversal PE 25900 (SIM −₹1,900): not selected, correctly. Counterfactual ledger, 1 lot each, the five
candidates the agents saw: missed winners +₹1,686.50 (vp_lvn_traversal +948.86 RISK_REJECT; flow_ofi +737.64), avoided
losers −₹2,198.76 (absorption −47.26, trapped_reversal −1,020.39, trend_day_momentum −1,131.11 RISK_REJECT): the
refusals saved ₹512 per lot this morning. One morning is not evidence.

**Fixed (owner 2026-12-14 10:41, "even if it touches a risk control fix it"):** `STRIKE_NOT_PLAN_STRIKE` (09:36:13). Risk re-derives the
plan at approval, ~20–30 s after the decision's snapshot; if the market moved, the delta-band strike shifts one step and
the whole trade is rejected rather than re-priced on the current plan's strike (every other risk check would still
apply). Proposed fix: approve on the re-derived plan's strike and re-size; needs the owner's approval.

**Strike re-pricing at approval (`agents/orchestrator.reprice_to_plan`).** When the plan Risk re-derives at approval is
the same strategy and side, not blocked, and its strike moved by at most one strike step (`MAX_STRIKE_SHIFT_PTS` 50),
the decision takes the current plan's strike, symbol, entry / stop / target / paid premiums, delta and expiry, and every
risk check runs on the new strike (sizing on the new premiums, quote freshness, window, loss limits, reward / risk). A
larger jump (the market ran), a blocked plan or another side is rejected as before. Traced as `REPRICED` (from / to
strike and entry) and counted `decisions_repriced`; the opportunity (strategy, side, level) and its ledger row are
unchanged. Test: one step re-priced; two steps, blocked, other side, no plan, same strike unchanged.

## 31. Trading journal table and totals; agent circles blink (owner 2026-12-14 10:56)

- **Journal:** for the selected month and year, one table per trading day (newest day first, the day's trade count and
  net P&L in its header; trades in entry order). Columns: time (IST, entry → exit), mode, option contract (NIFTY expiry
  strike CE/PE), market direction at entry (the central decision's market bias, `decision_log.scores.market_bias`),
  BUY CE / PE, entry ₹, exit ₹ (with the exit trigger), SL ₹ (the stop at entry), trailing SL ₹ (where the stop ended
  and how many moves, from the trade's event timeline; "not moved" otherwise), P&L. A row expands into its event
  timeline. **Totals card:** net P&L and won / lost / closed (and open) counts for PAPER and LIVE apart (never summed),
  for the selected month and overall since the first journalled trade (`gateway/pages.totals`).
- **Agent circles:** every circle blinks all the time (replaces the 2026-12-12 rule "blink only when wrong"); the
  colour still shows the health (green healthy, amber degraded, red fault); a browser set to reduced motion blinks
  them slower (3 s).

## 32. Entry gate, independent confirmation, synchronised market state, exit accounting (owner 2026-12-14 16:21)

**Owner report:** trades in a neutral market; trades taken because price reached a level; desks not coordinating;
exits at seemingly random prices.

**Audit of the 7 PAPER trades of 14 Dec** (`tools/trade_audit`, `tools/entry_gate_review`, journal, trace,
`decision_log`, `agent_analysis`): every trade came through ONE path — the strategy selection engine's pick decided
by `_decide_trend` (`agents/decision.py`) — none through the Strategies agent's setup.

| # | Strategy | MRTIE (day) | Specialists' bias | Desks with the trade | Strategies agent | Exit |
|---|---|---|---|---|---|---|
| 1 | flow_ofi_thin_book PE | BEARISH MODERATE | BEARISH | indicators | refused (absorption against) | TIME_STOP (rule since removed) |
| 2 | flow_ofi_thin_book PE | BEARISH MODERATE | BEARISH_WEAKENING | indicators | refused ("flow trigger expired") | BREAKEVEN_STOP |
| 3 | flow_ofi_thin_book PE | BEARISH MODERATE | BEARISH_WEAKENING | **none** | refused | STOP 0.9 min |
| 4 | vp_ib_extension PE | BEARISH MODERATE | **NEUTRAL** | orderbook, indicators | refused | STOP |
| 5 | flow_ofi_thin_book PE | BEARISH **WEAK** | **NEUTRAL** | indicators | refused | STOP |
| 6 | vp_ib_extension PE | BEARISH **WEAK** | **NEUTRAL** | indicators (same data) | refused | TARGET |
| 7 | vp_ib_extension PE | BEARISH **WEAK** | **NEUTRAL** | **none** | refused (no room) | HARD_FLAT |

Root causes (verified in code):
1. **No market-direction gate.** `decide` never read MRTIE; `_decide_trend` ignored the market bias entirely (stage 7's
   bias hysteresis only exists on the agent-setup path). The journal's "Market direction" (the specialists' bias)
   read NEUTRAL on trades 4–7.
2. **No desk confirmation required on the selection path.** `_decide_trend` accepted a weighted specialist score down
   to −0.30 — zero supporting desks passed (trades 3, 7); only the Indicators desk could contradict. The decision then
   wrote `{"condition": "trigger None", "met": True}` into its setup — a confirmation that never happened.
3. **Stale triggers.** Plans are built from strategy candidates up to `CANDIDATE_MAX_AGE_SEC` = 600 s old, although
   the live view re-evaluates every strategy every 2 s; an order-flow burst minutes old stayed a live plan while price
   sat near its level — the "level touch" entries (the Strategies agent said so: "the flow trigger has expired").
4. **Two market states per cycle.** MRTIE and selection ran at the top of the entry cycle on the PREVIOUS cycle's
   desk reports; the specialists then re-ran (7–17 s) and `decide` mixed new reports with the old selection / MRTIE.
5. **Risk approval re-checked prices, not the market.** Nothing between decision and order re-read the direction.
6. **Trace gaps:** a decision queued at the 14:29 restart vanished (SIGTERM killed the queue); the straddle path wrote
   no RISK / ORDER trace events; the DB refused `REPRICED` (kind check); `trade_audit` skipped every `DTME_AUDIT` row
   (`timestamp`, not `ts`) so exit rules never printed.

Exits (all 7 accounted for, none unauthorised): one TIME_STOP (removed at 14:23), one BREAKEVEN_STOP (stop moved to
entry at +1R, then hit), three STOPs at the plan's index invalidation (futures 3–5 pts beyond the stop at the fill —
the 2–4 s view latency), one T1 TARGET, one 15:15 HARD_FLAT. They were rule exits; they looked random because the
entries sat 16–20 index points under a defended level in a two-sided market — the stop was the level the desks
said buyers were defending. The fix is at entry. The 5-minute Structure Engine was BUILDING on every trade (closed
within 1–14 min, before a post-entry 5-minute swing existed), so the approved stop governed — as designed.

**Fixes (same components, no new agent or engine):**
- `agents/decision.py` — `overall_direction`: MRTIE day direction BULLISH/BEARISH, `confirmed`, strength ≥ MODERATE,
  report ≤ 30 s old, AND the specialists' bias confirmed the same way; otherwise `MARKET_NEUTRAL`,
  `MARKET_DIRECTION_UNAVAILABLE / _STALE / _UNCONFIRMED / _WEAK / _CONTRADICTED`. `entry_gate`: that, the plan
  unblocked, the strategy trigger ≤ 30 s old (`STRATEGY_TRIGGER_EXPIRED`), and ≥ 1 specialist with data independent
  of the strategy's (`DESK_OF_FAMILY`: order flow ↔ Orderbook, profile / price ↔ Indicators, options ↔ Options;
  `NO_INDEPENDENT_DESK_CONFIRMATION`). Stage 1b/1c of `decide`, on EVERY path (agent setup, selection, trend, ORB,
  straddle). `_decide_trend` checks all three specialists for a critical contradiction except on the trend engine's
  own plan (12 Dec rule kept). The fabricated `trigger None met` condition is gone.
- `agents/orchestrator.py` — MRTIE + selection re-run after the specialists, before the Strategies agent and
  `decide` (one market state per cycle); `_gate_at_approval` re-runs the gate on the state at risk approval for both
  order paths (single-leg and straddle); straddle RISK / ORDER trace events; `drain_queue`.
- `agents/runner.py` — SIGTERM ends the loop cleanly; queued decisions are traced `NOT_SENT
  SHUTDOWN_BEFORE_RISK_REVIEW`.
- Decision record (`decision_log.scores`): `market_direction`, `market_direction_detail` (MRTIE state + timestamp +
  age, bias), `evidence_record` (setup id, instrument, trigger age, each desk's direction / confidence / timestamp /
  age / snapshot, required vs received confirmations, contradictions), `reason_code` (also `failing_gate`). The
  journal's "Market direction" column shows the overall direction.
- `agents/supervisor.py` — `EXIT_CLASS` / `exit_class`: every `DTME_AUDIT` carries its class (unknown =
  `UNEXPLAINED`), the Structure Engine state at the exit and the stop overshoot.
- `migrations/0026` — trace kind `REPRICED`. `tools/trade_audit` reads `DTME_AUDIT`; `tools/entry_gate_review`
  re-checks a session's entries against the gate. Selection candidates carry `signal_ts` / `age_sec`.
- Existing positions are never closed by the gate.

Consequence to know: a straddle needs a two-sided market but the gate needs a confirmed direction, so straddles can
only trade in a confirmed but quiet trend (specialists' lean 0.10–0.25).

Tests: `tests/unit/test_entry_gate.py` (19); mechanics tests pin a confirmed market (`tests/unit/market_pin.py`).

## 33. MRTIE trend lifecycle (owner 2026-12-14 16:57)

**Audit (why direction was known but its history was not).** MRTIE (`agents/mrtie.py`) kept ONE piece of state across
cycles: its day direction with hysteresis. Health, strength and immediate pressure were recomputed from scratch every
cycle; nothing recorded how the direction began, which phase it had passed through, whether a breakout had been
accepted or failed, or whether a weakening had been followed by recovery or reversal. The price-only lifecycle
(`agents/trend_lifecycle.py`) has the same single-state design. The Structure Engine's 5-minute swing logic
(`engine/strat/dtme.py structure5`) was used only for open positions. `strategy_selection.regime_report` stored a market
state snapshot only when the selection changed. So the entry gate could ask "is the direction confirmed now?" but not
"is this a fresh, accepted move or the fourth leg of an exhausted one, or a breakout that just failed?".

**Built (inside MRTIE — no new engine; `agents/mrtie_lifecycle.py`, owned by `MRTIE.lifecycle`).** A deterministic
state machine stepped on every newly closed 5-minute bar, with the Structure Engine's own primitives and parameters
(`confirmed_swings`, pivot 2, buffer 0.3·ATR5, displacement 1·ATR5, 2 probes) and MRTIE's fused families as the desk
evidence (ORDER_FLOW and OPTIONS are the non-price confirmations; MRTIE's CONFIRM 0.15 / CONFLICT 0.30). Phases and
transition rules are in the module docstring: SIDEWAYS → {DIR}_TRANSITION → {DIR}_DEVELOPING / FAILED_BREAKOUT(DOWN) →
{DIR}_ESTABLISHED → {DIR}_CONTINUATION → {DIR}_WEAKENING → {DIR}_EXHAUSTION → {OPP}_REVERSAL_DEVELOPING →
{OPP}_REVERSAL_CONFIRMED (new lifecycle id) or FAILED_REVERSAL (back to {DIR}_WEAKENING) → RETURN_TO_CONSOLIDATION →
SIDEWAYS. A close through the protective swing WITHOUT order-flow / options against it is WEAKENING (a pullback), never
a reversal; one lower high never changes the direction. Output (`market_state.lifecycle`): current / previous phase,
lifecycle id and start, phase start and duration, maturity (EARLY / DEVELOPING / ESTABLISHED / MATURE at ≥ 3 accepted
legs / WEAKENING / EXHAUSTED), legs, continuation and failed-continuation counts, last pullback share, transition status
/ reason / trigger / confidence (marked uncalibrated), confirmed vs developing vs previous confirmed direction, reversal /
fakeout / continuation status, supporting and contradicting desks with values, structural levels, 15-minute context
(WITH / AGAINST / MIXED), 1-minute relation, data timestamp and age, last transition time, the transition history.

**Persistence.** Every TRANSITION, SWING (HH / LH / HL / LL), SWEEP, FAILED_CONTINUATION, CONTINUATION_LEG and the later
VALIDATION of each transition (VALIDATED / INVALIDATED / FAKEOUT) is an event `lifecycle_id:seq` → local append-only
file `agents/mrtie_lifecycle/<day>.jsonl` and `galadriel.mrtie_lifecycle_events` (migration 0027, append-only, duplicate
keys ignored by the WAL writer). A TRANSITION carries the full state after it; after a restart the orchestrator rebuilds
the day's lifecycle from the file (`LifecycleTracker.load`). Bars at or before the last evaluated bar are ignored
(duplicates / out-of-order data cannot move the state).

**Trading integration.** The §32 gate is unchanged (MRTIE + desks confirmed, MODERATE+, ≤ 30 s, trigger current,
independent desk) and gains `lifecycle_eligibility`: no new entry while UNDETERMINED / SIDEWAYS / RETURN_TO_CONSOLIDATION,
in an unaccepted TRANSITION, after a FAILED breakout, while a REVERSAL is DEVELOPING, in EXHAUSTION (late entry), or
against the lifecycle's direction; WEAKENING, a MATURE trend or 15-minute structure against need two independent desks.
It runs at decision and again at risk approval. The lifecycle never generates an order. Also new: after a trade ends
because its thesis failed (STOP / INVALIDATED / backstop / structure exit), the same side needs a lifecycle transition
recorded after that exit (`SAME_SIDE_THESIS_FAILED_NO_NEW_STRUCTURE`) — the 14 Dec repeat entries on one resistance.
The Strategies agent (prompt rule 8) and the three desks (`market_state_context`) receive the lifecycle; the dashboard
shows it under the day trend.

**Not built (conflict with a standing owner rule, reported).** The brief lists BOS, CHoCH / MSS, FVG and order blocks.
Owner rule 2026-12-12 20:45: "Do not build or use SMC concepts". The lifecycle uses classical swing structure (HH / HL /
LH / LL, a close through a confirmed swing, displacement in ATR, acceptance) and liquidity sweeps of a range edge (already
used by the book setups) instead. Waiting for the owner's decision.

**Validation.** `tools/lifecycle_backtest.py` (train 2019–2022, test 2023-01 … 2026-12-08; price + bulk-classified delta,
no options / book history): forward 30-minute move by phase, accepted vs failed breakouts, delay to ESTABLISHED and the
share of the move already made, false-reversal rate, move after a confirmed reversal, forward move by legs (MATURE_LEGS),
allowed vs refused by the gate, direction changes per day. Run pending (see the owner report). Unit tests:
`tests/unit/test_mrtie_lifecycle.py` (10: sideways → transition → developing → established → continuation; failed
breakout → return to sideways; breakout against order flow not accepted; price-only break = weakening then recovery;
bullish → bearish reversal developing → confirmed with a new lifecycle; bearish mirror and failed breakdown; sweep;
duplicate / out-of-order bars and rebuild from events; the gate; same-side re-entry). 1,263 tests pass.

## 34. BOS, CHoCH / MSS, FVG and order blocks; weekly review fix (owner 2026-12-14 17:19)

Owner: "Use BOS, CHoCH/MSS, FVG and order blocks where ever required by any agent along with other existing concepts"
(replaces the 2026-12-12 20:45 rule against them). `engine/ind/smc.py`, on closed 5-minute bars with the Structure
Engine's pivot (2 bars each side) and no look-ahead (a break counts only after its swing is confirmed): BOS = a close
through the latest swing in the structural trend's direction; CHoCH = the first close through a swing against it; MSS =
a CHoCH with displacement (≥ 1 ATR5 beyond the swing, or a fair value gap ≥ the 0.3 × ATR5 buffer left by the break);
FVG = three-bar gap, OPEN / MITIGATED / FILLED; order blocks = the existing `engine.ind.anchors.order_blocks`.

Where they are used:
- MRTIE trend lifecycle: a range break that is a BOS / CHoCH with displacement is accepted at once (DEVELOPING); a
  protective-swing break with order flow / options against is labelled CHOCH or MSS (REVERSAL_DEVELOPING); an MSS in
  the new direction after the break confirms a reversal (with order flow / options agreeing) like LH + LL does; an
  accepted continuation is a BOS. Every BOS / CHOCH / FVG / ORDER_BLOCK is a lifecycle event (migration 0028);
  `lifecycle.smc` reports the trend, last BOS / CHoCH / MSS, open FVGs, valid order blocks and `price_in`.
- Indicators and Orderbook desks receive `market_structure_smc`; the Strategies agent reads `lifecycle.smc` (prompt
  rule 8): a pullback into a with-trend FVG / order block is a continuation location; a CHoCH against the trend is a
  warning, an MSS a stronger one; none is a trade by itself.
- Dashboard: one structure line in the trend-lifecycle block.

Weekly review: `galadriel-review.service` ran two live-view replays in parallel; on 13 Dec the 7 Dec replay was killed
(rc −9, out of memory) and the service failed, so that week's grading / learning did not complete. Now `--parallel 1`,
timeout 10 h. Tests: `tests/unit/test_smc.py` (4); 1,267 pass.

## 35. Goal, what stands between the system and it, and the fast-decision design (owner 2026-12-14 17:30)

**Goal.** An AI-agentic, end-to-end options-BUYING system for Nifty: every desk analyses its data continuously; code
turns their evidence into a decision only where a measured edge, the market's direction / lifecycle and the risk
rules agree; it buys CE / PE, manages the position on structure and exits; it learns from every candidate (traded or
not); it is profitable after costs, theta and slippage. Options buying is a positive-skew, low-hit-rate business:
profit comes from being in strong directional moves early, with small losses when wrong — the opposite of entering
late, mid-range or on stale signals.

**What stands in the way (evidence from 7, 8 and 14 Dec, the audits and the code):**

| # | Hurdle | Evidence | Status |
|---|---|---|---|
| 1 | Entries without a direction or desk support | 14 Dec: 6 of 7 trades fail the §32 gate | Fixed §32 |
| 2 | No memory of how the trend developed (late / failed-breakout entries) | §33 audit | Fixed §33–§34 |
| 3 | **A model call between the trigger and the order** | 14 Dec entry cycle 20–36 s (specialists 10 s p50, Strategies agent 11.5 s); 7 of 19 decisions re-priced; flow triggers expired | **Fixed here** |
| 4 | Same thesis re-entered after a stop | 4 PE entries in 55 min on one resistance | Fixed §33 |
| 5 | Weekly learning not running | review killed by OOM 13 Dec | Fixed §34 |
| 6 | Strategy edge not proven except the 15-minute ORB (test PF 1.30); trend engine test PF 0.86 | §16–§18 | Not a code fix: the counterfactual ledger measures every candidate; the EV model vetoes a proven loser; needs sessions |
| 7 | Exit fills 3–5 index points past the stop (2–4 s data path to the agents) | 14 Dec DTME_AUDIT | Open (needs a direct price feed to the code loop) |
| 8 | Holding long options without a time limit (theta) | time stop removed 14 Dec 14:23 by the owner | Owner decision; measured in the ledger |

**Fast decisions (hurdle 3).** Before: an entry cycle re-ran the three specialists (Haiku) and then the Strategies agent
(Opus) on the cycle's snapshot and only then decided — 20–36 s. Now:
- The desks analyse continuously in the background (`brief_every_sec` 60 s, at most every 30 s on a material change;
  one run per desk at a time; reports valid `report_ttl_sec` 90 s). Stage 1 of the decision accepts a SUCCESS report
  inside its validity (no longer the same snapshot); each report's age is in the evidence record. Only a missing /
  failed / expired desk is re-run and waited for.
- MRTIE and the selection engine re-run on the latest reports at the decision; the gate (§32–§33) runs at the decision
  and again at risk approval on that moment's state.
- The Strategies agent advises in the background (at most every `strategies_min_gap_sec` 120 s, capped by
  `exec_max_calls_day`); the decision uses its latest answer while it is current (`setup_ttl_sec` 180 s), else none —
  the code paths (selection, trend, ORB) decide without it; the agent-setup path (incl. the straddle) uses it when
  current. `strategies_sync` = the old synchronous behaviour (tests / replays).
- Entry decisions are code only, so `entry_cycle_min_gap_sec` 45 → 5 s; MAX_CYCLES_DAY no longer blocks trading (the
  cap applies to the Opus calls).
- Cost: desks ~3 × 375–750 Haiku calls a day (~$4–7) + Opus ≤ ~190 (~$8) — under the $25 / day budget, which the gate
  still enforces.
Tests: `tests/unit/test_fast_decisions.py` (the decision does not wait for a 5-s Strategies answer; valid reports are
reused; a stale answer is not used); 1,269 pass.

## 36. Strategy tester, ORB own gate, and the fast trend read (owner 2026-12-15)

**ORB (07:09).** The ORB keeps its own tested direction check (agents/orb.py, direction ≥ ±0.25): it is exempt from
the MRTIE market-direction gate, the lifecycle eligibility and the independent-desk rule, at decision and at
approval; its blocked state, desk check, statistical veto and risk approval are unchanged. Deployed 208e2b1.

**Strategy tester (07:46).** Per-strategy paper ledgers (agents/strategy_ledgers.py), the options view scored as a
direction call every minute (agents/options_score.py), the edge lab (tools/edge_lab.py, nightly 16:30–08:30 at idle
priority), the keep / eliminate rules and 0–10 meter (agents/strategy_rating.py, docs/STRATEGY_TESTER.md), the
Strategy tester tab. Paper trading until the 2027-04-15 review. Deployed d322b2e (migration 0029).

**Trend read (10:40 / 10:56: "the trading system identifies trend very late … implement the proposed fix").**
Diagnosis and plan: claude/TREND_DETECTION_REVIEW.md. agents/trend_read.py (owned by MRTIE, published as
``market_state.trend_read``):
1. day prior at the first bar (the futures open = the F&O pre-open auction price since 8 Dec 2025): open location
   against yesterday's value area / range, gap, previous close location, 5-/20-day trend, value migration →
   P(UP / BALANCE / DOWN);
2. opening read: Dalton open type at 15 and 30 minutes, initial-balance class at 60, high relative opening volume —
   each applied once as a likelihood ratio;
3. a three-state sticky HMM {UP, BALANCE, DOWN} on every closed 1-minute bar (forward algorithm = Bayesian online
   change-point detection with three drift levels; Student-t emissions on an EWMA volatility scale, so one big bar
   does not flip it);
4. the move measured from its own origin (the extreme since the opposite phase began): extension, anchored VWAP,
   persistence, efficiency — not from 09:15;
5. BOS / CHoCH on 3-minute bars inside the move;
6. trend age: extension ≥ 1 ATR, ≥ 3 legs or ≥ 150 min → LATE (no new with-trend entry).
Gate: ``Settings.trend_gate`` RECORD (default; the read is computed, shown on the dashboard and logged in every
decision's ``market_direction_detail``, the gate unchanged) or ACTIVE (agents/decision.py ``_trend_read_direction``:
UP / DOWN at P ≥ 0.65 trade, BALANCE / UNCLEAR / LATE refuse; the slow lifecycle phases no longer block, a failed
breakout / developing reversal / exhaustion still do; an entry must be on the read's side). Calibration and the
proof before ACTIVE: tools/trend_read_fit.py (fit on 2019–2022 only; CONFIRM 2023–2024 and FINAL 2025–today must
show an earlier first call with a hit rate no worse than the current backbone's − 0.02; --write refuses otherwise).
Step 0 (the current lag): tools/trend_lag_probe.py. Tests: tests/unit/test_trend_read.py, test_trend_read_fit.py,
test_entry_gate.py (ACTIVE / RECORD).

**Option chain and order flow in the trend read (11:25: "should we use live options chain overall analysis of full
options chain throughout the day … Should we leave orderflow out?").** Both are used (agents/trend_evidence.py):
* CHAIN SCORE from the Options desk's full-chain OI analysis (every strike of the trade expiry): put vs call OI added
  since the open, PCR change since the open, the 15-minute positioning lean, the call / put OI walls' shift, the
  analysis' overall assessment, net writer bias and the 15-minute futures OI buildup. It is also a new MRTIE OPTIONS
  item ("full option chain since the open"), so the fusion, the lifecycle and the per-strategy ledgers' options-agreed
  flag see it too.
* FLOW SCORE from the Orderbook desk: OFI, delta share, the 60-second executed flow imbalance, the CVD slope.
Each enters the trend filter as a Gaussian likelihood tempered by an EARNED weight κ: 0.25 until 10 sessions are
scored, then κ = clip((hit₁₅ − 0.5) / 0.08, 0, 1) × n / (n + 20) from its own 15-minute hit rate, measured every minute
(galadriel.options_call_scores features chain_score / flow_score) and loaded at session start. A stream no better
than a coin goes to weight 0. Agents see the read in market_state_context / market_state.trend_read (strategist rule
7b). Dashboard: the trend-read block shows both streams with their weights; the Strategy tester's options card shows
their measured hit rates. Tests: tests/unit/test_trend_evidence.py.

**Trend read labels do not flicker (11:43: "Fix the DOWN ↔ UNCLEAR weakness").** The label is evaluated once per
closed 1-minute bar (identical live, after a restart and in history) with three guards (agents/trend_read.py
``_label``): bands — a trend is entered at P ≥ 0.65 and kept until below 0.50 (balance 0.60 / 0.50); minimum hold —
UP / DOWN / BALANCE are held ≥ 5 minutes unless another trend reaches 0.80; exit confirmation — a committed label falls
to UNCLEAR only after 3 consecutive weaker minutes. On 41 synthetic "down 35 minutes, then flat" sessions every
committed label held ≥ 5 minutes and no label flickered minute by minute (one session showed one 2-minute UNCLEAR
blip between two UP runs). The thresholds are refitted / checked by tools/trend_read_fit.py like the rest.

## 37. The support / resistance level map (owner 2026-12-15 13:17 / 13:26)

Owner: the S/R levels kept changing in the live market. Causes (research: claude/SR_LEVELS_REVIEW.md): the zones were
rebuilt from scratch on every refresh from inputs that move by construction (today's high / low, developing profile,
anchored VWAPs, the single highest-OI strike above / below the CURRENT spot), greedily re-clustered, re-ranked by live
order flow and re-labelled by the last price.

engine/ind/level_map.py replaces them as the ONE source of truth: the live view keeps a ``LevelMap`` per session and
publishes ``sr_zones`` (the chart and the agents), ``key_levels`` (the same 3 + 3: facts, trade plans' room to the next
level) and ``trade_levels`` (every live level within one mean daily range: the plans' "at a key level") from it, plus
``level_map`` (live / retired counts and the options walls). An archived session's map is rebuilt bar by bar
(gateway/app.py, ``replay_map``).

* PRE tier, built once at the first bar and frozen: key_levels.candidates without any TODAY-developing source
  (today high / low / POC / VAH / VAL / HVN, IB, anchored VWAPs), the previous day's floor pivots (never a level alone)
  and round numbers (100s at weight 1, 500s at 1.5; a bare 100 is not a level alone), clustered once.
* OPEN tier: the dominant call / put OI strike of the front expiry at the first chain (dominance ≥ 1.3× the median of
  its ±2 neighbours; an adjacent strike with ≥ 70 % of its OI widens the band), at the basis of that moment.
* EVENT tier, frozen at creation: opening range (09:30), IB (10:15), proven rejection swings (a 1-minute swing extreme
  of ±5 bars followed by ≥ 1.5 ATR away), a migrated OI wall (a new leader for ≥ 15 minutes). An event inside an
  existing band joins that level (score, sources) — never moves it; a repeated rejection there is a hold.
* State per level: UNTESTED → TESTED (n) → HELD (left by ≥ 0.5 ATR on its side, or a failed break of ≥ 2 closes) /
  BREAKING (a close beyond) → 10 consecutive closes beyond = acceptance: the role flips (FLIPPED, −0.5 score); a
  third flip retires it. One hold per test, +0.5 score each up to +2.
* OI walls: DEFENDED / ABANDONED from the wall strike's OI change while futures trade within 50 pts of it (+5 % /
  −10 %); MIGRATED after 15 minutes of a new leader (the old wall's level −1.0 score).
* Live order flow (sr_zones._orderflow: absorption on executed volume, replenishing rows, failed break, exhaustion)
  is recorded as each test's confirmation; it no longer ranks levels.
* Score stays on key_levels' scale (Σ weights) so ``WALL_MIN_SCORE`` and every reader keep their meaning; Strong ≥ 7,
  Medium ≥ 4. All weights are research priors — plan step 6 (measure touch → reversal vs break against random
  levels on the 8-year history, walls on the recorded chain) is still to do; multi-day carry of flipped levels too.

Who uses the map (owner 2026-12-15 13:50: every strategy except the ORB and those with their own built-in references):
the strategy inputs (engine/strat/derived.py: ``level_retest``, ``trap_confluence`` "key_level", the trend-pullback
zone, ``exhaustion_at_level``) receive the map's live levels (``trade_levels``) from the live view; the code plans'
at-key-level and room-to-next-level checks read ``trade_levels`` / ``key_levels``; so the main PAPER book, the
per-strategy paper ledgers and the replays all use it. Own references stay their own: ORB range, VAH / VAL / POC /
naked POC / LVN / unfinished auctions, IB, session high / low, surge bar, OI-wall break / writer wall (Options desk
levels), swept pools. The edge lab's history strategies all use own references; the level strategies above need
order flow that history lacks and are measured live in the ledgers.
