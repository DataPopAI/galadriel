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

* LIVE trading is not built (broker-side stop orders, Fyers order / position reconciliation); PAPER only.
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
code: results below when they finish.
