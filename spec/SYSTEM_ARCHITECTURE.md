# System architecture: shared awareness without a full mesh

## The question

Can every agent and every node — every piece of research, inference, signal and datum —
interact with every other, continuously, so the agents understand the whole system?
Something neuron-like.

## The answer

**Yes to total shared awareness. No to a full mesh.** Every node's state should be
readable by every agent at any time, and that is worth building properly because the
system does not have it yet. But agents continuously *conversing* with each other breaks
the fund in three specific ways, one of which is a correctness failure rather than a cost
problem.

The right architecture is a **shared state substrate with a declared acyclic dependency
graph and one reflective pass** — which delivers everything the question is reaching for
and none of the failure modes.

---

## 1. Why not a full mesh

### 1.1 It breaks the ECS, and this is the decisive reason

The entry formula is

```
ECS = Π supᵢ^wᵢ        over [Flow, Book, Location, Options, Trend]
                       weights [0.30, 0.25, 0.20, 0.15, 0.10]
```

**Its entire mathematical justification is that the five families are independent sources
of evidence.** Five separate looks at the market, agreeing.

Now consider what happens when Flow can read Location's assessment before forming its
own:

| Situation | ECS |
|---|---|
| Five genuinely independent families, each at 0.70 | **0.700** |
| **One** observation echoed into all five, each reporting 0.70 | **0.700** |

**The formula returns the identical number and cannot tell the two apart.** In the first
case the fund has five confirmations. In the second it has one, counted five times, and a
conviction score that says otherwise.

This is not a tuning problem. A geometric mean over correlated inputs overstates
confidence in a way that is invisible from the output, and a full mesh *guarantees* the
correlation — it is what a mesh is for. The fund would take its largest positions on its
thinnest evidence, with the score reading 0.85.

**Everything else in this document follows from protecting that independence.**

### 1.2 The token arithmetic forbids it anyway

Seven desks fully meshed is 21 bidirectional channels. At grok-4.3 pricing, ~500 tokens
per exchange, 375-minute session, 21 trading days:

| Exchange rate | Messages/day | Tokens/day | Cost/month |
|---|---|---|---|
| 1 per pair per minute | 7,875 | 3.94M | **$124.03** |
| 0.5 per pair per minute | 3,938 | 1.97M | **$62.02** |
| 0.2 per pair per minute | 1,575 | 0.79M | **$24.81** |

**Budget is $20/month, or $0.952/day.** Even the sparsest version of "interacting all the
time" — one message per pair every five minutes — is over budget. And that is for seven
desks; the question asks for every *node* to interact, and node counts grow quadratically:

| Nodes | Mesh edges |
|---|---|
| 7 | 21 |
| 25 | 300 |
| 100 | 4,950 |
| 500 | 124,750 |

The compile-don't-consult architecture exists precisely to keep the trading loop out of
the LLM path. Continuous agent conversation is that decision reversed.

### 1.3 Non-determinism makes it unauditable

A fully meshed system's state depends on message arrival order. The same market data can
produce different decisions on two runs.

For this fund that is disqualifying, not merely inconvenient:

- **Three-way reconciliation** requires that a decision be reproducible from its inputs.
- **The single-use TEST partition** is worthless if a strategy's behaviour is not
  deterministic given its data — you cannot test what you cannot replay.
- **Post-session analysis** attributes outcomes to decisions. With non-deterministic
  message ordering, "why did we take that trade" has no stable answer.
- **Hard halts** on reconciliation failure would fire on ordering artefacts rather than
  real breaks, and the fund would learn to ignore them.

### 1.4 The neuron analogy actually argues against a mesh

**Brains are not fully connected.** A cortical neuron synapses with thousands of others
out of tens of billions — a connectivity ratio near zero. Signals flow directionally
through layers, and the sparsity is not a limitation to be engineered away; it is what
makes the computation tractable and the representations meaningful.

A fully-connected network is a *worse* model of neural architecture than a layered
directed graph. **The instinct behind the question is right and the topology is the
opposite of what it implies.**

---

## 2. What to build instead

Five components. Three partly exist; two are new and are where the real value is.

### 2.1 The node registry — NEW, and the foundation

Every piece of data, inference, signal and research artefact becomes an addressable node
with provenance.

```sql
CREATE TABLE nodes (
  node_id        text PRIMARY KEY,        -- 'orderbook.absorption@25420'
  kind           text NOT NULL,           -- DATUM | DERIVED | INFERENCE | RESEARCH | DECISION
  producer       text NOT NULL,           -- owning desk. EXACTLY ONE
  value          jsonb,
  confidence     numeric,
  state          text,                    -- FIRED | DEVELOPING | CONFIRMED | STALE
  depends_on     text[],                  -- upstream node_ids. THE EDGE SET
  family         text,                    -- ECS family, or NULL. AT MOST ONE
  maturity       text,                    -- READY | IMMATURE | UNAVAILABLE | STALE
  computed_at    timestamptz NOT NULL,
  valid_until    timestamptz,
  calc_version   int
);
CREATE INDEX ON nodes (producer, computed_at DESC);
CREATE INDEX ON nodes USING gin (depends_on);
```

**This is what the question is actually asking for.** Every agent can read every node at
any time, with full provenance — what produced it, from what, how fresh, how mature, how
confident. Total shared awareness, at **zero marginal token cost**, because reads are
database queries rather than conversations.

`depends_on` is the part that makes the rest possible: it makes the dependency structure
**data**, so it can be validated rather than hoped for.

### 2.2 The dependency DAG — declared and enforced

Every node declares its upstreams. The graph **must be acyclic**, checked at startup and
on every registration.

```
RULE: a node may not depend, transitively, on any node downstream of itself.
      Reject the registration. Do not warn and continue.
```

A cycle caught at startup costs a build error. The same cycle at runtime is either a hang
or — worse, and more likely — a signal that quietly reinforces itself and reads as
conviction.

Flow direction, fixed:

```
feeds → Orderbook → Indicators ─┐
                   Options ─────┼→ Execution → Risk → broker
                   Strategies ──┘
                                      ↓
                              Memory (post-session only)
```

**Memory reads everything and is read by nothing during the session.** That is deliberate
and it is the countermeasure the Memory Desk's self-reinforcement section already calls
for: a memory that can influence the session it is recording will eventually record its
own influence as evidence.

### 2.3 The independence partition — NEW, and what saves the ECS

```
RULE: every node carries at most ONE `family`.
      The five ECS families draw from DISJOINT node sets.
      Enforce in code. A node contributing to two families is a build error.
```

Worked example. An absorption event at a naked POC is **two** nodes, not one shared node
read twice:

| Node | Family | Depends on |
|---|---|---|
| `orderbook.absorption@25420` | `Flow` | footprint, trade classification |
| `indicators.naked_poc@25420` | `Location` | prior-session profiles |

Both inform the trade. Neither reads the other. They are independent observations that
happen to agree at one price, which is exactly what the ECS is built to reward — and
exactly what a mesh would destroy by letting Flow see Location first.

`conf_absorption_at_naked_poc` then depends on both and carries `family: NULL`, because
it is a *strategy*, not a family input. It must not also contribute a sixth score.

### 2.4 The event bus — notification, not reasoning

Desks subscribe to node-state changes. A change publishes a small event; subscribers
recompute their own deterministic functions.

```
{"node_id": "orderbook.absorption@25420", "state": "CONFIRMED", "ts": "..."}
```

**No LLM is involved.** This is the mechanism that delivers "realtime interaction between
every node" — and it costs nothing, because the recomputation downstream is arithmetic.
Roughly 60 bytes per event, microseconds to handle.

### 2.5 The reflective pass — NEW, and where the question's real value lands

**One agent, once per session, reads the whole graph and asks whether it coheres.**

Not continuously. Once at 15:50, after `HARD_FLAT_TIME`, with the complete day in view:

- Did any two desks publish readings that cannot both be true?
- Did a node stay `DEVELOPING` all day and never confirm? Is the threshold wrong?
- Which nodes fired most and contributed least to outcomes?
- Did any dependency path produce a surprising result worth a registry entry?
- Is there an `IMMATURE` node whose readiness would unblock the most strategies?

Budget: **~4,000 tokens in, 800 out, once per session.** About $0.13 a month on
grok-4.3 via the Batch API — nothing is waiting on it.

**This is the system-level understanding the question is asking for.** It arrives once a
day with the full picture, rather than continuously with a partial one — and that is the
better trade, because coherence is a property of the whole session and cannot be assessed
from inside a single minute.

---

## 3. What this gives you, against what a mesh would

| Goal | Mesh | This architecture |
|---|---|---|
| Every agent sees every node | ✅ | ✅ — database reads, zero tokens |
| Realtime propagation | ✅ | ✅ — event bus, microseconds |
| Full provenance | ❌ ambiguous | ✅ — `depends_on` is data |
| System-level understanding | Claimed, continuous, partial | ✅ — reflective pass, once, complete |
| **ECS independence preserved** | ❌ **broken** | ✅ — enforced partition |
| Deterministic and replayable | ❌ | ✅ |
| Inside $20/month | ❌ $62–124 | ✅ ~$4 |
| Cycles impossible | ❌ | ✅ — DAG checked at startup |

---

## 3.A Failure modes — three ways this breaks if built naively

**Verdict: keep the architecture. It is correct.** But a literal reading of §2 would
break the fund in two market conditions and one operational one, so the constraints below
are part of the design and not refinements to add later.

### 3.A.1 Node persistence — a write per evaluation is not slow, it is impossible

The naive reading of "every datum, inference and signal becomes a node" is one row per
detector evaluation. The arithmetic:

| | |
|---|---|
| TBT depth updates | ~100/sec |
| Primitives evaluated each | 17 (13 YAML + 4 footprint) |
| Evaluations per second | **1,700** |
| Evaluations per session | **38,250,000** |
| At ~200 bytes/row | **7.7 GB/day → 1.9 TB/year** |
| Supabase round trip at 10 ms | **106 hours of network per day** |

**The rule: nodes live in memory during the session. Only STATE TRANSITIONS persist.**

```
in-memory:  every evaluation updates the node's current value and state
persisted:  only transitions — FIRED → DEVELOPING → CONFIRMED → STALE
            plus each desk's published snapshot at PUBLISH_MS
```

| | Rows/day | Storage/year |
|---|---|---|
| Per evaluation | 38,250,000 | 1.9 TB |
| **Per state transition** | **~340** | **17 MB** |

Same information, five orders of magnitude less volume. **A node's history is its
transitions; its moment-to-moment value is not history, it is a variable.**

The agent-facing read path is the in-memory registry, not a database query. Supabase is
the durable record and the cross-session substrate — it is not the hot path, and treating
it as one is the single most likely way to build this architecture into a system that
cannot trade.

### 3.A.2 DAG validation must not run at 09:14

§2.2 says validate the DAG at startup and reject cycles. Correct — but **a validation
failure at 09:14 means no session.** A desk updated the previous evening, a cycle slips
in, and the fund discovers it six minutes before the open with no time to fix it.

```
validate at DEPLOY        — blocks the deploy. The right place to fail
validate in START prep    — Execution §6.2B.1.1 step 4. START is refused on failure
dry run at 08:45 IST      — only if the app is already up, so it surfaces before START
NEVER first-validate inside the pre-open window
```

On a failure: **START is refused** with the failing check named, and the fund does not
trade. No `KILL_SWITCH` latch is needed — the refusal already prevents trading, and a latch
would demand a second human action after the fix. The
fund missing a session is a bad day; the fund trading on a graph with a feedback loop
in it is a bad month. Validating at deploy, and pressing START by 09:00, means the choice
is usually "fix it" rather than "miss the day."

Cache the validated graph hash. If it matches the deploy-time hash, the START-time check is a
comparison rather than a full traversal.

### 3.A.3 Event bus backpressure — this is the fast-market failure

**The condition the question asks about.** In a fast market, events arrive faster than a
subscriber drains them. The queue grows, and the subscriber keeps processing — **acting on
events that are seconds old while believing they are current.**

That is worse than receiving no event at all. A stale `CONFIRMED` absorption at a price
the market left thirty seconds ago is not degraded information, it is wrong information
wearing a fresh timestamp.

```
Every event carries its producer timestamp.
Bounded queue per subscriber, DROP-OLDEST on overflow.
Subscriber DISCARDS any event older than EVENT_MAX_AGE_MS (default 500).
Count every drop. Publish drops_per_sec on the health panel.
```

**Drops are expected in a fast market and must be visible, not silent.** A desk quietly
dropping 60% of events looks identical to a quiet market from inside the system — the
same invisibility problem as the Context Gate, and the same answer: publish the counter.

If `drops_per_sec` exceeds `EVENT_DROP_ALARM`, that desk's outputs carry
`EVENT_BACKPRESSURE` and consumers treat its nodes as `STALE`. **A desk that cannot keep
up must say so rather than publish late conclusions as current ones.**

### 3.A.4 The reflective pass proposes, it never applies

§2.5 has one agent read the whole graph at 15:50. That agent has more context than any
other in the system, which makes it the most dangerous one to let act.

```
The reflective pass writes to proposals, never to config.
Every proposal needs either a deterministic validation or owner acknowledgement.
```

A single bad inference at 15:50, applied automatically, shapes every session that
follows — and it would be reasoning over the whole graph, so its mistakes would be
correlated across desks rather than isolated to one. Config tuning within bounds stays
with the individual desks, where a bad tune affects one thing.

### 3.A.5 The DAG is acyclic per session, not across time

Worth stating plainly so nobody mistakes the guarantee for more than it is.

Within a session the graph is acyclic and enforced. **Across days it is not**: today's
nodes feed Memory, Memory feeds tomorrow's morning digest, the digest informs tomorrow's
nodes. That is a loop, and it is the normal learning loop every adaptive system has.

It is governed by the Memory Desk's existing self-reinforcement countermeasures and by
three rules already in place: Memory is **post-session only**, the morning digest is
**level-only** by owner rule, and **no lesson may cite another lesson as support** —
only trades support lessons.

**The DAG prevents a signal from confirming itself within a session. It does not prevent
the fund from slowly teaching itself something false over months.** Nothing architectural
prevents that; only the statistics do, which is what the registry and the single-use TEST
partition are for.

### 3.A.6 What does NOT break

Checked and sound:

- **Cold start.** Every node carries `maturity`; `IMMATURE` returns null and consumers
  take the degraded paths already specified. The registry makes cold start *more* legible,
  not less.
- **One family per node.** Where a quantity seems to inform two families, the resolution
  is to measure the underlying thing twice from different inputs, or assign it to one and
  let the other family measure something else. This causes design friction and is
  correct — the friction is the constraint doing its job.
- **Memory read at 09:10.** The morning digest is *written* post-session and *read*
  pre-session. Memory never influences the session it records. Consistent.
- **Token cost.** Reads are in-memory lookups and database queries. Zero model calls in
  the hot path; one batched reflective call per session at roughly $0.13 a month.

---

## 3.B Cold start and the no-data guarantee — the app must never crash on absent data

At 09:15 on day one, **almost nothing exists.** No profile, no ER window, no percentile
history, no prior-session levels, no IV series, no calibration. The naive version of this
system throws a `TypeError` on the first tick and dies.

F6 recorded the symptom — unguarded quotients — and the fix attempted there was
per-expression. **That approach cannot work.** There are several hundred computed fields
across seven desks, every one of them a place to forget a guard, and a guard that is
forgotten fails silently in the dangerous direction. The fix has to be structural.

### 3.B.1 Make `depends_on` load-bearing

The node registry (§2.1) already stores `depends_on` for provenance. **Promote it to a
precondition that the framework enforces**, so a computation cannot run without its inputs:

```python
@node("flow.F_flow", family="FLOW",
      depends_on=["cvd.slope", "flow.FI_60s", "ofi.window", "flow.divergence"])
def f_flow(cvd_slope, fi, ofi, divergence):
    return 0.35*tanh(cvd_slope/CVD_SLOPE_SCALE) + 0.30*clamp(fi,-1,1) + ...
```

The runtime resolves every `depends_on` first. If any is absent or null, **the function is
never called** — the node publishes `null` with `missing: ["ofi.window"]` and the DAG moves
on. The body is written as if its inputs exist, because by the time it runs they do.

This converts "remember to guard every quotient" into "a function cannot be invoked without
its inputs." The first is a discipline that decays; the second is a property of the runtime.

It also pays for itself three times over, because the same `missing` list feeds:

- the **health panel's** named missing variables (Orderbook §10.A), with no separate bookkeeping
- the **`MISSING_PENALTY` count** `k` in the ECS (Execution §4.5)
- the **`PCTILE_SOURCE` and maturity** reporting, which is the same question asked earlier

### 3.B.2 Three typed outcomes, and `null` is one of them

Every computed field returns one of three things, and **zero is never a stand-in for any of
them**:

| Outcome | Meaning | Downstream |
|---|---|---|
| `value` | computed from present, fresh inputs | used normally |
| `null` + `missing[]` | an input is absent | field unavailable; penalty applies; panel names it |
| `null` + `degenerate` | inputs present but the result is undefined — zero denominator, insufficient path, empty bucket | **identical handling to missing**, so the two never need distinguishing at the point of use |

The second row is cold start. The third row is H1 and H7 from the analysis audit, and
treating them the same downstream is deliberate: a consumer should never have to ask *why* a
number is absent in order to behave safely.

### 3.B.3 Null polarity must be declared, because the safe default flips

This is the part of F6 that a quotient guard does not solve. **A null compared with a
threshold is a refusal in a gate and a pass in a veto** — the same absent value is safe in
one place and dangerous in the other.

```
Every gate, veto and threshold declares its null behaviour explicitly:

    on_null: REFUSE    -- entry gates, arming, context tests, EV and RR checks
    on_null: BLOCK     -- vetoes, risk limits, position-integrity invariants
    on_null: PASS      -- forbidden. No construct may treat null as satisfied.

A gate without a declared on_null fails DAG validation at startup (§3.A.2), not at 09:14.
```

### 3.B.3a Gates are evaluated in three-valued logic, and on_null applies to the RESULT

Declaring `on_null: REFUSE | BLOCK` per construct is necessary and not sufficient. Applied
to each **input** of a compound condition, it over-blocks: a gate written
`shape == D AND |F_trend| < 0.3` with `shape` null would BLOCK even when `|F_trend|` is 0.8 —
when the conjunction is false whatever the shape is. Early in every session several inputs
are null by design, so naive per-input polarity silently becomes "no trading before
10:15" without anyone deciding that.

**Every compound gate is evaluated in Kleene three-valued logic** — values `TRUE`, `FALSE`,
`UNKNOWN` (null) — and `on_null` applies only if the **final** result is `UNKNOWN`:

```
AND:   any FALSE -> FALSE;   else any UNKNOWN -> UNKNOWN;   else TRUE
OR:    any TRUE  -> TRUE;    else any UNKNOWN -> UNKNOWN;   else FALSE
NOT:   UNKNOWN -> UNKNOWN
at_least_k_of(xs, k):
       count(TRUE) >= k                         -> TRUE
       count(TRUE) + count(UNKNOWN) < k         -> FALSE
       otherwise                                -> UNKNOWN
comparison with a null operand                  -> UNKNOWN, never FALSE
```

Then the construct's declared polarity resolves a final `UNKNOWN`: an entry gate REFUSES, a
veto BLOCKS. **This never weakens a safeguard**: a result is TRUE or FALSE only when the
known inputs settle it **for every possible value of the unknown ones**, so the answer is
the one the gate would give with complete data. It only stops absent data from overriding
present data that already decides.

Implemented once, as `core.kleene_and`, `kleene_or`, `kleene_not`, `at_least_k_of`
(FUNCTION_CATALOG §1). **A gate that uses the language's own `and` / `or` on nullable values
fails the build** — Python's `None and False` is `None`, and `False or None` is `None`,
which is truthiness, not logic.

The only correct polarity for absent data is **toward not trading**, everywhere. Stating it
per construct rather than relying on a language default is what makes that reviewable.

### 3.B.4 A desk exception must not reach the feed

Null-safety handles absent data. It does not handle a genuine bug, and one will exist.

```
Each desk's compute runs inside its own boundary:

    try:    recompute the desk's nodes
    except: mark the desk DEGRADED, publish null for its nodes with reason=EXCEPTION,
            log the traceback, raise it on the health panel, and CONTINUE the loop

The feed client and the execution gateway are the two exceptions to the exception rule:
an unhandled error in either escalates to HARD_HALT and flattens, because neither can be
degraded and still be correct.
```

A desk that throws becomes a desk that is missing, which the system already knows how to
handle. **The one outcome that must be impossible is an exception in the Indicators Desk
stopping the Orderbook Desk from reading the socket.**

### 3.B.5 The readiness ladder — what the app does with nothing

The dashboard shows which rung the system is on, and the rung is derived, never typed.
START (Execution §6.2B.1) is the step from rung 0 to rung 1:

| Rung | State | What exists | Trading |
|---|---|---|---|
| 0 | `BOOT` | process up, dashboard open, START not yet pressed | no |
| 1 | `PREPARING` | START pressed; checks, history load, feed connection in progress (§6.2B.1.1) | no |
| 2 | `READY` | prepared, `TRADING_ARMED = true`, feeds connected, **waiting for 09:15** | no |
| 3 | `ACCUMULATING` | ticks arriving, book live, footprint filling, ER window partial | **no — this is normal, not an error** |
| 4 | `ARMED` | 30 ER bars, `auction_state` known, feeds healthy | no new entries until rung 5 |
| 5 | `TRADING` | every §6.2B precondition met | yes |

The former `CONNECTED` rung is folded into `PREPARING` and `READY`: under the owner's
definition of START the socket is connected **before** 09:15, so "connected" no longer
marks the arrival of data. `INGEST_ONLY` sessions stop at rung 3.

**Rung 3 is where day one spends its first thirty minutes, and it must look calm.** The panel
says "ER window 18/30 bars" and "percentile source: NONE — needs 200 samples," not a wall of
red errors. An operator who cannot tell normal accumulation from a fault will either ignore
real faults or disable the system on day one.

Degradation runs the ladder backwards. Losing the socket at 11:00 drops the system to rung 1
(reconnect and resync, Orderbook §12.2 `BOOK_RESYNC_PENDING`) and manages open positions
through the normal degraded-exit path (Execution §13) rather than throwing. A process restart
drops to rung 0 with `TRADING_ARMED = false`; management resumes without START, new entries
need it (Execution §6.2B.1.2).

### 3.B.6 What cold start must never do

- **Never substitute a default.** Not `0`, not `0.5`, not last week's value, not an
  interpolation. The owner's rule stands: no synthetic or simulated data in the trading
  system, and an inaccessible input produces a warning.
- **Never let a missing percentile become a raw threshold.** `PCTILE_SOURCE = NONE` means the
  dependent test does not run (`on_null: REFUSE`). It does not mean "fall back to an absolute
  cutoff," which is how a system trades on numbers nobody calibrated.
- **Never arm on a clock.** Arming is a state about input maturity. On a thin day rung 3
  arrives late, and that is the correct behaviour, not a bug to be tuned away.

---

## 3.C Trading first, display last — owner rule

**Trading is the primary job; displaying it is secondary.** The UI may lag during a session
— a chart a second behind, a terminal line late, the orb stuttering — and that is acceptable.
**A trading decision, an exit, a stop move, a reconciliation or a recording task may never
wait on the display.** Every rule below exists to make that true by construction rather than
by care.

### 3.C.1 Four priority tiers

| Tier | Work | May it be delayed by a lower tier? | May it drop? |
|---|---|---|---|
| **P0 — protect** | Exits, stop placement and moves, hard-flat sequence, STOP, position-integrity invariants, broker order and position sockets | **Never** | Never |
| **P1 — decide** | Feed ingestion and book rebuild, classification, every desk's computation, Context Gate, ECS, entry decisions, Risk clearance, `send_order()` | **Never** | Never |
| **P2 — record** | Raw-print recording, `trade_log` / `trade_events` / `decision_log` writes, state snapshots, reconciliation, health computation | Never by P3 | **Never** — queued durably, written late if Supabase is slow |
| **P3 — display** | UI snapshots, chart and ladder data, stats strip, terminal lines, agent-network states, Options page table, orb | — | **Yes** — coalesced to the latest value; stale frames are discarded, not queued |

P0 outranks P1: when both are due, the exit runs first (Execution §1.2 already gives position
management priority over entry evaluation).

### 3.C.2 The display can never block the engine — by structure

1. **Separate processes.** The trading engine (P0–P2) and the **UI gateway** that serves the
   browser are different OS processes; the gateway runs at lower OS priority. In Python this
   is not optional: in one process, serialising a chart snapshot holds the GIL that the
   decision loop needs.
2. **The engine pushes; it never waits.** After each publish the engine writes its latest
   snapshot into a **single-slot, latest-value buffer** for the gateway — a non-blocking write
   that overwrites whatever the gateway has not yet read. No acknowledgement, no lock the
   engine can wait on, no unbounded queue. If the gateway is slow or dead, the engine does not
   notice.
3. **Coalesce, never queue, display data.** The browser receives the newest state at
   `UI_PUBLISH_MS` (default 1000 during the session), not every intermediate update. A frame
   older than the next one is thrown away. Queuing display updates is how a fast market turns
   into a UI minutes behind *and* a backed-up process.
4. **All rendering happens in the browser.** The backend never draws, formats chart geometry
   or builds HTML. Footprint cells, profiles, the orb and the agent graph are computed for
   display on the client from the snapshot it was sent.
5. **Display-only derivations stay in the UI.** "Price vs VA", bubble radii, ring colours and
   terminal wording are display transforms; the engine never computes them for the screen.
   (Terminal **events** are emitted by the engine as tiny structured records; their wording is
   applied by the gateway.)
6. **Recording does not wait on the database either.** P2 writes go to a local append-only
   write-ahead file synchronously — microseconds — and a separate writer flushes it to
   Supabase. A slow or unreachable Supabase delays the journal, never an order. On restart the
   writer replays unflushed records, so nothing is lost.

### 3.C.3 The only things the engine reads from the UI

`START`, `STOP`, the PAPER/LIVE switch, owner acknowledgements, and the dashboard heartbeat.
Each is a small command processed **on the engine's own cadence**. STOP is handled as P0.

**Telegram adds a second source for two of these, and no new kind of input** (TELEGRAM_SPEC §3):
`/start` and a confirmed `/stop` enter the same command queue, tagged `source: TELEGRAM`. The
bot runs in the UI gateway process; its notifications are P3 and go through a durable outbox,
so a Telegram outage changes no decision. The heartbeat never comes from Telegram.

**The heartbeat must not be starved by rendering.** It is sent from a Web Worker on its own
timer and over its own lightweight channel, separate from the snapshot stream — so a browser
busy drawing a dense footprint never looks like "dashboard closed" (Execution §6.2B.6). A
slow UI is a display problem; it must never turn into a trading stop.

### 3.C.4 When the machine is under load, the display degrades first

The engine publishes `engine_loop_ms` (decision-cycle duration) and `ui_lag_ms` (age of the
newest frame the browser holds).

```
engine_loop_ms > ENGINE_LOOP_BUDGET_MS (default 200) for 10 s:
    gateway halves its publish rate (down to UI_MIN_PUBLISH_MS, default 5000)
    footprint cell text dropped, orb paused, Options table refreshed on demand only
    flag UI_THROTTLED on the IT Desk page
still over budget:
    raise ENGINE_OVERLOADED — a P1 health fault, shown in red
```

**The engine never slows itself to keep the UI smooth.** The only response to load is to give
the display less.

### 3.C.5 Tests that prove it

| Test | Pass condition |
|---|---|
| Frozen browser | Browser tab paused for 5 min mid-replay: every engine decision, timestamp and order identical to the unpaused run |
| Gateway killed | UI gateway process killed mid-session: engine decisions unchanged; entries stop only when the heartbeat timeout fires, exactly as the dashboard rule says; exits and management continue |
| Slow database | Supabase latency injected at 5 s: zero change in decision timing; journal rows arrive late and complete |
| Flood | Replay of the fastest recorded session at 10× speed: decision-loop p99 within budget; UI frames dropped and counted, never queued |
| Heavy render | Footprint at 60 bars with all layers on: heartbeat never misses |

---

## 4. What to tell the builders

1. **Build the `nodes` table first.** Every desk registers its outputs as nodes with
   `depends_on`, `family` and `maturity`. Retrofitting provenance later is far harder than
   writing it in.
2. **Validate the DAG at startup.** A cycle is a build error, never a warning.
3. **Enforce one family per node in code.** This is the ECS's correctness condition, not a
   style rule.
4. **The event bus carries notifications, never reasoning.** If an LLM appears in a bus
   handler, that is the mesh reappearing under another name.
5. **Memory is post-session only.** It reads everything and is read by nothing while the
   market is open.
6. **One reflective pass per session**, batched, after the fund is flat.
7. **Log `llm_call_log` on every model call.** The budget is the constraint that makes
   this architecture necessary, so it must be visible.
8. **Nodes live in memory; persist state transitions only** (§3.A.1). A write per
   evaluation is 1.9 TB/year and 106 hours of network per day.
9. **Validate the DAG at deploy and in START preparation**, never first inside the
   pre-open window (§3.A.2).
10. **Bounded event queues, drop-oldest, visible drop counters** (§3.A.3). A desk that
    cannot keep up must flag `EVENT_BACKPRESSURE`, not publish late conclusions as
    current.
11. **The reflective pass writes proposals, never config** (§3.A.4).
12. **Trading first, display last** (§3.C). Separate UI process, latest-value buffer, coalesced
    frames, write-ahead recording, heartbeat in a Web Worker. The UI may lag; trading may not.

---

## 5. The one-line version

**Shared memory, not conversation.** Every node visible to every agent at all times,
propagating in microseconds, with provenance — and the agents reasoning over that shared
state rather than at each other.

Neurons do not hold meetings. They fire into a shared medium, directionally, and the
structure of what connects to what is the computation.
