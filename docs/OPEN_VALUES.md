# Open values register — what is blank, and what fills it

Standing rule (owner, 2026-12-02): every blank value is tracked here and filled as soon as its data exists.
Source of truth for config blanks: `config/constants.yaml` (`status: spec_gap` / `calibrated` with `value: null`).
Updated: 2026-12-04 01:00 IST (AI agent layer deployed 6b6876a; real-model dry run measured; CVD divergence filled; PAPER/LIVE switch). Previous: 2026-12-03 18:00 IST (Phase 8 gate on the first real chain recording; OI_STALE_MIN, MIN_STRIKE_OI filled; deploy da46301).

## AI agent layer (owner design 2026-12-03 23:40) — values in force
Full design and as-built record: `claude/AI_AGENTS_SPEC.md` §7. Settings live in `agents/settings.py`; each is overridable as `AGENTS_<NAME>` in /etc/galadriel/env.
| Value | Set to | Basis |
|---|---|---|
| Provider / endpoint | xAI, `https://api.x.ai/v1/chat/completions`, JSON-object output, 20 s timeout | Owner 2026-12-03 23:36 (xAI hybrid) |
| Desk agents' model | **grok-4.7, reasoning `low`** (planned grok-4.3 / `none`) | 2026-12-04 00:05: the account's `/v1/language-models` lists only grok-4.6 and grok-4.7; grok-4.3 → HTTP 404; grok-4.7 refuses `reasoning_effort: none` (HTTP 400). `tools/xai_check` OK on grok-4.7: 1,251 prompt tokens (1,152 cached — xAI's own preamble), 1.1–1.3 s |
| Execution agent's model | grok-4.7, reasoning `low` | Owner: flagship for Execution |
| Prices (USD per M tokens: in / cached in / out) | grok-4.6 and grok-4.7: 2.00 / 0.50 / 6.00 | The account's own `/v1/language-models`, 2026-12-04 |
| AI spend caps | **$2.00/day, $40/month (provisional)** | Owner budget ≈ $25–35/month. Measure real spend for the first 5 sessions (`ai_spend.json`, `llm_calls.jsonl`) and set the caps from it; at the cap briefs go NEUTRAL and no new entry is made |
| Desk brief cadence | at least every 600 s; at most every 120 s; earlier on a ≥ 20-pt futures move or a desk-specific material change (provisional) | Was 300 s / 60 s / 15 pts on grok-4.3 pricing; widened when only grok-4.7 ($2/$6) turned out to be available, to stay near the budget. Recheck after 5 sessions of call logs |
| Execution cadence | new strategy candidate, desk bias flip or conviction shift ≥ 0.15; review every 120 s in a position / 300 s flat; ≥ 45 s apart; ≤ 120 calls/day; never called when flat and no entry is possible (provisional) | Owner: ≈ 60–80 Execution calls/day |
| Risk-code entry guards on agent decisions | confidence ≥ 0.55; live option quote ≤ 10 s old; spread ≤ 3 % of the ask; stop 5–50 % below the ask; target > ask + spread; ≤ 6 trades/day (all provisional) | Code guards on top of the owner's limits (START armed, OPEN/CLOSE_BLACKOUT_MIN 20, HARD_FLAT 15:29, DAILY_LOSS_PCT 0.15, WEEKLY/MONTHLY 0.20, MAX_TOLERABLE_DD 0.20, AFFORD sizing via `size_afford`). Review after 30 agent trades |
| PAPER fill convention (agents) | buy at the live ask, sell at the live bid; round-trip costs from the Options cost schedule | Conservative side of the spread |
| START / STOP for the agents | newest START/STOP row in `galadriel.engine_commands`; STOPPED = no model call, no entry; an open position stays under its code stop | Owner rule: START/STOP only control trading |
| Measured per call (dry run on the 2026-12-03 recording, 2026-12-04 00:55, grok-4.7 low) | desk agents 1.8–4.7k prompt tokens (1.15–2.7k cached), 150–230 out, 6–13 s, $0.003–0.008; Execution 3.9k in, 83 out, 4.5 s, $0.0065 (was 9.2k / $0.017 before raw facts were dropped from its input). One full round (5 briefs + 1 decision) ≈ $0.033 → ≈ $1.8/day at the configured cadence | `llm_calls.jsonl`. Result: five sensible briefs, one sweep_reversal PE plan (R/R 1.5), Execution STAND_ASIDE ("close blackout; no desk confirmation above 0.5") |
| PAPER / LIVE switch | Dashboard (AI agents panel) + `/api/mode`. PAPER always; LIVE locked while: PAPER trial < 22 sessions (from 2026-12-04, LIVE not before 2027-01-04), the agents' LIVE order path is not built, LIVE_TRADING_ENABLED false, FYERS_APP_PROFILE not PROD | Owner 2026-12-04 00:24: "paper trade for 1 month to collect missing data and values" |
| Brief format | JSON: bias, conviction 0–1, ≤ 5 key levels, changed, ≤ 5 warnings, note + the code's numbers verbatim in `facts` | Owner question 2026-12-03 23:40, answered |

## Resolved
| Value | Set to | Basis |
|---|---|---|
| opt.OI_UNIT | UNITS | Live chain 2026-12-02 12:51 IST: 22/22 OI and all volumes divisible by 65 (8d7d5af) |
| opt.ATR_PERIOD | 14 | Wilder default; matches ADX_PERIOD 14 and SWING_ATR_WIN 14. Now feeds OB trap tolerances, Indicators ER guards (auction_state) and opening type |
| opt.IV_SPIKE_MIN | 30 min (provisional) | Registry holding horizon (time stops 15–40 min). Calibration scheduled below |
| opt.EXPIRY_IV_DECAY_TIME | 13:00 (provisional) | One hour before EXPIRY_CUTOFF_TIME; expiring series only |
| opt.IV_SNAPSHOT_SEC | 6 s | Chain cadence (CHAIN_REFRESH_SEC STANDARD) |
| opt.EVENT_CALENDAR | RBI MPC 2026-12-04 10:00–12:30, Union Budget 2027-02-01 11:00–15:30 (tentative), RBI MPC 2027-02-05 10:00–12:30 | rbi.org.in MPC schedule 2026-27; budget convention since 2017. FOMC/US CPI/India CPI/GDP release outside NSE hours. Auto-refreshed: scheduled task every 1 April 10:07 IST (MPC calendar) and every 10 January 10:13 IST (Budget date) |
| ind.BOUNDARY_SEC | 300 s (provisional) | Flag only, inside the 20-min open blackout |
| strat.EXPIRY_PIN_TOL_PTS | 25 pts (provisional) | Half the 50-pt strike interval (Ni, Pearson & Poteshman 2005) |
| strat.PROCESS_FAIL | 0.70 → 0.75 (provisional) | Resolves the §15 test 24 vs §9.3 conflict |
| **strat.OI_STALE_MIN** | **4 min (provisional)** | 2026-12-03 chain recording, `tools/chain_stats` (2,456 trade-expiry polls): near-ATM (5 strikes) OI changes every 60.8 s median, p90 66.9 s, p99 213 s (n 3,399) → ceil(p99) = 4 min (3f14cf4). Its input `oi_age_min` (minutes since any leg within 2 strikes of ATM last changed OI) is now published in the Options snapshot and removed from NOT_BUILT_FIELDS (4a9d8a5). Recheck over 20 sessions |
| **opt.MIN_STRIKE_OI** | **8,500 lots (provisional; spec default 50,000)** | 2026-12-03: 50,000 rejected 62 % of near-ATM (±10 strikes) legs — median 38,637 lots, p05 912, p10 2,582, p25 8,774. Set ≈ p25 (rejects ~25 %) (3f14cf4). One session only — recheck over 20 sessions; owner may restore 50,000 |
| exe.ACCEPT_EXIT_TABLE, exe.DRYUP_EXIT_TABLE | R_EXIT_TABLE conditioning anchored at ACCEPT_EXIT 0.60 / DRYUP_EXIT 0.65 | EXE §9.2G.2 "same table" |
| exe.MAX_NET_DELTA_UNITS / MAX_GROSS_DELTA_UNITS | Risk-derived: MAX_DAILY_LOSS / (ref × IV_atm × √(40/(375·252))); gross = net | EXE §6.2C.3 "derived from live capital" |
| exe.REENTRY_MISS_PENALTY | 1.0 × remaining modeled gain per lot (provisional) | Anti-scalping bias toward holding |
| ob.BAR_SCALE_MODE, DEFAULT_ON_LAYERS | SQRT; UI_SPEC §1.1 default layers | Stated in OB §11 / UI_SPEC §1.1 |
| ob.SHOW_BUBBLES, ob.SHOW_CLUSTER_ZONES | **true** (was false) | Owner request 2026-12-02 22:48 (bubbles and major S/R shown on the chart) |
| ind.VWAP_RECONCILE_FROM / Phase 7 VWAP gate | 10:30; max drift from 10:30 ≤ 0.5 pts and session median ≤ 0.5 pts | Owner decision 2026-12-02 22:48 (IND §4.6 conflation allowance, acceptance test 5) |
| system.FYERS_TRANSACTION_LIMITS | STANDARD 10/s, 200/min, 100,000/day; PRIME 10/s, 500/min, 500,000/day | Fyers Plans & Limits page |
| system.EVENT_DROP_ALARM | 5 drops/s (provisional) | Re-check against the recorded event rate |
| ob.MIN_COVERAGE_PTS | 8.8 pts (provisional) | p5 of min-side depth reach, 25,183 s, 2026-12-02 replay (p50 13.6) |
| ob.MAX_CLOCK_SKEW_MS | 7,850 ms (provisional) | 1.5 × p99.9 of TBT local−exchange skew (p50 979 ms, p99.9 5,229 ms). **Follow-up resolved 2026-12-03:** the VPS clock is on NTP to 0.26 ms (chrony); the ~1 s median is Fyers TBT feed latency + whole-second `feed_time`, not clock error |
| ob.CVD_SLOPE_SEC / CVD_SLOPE_N | 60 s / 21 prints (provisional) | = FLOW_WINDOW_SEC; median prints per 60 s over 385 windows (p10 11) |
| ob.FLOW_MIN_VOL | 28 lots (provisional) | p10 classified lots per 60 s (p50 67) |
| ob.OFI_WINDOW_SEC | 10 s (provisional) | Best Spearman ρ of OFI vs next-window mid change: 5 s 0.101, **10 s 0.144**, 15 s 0.133, 30 s 0.113, 60 s 0.028 |
| ob.ICE_REFILL_MS | 4,000 ms (provisional) | p90 drop→refill latency, 9,106 events (p50 1,499 ms; TBT frames are ~500 ms apart, so latencies are frame-quantised) |
| ob.SWEEP_WINDOW_MS / SWEEP_LEVELS | 1,500 ms / 30 levels (provisional) | 3 × median TBT frame gap; p99 levels consumed per 1.5 s (p90 10) |
| ob.ABSORB_MULT / ABSORB_HOLD_SEC | 10.5× / 16 s (provisional) | p95 of 1 s volume ÷ trailing-300 s mean (p99 30.7); median hold within ±BUCKET after a top-5 % second (p25 5 s). Now used by the §9.4 absorption tracker (replenished = back to ≥ ICE_REFILL_PCT of the resting at the trigger) |
| **ob.CVD_DIV_PIVOT_BARS / CVD_DIV_MAX_SPAN_BARS** (§5.2 CVD divergence) | **3 bars each side / 30 bars (provisional)** | 2026-12-04: the lookback was unstated (SPEC_GAP), so `cvd.divergence` was always null. First filled as a fixed 20-bar window (bd9246b), replaced the same night after research: practitioner implementations compare **confirmed swing pivots**, not a fixed window (slope / window comparison is called noisy); low-timeframe defaults are pivot 3 / window 30 (5 / 50 on 5m–1H; 5-bar fractals with 30-bar spacing). Now: the two latest confirmed 1-minute swing highs ≤ 30 bars apart, higher high with lower session CVD → BEARISH; mirror on lows → BULLISH; the more recent pivot wins; confirmed 3 min late, never repaints; null when the session's unclassified share > MAX_UNCLASSIFIED_PCT. No published study validates any setting — calibrate on our own data (scheduled) |
| **ob.ROW_WINDOW_SEC** (§9.1 W) | **300 s (provisional)** | 2026-12-03: W was unstated (per_row metrics published null, so the ladder showed no pulled/sold/bought). Set = CVD_WINDOW_SEC; remeasure against how long pulled/executed counts stay informative |
| **ind.SR_LOOKBACK_SESSIONS / SR_TF_MIN / SR_PIVOT_BARS / SR_MERGE_PTS / SR_MIN_TOUCHES / SR_MAX_PER_SIDE** | **5 sessions / 5 min / 3 bars / 10 pts / 2 / 4 (provisional)** | Owner 2026-12-03 ("major support and resistance based on data"); `engine/ind/sr.py` swing pivots, display only. Review after 20 sessions: hit rate of price reacting within ±SR_MERGE_PTS |
| **opt.CHAIN_MONTHLY_EVERY** | **10 cycles (provisional)** | Owner 2026-12-03 (this month / next month tables). Primary chain share drops from 75 % to 70 % of cycles (avg ~8.6 s, max gap 12 s); display only, never fed to the desk |
| **candle_poller cadence** | **1 history request per minute, 4 s after the minute closes, + 1 at start (Priority.HISTORY)** | 2026-12-03 (5430fa8): ~376 requests/day against the 100,000/day STANDARD DATA limit; a refused slot is skipped (the next request carries the whole day) |
| **Bar timeframes (owner rule)** | **1 minute for signals, 5 minutes for context; no other timeframe anywhere** | Owner 2026-12-03 15:28. Engine already complied (detectors 1 m; SWING_ATR_TF_MIN 5, SR_TF_MIN 5); the chart's 15 / 30 / 60 m buttons were removed (be7cb39); `test_only_1_and_5_minute_bars` guards it. The agents' facts carry only 1 m bars and 5 m context bars |
| ind.PROFILE_MIN_VOL_COVERAGE | 0.98 (provisional) | New (owner decision 2026-12-02): POC/VAH/VAL gated on volume coverage, not classification (IND §5.8 amended) |
| TCS w_depth, w_maturity (exit_trend_continuation) | Stay at registry values 0.10 / 0.10 | M3 2026-12-02 over 751 sessions: pullback-depth LR INFORMATIVE (χ² 193.7, p 6e-40); hazard INCREASING (ρ 0.76). Neither condition for setting them to 0 holds — see `claude/M3_RESULTS.md` |
| seas_intraday_momentum | **DISQUALIFIED** — retired before paper | M3: 199 signals, hit 56.8 %, +2.13 pts futures but option proxy −1.14 pts/lot-unit, p 0.20 |
| risk.MAX_ORDER_LOTS / MAX_POSITION_LOTS | Derived: the §4.3.1 cash constraint — lots × LOT × premium payable from cash after CASH_BUFFER_PCT; an explicit config value overrides downwards | RISK §11 says "from the position-limit percentages below", but no such percentages are defined anywhere |
| risk.MAX_PREMIUM_ABS | = risk budget (no separate cap) | RISK §11 |
| risk sizing (Risk §4.3.3 answered) | `SIZING_POLICY` AFFORD: 90% of available capital buys lots (`CASH_BUFFER_PCT` 0.10 kept for the stop-loss), loss at the stop ≤ `MAX_TRADE_RISK_PCT` 10% of capital (`HARD_RISK_CAP_PCT` 0.10); sized on the stop, not the full premium | Owner 2026-12-02 23:14 and 2026-12-03 11:33 (Risk §4.5) |
| risk loss limits (Risk §13 q1 answered) | `DAILY_LOSS_PCT` 0.15 (stop for the day); weekly and monthly raised to 0.20 so they do not pre-empt it; `MAX_TOLERABLE_DD` stays 0.20 (hard halt); `RISK_OVERRIDE_ACK` true | Owner 2026-12-02 23:14 ("daily loss 15%") |
| risk.PAPER_CAPITAL | ₹50,000 | Owner 2026-12-02 (Fyers available balance read ₹0.18); LIVE always reads the broker balance |
| Archived candles 2026-12-02 / 2026-12-03 | Corrected to Fyers' own 1-minute candles: 232 and 188 bars (`tools/candle_repair.py`, 2026-12-03 16:45). 2026-12-03 09:15–09:57: 43 missing minutes since inserted (ec2be8a, candle_repair inserts minutes the archive never had) | — |

## Phase 8 exit gate — 2026-12-03 (first real chain recording)
`tools/opt_replay.py /var/lib/galadriel/recordings/2026-12-03 --runs 2`: 3,274 chain records (2,456 trade-expiry 2026-12-08 polls; p50 gap 6.1 s, p90 12.2 s, max 12.4 s).
- Deterministic: **true** (identical digest across two runs). FP_IDENTITY: **NEAR_MONTH_FUTURE**.
- IV_atm min / median / max **13.9 / 14.5 / 15.4 %** vs India VIX **15.2 / 15.6 / 16.0** — consistent (VIX is a 30-day measure; the trade expiry is 5 days out).
- Gamma flags: **UNVALIDATED_CONVENTION only** — OI_UNIT_UNVERIFIED gone. Walls: call 26,000, put 25,300; flip (dealer long calls / short puts) 25,591.6.
- Flags over the session: BASIS_STALE ×3. Published levels mean 1.36.
- Filter at the last poll (66 legs, 33 strikes; on the old MIN_STRIKE_OI 50,000): 12 kept; removed LOW_OI 28, SPREAD_UNSAMPLED 26 (no data-socket quote: the socket subscribes only strikes near the reference).
- Verdict: **passes** on determinism, identity, IV sanity and the OI-unit fix; SPREAD_UNSAMPLED on far strikes is by design of the quote subscription.
- `tools/strat_replay.py` on 2026-12-03 (chain feeding the Options desk; ab88004, `--runs 1`): **deterministic**, 10,260 evaluations, 610 candidates — sweep_reversal 344, vp_lvn_traversal 146, divergence_reversal 120; every other strategy 0. Not firing because of inputs: trapped_reversal, retest_entry, absorption_breakout, imbalance_at_extreme, conf_absorption_at_naked_poc (FIELD_NOT_BUILT); tf_trend_pullback, mr_vwap_extension_reversion (gamma_regime), opt_writer_squeeze (smile_unfit), fp_delta_divergence_reversal (adx), flow_ofi_thin_book (profile_shape), vp_value_area_acceptance (profile_quality_low), flow_jump_followthrough (macro_event_within_15min) read UNKNOWN; eligible but not triggered: opt_oi_wall_break, fp_unfinished_auction_return, vp_ib_extension (IB too wide); by design: flow_queue_imbalance (tier IDEA), seas_intraday_momentum (RETIRED). The missing inputs are to be built during the 1-month PAPER run. The same strategy evaluation now also runs live inside the live view (6e2a61e) and feeds the Strategies desk agent.
- Live view smoke test on the full 2026-12-03 recording (`python -m engine.plumbing.live_view --check`): **completed** — 1,968,216 records, 342 bars, `per_level` 100 (50 bid + 50 ask), 20 absorption events, 56 terminal lines, 8 S/R zones over 1,925 history bars, expiry tabs 2026-12-08 / 2026-12-15 (weekly) + 2026-12-29 (this month) / 2027-01-25 (next month, pending until the recorder polls monthlies from 2026-12-04). Today's POC/VAH/VAL came out null (the session began at 09:58, so the volume-coverage gate 0.98 is not met). No exchange candles today (the candle poller starts with tomorrow's recorder).

## Filled from data — scheduled
| Value(s) | Data that fills it | When |
|---|---|---|
| AI spend caps, desk/Execution cadence, agent entry guards (section above) | `llm_calls.jsonl`, `ai_spend.json`, `agents_journal.jsonl` | Caps and cadence after 5 sessions; entry guards after 30 agent trades |
| ob.MAGNET_HOLD_SEC, ob.PERSIST_MIN_SCORE | Magnet leader runs and scores — no magnet was selected in the 2026-12-02 replay (needs a mature profile; now possible after the §5.8 change) | Next full session (2026-12-03 began at 09:58, profile gate not met) |
| ob.CVD_DIV_PIVOT_BARS ∈ {2, 3, 5} × CVD_DIV_MAX_SPAN_BARS ∈ {20, 30, 45} (3 / 30 in force) | Every flag on the 1-month PAPER recordings: share followed by a ≥ MIN_TARGET_PTS move against the swing within 30 min before a ≥ MIN_TARGET_PTS move with it, vs the same rate at random swing pivots (the base rate); keep the best cell only if it beats the base rate; with < 30 flags per cell keep 3 / 30 | After the 1-month PAPER run (~2027-01-04) |
| IVP, VRP percentile; registry rv_estimator | 3-year IV backfill | Sat 2026-12-05 |
| opt.IV_SPIKE_MIN (with IV_SPIKE_PCT) | Recorded chains: for windows 10/15/20/30/45 min, measure how much ATM IV gives back over the next 15–40 min after a ≥15% rise; keep the window whose spikes best predict give-back, and the share of time blocked | ~20 sessions of chain recordings (from 2026-12-03) |
| opt.NWB_MIN_NOTIONAL | Recorded chains (≥ 20 sessions) | ~20 sessions |
| opt.GEX_POSITIVE/NEGATIVE_THRESHOLD | NetGEX percentiles after gamma-sign validation | After the opt_gamma_regime study |
| Registry tick_regime | 20 sessions of depth data | ~20 sessions |
| exe calibrated set (CROSS_*, CVD_SLOPE_REF/SCALE, FI_REF, OFI_SCALE, TRADE_RATE_SESSION_MEDIAN, VWAP_SLOPE_SCALE, LOGISTIC_COEFFS, Q_CURVE_TABLE, Q_HALVE_MAX, TREND_HAZARD_TABLE, TREND_LR_TABLE) | Recorded sessions / paper trades (TREND_LR / HAZARD tables now in calibration_tables from M3) | Phase 10 onward |
| strat.ECS_CALIBRATED, p_win fit | ECS calibration test | 100 paper trades |
| risk r₁ (loss autocorrelation) | Pooled PAPER + LIVE outcomes (only used by SIZING_POLICY SPEC) | 100 closed trades, then every 50 |
| risk measured expectancy | Closed trades; NEGATIVE_EXPECTANCY still halts under AFFORD | 30 closed trades |
| strat.LATENCY_EXCLUDE_MS | IT Desk latency baseline | Runtime |
| Every 2026-12-02 provisional OB value | Re-run tools/ob_calibrate on each new session; values move to the multi-session percentile | Each post-session |
| Dec 2 archived POC/VAH/VAL, high/low | Candles repaired (above); session_indicators for 2026-12-02 still hold POC/VAH/VAL null and print-built high/low. The replay on current code gives POC 25,747.5 / VAH 25,790 / VAL 25,695. Re-derive the archive row | Next authorised recompute |

## Spec amendments pending write-up (decided / evidenced)
- **SYSTEM_ARCHITECTURE §1.2–§2.5 withdrawn (owner 2026-12-03 23:06 / 23:40):** AI agents take the trading decisions — code computes, five desk agents brief, the Execution agent decides, risk code guards and enforces stops. Recorded in `claude/AI_AGENTS_SPEC.md`; v1 built and deployed (6e2a61e … ac4698e).
- Orderbook §1.1: NSE runs a 09:00–09:08 pre-open call auction for index futures; its volume is kept as one opening print at the feed ATP (owner: keep and use).
- Orderbook §1.2 A1 / §3: Fyers TBT is conflated to ~2 frames/s and skips sequence numbers (1,969 of 46,240 frames); resync completes field-by-field (every level field rewritten) and classification resumes once both level-0 prices are rewritten.
- Orderbook §9.1 / §12.1 (2026-12-03, 15645a3): `executed(r, W)` is summed from the classified print stream (BUY → ask rows, SELL → bid rows), not from book diffs, so a level refilled to the same size still counts its executions. Added per-row fields `cancelled_lots` (the pulled bar segment) and `levels`; snapshot adds `row_window_sec` and `absorption` (last 20 `ABSORBED_AT_<price>` events), and `per_level` (5430fa8): every live native level of the 50-deep book with its §9.1 window metrics. Rolling sums are incremental; all-zero diffs are not queued (da46301 fixed a KeyError found on the 2026-12-03 replay).
- UI_SPEC §1.2 / OB §4, §11 ladder (owner 2026-12-03 15:28, be7cb39): **fixed 5-point rows** (25,450 · 25,455 · …), ROWS_PER_SIDE 11 each side, static, recentred only at the outer 20 % or on Center; no price-step selector. Every one of the 50 bid and 50 ask TBT levels is folded into its 5-point row (bid floor, ask ceil), and the header counts the levels shown (e.g. 50/50 bids · 50/50 asks). The interim "Full 50" auto step (5430fa8) was reverted.
- **Orderbook §10 / §6.5.2 candles (2026-12-03, 5430fa8):** "built from classified trades" is not achievable on Fyers — the data socket is conflated (one push carries the last trade), so print-built bars miss the opens, highs and lows that fall between pushes. Evidence (`tools/bar_check` vs Fyers 1-minute candles): 2026-12-02 LIVE_FEED archive differed in 131/385 opens, 71 highs, 72 lows, 34 closes, max 24 pts (medians 0, volume ratio 1.000); 2026-12-01 HISTORY_API matched 385/385. Amended: **OHLCV comes from the exchange's 1-minute candles** (recorder `candle_poller`, `candles` stream; the minute still forming comes from prints; minutes before the daily sign-in are filled too); aggressor delta, footprint cells, CVD and every detector stay on the prints. The post-session archive uses the recorded candles (or one request if none); `tools/candle_repair.py` corrects sessions archived before this.
- **Timeframes (owner rule 2026-12-03 15:28):** 1-minute bars for signals, 5-minute bars (aggregated from the 1-minute base) for context and display; no other timeframe — OB §6.5.2's 15-minute display is withdrawn, and no higher-timeframe filter is to be proposed. Context beyond the bars stays as specified: session state (auction_state, ER, VWAP slope / bands, value migration, IB) and prior-session / multi-day levels (pdPOC/VAH/VAL, PDH/PDL, naked POCs, 3-year IV, 252-day VIX).
- UI_SPEC §2 expiry selector: "nearest liquid and next" extended by owner request to this month's and next month's monthly expiries (each month's last listed expiry), polled display-only.
- FUNCTION_CATALOG §5.9 `clock_sync_check()` (2026-12-03, implemented 9a12c45): drift = the LOWER envelope (minimum) of local − exchange over the window; the median is published as `feed_latency_ms`. Evidence: Dec 3 median 1,091 ms read as BLOCK with the VPS on NTP to 0.26 ms — feed delay can only add to the offset, a wrong clock shifts every message.
- UI / SYSTEM_ARCHITECTURE (owner rule 2026-12-03): fetching, storing and displaying market data are automatic from the Fyers sign-in to the close (`galadriel-recorder` 08:50, `galadriel-live` 08:55); START/STOP only control trading (now: they arm and disarm `galadriel-agents`, 08:56). Data before the daily sign-in cannot be recorded (Fyers sockets need today's token) — 2026-12-03 recorded from 09:58 (the candle poller now back-fills those minutes' OHLCV, not their order flow). Owner 2026-12-03 23:06: signs in manually every day before 09:15 (token auto-renewal stays optional; FYERS_PIN not added).
- Options snapshot (4a9d8a5): publishes `oi_age_min` — minutes since the OI of any leg within two strikes of ATM last changed; null until a change has been seen this session (OI_STALE_MIN then fails closed).
- Risk §12 conflicts resolved in code (Phase 10.3, 2026-12-02):
  - Test 2 (p 0.55, b 4): quarter-Kelly is 10.9 %, ABOVE the derived 1.84 %, so the test's premise is inverted. Implemented as written in §1.4 — the smaller of the two is used; tested both ways.
  - Test 4 ("10 % of goal with 2 days left → 1.0 exactly") contradicts §6.6 (taper caps at 0.5 in the last 3 days) and test 7. Taper wins; test 4's value holds with TAPER_ENABLED false.
  - §4.4 `rr_net` denominator "max_loss" read as the loss at the stop (`risk_per_lot`). With the full premium every target under 1.5× premium would fail, which contradicts §4.4's own 1.6-to-below-1.5 example.
  - §7.4 "halt pending human acknowledgement" vs §7.5 (CONSECUTIVE_LOSS is soft, cleared via the resume protocol): §7.5 implemented.
  - §4.2 step 5 also caps at the weekly room (only daily and monthly are named).
  - New cap: risk budget ≤ remaining drawdown room `MAX_TOLERABLE_DD × peak − (peak − equity)`, which is what makes §14's "no configuration produces a drawdown beyond MAX_TOLERABLE_DD" hold (verified by a 40-seed, 600-trade simulation, full-premium losses).
  - GIVEBACK_HALT has no §8.3 code; clearances return DAILY_LIMIT_REACHED with the GIVEBACK flag.

## Needs an owner decision
- Risk §13 remaining (defaults in force until answered): GOAL_ACHIEVED_MULT 0 (stop on goal), month-end taper on, calendar-month goals, no manual trading assumed, PERF_MAX 1.5 (unused under AFFORD).
- opt.MIN_STRIKE_OI: keep 8,500 lots (data-based, provisional) or restore the spec's 50,000.
- AI budget: the xAI account offers only grok-4.6 / grok-4.7 ($2 / $0.50 / $6 per M). Measured ≈ $0.033 per full round → ≈ $1.8/day at the widened cadence, inside the caps ($2/day, $40/month). Owner may raise the caps (`AGENTS_DAILY_BUDGET_USD`, `AGENTS_MONTHLY_BUDGET_USD`) or enable a cheaper model on the xAI console.

## Phase 10 exit gate — status
- Done: Execution §16 15–24 and Risk §12 tests; zero broker calls for a scripted PAPER entry → protective → scale-out → exit; journal round trip through the WAL.
- **Trading loop (2026-12-04): built as the AI agent layer** — strategies (live evaluation) → desk agents → Execution agent → risk code (`size_afford`, limits) → PAPER fill → code stop / target / hard flat → `agents_journal.jsonl`. Tested with a fake model (13 tests); real-model dry run on the 2026-12-03 recording via `tools/agents_once` **passed** (2026-12-04 00:55: valid briefs from all five desks, a registry trade plan, a reasoned STAND_ASIDE; figures in the AI section). Still open: "a full replayed session" with zero broker calls through this loop (replay evaluation, AI_AGENTS_SPEC §5 step 5), and the position card / desk-health rings on the engine frame (the AgentsPanel shows the agents' position meanwhile) (`claude/UI_GAP_AUDIT.md`).

## Fields not yet published (fill as later phases ship)
Trigger inputs reported as FIELD_NOT_BUILT are listed with their owner in `engine/strat/inputs.py` (`NOT_BUILT_FIELDS`).
