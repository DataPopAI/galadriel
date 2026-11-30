# Analysis-layer bug audit — orderflow, footprint, options, and the combination

Nine new defects, none of them previously recorded in `FAILURE_AUDIT.md` (F1–F23, G1–G12).
Every one was verified by computing it, not by reading.

**The two critical findings share a shape:** a quantity that is *supposed* to measure
market conviction reaches its **maximum** value on **degenerate input**. Neither raises a
flag, because every component is inside its valid range.

| # | Defect | Layer | Severity |
|---|---|---|---|
| H1 | Efficiency Ratio reads **1.000** on a near-frozen feed | Indicators | **CRITICAL** |
| H2 | `F_trend` leaks into two other ECS families as a `sign()` | Combination | **CRITICAL** |
| H3 | Weekly options priced off the **monthly** futures | Options | **SEVERE** |
| H4 | Flow and Book are 55% of ECS and share one upstream computation | Combination | **SEVERE** |
| H5 | Side-of-level fields consumed up to 30 s stale | Combination | **SEVERE** |
| H6 | Unfinished auction evaluated on a 100-tick bucket | Footprint | MODERATE |
| H7 | `BAR_DELTA_DIVERGENCE` cannot fire on a negative prior delta | Footprint | MODERATE |
| H8 | Stale-quote rule in trade classification is self-contradictory | Orderflow | MODERATE |
| H9 | `delta_poc` discards the sign of the delta | Footprint | MINOR |

---

## H1 — CRITICAL. A dead feed is the cleanest trend the system can see

Indicators Desk §6.7.1:

```
ER(n) = |P_t − P_(t−n)| / Σ|P_i − P_(i−1)|        over the last n = 30 1-minute bars
```

**There is no guard on the denominator beyond zero**, and the ratio is scale-free. So:

| 30-bar input | ER |
|---|---|
| Perfectly frozen (feed dead) | `null` — correctly caught |
| **One tick of movement, 30 bars otherwise flat** | **1.000** |
| Two ticks, same direction | **1.000** |
| Normal quiet rotation | 0.000 |
| A flawless 45-point trend | **1.000** |

**A feed that moved one tick in thirty minutes scores identically to a perfect 45-point
directional auction.** It then ranks at the 100th percentile of the trailing 60 sessions,
`ER_p >= ER_IMBALANCE_PCTILE` passes, `auction_state` becomes `IMBALANCE_UP`, and that is
one of the three Context Gate tests satisfied.

Worse, it satisfies arming. §3.A.1a requires 30 completed ER bars and
`auction_state != UNDEFINED`, and both conditions are met by a feed that is barely alive.
**The one state designed to prove the market is readable is passed most easily by a market
that is not being read at all.**

Only the exactly-zero case is caught, and that is the one case that cannot happen in
practice — a partially-stuck feed, a thin pre-holiday session, or a single late print all
produce a small non-zero path.

**The guard belongs on absolute movement, not on the ratio.** ER is meaningless below some
minimum path length; require `Σ|P_i − P_(i−1)| >= ER_MIN_PATH_PTS` and
`|net| >= ER_MIN_NET_PTS`, both derived from the session's own ATR rather than typed in,
and return `null → UNDEFINED` below either. A ratio of two tiny numbers carries no
information regardless of what it equals.

### H1.1 Why no existing check catches it

- §6.9 null discipline guards zero and NaN. **1.000 is neither.**
- The data-health panel checks trade rate and feed liveness, but a partially stuck feed
  still delivers quotes and bars.
- The ER percentile makes it worse, not better: ranking 1.000 against 60 sessions puts it
  at the top every time.

---

## H2 — CRITICAL. The ECS's independence assumption is violated inside its own definitions

Execution Desk §3.4 and §3.5:

```
l2 = shape:  TREND → sign(F_trend)·0.5 | ... | D → −0.4·sign(F_trend)      (in F_location)
c2 = gamma regime:  NEGATIVE → +0.4·sign(F_trend) | POSITIVE → −0.5 | ...  (in F_chain)
```

**`F_trend` is an input to `F_location` and to `F_chain`.** The entire justification for the
weighted geometric mean (§4.1, §4.54) is that each family is an *independent* opinion, so
that opposition cannot be averaged away. Three of the five are not independent.

Two separate failures follow.

### H2.1 It is a `sign()`, so noise is amplified 39×

`sign()` discards magnitude. A trend score of `+0.001` — which is no trend at all — produces
exactly the same `l2 = +0.5` and `c2 = +0.4` as a trend score of `+1.0`.

Holding every other input fixed and moving only `F_trend` across zero:

| `F_trend` | `F_location` | `F_chain` | ECS | Enters at 0.70? |
|---|---|---|---|---|
| +0.080 | 0.800 | 0.470 | **0.7191** | **YES** |
| +0.001 | 0.800 | 0.470 | **0.7110** | **YES** |
| 0.000 | 0.300 | 0.350 | 0.6765 | no |
| −0.001 | −0.200 | 0.230 | 0.6324 | no |
| −0.080 | −0.200 | 0.230 | 0.6247 | no |

**A 0.002 change in one family's score swings the ECS by 0.0785 and carries it across
`ECS_MIN`.** That is 39× amplification, and the crossing sits exactly where the trend
reading is pure noise.

**The regime where this triggers is the one the system is built to avoid.** `t3` exists
specifically to detect a rotational session by counting VWAP crosses — and a rotational
session is precisely where `F_trend` oscillates around zero. So in chop, `l2` and `c2` flip
sign on successive evaluation cycles, the ECS chatters across its threshold, and an entry
fires on whichever cycle it happens to be sampled. **The anti-chop logic and the sign
dependency point in opposite directions, and the sign dependency wins.**

There is also a discontinuity at exactly zero: `sign(0) = 0` in most implementations, so
`F_location` drops to 0.300 and `F_chain` to 0.350 at the single point where the other two
rows disagree by 1.0 and 0.8 respectively.

### H2.2 Trend's effective weight is not 0.15

Confining `F_trend` to its own family and holding everything else fixed:

```
ECS with trend's sign leaking into Location and Chain : 0.7110   (enters)
ECS with trend confined to its own family             : 0.6766   (does not)
Leakage                                               : +0.0344
```

**The leak alone is what carries this trade over the line.** Trend's declared weight is
0.15; its actual influence is 0.15 plus a sign-controlled share of 0.10 and 0.20.

This also quietly invalidates §7.A.3. The calibration test fits `win_rate ~ a + b × ECS`
and treats the five family scores as separable contributors. **If three of them are
functions of one, a significant `b` would not mean what the test concludes it means**, and
a per-family breakdown on failure would attribute predictive power to Location and Chain
that belongs to Trend.

### H2.3 The fix is not to delete the coupling

The coupling encodes something true: a gamma regime is directionally meaningful only
relative to the prevailing direction, and a trending profile shape is meaningful only
relative to which way it trends. **Both are real; the implementation is what is wrong.**

Three changes, and the third is the important one:

1. **Replace `sign(F_trend)` with `clamp(F_trend / TREND_REF, −1, +1)`** so a weak trend
   contributes weakly. This removes the discontinuity and the 39× amplification.
2. **Use the candidate direction `d`, not `F_trend`**, wherever the intent is "relative to
   the direction being considered." `d` is already the argument of every `sup_i(d)`, it is
   exogenous to all five families, and it reintroduces no coupling. This is the correct
   reading of both `l2` and `c2`: the question is whether a negative gamma regime supports
   *this candidate direction*, not whether it agrees with the trend family.
3. **Declare the dependency structure explicitly** and assert it at startup. If any family
   score reads another family's score, the geometric mean's premise is void and the
   assertion should fail loudly rather than the weights quietly meaning something else.

---

## H3 — SEVERE. Weekly options are priced off the monthly futures

Options Desk §1, §4.1, §6.6 and §4.4.8 all use `fp` — the futures price — as the underlying
reference, stated deliberately: *"use `fp` as the underlying reference, not the spot index,
because options are priced off the future."*

**For monthly options that is correct and more rigorous than using spot.** The option and
the future share an expiry, so the forward is the right moneyness reference.

**For weekly options it is wrong, and the fund trades weeklies on expiry day by explicit
instruction.** A weekly option expiring today has `T → 0`, so its forward *is* the spot
index. `fp` is the near-**month** future and still carries up to four weeks of cost of
carry — 30 to 80 points on Nifty at 26,000.

### H3.1 Three consequences, all on the day gamma is largest

At spot 26,000, basis 40, two hours to a weekly expiry, 50-point strike grid:

**1. ATM selection is off by a full strike.**
```
ATM = strike nearest fp   -> 26050      <- what §4.1 selects
ATM = strike nearest spot -> 26000      <- correct for an option expiring today
```
Every downstream consumer inherits this: the delta band, the strike score, `atm_offset`,
`iv_atm`, and therefore `EM`, which is `fp × IV_atm × √T`.

**2. The arbitrage-sanity filter rejects the real ATM call.** §3 excludes any CE whose
`ltp` is below intrinsic `max(0, fp − K)`. On a weekly, true intrinsic is
`max(0, spot − K)`. The filter demands the basis as well:

| Time left | Basis | Fair value of the 26000 CE | Filter floor | Verdict |
|---|---|---|---|---|
| 120 min | 30 | 28.2 | 30.0 | **EXCLUDED** |
| 60 min | 30 | 19.9 | 30.0 | **EXCLUDED** |
| 30 min | 50 | 14.1 | 50.0 | **EXCLUDED** |
| 15 min | 50 | 10.0 | 50.0 | **EXCLUDED** |

**From two hours out, the correctly-priced ATM call is discarded as a stale or bad quote**,
and it is discarded silently — `removed: [{reason: ...}]` reports it as a data-quality
exclusion, so the log says the feed was bad rather than that the filter was wrong. The
error is one-sided: a positive basis over-rejects calls and under-rejects puts, so on
expiry day the chain is systematically biased toward PE.

**3. The gamma peak is displaced by the basis.**
```
gamma peaks at K = 26040 when computed at fp
gamma peaks at K = 26000 when computed at spot
displacement = 40 points = one full strike interval
```
Gamma is at its sharpest on expiry day, so a one-strike displacement relocates the call
wall, the put wall and the gamma flip — the inputs to `c2`, which §3.5 calls *"the one
place gamma enters the decision."*

### H3.2 The fix

The underlying reference must be **chosen per expiry**, not fixed:

```
underlying_ref(expiry) =
    fp    when the option's expiry matches the futures contract's expiry
    spot  when the option expires before the futures contract
    interpolated forward for the option's own expiry, if the data supports it
```

Record the basis `fp − spot` every refresh and publish it. **Nothing in the system
currently monitors the basis at all** — the only mention is in `ob_preopen.md`, for
estimating the futures open. It is unmonitored for the entire session, including through
monthly expiry when it converges to zero and through the contract roll when it jumps.

Also confirm what the Fyers option chain's `fp` actually refers to — the near-month future,
or a synthetic forward for the selected expiry. The specification assumes the latter
behaviour while using the field name of the former, and the whole of H3 turns on which it
is. **This is a `V`-item, not an assumption to carry into live trading.**

---

## H4 — SEVERE. Two families, one upstream computation, 55% of the weight

`F_flow` (0.30) and `F_book` (0.25) are scored as independent families. Their inputs:

| Family | Component | Depends on trade-side classification? |
|---|---|---|
| Flow | `f1` CVD slope | **yes** |
| Flow | `f2` flow_FI_60s | **yes** |
| Flow | `f3` OFI | no — book quote updates |
| Flow | `f4` divergence | **yes** |
| Book | `b3` stacked imbalance | **yes** — diagonal imbalance, §6.3 |
| Book | `b4` absorption | **yes** |
| Book | `b1`, `b2` I5/I10 | no — resting liquidity |
| Book | `b5` magnet asymmetry | partly |

**75% of `F_flow` and 45% of `F_book` are functions of the §5.1 aggressor classification.**
That classification is *inferred*, not reported — §6.5.6 states it plainly — from a quote
rule with a tick-rule fallback.

So a systematic classification error does not move one family; **it moves both in the same
direction at once**, and the geometric mean cannot detect it. The product form punishes
*disagreement*; two families that are wrong together agree perfectly.

The failure mode is concrete. Tick-rule classification is biased in a fast one-way market
(prints inside the spread get assigned to the prevailing tick direction), which is exactly
when `classification_quality` degrades to MEDIUM and when the fund most wants to trade. The
bias direction is *with* the move, so Flow and Book both over-support the breakout
direction simultaneously.

`MAX_UNCLASSIFIED_PCT` (10%) catches prints that cannot be classified at all. **It does not
catch prints classified confidently and wrongly**, which is the larger population.

**Suggested handling.** Treat classification quality as a multiplier on the *joint*
flow-plus-book contribution rather than on each separately, and publish an explicit
`shared_input_fraction` so the ECS's effective number of independent families is visible.
Five families with two collapsed into one is really four, and `ECS_MIN` was set against the
belief that it was five.

---

## H5 — SEVERE. Side-of-level fields are allowed to be 30 seconds old

Execution Desk §2 sets per-family maximum ages: `AGE_FLOW` 3 s, `AGE_BOOK` 3 s,
`AGE_TREND` 10 s, `AGE_CHAIN` 15 s, **`AGE_LOC` 30 s**.

The age limits are right for what they were written for — levels move slowly, so a
30-second-old value area is still a good value area. **But the fields consumed are not
levels. They are comparisons of price against levels**, computed by the publishing desk at
*its* snapshot price:

| Field | Consumed by | What it actually encodes |
|---|---|---|
| `profile.position` | `l1` = ±0.6 | ABOVE_VA / INSIDE_VA / BELOW_VA, at the **old** price |
| `vwap.session.position` | Trend | which side of VWAP, at the **old** price |
| `naked_pocs` + direction | `l3` = ±0.3 | "price is drawn toward it", relative to the **old** price |
| `c3` level room | Chain | distance from the **old** price to the opposing level |
| `b5` magnet asymmetry | Book | distances from the **old** price |

A typical Nifty value area is 60–100 points wide. **Nifty covering 30 points in 30 seconds
is brisk but entirely ordinary**, and that is enough to cross a value-area boundary. `l1`
then contributes `+0.6` when the correct value is `−0.6` — a 1.2 swing on a ±1 scale, with
`F` (the freshness factor) fully satisfied, because 30 s is within `AGE_LOC`.

The freshness factor cannot help here. `F = Π exp(−age_i/τ_i)` penalises age uniformly, but
the error is not proportional to age — it is a **step** that occurs when price crosses the
boundary, and it is zero until then. An input can be 29 seconds old and perfectly correct,
or 2 seconds old and wrong by the full 1.2.

**The fix separates the slow part from the fast part.** Consume the *levels* from the aged
snapshot — `poc`, `vah`, `val`, `naked_pocs`, the magnet and level prices, the VWAP value —
and **recompute every position, side and distance against live price at evaluation time.**
Age limits then apply to what they were designed for. This is cheap: the levels are already
in the snapshot and the comparison is arithmetic.

---

## H6 — MODERATE. The unfinished auction fires on almost every bar

Orderbook Desk §6.5.3(a):

```
unfinished_high = bid_vol(bar_high) >= UNFINISHED_MIN_BOTH
                  and ask_vol(bar_high) >= UNFINISHED_MIN_BOTH
```

`bid_vol` and `ask_vol` are indexed by `price_bucket = floor(price / FOOTPRINT_TICK) * FOOTPRINT_TICK`,
and `FOOTPRINT_TICK = 5`, wired to `PROFILE_TICK`.

**Nifty futures tick size is 0.05, so a 5-point bucket spans 100 ticks.**

The concept requires that the **extreme tick** traded on both sides — one side was still
willing at the very top when the bar closed. Evaluated on a 100-tick bucket it asks only
whether price traded both sides somewhere within a 5-point band near the high, **which is
true on nearly every bar that spent more than a few seconds up there.** The detector
becomes a near-constant signal and the published level set fills with levels that mean
nothing.

There is a second, smaller problem in the same two lines: `bar_high` is a raw price, and the
table is keyed by bucket. Implemented literally the lookup misses and returns null, so the
detector never fires instead of always firing. **Both readings are wrong, in opposite
directions**, which is what makes this worth fixing rather than clarifying.

The 5-point coupling to `PROFILE_TICK` is correct and must stay — §6.5.1's
`profile[price] = Σ_bars (bid_vol + ask_vol)` identity depends on it. So this detector needs
its own finer-grained input: keep a separate `extreme_ticks` table at native granularity for
the bar's high and low buckets only, which is two buckets per bar and costs nothing.

---

## H7 — MODERATE. A ratio test on a signed quantity, with an empty firing window

Orderbook Desk §6.5.3(b):

```
weaker   = bar_delta < BAR_DIV_RATIO * prior_swing_high_bar_delta
bear_div = higher_high and weaker and bar_delta > 0
```

`bar_delta` is **signed**. Multiplying a signed quantity by a ratio moves the threshold
toward zero when positive and **away from zero in the negative direction** when negative:

| Prior swing-high delta | Threshold at `BAR_DIV_RATIO` 0.6 | Firing window |
|---|---|---|
| +1000 | +600 | (0, 600) |
| +300 | +180 | (0, 180) |
| 0 | 0 | **EMPTY** |
| −300 | −180 | **EMPTY** |
| −1000 | −600 | **EMPTY** |

**Whenever the prior swing high was made on net selling, `bear_div` cannot fire at all** —
`bar_delta < −180` and `bar_delta > 0` have no solution. It fails silently, with no flag and
no null; the detector simply reports no divergence forever in that configuration.

A swing high made on negative delta is common and informative — it is often a short-covering
push — so this removes a real population of signals rather than an edge case. The comparison
should be on magnitudes with the prior's sign handled explicitly, and the degenerate case
(`prior_delta <= 0`) should publish `null`, not `false`.

---

## H8 — MODERATE. The stale-quote rule cannot be implemented as written

Orderbook Desk §5.1, step 1:

> Take the quote snapshot immediately before the print. **Discard** quote snapshots older
> than `QUOTE_TRADE_SKEW_MS` (default 500 ms) relative to the print, **and mark the print
> `classification_quality = LOW`.**

**These two clauses contradict each other.** If the snapshot is discarded there is no bid or
ask, so steps 2 and 3 cannot run and the print cannot be classified at all — it should
become `UNCLASSIFIED` per step 5. If the print is instead *classified and marked LOW*, the
snapshot was not discarded.

An implementer will reasonably choose the second reading, because it loses less data. That
choice means **prints are signed against quotes up to arbitrarily old**, flagged LOW and then
included in delta and CVD at full weight — `LOW` is recorded but nothing consumes it.
`MAX_UNCLASSIFIED_PCT` does not catch these, because they were classified.

The window matters: quote-trade skew above 500 ms occurs in bursts during fast moves, so the
affected prints cluster exactly where CVD is load-bearing, and H4 then propagates the error
into both Flow and Book.

State one behaviour. Either route stale-quote prints to the tick rule and mark them MEDIUM,
or route them to `UNCLASSIFIED`. Then make `classification_quality` actually reduce their
weight in delta rather than only labelling them.

---

## H9 — MINOR. `delta_poc` throws away the sign it exists to report

Orderbook Desk §6.5.4:

```
delta_poc            = the bucket with the largest |ask_vol − bid_vol|
delta_poc_divergence = signed distance delta_poc − POC
```

The absolute value means a bucket with delta **−5,000** and a bucket with delta **+5,000**
are indistinguishable. The published fields give the consumer *where* the largest delta
concentration sits and how far it is from the volume POC, but not **which side did the
work** — which is the stated purpose: *"the delta POC says who was pushing."*

`delta_poc_divergence` is signed, but its sign is the geometric direction from POC, not the
direction of the delta. A consumer reading `delta_poc_divergence = +15` cannot tell whether
buyers pushed 15 points above the POC or sellers did.

Publish `delta_poc_value` (the signed delta at that bucket) alongside. One extra field.

---

## What was checked and found sound

- **ECS direction uniqueness** (§4.4). `ECS(+1)` and `ECS(−1)` cannot both clear: by AM–GM,
  `Π aᵢ^wᵢ ≤ ā` and `Π(1−aᵢ)^wᵢ ≤ 1−ā`, so both exceeding 0.70 would require `ā ≥ 0.7` and
  `ā ≤ 0.3`. The claim in the prompt is true and provable, not merely assumed.
- **Ladder bucket rules** (§3). The `floor` for bids / `ceil` for asks asymmetry genuinely
  prevents a row holding both sides, and the crossed-book detection follows correctly.
- **`DELTA_FLIP_RETEST`** (§6.5.3c). `sign(d_now) != sign(d_prior)` would fire spuriously at
  zero, but `min(|d_now|, |d_prior|) >= FLIP_MIN_DELTA` excludes it. Correctly guarded.
- **Footprint storage identity** (§6.5.1). The `FOOTPRINT_TICK = PROFILE_TICK` assertion is
  necessary and correctly justified; H6 must be fixed without touching it.
- **Per-family age limits exist at all** (§2), which is more than most of this class of
  system does. H5 is about what they are applied to, not their absence.
- **Three GEX sign conventions published in parallel**, with `c2 = 0` until validated. The
  one place where an unresolved question is correctly held at zero rather than guessed.
- **Options forward-space reasoning for monthlies.** Using `fp` rather than spot is the more
  rigorous choice and should be kept; H3 is only about expiry mismatch.

---

## Pattern across the nine

**Six of the nine are degenerate-input failures**, not arithmetic errors: H1 (frozen feed),
H2 (`sign()` at zero), H6 (bucket collapse), H7 (empty firing window), H8 (missing quote),
H9 (lost sign). Each formula is correct on well-behaved input and each produces a confident,
in-range, wrong answer on input the system will certainly encounter.

**That is the opposite of the G-series.** Those were interaction bugs between two correct
changes. These are single-formula bugs at the boundary of their own domain, and the common
remedy is the same one §6.9 already applies to nulls: **decide what each formula returns when
its input is degenerate, and make that answer `null` rather than a number.** A null fails
closed through the existing gates. A confident number does not.

---

## Fix status — all nine closed

| # | Defect | Fixed in | Approach |
|---|---|---|---|
| H1 | ER = 1.000 on a near-frozen feed | Indicators §6.7.1, §6.7.1a/b | ATR-derived `ER_MIN_PATH_PTS` and `ER_MIN_NET_PTS`; below either, `ER = null → UNDEFINED` |
| H2 | `F_trend` leaked into two families | Execution §3.4, §3.5, §4.2A | Shape and gamma regime moved out of the family scores into a direction-neutral `RM`; startup independence assertion |
| H3 | Weekly options priced off the monthly future | Options §2.3A | `underlying_ref(expiry)`; basis published every refresh; `FP_IDENTITY` established at runtime |
| H4 | Flow and Book share one computation | Execution §4.2B | `CQ_JOINT` shrinks both supports toward neutral by the same factor; `shared_input_fraction` published |
| H5 | Side-of-level fields consumed 30 s stale | Execution §2.1, publishers' schemas | Precomputed comparisons renamed `*_at_snapshot` and banned as decision inputs; consumers recompute on live price |
| H6 | Unfinished auction on a 100-tick bucket | Orderbook §6.5.3a | New `extreme_ticks` table at native granularity, two buckets per bar |
| H7 | Divergence unfireable on negative prior | Orderbook §6.5.3b | `BAR_DIV_MIN_PRIOR` guard; `null` rather than `false` when undefined |
| H8 | Stale-quote rule self-contradictory | Orderbook §5.1, §5.1.1 | One stated behaviour per case; `CQ_JOINT` makes the quality label change a number |
| H9 | `delta_poc` discarded its sign | Orderbook §6.5.4 | `delta_poc_value` published alongside |

### Behaviour held constant on purpose

The H2 multiplier is **fitted, not chosen.** Across all fifteen shape × gamma combinations it
reproduces the previous ECS to within **0.0009** (mean 0.0006), so `ECS_MIN = 0.70` keeps
exactly the meaning it had and nothing downstream needs recalibrating.

The fit also surfaced something the prose had hidden: **a `D`-shaped profile — "where
directional long-option trades go to die" — was costing 2.7% of ECS.** The `l1 + l2 + l3`
clamp was absorbing the rest. Whether it *should* cost more is now an owner decision behind
`REGIME_MULT_ACK`, because changing it alters trade selection and consumes an `N_TRIALS`
increment. **Making a hidden weakness visible is the fix; retuning it would have been a
different change smuggled in alongside.**

### Two bugs introduced while fixing, caught before they shipped

**1. A `d` term inside `RM` would have become a constant.** `sup_i(d)` already multiplies by
`d`, so a direction term in the multiplier squares to 1 — a `TREND` shape would then have
supported **both** directions equally with the same bonus. §4.2A now states that `RM` must
never depend on `d`.

**2. Damping would have disabled the family veto.** Shrinking a support toward 0.5 raises a
floor under how low it can go:

| `CQ_JOINT` | lowest reachable damped support | vs `VETO_SUP` 0.20 |
|---|---|---|
| 0.70 | 0.150 | reachable |
| **0.60** | **0.200** | **unreachable** |
| 0.35 | 0.325 | unreachable |

**At `CQ_JOINT <= 0.60` the Flow/Book veto could never have fired, however total the
opposition** — degraded classification would have silently switched off the safety rule meant
for exactly that case. The veto now reads the **raw** supports.

The principle, now written into §4.4B: **damping may reduce how much a doubtful input
contributes, never the system's ability to refuse on it.** Uncertainty makes the fund more
cautious, not less.

### §4.4B — the order is now stated once, because it is load-bearing

```
1. F_i(d)   2. sup_i(d)   3. damp flow+book   4. Π sup^w
5. × MISSING_PENALTY^k    6. × RM             -> ECS_final
```

Damping and the geometric mean **do not commute** — on a representative input, damping the
supports gives 0.6997 and damping the result gives 0.6723, a 0.0274 difference that straddles
`ECS_MIN`. `RM` comes last so that a missing family cannot change the regime penalty. Every
veto and gate reads the raw step-2 values.

### Verification run on every edit

No dangling references across 29 new parameters and fields, no duplicate headings in any of
the four files, chain sub-weights sum to 1.0000, `RM` best case exactly 1.0, and the ER guards
confirmed to pass genuine rotation (`ER 0.032`) and genuine trends (`ER 1.000`) while
rejecting every degenerate window.
