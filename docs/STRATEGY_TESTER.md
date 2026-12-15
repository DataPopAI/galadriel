# Strategy tester — keep / eliminate rules (owner 2026-12-15 07:46)

Paper trading continues until **15 April 2027**. On that date every strategy is kept or eliminated by the rules
below. Until then the **Strategy tester** tab shows every strategy's evidence and a 0–10 meter that updates as
trades close. All money figures are **after every cost** (brokerage, STT, exchange and clearing charges, SEBI, IPFT,
GST, stamp duty, the bid-ask spread and slippage), **per lot of 65**.

The numbers live in `agents/strategy_rating.py` (constants at the top). This page is the owner-facing copy.

## Two kinds of evidence

| Evidence | What it is | Which strategies |
|---|---|---|
| **History** (edge lab, `tools/edge_lab.py`) | Each strategy's own rules on 8 years of 1-minute Nifty futures. Every signal is converted into the option the system would buy (strike, expiry, IV, theta) and charged full costs. Three periods: DESIGN 2019–2022, CONFIRM 2023–2024, FINAL 2025–today. | Price-based ones: ORB, trend engine, day-extreme breakout, surge momentum, IB extension, intraday momentum, the VRP and IV-percentile filters, and 5 new candidates. |
| **Live** (per-strategy paper ledgers, `agents/strategy_ledgers.py`) | Every signal each strategy fires, paper traded on its own on live bid / ask (one position per strategy at a time). Never a real order; the main book is untouched. | All strategies, including order-flow, order-book and option-chain ones (they have no usable history before Dec 2026). |

The edge lab runs every day at **16:30 IST**, one strategy at a time, at the lowest priority, and stops at **08:30**.
It refuses to start between 09:00 and 15:45 and writes only its own results table.

## History survival criteria (all seven = HISTORY PASS)

| # | Criterion | Threshold |
|---|---|---|
| H1 | Sample | ≥ 100 trades in total and ≥ 20 in each period |
| H2 | Every period | average net profit per lot > 0 in DESIGN, CONFIRM and FINAL |
| H3 | Profit factor | ≥ 1.15 overall |
| H4 | Luck-adjusted | deflated Sharpe ratio > 0 (corrected for the number of strategies tested) |
| H5 | No one year | no single year earns more than 50 % of the total profit |
| H6 | Stability | ≥ 70 % of the ±20 % parameter variants stay profitable (n/a without parameters) |
| H7 | Overfitting | probability of backtest overfitting ≤ 0.5 (n/a with fewer than two variants) |

**HISTORY FAIL** = loses money in ≥ 2 of the 3 periods with profit factor < 0.9 over ≥ 100 trades.

## Elimination (any one, once its sample is met)

| Rule | Condition |
|---|---|
| **E1 Early cut** | ≥ 30 live trades, profit factor < 0.7 and net loss |
| **E2 Statistical** | ≥ 60 live trades and t-statistic of net profit per lot ≤ −1.0 (≈ 84 % sure the edge is negative) |
| **E3 Final review (15 Apr 2027)** | KEEP only with ≥ 100 live trades, profit factor ≥ 1.10, average net > 0 and t ≥ 1.0. Fewer than 100 trades → **PAPER ONLY**: keeps paper trading, never the main book, until it has the sample. |
| **E4 History fail** | HISTORY FAIL — unless ≥ 30 live trades with t ≥ 1.5 contradict it (history is a reconstruction; live trades are the real thing) |

**Warnings (WATCH, never elimination on their own):** W1 — 12 or more losses in a row. W2 — the last 30 trades have
profit factor < 0.8 after an earlier profit factor > 1.

**KEEP before the review:** ≥ 60 live trades, profit factor ≥ 1.2, t ≥ 1.5 and no HISTORY FAIL.

## The meter (0–10)

5 means no evidence either way.

* **History score:** 1 point per profitable period (max 3), up to 2 points for profit factor (full at 1.3), 1.5 for a
  positive deflated Sharpe, 0.75 each for stability and overfitting (0.375 when not applicable), up to 1 for sample
  size, 1 when no single year dominates.
* **Live score:** 5 + 5 × tanh(t / 2), where t is the t-statistic of net profit per lot (t = +2 → 8.8, 0 → 5,
  −2 → 1.2), from 5 trades.
* **Meter** = w × live + (1 − w) × history, with w = live trades / (live trades + 50). History leads at first; live
  evidence takes over as trades accumulate. An eliminated strategy's meter is capped at 3.

Verdicts: KEEP · PROMISING (meter ≥ 6.5) · TESTING · WATCH (meter < 4 or a warning) · ELIMINATE · PAPER ONLY ·
NO DATA. Filters (VRP, IV percentile) and rules (exits, gates, target selectors) are not entries: they are judged by
whether they improve the strategies they govern.

## Options as a source of direction

Every minute the options read (the fused chain reading: buildup, net writer bias, PCR change, futures OI, and the
Options agent's call) is recorded and scored against the futures move 15 and 30 minutes later: hit rate and
information coefficient, shown on the tab. Every live ledger trade also records whether options agreed with it, so
each strategy shows its win rate with options agreeing vs against. Weight is earned, not assumed: once a part of the
options read proves predictive over ~40–60 sessions, it gets real weight in the decision, scaled to how well it
predicted. Until then it vetoes only the clear cases already in the rules.

## New candidates (rules declared 2026-12-15, before any run)

| Id | Rule |
|---|---|
| `new_gap_continuation` | \|gap\| ≥ 0.5 × daily ATR and the first 15 minutes close beyond the open in the gap's direction → enter at 09:30 with the gap; stop the other side of the 15-minute range; hold to 15:15 |
| `new_gap_fill` | 0.25–1.0 × daily ATR gap and the first 15 minutes move back toward the previous close → enter toward it; target the previous close; stop the range's gap-side extreme + 5 pts |
| `new_last_half_hour_momentum` | the sign of previous close → 09:45, entered 14:45, out 15:15 (no filter) |
| `new_expiry_day_orb` | expiry days only: plain 15-minute ORB, stop the other side, hold to 15:15, on the next expiry's option |
| `new_vol_timing_straddle` | the last 5 sessions' realised vol ≥ previous ATM IV + 2 vol points → ATM straddle 09:30–15:15, not on expiry day |

## Stated approximations

* History has no true aggressor side: bar delta and CVD slope come from bulk volume classification.
* IV is the previous session's ATM IV, held flat through a trade (breakouts often lift IV; nothing is credited).
* Live ledger exits follow each plan's management (index stop, breakeven, targets, trail, premium backstop); the ORB
  holds to its stop or 15:15 as tested. No time stop (owner 2026-12-14).
