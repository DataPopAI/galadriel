# Failure audit

Read of every desk prompt, `orderflow_knowledge.yaml`, `strategy_registry.yaml` and
`SYSTEM_ARCHITECTURE.md`, looking for mathematical and logical failure modes.
Infrastructure excluded per instruction.

**22 findings. Four are severe.** Severity means consequence if it fires, not
probability.

Each is marked **CONFIRMED MISSING** (I grepped and it is not in any file) or **NEEDS
VERIFICATION** (may be covered somewhere I did not find).

---

## SECOND SCAN — nine more, found by looking for lifecycle bugs

The first scan looked for structural gaps. This one looked for the class the owner found
in §8.4A: **formulas that are correct in steady state and degenerate at a boundary** —
t=0, session start, a state transition, or an interaction between two earlier fixes.

**Two of these were created by earlier fixes in this very audit**, which is the main lesson
from the exercise: a safety feature that interacts with another safety feature can disable
both.

### 🔴 G2 — the daily auto-stop would block the next morning's START

**SEVERE, and it would have fired on day two.** `AUTO_STOP_TIME = 15:45` fires STOP every
session. STOP step 5 sets `KILL_SWITCH = true`, and START is refused until the owner clears
it.

**So every automatic end-of-day stop would have locked out the following morning**, needing
manual kill-switch clearing before every session. A safety feature creating a daily
operational failure.

**Fixed:** `STOP_REASON` distinguishes the three cases. `MANUAL` and `HARD_HALT` latch the
kill switch; `AUTO` does not. A manual stop means the owner decided to stop and that intent
should persist; an automatic one means the session ended, which is not a decision about
tomorrow.

### 🔴 G3 — the stop repricing would exhaust its own budget in seconds

**SEVERE, and self-defeating.** §8.5B.4 reprices the protective order **every publish
cycle** to keep it at the authoritative level — the fix for F9's unit divergence. It was
written as counting against `MAX_MODS_PER_POSITION = 6`.

At a 250 ms publish interval, a 30-minute hold is **~7,200 cycles.** The budget would be
spent in seconds, after which **the order stops being repriced and drifts away from its
authoritative level — exactly the divergence the repricing existed to prevent.**

**Fixed:** two separate budgets. *Translation* reprices are unlimited, rate-limited by
`REPRICE_MIN_INTERVAL_SEC = 5`. *Decision* modifications — moving the authoritative stop —
remain capped at 6. **The distinction is whether the stop's meaning changed**: a reprice
expresses the same decision in current premium terms, and only a decision needs a budget.

### G1 — `MIN_STOP_DISTANCE` referenced a retired parameter, and mixed units

`MIN_STOP_DISTANCE = max(STOP_FLOOR_PTS, NOISE_MULT × premium_ATR)` survived F23's
retirement of `STOP_FLOOR_PTS` to `null`. Two faults: a dangling reference whose behaviour
depends on how the language handles `max(null, x)`, and a **unit mismatch** —
`STOP_FLOOR_PTS` was underlying points, `premium_ATR` is premium points.

**Fixed:** `MIN_STOP_DISTANCE = d_noise`, the same quantity the placement logic produced.
It also shrinks legitimately as the hold horizon shortens, rather than being a fixed
barrier.

### G6 — TCS reads maximally favourable at entry

**Same class as the bug the owner found.** `c3 effort_asymmetry` tests
`pullback_vol <= 0.60 × impulse_vol`. **Before any pullback exists, `pullback_vol = 0`, so
the test is trivially true and `c3 = 1.0` — maximally favourable.**

TCS is therefore **inflated at entry**, which over-dampens reversal votes (§15.8 dampens
by `1 − TCS`) **exactly when the position is newest and most fragile.** The degraded-mode
table covered `FOOTPRINT_QUALITY_LOW`, missing tables and too few swings — not "no pullback
yet."

**Fixed:** `c3 = 0.5` neutral with `TCS_NO_PULLBACK` flagged. Never 1.0.

### G4 — the gate's own falsification test was unrunnable

§3.A.4 said **"DO NOT compute ECS"** on a context rejection. §3.A.6 requires shadow-logging
every rejected signal with what the trade would have done — **which needs the conviction
score.** As written, the gate could never be falsified.

**Fixed:** compute `ecs_shadow` for the log only, never reaching sizing, the EV gate or an
order path. **Named `ecs_shadow`, not `ecs`** — a field named `ecs` on a rejected signal
will eventually be read by something that acts on it.

### G5 — a guard written for one population would permanently disable `u9`

`u9` ranks the current move against **completed moves**, of which a session has perhaps 5
to 20 — not the 200 that `PCTILE_MIN_SAMPLES` requires. Applying that guard would return
null forever: **a component disabled permanently by a guard written for a different
population.**

**Fixed:** `u9` ranks against completed moves over a trailing 10 sessions, minimum 30
moves. And the honest consequence is stated — `u9` is **not** self-calibrating to today,
because today's sample is too small to rank against.

### G7 — `Acceptance` fires on almost any price early in the session

`a2` requires bucket volume past `HVN_MULT × session mean`. **In the first minutes the
session mean is tiny**, so the threshold is trivially exceeded and `a2` fires on almost any
sustained price.

**Fixed:** `a2 = null` until `maturity >= PROFILE_MIN_MATURITY`.

### G8 — the documented arming time is wrong by ten minutes

`OPEN_BLACKOUT_MIN` lifts at **09:35**, but the Context Gate needs `auction_state`, whose
early-session path needs the Efficiency Ratio over 30 one-minute bars — **available at
09:45 at the earliest.** Between 09:35 and 09:45 the gate returns `UNDEFINED` and refuses
everything.

Two rules that each appear to permit trading from 09:35 while together they do not. Not
dangerous, but a builder would chase the discrepancy.

**Fixed:** publish `effective_arm_time`. **And explicitly do not "fix" it by shortening
`ER_WINDOW`** — 30 bars is what makes the ratio meaningful, and a 10-bar ER at 09:25 would
be noise wearing a label.

### G9 — the theta test fires too late on the one day decay matters most

`θ_per_min = |θ| / SESSION_MINUTES` is linear. **Theta accelerates as `T → 0`**, so on
expiry day this **understates late-session decay** and the §8.5 test fires late — on
precisely the day the position is being eaten fastest.

**Fixed:** on expiry, finite-difference the price directly —
`θ_per_min = BS(T_now) − BS(T_now − 1min)` — rather than dividing a daily figure.

### G10 — the G5 fix introduced two undeclared parameters

Found by running the check the G-series itself recommended. The G5 fix introduced
`U9_MIN_MOVES` and `MOVE_LOOKBACK_SESSIONS` and **declared neither in any configuration
list** — so they would have been read from config and come back undefined.

**Exactly the G1 pattern, one turn later.** Fixed, and the check is now a pre-flight gate
rather than something to remember.

### G11 — a dangling cross-reference introduced while fixing G8

The G8 fix added a pointer to **`§6.2B.0`**, which does not exist — the arming block lives
in §3.A.1a. Caught by a reference validator run across the file.

**Both of these were created by fixes to the previous batch**, which is the same lesson
again and the reason the three new pre-flight gates below exist.

### Owner change — arming is now a state, not a clock

Per owner instruction: **look for opportunities once 30 bars of ER exist, however long that
takes.**

```
ARMED requires: START pressed, SESSION_TYPE tradeable, ER at ER_WINDOW (30) bars,
                auction_state resolved, PCTILE_SOURCE != NONE, dashboard present,
                and enough session left for MIN_TIME_STOP_MIN
Until then:     arm_state = BLOCKED, with the blocking condition NAMED
```

On a clean session ER binds at **09:45**, so `OPEN_BLACKOUT_MIN`'s 09:35 is **subsumed**
rather than contradicted and remains only as a floor.

**The reason state beats clock: data gaps push arming later, correctly.** A five-minute
feed drop leaves 25 bars at 09:45 and 30 at 09:50, so the fund arms at 09:50. **A clock
would have armed on 25 bars of ER** — a different and worse statistic wearing the same
name. `effective_arm_time` publishes the actual timestamp so the Memory Desk can measure
how often gaps delayed a session.

### Three new pre-flight gates, from this exercise

| Gate | Catches |
|---|---|
| **Parameter integrity** — every parameter in a formula exists and is non-null | G1, G10 |
| **Counter consumers** — every budgeted counter has a declared consumer list, and no unlisted path decrements it | G3 |
| **Baseline definitions** — every "vs entry" or "vs peak" component declares its baseline window and its t=0 behaviour | G6, and the owner's original find |

Plus a reference validator across every prompt, which found G11 and should run in CI.

### The pattern worth keeping

Of these eleven, **two were created by earlier fixes** (G2, G3), **two were dangling
references left by earlier fixes** (G1, G4), and **two more were created by the G-series
fixes themselves** (G10, G11). That is a **55% self-inflicted rate**, and it is
the argument for the startup assertions in F11 and the DAG validation in
`SYSTEM_ARCHITECTURE` §3.A.2: **a specification this size cannot be kept consistent by
reading it.**

Add to the pre-flight gates: **assert that every parameter referenced in a formula exists
and is non-null**, and that every budgeted counter has a declared consumer list. Both G1
and G3 would have been caught at startup.

---

## RESOLUTION STATUS — all 23 addressed

| # | Finding | Fixed in |
|---|---|---|
| **F1** | Partial exit → short position | Execution §6.2C.1, §6.2C.2 — protective qty invariant, atomic resync, exits always full |
| **F2** | No aggregate delta cap, accidental straddles | Execution §6.2C.3, Risk Desk — net/gross delta caps, `OPPOSITE_SIDE_POLICY = BLOCK` |
| **F3** | Expiry-day flatten margin | Execution §6.2B.3 — `EXPIRY_FLAT_TIME = 15:00`, 30 min of margin, and clear of the VWAP settlement window. **Expiry days ARE traded** |
| **F4** | Theta test optimistic at large `v` | Execution §8.5 — `v` capped at `2.0 × ATR_per_min` |
| **F5** | Stops not tick-aligned | Execution §8.5A.8a — floor/ceil to tick, safe direction |
| **F6** | Division by zero, NaN propagation | Orderbook §6.9 — null not zero, fail-closed in vetoes |
| **F7** | `q(g)` not measurable | Execution §8.5A.6b — `Q_HALVE_MAX = null`, synthetic or record-forward, never guessed |
| **F8** | R:R never rechecked | Execution §9.2F — `rr_live`, priority 4a exit |
| **F9** | Stop unit ambiguity | Risk Desk — premium is authoritative, underlying derived |
| **F10** | No day-one percentile fallback | Orderbook §6.10 — `PCTILE_SOURCE: NONE` returns null |
| **F11** | Weight sums unasserted | Indicators §11.A.1 — refuse to start on failure |
| **F12** | Lessons survive `calc_version` bump | Memory §10.B.1 — `SUPERSEDED`, excluded not deleted |
| **F13** | `p_win` circular on day one | Strategies §7.A.1 — pessimistic prior, flagged unfitted |
| **F14** | Reflective pass unbounded | Memory §10.B.2 — 200 nodes by contribution, 6,000 token cap |
| **F15** | Lot size unversioned | Indicators §11.A.2, Memory §10.B.1 — stored per session and trade |
| **F16** | Clock drift unchecked for decisions | Execution §6.2B.5 — NTP, drift halt, pre-flight gate |
| **F17** | No registry-drift detection | Memory §10.B.3 — mismatch **voids** the trade from the sample |
| **F18** | Modelled vs realised gain-to-cost | Strategies §7.A.2 — raise the threshold, don't trust the model |
| **F19** | Muhurat on a weekend | Execution §6.2B.4 — classify from the calendar flag, never the weekday |
| **F20** | Time stop vs remaining session | Execution §6.2B.6a — enforced; last entry ~15:08 |
| **F21** | Duplicate strategy on one signal | Execution §6.2C.4 — one position per (direction, level_id) |
| **F22** | Theta sign unasserted | Execution §6.2B.5 — pre-flight gate |
| **F23** | `STOP_FLOOR_PTS = 8` hit by noise 83% of the time | Execution §8.5B — parameter **retired**, replaced by an IV-derived noise floor |

### F23 — ADDED: `STOP_FLOOR_PTS = 8` is hit by noise 83% of the time

**SEVERE, found while building the stop strategy.** Barrier-touch probability for a
driftless walk is `2Φ(−d / σ√t)`. At Nifty 25,000 with IV 12%, one sigma over 15 minutes
is **37.8 points**:

| Stop | P(hit by noise in 15m) |
|---|---|
| **8 pts** | **83%** |
| 25 pts | 51% |
| **49 pts** | **19%** |

**A stop 8 points away is hit by noise alone 83% of the time inside the minimum hold.**
The thesis never gets to be right or wrong. The YAML's own note — *"below this, ordinary
Nifty noise triggers the stop"* — was exactly right; the value was wrong by a factor of
six.

**Fixed in Execution §8.5B:** `STOP_FLOOR_PTS` is **retired**, not refitted, and replaced
by `max(d_structural, d_noise, d_liquidity, d_atr)` where `d_noise` is derived from implied
volatility. Any fixed value is wrong at some IV level, which is why the parameter is gone
rather than enlarged.

**Side effect worth noting:** the noise floor (~48 pts at IV 12%) with `MIN_RR = 1.5` makes
the target ~72 points, which **enforces the anti-scalping mandate more effectively than
`MIN_TARGET_PTS = 15` ever did** — derived from the instrument's volatility rather than
asserted.

**This is measurable from the archive today**: for every historical setup, compute
`d_noise` and check whether an 8-point stop would have been hit before the setup resolved.
No trades required.

---

**Two findings produced the largest changes, and neither was a small patch:**

- **F1** became a set of *invariants* checked every cycle against the broker rather than a
  rule in the scale-out path, because the bug can also arrive from a broker-decided partial
  fill that no internal rule controls.
- **F7** could not be fixed, only made honest. The `q(g)` curve is specified, the data to
  build it does not exist, and the gate now runs without it and says so — rather than
  running on a guessed probability that would report a confidence the fund does not have.

### What the owner's own decisions removed

Three findings were resolved by owner rules rather than by code:

- **No trading on expiry days** eliminated F3 outright.
- **Start/Stop as owner actions** removed the self-starting scheduler and with it a class
  of "started when it should not have" failures.
- **Dashboard presence gating entries** adds supervision — at the cost of unattended
  operation, which is noted in §6.2B.6 as a deliberate trade.

---

## SEVERE — can create a position the mandate forbids, or an uncapped loss

### F1. Partial exit leaves an oversized protective order → **a short position**
**CONFIRMED MISSING.** §7.4 covers partial fills on *entry* only.

Hold 3 lots with a 3-lot stop order. Scale out 1 lot per §8.6. Now **2 lots held, 3-lot
stop live.** If the stop triggers, the broker sells 3 → **net short 1 lot.**

The fund is long-only. A short option position is unbounded loss, outside every risk
calculation, and arrives silently from a correct-looking scale-out.

```
RULE: any change in position quantity MUST modify every protective order's quantity
      in the SAME action. Never sequential.
      If the modify fails -> CANCEL the protective order and re-place at the correct
      quantity. A wrong-sized stop is worse than none for the seconds involved.
RECONCILE every cycle:  Σ protective_order_qty == position_qty, else HARD HALT.
```

This also fires on a partial *exit* fill: a 3-lot exit that fills 2 leaves a 1-lot
position and a stale 3-lot stop.

### F2. No cap on aggregate delta, and no rule against accidental straddles
**CONFIRMED MISSING.** `MAX_POSITION_LOTS` caps lots; nothing caps exposure or direction.

Two problems:

**Accidental straddle.** Nothing prevents holding a CE and a PE simultaneously. Two
strategies firing opposite directions both pass their gates and the fund is long a
straddle — a volatility position it never chose, never sized, and whose risk model does
not describe it. Both legs bleed theta and the directional thesis of each is cancelled.

**False diversification.** Three positions in Nifty options are **one bet with three
tickets.** Every Nifty option is perfectly correlated to Nifty. `MAX_OPEN_RISK` as a sum
of per-trade risks understates true risk, because the per-trade risks are not
independent.

```
MAX_NET_DELTA_UNITS   cap on |Σ (lots × 65 × delta × sign)|
MAX_GROSS_DELTA_UNITS cap on  Σ |lots × 65 × delta|      (catches the straddle)
OPPOSITE_SIDE_POLICY  BLOCK (default) | NET_ONLY | ALLOW_WITH_ACK

RULE: a new CE while holding a PE (or vice versa) is BLOCKED by default.
      If the new signal is strong enough, CLOSE the existing position first —
      which is two decisions, per §9.2E.
```

### F3. Expiry-day flatten has one minute of margin
**NEEDS VERIFICATION.** `EXPIRY_CUTOFF_TIME` 14:00 blocks new entries; `HARD_FLAT_TIME`
15:29 flattens. Expiring index contracts stop at **15:30**.

**Sixty seconds between the fund's deadline and the contract's.** If the flatten fails —
no bid, limit unfilled, modify race — the option goes to settlement. ITM settles in cash;
**OTM expires worthless and the entire premium is lost**, which is a 100% loss on that
position rather than a stop-sized one.

```
EXPIRY_FLAT_TIME = 15:00 IST on expiry day for expiring contracts
```

Thirty minutes, not one. **And it coincides with the 15:00-15:30 VWAP settlement window**
(M4), where directional travel is mechanically damped — so the last half hour on expiry
is the worst window to be holding long premium anyway. Leaving earlier costs nothing
real.

### F4. The theta test's gamma term is optimistic at large `v`
**CONFIRMED MISSING** — no cap on `v`.

```
dP/dt = δ·v + 0.5·γ·v² − θ_per_min
```

A long option always has **positive gamma**, so `0.5γv²` is always positive and **grows
quadratically**. At large `v` it dominates and `dP/dt` looks excellent.

But this is a second-order Taylor expansion. It is accurate for small `v` and
increasingly wrong for large `v`, and it is wrong in the *favourable* direction — the
expansion overstates gains because it omits the negative higher-order terms and ignores
that IV typically falls after a fast move.

**So the single rule most responsible for exiting a fading position gets quietly disabled
exactly when price is moving fast.**

```
v_capped = min(v, V_CAP_ATR_MULT × ATR_per_min)     # V_CAP_ATR_MULT default 2.0
Use v_capped in the quadratic term. Flag THETA_TEST_V_CAPPED when it binds.
```

Alternatively reprice the option at `S + v·Δt` with full Black-Scholes rather than
expanding — more accurate, and the machinery already exists for the gamma-flip scan.

---

## HIGH — wrong numbers that look right

### F5. Computed stop prices are not tick-aligned
**CONFIRMED MISSING.** Grep found no tick-alignment rule for computed stops.

Option premiums tick at **0.05**. `entry − d/2` from the halving rule, `BE_price`,
`PREMIUM_STOP_PCT × premium` — none land on a tick by construction. **An unaligned price
is rejected by the exchange**, and a rejected stop modification leaves the old stop live
while the system believes the new one is in place.

```
Round every computed order price to TICK_SIZE (0.05), and round in the SAFER direction:
    long stop  -> round DOWN   (further from price)
    long target-> round UP
Never round a protective level toward the current price.
```

The direction matters: rounding a stop *up* by 0.04 tightens it by 0.04 on every
placement, and across hundreds of trades that is a systematic bias nobody would find.

### F6. Division-by-zero and NaN propagation are not systematically guarded
**RESOLVED** — structurally, in `SYSTEM_ARCHITECTURE.md` §3.B. The per-expression approach
attempted here could not work: several hundred computed fields across seven desks is several
hundred places to forget a guard, and a forgotten guard fails silently in the dangerous
direction. §3.B.1 instead promotes the node registry's `depends_on` to an enforced
precondition, so a function is never invoked without its inputs; §3.B.2 gives every field
three typed outcomes with `null` for both missing and degenerate inputs; §3.B.3 fixes the
polarity problem identified below by requiring every gate and veto to declare `on_null`,
with `PASS` forbidden outright.

Unguarded quotients I can identify:

| Expression | Zero when |
|---|---|
| `FI = (buyVol − sellVol)/(buyVol + sellVol)` | No classified volume in the window |
| `ER = \|net\|/Σ\|moves\|` | Price never moved — a frozen tick |
| `norm(x) = x / max(candidates)` | All candidates zero |
| `poc_strength = POC_vol / mean_bucket_vol` | Empty profile |
| `turnover_ratio = volume/oi` | Zero OI at a strike |
| `concentration = oi/total_oi_side` | Total OI zero |
| `q(g)` lookup | Empty bucket in the curve |

**A NaN compared with a threshold returns false**, so a NaN silently becomes "condition
not met." In a gate that is a refusal — safe. **In a veto it is a pass — unsafe.** The
same NaN is safe in one place and dangerous in another, and nothing in the prompts
distinguishes them.

```
RULE: every quotient returns null on a zero denominator, never 0 and never NaN.
      Every consumer of a nullable value declares its null behaviour explicitly.
      A null in a VETO position must FAIL CLOSED (veto fires).
      Assert no NaN ever enters a published snapshot.
```

### F7. `q(g)` may not be measurable from available data
**CONFIRMED GAP.** §8.5A.5 and §8.5A.6b both require the `q(g)` curve, and §8.5A.6b makes
it a hard gate condition.

`q(g)` is the probability that *option premium* returns to a level, so it needs
**continuous option premium paths**. Available data: 3 years of ATM IV (daily), 60
sessions of option chains (**snapshots**, not continuous), 3 years of Nifty 1-minute
candles.

**There is no continuous intraday option premium history.** So `q(g)` cannot be measured
directly today.

Two honest options:

1. **Synthesise** premium paths by repricing Black-Scholes along the 1-minute Nifty path
   with IV held at its daily value. Workable, and it ignores intraday IV moves and the
   real bid-ask — so label results `Q_CURVE_SYNTHETIC` and treat them as provisional.
2. **Record forward** from day one: store the premium path of every traded position, and
   build `q(g)` from the fund's own trades. Correct but slow — ~100 trades before it
   means anything.

**Until one exists, `HALVE` cannot use condition 4.** Set `Q_HALVE_MAX = null`, use
conditions 1, 2, 3 and 5 only, and flag `HALVE_UNGATED_Q`. **Do not substitute a guessed
`q`** — a fabricated probability in a gate is worse than a missing one, because the gate
then reports confidence it does not have.

### F8. R:R is validated at entry and never rechecked as delta drifts
**CONFIRMED MISSING.**

§4.4 recomputes R:R from `stop_underlying`, the target and the option's delta. **At
entry.** As the underlying moves, delta changes — a 0.50-delta option can become 0.30
delta after an adverse move — so the same underlying stop now implies a different premium
loss, and the same underlying target a different premium gain.

**A trade that passed `MIN_RR = 1.5` at entry can be at 0.9 an hour later with nothing
having gone wrong.**

```
Recompute rr_live every PUBLISH cycle from CURRENT delta.
If rr_live < RR_ABANDON (default 1.0) sustained for RR_ABANDON_MIN (default 3 min):
    exit as a patient exit, log RR_DEGRADED.
```

This is distinct from the theta test: that asks whether the position is *currently* being
paid, this asks whether the *remaining* trade is still worth its remaining risk.

### F9. Stop conversion between underlying and premium is not pinned
**NEEDS VERIFICATION.** The system holds `stop_underlying`, `STOP_TICKS`,
`PREMIUM_STOP_PCT` and `STOP_FLOOR_PTS` — four stop concepts in two different units.

```
premium_stop ≈ entry_premium − δ × (entry_underlying − stop_underlying)
```

That approximation uses delta at one moment. If the authoritative stop is in underlying
terms but the *order* is in premium terms, the two drift apart as delta changes, and
nobody notices because each looks right in its own unit.

```
RULE: ONE unit is authoritative. Recommend PREMIUM, because the order lives there
      and the broker enforces it there.
      Derive the underlying equivalent for display and for structural reasoning,
      and mark it derived.
      Reconcile every cycle: does the live stop order price still equal the
      authoritative stop? Any divergence is a HARD HALT, not a warning.
```

### F10. `PCTILE_SOURCE: PRIOR_SESSION` has no fallback on day one
**CONFIRMED GAP.** §3.A.1 falls back to the prior session's percentile distribution during
the opening window. **On the first session there is no prior.**

```
If no prior session: PCTILE_SOURCE = NONE.
Every percentile-gated detector returns null, not a default.
Blocks trading until PCTILE_MIN_SAMPLES accumulates within the session —
which on day one means roughly the first hour. That is correct, not a bug.
```

Covered in spirit by cold start (§7.0) but not stated for this specific fallback, and a
builder reading §3.A.1 alone would reach for a hardcoded default.

---

## MEDIUM — degrades quality or hides problems

### F11. ECS and TCS weights are never asserted to sum to 1.00 at runtime
**CONFIRMED MISSING.** `Π supᵢ^wᵢ` with weights summing to 0.95 instead of 1.00 silently
rescales every score. A config edit, a stage-2 rebalance applied twice, or one typo does
it, and **every ECS reads slightly low forever** — no error, no alert, just a fund that
takes fewer trades than it should.

```
Assert at startup and on every config reload:
    |Σ w_ECS − 1.0| < 1e-9  and  |Σ w_TCS − 1.0| < 1e-9
Refuse to start otherwise.
```

Same for the magnet weights `w1..w4`, the level strength weights `v1..v5`, and the strike
score weights.

### F12. Lessons are not invalidated by a `calc_version` bump
**CONFIRMED MISSING.** A `PROFILE_TICK` change invalidates the archive and forces a
recompute (§8.10). **Lessons in `memory_docs` derived from the old archive survive it** and
keep being retrieved as if still valid.

```
Tag every memory_doc with the calc_version of the data behind it.
On a bump: mark affected docs SUPERSEDED, exclude from retrieval, do not delete.
```

### F13. `p_win` from ECS is circular on day one
**NEEDS VERIFICATION.** §6.1 derives win probability from conviction, and §6.2 uses it for
expected value. The mapping must be *fitted* to realised outcomes — which do not exist
before the first trades.

If an unfitted prior mapping is used, the EV gate is gating on an assumption, and if that
prior is optimistic the gate passes trades it should refuse. **State the prior explicitly,
make it deliberately pessimistic, and widen it until fitted** — an EV gate calibrated from
nothing should err toward refusing.

### F14. Reflective-pass token budget is unbounded as the graph grows
**CONFIRMED GAP.** §2.5 budgets ~4,000 tokens for reading "the whole graph." The node count
grows with sessions, strategies and research. At 500 nodes the summary alone exceeds it.

```
REFLECT_MAX_NODES (default 200), selected by contribution to outcomes, not recency.
Hard cap REFLECT_MAX_TOKENS_IN (6000). Truncate and say so.
```

### F15. Lot size is not versioned with the archive
**CONFIRMED MISSING.** SEBI has changed index lot sizes twice in two years (Nifty 25 → 75 →
65). Historical R values, per-lot costs and expectancy figures computed under lot 75 are
**not comparable** to those under 65.

```
Store lot_size with every archived session and every logged trade.
Normalise expectancy to R, never to rupees per lot, when comparing across a change.
```

### F16. Clock drift is checked for feed data but not for decisions
**NEEDS VERIFICATION.** `MAX_CLOCK_SKEW_MS` guards feed timestamps. `HARD_FLAT_TIME`,
`OPEN_BLACKOUT_MIN` and `EXPIRY_FLAT_TIME` are all decided on the **local clock.** A local
clock an unknown amount slow means flattening late — past the deadline the whole rule
exists to enforce.

```
Sync to NTP at startup and hourly.
Compare local clock against exchange timestamps every cycle; |drift| > CLOCK_DRIFT_HALT_MS
(default 2000) -> HARD HALT.
Derive HARD_FLAT from the EXCHANGE clock where the feed supplies one.
```

### F17. Nothing detects a strategy trading outside its registered definition
**CONFIRMED MISSING.** The registry pre-registers entry rules. Nothing checks that live
trades match them.

A code change, a config drift or a bug can make `vp_lvn_traversal` fire on something its
registration does not describe — and it would still accumulate trades against that
registration, corrupting the statistics that decide promotion.

```
Every trade logs the registered entry condition and the ACTUAL values that satisfied it.
Post-session, assert each trade satisfies its strategy's registered rule.
A mismatch VOIDS that trade from the strategy's sample and raises REGISTRY_DRIFT.
```

### F18. `MIN_GAIN_COST_MULT` uses a modelled gain, not a realised one
**NEEDS VERIFICATION.** `modeled_gain_at_target_per_lot` gates entry at 5.0×. It is
*modelled*. If the model is optimistic — delta assumed stable, no IV decline, target
assumed reached — the gate passes trades whose real multiple is below 5.0.

```
Log modelled vs realised gain-to-cost on every trade.
If the median realised is below MIN_GAIN_COST_MULT × 0.7, the model is optimistic:
raise the threshold rather than trusting the model.
```

---

## LOW — worth fixing, unlikely to cause a loss alone

### F19. Muhurat sessions can fall on a weekend
**CONFIRMED GAP**, and a real one. Diwali Muhurat 2026 fell on **Sunday 8 November**.

A scheduler running Monday–Friday would never fire — but one keying off "is the exchange
open" would trade a session the owner wants skipped. See the lifecycle spec for the fix.

**Note:** Muhurat is **Diwali only**. Dussehra is a full holiday with no session, so there
is nothing to skip there — avoiding it needs no rule.

### F20. `MIN_TIME_STOP_MIN` is not checked against remaining session time at entry
**NEEDS VERIFICATION.** §6.2A notes the practical last entry is ~15:08. Whether that is
*enforced* rather than observed is not stated.

```
Refuse entry if  now + MIN_TIME_STOP_MIN > FLAT_START_TIME.
```

### F21. No guard against duplicate strategy firing on one signal
**CONFIRMED MISSING.** Several registry entries can fire on the same underlying
observation — `conf_absorption_at_naked_poc` and `fp_delta_divergence_reversal` could both
fire at the same level on the same bar.

Two entries, one signal, double size. The independence partition (§2.3) protects the ECS
families; it does not protect against two *strategies* claiming the same evidence.

```
One position per (direction, level_id) at a time.
A second strategy firing on an occupied level is logged as CONFLUENCE, not sized.
```

### F22. Theta sign from the feed is not asserted
**NEEDS VERIFICATION.** `θ_per_min = |θ|/SESSION_MINUTES` uses absolute value, which is
correctly defensive. But if the feed ever reports theta **positive for a long option** —
a sign-convention difference — then other uses of raw `theta` (such as `theta_pct`) would
have the wrong sign while the abs-guarded one stays right. **A half-corrected sign is
harder to find than a wholly wrong one.**

```
Assert at startup: for a long option, feed theta implies DECAY. Halt if not.
```

---

## What I checked and found sound

- Geometric ECS collapsing on single-family dissent — correct, and the worked table is right
- `VETO_SUP` as a separate rule from the weights — correct, dissent location matters
- Sizing on `max_loss_per_lot` rather than stop distance — conservative and deliberate
- Percentile and ATR-based thresholds instead of transferred absolutes — right for Nifty
- Single-use TEST partition, BH correction, deflated Sharpe — the overfitting discipline holds
- Memory post-session only; no lesson citing another lesson — the self-reinforcement countermeasures are sound
- Halving never crossing entry — the property is real and correct
- Hard halts requiring human clearance — right, for the stated reason
- Cold start routing through existing degraded paths — avoids an untested code path

## Suggested order of work

**Before any live trade:** F1, F2, F3, F5, F6, F9, F11, F16, F22 — all cheap, all able to
produce a wrong position or a wrong number.

**Before PAPER results are trusted:** F4, F7, F8, F10, F13, F17, F18 — these corrupt the
statistics rather than the positions.

**Before the archive matters:** F12, F15.

**When convenient:** F14, F19, F20, F21.
