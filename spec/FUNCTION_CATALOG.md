# Function catalog — every formula the agents trade on, as code

**Read this with `MASTER_PROMPT_NOTES.md` M26.** That section holds the rules. This file
holds the inventory.

**This catalog is an index, not a second specification.** Every formula is defined in exactly
one place — the desk prompt named in the *Spec* column — and this file points to it. If a
formula appears to differ between this catalog and a desk prompt, **the desk prompt wins** and
the catalog has a bug. Two definitions of one quantity is precisely the failure this catalog
exists to prevent: building it surfaced `MAX_SPREAD_PCT` defined twice with two values and two
units, `CALIB_SESSIONS` meaning two different windows, and spread counted twice inside one
score.

---

## 0. How to read the tables

**Tier** — who calls the function, and when:

| Tier | Meaning |
|---|---|
| `T0` | Shared maths. Pure, stateless, no I/O. Used by everything below |
| `T1` | Engine function. Called by the deterministic loop at the stated cadence. **Never waits on an LLM** |
| `T2` | Agent tool. Exposed to the LLM through tool use. Read-only, what-if, or a bounded action (§10) |
| `T3` | Offline job. Calibration, statistics, backfill, reports. Nightly, weekly or on demand |
| `AJ` | Agent judgment. Genuinely needs language or open-ended reasoning, and stays with the LLM (§11) |

**Cadence** — `TICK` every feed message · `1S` every `PUBLISH_MS` · `2S` every `ENTRY_EVAL_SEC`
· `MGMT` every `MANAGE_EVAL_SEC` while in position · `BAR` each completed 1-minute bar ·
`CHAIN` each option-chain refresh · `EVENT` on a named event · `PRE` pre-session · `POST`
post-session · `WEEK` · `MONTH` · `CAL` calibration runs.

**Null** — what a consumer does with `null` (SYSTEM_ARCHITECTURE §3.B.3): `VAL` returns value or
null and the consumer decides · `REFUSE` a gate that refuses on null · `BLOCK` a veto or limit
that blocks on null · `DISP` display only, never a decision input · `HALT` null is a hard halt.
**`PASS` does not appear anywhere in this file, and must not appear in the code.**

**Prov** — `P` marks a threshold that is **provisional**: written down so the code does not
invent one, but to be fitted before LIVE.

---

## 1. `core` — shared maths (T0)

Every desk calls these. **Each one is implemented once.** A desk that reimplements `percentile_rank`
inline has created a second definition, and the two will drift.

| Function | Computes | Null | Spec |
|---|---|---|---|
| `safe_div(a, b)` | `a/b`; null when `b == 0`. Never 0, never NaN | VAL | Orderbook §6.9 R1 |
| `clamp(x, lo, hi)` | Bounds | VAL | Execution §3 |
| `tanh_norm(x, scale)` | `tanh(x/scale)` for unbounded inputs; null if scale null | VAL | Execution §3 |
| `norm_by_max(x, xs)` | `x / max(xs)`; null when all zero | VAL | Orderbook §8.2, §6.9 |
| `percentile_rank(x, sample, min_n)` | Rank 0–100; null below `min_n` | VAL | Orderbook §6.10 |
| `robust_z(x, sample)` | `(x − median) / (1.4826 × MAD)`; null when MAD = 0 | VAL | Orderbook §9.2 |
| `ewma(prev, x, halflife, dt)` | Time-weighted EWMA | VAL | Options §3.4 |
| `ols_slope(ys, xs)` | Least-squares slope; null below 3 points | VAL | Orderbook §5.2, Indicators §4.7 |
| `weighted_geo_mean(sups, ws, eps)` | `exp Σ wᵢ ln max(supᵢ, ε)`; asserts `Σw = 1` | VAL | Execution §4.2 |
| `coef_variation(xs)` | `stdev / mean`; null when mean = 0 or n < 3 | VAL | Orderbook §9.3, §9.4 |
| `weighted_skewness(vals, ws)` | Volume-weighted third standardised moment | VAL | Indicators §5.5.1 |
| `norm_cdf`, `norm_ppf` | Φ and Φ⁻¹ | VAL | Execution §8.5B |
| `barrier_touch_prob(d, σ, t)` | `2Φ(−d / σ√t)` | VAL | Execution §8.5B |
| `z_noise(P)` | `−Φ⁻¹(P/2)` | VAL | Execution §8.5B |
| `log_returns`, `annualised_rv` | `stdev(ln rᵢ) × √bars_per_year` | VAL | Options §5.2 |
| `black76_price`, `black76_greeks` | Forward-based price, Δ, Γ, θ, ν | VAL | Options §6.6, §2.3A |
| `implied_vol(price, F, K, T, r)` | Brent root-find on Black-76; null if no root | VAL | Options §6.6 |
| `theta_per_min(F, K, T, σ)` | `BS(T) − BS(T − 1 min)`, evaluated directly | VAL | Execution §8.5 |
| `tick_align(p, tick, side)` | Round toward the protective side | VAL | Execution §8.5A |
| `spread_frac(bid, ask)` | `(ask − bid) / mid`. **The only spread function in the fund** | VAL | Options §3.2 |
| `median_over(series, sec, min_n)` | Windowed median; null below `min_n` | VAL | Options §7.A.2 |
| `spearman_rho(xs, ys)` | Rank correlation | VAL | Strategies §7.A.3 |
| `bootstrap_ci(xs, stat, B, seed)` | BCa interval. **Seeded** — same input, same interval | VAL | Strategies §7.3 |
| `benjamini_hochberg(ps, q)` | FDR-controlled rejection set | VAL | Strategies §1.3 |
| `expected_max_sharpe(N)` | Null-hypothesis maximum over N trials | VAL | Strategies §1.2 |
| `deflated_sharpe(sr, N, n, skew, kurt)` | DSR | VAL | Strategies §7.6 |
| `shrink(cell_mean, n, pooled, K)` | Empirical-Bayes shrinkage | VAL | Strategies §8.2 |
| `lower_conf_bound(xs, z)` | Mean − z × SE | VAL | Strategies §10.3 |
| `lag1_autocorr(xs)` | Lag-1 autocorrelation of an outcome series | VAL | Risk §1.3A |
| `assert_weights(ws, name)` | `|Σw − 1| < 1e-9` or startup failure | HALT | Indicators §11.A.1 |
| `kleene_and`, `kleene_or`, `kleene_not` | Three-valued logic over TRUE / FALSE / UNKNOWN. **Every compound gate uses these**, never the language's `and`/`or` | VAL | SYSTEM_ARCHITECTURE §3.B.3a |
| `at_least_k_of(xs, k)` | TRUE / FALSE only when the known values settle it; else UNKNOWN | VAL | SYSTEM_ARCHITECTURE §3.B.3a |

---

## 2. `ob` — Orderbook Desk (T1 unless marked)

| Function | Computes | Cadence | Null | Prov | Spec |
|---|---|---|---|---|---|
| `book_apply(msg)` | Native-tick 50-level book from depth updates | TICK | HALT on gap | | §3 |
| `bucket_bid(p, B)` / `bucket_ask(p, B)` | `floor` / `ceil` bucketing | TICK | VAL | | §3 |
| `detect_crossed_book()` | `BOOK_CROSSED` → `NO_TRADE` | TICK | BLOCK | | §3 |
| `row_aggregates(row)` | qty, orders, max level, VWAP-in-row | 1S | VAL | | §3 |
| `depth_coverage()` | `depth_low`, `depth_high`; hatched beyond | 1S | DISP | | §3 |
| `ladder_anchor()` | Static window, recentre at edge | EVENT | DISP | | §4 |
| `classify_aggressor(print, quote)` | BUY / SELL / UNCLASSIFIED + quality (HIGH/MED/LOW) | TICK | VAL | | §5.1 |
| `cq_joint(window)` | Volume-weighted classification quality | 1S | VAL | | §5.1.1 |
| `derive_trade_size(cumvol)` | `vᵢ − vᵢ₋₁` + `TRADE_SIZE_DERIVED` | TICK | VAL | | §5.3 |
| `bar_delta(bar)` | Σ signed size | BAR | VAL | | §5.2 |
| `session_cvd()`, `rolling_cvd(sec)` | Running and windowed CVD | TICK | VAL | | §5.2 |
| `cvd_slope(n | sec)` | OLS slope, signed and normalised | 1S | VAL | | §5.2 |
| `cvd_divergence(lookback)` | Price HH vs CVD LH, and mirror | BAR | VAL | | §5.2 |
| `cvd_quality(window)` | null when unclassified > `MAX_UNCLASSIFIED_PCT` | 1S | REFUSE | | §5.2 |
| `imbalance_top()` / `imbalance_depth(N)` | I1; I5/I10/I20/I50 | 1S | VAL | | §6.1 |
| `microprice()` | Size-weighted fair value | TICK | VAL | | §6.1 |
| `flow_imbalance(sec)` | FI; null below `FLOW_MIN_VOL` | 1S | VAL | | §6.2 |
| `diagonal_imbalance(bar)` | Per-row buy/sell imbalance | BAR | VAL | | §6.3 |
| `stacked_imbalance(bar)` | ≥ `STACK_MIN_ROWS` consecutive | BAR | VAL | | §6.3 |
| `ofi_event(n)`, `ofi_window(sec, depth)` | Cont–Kukanov–Stoikov OFI, multi-level | TICK | VAL | | §6.4 |
| `footprint_write(print)` | Append to `footprint` grid | TICK | — | | §6.5.1 |
| `extreme_ticks_write(print)` | Native-tick cells at bar high/low | TICK | — | | §6.5.3a |
| `footprint_rollup(tf)` | 5m/15m by summation — display only | BAR | DISP | | §6.5.2 |
| `assert_footprint_tick()` | `FOOTPRINT_TICK == PROFILE_TICK` | startup | HALT | | §6.5.1 |
| `detect_unfinished_auction(bar)` | On native extreme ticks, not 5-pt buckets | BAR | VAL | | §6.5.3a |
| `detect_bar_delta_divergence(bar)` | Signed-safe; null when prior ≤ `BAR_DIV_MIN_PRIOR` | BAR | VAL | | §6.5.3b |
| `detect_delta_flip_retest(P)` | Sign change with magnitude floor | BAR | VAL | | §6.5.3c |
| `detect_poc_migration(n)` | Bar-POC slope + monotonicity | BAR | VAL | | §6.5.3d |
| `delta_profile()` | `delta_poc`, **`delta_poc_value`**, divergence | BAR | VAL | | §6.5.4 |
| `footprint_quality()` | null all four detectors when unclassified too high | BAR | REFUSE | | §6.5.6 |
| `bubble_select(cell)` | ≥ `BUBBLE_MIN_PCTILE` of session cells | BAR | DISP | | §6.6.3 |
| `bubble_radius(v)` | `R_MIN + (R_MAX−R_MIN)·√((v−vmin)/(vmax−vmin))` | BAR | DISP | | §6.6.3 |
| `bubble_label(cell)` | `LARGE_PRINT` vs `VOLUME_BURST` | BAR | DISP | | §6.6.4 |
| `cluster_detect()` | ≥ `CLUSTER_MIN_BUBBLES` in band and window | BAR | VAL | | §6.6.5 |
| `cluster_alpha(strength)` | Opacity from percentile strength | BAR | DISP | | §6.6.5 |
| `cluster_lifecycle(zone)` | FORMING → ACTIVE → TESTED → BROKEN → EXPIRED | BAR | VAL | | §6.6.5 |
| `trap_zone_detect()` | From `trapped_trader`, `liquidity_sweep`, `failed_auction`; CONFIRMED when the next bar does not reclaim; ACTIVE → TESTED → RELEASED → EXPIRED. Display layer, not in the merged level set | BAR | VAL | P | §6.7.8 |
| `render_level_set()` | Draws the Options §4.10 merged set only | 1S | DISP | | §6.7 |
| `development_update(concept, band)` | FIRED / DEVELOPING / CONFIRMED / STALE, per-concept `min_bars_context` | BAR | VAL | | §6.8.1, §6.8.2 |
| `agent_digest()` | `confirmed[]` only, never `fired[]` | 1S | — | | §6.8.3 |
| `assert_no_nan(snapshot)` | NaN or ∞ anywhere is a halt | 1S | HALT | | §6.9 R4 |
| `pctile_source()` | TODAY / PRIOR_SESSION / NONE | 1S | REFUSE | | §6.10 |
| `magnet_score(L, side)` | Four-term weighted score | 1S | VAL | | §8.2 |
| `magnet_reweight_degraded()` | Profile terms out, survivors renormalised | 1S | VAL | | §8.2 |
| `magnet_select(side)` | Best ≥ floor, min distance, hysteresis + hold | 1S | VAL | | §8.3 |
| `row_metrics(row, W)` | added, executed, `cancelled_est`, `pulled_orders_est` | 1S | VAL | | §9.1 |
| `big_tag(row)` | Robust z, depth share, derived `BIG_MIN_LOTS`, hysteresis | 1S | VAL | P | §9.2 |
| `iceberg_track(L)`, `iceberg_score(L)` | Refills, executed-through, regularity via CV | TICK | VAL | P | §9.3 |
| `slice_detect(price)` | CV of sizes and inter-arrival ≤ `SLICE_CV_MAX` | 1S | VAL | P | §9.4 |
| `sweep_detect()` | ≥ `SWEEP_LEVELS` within `SWEEP_WINDOW_MS` | TICK | VAL | | §9.4 |
| `absorption_detect(row)` | Volume multiple, hold, replenishment | 1S | VAL | | §9.4 |
| `vpin()` | Volume-clock bucketed imbalance from the footprint grid — IDEA-tier diagnostic | BAR | DISP | P | Registry `must_be_built`, `flow_vpin_expansion` |
| `tick_regime_diag()` | `spread_one_tick_pct`, `median_best_queue` — decides whether queue imbalance is worth building | 1S | DISP | | Registry `open_questions.tick_regime` |
| `health_aggregate()` | Renders every desk's own health — full panel on the IT Desk page | 1S | DISP | | §10.A |
| `terminal_emit(event)` | Templated terminal line from the UI_SPEC §1.4 catalogue only; dedupe, rate cap, location filter; TRADE/ORDER/ERROR never suppressed; writes `terminal_log` | EVENT | DISP | | UI_SPEC §1.4 |
| `hard_dq_flags()` | Any one forces `NO_TRADE` | 1S | BLOCK | | §12.2 |
| `publish_snapshot()` | The §12.1 schema, levels as prices only | 1S | — | | §12.1 |

**This desk has no order function of any kind.** Its former `OrderIntent` path on Nifty futures
was retired (Orderbook §12.3) — it was a second entry path that bypassed every gate and could
short futures. A test drives every detector to fire at once and asserts that only features and
flags come out (Orderbook §16, test 12).

---

## 3. `ind` — Indicators Desk (T1 unless marked)

| Function | Computes | Cadence | Null | Prov | Spec |
|---|---|---|---|---|---|
| `vwap_accumulate(print)` | **Centred** sums or weighted Welford — never naive `S2/S0 − VWAP²` | TICK | — | | §4.2 |
| `vwap_value(anchor)`, `vwap_std(anchor)` | null while `S0 = 0` | 1S | VAL | | §4.1, §4.2 |
| `vwap_bands(k)` | `VWAP ± k·σ`, absolute prices | 1S | VAL | | §4.3 |
| `vwap_tier()` | TICK / CANDLE / MIXED with volume fractions | 1S | VAL | | §4.4 |
| `vwap_anchors()` | Session, prev, rolling, weekly, anchored (≤ `MAX_ANCHORS`) | 1S | VAL | | §4.5 |
| `anchored_events()` | Swing ≥ `SWING_PTS`, gap ≥ `GAP_PTS` | BAR | VAL | | §4.5 |
| `vwap_reconcile_atp()` | Drift vs `atp`; WARN and FAIL flags | 60 s | VAL | | §4.6 |
| `vwap_slope(min)` | Regression slope | 1S | VAL | | §4.7 |
| `vwap_crosses_today()` | Chop count | BAR | VAL | | §4.7 |
| `vwap_band_state()` | Band occupancy and stretch touches | 1S | VAL | | §4.7 |
| `profile_accumulate(print)` | Session + rolling, buy/sell per bucket | TICK | — | | §5.1 |
| `profile_poc()` | Max bucket; tie → closest to price + `POC_TIE` | 1S | VAL | | §5.2 |
| `poc_strength()` | POC vol / mean bucket vol; `POC_WEAK` | 1S | VAL | | §5.2 |
| `value_area()` | 70% stepping, edges not centres, tie-prefer ABOVE | 1S | VAL | | §5.3 |
| `hvn_lvn_zones()` | Multiples of mean, merged into zones | 1S | VAL | | §5.4 |
| `profile_shape()` | **B → TREND → P → b → D**, first match | BAR | VAL | **P** | §5.5.1 |
| `profile_maturity()` | Session vol / trailing median full-session vol | 1S | VAL | | §5.6 |
| `naked_pocs_update()` | Maintain, consume on trade-through, cap | BAR | VAL | | §5.7 |
| `profile_quality()` | null POC/VAH/VAL above unclassified limit | 1S | REFUSE | | §5.8 |
| `efficiency_ratio(n)` | **Path and net guards first**; null → UNDEFINED | BAR | REFUSE | | §6.7.1 |
| `er_percentile()` | Same time of day, trailing 60 sessions | BAR | REFUSE | | §6.7.1 |
| `auction_state()` | IMBALANCE_UP/DOWN · BALANCE · TRANSITION · UNDEFINED | BAR | REFUSE | | §6.7.2 |
| `ib_range()` | `ib_high`, `ib_low` — 09:15–10:15 high and low; null before 10:15 | BAR | VAL | | Registry `must_be_built`, `vp_ib_extension` |
| `r1_return()` | Previous close → 09:45 return, and `r1_sigma` over trailing 60 sessions | BAR | VAL | | Registry `must_be_built`, `seas_intraday_momentum` |
| `jump_stat()` | Lee–Mykland statistic on 1-min returns → `jump_flag` at `JUMP_ALPHA` | BAR | VAL | | Registry `must_be_built`, `flow_jump_followthrough` |
| `opening_type()` | DRIVE · TEST_DRIVE · REJECTION_REVERSE · AUCTION · INDETERMINATE | BAR | REFUSE | **P** | §6.7.4 |
| `early_auction_state()` | Prior-profile path, **with `IMBALANCE_DOWN`** | BAR | REFUSE | | §6.7.4 |
| `maturity_register()` | Per-variable readiness for the panel | 1S | DISP | | §7.0.2 |
| `history_backfill()` | One-time, watermark-driven | T3 once | — | | §8.4 |
| `daily_write()` | Write, not recompute | T3 POST | — | | §8.5 |
| `gap_repair()` | The only path that fetches history after backfill | T3 | — | | §8.6 |
| `calc_version_stamp()` | Never mix versions in one series | every write | HALT | | §8.10 |
| `closing_hour_table()` | Prior session's last hour, the §11.4 table | T3 PRE | VAL | | §11.4 |
| `morning_digest_inputs()` | Deterministic inputs to the AJ narrative | T3 PRE | VAL | | §11.5 |
| `lot_size_for(session)` | Versioned lot size per archived session | T3 | HALT | | §11.A.2 |

---

## 4. `opt` — Options Desk (T1 unless marked)

| Function | Computes | Cadence | Null | Prov | Spec |
|---|---|---|---|---|---|
| `fp_identity()` | Near-month future · spot-like · forward · UNKNOWN; **PENDING before the first live refresh** | first chain refresh ≥ 09:15 + expiry change | VAL | | §2.3A.3 |
| `underlying_ref(expiry)` | `fp`, spot, or interpolated forward **per expiry** | TICK | REFUSE | | §2.3A |
| `basis()`, `basis_flags()` | `fp − spot`; ANOMALY / STALE, calendar-aware | TICK | VAL | | §2.3A.2 |
| `iv_snapshot()` | Write ATM ± 5 to history | CHAIN | — | | §2.6 |
| `iv_backfill()` | Expired-contract reconstruction | T3 once | — | | §2.6 |
| `chain_truncate()` | `STRIKE_COUNT` window; aggregates on full chain first | CHAIN | — | | §3.1 |
| `nearest_liquid_expiry()` | Reuses Stage 2 volume and OI thresholds | CHAIN | REFUSE | | §3.1 |
| `liquidity_filter(strike)` | bid/ask > 0, `spread_frac ≤ SPREAD_HARD_MAX`, vol, OI, min premium | CHAIN | REFUSE | | §3.2 |
| `sanity_filter(strike)` | Stale quote, IV outlier vs smile, greek sanity, arbitrage on `underlying_ref` | CHAIN | REFUSE | | §3.3 |
| `smile_fit()` | Robust smile for the IV-outlier test | CHAIN | VAL | | §3.3 |
| `iv_ewma(strike)` | Half-life `IV_EWMA_SEC` | CHAIN | VAL | | §3.4 |
| `oi_change_window(strike, min)` | Windowed, not day `oich` | CHAIN | VAL | | §3.4 |
| `atm_strike(expiry)` | Nearest to `underlying_ref(expiry)` + `atm_offset` | CHAIN | REFUSE | | §4.1 |
| `oi_walls(side)` | Top `LEVEL_TOP_N` each side | CHAIN | VAL | | §4.2.1 |
| `oi_concentration(K)` | Share of side OI; dominant / background | CHAIN | VAL | | §4.2.2 |
| `oi_rank_score(K)` | 0.45 / 0.40 / 0.15 blend; `WEAKENING` | CHAIN | VAL | | §4.2.3 |
| `level_credibility(K)` | Role vs writing direction — resistance needs call **writing** | CHAIN | VAL | | §4.2.4 |
| `volume_oi_quality(K)` | `CHURN`, `STALE_OI` (relative percentiles), turnover | CHAIN | VAL | **P** | §4.2.5 |
| `oi_buildup(K)` | 8-way table, **with OI and price significance**; price arrow = `iv_rel_change` × vega, raw Δmid only as LOW-confidence fallback | CHAIN | VAL | **P** | §4.3, §4.11.1 |
| `iv_rel_change(K, W)` | `ΔIV(K) − ΔIV_ATM` over `OI_WINDOW_MIN`; `IV_SIG` from chain MAD | CHAIN | VAL | **P** | §4.11.1 |
| `writer_flow(K)` | WRITING · BUYING_OPEN · COVERING · LONG_UNWINDING · fallback | CHAIN (on OI change) | VAL | **P** | §4.11.1 |
| `writer_book(K)` | Inventory `Q_w`, average-cost `C_w`, seeded at first live refresh | CHAIN | VAL | **P** | §4.11.2 |
| `writer_stress(K)` | `(mid − C_w)/C_w`, `writer_mtm`, `cover_rate`; SQUEEZED / COMFORTABLE | CHAIN | VAL | **P** | §4.11.3 |
| `writer_walls()`, `writer_migration()` | Call/put writer walls, writer range, inventory centroids and their slopes | CHAIN | VAL | | §4.11.4 |
| `net_writer_bias()` | **`NWB` — the formula for Execution `c1`** | CHAIN | VAL | | §4.11.5 |
| `writer_straddle_flag()` | ATM straddle writing; advisory until validated | CHAIN | DISP | **P** | §4.11.6 |
| `smile_residuals(expiry)` | Vega-weighted robust quadratic smile in log-moneyness; `ε`, `z_ε`, EWMA `z̄_ε`; `SMILE_UNFIT` guard; put-call parity check | CHAIN | VAL | **P** | §4.12.1 |
| `iv_walls()` | Static IV_SUPPLY / IV_DEMAND walls with persistence and strength; dynamic DEMAND / COVER surges | CHAIN | VAL | **P** | §4.12.2–4.12.3 |
| `skew_vex()` | `RR25`, `BF25`, `VEX(K)` and totals — context only | CHAIN | DISP | | §4.12.4 |
| `gex_strike(K, conv)` | `γ × OI × LOT × ref² × 0.01 × sign` | CHAIN | VAL | | §4.4.1 |
| `net_gex(conv)` | Under all three conventions, in parallel | CHAIN | VAL | | §4.4 |
| `gamma_recompute_at_spot()` | Two-clock: OI per chain, γ per tick at fixed IV | TICK | VAL | | §4.4.10 |
| `gamma_flip_scan()` | Recompute γ at each candidate price | CHAIN | VAL | | §4.4.3 |
| `gamma_walls()` | Call wall above, put wall below | CHAIN | VAL | | §4.4 |
| `gamma_regime()` | NEGATIVE · POSITIVE · UNVALIDATED | TICK | VAL | | §4.4 |
| `gamma_convention_test()` | The empirical sign test | T3 CAL | — | | §4.4.8 |
| `em_bands()` | `ref ± EM`, labelled SOFT | CHAIN | VAL | | §4.5 |
| `pcr()` | OI and volume PCR + session change | CHAIN | DISP | | §4.6 |
| `max_pain()` | `argmin` writer loss + curve shape | CHAIN | DISP | | §4.7 |
| `level_strength(K)` | v1–v5; `v3 = 0` while gamma unvalidated | CHAIN | VAL | | §4.8 |
| `confluence(K)` | `min(n−1, CAP)/CAP` over five families: OI_WALL, GEX_WALL (once validated), PROFILE, MAGNET, FOOTPRINT | CHAIN | VAL | **P** | §4.8 |
| `level_lifecycle(level)` | FORMING · TESTED · HOLDING · WEAKENING · BROKEN | TICK | VAL | | §4.9 |
| `break_confirm(level)` | Distance + hold + OI unwind; `PIERCED_NOT_BROKEN` | TICK | VAL | | §4.9 |
| `level_consolidate()` | Merge within `LEVEL_MERGE_PTS`; ≤ 6 published; **prices only** | CHAIN | VAL | | §4.10 |
| `iv_atm()` | EWMA ATM IV, CE/PE averaged | CHAIN | REFUSE | | §5.1 |
| `realized_vol(window)` | Short (30 min) and long (10 day) | BAR | VAL | | §5.2 |
| `rv_intraday()` | **Range-based** (Yang–Zhang or Garman–Klass) annualised RV from 1-min bars — never close-to-close | BAR | VAL | | Registry `must_be_built`, `opt_vrp_timing` |
| `vrp()` | `IV_atm − RV_recent` | CHAIN | REFUSE | | §5.3 |
| `ivp()`, `ivr()` | Fund 756-day **and** VIX 252-day; disagreement flag | CHAIN | REFUSE | | §5.4 |
| `expected_move()` | Formula vs straddle proxy; agreement test | CHAIN | REFUSE | | §5.5 |
| `iv_crush_risk()` | Event calendar, spike, expiry-afternoon | CHAIN | BLOCK | | §5.6 |
| `adx_wilder(14, 1m)` | **Wilder ADX — the only trend-strength measure.** 1-minute bars, defined ~09:43 | BAR | VAL | **P** | §5.7 |
| `atr(period, tf)` | Wilder ATR | BAR | VAL | | §5.7 |
| `trend_momentum_qualify()` | Two of three | 2S | REFUSE | | §5.7 |
| `sideways_detector()` | All four conditions → hard block | 2S | BLOCK | | §5.8 |
| `gamma_pinned()` | Between walls, positive GEX, inside `PIN_ROOM_PTS` | 2S | BLOCK | | §5.8 |
| `delta_band(strike)` | Core / acceptable / excluded | CHAIN | REFUSE | | §6.2 |
| `theta_burden(strike)` | `theta_frac` vs 0.25 same-day cap | CHAIN | REFUSE | | §6.3 |
| `breakeven_test(strike)` | `required_move_ratio` vs cap | CHAIN | REFUSE | | §6.4 |
| `strike_score(strike)` | **Six terms**, spread only in `w6`; IV-rich strikes (`z̄_ε ≥ 2`) rejected when an alternative passes | CHAIN | REFUSE | | §6.5, §4.12.5 |
| `strike_pick()` | Max score ≥ floor, tie-break toward intrinsic | 2S | REFUSE | | §6.5 |
| `greeks_verify(strike)` | Recompute vs feed; record reference used | CHAIN | VAL | | §6.6 |
| `expiry_select()` | Nearest with `DTE ≥ MIN_DTE`; cutoff rules | CHAIN | REFUSE | | §6.7 |
| `trade_gate()` | **Ten gates in order, stop at first failure**, report which | 2S | REFUSE | | §7 |
| `modeled_premium_change()` | `δΔS + ½γΔS² − |θ|Δt` vs 3× costs | 2S | REFUSE | | §7.5 |
| `adverse_case_decay()` | ΔS = 0 for the hold — the cost of nothing | 2S | VAL | | §7.5 |
| `affordability_search()` | Descending delta within band, capital-feasible | 2S | REFUSE | | §8.A.2 |
| `per_lot_economics()` | Premium, costs, max loss per lot | 2S | REFUSE | | §9.2 |
| `cost_model(lots, premium)` | Brokerage, STT, exchange, GST, stamp — netted | 2S | REFUSE | | §9.5 |
| `exit_plan()` | Stops, targets, time stop, carried in proposal | 2S | REFUSE | | §9.3 |
| `clearance_request()` | Risk Desk request object | EVENT | — | | §9.4 |
| `why_block()`, `risks_block()` | **Templated** from the numbers; AJ may enrich for display only | EVENT | DISP | | §10.3–10.4 |

---

## 5. `exe` — Execution Desk (T1 unless marked)

The largest desk and the one where speed matters most. **Everything in this table runs without
an LLM.** The agent's only route into this path is the entry veto (§10.3).

### 5.1 State, freshness and inputs

| Function | Computes | Cadence | Null | Spec |
|---|---|---|---|---|
| `state_machine()` | FLAT → … → CLEARANCE_PENDING → WAITING_RETEST → ORDER_WORKING → IN_POSITION → EXITING | EVENT | — | §1.1 |
| `freshness_factor()` | `F = Π exp(−ageᵢ/τᵢ)`, vs `F_MIN` | 2S | REFUSE | §2 |
| `price_relative_recompute()` | l1, l3, t1, c3, b5 against **live** price | 2S | VAL | §2.1 |

### 5.2 Context Gate and arming

| Function | Computes | Cadence | Null | Spec |
|---|---|---|---|---|
| `arming_state()` | Seven conditions incl. 30 ER bars and `dashboard_present` | 2S | REFUSE | §3.A.1a |
| `context_auction_test(d, relation)` | Auction state permits the direction given the strategy's declared `WITH`/`AGAINST` relation; `AGAINST` also needs confirmed exhaustion-type evidence at a level and `|vwap_z| >= RESPONSIVE_MIN_Z` | 2S | REFUSE | §3.A.1, §3.A.1b |
| `assert_auction_relation_declared()` | Every registry entry and book setup declares `WITH` · `AGAINST` · `PER_TRADE` · `NOT_AN_ENTRY` | startup | HALT | §3.A.1b |
| `context_level_test(d)` | At a matching level within `CONTEXT_LEVEL_TOL_PTS` | 2S | REFUSE | §3.A.2 |
| `context_development_test()` | Concept `CONFIRMED`, not merely `FIRED` | 2S | REFUSE | §3.A.3 |
| `context_gate(d)` | All three, before the ECS is computed at all | 2S | REFUSE | §3.A.4 |
| `context_gate_shadow_log()` | Measures what the gate refused | 2S | — | §3.A.5 |

### 5.3 The five families and the ECS

| Function | Computes | Cadence | Null | Spec |
|---|---|---|---|---|
| `f_flow()` | f1 CVD slope, f2 FI, f3 OFI, f4 divergence | 2S | VAL | §3.1 |
| `f_book()` | b1 I5, b2 I10, b3 stacked, b4 absorption, b5 magnets | 2S | VAL | §3.2 |
| `f_trend()` | t1 VWAP z (live), t2 slope, t3 chop | 2S | VAL | §3.3 |
| `f_location()` | l1 + l3 — **no shape term** | 2S | VAL | §3.4 |
| `f_chain()` | 0.5714·c1 + 0.4286·c3 — **no gamma term**; `c1 = NWB` (Options §4.11.5) | 2S | VAL | §3.5 |
| `assert_family_independence()` | No family references another | startup | HALT | §4.2A.3 |
| `support(F, d)` | `clamp(0.5 + 0.5·d·F, 0, 1)` | 2S | VAL | §4.2 |
| `cq_damp(sup)` | Flow and Book toward 0.5 by `CQ_JOINT` | 2S | VAL | §4.2B.1 |
| `shared_input_fraction()` | ≈ 0.34, published | 2S | DISP | §4.2B.3 |
| `ecs(d)` | Weighted geometric mean, renormalised over survivors | 2S | VAL | §4.2, §4.5 |
| `missing_penalty(k)` | `0.92^k`; refuse at `k ≥ 2` or Flow/Book missing | 2S | REFUSE | §4.5 |
| `regime_multiplier()` | `rm_shape × rm_gamma` — **never depends on d** | 2S | VAL | §4.2A |
| `ecs_final(d)` | The §4.4B six-step order, exactly | 2S | REFUSE | §4.4B |
| `family_veto(d)` | **Raw** supports vs `VETO_SUP` | 2S | BLOCK | §4.4 |
| `direction_select()` | `argmax_d`, then assert uniqueness | 2S | REFUSE | §4.4 |
| `ecs_min_eff(strategy)` | Three raisers, additive, capped at 0.82 | 2S | REFUSE | §4.4A |
| `selectivity_saturated()` | Dashboard warning when the cap binds | 2S | DISP | §4.4A |
| `agreement()` | Count of agreeing families — reported, not scored | 2S | DISP | §4.6 |
| `regime_gate()` | Hard vetoes before ECS | 2S | BLOCK | §5.1 |
| `conflict_arbitration()` | Disagreement `D = 1 − A` vs `D_MAX`, polarisation `P` vs `P_MAX` | 2S | BLOCK | §5.2 |
| `gate_precedence()` | Gates beat scores; counts `GATE_OVERRODE_SCORE` | 2S | — | §5.3 |

### 5.4 Economic gate and session control

| Function | Computes | Cadence | Null | Spec |
|---|---|---|---|---|
| `p_win(ecs)` | Pessimistic prior until `ECS_CALIBRATED` | 2S | REFUSE | §6.1, Strategies §7.A.1 |
| `ev_r()` | Expected value in R | 2S | REFUSE | §6.2 |
| `hard_flat_sequence()` | 15:23 orderly · 15:27 market · 15:29 flat | 1S | HALT | §6.2A |
| `session_control()` | START / STOP, `STOP_REASON`, `AUTO_STOP_TIME`; START refusals and `INGEST_ONLY` | EVENT | — | §6.2B.1–6.2B.2 |
| **`prepare_session()`** | **START.** The sixteen §6.2B.1.1 steps via each desk's `prepare()`; blocking vs non-blocking; sets `TRADING_ARMED` only on success | EVENT | REFUSE | §6.2B.1.1 |
| `readiness_rung()` | BOOT · PREPARING · READY · ACCUMULATING · ARMED · TRADING | 1S | DISP | SYSTEM_ARCHITECTURE §3.B.5 |
| `late_start_backfill()` | Feeds first, then today's candles via the Historical Desk; live-only state null; `LATE_START` | EVENT | — | §6.2B.1.3 |
| `effective_mode(order)` | For a **new** group: LIVE only if all five §6.2B.7 conditions hold (strategy in LIVE_PROBATION or LIVE), else PAPER | EVENT | — | §6.2B.7 |
| **`send_order(order)`** | **The only function that reaches the broker** — and in PAPER it never does: it returns before any Fyers order, smart-order or GTT call (§6.2B.7.4). New group → `effective_mode`; existing group → its immutable `group.mode`. In PAPER records against the live book and never sends | EVENT | HALT | §6.2B.7 |
| `mode_switch(target, confirmed)` | Owner-only. → PAPER immediate; → LIVE needs confirmation, then checks every §6.2B.7 condition and reports effective mode per strategy. Writes `mode_switch_log`. New groups only | EVENT | REFUSE | §6.2B.7.3 |
| `journal_event(group, kind)` | Writes `trade_events`: ENTRY / STOP_SET / STOP_MOVE / SCALE_OUT / EXIT with numbers and the templated short description. Same in both modes | EVENT | — | Memory §4.5B |
| `paper_fill(order, quote)` | `PAPER_V1`: far-touch fills, touch + tick for marketable, SL-L can miss, full costs; stale quote → no fill | TICK | VAL | §6.2B.7.2 |
| `special_session_check()` | From the calendar flag, never the weekday | PRE | BLOCK | §6.2B.4 |
| `integrity_invariants()` | Σ protective qty = position qty; net delta cap; opposite side BLOCK | 1S | HALT | §6.2C |
| `anti_scalping_gate()` | Gain-to-cost, min target, min time stop | 2S | REFUSE | §6.3 |
| `entry_condition()` | §6.4 full conjunction | 2S | REFUSE | §6.4 |

### 5.5 Order mechanics

| Function | Computes | Cadence | Null | Spec |
|---|---|---|---|---|
| `entry_order_plan()` | Mid → reprice once → capped marketable → abort | EVENT | — | §7.1 |
| `smart_limit_end_time()` | `HARD_FLAT − FLAT_START_MIN` | EVENT | — | §7.1A |
| `backstop_trail()` | Disaster backstop at `BACKSTOP_MULT × stop distance`; a fill is a process failure | EVENT | — | §7.1B.3 |
| `entry_timing_choice()` | IMMEDIATE vs RETEST, default IMMEDIATE | EVENT | VAL | §7.1E.1 |
| `retest_monitor()` | No broker order; re-gate every cycle | 2S | REFUSE | §7.1E.2 |
| `entry_counterfactual_log()` | `retest_touched` and both prices | EVENT | — | §7.1E.4 |
| `chase_abort()` | `CHASE_ABORT_PTS` against reference | TICK | BLOCK | §7.2 |
| `client_order_id()` | `hash(proposal_id, attempt)`; **unique in Postgres** | EVENT | HALT | §7.3 |
| `partial_fill_policy()` | `MIN_FILL_PCT` as a **fraction** | EVENT | — | §7.4 |
| `trade_group_id()` | Thesis-level identity | EVENT | — | §7.4A |
| `classify_reject(code)` | Margin / band / session / unknown → action | EVENT | — | §7.5 |
| `slippage()` | Rupees and R, per fill | EVENT | — | §7.6 |
| `fill_quality_feedback()` | `E_mid` vs `E_chased`; raise-only | T3 WEEK | — | §7.6A |

### 5.6 Position management and exits

| Function | Computes | Cadence | Null | Spec |
|---|---|---|---|---|
| `phs()` | Position Health Score | MGMT | VAL | §8.1 |
| `momentum_m()` | Is the move still fed | MGMT | VAL | §8.2 |
| `reversal_r()` | r1–r9, total 2.15, `R_EXIT` 0.60 by signal count | MGMT | VAL | §8.3, §8.4A.2 |
| `dryup()` | u1–u10, sums to 1.00, persistence | MGMT | VAL | §8.4, §8.4A.1 |
| `acceptance()` | a1–a4 | MGMT | VAL | §8.4A.3 |
| `exit_arming(tier)` | Tier 1 live; Tier 2 after `EXIT_ARM_BARS` | MGMT | — | §8.4B |
| `theta_vs_delta()` | `δv + ½γv² − θ/min`, `v` capped at 2×ATR/min | MGMT | VAL | §8.5 |
| `d_noise()` | `Z_NOISE × S × iv/√252 × √(mins/SESSION)` | MGMT | VAL | §8.5B |
| `stop_distance()` | `max(structural, noise, liquidity, atr)`, capped by risk | EVENT | REFUSE | §8.5B.2 |
| `stop_halving()` | 50% step, never below `d_noise`, never crosses entry | MGMT | VAL | §8.5A |
| `premium_stop_translate()` | Underlying → premium each cycle (**translation budget**, uncapped) | MGMT | — | §8.5B.4 |
| `stop_modify_decision()` | Decision budget, capped by `MAX_MODS_PER_POSITION` | EVENT | — | §8.5B |
| `scale_out()` | At `SCALE_OUT_R` **2.0R**: close half the lots **and** reduce protection by the same lots; single lot exits only if `M < M_SCALE` | EVENT | HALT | §8.6, §6.2C |
| `runner_trail()` | From 2R: best 1-min close − k(g)×ATR_5m, k 3.0/2.5/2.0 by open R; ratchet only, never inside `d_noise`, one move per 5-min bar, exit on a 1-min close beyond it | BAR | VAL | §8.6A |
| `scalping_drift()` | Median hold vs floor | T3 POST | — | §8.7 |
| `structural_trail()` | On confirmed swings only | BAR | VAL | §8.8 |
| `exit_priority()` | Top-down, act on first; urgent vs patient | MGMT | — | §9.2 |
| `live_rr()` | Re-validated as delta drifts | MGMT | VAL | §9.2F |
| `exit_context_threshold()` | The 2×2 table → 0.51 / 0.60 / 0.60 / 0.86 | MGMT | VAL | §9.2G |
| `iv_collapse_exit()` | `IV_COLLAPSE_PCT` | MGMT | VAL | §9.2C |
| `pathological_spread()` | `spread_frac > MAX_EXIT_SPREAD_FRAC` → bounded patience | MGMT | — | §9.2D |
| `favourability()` | g1–g5 for the Risk resume protocol | 1S | VAL | §11.2 |
| `degraded_mode()` | Per-failure behaviour table | EVENT | — | §13 |

### 5.7 Trend continuation

| Function | Computes | Cadence | Null | Spec |
|---|---|---|---|---|
| `swing_detect()` | ATR-scaled ZigZag, provisional → confirmed | BAR | VAL | §15.2 |
| `trend_state()` | UP / DOWN / UNDEFINED | BAR | VAL | §15.2 |
| `structure_break()` | 1-minute **close**, not wick | BAR | VAL | §15.2 |
| `pullback_timescale()` | Layer 2 | BAR | VAL | §15.3 |
| `effort_asymmetry()` | Layer 3, with the trivially-true guard | BAR | VAL | §15.4 |
| `pullback_depth_lr()` | Layer 4 likelihood ratio | BAR | VAL | §15.5 |
| `theta_vs_wait()` | Layer 5 | MGMT | VAL | §15.6 |
| `trend_maturity_hazard()` | Layer 6 | BAR | VAL | §15.7 |
| `tcs()` | Weighted geometric, weights 0.35/0.25/0.20/0.10/0.10 | MGMT | VAL | §15.8 |
| `continuation_precedence()` | Halt > structure > theta > TCS | MGMT | — | §15.9 |

### 5.8 Strategy trigger layer — one evaluator per strategy (Execution §3.A.1c)

The catalog had every gate and score the candidate passes through, but **nothing that produced
the candidate**. Each row below is a deterministic function; none calls an LLM.

| Function | Computes | Cadence | Null | Spec |
|---|---|---|---|---|
| `candidates()` | For each `ready_list` strategy, run its trigger; attach `auction_relation`; hand to `conflicting_triggers()` | 2S + BAR | VAL | Execution §3.A.1c |
| `trigger_flow_ofi_thin_book()` | Registry `entry_rule` | 1S | VAL | Registry |
| `trigger_flow_jump_followthrough()` | Registry `entry_rule`; needs `jump_stat()` | BAR | VAL | Registry |
| `trigger_flow_queue_imbalance()` | IDEA tier — built only if `tick_regime_diag()` says the tick regime allows it | 1S | VAL | Registry |
| `trigger_vp_value_area_acceptance()` | Registry `entry_rule` (also the acceptance test `exclusion_guard` uses) | BAR | VAL | Registry |
| `trigger_vp_lvn_traversal()` | Registry `entry_rule` | 2S | VAL | Registry |
| `trigger_vp_ib_extension()` | Registry `entry_rule`; needs `ib_range()` | BAR | VAL | Registry |
| `trigger_fp_unfinished_auction_return()` | Registry `entry_rule`; `PER_TRADE` relation | BAR | VAL | Registry |
| `trigger_fp_delta_divergence_reversal()` | Registry `entry_rule`; `AGAINST` | BAR | VAL | Registry |
| `trigger_conf_absorption_at_naked_poc()` | Registry `entry_rule`; `AGAINST` | 2S | VAL | Registry |
| `trigger_seas_intraday_momentum()` | Registry `entry_rule` at 15:00; needs `r1_return()`; exits by 15:23 | EVENT | VAL | Registry |
| `trigger_opt_writer_squeeze()` | Registry `entry_rule`: squeezed, covering writers at the nearest wall before it breaks; confirmed by IV cover surge | CHAIN + 2S | VAL | Registry, Options §4.11.8 |
| `trigger_opt_oi_wall_break()` | Registry `entry_rule` with `broke = break_confirm()` — **also Options S1** | CHAIN + 2S | VAL | Registry, Options §8 |
| `trigger_tf_trend_pullback()` | Registry `entry_rule` — **also Options S2** | BAR | VAL | Registry, Options §8 |
| `trigger_mr_vwap_extension_reversion()` | Registry `entry_rule`; `AGAINST` | BAR | VAL | Registry |
| `trigger_absorption_breakout()`, `trigger_imbalance_at_extreme()`, `trigger_divergence_reversal()`, `trigger_trapped_reversal()`, `trigger_sweep_reversal()`, `trigger_retest_entry()` | The six book setups' `entry_conditions` | BAR | VAL | orderflow_knowledge.yaml |
| `npoc_target()` | `vp_naked_poc_magnet` — a target selector feeding `exit_plan`, never a direction | 2S | VAL | Registry |
| `exclusion_guard(c)` | Every negative-registry rule as a BLOCK on the candidate | 2S | BLOCK | Registry `exclusions` |
| `size_modifiers()` | `opt_vrp_timing` (×0.5 above its percentile), `opt_iv_percentile_entry` block, `opt_gamma_regime` (inert until validated) → Risk §4.2 | 2S | BLOCK | Registry |
| `strategy_exit_plan(c)` | Per-strategy `exit_rule` + `options_translation` (delta band, `time_stop_min`, `min_target_pts`, named targets) into the `exit_plan` | EVENT | REFUSE | Registry, Options §9.3 |
| `time_stop()` | Exits at the strategy's `time_stop_min` if the thesis has not paid; floored by `MIN_TIME_STOP_MIN` | MGMT | — | Execution §6.2B.6a, Registry |

**Golden tests** come from each entry's `falsification` and worked values; a trigger with no
test does not ship.

### 5.9 Engine plumbing — the P0 path that every decision depends on

Specified in prose across the desks but never catalogued, so nothing guaranteed it would be
built as engine code rather than left to an agent or a UI process.

| Function | Computes | Cadence | Null | Spec |
|---|---|---|---|---|
| `auth_check()` | Token issued today and valid through `AUTO_STOP_TIME`; re-checked on any 401 | PRE + EVENT | HALT | Execution §6.2B.1.1 step 1 |
| `feed_supervisor()` | TBT, data and order sockets: heartbeat, reconnect with backoff, resubscribe, `BOOK_RESYNC_PENDING` until a snapshot is applied, gap marking | EVENT | BLOCK | Orderbook §12.2, SYSTEM_ARCHITECTURE §3.B.5 |
| `order_event_handler(msg)` | `fyersOrderSocket` and postbacks → `state_machine()`, fills, partials, rejects; deduplicated by order id; GET order book on any doubt | EVENT | HALT | Execution §7.1D |
| `api_budget(category)` | Token buckets per Fyers category (Data; Transaction + User Info) at `API_BUDGET_FRAC` (0.80) of the plan's per-second, per-minute and per-day limits. **Priority: protective and exit orders › entries › chain poll › quotes › history.** Derives `CHAIN_REFRESH_SEC`. A request that would breach a limit waits or is dropped, never sent | EVENT | BLOCK | Options §2.4 |
| `rate_limit_guard()` | Counts `-429` per-minute breaches; at the **first**, halve every non-protective rate and raise `RATE_LIMIT_HIT` (red). A fourth per-minute breach blocks the account for the day, so the guard never allows a second | EVENT | HALT | Options §2.4 |
| `heartbeat_monitor()` | `dashboard_present` from the Web Worker heartbeat; absence → no new entries, then `DASH_ABSENT_FLAT_MIN` | 1S | REFUSE | Execution §6.2B.6 |
| `clock_sync_check()` | Local clock vs exchange timestamps on feed messages. Warn above `CLOCK_DRIFT_WARN_MS` (250), block new entries above `CLOCK_DRIFT_BLOCK_MS` (1000) — freshness ages of 3 s cannot be trusted past that | 1S | BLOCK | **P** — new; UI_SPEC IT Desk row |
| `wal_append(event)` | Write-ahead record **before** every broker call and state change; a separate writer flushes it to Postgres | EVENT | HALT | SYSTEM_ARCHITECTURE §3.C.2 |
| `loop_budget_monitor()` | `engine_loop_ms` vs `ENGINE_LOOP_BUDGET_MS` (200); sheds display first | 1S | — | SYSTEM_ARCHITECTURE §3.C.4 |

### 5.10 Telegram channel — UI gateway process, P3 (TELEGRAM_SPEC)

| Function | Computes | Cadence | Null | Spec |
|---|---|---|---|---|
| `tg_poll()` | `getUpdates` long poll, outbound only | continuous | — | TELEGRAM_SPEC §2 |
| `tg_authorise(update)` | Owner user id + chat id + private chat; else silent drop, `TG_UNAUTHORISED` | EVENT | BLOCK | §3 |
| `tg_command(cmd)` | `/start` → `session_control(START)`; `/stop` + inline confirm (30 s) → manual STOP as P0; `/status`, `/position`, `/pnl` read-only. **No risk-increasing command exists** | EVENT | REFUSE | §3 |
| `tg_render(event)` | Template from logged values; mode tag first; ENTRY/EXIT "Why" = journal short description verbatim | EVENT | DISP | §4 |
| `tg_outbox_send()` | Durable outbox, priority, ≤ 1 msg/s, `retry_after` on 429, `⏱ delayed` header | continuous | — | §5 |
| `tg_daily_summary()` | LIVE and PAPER separately, never summed | after AUTO_STOP | DISP | §4.3 |

---

## 6. `risk` — Risk Management Desk

| Function | Computes | Tier · Cadence | Null | Spec |
|---|---|---|---|---|
| `base_risk_pct(DD, k)` | `1 − (1−DD)^(1/k)` | T3 WEEK | — | §1.3 |
| `loss_autocorr_adjust()` | `r₁`, `k_eff`, one-way, prior haircut | T3 WEEK | — | §1.3A |
| `kelly_ceiling()` | Fractional Kelly as ceiling | T3 WEEK | — | §1.4 |
| `capital_read()` | From broker; stale check | T1 EVENT | BLOCK | §2.3 |
| `ledger(mode)` | Separate PAPER and LIVE ledgers; limits and halts per ledger, never merged | T1 EVENT | BLOCK | §2.2A |
| `expectancy_realised()` | Measured, with sample honesty | T3 POST | — | §3 |
| `size_lots(request)` | The §4.2 chain, in order | T1 EVENT | BLOCK | §4.2 |
| `conviction_mult()` | Inert unless calibrated and `base_lots ≥ 3`; span guard | T1 EVENT | VAL | §4.2A |
| `sizing_granularity()` | `CAPITAL_INSUFFICIENT` as a normal outcome | T1 EVENT | BLOCK | §4.3 |
| `rr_validate()` | `MIN_RR` with tolerance | T1 EVENT | BLOCK | §4.4 |
| `performance_mult()` | Weekly, asymmetric step | T3 WEEK | — | §5 |
| `goal_feasibility()` | Run once at assignment | T3 MONTH | — | §6.2 |
| `goal_progress()` | Progress against the monthly goal | T3 POST | — | §6.3 |
| `goal_mult()` | One-directional, ≤ 1.0 | T3 | — | §6.4 |
| `selectivity_bump()` | Raises `ECS_MIN_eff` via Execution §4.4A, session-scoped | T1 EVENT | — | §6.5 |
| `loss_limits()` | Daily / weekly / monthly, derived | T1 1S | BLOCK | §7.1 |
| `remaining_room()` | Constrains size | T1 EVENT | BLOCK | §7.2 |
| `giveback_check()` | Intraday giveback | T1 1S | BLOCK | §7.2.2 |
| `drawdown_mult()` | With hysteresis | T1 EVENT | VAL | §7.3 |
| `consecutive_losses()` | Warn 3, halt 5 | T1 EVENT | BLOCK | §7.4 |
| `halt_classify()` | Soft vs hard | T1 EVENT | BLOCK | §7.5 |
| `resume_check()` | Favourability score vs `RESUME_MIN_SCORE` | T1 EVENT | BLOCK | §7.7 |
| `blackout_check()` | Configured blackout windows; does not self-clear | T1 1S | BLOCK | §7.8 |
| `clearance_respond()` | Deterministic, with reason codes and timeout | T1 EVENT | BLOCK | §8 |
| `reconcile_3way()` | Broker is truth; mismatch handling | T1 `RECONCILE_MIN` | HALT | §9 |
| `manual_position_detect()` | Fold into exposure immediately | T1 EVENT | BLOCK | §9.3 |
| `reports()` | Per clearance, daily, weekly, monthly — numbers | T3 | — | §10 |

---

## 7. `strat` — Strategies Desk (mostly T3)

| Function | Computes | Tier | Spec |
|---|---|---|---|
| `n_trials_increment()` | Permanent, monotonic ledger | T3 EVENT | §1.2, §6.1 |
| `discovery_budget()` | 12 per quarter | T3 | §6.1 |
| `partition()` | TRAIN/VALIDATE/TEST, fixed once | T3 once | §7.1 |
| `walk_forward()` | Primary validation | T3 CAL | §7.2 |
| `promotion_gate(tier)` | CANDIDATE / PAPER / LIVE thresholds | T3 | §7.4 |
| `net_costs()` | Every figure net of costs and measured slippage | T3 | §7.5 |
| `ecs_calibration_test()` | Deciles, slope, Spearman ρ → `ECS_CALIBRATED` | T3 CAL | §7.A.3 |
| `modelled_vs_realised_gain()` | Gain-to-cost reconciliation | T3 | §7.A.2 |
| `regime_label()` | Assigned at decision time, never after | T1 EVENT | §8.3–8.4 |
| `process_grade()`, `quadrant()` | Decision quality separated from outcome | T3 POST | §9.2–9.3 |
| `mistake_classify()` | Deterministic categories from logged facts; AJ for the rest | T3 + AJ | §9.4 |
| `lcb_rank()` | By lower bound, never by mean | T3 | §10.3 |
| `ready_list()` | Eligible-now, ranked — read by the engine in O(1) | T1 1S read | §10.5 |
| `conflicting_triggers()` | Opposite directions → explicit no trade | T1 2S | §11.3 |
| `lifecycle_transition()` | Promotion, retirement, revival | T3 | §3 |
| `registry_drift()` | Did the trade match its registration | T3 POST | Memory §10.B.3 |

---

## 8. `mem` — Memory Desk

| Function | Computes | Tier | Spec |
|---|---|---|---|
| `embed(text)` | Embedding for pgvector. **A model call: runs on the P2 recording worker, never in the decision loop or the event bus** | T1 async (P2) | §1.4 |
| `recall(query, collection, filters, k)` | **Filter first, then rank** | T2 | §1.3, §3 |
| `dual_write(record)` | Facts to tables, prose to vectors — never statistics from recall | T3 POST | §2.3 |
| `trade_document()` | Structured fields deterministic; narrative AJ | T3 + AJ | §4.2 |
| `lesson_invalidate(calc_version)` | Lessons die with their data | T3 | §10.B.1 |
| `reflective_token_ceiling()` | Hard cap enforced in code, not trusted to the model | T1 | §10.B.2 |
| `staleness_decay()` | Weight decay by age | T3 | §9.3 |
| `dedup(threshold)` | Cosine-similarity dedup | T3 WEEK | §9.4 |
| `contradiction_candidates()` | Similarity retrieval; AJ decides if it truly conflicts | T3 + AJ | §9.1 |
| `journal_query(filters)` | Live / Paper / All with filters; per-mode summaries, **never summed across modes** | T2 read | §4.5A |
| `ingest_book()` | Order-flow book chunked, embedded, concept-mapped; figures flagged as non-transferable | T3 once | §7.2–7.4 |

---

## 9. `pre` — Pre-open

| Function | Computes | Tier | Spec |
|---|---|---|---|
| `futures_open_estimate()` | `F_est = Index_est + basis_prev`, labelled estimated | T3 PRE | ob_preopen §14 |
| `gap_classify()` | Gap vs PDC and prior value | T3 PRE | ob_preopen |

---

## 10. The agent tool surface (T2)

This is what "agents trade through tools" means concretely. **The LLM never calls the
functions in §§2–5 on the hot path** — the engine does, thousands of times a session. The
LLM calls the much smaller set below, at human speed, and gets exact numbers back instead of
estimating them.

### 10.1 Read tools — what the agent can see

| Tool | Returns |
|---|---|
| `get_snapshot(desk, fields)` | Current published values, with ages and provenance |
| `get_ecs_breakdown(decision_id \| "latest")` | All five families, raw **and** damped supports, `RM`, `CQ_JOINT`, `ECS_MIN_eff` and every term |
| `get_levels()` | The Options §4.10 merged set — prices, roles, buildup, state |
| `get_context_gate(decision_id)` | Which of the three tests passed and on what values |
| `get_position()` | Live position, stops, trade group, PHS, DryUp, R |
| `get_health()` | Readiness rung, missing variables, flags |
| `get_decision_log(filters)` | Read-only decision history |
| `get_registry(strategy_id)` | Registered definition, state, statistics |
| `recall(query, collection, filters)` | pgvector retrieval with provenance |

### 10.2 What-if tools — exact counterfactual arithmetic

The agent's most useful capability, and the one an LLM cannot do accurately alone. **Pure
functions, no side effects, not logged as decisions.**

| Tool | Answers |
|---|---|
| `whatif_ecs(overrides)` | "What would the ECS be if Flow flipped to −0.3?" |
| `whatif_stop(inputs)` | "Where does the stop go at this IV and structure?" |
| `whatif_size(inputs)` | "How many lots at this premium and capital?" |
| `whatif_theta(strike, minutes)` | "What does waiting 20 minutes cost?" |
| `explain_refusal(decision_id)` | The first failing gate and the values that failed it |

### 10.3 Action tools — bounded, logged, and never orders

| Tool | Authority | Limits |
|---|---|---|
| `veto_entry(proposal_id, reason)` | **Can only refuse.** Cannot create, size or modify a trade | Mode-gated, below |
| `propose_param_change(name, value, why)` | Queued for owner approval; applies **next session** | Never mid-session |
| `write_lesson(...)`, `write_session_report(...)` | Writes prose to memory | Token-capped |
| `flag_anomaly(...)` | Raises a panel item | Rate-limited |

**Not exposed to any agent, ever:** `place_order`, `modify_order`, `cancel_order`,
`set_stop`, `size_lots`, `START`, `STOP`, **the PAPER/LIVE switch**, any risk limit, any `*_ACK` override. The agent
process holds no broker credentials, so these are absent by construction, not by policy.

**The entry veto runs in one of three modes**, `AGENT_VETO_MODE`:

| Mode | Behaviour |
|---|---|
| `OFF` | Not consulted |
| **`SHADOW`** (default) | Consulted on every proposal that clears every gate; verdict **logged, not applied** |
| `ENFORCE` | Verdict applied from the **pre-issued** verdict below. No verdict ready = refuse, per the no-`PASS` rule |

**The decision loop never waits on the model (fixed 2026-11-27).** The earlier design waited up
to `VETO_TIMEOUT_SEC` (20 s) at the moment of entry — the only LLM call left on the trade path,
and 10× `ENTRY_EVAL_SEC`. Now the verdict is requested **when the setup forms** (concept
`DEVELOPING`, or `WAITING_RETEST`), keyed by `(strategy_id, level_id, direction)` and valid for
`VETO_TTL_SEC` (default 120). At entry the engine does an O(1) lookup: verdict present and
fresh → apply it; absent or expired → refuse with `VETO_NOT_READY`. `VETO_TIMEOUT_SEC` is
retired. `SHADOW` logs the `VETO_NOT_READY` rate; promotion to `ENFORCE` also needs that rate
low enough that refusing for lack of a verdict does not itself cut the trade count.

Start in `SHADOW`. Promote to `ENFORCE` only when the shadow log shows vetoed proposals had
materially worse realised expectancy than non-vetoed ones — the same evidence standard the
fill-quality loop uses. **An agent that vetoes at random would cut trade count without
improving expectancy, and only the shadow log can tell those two apart.** In `ENFORCE`,
a slow deliberation costs the trade, never the money, and never delays any other decision.

---

## 11. What stays agent judgment (AJ)

These need language, synthesis or open-ended reasoning, and no function would do them well:

- The **pre-market brief** and the **closing-hour interpretation** — analysis only, never a trading input (Indicators §11, Memory §6.2)
- The **reflective pass** — contradictions between desks no single desk can see (SYSTEM_ARCHITECTURE §2.5)
- **Lessons and trade narratives** (Memory §4)
- **Evaluating outside strategy claims** and the mechanism requirement (Strategies §5.2–5.3)
- **Explaining anomalies** — was that `BASIS_ANOMALY` the roll, the calendar, or the feed
- **Confirming contradictions** among lessons that similarity search surfaced (Memory §9.1)
- **Residual mistake categories** that are not determinable from logged facts (Strategies §9.4)
- **The entry veto verdict** (§10.3) — issued ahead of the entry and read from a cache; the loop never waits for it

**Every AJ task receives computed inputs.** The brief is written from `morning_digest_inputs()`,
not from raw candles. The reflective pass reads `get_ecs_breakdown()`, not ticks. That is what
keeps the agent accurate: it reasons over numbers that code produced, and never produces the
numbers itself.

---

## 12. Specification gaps closed while building this catalog

Each was a concept the prompts named with **no threshold**. Left open, the code would have
invented one silently — the case M26.4 now requires the builder to stop and raise as `SPEC_GAP`. All are now defined in their desk prompt, provisional where marked:

| Gap | Now defined in | Why it mattered |
|---|---|---|
| Profile shape classifier | Indicators §5.5.1 | Feeds `rm_shape` on every trade and the D-shape hard gate |
| Opening type classifier | Indicators §6.7.4 | Feeds `auction_state` before 09:45 → the Context Gate |
| **`IMBALANCE_DOWN` missing** | Indicators §6.7.4 | Early sessions could take calls but never puts |
| Strike `liquidity` blend | Options §6.5 | No weights; **also double-counted spread with `w6`** |
| `theta_pct_norm`, `gamma_norm` | Options §6.5 | No normalisation given |
| `confluence(K)` normaliser | Options §4.8 | Score unbounded without it |
| OI-buildup price threshold | Options §4.3 | A one-tick flicker flipped writing into buying |
| Nearest liquid expiry | Options §3.1 | "Adequate" undefined |
| `STALE_OI` thresholds | Options §4.2.5 | "Low" and "high" undefined |
| ADX "or equivalent" | Options §5.7 | Two measures under one name |
| `BIG_MIN_LOTS` | Orderbook §9.2 | Listed in config with no value anywhere |
| Iceberg `regularity` | Orderbook §9.3 | "High when variance is low" is not a formula |
| Slice pattern | Orderbook §9.4 | "Low CV" with no number |
| LVNs "rarely detected" | Indicators §5.1.1 | Offline check with no threshold |
| Value-area overlap measure | Indicators §6.5 | Threshold existed, the quantity it compared did not |

### 12.0 Two architectural defects found while cataloguing

| Defect | Fixed in | Consequence if built literally |
|---|---|---|
| **The Orderbook Desk had a second entry path** — `OrderIntent` on Nifty futures, `BUY|SELL`, its own two-signal rule, described as "the only output the Execution Desk may act on" | Orderbook §12.3, retired | A route into the market that skipped the Context Gate, ECS, EV gate and Risk clearance — and could open a **short futures** position in a long-options fund |
| **The order-sending desk had no paper/live gate** — `LIVE_TRADING_ENABLED` was checked on upstream proposals, never at the broker call | Execution §6.2B.7, `send_order()` | Pressing START would have sent real orders whatever the upstream flags said |

Both were invisible in a read-through, because each desk looked complete on its own. They
surfaced only when every function had to be assigned to exactly one caller.

**Re-checked after the START redesign — both remain fixed.** The gate's own first version
introduced four bugs of its own (a stranded live exit, a probation deadlock, a promotion and
calibration deadlock, and no fill model); all are fixed and listed in MASTER_PROMPT_NOTES
M27.3.

### 12.2 Bugs introduced by recent changes, found and fixed

Nineteen, of which ten came from the last two rounds of changes and nine predated them and
surfaced in the same scan. **The full table is MASTER_PROMPT_NOTES M27.3**; the catalog rows
above already reflect every fix (`send_order`, `effective_mode`, `paper_fill`, `ledger`,
`kleene_*`, `adx_wilder(14, 1m)`, `fp_identity`, `confluence`).

### 12.3 Fast-path audit (2026-11-27) — what was still missing from code

Every MD and YAML spec was scanned for decisions that run at trading cadence (tick to bar)
and are not catalogued as T1, or that sit on the trade path with an LLM in them.

| # | Found | Fix |
|---|---|---|
| 1 | **No candidate generator.** 22 registry entries and 6 book setups had entry rules in pseudo-code, but no catalogued function turned them into candidates | §5.8: one `trigger_*()` per entry-capable strategy, `candidates()`, `strategy_exit_plan()`, `time_stop()` |
| 2 | **Negative registry was documentation only** | `exclusion_guard()` BLOCKs each candidate; `size_modifiers()` for VRP/IVP/GEX |
| 3 | **`auction_relation` declared on only 2 of 28 strategies** — the silent `WITH` default kept every older reversal strategy unreachable, undoing the M32 fix | Declared on all; `PER_TRADE` and `NOT_AN_ENTRY` added; missing = startup HALT |
| 4 | **Options playbook was a second set of triggers.** S1 duplicated `opt_oi_wall_break`, S2 duplicated `tf_trend_pullback`, S3 was an ORB the negative registry excludes, S4/S5 were untracked trials | Options §8 mapping: S1/S2 run as the registry entries, S3 excluded, S4/S5 disabled until registered. Trial count stays 28 |
| 5 | **The entry veto blocked the trade path up to 20 s** in `ENFORCE` | Pre-issued verdict, O(1) lookup, `VETO_NOT_READY` |
| 6 | **`embed()` listed as T1** — a model call | Moved to the P2 worker |
| 7 | **No request budget.** A 3–5 s chain poll needs ~4,500–7,500 calls a session; the Fyers Standard Data limit is 5,000/day since 16 Oct 2026, and a 4th per-minute breach blocks the account for the day | `api_budget()`, `rate_limit_guard()`; `CHAIN_REFRESH_SEC` 6 s on Standard, 3 s on Prime |
| 8 | **Engine plumbing uncatalogued** — reconnect, order socket, heartbeat, auth, WAL, loop budget | §5.9 |
| 9 | **Clock drift had no threshold** | `CLOCK_DRIFT_WARN_MS` 250, `CLOCK_DRIFT_BLOCK_MS` 1000 (provisional) |
| 10 | **Six `must_be_built` fields had no function** | `ib_range`, `r1_return`, `jump_stat`, `rv_intraday`, `vpin`, `tick_regime_diag` |

**What stays with the LLM is unchanged and none of it is on the trade path:** the §11 list,
plus the veto verdict, which is now issued ahead of time.

### 12.1 Collisions resolved

| Was | Now | Problem |
|---|---|---|
| `MAX_SPREAD_PCT` = 2.5 (percent) **and** 0.04 (fraction) | `SPREAD_HARD_MAX` = 0.025, one `spread_frac` | One comparison silently wrong in every evaluation |
| `HARD_SPREAD_REJECT` = 0.08 | Retired | Could never bind — Stage 2 already removed > 0.025 |
| `MAX_EXIT_SPREAD_PCT` 0.08 vs "8%" | `MAX_EXIT_SPREAD_FRAC` = 0.08 | Unit ambiguity against `spread_frac` |
| `CALIB_SESSIONS` = 20 **and** 60 | `NORM_CALIB_SESSIONS` 20, `CALIB_SESSIONS` 60 | Two windows, one name |
| `theta_pct` with `× 100` | `theta_frac`, cap 0.25 | Unit; the 0.08 multi-day cap never applies intraday |
| `MIN_FILL_PCT` "50%" vs 0.5 | 0.50, a fraction | `40 < 0.5` is false — the check never fires |
| `MAX_UNCLASSIFIED_PCT` 10 in Indicators, 10% elsewhere | 0.10 everywhere | A computed 0.10 never exceeds 10 — `PROFILE_QUALITY_LOW` could not fire |
| `PROFILE_COMPARE_OVERLAP_PCT` 20 | 0.20 | Unit, plus an undefined measure |
| `OPEN_BLACKOUT_MIN` 15 (Risk) vs 20 | 20 everywhere | Owner rule; missed by the old scanner's formats |
| `STATS_SESSION_TYPES` [NORMAL] (Orderbook) vs [NORMAL, EXPIRY] | [NORMAL, EXPIRY] | Every post-expiry session had no percentile prior |

---

## 13. The unit rule, and the constants it converts

**In code, every ratio is a fraction in [0, 1].** Constants ending `_PCT` hold fractions.
Constants ending `_PCTILE` hold percentile ranks 0–100. `%` appears only in display strings.
Several prompts write defaults as percentages; implement these values:

| Constant | Prompt writes | Implement as |
|---|---|---|
| `OI_CONCENTRATION_PCT` | 12% | 0.12 |
| `OI_CONCENTRATION_MIN` | 5% | 0.05 |
| `OI_SIGNIFICANCE` | 5% | 0.05 |
| `BREAK_OI_UNWIND_PCT` | 15% | 0.15 |
| `EM_AGREEMENT_PCT` | 30% | 0.30 |
| `IV_SPIKE_PCT` | 15% | 0.15 |
| `PREMIUM_STOP_PCT` | 35% | 0.35 |
| `ICE_REFILL_PCT` | 80% | 0.80 |
| `RECENTER_EDGE_PCT` | 20% | 0.20 |
| `BIG_PCT_OF_SIDE_DEPTH` | 12% | 0.12 |
| `MAX_UNCLASSIFIED_PCT` | 10 / 10% — **now 0.10 in every prompt** | 0.10 |
| `PROFILE_COMPARE_OVERLAP_PCT` | 20 — **now 0.20 in the prompt** | 0.20 |
| `SCALE_OUT_PCT` | 50% / 0.5 | 0.50 |
| `MIN_FILL_PCT` | 50% / 0.5 | 0.50 |
| `MAX_THETA_PCT_PER_DAY` | 8% / 25% | 0.25 (intraday only) |

And every formula in the prompts written with `× 100` returns the fraction; the `× 100` is a
display convention. `concentration(K) = oi(K) / total_oi_side` returns 0.12, not 12.

**A startup check enforces it:** every `_PCT` constant must load as a value in [0, 1]. A value of
12 or 50 halts startup with the constant's name — the cheapest possible catch for the bug class
that `MAX_UNCLASSIFIED_PCT` and `MIN_FILL_PCT` demonstrate.
