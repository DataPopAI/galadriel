# Galadriel — build and deployment plan

**What this is:** the order in which the system is built, tested and deployed, broken into
phases, each with numbered steps, what it produces, and the **exit gate** that must pass before
the next phase relies on it. Every step points at the spec section that defines it; **the desk
prompts are the specification, this file is only the order** (MASTER_PROMPT_NOTES M1, M26).

**Stack** (M35): Hostinger KVM 2 Mumbai · Ubuntu 24.04 · `trade.blemai.app` · Caddy · Python
3.12 + `fyers-apiv3==3.1.17` (pinned, M14) · FastAPI · Supabase Postgres + pgvector (Mumbai) ·
React + TypeScript + Vite with vendored `openalgo-charts` (M15) and the apple-design-skill look ·
Telegram Bot API · grok-4.7.

**Rules that hold in every phase**
1. **No LLM computes anything** (M26). Every formula is a tested function.
2. **No simulated data** anywhere, including tests that run the UI (M11). Tests replay recorded real sessions.
3. **Every function ships with its acceptance tests and golden values** (desk prompt test sections, FUNCTION_CATALOG, M32–M34).
4. **A concept with no threshold stops the build as `SPEC_GAP`** — never an invented number (M26.4).
5. **PAPER only until Phase 13.** `send_order()` returns before any broker call (Execution §6.2B.7.4).
6. **Deploy only outside 09:00–15:45 IST.**

```
Phase 0  Accounts & server ──┐
Phase 1  Repo & config ──────┤
Phase 2  Database ───────────┤
Phase 3  Core maths ─────────┼─► Phase 4  Engine plumbing + RECORDER ──► (recording starts; runs daily from here on)
                             │         │
                             │         ├─► Phase 5  History & offline tests (M3)
                             │         ├─► Phase 6  Orderbook → 7 Indicators → 8 Options
                             │         │               └─► 9 Strategies + triggers → 10 Execution + Risk
                             │         ├─► Phase 11 Gateway, web app, Telegram
                             │         └─► Phase 12 Memory + agent layer
                             └──────────────────────► Phase 13 Deploy → PAPER on VPS → LIVE
```

**Why the recorder comes so early:** the footprint, true CVD and order-book history cannot be
rebuilt later from candles (Execution §6.2B.1.3). Every session not recorded is lost for good, so
recording starts as soon as the feed works and runs every day while the rest is built.

---

## Phase 0 — Accounts, server and domain (owner + builder)

| # | Step | Detail |
|---|---|---|
| 0.1 | Buy Hostinger **KVM 2**, data centre **India – Mumbai**, OS **Ubuntu 24.04 LTS** | Location cannot change without reinstalling. Note the **dedicated IPv4** from hPanel |
| 0.2 | DNS for `blemai.app` | A-record `trade` → VPS IPv4. (Optional AAAA for IPv6.) Wait for propagation |
| 0.3 | Harden the server | New sudo user; SSH **key-only**, root login and password auth off; `ufw` allow 22, 80, 443 only; `unattended-upgrades`; `fail2ban`; timezone `Asia/Kolkata`; **chrony** enabled and synced |
| 0.4 | Install base | Python 3.12, `uv` (or venv + pip), Node LTS (build only), Caddy, git |
| 0.5 | Supabase | New project, region **Mumbai (ap-south-1)**; enable `pgvector`; note the direct Postgres connection string. Free tier for development; **Pro before LIVE** (free projects pause when idle and are storage-capped) |
| 0.6 | Fyers apps | **PROD**: primary IP = VPS IPv4, redirect `https://trade.blemai.app/fyers/callback`, no webhook. **DEV**: redirect `http://127.0.0.1:5000/fyers/callback` (or the Fyers hosted page), primary IP = VPS IPv4 (it never places orders). Note both App IDs and secrets (TELEGRAM_SPEC §0.1) |
| 0.7 | xAI | API key; confirm grok-4.7 access, Batch API, and whether an embedding model is offered (M35) |
| 0.8 | Telegram | @BotFather `/newbot`; `/setjoingroups` disable; `/setprivacy` enable; keep the token (TELEGRAM_SPEC §6) |
| 0.9 | GitHub | Repo `galadriel` (public for now, owner decision; no secrets in it); branch protection on `main` (no force push, no deletion — enforceable because the repo is public; a private personal repo would need a paid Team/Enterprise organisation); deploy key (read-only) for the VPS. CI and pre-commit guard every push |
| 0.10 | Secrets | `/etc/galadriel/env` on the VPS, mode 600, owner `galadriel`: Fyers PROD id/secret, xAI key, Telegram token, Supabase DSN, dashboard login secret. Local `.env` for DEV, git-ignored |

**Exit gate:** `https://trade.blemai.app` serves a Caddy placeholder over valid HTTPS; `chronyc tracking` shows sync; SSH by password is refused.

---

## Phase 1 — Repository, configuration and test harness

| # | Step | Detail |
|---|---|---|
| 1.1 | Repo layout | `engine/` (desks: `core ob ind opt exe risk strat mem pre`, plus `plumbing/`), `gateway/` (FastAPI, Telegram), `web/` (React), `shared/` (schemas, enums), `migrations/`, `ops/` (systemd, Caddyfile, deploy script), `tests/` (unit, golden, replay, chaos), `spec/` (copy of the project specs, read-only) |
| 1.2 | Tooling | Ruff, mypy (strict on `engine/`), pytest, pre-commit; ESLint + TypeScript strict for `web/` |
| 1.3 | Config loader | One typed config (pydantic) holding **every constant from the desk prompts' configuration sections**, with source section in a comment. Startup checks: every `_PCT` in [0, 1] (FUNCTION_CATALOG §13); weight vectors sum to 1 within 1e-9; no constant defined twice; config hash computed |
| 1.4 | Lint rules that enforce the spec | Fail the build on: Python `and`/`or` over nullable gate values (use `kleene_*`, SYSTEM_ARCHITECTURE §3.B.3a); any `on_null: PASS`; any import of the broker SDK outside `exe.send_order` and `plumbing`; any LLM client import in `engine/` |
| 1.5 | CI | GitHub Actions: lint, type-check, unit + golden tests on every push |

**Exit gate:** CI green on an empty skeleton; config loads and the startup checks reject a deliberately wrong `_PCT` value.

---

## Phase 2 — Database

| # | Step | Detail |
|---|---|---|
| 2.1 | Migrations tool | Plain SQL migrations, numbered, applied by a script; never edited after applying |
| 2.2 | Trading tables | `trade_log` and `trade_reasons` **partitioned by mode** with the immutable-mode trigger; `trade_events`; `decision_log`; `session_log` keyed `(session_date, mode)`; `mistake_log`; `mode_switch_log` (Memory §4.5–4.5A) |
| 2.3 | System tables | `nodes` (state transitions only, SYSTEM_ARCHITECTURE §3.A.1); `terminal_log`; `llm_call_log`; `telegram_outbox`, `telegram_command_log`; `api_budget_log`; `preparation_report` |
| 2.4 | Market archive | 1-minute candles (futures, spot, VIX), footprint grid per 1-min bar, extreme-tick cells, option-chain snapshots, IV history (ATM 756 d, ATM±5 252 d), session profiles, naked POCs, unfinished auctions, cluster zones — each row with `calc_version`, `lot_size`, `SESSION_TYPE` (Indicators §8, Options §2.6, Memory §10.B) |
| 2.5 | Strategy tables | `strategy_registry` (from `strategy_registry.yaml`), `N_TRIALS` ledger, catalogue tables, partition access log (Strategies §4–7) |
| 2.6 | Memory tables | `memory_docs`, `memory_chunks` with HNSW index; vector dimension = the chosen embedding model (Memory §1.1) |
| 2.7 | Access | Engine and gateway use separate Postgres roles; the browser **never** holds a Supabase key — all reads go through the gateway |

**Exit gate:** migrations apply cleanly to an empty project; the mode trigger rejects an update of `mode`.

---

## Phase 3 — Core maths (T0)

| # | Step | Detail |
|---|---|---|
| 3.1 | Implement FUNCTION_CATALOG §1 | `safe_div`, `percentile_rank`, `robust_z`, `ewma`, `ols_slope`, `weighted_geo_mean`, Black-76 price/greeks, `implied_vol` (Brent), `theta_per_min`, `tick_align`, `spread_frac`, `bootstrap_ci` (seeded), `benjamini_hochberg`, `expected_max_sharpe`, `deflated_sharpe`, `shrink`, `kleene_and/or/not`, `at_least_k_of` |
| 3.2 | Golden tests | Values from the specs, e.g. `expected_max_sharpe(28)` = 2.045, BH threshold at 28 = 0.00357, barrier-touch 8 pts @ IV 12% 15 min = 83% (Execution §8.5B.1), Kleene truth tables |

**Exit gate:** 100% of §1 functions tested; no function returns 0 or NaN where the spec says null.

---

## Phase 4 — Engine plumbing and the recorder (FUNCTION_CATALOG §5.9)

| # | Step | Detail |
|---|---|---|
| 4.1 | Fyers auth | Login flow via the redirect URL; token exchange server-side; token stored encrypted; validity check; daily 2FA; `auth_check()` |
| 4.2 | `api_budget()` + `rate_limit_guard()` | Token buckets at 80% of the Fyers plan limits (Data 5/s, 50/min, 5,000/day on Standard); priority exits › entries › chain › quotes › history; halve on first `-429` (Options §2.4) |
| 4.3 | `feed_supervisor()` | `FyersTbtSocket` (50-level depth), data socket (futures, spot, VIX, traded strikes), order socket; reconnect with backoff, resubscribe, `BOOK_RESYNC_PENDING`, gap marking |
| 4.4 | **Raw recorder** | Append every raw depth/print/quote message with exchange and local timestamps to compressed daily files on the VPS (zstd) + an index; nightly upload of the day's file to object storage or a Supabase bucket. **This is the replay source for every later test** |
| 4.5 | Node registry, DAG, event bus | In-memory nodes, `depends_on` enforced (a function never runs without its inputs), one family per node, DAG validated at deploy and START, bounded queues with drop-oldest and drop counters (SYSTEM_ARCHITECTURE §2–3.B) |
| 4.6 | Desk exception boundary | A desk exception marks it `DEGRADED`, never reaches the feed (§3.B.4) |
| 4.7 | WAL + writer | Synchronous local write-ahead file for P2 records; separate writer process flushes to Supabase; replay on restart (§3.C.2) |
| 4.8 | `clock_sync_check()`, `loop_budget_monitor()`, `heartbeat_monitor()` | Thresholds from M33.6 and Execution §6.2B.6 |
| 4.9 | Replay harness | Feeds a recorded day through the same engine entry points at 1× or N× speed. **Determinism test:** two replays → identical node transitions and decisions |
| 4.10 | Readiness ladder + `session_control()` + `prepare_session()` skeleton | BOOT → PREPARING → READY → ACCUMULATING; the 16 START steps as stubs that report status (Execution §6.2B.1.1) |

**Exit gate:** on the VPS, a full live session is recorded end-to-end with zero gaps (or gaps marked), replay of it is deterministic, and the API budget never exceeds 80% of any limit. **From here, recording runs every trading day.**

---

## Phase 5 — History, archive and the free falsification tests

| # | Step | Detail |
|---|---|---|
| 5.1 | Historical Desk client | One owner of all history requests: pagination, `-429` backoff, `MAX_HISTORY_REQUESTS_PER_DAY`, watermarks, holiday calendar (Indicators §7–8) |
| 5.2 | Backfill | 1-min futures/spot candles (3 y), daily VIX (252 d+), **IV via the expired-contracts API** (test `include_greeks` returns IV first — Options V10), symbol master and lot-size history |
| 5.3 | Archive derivations | Prior-session profiles, VWAPs, naked POCs, ER percentiles by time of day, ATR tables, move populations (`u9`), trend LR curve and hazard table (Execution §15.5, §15.7) |
| 5.4 | Verify assumptions | Options V1–V11 (lot size, expiry weekday, IV unit, OI unit, greeks source), `FP_IDENTITY` logic, Orderbook A-items; write each result into `ASSUMPTIONS_TO_VERIFY` |
| 5.5 | **Run the M3 retrospective tests** | All registry entries testable from stored data, including the gamma sign test; record each result in writing; drop weights that show no separation **before** paper trading |

**Exit gate:** archive complete with `calc_version`; every M3 test has a written result; every V-item resolved or explicitly open.

---

## Phase 6 — Orderbook Desk (`ob`, FUNCTION_CATALOG §2)

Book rebuild → aggressor classification + `cq_joint` → CVD family → imbalances, OFI → footprint
grid + extreme ticks → detectors (unfinished auction, bar-delta divergence, delta flip, POC
migration) → development states → bubbles/clusters → trap zones → magnets → big tags, iceberg,
slices, sweeps, absorption → `hard_dq_flags` → `publish_snapshot` → `terminal_emit` events.

**Exit gate:** Orderbook §16 tests pass on replayed sessions, including test 12 (every detector firing produces only features, never an order); snapshot age < `PUBLISH_MS` under the fastest recorded session at 10×.

## Phase 7 — Indicators Desk (`ind`, §3)

VWAP (centred accumulation) and bands → session/rolling profiles, POC/VA/HVN-LVN → shape
classifier → maturity → naked POCs → ER and percentiles → `auction_state`, opening type, early
auction state → maturity register → closing-hour table and morning-digest inputs → the six
`must_be_built` fields (`ib_range`, `r1_return`, `jump_stat`, …).

**Exit gate:** Indicators acceptance tests; VWAP reconciles against Fyers `atp` within the WARN band on recorded sessions.

## Phase 8 — Options Desk (`opt`, §4)

Chain poll under `api_budget` (6 s Standard) → `underlying_ref` per expiry and basis → filters
(liquidity, sanity, smile) → OI walls, concentration, buildup → GEX under three conventions →
level strength, lifecycle, `break_confirm`, consolidation → IV/RV/VRP/IVP/EM → ADX(14, 1m), ATR →
sideways and pinned detectors → strike selection (delta band, theta, breakeven, six-term score,
affordability) → ten-gate `trade_gate` → per-lot economics and cost model → templated why/risks.

**Exit gate:** Options §13 tests; the expiry-day fixtures (§2.3A.1: ATM, arbitrage filter, gamma peak) pass.

## Phase 9 — Strategies Desk and the trigger layer (§7, §5.8)

| # | Step | Detail |
|---|---|---|
| 9.1 | Registry loader | Load YAML; `assert_auction_relation_declared()`; register trials count 28 |
| 9.2 | `ready_list()` | Eligibility (AND), LCB ranking, 60 s cadence, ineligible summary |
| 9.3 | Triggers | One `trigger_*()` per entry-capable strategy and book setup; `candidates()`; `conflicting_triggers()`; `exclusion_guard()`; `size_modifiers()`; `strategy_exit_plan()`; `time_stop()` (Execution §3.A.1c) |
| 9.4 | Offline statistics | Walk-forward, BCa bootstrap, BH, DSR, shrinkage, process grade, LCB, `ecs_calibration_test`, `registry_drift` |

**Exit gate:** each trigger has a golden test from its registry entry; replaying recorded sessions produces candidates that match hand-checked examples.

## Phase 10 — Execution and Risk (`exe`, `risk`)

| # | Step | Detail |
|---|---|---|
| 10.1 | Context Gate + ECS | Families, supports, damping, ECS, missing penalty, `RM`, veto on raw supports, conflict arbitration, regime gate (Execution §3–5) |
| 10.2 | Economics + session | `p_win` prior, EV, anti-scalping, entry condition; full `prepare_session()`; START/STOP; hard-flat sequence; expiry rules; special sessions |
| 10.3 | Risk | Ledgers per mode, sizing chain, limits, halts, clearance, three-way reconciliation, favourability/resume (Risk desk) |
| 10.4 | Orders (PAPER only) | `effective_mode`, `send_order()` (returns before any broker call), `paper_fill` (PAPER_V1), entry ladder, retest path, idempotent ids, trade groups, integrity invariants |
| 10.5 | Management + exits | PHS, M, R, DryUp, Acceptance, exit arming, theta test, stop placement (`d_noise`), halving, premium translation, **scale-out at 2R**, **runner trail**, structural trail, exit priority, context thresholds, trend-continuation engine |
| 10.6 | Journal writes | `journal_event()` with templated short descriptions (Memory §4.5B) |

**Exit gate:** Execution §16 and Risk tests; the PAPER build test asserts **zero** Fyers order/smart-order/GTT calls in a full replayed session; golden values for `scale_out`, `runner_trail`, `context_auction_test`, `api_budget`, veto cache.

---

## Phase 11 — UI gateway, web app and Telegram

| # | Step | Detail |
|---|---|---|
| 11.1 | Gateway process | FastAPI; reads the engine's latest-value buffer; coalesced WebSocket frames at `UI_PUBLISH_MS`; command endpoint for START/STOP/switch/acks into the engine queue; dashboard **login** (single owner, strong password + TOTP) |
| 11.2 | Web app shell | Six-page nav, top bar (START/STOP, PAPER/LIVE with effective-mode strip, rung, clock, Fyers dot), critical banner, **heartbeat from a Web Worker** (UI_SPEC §0) |
| 11.3 | Dashboard | Legend row, stats strip, footprint chart (vendored openalgo-charts + canvas layers: footprint, both profiles, VWAP bands, key levels, trap zones, CVD pane), ladder strip, position card, terminal, agent network with orb (UI_SPEC §1) |
| 11.4 | Other pages | Options chain, Journal (Live/Paper/All, filters, never summed), Authentication (Connect to Fyers), IT Desk, Risk & Settings (incl. Telegram panel) |
| 11.5 | Telegram | Long polling, owner check, `/start`, `/stop` + confirm, read-only commands, templated messages, durable outbox (TELEGRAM_SPEC) |

**Exit gate:** SYSTEM_ARCHITECTURE §3.C.5 chaos tests (frozen browser, gateway killed, slow database, 10× flood, heavy render); TELEGRAM_SPEC §9 tests.

## Phase 12 — Memory Desk and the agent layer

| # | Step | Detail |
|---|---|---|
| 12.1 | Post-session pipeline | Reconcile → trade documents → grading → lessons → contradictions → session document → embed in one transaction (Memory §5.2) |
| 12.2 | Briefings | 09:10 morning read (1,200/400 tokens), regime briefing on first resolved `auction_state` |
| 12.3 | T2 tools | Read tools, what-if tools, bounded actions (FUNCTION_CATALOG §10) |
| 12.4 | Runtime briefs | ≤ 1,500 tokens per agent; every call logged to `llm_call_log` (M1) |
| 12.5 | Entry veto | **SHADOW**, verdict pre-issued at setup formation, O(1) lookup, `VETO_NOT_READY` (M33.3) |
| 12.6 | Reflective pass | 15:50, ≤ 6,000 tokens in, proposals only (SYSTEM_ARCHITECTURE §2.5, §3.A.4) |

**Exit gate:** zero model calls in `engine/` hot paths (lint + runtime assertion); daily token use within the M35.1 estimate.

---

## Phase 13 — Deploy, PAPER on the VPS, then LIVE

### 13.1 Deployment mechanics
| # | Step | Detail |
|---|---|---|
| 1 | systemd units | `galadriel-engine` (Nice −5, `Restart=always`), `galadriel-gateway` (Nice 5), `galadriel-walwriter`; logs to journald |
| 2 | Caddy | `trade.blemai.app` → gateway; `/fyers/callback` → gateway auth handler; static web build served by Caddy |
| 3 | Deploy script | `git pull` a tagged release → install pinned deps → run migrations → **DAG validation** → build web → restart units. Refuses to run between 09:00 and 15:45 |
| 4 | Backups | Supabase daily backups (Pro), Hostinger weekly snapshot, monthly journal export (Memory §4.6), raw recordings copied off-server nightly |
| 5 | Monitoring | IT Desk page + Telegram errors; an external uptime check on `https://trade.blemai.app/health` |

### 13.2 PAPER on the VPS
Daily owner routine: **08:45** Fyers login (Telegram reminds) → **START by 09:00** (dashboard or
`/start`) → dashboard open in a browser all session → review the Telegram daily summary and
journal after 15:45.

Run PAPER until the evidence gates in the specs are met, not for a fixed calendar time:
- `PAPER_MIN_TRADES` per strategy before `LIVE_PROBATION` (Strategies §7.4);
- ECS calibration on ≥ 100 trades (`ECS_CALIBRATED`, Strategies §7.A.3), or an explicit `LIVE_UNCALIBRATED_ACK`;
- the veto shadow log reviewed before any `ENFORCE`;
- no unresolved `REGISTRY_DRIFT`, reconciliation, or `HARD_FLAT_BREACH` events in the last 10 sessions.

### 13.3 Go-live checklist
1. Fyers PROD app active, static IP whitelisted, `send_order` tested against the broker with **one** order the owner places deliberately (e.g. 1 lot, during market hours, owner watching).
2. `FYERS_APP_PROFILE = PROD`; Supabase on Pro.
3. `LIVE_TRADING_ENABLED = true` on Risk & Settings; switch to LIVE with today's confirmation.
4. Only strategies in `LIVE_PROBATION` trade live, at reduced size; everything else stays PAPER automatically.
5. First LIVE week: owner watches each session; any `BACKSTOP_FILLED`, reconciliation mismatch or `STOP_VERIFY_FAILED` → STOP and investigate before the next session.

### 13.4 Ongoing
Daily: routine above. Weekly: memory hygiene, fill-quality and risk reports, strategy forensics.
Monthly: ground-truth check of the top lessons, journal export, Fyers rate-limit review,
dependency updates (in PAPER first).
