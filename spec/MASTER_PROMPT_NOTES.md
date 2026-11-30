# Master prompt — accumulated build instructions

Running list of items that must appear in the final master prompt given to the Grok
agents. Each entry says what to build, why, and where the detail lives.

Keep appending. Nothing here is optional.

---

## M1. The desk `.md` files are specifications, not runtime system prompts

The seven desk prompts total roughly **323 KB ≈ 81,000 tokens**. Sending all seven
once costs 81K.

**At build time** the full `.md` goes to the builder agent as a specification: it
reads the formula and writes the function.

**At run time** each desk gets a condensed **operating brief** — role, input schema,
output schema, and only the judgements that genuinely need a language model. Target
**under 1,500 tokens**. Everything deterministic is already code.

Log `usage.prompt_tokens`, `usage.completion_tokens` and
`usage.prompt_tokens_details.cached_tokens` on every API call to `llm_call_log`.
That `cached_tokens` field is how the fund discovers the real cache TTL, which xAI
does not publish.

**Why the briefs, given a $20 budget is generous:** the full-`.md` design costs
~$6.62/month *if caching works* and ~$24.36/month if it does not. The brief design
costs ~$3.95/month in the worst case. The point is not affordability, it is not
depending on a guarantee that was never given.

Model split: **grok-4.3** for the trading loop, **grok-4.7** for weekly forensics
and strategy design, **grok-4.3 via Batch API** (20% discount) for post-session
analysis, which has no latency requirement at all.

---

## M2. Build the node registry FIRST — shared state, not agent conversation

**Full specification in `SYSTEM_ARCHITECTURE.md`. Read it before writing any desk.**

The fund needs every agent to see every node — every datum, inference, signal and
research artefact — in realtime. It must **not** have agents conversing with each other.
Three reasons, the first of which is a correctness failure:

**1. A mesh breaks the ECS.** `ECS = Π supᵢ^wᵢ` is justified *only* if the five families
are independent evidence. Five independent families at 0.70 give ECS 0.700. **One
observation echoed into all five also gives 0.700** — the formula cannot tell them apart,
and a mesh guarantees the echo. The fund would take its largest positions on its thinnest
evidence with the score reading 0.85.

**2. The budget forbids it.** Seven desks fully meshed is 21 channels. At one message per
pair per minute: **$124/month**. At one per pair per *five* minutes: **$24.81/month**.
Budget is $20. Even the sparsest continuous conversation is over.

**3. It is unauditable.** Mesh state depends on message ordering, so the same data can
produce different decisions. That kills three-way reconciliation, makes the single-use
TEST partition meaningless, and leaves "why did we take that trade" without a stable
answer.

**And the neuron analogy argues the other way.** A cortical neuron connects to thousands
out of tens of billions. Brains are sparse and directional, and the sparsity is what
makes the computation tractable. A fully-connected network is a *worse* model of neural
architecture than a layered DAG.

### M2.1 What to build

```sql
CREATE TABLE nodes (
  node_id text PRIMARY KEY, kind text, producer text,
  value jsonb, confidence numeric, state text,
  depends_on text[],         -- the edge set. Makes provenance DATA
  family text,               -- ECS family, or NULL. AT MOST ONE
  maturity text, computed_at timestamptz, valid_until timestamptz, calc_version int
);
```

**Build this first.** Every desk registers its outputs as nodes. Retrofitting provenance
later is far harder than writing it in.

Then:

- **Validate the DAG at startup.** A cycle is a build error, never a warning. A cycle
  caught at startup costs a build; the same cycle at runtime is a signal that quietly
  reinforces itself and reads as conviction.
- **Enforce one `family` per node in code.** This is the ECS's correctness condition. An
  absorption at a naked POC is **two** nodes — `orderbook.absorption@25420` in `Flow` and
  `indicators.naked_poc@25420` in `Location` — neither reading the other. Two independent
  observations agreeing at one price is exactly what the ECS rewards.
- **Event bus carries notifications, never reasoning.** `{node_id, state, ts}`, ~60 bytes,
  microseconds, no LLM. **If a model call appears in a bus handler, the mesh has
  reappeared under another name.**
- **Memory is post-session only** — reads everything, read by nothing while the market is
  open. A memory that can influence the session it records will eventually record its own
  influence as evidence.
- **One reflective pass per session**, batched, after `HARD_FLAT_TIME`: one agent reads
  the whole graph and asks whether it coheres. ~4,000 tokens in, 800 out, about **$0.13 a
  month**. That is the system-level understanding, arriving once with the full picture
  rather than continuously with a partial one.

### M2.2 Four constraints without which this breaks

**Stress-tested. The architecture is correct; a literal reading of it is not.** Full
detail in `SYSTEM_ARCHITECTURE.md` §3.A.

**1. Nodes live in MEMORY. Persist state transitions only.** One row per detector
evaluation is 1,700 writes/sec → **38 million rows/day, 1.9 TB/year, and 106 hours of
network per day.** Not slow — impossible. Persisting only
`FIRED → DEVELOPING → CONFIRMED → STALE` transitions plus published snapshots is **~340
rows/day and 17 MB/year**: the same information, five orders of magnitude less volume.
The agent read path is the in-memory registry; Supabase is the durable record, **not the
hot path.**

**2. Validate the DAG at deploy and in START preparation — never first at 09:14.** A cycle
that slipped in overnight must not be discovered six minutes before the open. On failure
START is refused with the check named, and the fund does not trade. Missing a session is a
bad day; trading on a graph with a feedback loop is a bad month — and validating at deploy
plus pressing START by 09:00 usually makes it "fix it" rather than "miss the day."

**3. Bounded event queues, drop-oldest, visible drop counters.** This is the
**fast-market failure**: events arrive faster than a subscriber drains them, the queue
grows, and the desk acts on seconds-old events believing they are current. A stale
`CONFIRMED` absorption at a price the market left thirty seconds ago is not degraded
information, it is **wrong information wearing a fresh timestamp.** Discard events older
than `EVENT_MAX_AGE_MS` (500), count every drop, publish `drops_per_sec`, and flag
`EVENT_BACKPRESSURE` past the alarm so consumers treat that desk's nodes as `STALE`.
**A desk that cannot keep up must say so rather than publish late conclusions as
current.**

**4. The reflective pass writes proposals, never config.** It has more context than any
other agent, which makes it the most dangerous one to let act. One bad inference at 15:50
applied automatically would shape every session after — and because it reasons over the
whole graph, its mistakes would be **correlated across desks** rather than isolated to
one. Per-desk tuning within bounds stays with the desks.

**One guarantee worth stating precisely:** the DAG is acyclic **per session**, not across
time. Today's nodes feed Memory, Memory feeds tomorrow's digest, the digest informs
tomorrow's nodes — that loop exists and is governed by the Memory Desk countermeasures,
post-session-only writes, and the level-only digest rule. **The DAG stops a signal
confirming itself within a session; only the statistics stop the fund teaching itself
something false over months.**

Flow direction is fixed:

```
feeds → Orderbook → Indicators ─┐
                   Options ─────┼→ Execution → Risk → broker
                   Strategies ──┘
                                      ↓
                              Memory (post-session only)
```

**Shared memory, not conversation.** Neurons do not hold meetings — they fire into a
shared medium, directionally, and the structure of what connects to what is the
computation.

---

## M3. Run every retrospective falsification test as soon as the archive is fetched

**Nine registry entries can be killed or supported from stored data, with no trades
and no exposure.** Build the backtest harness as part of the historical-data
pipeline, not as a later phase, and run all nine before any paper trading begins.

| Entry | Test |
|---|---|
| `flow_queue_imbalance` | Tick-regime diagnostic over 20 sessions: share of time the spread is exactly one tick, and median best-queue size. Decides whether this is ever traded |
| `flow_vpin_expansion` | Andersen-Bondarenko control test: regress next-period realized volatility on VPIN **and** on contemporaneous volume and realized volatility together |
| `vp_lvn_traversal` | Is time-in-LVN actually shorter than time-in-HVN for comparable moves? |
| `fp_unfinished_auction_return` | Share of unfinished extremes price returns through, against the same rate for an arbitrary price at equal distance. Also gates the `b9 = 0.12` weight |
| `seas_intraday_momentum` | Regress last-30-minute return on the previous-close-to-09:45 return across the archive |
| `opt_vrp_timing` | Do top-VRP-quartile entries underperform bottom-quartile by 0.15R? |
| `opt_iv_percentile_entry` | Do entries above the 80th IV percentile underperform those below the 50th? |
| `exit_trend_continuation` | Build the pullback-depth likelihood-ratio curve and the trend hazard table. **If either shows no separation, set its weight to 0 before paper trading** |
| `seas_closing_hour_carry` | Regress next session's first-hour return on `close_delta_pctile`. A null coefficient kills both directional hypotheses and the feature reverts to level-carrying only |
| `opt_gamma_regime` | **Resolve `OI_UNIT` first** (contracts vs units — a 65× error that percentile gating would hide). Then regress realized intraday range on NetGEX percentile under each of three sign conventions, with India VIX, prior range and time to expiry as controls. Adopt whichever convention's predicted relationship appears; `NONE` if none does |

**A strategy that can be falsified for free must be falsified before it is traded.**
Spending 349 trades to learn what an afternoon of backtesting would have revealed is
the most expensive avoidable mistake in this system.

Report each result once, in writing, with the measured number. A test that was run
and not recorded will be run again.

---

## M4. Session hours and expiry are config, never constants

**NSE changes on 7 December 2026:**

| Item | From 7 Dec 2026 |
|---|---|
| Closing Auction Session | 15:30-15:40, securities with listed derivatives |
| Non-expiring index derivatives | Trade to **15:45** |
| Expiring index contracts | Stop at **15:30** |
| Index expiry settlement | Underlying index VWAP, **15:00-15:30** |
| Daily derivatives settlement | VWAP **15:15-15:45** |
| Index futures price bands | 3% band 15:30-15:45, from futures VWAP 15:15-15:30 |
| Nifty weekly expiry | **Tuesday** (moved from Thursday in Sept 2025); monthly is the last Tuesday |

`SESSION_MINUTES` is **no longer one number** — it differs between expiry and
non-expiry days. `θ_per_min = |θ| / SESSION_MINUTES` is wrong by 4% on ordinary days
if left at 375, and the error biases the theta exit test toward **holding too long**.

**Read session hours, trading end, settlement windows and expiry dates from the
exchange calendar and symbol master at startup. Hardcode none of them.** This
schedule has changed twice in two years. Verify against NSE and SEBI circulars
directly — the figures above come from press coverage, which is enough to flag the
change and not enough to build on.

---

## M5. Build the closing-hour analysis and the morning digest

Indicators Desk §11. A post-session job at `session_end + 5 min` writes one row to
`session_close_analysis`; a 09:10 job publishes a ~150-token digest that every desk
reads before the first tick.

**Zero Fyers requests** — every input is already stored. **Zero tokens at write** —
it is deterministic. Under 4 KB per session.

The digest carries **`usage: ANALYSIS_ONLY`**, which is a **permanent owner rule and
not a pending validation**. The previous session's closing hour may never inform a
trading decision for the current session — not as a bias, not as a size multiplier,
not as a tie-breaker, not as confirmation on a trade that fired for other reasons.

**The archive test in M2 still runs, as research. A positive result does not unlock
directional use.** Only the owner can release that.

What the digest *is* for: **levels to watch** (unfinished auctions, naked POCs, open
cluster zones, previous-day POC/VAH/VAL) and post-session study. Those levels stand on
their own merits — an unfinished auction is a level because the auction did not
complete there, which is true regardless of what the closing hour predicts.

**The directional story is probably backwards and the level carry-forward is the real
value.** Lou, Polk & Skouras (2019) confirm institutions concentrate at the close but
find overnight and intraday returns persistently *opposite*. Build it for the levels:
between 09:15 and roughly 10:15 today's value area is meaningless
(`maturity < 0.25`), so previous-day levels, naked POCs, unfinished auctions and open
cluster zones are among the only levels with standing.

---

## M6. Session boundaries: no entry before 09:35, flat before 15:29 — owner rules

Two owner rules that bound the trading session. Both outrank everything except a Risk
Desk hard halt.

```
OPEN_BLACKOUT_MIN = 20     no new entries 09:15 - 09:35 IST
HARD_FLAT_TIME    = 15:29   no new entries at or after; every position flat before
```

### M5.0 `OPEN_BLACKOUT_MIN = 20` — the open

**No new entries in the first 20 minutes.** An owner decision on market character, not a
data constraint: the open is where the least patient participants act, and their activity
is noise that looks like signal. Standing aside lets them show their hand.

**This resolves a disagreement.** Three desks specified three windows — 60 seconds,
15 minutes, 15 minutes. **One constant now, `OPEN_BLACKOUT_MIN = 20`, identical
everywhere.** Where a desk's own window differs, the stricter wins.

**It compounds with the input-maturity rule.** At 09:16 the fund would read noisy flow
through percentile thresholds borrowed from yesterday — two weaknesses that multiply
rather than add. By 09:35 the session's own distribution is forming, so both improve
together.

**The blackout is not idle time.** The system accumulates percentile distributions toward
`PCTILE_MIN_SAMPLES`, builds the Initial Balance, resolves the gap against PDC,
classifies the opening type, **tracks detector development states**, and refreshes the
option chain.

**So a setup forming during the blackout matures rather than being discarded.** Absorption
at a naked POC first seen at 09:18 and holding through 09:34 enters at 09:35 as a
two-bar `CONFIRMED` process on the session's own thresholds — a better trade than the same
signal taken at 09:18 on one bar and yesterday's distribution.

**Measure the cost.** Log signals that reached `CONFIRMED` inside the blackout and what
they went on to do. **If blackout setups would have beaten post-blackout entries by more
than 0.2R over 100 instances, bring the window to 15 or 10 minutes.** The window is the
owner's preference; the job is to supply the number they would need to change it.

### M5.1 `HARD_FLAT_TIME = 15:29` — the close

**No new entry at or after 15:29. Every position flat before it.** Working backwards,
because being flat *at* 15:29 means starting before it:

| Time | Action |
|---|---|
| **15:23:00** | Begin orderly exit of all open positions at limit prices |
| **15:27:00** | Any residual goes **market**, overriding `MARKET_ORDERS_ALLOWED` |
| **15:29:00** | Must be flat. Still open here = `HARD_FLAT_BREACH` |

`HARD_FLAT_BREACH` is a **reconciliation failure → human-cleared hard halt**. It does
not self-clear, and the Execution Desk may not assess it: if the mechanism meant to
enforce the deadline failed, the mechanism that would judge the failure is not
trustworthy either.

**Why 15:29 needs no exchange-calendar branch.** It sits below both session-end
regimes — expiring index contracts stop 15:30, non-expiring run to 15:45 — so it is
correct in every regime with no conditional logic, and it never touches the Closing
Auction Session. **Do not "optimise" it toward 15:44 on non-expiry days.** A single
clock constant that is right everywhere cannot be got wrong by a config change.

**`SESSION_MINUTES` is a separate matter and still needs the calendar.** Theta decays
across the whole session regardless of when the desk stops trading, so
`θ_per_min = |θ| / SESSION_MINUTES` still reads 375 or 390 from config. One is a
trading deadline; the other is a decay denominator. Do not conflate them.

**The practical last entry is around 15:08, not 15:29**, because `MIN_TIME_STOP_MIN`
is 15 minutes and an entry that cannot reach its own time stop before 15:23 must not
be taken. That is correct rather than restrictive: a trade exited by the clock rather
than by its thesis was never a trade.

---

## M7. Trend continuation — do not exit at the first pullback

Execution Desk §15. Six layers, combined as a geometric Trend Continuation Score:

```
TCS = Π cᵢ^wᵢ   [structure 0.35, slow_flow 0.25, effort 0.20, depth_LR 0.10, maturity 0.10]
```

Three things the builders must get right:

1. **Swing confirmation lags by construction.** A swing high is not knowable as one
   until price has retraced from it. Real-time decisions use the *provisional* swing
   and must carry `SWING_PROVISIONAL`. **Treating a provisional swing as confirmed
   introduces look-ahead that backtests beautifully and fails live.** If a trend rule
   performs far better in backtest than in paper, check this first.
2. **Precedence is ordered and must not be inverted:** hard halt > structure break >
   theta test > TCS. The theta test outranks a high TCS deliberately. A trend that is
   real but too slow to pay for itself is a losing trade with a good story attached.
3. **The re-entry branch is an anti-scalping hazard.** `MAX_REENTRIES_PER_TREND = 1`,
   re-entry must clear the full anti-scalping gate afresh with `MIN_TARGET_PTS`
   measured from the *new* entry price, and every re-entry is tagged
   `REENTRY_OF:<trade_id>` so it can be measured. If re-entries underperform plain
   holds over 60 instances, set the cap to 0 and retire the branch.

**Do not use Fibonacci retracements.** Pullback depth enters as a measured likelihood
ratio `LR(d) = f_cont(d) / f_rev(d)` built from the archive. If the measured LR sits
near 1.0 across its range, set `w4 = 0` and say so.

---

## M8. Render the consolidated level set — OI walls, support and resistance

The Options Desk §4 level engine is complete: OI walls with a concentration test,
freshness weighting, writing-direction confirmation, GEX walls, expected-move bands,
max pain, strength scoring, a six-state lifecycle, and §4.10 consolidation into zones.

**It was computed and never drawn.** Orderbook Desk §6.7 now renders it, in both
chart modes, on the footprint grid, and as a ladder tint.

**The one trap the builders must not fall into:** render the **merged** zone set, not
each desk's levels separately. §4.10 already merges anything within `LEVEL_MERGE_PTS`
into one zone carrying all its sources. Drawing the contributing VAH line and magnet
again at their own prices puts three marks at nearly one price, and the eye reads
three levels where there is one — **the visual equivalent of double-counting inside
the geometric ECS.** The merge already priced that confluence into `strength`.

So: a level listed in a zone's `sources` is drawn as part of that zone and never
again. Only levels no zone absorbed get their own line.

**High OI marks a level; it does not say which way the level pushes.** §4.2.4 already
has this right — heavy call OI that is seeing call *buying* is not resistance, it may
be a breakout target. Whether a wall repels or amplifies depends on who holds the
position and which way they must hedge, which OI alone cannot tell you. So `role`
always travels with `buildup`, and a `RESISTANCE` zone whose buildup reads
`CALL_BUYING` must stay visible as the contradiction it is rather than being smoothed
into a red band the viewer reads as a ceiling.

**Visual budget is a real constraint.** The chart now has candles-or-footprint, volume
histogram, POC/VAH/VAL, two magnets, bubbles, cluster zones, swing structure and up to
six level zones. Default-on is: candles, level zones, POC, current price. Everything
else defaults off, every layer toggles independently, and `MAX_PUBLISHED_LEVELS = 6`
is not to be raised to show more. An unreadable chart is worse than a sparse one.

Zones render **beneath** footprint cells so the bid × ask numbers stay readable, and
bubbles draw **on top** of zones — the flow arriving at a level is the information,
and the level is the backdrop.

---

## M9. Footprint, bubbles and cluster zones

Orderbook Desk §6.5 and §6.6.

- **Store 1-minute only**; derive 5 and 15 by summation. **Detectors run on 1-minute
  exclusively** — at 15 minutes a bar's interior blends and the signal is gone. Every
  detection carries `bar_tf: 1m`, and anything stamped `5m` or `15m` is a bug.
- `FOOTPRINT_TICK == PROFILE_TICK` (both 5), asserted at startup. The identity
  `profile[price] = Σ_bars (bid_vol + ask_vol)` depends on it.
- **Bubbles go at the price where volume actually traded**, not at a fixed bar
  position. Large buying at a bar's low (absorption, often bullish) and at its high
  (chasing, often exhaustion) are opposite signals; a fixed position makes them
  identical. Bubbles at a bar extreme get a halo ring — that is `heavy_extreme`.
- **Radius scales as √volume, never linearly.** Area goes as r², and the eye reads
  area. Cap `R_MAX`, and set `v_max` to the 99th percentile rather than the maximum.
- **A bubble may not be one order.** Under `TRADE_SIZE_DERIVED` it is aggregated
  volume in an interval. Label `LARGE_PRINT` versus `VOLUME_BURST` and never describe
  a `VOLUME_BURST` as institutional activity.
- **Cluster zones are a rendering of `order_block` and `liquidity_pool`**, emitted
  with those existing primitive ids. **Do not create a separate scoring path** — the
  zone and the primitive are one observation, and double-counting inside a geometric
  ECS is hard to see and harder to debug.
- Zones extend rightward indefinitely until consumed, because they are levels. A zone
  that stops where its bars stop is useless an hour later, which is exactly when
  price returns to it.

---

## M10. Cold start — the system runs on day one and improves daily

Indicators Desk §7.0. Most of what the desks publish needs history; on day one there
is none, and **the system must run anyway: degraded, honest, not crashed.**

The rule is the one already used everywhere: **publish `null` with a flag, never a
guess.** Cold start is that discipline applied systematically, and it routes through
the **same degraded paths as a mid-session outage** — `PROFILE_UNAVAILABLE`
renormalising magnet weights to 0.64/0.36, `FOOTPRINT_QUALITY_LOW` neutralising `c3`
in the TCS, `w4 = w5 = 0` without the LR and hazard tables. That matters: cold start
is not a separate code path nobody exercises.

**The distinction that decides what the owner's historical data can start up:**

| Backfillable from candles and chains | Live-only, no history supplies these |
|---|---|
| VWAP and bands, ATR, ADX, realized vol, IV and IV percentile, previous-day POC/VAH/VAL/VWAP, PDH/PDL/PDC, **approximate** volume profile, profile shape, trailing volume medians, trend LR curve, hazard table | Footprint grid, delta per bucket, `delta_poc`, unfinished auctions, bubbles, cluster zones, true POC with delta, CVD, OFI, absorption, icebergs, stacked imbalance, `bar_delta_divergence`, `delta_flip_retest` |

Candles contain no aggressor classification, so everything footprint-dependent stays
dark until the fund accumulates its own sessions. A backfilled profile publishes
`profile_source: CANDLE_*` and `delta: null`. **Show this on the dashboard rather than
letting it look like a failure — it is not a failure, it is the first week.**

Build the `data_maturity` table: `feature`, `min_sessions`, `have_sessions`,
`source_class`, `status`, `blocks[]`. Representative thresholds — 0 sessions for the
ladder and footprint, 1 for previous-day levels, 20 for the tick-regime diagnostic,
60 for naked POCs and provisional parameter fitting, 252 days for IV percentile, 756
for the full 3-year IV.

Publish `maturity_summary` per session, including **the single feature whose
readiness unblocks the most strategies** — that is what tells the owner where the next
day of data buys the most.

---

## M11. No synthetic data, and a dashboard that says what is missing

Orderbook Desk §10.A.

**The absolute rule:** the trading system never streams, generates, substitutes or
displays simulated, placeholder, interpolated or carried-forward data. Not a zero
where an IV should be, not yesterday's figure shown as today's, not a smoothed line
across a feed gap.

**When data is unavailable, show that it is unavailable.** A chart with a gap is
correct. A plausible line drawn through the gap is a lie the owner cannot detect, and
it is worse than a blank panel because it will be acted on.

Three things builders get wrong here:

- **An empty panel is a valid rendering.** Do not fill it to look finished.
- **A stale value is a missing value.** Past `*_STALE_SEC`, blank and flag it; never
  keep showing the last good number unmarked.
- **`orderflow_desk.html` runs on a SIMULATED feed.** It was a UI mock-up. Label it
  `DEMO — SIMULATED DATA` in the page, and **strip the generator entirely from the
  production app rather than leaving it behind a flag.** A simulation switch that
  exists can be turned on.

**The health panel** is fixed, always visible, never collapsed by default. Three rows:
feeds (depth socket, trade feed, option chain, broker auth — with `🟡 slow` visually
distinct from `🔴 down`, because a slow feed renders everything while being quietly
out of date); missing or immature features **by variable name with an icon and no
diagnostics** (`⚠ iv_percentile immature 118/252 d`, `✖ rv_intraday missing`, sorted
with `✖ missing` first since immature features resolve by waiting and missing ones do
not); and currently raised quality flags by name.

Each desk publishes its own `health` block. **The Orderbook Desk aggregates and draws;
it never assesses another desk's data** — a desk is the only thing that knows whether
its own inputs are sound.

A persistent banner appears whenever any `✖` or `🔴` is present, and is **not
owner-disableable while one is.** The panel can be scrolled past; the banner cannot.

**Why the ⚠ row matters most:** it is the easiest to ignore, because the system keeps
working. A session running entirely on degraded paths looks normal on the chart and
must look obviously wrong here. The panel exists so that "working" and "working
correctly" stay distinguishable.

---

## M12. Fyers API: use the SDK as the source of truth, not the docs site

**Answer to "can Grok browse the docs?" — yes, but not for what you need.**

The docs at `fyers.in/api-docs/v3/api/` render as a JavaScript application. A text
fetch of the Trading overview returns the endpoint list with **the Method column
literally empty** and no field schemas. Grok's `web_search` tool will hit the same wall:
it can read the prose, not the request payloads. The interactive reference lives at
`myapi.fyers.in/docsv3`.

**So instruct the agents this way instead:**

1. **Install the SDK and read its source.** `fyers-apiv3` (Python, 3.1.17) or
   `fyers-api-v3` (Node, 2.5.0). The SDK contains exact payload fields, enums and
   defaults as executable code — no JS rendering, no scraping, no ambiguity.
2. **Fetch the docs once into a local reference store**, not repeatedly at build time.
   Pages change, renders fail, and `web_search` costs **$5 per 1,000 calls**. Browsing
   the same page forty times is both fragile and billed.
3. **Use the docs for semantics, the SDK for signatures.** The docs explain what an
   endpoint means; the SDK states what it takes.
4. **Verify against a live call in a paper/sandbox context** before trusting either.

### M11.1 SDK methods already confirmed to exist

Orders: `place_order`, `modify_order`, `place_multi_order`, `attach_position_legs`,
`place_multileg_order`
GTT/OCO: `place_gtt_order`, `gtt_modify_order`, `gtt_cancel_order`, `get_gtt_orders`
Smart: `createSmartOrderLimit`, `createSmartOrderTrail`, `createSmartOrderStep`,
`createSmartOrderSIP`, `modifySmartOrder`, `cancelSmartOrder`, `pauseSmartOrder`,
`resumeSmartOrder`, `getSmartOrderBookWithFilter`
Data: `getQuotes`, `getQuotesV2`, `getMarketDepth`, `getHistory`, `getOptionChain`,
`getFuturesChain`, `market_status`
Sockets: `fyersDataSocket` (depth, lite/full, auto-reconnect), `fyersOrderSocket`
(order, trade, position, EDIS, price-alert updates)

`place_order` takes `takeProfit` and `stopLoss` as **offsets in points or percentage,
not absolute prices**, with `legType` for the bracket. Get this wrong and every stop is
in the wrong place.

### M11.2 Which API references this system needs

**Required — build against all nine:**

| Reference | Why |
|---|---|
| **API Standards** | Rate limits (Prime vs Standard), error codes, response envelope, sync vs async |
| **Authentication** | Daily token flow. The one human gate in the whole system |
| **Trading** | Order placement, management, Order Book, Trade Book, Positions, **Webhooks/Postbacks** |
| **Market Data** | Quotes, depth, History, Option Chain, Futures Chain, **Expired F&O data** |
| **WebSockets** | Data socket for 50-level TBT depth; order socket for fills |
| **Reports** | Tradebook, positions, P&L — the three-way reconciliation depends on these |
| **Account** | Funds and margin. Risk Desk §2.3 reads capital from the broker, never typed in |
| **Market Information** | Market status, holidays, and the **CAS state machine** — see M11.3 |
| **Appendix** | Symbol master, enums, exchange and segment codes, **`LOT_SIZE`**, symbol-string construction |

**Not required:**

- **Margin Calculator** — the fund uses no leverage and pays full premium, so there is
  no span or exposure margin to compute. Marginally useful to pre-verify funds; treat as
  optional and do not build against it first.
- **Price Alerts** — the fund has its own detection running at microsecond latency. An
  exchange-side alert adds nothing and introduces a second source of truth.

### M11.3 The CAS state machine solves the 7 December problem properly

M3 says never hardcode session hours. Fyers already provides the mechanism:

- **Market Status definitions** (added 13 Aug 2026) expose CAS states: `CTS_CLOSE`,
  `CAS_START`, `CAS_MKT_ORD_RESTRICT`, `CAS_END`.
- **`isCasEligible`** in the Symbol Master JSON says whether a symbol goes through CAS
  at all.
- **Quotes** carry `imbalance`, `mkt_imbalance`, `reference_price`, `indicative_price`
  (added 1 Oct 2026), which return 0 where CAS does not apply.

**Read session state from `market_status` and `isCasEligible` rather than from a clock.**
That is how the 7 December change gets handled without a code edit, and how the next
change will be too.

### M11.4 V10 IS RESOLVED — expired F&O data exists

**The open question that blocked the entire 3-year IV backfill is answered: yes.**

Fyers added **Expired F&O Contracts Data APIs on 6 September 2026** under
`/data/history/fno/expired`:

- **Get Expiry Dates**
- **Get Expired Contracts** — this solves the symbol-string construction problem that
  was the likely obstacle. Do not build expired symbol strings by hand; ask for the list
- **Get Expired F&O Data** — and since **1 October 2026** it returns **Greeks** via
  `include_greeks`

**This may remove the need for Black-Scholes inversion entirely.** The backfill plan
assumed inverting ATM option prices to recover IV, roughly 312 requests for three years
of ATM IV. If `include_greeks` returns IV directly, the inversion step disappears along
with its error. **Test one expired contract before writing any inversion code.**

Two other Prime advantages worth using:

- **Quotes (POST) accepts 1,000 symbols for Prime** against 50 for Standard. Option
  chain scanning that was going to be chunked may fit in one call.
- Greeks have been in the option chain since April 2026, so live greeks need no
  local model either — though still validate them against your own calculation once,
  since the gamma sign convention is already an open question.

---

## M13. Lot size 65, no leverage, and what that does to position sizing

**`LOT_SIZE = 65` for Nifty 50 options.** Read it from the symbol master at startup;
SEBI has revised index lot sizes twice in two years.

No leverage means the full premium is paid up front, so two constraints apply and either
can bind:

```
capital_required = lots × 65 × entry_premium
risk_consumed    = lots × 65 × max_loss_per_lot_points
```

**The Risk Desk sizes on the entire premium**, which makes the capital floor higher than
most owners expect:

| ATM premium | Cost / lot | Min capital, 1 lot |
|---|---|---|
| ₹150 | ₹9,750 | **₹5,29,891** |
| ₹200 | ₹13,000 | **₹7,06,522** |

**At 1.84% base risk the fund cannot take one lot below roughly ₹3.5 to ₹9 lakh.**
Below that, `CAPITAL_INSUFFICIENT` is every trade, and the correct behaviour is to say so
rather than find a way around it — never by relaxing the Options Desk delta floor to buy
a cheaper far-OTM strike, which converts a sizing problem into a much worse expectancy
problem.

**The sizing dial does not exist at low capital.** At a ₹150 premium and ₹10,00,000
capital, the budget allows 1.89 lots → one lot is taken → actual risk is **0.97%**,
barely half the target, because two lots would be 1.94% and over the limit.

**So below roughly ₹20 lakh the Section 7 drawdown multipliers cannot act.** A
multiplier of 0.75 on one lot still rounds to one lot, or to zero. The only risk control
that functions is **trade selection, not sizing**. That is already this system's chosen
response to pressure, so the architecture holds — but publish `sizing_granularity` each
session and stop reporting multipliers that changed nothing.

**One decision for the owner.** Full-premium sizing was justified by overnight and
circuit gap risk. `HARD_FLAT_TIME` = 15:29 removes the overnight half entirely. A gap
floor — `risk_per_lot = 65 × max(stop_distance, 0.50 × premium)` — halves the capital
floor while still assuming a stop fills no better than half the premium. **Do not change
this unilaterally; put the numbers to the owner and keep full-premium sizing until they
choose.**

---

## M14. DECIDED: Python backend with fyers-apiv3, TypeScript dashboard

**This is settled. Build it this way.**

```
Backend     Python, running on 3.11 or 3.12
Broker SDK  fyers-apiv3 == 3.1.17   (pinned, from PyPI)
Database    Supabase (Postgres + pgvector)
Dashboard   TypeScript + React, reading Supabase directly
Charting    marketcalls/openalgo-charts, vendored — see M14
```

**On the Python version: `fyers-apiv3` supports 3.8 and above, but do not build on
3.8.** That is the SDK's compatibility floor, not a recommendation — Python 3.8 reached
end of life in October 2024 and receives no security patches. **Build on 3.11 or 3.12**,
which are supported, materially faster, and inside the SDK's range.

**Pin the SDK exactly: `fyers-apiv3==3.1.17`.** Do not float the version. A broker SDK
changing payload shapes under a running trading system is not a risk worth taking for a
patch release, and upgrades happen deliberately, in PAPER, with the reconciliation tests
run afterwards.

**Why Python, for the record:**

- **The official Python SDK is the most complete of the seven.** It is the only one
  whose published surface confirms all three websockets, including `FyersTbtSocket`
  with `switchChannel` — the 50-level tick-by-tick feed this entire system is built on.
- **The analytical stack is Python.** numpy and pandas for the footprint grid and
  profile summation, scipy for Black-Scholes inversion if it is still needed,
  statsmodels for the M2 regressions, plus the Benjamini-Hochberg and bootstrap
  machinery the Strategies Desk specifies.
- **`detectors.py` already exists** and benchmarks at **2.56 µs per evaluation**,
  390,227 per second. Nifty TBT depth arrives at a tiny fraction of that. Performance
  is not the constraint, and picking a faster language to solve a problem you do not
  have costs build time you do.
- Supabase has a first-class Python client.

**TypeScript + React for the dashboard**, reading Supabase directly. The frontend is a
window, not a control panel, so it needs no backend of its own.

**On the footprint chart: do not build a renderer from scratch, and do not expect a
general charting library to do it either.** See M14 — there is a viable open-source base
and a clearly bounded custom layer on top of it.

### M13.1 The seven official SDKs

| SDK | Versions | Source | Use here |
|---|---|---|---|
| **Python** | 3.8+ | PyPI `fyers-apiv3` (3.1.17) | **Backend. This one** |
| Node.js | 12+ | npm `fyers-api-v3` (2.5.0) | Viable; weaker analytics ecosystem |
| Web JavaScript | 16+ | npm `fyers-web-sdk-v3` | Not needed — dashboard reads Supabase |
| C# | .NET 8.0.4+ | NuGet `fyers-api-v3` | No |
| Java | 8+ | GitHub `fyers-java-sdk` | No |
| Go | 1.18+ | GitHub `fyers-go-sdk` | No — **tutorials "Coming soon"** |
| C | C11+ | GitHub `fyers-c-sdk` | No — **tutorials "Coming soon"** |

Go and C exist but their documentation is incomplete, which is the wrong place to be
when the broker integration is the one component that cannot be debugged against a
local harness.

### M13.2 Python SDK coverage, confirmed

**Orders:** `place_order`, `place_basket_orders`, `place_multileg_order`, `modify_order`,
`modify_basket_orders`, `cancel_order`, `cancel_basket_orders`, `exit_positions`,
`attach_position_legs`, `convert_position`

**Smart orders:** `create_smart_order_step`, `create_smart_order_limit`,
**`create_smart_order_trail`**, `create_smart_order_sip`, `modify_smart_order`,
`cancel_smart_order`, `pause_smart_order`, `resume_smart_order`,
`smart_orderbook_with_filter`

**Smart exit triggers:** `create_smartexit_trigger`, `get_smartexit_triggers`,
`update_smartexit_trigger`, `activate_smartexit_trigger` — **evaluate these against
Smart Trail for the §7.1B backstop.** They may fit better; make that comparison once,
before building either.

**Market data:** `history`, `quotes`, `depth`, `futures_chain`, `expiry_dates`,
`history_underlying_symbols`, `fno_historical_data` (expired F&O, per M11.4)

**Websockets — all three:** `data_ws.FyersDataSocket`, `order_ws.FyersOrderSocket`,
**`tbt_ws.FyersTbtSocket`** (`connect`, `subscribe`, `switchChannel`, `keep_running`)

**Account and reports:** `get_profile`, `funds`, `holdings`, `tradebook`, `orderbook`,
`positions`. `funds` is where the Risk Desk reads capital, never a typed figure.

### M13.3 One gap to verify in the first hour

**The option chain method is not in the Python SDK's published examples** — only
`futures_chain`. The Node SDK has `getOptionChain` and the REST endpoint certainly
exists, so this is almost certainly a documentation gap; the PyPI page says its list
comes from examples only and may be incomplete.

**But the entire Options Desk depends on it.** Verify in the first hour. If the Python
SDK genuinely lacks it, call the REST endpoint directly rather than switching languages
over one method.

---

## M15. DECIDED: vendor marketcalls/openalgo-charts, take only what is needed

**This is settled. Use this library, vendored, and adapt it.**

```
Source      github.com/marketcalls/openalgo-charts   (Apache-2.0, v2.5.9)
Method      VENDOR — copy the source into the repo, record the commit hash
            Do NOT take a live npm dependency
Scope       Import only the modules this system uses. Delete the rest
Freedom     Modify it freely. It is the fund's code once vendored
```

### M14.1 Why vendored, and why only part of it

**Vendor rather than depend.** Apache-2.0 and zero runtime dependencies make copying it
in clean and lawful. A 118-star project is a reasonable **base** and an unreasonable
**runtime dependency** for a system that moves money: vendored, the fund owns a chart it
can fix at 09:20; as a dependency, a quiet repo or a breaking release is a blocker it
cannot. Record the commit hash in the repo and treat later upstream changes as optional
patches to review, never as automatic updates.

**Take only the required modules.** The library ships 13 chart types, drawing tools,
alerts, market replay, multi-chart sync and on-chart order entry. This system needs
almost none of that, and unused code in a trading repo is surface area without benefit.

**Keep:**

| Module | Used for |
|---|---|
| Canvas core, scales, price and time axes | The price panel foundation |
| Candle series | `CHART_MODE: CANDLE` |
| **Footprint / order flow** | `CHART_MODE: FOOTPRINT`, Orderbook §6.5 |
| **Volume Profile** | The dual profile, Indicators §6.5 |
| **Cumulative delta** | The CVD pane |
| Pan, zoom, crosshair | Navigation |
| Session calendar | Session hours from config, per M3 and the 7 December change |

**Delete or never import:** drawing tools, market replay, multi-chart sync, on-chart
order entry (**agents place orders through the Fyers API, never through a chart widget**
— per M18 the frontend is a window, not a control panel), alerts (the fund has its own
detection), and every chart type it does not use.

**Adapt it to this system's data, not the reverse.** Its footprint expects
trade-by-trade data already classified bid/ask, which is exactly what Orderbook §5.1
publishes, so the input shape matches. Where its conventions differ from this system's
— bucket sizing, imbalance thresholds, colour semantics — **change the library, do not
change the desks.** The desks' definitions are specified and validated; the chart is a
view.

### M14.1.1 Reference material — read, do not depend on

- **`viratxd/orderflow-footprint-chart`** — MIT, React + TS + Canvas 2D. Its feature list
  is strikingly close to Orderbook §6.3: **same-price and diagonal imbalances,
  consecutive stacked imbalances with tick gaps breaking a run**, virtualized rendering,
  live forming candles. **But 0 stars, 14 commits, source-only, no bubbles, no pan/zoom.**
  Read its imbalance and virtualization code; build on OpenAlgo.
- **`Deamenophobia/orderflow-chart`** — framework-independent Canvas 2D for liquidity
  heatmaps and **trade bubbles**. Read it for bubble rendering, which is §6.6 and not in
  the base library.
- **`tradingview/lightweight-charts`** — the fallback only if the vendored base proves
  unworkable. Its plugin API (Series Primitives, custom canvas rendering target) allows
  arbitrary canvas drawing while inheriting axes and pan/zoom. More work than adapting
  OpenAlgo, far less than starting over.

| Why it fits | Detail |
|---|---|
| Has the hard part already | Its `openalgo-charts/profile` tier ships **Volume Profile, Market Profile (TPO), Footprint and cumulative delta** |
| Built for this market | Default timezone `Asia/Kolkata`, NSE examples including NIFTY |
| Zero runtime dependencies | TypeScript, no dependency tree to audit or inherit |
| Data-agnostic feed | Takes your bars; no broker coupling to fight |
| Session calendar | Supply session hours yourself — exactly what M3 needs for the 7 December change |
| Per-bar `oi` field | Useful for the OI work the Options Desk already does |

Its own documentation states footprint needs **trade-by-trade data already classified as
bid or ask**, which is precisely what Orderbook Desk §5.1 produces. The interface
matches without adaptation.

**Vendor it — copy the source in, do not take a live npm dependency.** Apache-2.0 and
zero dependencies make that clean. A 118-star project is a reasonable base and an
unreasonable runtime dependency for a system that moves money: if it breaks or goes
quiet, the fund owns a chart it can fix rather than a blocker it cannot. Record the
commit hash it was vendored from.

### M14.2 What must be built regardless — the bounded custom layer

No library covers these, because they are specific to this fund. Build them as **overlay
layers over the base chart's canvas**, not as a second chart:

1. **Trade bubbles** (§6.6) — radius ∝ **√volume** (area reads as volume; linear radius
   makes a 10× trade look 100× bigger), capped `R_MAX`, `v_max` at the 99th percentile,
   drawn only above `BUBBLE_MIN_PCTILE`, with a **halo ring on bubbles at a bar extreme**
   for `heavy_extreme`. Labelled `LARGE_PRINT` or `VOLUME_BURST`.
2. **Cluster zones** (§6.6.5) — the clustering rule, the five-state lifecycle, opacity
   from cluster volume, extending rightward indefinitely.
3. **Level zones** (§6.7) — the Options §4.10 **merged** set with its six-state
   lifecycle, drawn **beneath** the footprint cells so bid × ask stays readable, with
   bubbles on top.
4. **Dual volume profile** (Indicators §6.5) — yesterday static behind, today live in
   front, one shared price axis. The base library has a volume profile; two overlaid with
   a `profile_vs_prior` comparison is the custom part.

Plus the **data health panel** (§10.A), which is ordinary UI and not a charting problem.

### M14.3 The performance trap

**Text is the expensive part, not the cells.** At 60 visible bars × 20 price rows that is
~2,400 `fillText` calls per frame for the bid × ask numbers. At 60 fps that will not
hold.

Three mitigations, all required:

- **Redraw on data change, not on an animation frame.** The ladder publishes at
  `PUBLISH_MS`; the chart has no reason to run faster.
- **Cache completed bars to an offscreen canvas.** Only the forming bar changes, so
  blit the static region and redraw one bar.
- **Drop the numbers below a zoom threshold**, keeping cell colour and the imbalance
  highlight. Unreadable text is not information, and §6.5.5 already auto-switches to
  candles past `FOOTPRINT_MAX_BARS` (60).

---

## M16. Gamma regime: build it, but measure the sign before trading it

The owner asked for gamma regime specifically, noting that institutions trade on it.
**The mechanism is real; the input is the problem.**

**What is well documented:** short-gamma dealer hedging buys rallies and sells dips,
amplifying moves. Long-gamma hedging does the reverse and suppresses them. For a fund
that only buys options, **a negative-gamma regime is the environment it wants** and a
positive-gamma regime is the sideways market its whole volatility gate exists to avoid.

**What is not observable:** who holds what. GEX requires dealer positioning, and public
OI does not contain it.

### M15.1 The formula

```
GEX(K) = gamma(K) × oi(K) × LOT_SIZE × spot² × 0.01 × sign(K)
NetGEX = Σ GEX(K)
```

Rupees of dealer delta per 1% move. Gamma flip = the spot price where the recomputed
NetGEX profile crosses zero, scanning candidate prices and **recomputing each strike's
gamma at the candidate price** with IV held fixed (sticky strike).

### M15.2 The US sign convention almost certainly does not hold here

`dealer_gamma = +call_gamma − put_gamma` assumes customers sell covered calls and buy
protective puts. **SEBI's FY26 individual-trader study:**

| Category | Share of traders | Turnover (₹ cr) |
|---|---|---|
| **Only Options Buyer** | **93%** | 8,842 |
| Majorly Options Buyer | 4.2% | 3,374 |
| **Majorly Options Seller** | **2.1%** | 4,880 |

Indian retail buys calls **and** puts. If retail is long both legs, writers are short
gamma on **both**, dealer gamma is negative at every price, and **there may be no gamma
flip level at all** — the regime would be permanently amplifying, and the useful question
becomes how *much* short gamma and *where* it concentrates.

**Four reasons not to adopt that conclusion yet:** SEBI's sample excludes prop, FPI and
institutions — precisely the participants that matter; it covers the whole Equity
Derivatives Segment, not index options; trader counts are not gamma, and the 2.1% of
sellers did roughly **25× the turnover per trader**, so in rupee terms writers may
dominate; and writers hedge each other.

### M15.3 Compute three conventions, measure which is real

Publish `NetGEX` under all three every refresh:

- `DEALER_LONG_CALLS_SHORT_PUTS` — calls +, puts −. US default
- `DEALER_SHORT_BOTH` — both −. The SEBI-implied case
- `OI_CHANGE_INFERRED` — per strike from §4.3 buildup. Most honest, noisiest

**The test, Options Desk §4.4.8, costs no trades:**

```
regress realized_intraday_range ~ NetGEX_percentile + india_vix + prior_range + dte
```

Long gamma predicts **lower** realized range in the top NetGEX decile. Short gamma
predicts **higher** range in the top |−NetGEX| decile. **Adopt the convention whose
prediction actually appears, at significance, after controls.**

If none does: `GEX_SIGN_CONVENTION = NONE`, `v3` stays 0, every gamma field keeps
`UNVALIDATED_CONVENTION`, and nothing gates on gamma. **A measured null is a real
result** — it says Indian index gamma positioning is not recoverable from public OI,
which is worth knowing and worth not trading on.

### M15.4 Resolve the unit question first, because it hides

`GEX` multiplies by `LOT_SIZE = 65`. **That is correct only if `oi` is in contracts.** If
the Fyers feed reports OI in units, multiplying by 65 again overstates every figure
**65×**.

Check one liquid strike against the NSE website and record `OI_UNIT = CONTRACTS | UNITS`
in config.

**This bug would not announce itself.** The error is a constant multiple, so percentile
rankings would still look sensible and every regime would simply read as extreme.
**Percentile-based gating survives this bug invisibly** — which is exactly why it must be
checked directly, not inferred from whether the output looks plausible.

### M15.5 What gamma may and may not do, once resolved

- **It is a REGIME GATE.** It sizes and it permits. **It never generates a direction.**
- Positive-gamma regime with price between a call wall and a put wall → bias toward
  `NO_TRADE`. That is the pinned range the fund must stay out of.
- Negative-gamma regime with a break through a wall → the best environment a long-option
  buyer gets, because hedging then pushes price further the way it broke.
- Until §4.4.8 resolves it, gamma is **computed, published and ignored** by every
  decision path.

---

## M17. The Context Gate — a fired detector is not a trade

**Execution Desk §3.A, and it runs BEFORE the ECS is computed.** If it fails, conviction
is never calculated and the desk publishes `NO_TRADE` with the failing test named.

**Why a gate and not a weighting.** Location was one of five ECS families at weight 0.20,
which means strong flow could outvote it. That is precisely the trade this refuses. The
same absorption print means "buyers are defending" at support in an imbalanced market and
means **nothing at all** in the middle of a balanced range. Context is a precondition in
the logical sense: the quantities the ECS measures are not meaningful when it fails.

**Three tests, all must pass. No override** — not for a high ECS, not for a LIVE-tier
strategy, not on Risk Desk clearance.

### M16.1 Test 1 — Auction state (Indicators §6.7)

| State | What the fund may do |
|---|---|
| `IMBALANCE_UP` / `IMBALANCE_DOWN` | Initiative trades permitted |
| `BALANCE` | **Long premium refused.** The sideways market, where long options bleed |
| `TRANSITION` (B-shape) | **Only at `lvn_decision_price`**, the LVN between distributions. Nowhere else |
| `UNDEFINED` | No new entries. Covers 09:15 to ~09:45 (ER window, opening type) and anything matching no rule. Before `maturity >= 0.25` the **early** machine decides from prior-day value (Indicators §6.7.4), with `IMBALANCE_DOWN` as well as `UP` |

Measured two ways: **profile shape** (D = balance, TREND = imbalance, B = transition) and
the **Kaufman Efficiency Ratio** `ER = |net displacement| / Σ|bar moves|` over 30 bars.

**Rank ER by percentile against the same time of day across 60 sessions, never a fixed
threshold.** ER is naturally high at 09:30 and low at 13:00 — a raw cut-off would call
every lunchtime a balance and every open a trend.

The gap between the 35th and 65th percentile is deliberately left `UNDEFINED`. An auction
that is neither clearly rotating nor clearly travelling is not a state to trade on.

### M16.2 Test 2 — Location, and the level's ROLE must match

Within `CONTEXT_LEVEL_TOL_PTS` (10) of the **merged** level set, a value-area edge, a
naked POC, an unfinished auction or an open cluster zone. Proximity alone is not enough:

| Signal | At support | At resistance | Open space |
|---|---|---|---|
| Buyers absorbing | **Long CE** | Suspect — often the trap | **No trade** |
| Sellers absorbing | Suspect | **Long PE** | **No trade** |
| Accepted break up | n/a | **Long CE** | **No trade** — nothing was broken |

**A signal in open space fails regardless of strength.** There is nothing for it to be a
signal *about*. Record `level_id` and `level_role` on every entry: a trade whose level
cannot be named did not pass this test.

### M16.3 Test 3 — Multi-bar development (Orderbook §6.8)

**This is what the system was missing.** Detectors evaluate per snapshot and return a
boolean; that boolean is an observation, not a conclusion.

```
FIRED      → one bar. Logged, watched, NOT tradeable
DEVELOPING → recurred, below min_bars_context
CONFIRMED  → min_bars_context met within CONTEXT_BAND_PTS. Tradeable
STALE      → no reinforcement for STALE_BARS
```

| Concept | `min_bars_context` | Why |
|---|---|---|
| `absorption` | 2 | One heavy print is a print. Absorption is a level holding |
| `exhaustion` | 3 | And must FOLLOW a ≥3-bar impulse. Exhaustion with nothing to exhaust is noise |
| `stacked_imbalance` | 2 | Stacked within the bar **and** recurring across bars |
| `liquidity_sweep` | 2 | Sweep bar plus reaction bar. A sweep with no reaction is just a move |
| `unfinished_auction`, `single_print` | **1** | Exceptions — properties of one bar, not processes |

**Bars need not be consecutive**, but recurrence counts only within the price band.
Absorption at 25,420 and again at 25,480 is two observations, not one process — and
without the band key they would increment the same counter and confirm a process that
never happened.

**Publish `fired[]` and `confirmed[]` as separate arrays and never collapse them.**
`fired[]` drives the display so the owner sees live activity; `confirmed[]` is the only
thing the entry path may read. **`agent_digest` carries `confirmed[]` only** — an LLM
shown a list of fired signals will reason about it as actionable, because that is what
such a list looks like.

### M16.4 Measure the gate, because an over-tight gate is invisible

A gate that refuses everything looks identical to a quiet market from inside the system.

Publish per session: `signals_fired`, `signals_confirmed`, `context_rejections` by
failing test, `entries_taken`.

- **>95% rejection** → gate too tight or detectors too loose. The counts say which
- **<50% rejection** → it is not working; detectors fire far more often than context occurs
- **Zero entries for five consecutive sessions** → raise to the owner. A quiet week and a
  misconfigured gate must be distinguished deliberately, not assumed

### M16.5 It is a claim, not an axiom

Registered as `gate_context_precondition`, HYPOTHESIS tier, +0.30R claimed, 349 trades.

**Shadow-log every rejected signal with what the trade would have done.** Retire if
rejected signals would have performed as well as taken ones. **Check at 100 instances,
not 349** — the expected failure mode if this is wrong is that the gate removes winners
and losers in equal proportion, cutting trade count without improving expectancy, and
that is visible early.

Trial count is now **25**: BH threshold `p <= 0.00400`, expected max Sharpe from noise
**1.997 × SD(SR)**.

---

## M18. Strike affordability: search within the delta band, never below it

When the ATM premium does not fit the capital, search **down the delta band**, not out
of it. Options Desk §8.A.

**The band already gives a 3× cost range.** Nifty 25,000, IV 12%, 5 DTE, lot 65:

| Delta | Premium | Cost / lot | Theta %/day | Gain-to-cost at 15 pts |
|---|---|---|---|---|
| 0.65 | 227 | ₹14,773 | 5.6% | 8.73 ✅ |
| 0.50 | 140 | ₹9,105 | 10.0% | 7.64 ✅ |
| **0.35 floor** | 78 | **₹5,073** | 16.4% | 5.81 ✅ |
| 0.25 | 50 | ₹3,230 | 22.0% | 4.43 ❌ |
| 0.20 | 39 | ₹2,528 | 25.3% | 3.75 ❌ |

**0.65 → 0.35 cuts cost per lot by 66%.** That is the affordability lever, entirely
inside the existing rules. **Prefer the highest delta that fits, not the cheapest.**

**The 0.35 floor does not move, and two gates already in the system enforce it
independently:**

- **`MAX_THETA_PCT_PER_DAY`** — theta rises from 10.0% of premium at the money to 25.3%
  at delta 0.20, exactly the 25% same-day cap.
- **`MIN_GAIN_COST_MULT = 5.0`** — the decisive one. **Round-trip costs are mostly fixed
  and do not shrink with the premium**: brokerage is ₹20 per order either way. A ₹2,528
  position still pays ₹52 to round-trip, 2.1% of capital deployed against 0.7% for a
  ₹9,105 position. The multiple falls through 5.0 between delta 0.35 and 0.25.

So deep OTM is not merely lower-probability — **it is cost-inefficient in a way correct
direction cannot fix.** The counter-argument that percentage return per point of move is
higher for OTM is true and irrelevant: percentages of a position too small to clear its
own costs are percentages of nothing.

**Better levers first:** a nearer expiry (Nifty weeklies are every Tuesday, so one is
nearly always available — but check `theta_pct`), wait for lower IV (already blocked
above the 80th percentile), fewer and more selective trades, more capital.

**Never** widen the delta band in config to solve affordability — that turns a sizing
constraint into a permanent, invisible expectancy change. Return `NO_AFFORDABLE_STRIKE`,
publish the cheapest strike that would have qualified and its cost, and stop.

---

## M19. Feed questions to resolve in the first session

| Question | What it blocks |
|---|---|
| ~~Does Fyers Prime return data for expired option symbols? (V10)~~ | **RESOLVED — YES.** Expired F&O Contracts Data APIs exist under `/data/history/fno/expired` since 6 Sep 2026, with Greeks via `include_greeks` since 1 Oct. See M11.4. The remaining test is whether `include_greeks` returns IV directly, which would delete the Black-Scholes inversion step |
| Does the TBT socket supply **individual trade prints with sizes**, or only cumulative volume per update? | Whether bubbles mean `LARGE_PRINT` or `VOLUME_BURST` |
| Is the Options Desk realized-volatility estimator **range-based** (Yang-Zhang / Garman-Klass) or close-to-close? | `opt_vrp_timing`. Close-to-close understates volatility and would systematically overstate VRP |
| Is the computed **gamma sign convention** correct? | `opt_gamma_regime`, currently `blocked: true`. A gate on an inverted sign gives exactly the wrong answer every time |

---

## M20. What success looks like

**Two to four of 24 trials reaching LIVE is the expected and correct outcome.**

At 24 trials the Benjamini-Hochberg threshold at `q = 0.10` requires the top-ranked
strategy to clear `p <= 0.00417`, and the expected maximum Sharpe from pure noise is
**1.980 × SD(SR)**, with SD(SR) estimated from the fund's own trade distribution
rather than from theory.

**A registry where twelve succeed is a bug report against the validation machinery,
not good news.** Instruct the agents to raise it as one.

---

## M21. Autonomy boundaries

Five gates stay human, by design:

1. Hard halts — max drawdown, monthly loss, negative expectancy, reconciliation
   failure. These fire when the system has *evidence it is malfunctioning*, and an
   agent that can clear its own "you have no edge" halt will clear it.
2. `LIVE_TRADING_ENABLED` and the PAPER/LIVE switch — going live is the owner's act, confirmed
   each session (M28). No agent can move the switch.
3. Raising a risk limit (`RISK_OVERRIDE_ACK`) — the one setting that can undo every
   other control.
4. Strategy promotion to LIVE, first three months.
5. Fyers re-authentication each morning before 09:15 — owner-confirmed.

Everything else runs unattended: ingestion, detection, entry, sizing, execution,
management, post-session analysis, lesson writing, config tuning within bounds, and
soft-halt resume.

**The frontend is a window, not a control panel.** Agents read Supabase directly;
they do not drive the UI.

---

## M22. Prohibitions carried from the review of outside strategy lists

- **No spoofing or DOM-manipulation signals.** With 50-level aggregated depth and no
  order identifiers there is no way to distinguish quote management from anything
  else. Pulled quantity feeds `persistence(L)` and the ladder display **only**, and
  must never generate, size or veto a trade. Do not label it spoofing, layering or
  manipulation anywhere — output, logs or UI.
- **No scalping microstructure plays.** Rejected on three independent grounds:
  mandate (`MIN_TIME_STOP_MIN 15`, `MIN_TARGET_PTS 15`, `MIN_GAIN_COST_MULT 5.0`),
  capability (latency arbitrage over a retail broker websocket is not a strategy),
  and legality (DOM flipping and front-running passive orders describe placing orders
  without intent to execute).
- **No short legs, spreads, written premium or delta-hedged gamma.** This excludes
  most of the institutional volatility literature — dispersion, variance swap
  replication, gamma scalping, calendars, risk reversals, all premium selling. Agents
  will meet these constantly; they are out of scope and no expected value makes them
  registrable.
- **No unfiltered breakout entries.** Nifty ORB over 806 sessions: nine variants, all
  losing, win rates 14-34%, Sharpe -1.39 on the most popular, losing in every one of
  four years, with 83% of breakouts closing back inside the range.

---

## M23 — Expectancy work: two validation tests and four changes

The target is **expectancy, not win rate.** A long-option book raises its win rate only by
taking profit earlier, which cuts the right tail that pays for every loser. At
`p=0.35, w=3.0R, l=1.0R` expectancy is +0.40R; a 70%-win version of the same book earns
+0.015R. **Build nothing that raises the win rate by shortening winners.**

### M23.1 Two gates that must exist before LIVE

Both are tests of assumptions the fund already relies on, so both can invalidate parts of
it. Build them first.

- **ECS calibration** (Strategies Desk §7.A.3). Nothing currently checks that a higher
  conviction score means a higher win rate. Bucket by ECS decile, fit
  `win_rate ~ a + b × ECS`, require `b > 0` significant **and** Spearman
  `rho >= CALIB_MIN_RHO`. `ECS_CALIBRATED` gates LIVE promotion and conviction sizing. If
  no family predicts at n≥200, **halt new strategy promotion — do not re-weight**, because
  re-weighting after seeing outcomes is a new hypothesis and consumes an `N_TRIALS`
  increment.
- **Loss autocorrelation** (Risk Desk §1.3A). `base_risk_pct = 1.84%` assumed independent
  losses. Every position is long Nifty optionality, so clustering is likely.
  `k_eff = k(1+r₁)/(1−r₁)`; at `r₁ = 0.20` the 12-loss assumption becomes 18 and risk falls
  to 1.23%. **The adjustment is one-way:** clustering lowers risk automatically,
  anti-clustering may only raise it with `RISK_OVERRIDE_ACK`. Until 100 trades exist, apply
  `AUTOCORR_PRIOR_HAIRCUT = 0.85` → 1.57%.

### M23.2 Four changes, in build order

1. **Spread in strike selection** (Options Desk §7.A). Sixth score weight `w6 = 0.15` with
   `w1..w5` rescaled by ×0.85, plus `HARD_SPREAD_REJECT = 0.08` during selection. On a ₹150
   premium a 6% spread is ₹585/lot — **nine times the round-trip brokerage**, and nothing
   previously selected against it. Spread is the **median over `SPREAD_SAMPLE_SEC`**, never
   one quote.
2. **Fill-quality feedback** (Execution Desk §7.6A). Compare the expectancy of mid fills
   against chased fills per strategy. **If chased fills are worse, raise `ECS_MIN` — never
   widen `MAX_SLIP_PCT` or cross sooner.** A setup that will not fill at the mid is a
   crowded setup, and the non-fill is free information. Check the spread first:
   `FILL_QUALITY_SPREAD_CONFOUND` means it is a §7.A strike problem, not an execution one.
3. **Entry timing** (Execution Desk §7.1E). IMMEDIATE or RETEST, default IMMEDIATE. On a
   48-point stop, entering 10 points better is **+20% R**. `WAITING_RETEST` holds **no
   broker order and no approved lots** and re-gates every cycle — a resting limit would
   fill into a dead thesis with nothing able to stop it. Log `retest_touched`: it separates
   "the retest was worse" from "the retest never happened", which call for opposite fixes.
4. **Conviction-scaled sizing** (Risk Desk §4.2A). Build it **inert**. It unlocks only when
   `ECS_CALIBRATED` is true *and* `base_lots >= CONVICTION_MIN_LOTS`, which needs roughly
   ₹20 lakh at a ₹150 premium. Scaling size by an unvalidated score is how a profitable
   system becomes an unprofitable one quickly.

### M23.3 Selectivity composes in exactly one place

Three mechanisms raise `ECS_MIN` and none knows about the others: the early-session context
bump (0.05), the Risk Desk's `SELECTIVITY_BUMP` (0.10), and the new per-strategy
fill-quality raise (up to 0.06). **Stacked on 0.70 that is 0.91, which nothing clears** —
the fund would stop trading while every component reported itself healthy.

- Compose them additively in `ECS_MIN_eff(strategy_id)` only, cap at
  `ECS_MIN_HARD_CEILING = 0.82`, publish every contributing term on each decision line, and
  raise `SELECTIVITY_SATURATED` as a **dashboard warning**. A gate that drifts closed
  silently is worse than a halt, because a halt is visible.
- Only the per-strategy raise persists across sessions. Fund-wide bumps reset on START.
- `ECS_SIZE_FULL` is 0.80 and `ECS_MIN_eff` can reach 0.82, so
  `span = ECS_SIZE_FULL − ECS_MIN_eff` can go **negative** and invert conviction sizing —
  half size for the best trades, full size for the marginal ones, with no error raised.
  Guard with `CONVICTION_MIN_SPAN = 0.05`.

---

## M24 — Nine analysis-layer bugs, and the pattern behind them

Six of the nine were **degenerate-input failures**: a formula correct on well-behaved input
that returns a confident, in-range, **wrong** number on input the system will certainly meet.
Build to this rule throughout:

> **Decide what every formula returns when its input degenerates, and make that answer
> `null`.** A null fails closed through the gates that already exist. A confident number does
> not, and nothing downstream can tell the difference.

### M24.1 The two that would have cost money first

- **ER is maximal on a dead feed.** `ER = net / path` is scale-free, so a feed that moved one
  tick in thirty minutes scored **1.000** — identical to a perfect 45-point trend — ranked at
  the 100th percentile, set `auction_state = IMBALANCE_UP`, and satisfied arming. Guard on
  **absolute movement**, not the ratio: `ER_MIN_PATH_PTS` and `ER_MIN_NET_PTS`, both derived
  from `ATR_1min`, never typed in.
- **The ECS violated its own independence premise.** `F_location` and `F_chain` each read
  `sign(F_trend)`, so three of five families moved together. Because it was a `sign()`, a
  0.002 change in trend swung ECS by **0.0785** across `ECS_MIN` — 39× amplification, worst
  in chop, which is the regime the system is built to avoid. Shape and gamma regime are
  **not directional**; they only became directional by borrowing another family's sign. They
  now apply as a direction-neutral multiplier `RM` after the product, and an **independence
  assertion runs at startup**: if any family score references another, halt.

### M24.2 The underlying reference is per-expiry

Options are priced off the forward **for their own expiry**. `fp` is right for a monthly and
wrong for a weekly, and this fund trades weeklies including on expiry day. A weekly expiring
today has its forward at **spot**; `fp` carries up to four weeks of carry, 30–80 points, which
is one to two strike intervals. The old fixed `fp` put ATM a full strike out, displaced the
gamma peak on the day gamma is sharpest, and made the arbitrage filter demand the basis on top
of true intrinsic — **excluding the correctly-priced ATM call from two hours before expiry, and
logging it as a bad quote.** Implement `underlying_ref(expiry)`, publish `basis = fp − spot`
every refresh, and establish `FP_IDENTITY` at runtime rather than carrying it as an assumption.

### M24.3 Publish levels, never comparisons

Any field that compares price to a level is computed at the publisher's snapshot price and is
wrong the moment price moves — a **step** error, not one proportional to age, so no freshness
factor catches it. Nifty covering 30 points in 30 seconds is ordinary and flips a value-area
side.

- Publishers emit **prices**: `poc`, `vah`, `val`, `vwap.value`, level and magnet prices.
- Any precomputed comparison is named **`*_at_snapshot`**, carries `snapshot_price`, and is
  **display-only**. The name is the safeguard, so no consumer has to remember the rule.
- Consumers recompute every position, side and distance on live price at evaluation time.
- The one exception is `profile.shape`: a property of the distribution, not of price, so there
  is nothing to recompute. That is also why it belongs in `RM` rather than in a family term.

### M24.4 A quality label that no consumer reads is not a safeguard

Trade-side classification is **inferred**, and 75% of Flow plus 45% of Book depend on it, so a
systematic error moves both at once — and a geometric mean punishes disagreement, while two
families wrong together agree perfectly. Compute `CQ_JOINT` from the per-print quality and use
it to **shrink both supports toward 0.5 by the same factor**. Shrinking toward neutral is the
right operation for a doubtful input; scaling it down is not.

**But damping never touches a veto, gate or threshold.** At `CQ_JOINT <= 0.60` a damped support
cannot reach `VETO_SUP`, so damping the veto inputs would silently disable the safety rule
written for exactly that case. **Uncertainty makes the fund more cautious, never less.**

### M24.5 Order of operations in the ECS

```
1. F_i(d)   2. sup_i(d)   3. damp flow+book   4. Π sup^w
5. × MISSING_PENALTY^k    6. × RM             -> ECS_final vs ECS_MIN_eff
```

Damping and the geometric mean **do not commute** (0.6997 vs 0.6723 on a representative input
— a difference that straddles `ECS_MIN`). `RM` is last so a missing family cannot change the
regime penalty. `RM` must never depend on `d`: `sup_i(d)` already multiplies by `d`, so a
direction term would square to 1 and become a bonus that supports both directions equally.


---

## M25 — The app must not crash when there is no data

On day one at 09:15 almost nothing exists: no profile, no ER window, no percentiles, no prior
levels, no IV series, no calibration. **Build for that as the normal case, not the edge case.**
Full specification in `SYSTEM_ARCHITECTURE.md` §3.B.

### M25.1 Enforce inputs; do not guard outputs

Do **not** write a zero-check at each quotient. There are several hundred computed fields and
that is several hundred chances to forget one. Instead make the node registry's `depends_on`
a **precondition the runtime enforces**:

```python
@node("flow.F_flow", family="FLOW",
      depends_on=["cvd.slope", "flow.FI_60s", "ofi.window", "flow.divergence"])
def f_flow(cvd_slope, fi, ofi, divergence): ...
```

If any dependency is absent or null the function is **never called**; the node publishes
`null` with `missing: [...]`. Function bodies are then written as if inputs exist, because by
the time they run they do. The same `missing` list feeds the health panel's named variables,
the ECS `MISSING_PENALTY` count, and maturity reporting — one mechanism, three uses.

### M25.2 Three outcomes, and zero is never one of them

`value` · `null + missing[]` (cold start) · `null + degenerate` (zero denominator,
insufficient path, empty bucket). **Missing and degenerate are handled identically
downstream**, so no consumer has to ask why a number is absent in order to behave safely.

### M25.3 Declare null polarity — the safe default flips

A null compared with a threshold is a **refusal in a gate** and a **pass in a veto**. Every
gate, veto and limit declares `on_null: REFUSE | BLOCK`; **`on_null: PASS` is forbidden** and
a construct with no declared polarity fails DAG validation at startup, not at 09:14. For
absent data the only correct direction is toward not trading, everywhere.

### M25.4 A desk exception must not reach the feed

Each desk recomputes inside its own try/except. On exception: mark the desk `DEGRADED`,
publish null with `reason=EXCEPTION`, log, surface on the panel, **continue the loop** — a
desk that throws becomes a desk that is missing, which the system already handles. The feed
client and execution gateway are the two exceptions: an unhandled error in either escalates
to `HARD_HALT` and flattens, because neither can be degraded and still be correct.

### M25.5 The readiness ladder, and the accumulation rung must look calm

`BOOT → PREPARING → READY → ACCUMULATING → ARMED → TRADING`, derived and shown on the
dashboard (START moves BOOT to PREPARING — M27.1).
Day one spends its first thirty minutes on `ACCUMULATING`, and the panel must read
"ER window 18/30 bars", "percentile source: NONE, needs 200 samples" — **not a wall of red.**
An operator who cannot tell normal accumulation from a fault will either ignore real faults
or switch the system off on day one. Degradation runs the ladder backwards: losing the socket
drops to rung 1 and closes positions through the normal exit path rather than throwing.

### M25.6 Never substitute a default

Not `0`, not `0.5`, not last week's value, not an interpolation. A missing percentile does
**not** fall back to an absolute threshold — that is how a system ends up trading on numbers
nobody calibrated. And never arm on a clock: arming is a statement about input maturity, so on
a thin day it arrives late, which is correct behaviour and not something to tune away.

---

## M26 — Agents trade through tools: every formula is code, and the LLM calls it

**Read `FUNCTION_CATALOG.md` before writing any desk code.** It indexes every computation in
the seven desk prompts — tier, cadence, null behaviour, and the section that defines it. This
section holds the rules for building them.

### M26.1 Why, in three numbers from the prompts themselves

The prompts set the cadence the agents must decide at, and no LLM can keep up with it:

- `MANAGE_EVAL_SEC = 1` and `ENTRY_EVAL_SEC = 2`. **An LLM call takes 2–30 seconds**, so an
  LLM-run stop check is 2–30× late, every time.
- At the prompts' cadence the entry loop alone costs **about 1 billion tokens a month even with
  prompt caching**. The planned Grok budget was about 13 million: **78× short.**
- 0.7110 enters a trade and 0.6765 does not. **An arithmetic error of 0.035 changes the
  decision.** In the 2025 Alpha Arena real-money contest, four of six frontier models trading
  raw numbers without tools lost money; the organiser concluded LLMs "do not handle numerical
  time series data well."

**So the agents do trade, and they do it the way agentic AI works in practice: they call code
that computes, the way Claude Code writes and runs code rather than doing arithmetic in its
head.**

### M26.2 Arithmetic is code — the rule

**No LLM ever computes a number that a function can compute.** Every formula, threshold test,
classifier, score, gate, state machine and lifecycle in the desk prompts is implemented as a
tested function. The LLM reads their outputs and reasons about them; it never reproduces them.

**One implementation, two consumers:**

| Consumer | Calls | How often | Example |
|---|---|---|---|
| **The engine** | every T0/T1 function in the catalog | thousands of times a session | `ecs_final(+1)` every 2 s |
| **The agent** | the small T2 tool surface (catalog §10) | a few times an hour | `get_ecs_breakdown(...)`, `whatif_ecs(...)` |

**The agent's tools call the same functions the engine calls.** `whatif_ecs` is `ecs_final`
with overridden inputs, not a separate implementation. If an agent tool ever computes something
itself, a second definition now exists and the two will drift.

### M26.3 The function contract — every function, no exceptions

1. **Declared inputs.** Each function registers its `depends_on` in the node registry
   (SYSTEM_ARCHITECTURE §2.1). **The runtime checks them before calling** (§3.B.1); the body is
   never invoked with a missing input.
2. **Three outcomes:** `value`, `null + missing[]`, or `null + degenerate`. **Never 0 or NaN as
   a stand-in for absence.**
3. **Declared null polarity:** `VAL`, `REFUSE`, `BLOCK`, `DISP` or `HALT`. **`PASS` does not
   exist.** A gate without a declared polarity fails startup validation.
4. **Declared units.** Ratios are fractions in [0, 1]. `_PCT` constants hold fractions.
   `_PCTILE` constants hold ranks 0–100. Points, rupees, lots and seconds are named in the
   signature or the type. `%` appears only in display strings (catalog §13).
5. **Deterministic.** Same input, same output. Anything random — the bootstrap, any resampling
   — takes an explicit seed, which is logged.
6. **Pure where possible.** T0 and the computational core of T1 do no I/O. Feed reading,
   database writes and broker calls live at the edges, so every formula can be tested without
   a market.
7. **Versioned.** Every published value carries `calc_version` (Indicators §8.10). A formula
   change bumps it; lessons on the old version are invalidated (Memory §10.B.1).
8. **One definition per quantity.** `spread_frac`, `percentile_rank`, `robust_z`,
   `black76_greeks` and every other T0 function exist **once**. Desks import them.

### M26.4 Never invent a threshold

**If a desk prompt names a concept and gives no threshold, stop and raise `SPEC_GAP`.** Do not
pick a plausible number and carry on. That is precisely how a system ends up trading on a value
nobody chose, and it is invisible afterwards because the code looks complete.

Building the catalog found fifteen such gaps, and **two sat directly in the trade path**: the
profile-shape classifier, which feeds `rm_shape` on every trade, and the opening-type
classifier, which feeds `auction_state` and so the Context Gate. All fifteen now have written
definitions (catalog §12). Values marked **provisional** are used exactly as written, published
with a `*_provisional: true` flag, and fitted before LIVE. **Provisional means "decided and
flagged", never "make something up."**

### M26.5 The build checks — run on every build, fail the build on any miss

| Check | Catches |
|---|---|
| **Collision scan** — every constant has one value across all prompts and code | `MAX_SPREAD_PCT` was 2.5 in one section and 0.04 in another, in different units |
| **Unit range** — every `_PCT` constant loads in [0, 1] | A percentage compared against a fraction. `MAX_UNCLASSIFIED_PCT = 10` against a computed 0.10 never fires |
| **Weight sums** — every weight vector sums to 1.00 | Indicators §11.A.1 |
| **Family independence** — no ECS family score reads another | The `sign(F_trend)` leak (Execution §4.2A.3) |
| **No `PASS`** — no gate or veto treats null as satisfied | SYSTEM_ARCHITECTURE §3.B.3 |
| **Coverage** — every catalog entry has an implementation and a test; every formula-bearing section maps to a catalog entry | A formula left behind in prose for the agent to compute |
| **Reference validator** — no `§` reference or constant name points nowhere | The G-series, 55% of which were self-inflicted dangling references |

### M26.6 The tests are already written — in the prompts

**Every desk prompt ends with an "Acceptance tests" section.** Each test becomes an automated
test against the catalog functions, not a checklist a person reads:

Orderbook §16 · Indicators §13 · Options §13 · Execution §16 · Risk §12 · Strategies §15 ·
Memory §13.

And the worked numbers throughout the prompts become **golden unit tests**. These are the
values the code must reproduce exactly:

| Function | Golden value |
|---|---|
| `ecs` | Execution §4.3 table: 0.500, 0.750, 0.763, 0.725, 0.606, 0.596, 0.348 |
| `regime_multiplier` | Reproduces the old formulation within 0.0009 across all 15 shape × gamma cases |
| `ecs_final` order | Damp-then-product 0.6997 vs product-then-damp 0.6723 on the M24.5 input — order matters |
| `family_veto` | Uses raw supports; at `CQ_JOINT` 0.60 a damped support could not reach 0.20 |
| `efficiency_ratio` | One tick in 30 bars → `null`; rotation → 0.032; clean +45 trend → 1.000 |
| `base_risk_pct` | DD 0.20, k 12 → 1.84%; `r₁` 0.20 → `k_eff` 18.0 → 1.232%; haircut → 1.57% |
| `barrier_touch_prob` | The retired 8-point stop is touched by noise 83% of the time in 15 minutes |
| `z_noise` | P = 0.20 → 1.282 |
| `expected_max_sharpe` | N = 25 → multiplier 1.997; BH threshold p ≤ 0.00400 |
| `underlying_ref` + `atm_strike` | Weekly expiry, spot 26,000, basis 40 → ATM 26,000, not 26,050 |
| `sanity_filter` | Same day, 120 min out, basis 30: the 26,000 CE at fair 28.2 must **pass** |
| `ecs_min_eff` | 0.70 + 0.05 + 0.10 + 0.06 = 0.91 → capped 0.82, `SELECTIVITY_SATURATED` raised |
| `conviction_mult` | `ECS_MIN_eff` 0.82 vs `ECS_SIZE_FULL` 0.80 → span −0.02 → guarded to 1.0 |
| `detect_bar_delta_divergence` | Prior −300 → `null`, not `false` |

**Replay tests** run the full engine over recorded sessions and compare every decision to the
previous build. A change to any function that alters a historical decision must be intended,
named in the commit, and bump `calc_version`.

### M26.7 The agent tool surface

Catalog §10 is the complete list. Three properties are non-negotiable:

- **Read, what-if, and bounded actions only.** No tool places, modifies or cancels an order,
  sets a stop, sizes a trade, presses START or STOP, or changes a risk limit. The agent process
  holds no broker credentials, so this is true by construction.
- **The entry veto is the agent's one seat in the trade path**, and it can only refuse.
  `AGENT_VETO_MODE` starts at **`SHADOW`**: consulted on every proposal that clears every gate,
  verdict logged, not applied. Promote to `ENFORCE` only when the shadow log shows vetoed
  proposals had materially worse realised expectancy. **An agent that vetoes at random would
  cut trades without improving expectancy, and only the shadow log can tell those apart.** The
  verdict is issued when the setup forms and read from a cache at entry; the loop never waits
  for the model, and no verdict ready is a refusal (M33.3).
- **Parameter proposals apply next session, after owner approval.** Never mid-session.

### M26.8 The runtime prompts shrink, because the formulas move into code

The seven desk prompts total **about 154K tokens**. They are the **build specification** —
what Claude reads to write the code. They are **not** what each agent receives at runtime.

Once a section's formulas are implemented, the agent's runtime prompt replaces them with the
tool that computes them. "ECS is a weighted geometric mean of five supports, where…" becomes
"call `get_ecs_breakdown`." What remains is the mandate, the judgment rules, the tool
descriptions, and what the agent may and may not do.

**Cap each runtime agent prompt at `RUNTIME_PROMPT_MAX_TOKENS` (default 8,000)**, enforced in
code. This is what answers the concern about resending 60–190 KB prompts: **they were never
meant to be resent.** They are built once, into functions, and the agent carries only what it
needs to use them.

### M26.9 What "trade faster" means in this design

- **The engine decides in milliseconds**, because every decision is arithmetic on values
  already in memory.
- **The agent answers in seconds instead of tens of seconds**, because it reads computed
  numbers through tools rather than reasoning over raw data, and its prompt is a few thousand
  tokens rather than tens of thousands.
- **The agent is accurate**, because it never produces a number — it only interprets ones that
  tested code produced.

### M26.10 Build order

1. `core` maths (catalog §1), with its golden tests — everything depends on it.
2. `ob` feed, book, classification, footprint — verified against the replay recorder.
3. `ind` VWAP, profile, shape, ER and auction state.
4. `opt` chain filters, `underlying_ref`, levels, volatility regime, strike selection.
5. `exe` families → ECS → gates → order mechanics → position management, **trading nothing**,
   decisions logged for a week.
6. `risk` sizing, limits, reconciliation.
7. `strat` and `mem` offline jobs.
8. The T2 tool surface.
9. The agent veto in `SHADOW`.

Each step ships with its acceptance tests passing. **No step uses an LLM to compute anything.**

### M26.11a Two architectural rules the catalog forced into the open

**1. There is exactly one entry path: the Execution Desk.** No other desk places, proposes or
emits an order. The Orderbook Desk used to define an `OrderIntent` on Nifty **futures** with
`BUY|SELL` and its own two-signal rule — a second route into the market that skipped every gate
the fund has, and could short futures. It is retired (Orderbook §12.3). **The coverage check
(M26.5) must assert that only `exe.send_order()` reaches the broker.**

**2. The paper/live gate sits in the function that sends the order.** It did not exist there:
`LIVE_TRADING_ENABLED` was checked upstream on proposals, never at the broker call. Now
`send_order()` asserts `effective_mode` itself (Execution §6.2B.7), and LIVE requires the config
flag, an explicit LIVE choice at this session's START, the maturity gate, a strategy in
`LIVE_PROBATION` or `LIVE`, and a calibrated ECS — for **new** trade groups. Every later order
on a group (exit, stop, scale-out, flatten) routes in the mode the group was opened in, which
is immutable (Execution §6.2B.7, M27.3). **A safety check belongs at the last step before the irreversible action.**
Upstream checks are welcome and never relied on.

### M26.11 Configuration introduced by this section

`AGENT_VETO_MODE` (**`SHADOW`**; `OFF | SHADOW | ENFORCE`; promoting to `ENFORCE` is an owner
action, logged), `VETO_TTL_SEC` (**120**; a pre-issued verdict's lifetime — `VETO_TIMEOUT_SEC` is retired, M33.3),
`RUNTIME_PROMPT_MAX_TOKENS` (**8,000** per agent, enforced in code), and the `SPEC_GAP` build
flag, raised whenever a prompt names a concept with no threshold. All other constants are
listed in their desk prompt's configuration section; the catalog indexes them.

---

## M27 — START prepares the session; and the bugs the last two rounds introduced

### M27.1 What START means — owner definition

**START tells the system to prepare for today's session.** Live data streams from 09:15 IST.
START is pressed **before** that — recommended by **09:00** — so that when the first tick
arrives every pre-trading check has passed, every historical input is loaded (previous-day
volume profile, value area, VWAP, naked POCs, calibration tables, IV history), and every
feed is connected and waiting. **START does not mean "trade now"**: entries begin by
themselves once arming is reached (Execution §3.A.1a), normally ~09:45. Full specification:
Execution §6.2B.1.

Build it as **`prepare_session()`**, which calls one `prepare()` hook per desk in the
sixteen-step order of Execution §6.2B.1.1 and publishes every step to the health panel:

| Blocking — START fails if any fails | Non-blocking — the feature is IMMATURE, START proceeds |
|---|---|
| Auth · calendar and session type · symbol master · pre-flight gates · broker reconciliation and capital · strategies registry · mode choice · feed connection | Gap repair · prior-session levels · calibration tables · IV/VIX history · closing-hour row · pre-open analysis · morning read |

**The blocking set is exactly what the fund cannot trade correctly without.** Everything else
routes through the maturity register (Indicators §7.0), so day one prepares successfully with
most history empty. That is the first week, not a failure.

**Readiness ladder** (SYSTEM_ARCHITECTURE §3.B.5): `BOOT → PREPARING → READY → ACCUMULATING
→ ARMED → TRADING`. `READY_DEADLINE` is 09:14:00; a later finish raises `READY_LATE`.
`TRADING_ARMED` now means *authorised and prepared* — set when preparation succeeds, never
on the press.

**Three edge cases, all specified:**

- **Late START** (after 09:15): connect feeds first, backfill today's candles through the
  Historical Desk, rebuild candle-derivable state as MIXED tier, leave every live-only
  quantity for the missed interval null, and label every decision `LATE_START`.
- **Muhurat and special sessions:** START runs as `INGEST_ONLY` — recorded, never traded.
  The old outright refusal made the "ingest every session" rule impossible.
- **Process restart mid-session:** management resumes without START; new entries need START
  again. A position from a **prior session** is still a refusal.

### M27.2 The two architectural defects — already fixed, now adapted to START

Both were fixed last round, and remain fixed:

1. **Exactly one entry path.** The Orderbook Desk's futures `OrderIntent` is retired
   (Orderbook §12.3). Its residual `mode` field and `action = NO_TRADE` wording are now
   removed too — a desk with no order path has no mode.
2. **The paper/live gate is in `send_order()`** (Execution §6.2B.7). Re-checked against the
   new START: the mode is chosen at START step 13, and the Options Desk's duplicate
   "live requires approval token" rule is removed, so **one function owns the decision**.

### M27.3 New bugs found in the deep re-check, and fixed

**Introduced by the paper/live gate (last round):**

| # | Bug | Consequence | Fix |
|---|---|---|---|
| 1 | "LIVE to PAPER is immediate" plus `send_order` asserting `effective_mode` on **every** call | A live position's stop moves and exit would route to the paper book. The broker position stays open, unmanaged, behind only the backstop | `group.mode` is set at entry and **immutable**; every order on an existing group routes in that mode. Exits are never gated by entry conditions |
| 2 | `effective_mode` required `state == LIVE` | `LIVE_PROBATION` — *live at reduced size* — could never trade live, so no strategy could ever finish probation or reach LIVE | `state in {LIVE_PROBATION, LIVE}` |
| 3 | Paper fills "excluded from every expectancy figure and calibration input" | Promotion needs 40 paper trades; `ECS_CALIBRATED` needs ≥ 200 outcomes. Neither could ever be met — **a deadlock** | Paper is **evidence, not capital**: it feeds promotion, calibration and `r₁`; never capital, limits, goal, sizing expectancy or fill quality (Execution §6.2B.7.1). Separate paper ledger (Risk §2.2A) |
| 4 | No paper fill model | Paper results would be whatever the implementer assumed, usually fills at every touch | `PAPER_V1`: limits fill only when the far touch reaches them, marketable orders pay the touch plus a tick, SL-L can miss on a gap, full costs |

**Introduced by the expectancy and analysis fixes:**

| # | Bug | Consequence | Fix |
|---|---|---|---|
| 5 | Shape is null until ~10:15 on every session → `rm_shape = 0.92`, stacked on `CONTEXT_EARLY_ECS_BUMP` | Every early trade needed ECS ≈ 0.815, at the 0.82 ceiling | `rm_shape = 1.0` while `state_source = PRIOR_PROFILE`; 0.92 only for a genuine fault (Execution §4.2A.4) |
| 6 | D-shape gate `shape == D AND weak trend` with shape null under `on_null: BLOCK` | Every weak-trend entry before ~10:15 refused, for a reason about the clock | Early, `shape == D` reads as `auction_state == BALANCE` |
| 7 | `on_null` applied per input of compound gates | Absent inputs overrode present ones that already decided — systematic over-blocking at the open | **Kleene three-valued logic**; `on_null` applies to the final result only (SYSTEM_ARCHITECTURE §3.B.3a). Never weakens a safeguard |
| 8 | ADX(14) fixed to **5-minute** bars | Null until ~11:35 every day — gate 4 and the sideways detector ran without it all morning | 1-minute bars, ready ~09:43; thresholds refitted (Options §5.7) |
| 9 | `FP_IDENTITY` resolved "at startup" | Before 09:15 it compares yesterday's closes, and could lock in the wrong identity for the session | First live chain refresh at or after 09:15; `PENDING` until then |
| 10 | Confluence families named nowhere | The normaliser had nothing to count | Five families; `EM_BAND` and `MAX_PAIN` excluded (Options §4.8) |

**Found during the scan, predating these rounds:**

| # | Bug | Fix |
|---|---|---|
| 11 | Risk Desk config held `OPEN_BLACKOUT_MIN` **15** against the owner's 20 — missed by the old collision scanner, which did not parse the `NAME value` format | 20; scanner rebuilt (M27.4) |
| 12 | §6.2B.4 classified expiry days "ingest only" while `TRADE_SESSION_TYPES` includes EXPIRY | Expiry: START permitted under §6.2B.3 |
| 13 | Orderbook §6.10 said `STATS_SESSION_TYPES = [NORMAL]` and returned `NONE` after any expiry — every Wednesday would start like day one | Prior = most recent same-type session, else most recent eligible; Muhurat skipped |
| 14 | Execution §8.6 scaled out at 1.5R **and moved the remainder to breakeven** — against §8.5A, which scales at 1.0R and forbids breakeven stops | Scale at `SCALE_OUT_R` (then 1.0R), reduce protection by the same lots, keep the original stop. Owner later set **2.0R** (M32) |
| 15 | §3.A.1 said prior-day-level trades were "permitted from 09:16"; arming binds at ~09:45 | Text corrected; the blackout study now measures 09:15 → `effective_arm_time` |
| 16 | Orderbook chart backfill called the Fyers history API directly | Routed through the Historical Desk, which owns the request budget |
| 17 | Three `_PCT` defaults written as percentages (`MAX_THETA_PCT_PER_DAY` 25%, `MAX_UNCLASSIFIED_PCT` 10%, `SCALE_OUT_PCT` 50%) | Fractions, per the unit rule |
| 18 | Memory pre-session briefing due "by 09:00" — impossible if START is pressed at 09:00; regime briefing at 09:30–09:35, before `auction_state` can resolve | Built in START preparation; regime briefing fires on the first resolved `auction_state` (~09:45) |
| 19 | `ob_preopen.md` extended the opening blackout "from 15" | From 20, the owner rule |

### M27.4 The collision scanner must parse every format the prompts use

The scanner that missed bug 11 matched `NAME (value)` and `NAME = value` only. The Risk Desk
writes its defaults as `` `NAME` value, `` in a comma list. **The build check (M26.5) parses
all six forms** — `NAME (value)`, `NAME (… default value)`, `` `NAME` value ``, `NAME value,`,
`NAME = value`, and YAML `NAME: value` — and treats any constant with two live values as a
build failure. Lines that describe a retired or previous value are exempt only when they say
so in words (*was*, *previously*, *retired*).

### M27.5 Configuration introduced

`START_RECOMMENDED_BY` (09:00), `READY_DEADLINE` (09:14:00), `PREFLIGHT_TIME` (08:45, dry run
only), `prepare_ready_at`, `READY_LATE`, `LATE_START`, `INGEST_ONLY`, `group.mode`,
`PAPER_FILL_MODEL` (`PAPER_V1`), `PAPER_SLIP_TICKS` (1), `FP_IDENTITY = PENDING`,
`SCALE_OUT_R` (2.0 since M32), and `ADX_PERIOD` on 1-minute bars.

---

## M28 — The PAPER/LIVE switch and the split trading journal (owner rule)

**Build a PAPER/LIVE switch in the web app, beside START and STOP**, and a trading journal
whose paper and live results live in separate sections with filters. Full specification:
Execution §6.2B.7.3 (switch), Memory §4.5A (journal), Orderbook §10.A.6 (display), Risk §2.2A
(ledgers).

### M28.1 The switch

- **Owner-only.** No agent, tool or automated path can move it. It joins START and STOP as the
  owner's controls; the agent process has no route to it.
- **→ PAPER is immediate. → LIVE needs an in-page confirmation**, once per session. The switch
  position persists overnight; the confirmation does not, so START asks again next morning.
- **New trade groups only, both directions.** Open LIVE groups are managed live to their exit;
  open PAPER groups finish on paper. Switching to PAPER does not flatten — STOP does.
- **Consent, not a guarantee.** Every other LIVE condition (`LIVE_TRADING_ENABLED`, maturity
  gate, strategy in `LIVE_PROBATION`/`LIVE`, ECS calibration) is still checked per order, so
  the dashboard shows the switch **and** the effective mode per strategy.
- **Every change is logged** to `mode_switch_log`, and every decision records the switch
  position and its effective mode.
- This **replaces** the earlier rule that PAPER → LIVE was possible only at START.

### M28.2 The journal

- **Separate sections, one schema:** `trade_log` and `trade_reasons` are partitioned by `mode`
  into `_live` and `_paper`. `mode` is `NOT NULL` and immutable by trigger. `session_log` is
  keyed `(session_date, mode)`.
- **Tabs Live · Paper · All, default Live.** Filters: mode, date range, strategy and version,
  CE/PE, session type, exit trigger, outcome, process quadrant, `LATE_START`, `fill_model`.
- **Summaries per mode, never summed.** The All view lists both, badged, with totals side by
  side. Paper P&L added to live P&L describes no account.
- **A filter is a view.** Which statistics may use paper results is fixed by Execution
  §6.2B.7.1 regardless of what the journal displays.

### M28.3 PAPER is journal-only — Fyers has no paper trading

Fyers provides no paper or sandbox account, so **PAPER never touches the broker's order
side**. The system analyses, decides, sizes, sets the stop and targets, monitors and exits
exactly as it would live, and records the numbers — BUY CE/PE, strike, lots, entry price,
stop and every move, targets, exit price, P&L in R — in the Paper section of the journal.
Only market-data endpoints are called. **A build test runs a full PAPER session and asserts
zero calls to any Fyers order, smart-order, GTT, position-leg or exit endpoint.** In LIVE the
same decisions place real orders (Execution §6.2B.7.4).

Every journal event — entry, stop set, stop move, scale-out, exit — carries a **one- or
two-sentence description of why**, written at that moment from a template filled with the
logged values, never by an LLM (Memory §4.5B).

### M28.4 Partial profit-taking, for the record

`SCALE_OUT_R = 2.0` (owner rule, M32): when a position with two or more lots is up by two R
(R = the loss if the stop is hit), close `SCALE_OUT_PCT` (half) of the lots, reduce the
protective orders by the same lots in the same action, and keep the original stop on the rest,
which then runs under the runner trail. A one-lot position cannot
be split and follows Execution §8.6's single-lot rule.

---

## M29 — The web app: six pages, few components each

**Full specification: `UI_SPEC.md`.** Build the UI from it; every component names the desk
section that supplies its data, and the UI computes nothing a desk owns.

| Page | Components |
|---|---|
| **Shell (every page)** | Left nav · top bar: START/STOP, PAPER/LIVE switch with effective mode, readiness rung, session clock, Fyers dot · critical banner |
| **Dashboard** | Legend row and stats strip from the prototype (Imbalance L1/L5/L10, Flow FI, CVD session/5m/slope, Divergence, POC, VAH, VAL, Price vs VA, Buy/Sell magnet) · footprint chart with VWAP, today's + yesterday's volume profile, POC/VAH/VAL and magnet lines, CVD pane · orderbook ladder strip (right) · position card · black terminal · agent network with pixel orb |
| **Options** | Greek and regime boxes · full filtered option chain table |
| **Trading Journal** | Live · Paper · All with filters (M28) · goal progress |
| **Authentication** | Connect to Fyers · connected ✓ / not connected ⚠ · token expiry |
| **IT Desk** | Feeds, infrastructure, desks, data maturity, START preparation report, error log |
| **Risk & Settings** | Risk state, owner actions (kill switch, halts, goal), acknowledgements, parameter proposals, config |

Five rules the builders must not lose:

1. **The terminal prints only the UI_SPEC §1.4 event catalogue**, state changes only, flow only
   near a level or position, deduplicated and rate-capped — but **trade, order and error lines
   are never suppressed**. Errors are red with component, code, meaning and the action taken.
2. **Never "institutional".** The data cannot identify participants (Orderbook §6.6.4). The
   terminal reports measured facts: Big Buyers resting, large print, buyers adding.
3. **Agent-network edges are the real data-flow DAG, not a mesh**, and rings come from each
   desk's own health block: green working, red malfunction, plus amber degraded and grey idle
   by design — so Memory's normal idleness is never a false red.
4. **The orb's motion follows system state** (moving when running, still when stopped), is
   capped at 30 fps and pauses when hidden, so it never steals the chart's render budget.
5. **The heartbeat for "dashboard open" comes from the app shell on any page**, so browsing
   the journal never blocks entries.

---

## M30 — Trading first, display last (owner rule)

**Trading decisions and background tasks are primary; the UI is secondary.** The display may
lag during a session; a decision, exit, stop move, reconciliation or recording task may not.
Full specification: SYSTEM_ARCHITECTURE §3.C.

- **Four tiers:** P0 protect (exits, stops, STOP, integrity) › P1 decide (feeds, desks, gates,
  orders) › P2 record (journal, decision log, raw prints — never dropped) › P3 display
  (coalesced, droppable).
- **Two processes.** The engine and the UI gateway are separate; the gateway runs at lower
  priority. The engine writes a latest-value snapshot without waiting and never notices a slow
  or dead UI.
- **Coalesce display, never queue it** — newest frame at `UI_PUBLISH_MS` (1000), older ones
  discarded. All rendering in the browser.
- **Recording via a local write-ahead file**, flushed to Supabase separately — a slow database
  delays the journal, never an order.
- **Heartbeat from a Web Worker** on its own channel, so heavy rendering never reads as
  "dashboard closed".
- **Under load, the UI degrades first** (`ENGINE_LOOP_BUDGET_MS` 200 → `UI_THROTTLED`); the
  engine never slows to keep the UI smooth.
- **Five tests** — frozen browser, killed gateway, slow database, 10× flood, heavy render —
  must show unchanged decisions and timing.

Config: `UI_PUBLISH_MS` (1000), `UI_MIN_PUBLISH_MS` (5000), `ENGINE_LOOP_BUDGET_MS` (200),
`engine_loop_ms`, `ui_lag_ms`, `UI_THROTTLED`, `ENGINE_OVERLOADED`.

---

## M31 — Key levels and trap zones on the footprint; winners are not closed at a target

- **Trap zones** (Orderbook §6.7.8): bands where traders were caught on the wrong side, from
  `trapped_trader`, `liquidity_sweep` and `failed_auction`. Drawn only when CONFIRMED (the next
  bar does not reclaim), hatched amber (trapped buyers) or violet (trapped sellers), max 4,
  released on a close through the far edge, gone at session end. **Display and terminal only**
  — not in the Context Gate's level set until the `trapped_reversal` strategy validates.
- **Key levels on the footprint** (UI_SPEC §1.1): merged zones, today's and yesterday's
  POC/VAH/VAL, PDH/PDL, nearest naked POCs and unfinished auctions, VWAP and bands, magnets.
- **No whole-position exit at a target.** Execution §9.2 priority 9 is a partial scale-out;
  scenarios #3 and #8 corrected. A move is exited on measured weakening, not on a number.
- **Yaml proposed input names collide** with Execution's final names (`r7`, `r8`, `b9`); a
  warning in `integration_todo` forbids wiring them.

---

## M32 — Profit-taking at 2R, the runner trail, and the four quant styles

### M32.1 Scale-out at 2R (owner rule)

`SCALE_OUT_R = 2.0`. At +2R a multi-lot position closes half its lots and reduces protection by
the same lots; the remainder keeps its original stop. That locks +1.0R on the whole position
and leaves a worst case of +0.5R. A single lot at +2R closes if momentum `M < 0.6`, otherwise it
becomes a runner. (Execution §8.6.)

### M32.2 The runner trail — how the rest of the move is captured (Execution §8.6A)

Adopted from systematic trend-following practice: no fixed target; a volatility-scaled trail
hung from the best **close** (chandelier style), tightening as open profit grows —
`k` = 3.0 / 2.5 / 2.0 × ATR(5-min) at 2–4R / 4–6R / 6R+ — ratchet only, never inside the noise
band, moved at most once per 5-minute bar, exit on a 1-minute close beyond it. The broker order
sits half an ATR beyond the trail so a wick does not fill it. Every judgement exit (reversal,
dry-up with CVD deceleration as the earliest warning, acceptance, theta test, IV collapse)
still applies and decides "the move is over" before the trail does. Registered as
`exit_runner_trail`, shadow-logged against the no-trail arm.

### M32.3 The four quant styles are all covered — and two gaps are closed

| Style | Registry entries |
|---|---|
| Momentum | `seas_intraday_momentum`, `flow_jump_followthrough`, `flow_ofi_thin_book`, Options S1 |
| Mean reversion | **`mr_vwap_extension_reversion` (new)**, `fp_delta_divergence_reversal`, `conf_absorption_at_naked_poc`, book reversal setups |
| Trend following | **`tf_trend_pullback` (new)**, `exit_trend_continuation`, **`exit_runner_trail` (new)**, Options S2 |
| Breakout | `opt_oi_wall_break`, `vp_value_area_acceptance`, `vp_ib_extension`, book `retest_entry`; plain ORB stays **excluded** |

**Gap fixed — reversal strategies could not trade.** The Context Gate permitted only
with-the-auction trades in an imbalance, so every reversal and mean-reversion strategy was
unreachable. Each strategy now declares `auction_relation` `WITH` or `AGAINST`; `AGAINST`
requires confirmed exhaustion-type evidence at a level and a stretch of `|vwap_z| >= 2`.
`BALANCE` stays refused for all. (Execution §3.A.1b.)

**Clock conflict fixed** — `seas_intraday_momentum` held to 15:25 past the 15:23 flatten, and
now exits by 15:23 at the latest. (Expiry days were already blocked by its regime filter.)

**Trial count is now 28** (22 registry + 6 book): Benjamini-Hochberg top threshold
`p <= 0.00357`, expected maximum Sharpe from noise **2.045 × SD(SR)**. Every new style costs
every other strategy some evidence — that is why only three were added.

### M32.4 Build instruction

Every rule in this section is code, per M26: `scale_out()`, `runner_trail()`,
`context_auction_test(d, relation)` and the three registry strategies are catalog functions
(FUNCTION_CATALOG §5.2, §5.6) with golden tests:

| Function | Golden value |
|---|---|
| `scale_out` | 2 lots, entry ₹148.05, stop ₹121.40 (R ₹26.65): scale-out at ₹201.35; banked +₹3,464.50 on the closed lot (65 × 53.30), i.e. +1.0R on the whole 2-lot position |
| `runner_trail` | best close 25,600, ATR_5m 12, open profit 3R → trail 25,564; at 5R → 25,570; never below the prior trail |
| `context_auction_test` | `AGAINST` PE in `IMBALANCE_UP` with live `vwap_z` 1.6 → REFUSE; with 2.3 and confirmed exhaustion at resistance → pass |

## M33 — Everything fast is code: the fast-path audit (2026-11-27)

**Owner question:** will the strategies and formulas be converted to code? **Yes** — M26
already requires it: no LLM computes a number a function can compute. This audit scanned every
MD and YAML spec for decisions that run at trading cadence and were **not** yet specified as
engine code, or that left an LLM on the trade path. Ten were found; FUNCTION_CATALOG §12.3 has
the table. The decisions:

### M33.1 Strategies become trigger functions

Each entry-capable registry entry and book setup is one `trigger_*()` function (FUNCTION_CATALOG
§5.8), fed by the Strategies Desk's ready list and feeding the Context Gate → ECS → economics →
Risk chain (Execution §3.A.1c). The registry's `entry_rule` is the single definition.
Per-strategy exits, time stops, delta bands and targets become `exit_plan` fields. The negative
registry becomes `exclusion_guard()` (BLOCK), and the VRP/IVP/GEX entries become size
modifiers.

### M33.2 Two definitions of one strategy are one strategy

Options §8 S1 ran as a second trigger for `opt_oi_wall_break` and S2 for `tf_trend_pullback`;
they now run as those entries (S1's stricter `break_confirm()` became the registry's `broke`,
before any trade, so pre-registration holds). S3 was an opening-range break the negative
registry excludes — excluded. S4 and S5 are disabled until registered. **Trial count stays
28.**

### M33.3 No LLM call on the trade path

The entry veto waited up to 20 s at the moment of entry. It is now issued when the setup forms,
cached for `VETO_TTL_SEC`, and read in O(1); no verdict is `VETO_NOT_READY` and a refusal.
`embed()` moved off the loop to the P2 worker. **After this, the only model calls during a
session are the veto verdict (ahead of time), the pre-market brief, lessons and the reflective
pass — none of which the loop waits for.**

### M33.4 `auction_relation` on every strategy

Only the two newest entries declared it; the silent `WITH` default left every older reversal
strategy unable to trade against an imbalance, undoing M32.3. All 28 now declare `WITH`,
`AGAINST`, `PER_TRADE` (`fp_unfinished_auction_return`) or `NOT_AN_ENTRY`, and a missing
declaration halts startup.

### M33.5 The Fyers request budget is a P0 constraint

From 16 Oct 2026 the Standard plan allows Data APIs 5/s, 50/min, **5,000/day** (Prime 10/s,
500/min, 500,000/day); Transaction + User Info 10/s, 200/min, 100,000/day on Standard. A fourth
per-minute breach in a day blocks the account for the rest of the day — including the order
calls that protect open positions. `api_budget()` runs token buckets at 80% of every limit,
priority exits › entries › chain › quotes › history; `rate_limit_guard()` halves non-protective
rates at the first breach. `CHAIN_REFRESH_SEC` is 6 s on Standard (≈ 3,750 calls a session)
and 3 s on Prime. `FYERS_PLAN` defaults to `STANDARD`. **Re-verify the limits against the
Fyers Plans & Limits page at build time.**

### M33.6 Engine plumbing is catalogued

Auth, feed supervision and reconnect, the order-event handler, the heartbeat monitor, clock
sync (`CLOCK_DRIFT_WARN_MS` 250, `CLOCK_DRIFT_BLOCK_MS` 1000, provisional), the write-ahead log
and the loop-budget monitor are T1 functions (FUNCTION_CATALOG §5.9), so none can end up in an
agent or the UI process.

### M33.7 Build instruction

Build order addition: §5.9 plumbing first (nothing else is testable without it), then the
six `must_be_built` fields, then §5.8 triggers, each shipping with a golden test from its
registry entry. Golden values for this section:

| Function | Golden value |
|---|---|
| `api_budget` | Standard plan, `CHAIN_REFRESH_SEC` 6, 09:15–15:30 → 3,750 chain calls; at 3 s it must refuse the poll before call 4,000 (80% of 5,000) and keep protective orders flowing |
| `assert_auction_relation_declared` | Remove the field from `fp_delta_divergence_reversal` → startup HALT naming it |
| veto cache | Verdict issued at 10:02:00, `VETO_TTL_SEC` 120, entry at 10:04:30 → `VETO_NOT_READY`, refuse |
| `clock_sync_check` | Feed exchange time 10:00:00.000, local 10:00:01.200 → new entries BLOCKED |

## M34 — Hosting on blemai.app and the Telegram channel (2026-11-28)

**Owner decisions:** host on a **Hostinger KVM VPS in Mumbai** (dedicated IPv4 = the Fyers
static IP); domain **`blemai.app`**, app at **`https://trade.blemai.app`**; Fyers redirect
**`https://trade.blemai.app/fyers/callback`**; secondary IP blank for now. Integrate **Telegram**
for START, STOP, trade entries, exits, the reason for each, P&L per closed trade, errors and a
daily summary. **The full specification is `TELEGRAM_SPEC.md`.** The decisions in it:

- **Long polling, not webhooks** — identical on localhost and the VPS, no inbound endpoint.
- **Owner-only, and no command can increase risk.** `/start` (prepares; entries still need the
  dashboard), `/stop` (two taps, 30 s confirm, P0), read-only `/status` `/position` `/pnl`.
  PAPER/LIVE, kill-switch clear, halt clear and acknowledgements stay on the web app.
- **Templated text only.** ENTRY and EXIT "Why" lines are the journal's short descriptions
  verbatim; the EXIT message carries the P&L block (per lot, gross, costs, net, R, slippage,
  MFE/MAE). LIVE and PAPER are never summed.
- **P3, through a durable outbox** in the UI gateway — ≤ 1 message/s to the owner's chat,
  `retry_after` on 429, nothing dropped, late messages labelled. A Telegram outage changes no
  decision (test 5).
- **Paging resolved** (Execution §17 item 7): `BROKER_LOST_WITH_POSITION`,
  `STOP_VERIFY_FAILED`, `HARD_FLAT_BREACH` with sound.
- **Two Fyers apps** — DEV (localhost redirect) and PROD (VPS); `send_order()` refuses under DEV.
- **Fixed while here:** Memory §4.5B's journal example still scaled out at +1.0R; it now shows
  the 2R scale-out and runner exit with the same golden numbers.

**Build instruction.** Build after §5.9 engine plumbing (the bot needs the command queue and
the event bus), with the TELEGRAM_SPEC §9 tests. Golden value: 2 lots, entry ₹148.05, stop
₹121.40, scale-out ₹201.35, exit ₹228.00 → +₹3,464.50 and +₹5,196.75, gross +₹8,661.25,
+2.5R on the group.

## M35 — Technology stack (owner-confirmed 2026-11-28, gaps filled)

| Layer | Choice | Notes |
|---|---|---|
| Hosting | **Hostinger KVM 2, Mumbai** (2 vCPU, 8 GB, 100 GB NVMe), Ubuntu 24.04 LTS | 2 cores so engine and UI gateway never share one (SYSTEM_ARCHITECTURE §3.C) |
| Domain | **`blemai.app`**, app at `trade.blemai.app` | `.app` is HTTPS-only by HSTS preload |
| TLS / reverse proxy | **Caddy** (automatic Let's Encrypt) | Proxies the UI gateway; the engine has no public port |
| Processes | **systemd** units: `engine` (higher priority), `gateway` (UI + Telegram, lower priority), `wal-writer`; `Restart=always` | Engine restart follows Execution §13.4 |
| Time | **chrony** (NTP) | Feeds `clock_sync_check()` |
| Firewall | ufw: 22 (SSH keys only), 80, 443 | Nothing else inbound; Telegram is long-poll |
| Language | **Python 3.12**, asyncio | `fyers-apiv3` is Python |
| Broker | **`fyers-apiv3`** (REST, data socket, order socket); REST directly where the SDK lacks an endpoint | Pinned `==3.1.17` (M14), which ships `FyersTbtSocket` for the 50-level depth feed |
| Maths | numpy, scipy (Φ, Φ⁻¹, Brent IV root-find); pandas offline only | FUNCTION_CATALOG §1 |
| Backend web | **FastAPI + uvicorn**, WebSocket to the browser | The UI gateway process |
| Frontend | React + TypeScript + Vite, **apple-design-skill** as the design direction, the M15 vendored chart base with custom canvas layers for footprint/profile | The design skill guides look and feel; it is not a framework |
| Database | **Supabase** Postgres + pgvector, **Mumbai region**, accessed with `psycopg` (direct Postgres, not the REST client) for writes | **Free tier pauses idle projects and caps storage — move to Pro before LIVE** |
| LLM | **grok-4.7** (owner choice) for all agent calls; Batch API for post-session work | Every call logged to `llm_call_log` (M1) |
| Embeddings | One embedding model, fixed; `memory_chunks.embedding` dimension must match it | Confirm whether xAI offers embeddings; if not, choose one provider and never mix (Memory §1.4) |
| Telegram | Bot API, long polling, `httpx` | TELEGRAM_SPEC |
| Secrets | `/etc/galadriel/env`, mode 600, outside the repo | Fyers, xAI, Telegram, Supabase keys |
| Code | Private GitHub repository; deploy by pull + systemd restart **outside market hours** | DAG validation at deploy (SYSTEM_ARCHITECTURE §3.A.2) |

### M35.1 LLM token estimate per trading day (planning figure, replace with `llm_call_log`)

| Call | Per call (in / out) | Calls/day | Tokens/day |
|---|---|---|---|
| Morning read 09:10 (Memory §10.A) | 1,200 / 400 | 1 | 1.6K |
| Regime briefing (Memory §6.3) | ~1,500 / 400 | 2–3 | 3.8–5.7K |
| Entry veto, pre-issued (FUNCTION_CATALOG §10.3) | ~3,500 / 150 | 10–30 | 37–110K |
| Anomaly explanations | ~2,000 / 200 | 1–3 | 2–7K |
| Trade narratives (Memory §4.2), LIVE + PAPER | ~2,000 / 500 | 4–8 | 10–20K |
| Session document | ~4,000 / 800 | 1 | 4.8K |
| Lesson extraction / contradiction checks | ~3,000 / 400 | 2–3 | 7–10K |
| Residual mistake classification | ~1,500 / 150 | 1–3 | 1.7–5K |
| Reflective pass (cap 6,000 in) | 6,000 / 800 | 1 | 6.8K |
| Closing-hour interpretation | ~1,500 / 300 | 1 | 1.8K |
| **Total** | | | **≈ 75K–175K/day** |

About **1.6–3.7M tokens a month** (21 sessions), plus weekly strategy forensics (~35K/week).
The entry veto is half or more of it; `AGENT_VETO_MODE = OFF` cuts the day to ~35–65K.
Telegram, the terminal and the journal use **zero** tokens (templated). The trading loop uses
**zero** (M26). The runtime briefs (≤ 1,500 tokens) are a repeated prefix, so prompt caching
lowers the billed input further.

## M36 — Option writers and IV walls (owner request 2026-11-28)

**Owner request:** identify and calculate CE and PE writers and use them to find buying
opportunities; identify IV walls with the formulas; use every concept together.
**Specified in Options §4.11 (writers) and §4.12 (IV walls).** The decisions:

- **Who is the aggressor is read from IV, not premium.** `ΔIV_rel = ΔIV(K) − ΔIV_ATM` over the
  OI window, scaled by vega. Buyers lift a strike's IV, writers press it (Bollen & Whaley 2004;
  Gârleanu, Pedersen & Poteshman 2009). §4.3's buildup table now uses this arrow; the raw premium
  arrow survives only as a LOW-confidence fallback. One function, no second classification.
- **Writers are measured, not just labelled:** inventory `Q_w`, average entry premium `C_w`,
  stress `(mid − C_w)/C_w`, cover rate, writer walls and range, inventory centroids and their
  migration, and the net writer bias `NWB`.
- **`NWB` becomes Execution `c1`**, which named the idea with no formula. Chain weight unchanged.
- **IV wall, defined precisely:** a strike persistently ≥ 2 robust σ from a vega-weighted
  quadratic smile in log-moneyness, with OI behind it. Supply walls (IV pressed down) are
  defended levels; demand walls (IV bid up) mark where protection or upside is being bought.
  Dynamic surges catch demand and covering arriving now. `RR25`, `BF25` and `VEX` are context.
- **Uses go through existing doors:** level credibility, `break_confirm`, gate 7 room, exit r6,
  confluence (new family `IV_WALL`), strike selection (**no IV-rich strikes** when an
  alternative passes), and the §3.3 outlier filter now keeps persistent liquid IV walls.
- **One new trigger:** `opt_writer_squeeze` — enter before the break when writers at the nearest
  wall are losing ≥ 30% and covering ≥ 5%, confirmed by an IV cover surge. **Trials 28 → 29**:
  BH top threshold `p ≤ 0.00345`, noise Sharpe multiplier **2.059**.
- **`WRITER_STRADDLE`** is advisory until a stored-data test shows it predicts a narrower range.
- **Four free tests before paper (M3):** the IV arrow against the premium arrow; squeeze forward
  returns against matched non-stressed approaches; IV-supply-wall reversals against plain OI
  walls; straddle-flag range. No separation → that use is set to zero.

**Build instruction.** Part of Phase 8 (Options Desk) in BUILD_PLAN; the trigger in Phase 9.
Golden values: a CE at K with `C_w` ₹40.00 and mid ₹52.00 → stress +0.30 (squeezed threshold);
`Q_w` 10,000 → 9,400 in the window → cover rate 0.06; NWB with PW 3.0 cr, CW 1.0 cr, CC 0.5 cr,
PC 0.5 cr at equal proximity → (3.0 − 1.0 + 0.5 − 0.5)/5.0 = **+0.40**.

