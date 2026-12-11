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

## 6. Not built (honest list; see §8 of the status at the bottom)

* LIVE broker path (Fyers orders, broker-side SL orders, real reconciliation): LIVE stays locked; the
  Broker interface has a PAPER implementation only.
* Options-buying hedges (long straddle / strangle, protective opposite leg): needs two-leg sizing in risk and
  the book — not built.
* Agent-performance weights calibration: rows are recorded; weights are NOT refitted automatically (brief:
  only with enough out-of-sample evidence).
