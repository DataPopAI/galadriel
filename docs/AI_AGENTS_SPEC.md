# AI Agents — autonomous operation of Galadriel (owner directive 2026-12-03 23:06 IST)

**Directive:** the fund is run and managed by AI agents. Agents take the trading decisions in real time
from all data, calculations and variables the system has; agents manage every desk. The owner's only
daily task is the Fyers sign-in before 09:15.

**This supersedes** SYSTEM_ARCHITECTURE §1.2–§2.5 ("compile, don't consult": no LLM in the trading loop;
$20/month budget; one reflective pass per day). Those sections were written against the owner's intent
and are withdrawn. What survives from them: the event bus, desk independence of *inputs*, and full
provenance logging.

## 1. Division of labour

| Layer | Who | Why |
|---|---|---|
| **Senses** — feeds, 50-level TBT book, prints, candles, chain, greeks, CVD, profile, levels, OI, IV | Code (the existing desks) | ~2 million raw records per session (2026-12-03: 1,968,216) at ~2 TBT frames/s; no model can read that stream in real time or do the arithmetic reliably. The desks turn it into compact, exact numbers every second. |
| **Judgement** — what the data means, which trade, when, how big, when to exit, how each desk should be tuned | **AI agents** | The decision layer. Every strategy in the registry becomes an *advisory signal* the agents see, never an automatic trigger. |
| **Hard guards** | Code | Owner rules the AI may not override: PAPER only; DAILY_LOSS_PCT 15 %; MAX_TRADE_RISK_PCT 10 %; MAX_TOLERABLE_DD 20 %; kill switch; long CE/PE only; lot 65; protective stop placed the instant an entry fills; no entry if the agent's answer is late, malformed or outside limits. |

## 2. The agents (original proposal — v1 as built is §7)

| Agent | Model tier | Cadence (09:15–15:30) | Reads | Writes |
|---|---|---|---|---|
| **Orderbook desk agent** | fast | every 60 s + on desk events (Big tag, iceberg, absorption, sweep, trap) | OB snapshot: per_row / per_level ladder, imbalance, CVD, magnets, signals, flags | `desk_view.orderbook`: bias, conviction 0–1, key levels, what changed, data trust |
| **Indicators desk agent** | fast | every 60 s + bar close | VWAP/bands, profile POC/VAH/VAL, auction state, IB, ER, levels, S/R, 1 m signal bars, 5 m context bars | `desk_view.indicators` |
| **Options desk agent** | fast | every chain poll batch (≈ 60 s) | chain, IV/ATM IV/VIX, PCR, OI walls & ΔOI, gamma, writers, max pain, expiry | `desk_view.options` incl. preferred strike/side and premium context |
| **Trader agent** (decision maker) | strong | every 60 s; immediately on any desk-agent alert or advisory signal; every 60 s while in a position | the three desk views + raw desk snapshots on request (tools), advisory signals, position, risk room, journal memory | `decision`: ENTER {side CE/PE, strike, lots, stop, target, thesis, invalidation} · HOLD · ADJUST_STOP · SCALE_OUT · EXIT · STAND_ASIDE, each with reasons |
| **Risk agent** | fast | on every ENTER / size change | decision + risk state | APPROVE / REDUCE {lots} / REJECT with reason (advisory on top of the hard guards) |
| **Supervisor (IT) agent** | fast | every 5 min + on health events | feed health, lag, budget, errors | actions from a fixed menu: restart a feed, pause entries, alert owner (Telegram) |
| **Reflection & memory agent** | strong | once after the close | the day's decisions, outcomes, desk views | journal lessons (memory desk) + **proposed parameter changes** applied next session within bounded ranges, logged |

Agents never talk to each other freely; they publish views to the bus and the Trader reads all of
them (no N² mesh, no token blow-up). Each desk agent sees only its own desk, which keeps the desk
views independent.

## 3. Mechanics

- **Structured output only:** every agent returns JSON against a schema; a schema failure = no action.
- **Tools for the Trader:** `get_desk_snapshot(desk)`, `get_ladder()`, `get_chain(strike_range)`,
  `get_bars(tf=1|5, n)`, `get_levels()`, `get_position()`, `get_risk_room()`, `recall(query)` (memory).
  (v1: no tool calls — the Execution agent receives the five briefs, account, position and near-ATM quotes in one message.)
- **Latency:** answers in a few seconds; holds are 15–40 min, so seconds do not matter for entries.
  Stops are code, instant.
- **Timeouts:** Trader 20 s, desk agents 15 s; a timeout = STAND_ASIDE / keep current stop. (v1: 20 s for all.)
- **Audit:** every prompt, response, tokens and cost in `llm_call_log`; every decision in the journal
  with the agent's reasons. Replays re-use the recorded responses (deterministic audit) or re-ask the
  model (evaluation). (v1: `llm_calls.jsonl` and `agents_journal.jsonl` under /var/lib/galadriel/agents.)
- **Budget guard in code:** daily and monthly spend caps (config). At 80 % the cadence drops (desk
  agents every 3 min); at 100 % agents stop opening new trades and only manage open ones.
  (v1: hard caps only; at 100 % briefs go NEUTRAL and code manages the open position.)
- **Prompt caching:** the long, unchanging part of each prompt (role, rules, desk documentation) is
  cached; only the fresh snapshot is paid at full rate.

## 4. Cost (per trading day, 21 days a month) — see the decision record for the chosen model

Assumptions: desk agents 3 × 375 calls × ~6k input / 300 output; Trader ~375 calls × ~10k input (4k
cached) / 600 output; Risk ~20 calls; Supervisor ~75 calls; Reflection 1 call × ~40k input.

| Option | Desk/Risk/Supervisor agents | Trader + Reflection | ≈ per day | ≈ per month |
|---|---|---|---|---|
| A — strong Trader | Claude Haiku 5.5 ($0.10 / $0.50 per M) | Claude Sonnet 5.5 ($2 / $10 per M; cache read $0.10–0.20) | ≈ $1 + ≈ $7 | ≈ $170 |
| B — strong Trader, slower cadence (Trader every 2 min flat, 1 min in position) | Haiku 5.5 | Sonnet 5.5 | ≈ $1 + ≈ $4 | ≈ $100 |
| C — all fast | Haiku 5.5 | Haiku 5.5 | ≈ $1.5 | ≈ $30 |
| D — xAI | grok fast tier | grok flagship ($2 / $6 per M, cached $0.50) | similar to B | ≈ $90–110 |
| **E — xAI hybrid, chosen** (§7 cadence) | planned grok-4.3; deployed grok-4.7 reasoning low ($2 / $0.50 / $6 — only 4.6/4.7 on the account) | grok-4.7, reasoning low ($2 / $0.50 / $6) | ≈ $2 (capped) | ≈ $40, capped |

Prices are list prices found 2026-12-03 (docs.x.ai model pages; Vercel AI Gateway for grok-4.3) and must
be re-checked against the xAI console bill after the first week.

## 5. Build order

1. Agent runtime: provider client, schemas, timeouts, cost meter + caps, call log, prompt caching. Tests with a fake model. **Done (v1).**
2. Desk agents (OB, Indicators, Options, Strategies, Memory) from the live view; shown on the dashboard. **Done (v1).**
3. Execution agent + risk code → PAPER fills, code stop/target/hard flat, journal. **Done (v1).**
4. Supervisor agent; Reflection & memory agent with bounded next-day parameter changes. **Next.**
5. Replay evaluation on recorded sessions (2026-12-02, 2026-12-03). **Next.**

## 6. Decision record

- 2026-12-03 23:06 — owner: AI agents manage all desks and take real-time decisions; owner signs in
  daily before 09:15. Authority model proposed: "AI decides, code guards".
- 2026-12-03 23:21–23:36 — owner: hybrid system on **xAI**; code computes the numbers, one agent per
  desk, the desk agents brief the Execution agent; desk agents on the fast model on material change or
  every 5 min, Execution on the flagship ≈ 60–80 calls/day; budget ≈ $25–35/month.
- 2026-12-03 23:40 — owner: build it — (1) each desk's code computes its numbers; (2) that desk's agent
  (Orderbook, Indicators, Options, Strategies, Memory) writes a short brief: bias, conviction, key levels,
  what changed, warnings; (3) the Execution agent reads all five and decides entry, exit and size;
  (4) risk code checks the decision against the limits and places the stop instantly.
  Brief format chosen: **structured JSON — the code's numbers verbatim + short judgement fields**
  (faster, cheaper, verifiable). Caps set at $2.00/day and $40/month.

## 7. As built — v1 (commit on 2026-12-04, before the open)

Owner design 2026-12-03 23:40: **1.** each desk's code computes its numbers → **2.** that desk's agent
(Orderbook, Indicators, Options, Strategies, Memory) turns them into a short brief → **3.** the Execution
agent reads all five briefs and decides entry, exit and size → **4.** risk code checks the decision against
the limits and places the stop instantly. This replaces the roster in §2 for v1 (no separate Risk,
Supervisor or Reflection agent yet; the Strategies and Memory desks have agents).

**Brief format (owner question 23:40 — answered):** one JSON object per desk, *numbers + short words*:
`{desk, ts, bias LONG|SHORT|NEUTRAL, conviction 0–1, key_levels[≤5 {price, kind, why}], changed,
warnings[≤5], note, facts{…the code's numbers, verbatim…}}`. The model writes only the judgement fields;
`facts` are attached by code, so no number is ever retyped by a model. Validation: bias must be one of
three, conviction clipped to 0–1, a key level > 3 % from the price is dropped, an invalid reply becomes
NEUTRAL / 0 with the reason as a warning. ≈ 3–5× fewer tokens than prose; machine-checkable.

| Piece | File | What it does |
|---|---|---|
| Strategies desk code, live | `engine/plumbing/live_view.py` | Every ENTRY_EVAL_SEC (2 s) in session: the registry's eligibility, candidates and conflict guard — the same code `tools/strat_replay.py` runs — published as `strategies` in the live view; option quotes from the data socket published as `quotes`; chain rows now carry `symbol`. |
| Facts | `agents/facts.py` | Per-desk compact facts cut from the live view (rounded, capped lists, rows within 40 pts of price, near-ATM ±3 strikes with live quotes, 1 m bars and 5 m context bars only). |
| xAI client, spend meter, call log | `agents/llm.py` | `POST https://api.x.ai/v1/chat/completions`, `response_format: json_object`, `reasoning_effort`, 20 s timeout. Spend checked before (estimate) and after (real usage) every call against the daily and monthly caps; each call → `llm_calls.jsonl` (tokens, cached tokens, latency, USD, reply). Key read from `XAI_API_KEY` only, never logged. |
| Desk agents | `agents/desks.py`, `agents/prompts.py` | Called when due: first brief, every 600 s (planned 300 s), a ≥ 20-pt futures move (planned 15), or a desk-specific material change (new absorption / confirmed signal / trap zone; VWAP band state / auction state / new 5 m bar; new chain snapshot / ATM / PCR step; new strategy candidate; new trade). Never more often than every 120 s (planned 60 s). The five run in parallel. Strategies agent's system prompt carries one card per registered strategy (side rule, time stop, exit rule). |
| Execution agent | `agents/execution.py` | Called on a new strategy candidate, a desk bias flip or conviction shift ≥ 0.15, every 120 s with a position, every 300 s flat; never more than every 45 s; ≤ 120 calls/day; not called when flat and no entry is possible (blackout, max trades, daily limit). Output `{action ENTER|HOLD|EXIT|ADJUST_STOP|STAND_ASIDE, side, strike, lots, stop_premium, target_premium, underlying_invalidation, confidence, thesis, desks_agreeing, exit_reason}`; anything malformed → STAND_ASIDE / HOLD. |
| Trade plans (code) | `agents/plans.py` | For every strategy signal of the last 10 min: the registry's trade via `strategy_exit_plan` (side, delta band, time stop, min target, thesis level/target, exit rule) on the best liquid strike (|delta| in band, floor 0.35, tightest spread) — entry = ask; invalidation = level ∓ 5 pts (no level: signal ∓ min_target/2); stop premium ≈ ask − |δ| × points to invalidation (clamped 5–50 % below ask); target premium ≈ ask + |δ| × max(min_target, points to thesis target); paid premium = ask + |δ| × min_target; reward/risk; or `blocked` (price beyond invalidation / no liquid strike). Sent to Execution as `trade_plans`. |
| Execution procedure (owner 2026-12-04 00:07: "make sure Execution knows how to process the information and use the correct strategy, entry and exit") | `agents/prompts.py` EXEC_SYSTEM | Entry only on an unblocked plan; strategies desk + orderbook or indicators agreeing (conviction ≥ 0.5), no desk ≥ 0.6 against; options/memory warnings veto; location (near the level, R/R ≥ 1.5, no key level in the way); copy the plan's strike/stop/target (tighten only); confidence ≥ 0.55. In a position: EXIT on the strategy's exit rule, invalidation or a ≥ 0.6 desk flip; ADJUST_STOP only up (e.g. to entry after +1R); else HOLD. Decision names its `strategy`. |
| Risk code + PAPER book | `agents/risk.py` | ENTER refused unless: START armed · flat · a live plan of the named strategy exists, not blocked, same side and strike, stop not wider than the plan's (`require_strategy_plan`) · outside OPEN_BLACKOUT_MIN 20 / CLOSE_BLACKOUT_MIN 20 and before HARD_FLAT 15:29 · trades today < 6 · daily loss not hit · confidence ≥ 0.55 · strike in the trade-expiry chain · live quote ≤ 10 s old · spread ≤ 3 % · stop 5–50 % below the ask · target above ask + spread. Size = `size_afford` (AFFORD: 90 % cash, loss at stop ≤ 10 % of capital, daily/weekly/monthly/drawdown room, round-trip costs), never above the agent's lots. Fill: buy at the live ask, sell at the live bid. Every second: STOP (bid ≤ stop), TARGET (bid ≥ target), HARD_FLAT 15:29, DAILY_LOSS_LIMIT incl. unrealised, INVALIDATED (futures through the plan's invalidation), TIME_STOP (premium below paid premium after the strategy's time_stop_min). The position carries strategy, time stop, invalidation, paid premium and exit rule. ADJUST_STOP only tightens and must stay below the bid. State `paper_book.json`; journal `agents_journal.jsonl`. |
| Service | `agents/runner.py`, `ops/systemd/galadriel-agents.{service,timer}` | Weekdays 08:56 IST → 16 min after the close. Code loop every 1 s; agent thread every 2 s (a slow model never delays a stop). START/STOP = newest of the two in `engine_commands`; STOPPED → no model call at all (no cost), an open position stays under its code stop. Writes `agents/agents_view.json`. |
| Dashboard | `/api/agents`, `web/src/components/AgentsPanel.tsx` | Five brief cards (bias, conviction, note, levels, warnings), the Execution decision with the risk verdict, position with mark / stop / target / unrealised, today's trades, AI spend vs caps. |

**Models and money (owner choice: xAI, hybrid):** planned desk agents on `grok-4.3` with reasoning `none`
($1.25 / $0.20 / $2.50 per M). **As deployed 2026-12-04 00:05:** the account's `/v1/language-models` lists
only `grok-4.6` and `grok-4.7` (both $2 in / $0.50 cached / $6 out per M); `grok-4.3` → HTTP 404 and
`grok-4.7` refuses reasoning `none` → desk agents AND Execution run on **`grok-4.7`, reasoning `low`**,
and desk cadence was widened to every 600 s / ≥ 120 s apart / 20-pt move. Every request also carries
≈ 1,150 tokens of xAI's own preamble, served from cache ($0.50/M). `tools/xai_check` verifies key + models.
Caps: **$2.00/day, $40/month (provisional; at grok-4.7 prices the planned cadence would be ≈ $2.5–3/day, so the cap binds first — owner may raise it)** (`AGENTS_DAILY_BUDGET_USD`, `AGENTS_MONTHLY_BUDGET_USD` in
/etc/galadriel/env override). Estimate on grok-4.3 (planned): ≈ 400–600 desk calls × ~1.5k tokens + ≈ 60–80 Execution calls ×
~5k tokens ≈ $1.2–2/day ≈ $25–40/month; on grok-4.7 at the widened cadence ≈ 250 desk calls ≈ $0.9 +
Execution ≈ $1.0 ≈ $1.9/day — measured spend replaces this after the first sessions. At the cap the gate refuses: briefs go NEUTRAL, no new entries,
code keeps managing an open position. Every setting is overridable as `AGENTS_<NAME>` (agents/settings.py).

**Owner action:** `XAI_API_KEY` is present in /etc/galadriel/env (checked 2026-12-04 00:05, value never
shown; `tools/xai_check` succeeds on grok-4.7). Press START on the dashboard to arm trading. Without the key the service runs, shows "XAI_API_KEY
missing" and never enters.

**Not yet built (next):** Reflection & memory agent after the close (lessons → Memory desk facts);
replay evaluation of the agents on 2026-12-02/03 recordings; Telegram alerts for agent fills;
Supervisor agent.
