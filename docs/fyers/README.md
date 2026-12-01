# Fyers API v3 reference (vendored from FyersDev/fyers-skills)

**Source:** https://github.com/FyersDev/fyers-skills, commit `45b453663b17a4d43073cea60d85874b1de2ca6c`
(2026-11-30), MIT licence (`LICENSE` in this folder). The `references/*.md` files are copied
unchanged. They are **reference material for builders**, not specification: where they and a desk
prompt disagree, the desk prompt wins and the difference is recorded below. **No script from the
pack is imported by the engine** — each has a tested, single-definition counterpart in our code.

Reviewed 2026-12-02 against the code at the time. What it changed, what it confirmed, and what we
deliberately do not use.

## Defects it exposed in our code (fixed 2026-12-02)

| Finding (pack reference) | Our defect | Fix |
|---|---|---|
| Access tokens expire **daily at 06:30 IST**; log in after 06:30 (`auth.md`) | `auth_check()` accepted any token "issued today" — a token from 01:15 passed at 08:50 though Fyers killed it at 06:30; and the 00:05 night job would have refused a valid token from yesterday 08:45 | `TokenRecord.expires_at` = first 06:30 IST after issue; `auth_check()` checks it (`engine/plumbing/fyers_auth.py`) |
| Rate-limit codes are **`-429`, and `-360` on the Standard plan** (`rate-limits.md`) | `HistoryClient` tested `code == 429`, a code Fyers never sends in the body — the guard could not fire | `RATE_LIMIT_CODES = {429, -429, -360}` in `engine/plumbing/budget.py` |
| Auth errors `-8/-15/-16/-17` → re-login, never retry; `-50/-99/-300` → never retry | History calls had no auth-code handling | `AUTH_ERROR_CODES` stop immediately with "sign in again"; `NO_RETRY_CODES` declared for Phase 10 |
| Option chain returns greeks **only with `greeks="1"`**, nested under `greeks` per leg (`market-data.md`) | The V3/V5 probe called the chain without `greeks` and looked for top-level keys, so it recorded "no greeks at all" | Probe fixed; V3/V5 re-tested by the 00:05 run (`assumptions --force`) |
| The chain's `timestamp` is an **expiry selector** (epoch from `expiryData[].expiry`), not a past moment | V11 tested it as a history route | V11 recorded FALSIFIED with the reason; IV history comes only from expired-contract candles |
| Expired F&O data takes `include_greeks=1` (Fyers docs) | V10 sent `greeks=1` | Fixed earlier on 2026-12-02 (IV history calc_version 2) |

## Confirmed facts we already relied on

- Symbol-master CSV column order (fytoken, details, instrument type, lot, tick, ISIN, trading session,
  last update, expiry, ticker, exchange, segment, scrip code, underlying, underlying scrip, strike,
  option type, …) — identical to `engine/plumbing/symbols.py`.
- Weekly option symbols use the one-character month code (`O`, `N`, `D` for Oct–Dec) — `OPTION_RE`.
- Data plan limits 5/s · 50/min · 5,000/day on Standard; a fourth per-minute breach blocks the day.
- TBT: first packet is a full snapshot, then diffs; channel must be resumed to stream; **Standard plan
  allows 1 TBT symbol** (we subscribe exactly one: the near-month future). Data socket: **100 symbols
  on Standard** across all connections (the recorder uses 43).
- History caps: 100 days per request for minute data, 366 for daily (`FYERS_HISTORY_MAX_DAYS`).

## New facts the build will use

| Fact | Where it lands |
|---|---|
| The v3 chain response carries `indiavixData` and `expiryData[]` (date, epoch, W/M flag) | Phase 8: VIX comes free with each chain poll — no separate quote call (Options §2.4 budget) |
| `GET /data/marketStatus` reports segment status (OPEN/CLOSE/PREOPEN/…) | `prepare_session()` START check; special-session detection (V7) |
| Orders: a 5xx, timeout or code `201` after a write is **UNKNOWN** — never auto-retry; check the orderbook by `orderTag` (returned prefixed, `"1:tag"`) | Phase 10 `send_order()` / `classify_reject()`; our idempotent `client_order_id` becomes the `orderTag` |
| Order enums (`type` 1 Limit · 2 Market · 3 SL-M · 4 SL-L; `side` 1/−1; `productType` INTRADAY/MARGIN; CO/BO deprecated 2026-08-02) | Phase 10 order mechanics (`endpoints.md`) |
| Order ops ≤ 10/s; 429 on orders carries `Retry-After` / `X-Retry-After-Ms` | Phase 10 `api_budget()` transaction category |
| Smart orders ≤ 100/day | Execution §7.1A smart-limit usage cap |

## What we deliberately do not use, and why

| Pack component | Why not | What we use instead |
|---|---|---|
| `fyers_login.py`, token cache in `~/.fyers/token.json` | Token in a plain file in the home directory; our token is Fernet-encrypted, mode 600, server-side only | `engine/plumbing/fyers_auth.py` + `gateway/app.py` |
| `fyers_client.py` | Handles 429 but "does not pace" (its own words); one client per process would bypass `api_budget()` | `HistoryClient` + `ApiBudget` / `RateLimitGuard` (every window, priorities) |
| `option_chain.py` (`atm_strike` from spot, PCR, max pain) | ATM from spot is wrong for non-expiring weeklies (Options §2.3A); a second implementation of PCR/max pain would drift | Phase 8 functions per Options §4 |
| `indicators.py` (TA-Lib wrappers) | Indicators must be our own tested single definitions (M26) | **TA-Lib is a test-only oracle**: `test_wilder_atr_converges_to_ta_lib` (ADX joins it in Phase 8) |
| `helper.py` order checks, `trade_logger.py` JSONL log | Orders go through Execution `send_order()` with WAL + `trade_events`; a second audit log would be a second truth | Execution §6.2B.7, Memory §4.5B |
| `example_strategy.py`, backtesting template | Strategy evidence follows the Strategies desk (walk-forward, BCa, BH, DSR, N_TRIALS ledger) | Phase 9 |
| `fyers-supercharge` (multi-agent variant search) | Every variant is a trial: it would inflate `N_TRIALS` and burn the TEST partition, and its guardrails (30% hold-out, "suspicion" of lone winners) are weaker than the registry's pre-registration, BH and deflated Sharpe | Strategies desk §1–§7 |
| `quantstats_report.py` | Optional later: a tear sheet for the weekly report is display, not a decision input | Phase 12 reports, if wanted |
