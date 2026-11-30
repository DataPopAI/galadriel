# Expectancy review — and why raising the win rate is the wrong goal

## 1. The premise needs challenging first

**Win rate and expectancy are different things, and on a long-option book they pull in
opposite directions.**

```
E = p_win × avg_win − p_loss × avg_loss
```

| System | `p_win` | avg win | avg loss | **Expectancy** |
|---|---|---|---|---|
| Right tail intact | 0.35 | 3.0R | 1.0R | **+0.400 R** |
| 45% win rate | 0.45 | 2.0R | 1.0R | +0.350 R |
| 60% via earlier profit-taking | 0.60 | 0.8R | 1.0R | +0.080 R |
| **70% via much earlier profit-taking** | **0.70** | **0.5R** | **1.0R** | **+0.015 R** |
| Fewer wins, bigger tail | 0.30 | 4.0R | 1.0R | **+0.500 R** |

**The 70%-win system is barely above zero. The 30%-win system is the best of the five.**

The only reliable way to raise a long-option win rate is to take profit earlier — and that
cuts the right tail that pays for every loser. **A system optimised for win rate would
feel much better and earn much less.**

So the target is **expectancy**, and the honest answer to "how do we raise the 30-45%" is:
**mostly, don't.** What follows raises expectancy instead, and some of it will lower the
win rate.

### 1.1 Where the leverage actually is

Sensitivity around `p=0.35, w=3.0, l=1.0` (E = +0.40R):

| Change | New E | Gain |
|---|---|---|
| +5pp win rate | +0.600R | **+50%** |
| +0.5R on winners | +0.575R | **+44%** |
| −0.2R on losers | +0.530R | **+33%** |
| +20% trade count | +0.400R | +20% (via frequency) |

Win rate *is* the strongest single lever **if it can be raised without shrinking the
winners** — which means raising it through **selectivity**, never through earlier exits.
That distinction is the whole of this document.

---

## 2. The most important missing test

### 2.1 Nobody checks whether the ECS predicts anything — **CONFIRMED MISSING**

The entire conviction apparatus — five families, geometric mean, `ECS_MIN`, the EV gate,
`p_win(ECS)` — rests on one unexamined assumption: **that a higher ECS actually means a
higher win rate.**

**This is never tested anywhere in the specification.** I grepped for it.

```
THE TEST — run it at 100 trades, then every 50:
    bucket every trade by ECS decile
    plot realised win rate and realised mean R per decile
    fit:  win_rate ~ a + b × ECS
    require b > 0 at significance, and MONOTONICITY across deciles
```

**If `b` is not significantly positive, the ECS is decoration.** Five families, nine
weights, a geometric mean and a veto rule, all producing a number uncorrelated with
outcomes — and the fund would have no way of knowing, because every component looks
individually sensible.

**This is the single highest-value test in the system** and it costs nothing but the log
that §8.4A.5 already requires. It should gate promotion to LIVE: no strategy goes live
until the ECS has demonstrated monotonicity on at least 100 trades.

**If it fails**, the response is not to abandon conviction scoring but to find which
*single family* predicts, and weight that one. A monotone single family beats a flat
composite.

### 2.2 The risk arithmetic assumes losses are independent — **CONFIRMED MISSING**

`base_risk_pct` of 1.84% was derived as `f = 1 − (1 − 0.20)^(1/12)` — surviving 12
consecutive losses within a 20% drawdown. **That formula assumes losses are
independent.**

They almost certainly are not. Every position is long Nifty optionality, so a day where
the auction never resolves produces a cluster of losses across every strategy at once.
**Positive autocorrelation in losses means true drawdown is worse than the formula says**,
and the fund would be sized too large while believing it was conservative.

```
THE TEST — at 100 trades:
    r_1 = lag-1 autocorrelation of the trade-outcome series (win=1, loss=0)
    also: observed max consecutive losses vs the binomial expectation
If r_1 > AUTOCORR_HALT (default 0.15):
    re-derive base_risk_pct using the EFFECTIVE streak length
    k_eff = k × (1 + r_1) / (1 − r_1)
    at r_1 = 0.20 that turns a 12-loss assumption into 18, and 1.84% into ~1.23%
```

**Measure it before trusting the 1.84%.** This is not a refinement — if losses cluster,
the fund's central risk constant is wrong in the dangerous direction.

---

## 3. Four changes that raise expectancy

### 3.1 Conviction-scaled sizing — the largest single gain, and capital-gated

Currently `lots = f(risk_budget)`. **A 0.85-ECS trade and a 0.62-ECS trade get identical
size.** Kelly says size should scale with edge; the system has `f_kelly` as a ceiling but
never scales *within* it.

```
size_mult = clamp( (ECS − ECS_MIN) / (ECS_SIZE_FULL − ECS_MIN) , SIZE_MULT_MIN, 1.0 )
            ECS_SIZE_FULL default 0.80, SIZE_MULT_MIN default 0.50
lots = floor( base_lots × size_mult )
```

**This raises expectancy without touching win rate at all** — it just puts more capital
behind the better trades.

**But it is unusable below roughly ₹20 lakh.** Per Risk Desk §4.3.2 the fund is pinned at
one lot across a wide capital range, and `floor(1 × 0.5) = 0`. **Gate it on
`base_lots >= 3`** and say so, rather than shipping a multiplier that silently does
nothing. It is also **strictly dependent on §2.1** — scaling size by a score that does not
predict would amplify noise.

### 3.2 Strike selection must include the spread — free improvement

The strike score has five weights, and delta banding plus cost gating. **What it appears
to miss is the spread as a fraction of premium**, which varies enormously across strikes.

A 0.45-delta strike at a 2% spread beats a 0.55-delta strike at a 6% spread, because the
spread is paid twice and comes straight off expectancy. On a ₹150 premium, 6% is ₹9 a
unit — **₹585 a lot, nine times the entire round-trip brokerage.**

```
Add to the strike score:  w6 × (1 − clamp(spread_pct / MAX_SPREAD_PCT, 0, 1))
MAX_SPREAD_PCT default 0.04
REJECT any strike whose spread_pct > HARD_SPREAD_REJECT (default 0.08)
```

**The hard reject matters more than the score term.** A strike with an 8% spread cannot
produce a 5× gain-to-cost multiple on any realistic target, so it fails
`MIN_GAIN_COST_MULT` anyway — but it fails it *after* the strike has been selected, which
wastes the setup. Reject it during selection.

### 3.3 Entry timing within a confirmed setup — real headroom, barely addressed

The system decides **whether** to trade with great care and says almost nothing about
**when** within the setup. Only `retest_entry` exists as a specific liquidity setup; there
is no general principle.

This matters arithmetically: on a 48-point noise-derived stop, **entering 10 points better
improves R by 20%** and improves expectancy by more, because R scales the winners too.

```
On a CONFIRMED setup, choose between:
    IMMEDIATE  — enter at mid now
    RETEST     — place a limit at the level and wait up to RETEST_WAIT_MIN (default 10)

Prefer RETEST when:
    the signal is absorption or level_defence (the level is expected to hold), AND
    the level is within RETEST_MAX_DIST_PTS of current price, AND
    TCS >= TCS_HOLD (the move is not running away)

Prefer IMMEDIATE when:
    the signal is a sweep or a confirmed break (the level is gone), OR
    EM_remaining is tight, OR
    the setup is a continuation in a strong trend
```

**Log the counterfactual on every trade**: what the fill would have been under the other
choice. That is the only way to learn which signals retest and which run, and it costs
nothing.

**Expect this to be strategy-specific.** Absorption setups should retest well; sweeps
should not.

### 3.4 Fill quality must feed back, not just be logged

`slippage measurement` is listed as owned by the Execution Desk, but I find no loop that
**uses** it. §7.1 is limit-at-mid, reprice once, then marketable.

```
Per strategy, track: fill_rate_at_mid, mean_slippage_vs_mid, and the
expectancy of trades that filled at mid versus those that chased.

If a strategy's chased fills have materially worse expectancy than its mid fills,
RAISE its ECS_MIN rather than chasing — the marginal setups are the ones that
do not fill at mid, and they are marginal for a reason.
```

**That last line is the useful part.** A setup that will not fill at the mid is usually one
where everyone else also wants the same side, and those are systematically worse than the
ones that fill patiently. The non-fill is information, not an obstacle.

---

## 4. One structural option, stated not recommended

**Sensex weeklies on BSE expire Thursday.** Nifty weeklies are Tuesday. Trading both would
roughly double the opportunity set and decorrelate the expiry-day effects that currently
land on one weekday.

Per §1.1, +20% trade count is +20% expectancy at constant edge, so the frequency gain is
real.

**But:** it is a new instrument with its own lot size, liquidity profile, IV surface,
freeze quantity and noise floor — **every percentile and every fitted parameter in this
system would need refitting for it, separately.** That is a second fund's worth of
calibration work, and the registry's trial count would grow, raising the
multiple-testing bar for everything.

**Not recommended now.** Worth revisiting once Nifty-only has 300+ live trades and a
validated ECS.

---

## 5. What I checked and found already handled

- **Selectivity** — Context Gate, ECS, regime gate, anti-scalping floors. Thoroughly
- **Exit quality** — 13 exit components, TCS, context-conditioned thresholds. Thoroughly
- **Stop placement** — the noise floor was the single biggest expectancy fix in the project
- **Cost control** — `MIN_GAIN_COST_MULT`, the derived-stop/room interaction
- **Overfitting** — single-use TEST, BH correction, deflated Sharpe, `N_TRIALS` monotonic
- **Regime-conditional selection** — Strategies Desk §8
- **Day-type avoidance** — profile shape, `no_trend_no_trade`, the volatility regime gate

---

## 6. Order of work

**Before LIVE, and both are tests rather than features:**

1. **§2.1 ECS calibration.** If the conviction score does not predict, nothing downstream
   of it means what it claims to. Gate LIVE promotion on it.
2. **§2.2 Loss autocorrelation.** If losses cluster, `base_risk_pct` is wrong in the
   dangerous direction.

**Then, in expected-value order:**

3. **§3.2 spread in strike selection** — free, immediate, no dependencies
4. **§3.4 fill-quality feedback** — free, and the non-fill insight is genuinely useful
5. **§3.3 entry timing** — real headroom, needs the counterfactual log first
6. **§3.1 conviction-scaled sizing** — largest gain, but **blocked on §2.1** and unusable
   below ~₹20 lakh

**The honest summary:** two of the top six are tests that might invalidate parts of the
system, and the largest improvement is gated behind one of them. **That ordering is not
conservatism — it is that scaling size by an unvalidated score is how a profitable system
becomes an unprofitable one quickly.**

---

## 7. Implementation status — all six done

| # | Item | Where | State |
|---|---|---|---|
| 1 | ECS calibration test | Strategies §7.A.3 | **Built.** `ECS_CALIBRATED` gates LIVE promotion and conviction sizing |
| 2 | Loss autocorrelation test | Risk §1.3A | **Built.** One-way; `AUTOCORR_PRIOR_HAIRCUT` 0.85 → 1.57% until 100 trades |
| 3 | Spread in strike selection | Options §7.A | **Built and active, scope corrected.** `w6` 0.15, `w1..w5` ×0.85, normalised by `SPREAD_HARD_MAX` 0.025 — see §7.3 |
| 4 | Fill-quality feedback | Execution §7.6A | **Built.** Raises `ECS_MIN`, never widens slippage caps |
| 5 | Entry timing | Execution §7.1E | **Built.** `WAITING_RETEST` holds no broker order; re-gates each cycle |
| 6 | Conviction-scaled sizing | Risk §4.2A | **Built inert.** Unlocks on `ECS_CALIBRATED` **and** `base_lots >= 3` |

Section 4 (Sensex weeklies) remains **stated, not recommended**, unchanged.

### 7.1 One bug these changes created, found and fixed before shipping

Item 4 introduced a **third** independent raiser of `ECS_MIN`, joining the early-session
context bump and the Risk Desk's `SELECTIVITY_BUMP`.

```
0.70 (base) + 0.05 (context) + 0.10 (selectivity) + 0.06 (fill quality) = 0.91
```

**Nothing clears an ECS of 0.91.** The fund would have stopped trading entirely while every
component reported itself healthy and no halt was ever declared — a gate drifting closed in
silence, which is worse than a halt because a halt is visible on the dashboard.

Fixed in Execution §4.4A: one composition point, `ECS_MIN_HARD_CEILING = 0.82`, every
contributing term published per decision, and `SELECTIVITY_SATURATED` raised as a visible
warning rather than a silent clamp.

That cap then exposed a second defect in item 6. `ECS_SIZE_FULL` is 0.80, so
`span = ECS_SIZE_FULL − ECS_MIN_eff` reaches **−0.02** at the ceiling, and a negative
denominator flips the ratio: **half size for the highest-conviction trades, full size for
the marginal ones**, every input in range, no error anywhere. Guarded by
`CONVICTION_MIN_SPAN = 0.05` in Risk §4.2A.3.

**Both were interaction bugs, not arithmetic bugs** — each change was correct alone. That is
the same pattern as the G-series, and the reason every edit here was followed by a reference
sweep and a parameter-declaration check rather than a read-through.

### 7.2 What is still unmeasured

Items 1, 2, 4 and 5 all need live trades before they do anything: 100 for the two tests, 40
mid fills and 40 chased fills for fill quality, 30 per signal family for entry timing.
**Until then the fund runs on the pessimistic priors**, which is the correct direction to be
wrong in. Item 3 is the only one active from the first trade, and it is also the only one
with no trade-off at all — it changes which strike expresses a thesis, never whether the
thesis is taken.


### 7.3 Correction — item 3 overstated the gap it closed

§3.2 of this review said strike selection "appears to miss" the spread and that a 6% spread
costing ₹585 a lot was going unchecked. **That was wrong.** The Options Desk's §3.2 Stage 2
filter already removed every strike above a 2.5% spread, so the 6% example could never have
been selected, and the 8% hard reject added in §7.A could never bind.

Worse, §7.A introduced `MAX_SPREAD_PCT = 0.04` as a fraction when §3.2 already used the same
name for `2.5` as a percentage. In code, one of the two comparisons would have been silently
wrong in every evaluation. It was caught while building the function catalog, which is the
argument for building one: **a single function per quantity cannot hold two definitions.**

What item 3 genuinely adds is narrower and still real: discrimination *among strikes that
pass Stage 2*. A 0.3% spread and a 2.4% spread both survived the filter and were previously
scored identically. Now there is one function, `spread_frac`, one limit, `SPREAD_HARD_MAX =
0.025`, and the score term spans its full range across exactly the strikes that reach it.
