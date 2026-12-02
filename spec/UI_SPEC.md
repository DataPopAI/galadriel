# UI specification — Galadriel web app

**Status:** owner's component list plus additions, sorted into six pages. Owner rule for
layout: **few components per screen.** Every component below names the desk spec that supplies
its data; the UI computes nothing a desk owns (M21: the frontend is a window, not a control
panel — START, STOP and the PAPER/LIVE switch are the only controls that change trading
state, and they are owner-only).

Legend: **[O]** owner-requested · **[C]** added by Claude, with the reason.

---

**Priority rule (owner): trading is primary, the UI is secondary.** Every component on
every page is a P3 display consumer under SYSTEM_ARCHITECTURE §3.C: it receives the newest
coalesced snapshot, may lag during a busy market, and can never delay a trading decision, an
exit or a background task. When the engine is loaded, the UI is throttled first.

## 0. App shell — on every page

| Component | Source | Notes |
|---|---|---|
| **Left navigation pane** [O] | — | Six items: Dashboard · Options · Trading Journal · Authentication · IT Desk · Risk & Settings [C]. Collapsible to icons. Each icon carries a status dot where relevant (Authentication red when disconnected; IT Desk red on any ✖/🔴) |
| **Top bar** [O+C] | Execution §6.2B | Left to right: **START / STOP** [O] · **PAPER / LIVE switch** [O] with the effective-mode strip (§6.2B.7.3) · readiness rung [C] (`BOOT → PREPARING → READY → ACCUMULATING → ARMED → TRADING`) · session clock with the next deadline [C] (09:15 open, arming, 15:23 flat start, 15:29 hard flat) · Fyers connection dot [C] |
| **Critical banner** [C] | Orderbook §10.A.5 | Appears under the top bar on **every page** whenever any ✖ or 🔴 exists, and cannot be dismissed while it does. The only always-on alert surface |

**Dashboard-presence rule, clarified [C].** Execution §6.2B.6 blocks new entries when the
dashboard heartbeat stops. **The heartbeat comes from the app shell on any page**, not only
the Dashboard tab. Otherwise opening the journal or the Options page mid-session would
silently stop the fund from entering trades.

**Mode is unmistakable everywhere [C].** The top bar shows `PAPER` or `LIVE` in text and in two
clearly different colours on every page, and every terminal line, journal row and position
card carries a mode badge.

---

## 1. Dashboard — the trading screen (six components)

```
┌──────────────────────────── top bar ──────────────────────────────────┐
├──┬────────────────────────────────────────────────────────────────────┤
│  │ LEGEND ROW  ● buyers waiting · bought  ● sellers waiting · sold    │
│  │  ● pulled (cancelled)  ♛ probable iceberg  ● POC · VAH · VAL       │
│  │  ● buy magnet  ● sell magnet            [1 min|5 min|15 min] forming│
│N ├────────────────────────────────────────────────────────────────────┤
│A │ STATS STRIP  Imb L1 · L5 · L10 · Flow FI 60s · CVD session · CVD 5m│
│V │  · CVD slope · Divergence · POC · VAH · VAL · Price vs VA ·        │
│  │  Buy magnet · Sell magnet                                           │
│  ├──────────────────────────────────────────────┬─────────────────────┤
│  │   FOOTPRINT CHART                            │ Position card       │
│  │   VWAP + bands · today's + yesterday's       ├─────────────────────┤
│  │   volume profile · POC/VAH/VAL · magnets     │  ORDERBOOK          │
│  │ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ │  LADDER STRIP       │
│  │   CVD PANE (session CVD, zero line, divs)    │  + step/refresh/    │
│  ├───────────────────────────────┬──────────────┤    Center/Pause     │
│  │  TERMINAL (black)             │ AGENT NETWORK│                     │
│  │                               │(point mesh)  │                     │
└──┴───────────────────────────────┴──────────────┴─────────────────────┘
```

### 1.0 Legend row and stats strip [O] — as in the previous dashboard prototype

Both are carried over from `orderflow_desk.html` **exactly as laid out there**, wired to live
desk outputs instead of the prototype's simulated feed (whose generator is removed, M11).

**Legend row** — coloured dots with text, in this order:

| Mark | Text |
|---|---|
| ● buy colour | `buyers waiting · bought` |
| ● sell colour | `sellers waiting · sold` |
| ● pulled colour | `pulled (cancelled)` — tooltip: *estimated; never a signal* (Orderbook §9.4) |
| ♛ gold | `probable iceberg` |
| ● accent | `POC · VAH · VAL` |
| ● buy colour | `buy magnet` |
| ● sell colour | `sell magnet` |

Right end of the row: timeframe buttons `1 min · 5 min · 15 min` and the `forming candle`
timer.

**Stats strip** — one row of small cells (label above, value below; green when bullish, red
when bearish, `—` when null):

| Cell | Value | Source |
|---|---|---|
| Imbalance L1 / L5 / L10 | Book imbalance, signed −1…+1 | Orderbook §6.1 (`I1`, `I5`, `I10`) |
| Flow FI 60s | Executed-flow imbalance | Orderbook §6.2 |
| CVD session | Running delta since 09:15, lots | Orderbook §5.2 |
| CVD 5m | Rolling 300 s delta | Orderbook §5.2 |
| CVD slope | Signed slope | Orderbook §5.2 |
| Divergence | None / Bullish / Bearish — *estimated* | Orderbook §5.2 |
| POC · VAH · VAL | Today's values from the Indicators Desk, hollow-styled while `PROFILE_DEVELOPING` | Indicators §5.2–5.3, §5.6 |
| Price vs VA | ABOVE / INSIDE / BELOW VA, compared against **live price** in the UI (display only) | Execution §2.1 |
| Buy magnet | `price · score` | Orderbook §8 |
| Sell magnet | `price · score` | Orderbook §8 |

**Null and quality states are shown, never hidden:** `CVD_QUALITY_LOW` greys the CVD cells,
`PROFILE_UNAVAILABLE` shows `—` for POC/VAH/VAL, and a degraded magnet carries
`PROFILE_DEGRADED`. A blank cell says why on hover. POC, VAH and VAL are **this desk's
rendering of Indicators values**; the Orderbook Desk never computes them (Orderbook §7).

### 1.1 Footprint chart [O] — centre, the largest element

Source: Orderbook §6.5–6.7, Indicators §4, §6.5. Vendored chart base (M15).

- Footprint cells (bid × ask) on 1-minute bars; auto-switch to candles past 60 visible bars.
- **VWAP** [O] with ±1σ/±2σ bands (Indicators §4.3).
- **Volume profile, today and yesterday on one shared price axis** [O] — yesterday static and
  muted behind, today live in front; POC/VAH/VAL lines for both (Indicators §6.5).
- Level zones from the Options §4.10 merged set, drawn beneath the cells [C — already
  specified, Orderbook §6.7]; trade bubbles and cluster zones, off by default.
- Timeframe 1/5/15 min. Layer toggles in one small menu, so the chart has no toolbar wall.
- **POC, VAH and VAL lines** and the **buy and sell magnet lines** (green and red dashed,
  labelled with price and score) on the price panel, as in the prototype — except where a
  merged level zone already contains them (Orderbook §6.7.1).
- **CVD pane** [O] directly under the price panel, as in the prototype: session CVD with a
  zero line, rolling CVD, and divergence marks (Orderbook §10 panel 3).
- **Key levels on the footprint** [O], default on, each labelled with its price:
  - the merged support and resistance zones (OI walls, GEX walls once validated, merged
    VAH/VAL/POC and magnets — max 6, Options §4.10, Orderbook §6.7)
  - today's POC, VAH, VAL (solid) and **yesterday's** pdPOC, pdVAH, pdVAL (dashed)
  - previous day's high and low (PDH, PDL)
  - the nearest 2 naked POCs and the nearest 2 open unfinished auctions
  - VWAP and its bands; buy and sell magnets
  Off by default, one toggle each: PDC, more naked POCs, cluster zones, bubbles.
- **Trap zones** [O] (Orderbook §6.7.8): diagonally hatched bands — amber for trapped buyers,
  violet for trapped sellers — with a text label, max 4 nearest price, confirmed traps only.
  The hatching keeps them visually distinct from solid support/resistance zones.
- Default-on layers: candles or footprint, VWAP, both profiles, POC/VAH/VAL, magnets, key
  levels above, trap zones, current price, CVD pane.

### 1.2 Orderbook ladder strip [O] — right side, as now

Source: Orderbook §3, §9, §11. Unchanged: 5-point rows, bid/ask bars, pulled quantity,
probable-iceberg crown, Big Buyers/Big Sellers tags, magnet rows, POC row highlight and
value-area row tint, the dashed link from the chart's price tag to the ladder's last-price row.
Under it, the prototype's controls: **Price step** (0.5 / 1 / 2.5 / 5 / 10), **Refresh** (250 ms
/ 500 ms / 1 s), **Center**, **Pause** — display settings only, none touches trading. The
prototype's "Sim depth reach" control and `SIMULATED FEED` chip are removed with the simulator.

### 1.3 Position card [C] — above the ladder, four lines

**Why:** the terminal scrolls; the one thing you must always see during a trade is the trade.

```
LIVE · BUY 25500 CE ×2 · entry ₹148.05 · now ₹163.40 · +0.58R
Stop 25,372 (₹121.40) · scale-out at +2.0R (₹201.35) · time stop 11:12
Health PHS 0.61 · DryUp 0.22 · R 0.15 · exits armed ✓
Today: 2 trades · −0.4R · daily loss used 31% of limit
```

Flat: shows `Flat` and the reason no trade is open — `arm_state` with its blocking condition
(`Waiting: ER 18/30 bars`) or the last refusal (`Last setup refused: ECS 0.66 < 0.70`). One
line that answers "why isn't it trading?", the most common question on day one.

### 1.4 Terminal [O] — bottom left, black background

A monospaced event log of **only meaningful changes**, never a running commentary.

**Every line:** `HH:MM:SS  [MODE]  CATEGORY  message` — e.g.
`10:42:07  [LIVE]  TRADE  Entered BUY 25500 CE ×2 at ₹148.05 — absorption at naked POC 25,420 (2 bars), ECS 0.76`

**Colours:** white information · cyan levels · green entries and profitable exits · amber
waiting, cancelled, refused, warnings · **red errors and halts** [O] — and the text always says
what the colour means, so nothing depends on colour alone.

**What it prints — the whole catalogue.** Anything not on this list is not printed.

| Category | Events | Source |
|---|---|---|
| SYSTEM | START, each **failed** prep step, READY, feeds connected, ARMED (with time), mode switch, STOP, AUTO_STOP | Execution §6.2B |
| LEVELS | Published level set **changed** (new zone, zone removed); a zone turning `BROKEN` or `PIERCED_NOT_BROKEN`; writers at a wall turning `SQUEEZED` (`Call writers under stress at 25,700: +31% vs their avg, covering 7%`); a persistent IV wall appearing or clearing; a trap zone `CONFIRMED` (`Trapped buyers 25,512–25,518`) or `RELEASED` | Options §4.9–4.10, Orderbook §6.7.8 |
| OPPORTUNITY | A concept reaches `CONFIRMED` at a matching level with the Context Gate passed — "Opportunity: … evaluating CE" | Execution §3.A, Orderbook §6.8 |
| DECISION | That opportunity's outcome: taken, or refused **with the failing gate and value** | Execution §6.4 |
| ORDER | Order placed / paper entry recorded · waiting for retest · retest abandoned or expired · order cancelled (chase abort, timeout) · rejected (with code) | Execution §7.1, §7.1E |
| TRADE | Entered · scale-out · stop moved · exited, each with the one-line reason from the journal (Memory §4.5B) | Execution §8–9 |
| FLOW | Big Buyers / Big Sellers tag **appears** or **grows** ≥ `TERM_BIG_ADD_PCT` (default 0.25) at a row within `CONTEXT_LEVEL_TOL_PTS` of a published level or of an open position · large print (`LARGE_PRINT` only) · probable iceberg · sweep · stacked imbalance or absorption reaching `CONFIRMED` | Orderbook §6.3, §6.8, §9 |
| ERROR (red) | Feed down or stale, auth expired, order rejected, reconciliation mismatch, desk exception, NaN halt, hard halt, `STOP_VERIFY_FAILED` — each with **component, error code, what it means, and what the system did** | SYSTEM_ARCHITECTURE §3.B.4, Orderbook §10.A |

**How it stays quiet:**
- **State changes only.** A tag or level prints when it appears or changes state, never while
  it persists. `FIRED` detector events never print — only `CONFIRMED` (Orderbook §6.8.3).
- **Location filter on flow.** Flow events print only near a published level or an open
  position, because flow in open space is not actionable (Execution §3.A.2).
- **De-duplication.** The same message within `TERM_DEDUP_SEC` (60) collapses into one line
  with a counter, `×3`.
- **Rate cap on information.** `TERM_INFO_MAX_PER_MIN` (6) for SYSTEM-info, LEVELS and FLOW.
  **TRADE, ORDER and ERROR lines are never suppressed.**
- **Filter chips:** All · Trades · Levels · Flow · Errors. Scrolling up pauses auto-scroll.

**Honest wording — a correction to the request.** The system cannot see *who* is trading.
Fyers' depth carries no participant identity, and Orderbook §6.6.4 forbids describing volume
as institutional. So the terminal never says "institutional buyers entered". It says what is
measured:

| Requested wording | Printed instead |
|---|---|
| "Institutional buyers entered Nifty futures" | `Big Buyers resting at 25,420: 1,860 lots (z 4.1)` |
| "Large buy orders identified" | `Large print: 1,950 lots bought at 25,436` (when `LARGE_PRINT`; a `VOLUME_BURST` is labelled as such) |
| "More buyers added" | `Buyers adding at 25,420: 1,240 → 1,860 lots (+50%)` |

**Templated, never an LLM** (same rule as Memory §4.5B): every line is filled from logged
values, so it is instant, free and cannot embellish. Every line is also written to
`terminal_log` in Supabase, keyed by session and mode.

### 1.5 Agent network [O] — bottom right, black, with the moving point mesh

**Nodes [O]:** one circle per desk, labelled — Orderbook · Indicators · Options · Strategies ·
Execution · Risk · Memory · IT.

**Lines [O, made accurate — C]:** the edges are the **real data-flow graph** (SYSTEM_ARCHITECTURE
§2.2), not an every-to-every mesh. A fully connected drawing would show a design the fund
deliberately does not have:

```
feeds → Orderbook → Indicators ─┐
                    Options ────┼→ Execution → Risk → broker
                    Strategies ─┘        ↓
                                 Memory (post-session)        IT watches all
```

When a desk publishes, a small light pulse travels along its outgoing edges — throttled to at
most one per edge per second, so it shows activity without flicker.

**Ring states** — from each desk's own `health` block (Orderbook §10.A.3), never inferred by
the UI:

| Ring | Meaning |
|---|---|
| **Green, blinking** [O] | Working on live market data |
| **Red, blinking** [O] | Malfunction — desk `DEGRADED` by exception, missing snapshot, or hard fault. Clicking it opens the IT Desk page at that desk |
| Amber, steady [C] | Running on a degraded path (stale input, immature data) — working, not working correctly |
| Grey, steady [C] | Idle **by design** — e.g. Memory during market hours, every desk before START |

**Why the two extra states:** Memory is idle all session by design (SYSTEM_ARCHITECTURE §2.2).
Green would claim it is working; red would raise a false alarm every day. A false red trains
the owner to ignore red, which defeats the indicator.

**Moving point mesh [O] (owner change 2026-12-02, replacing the rotating pixel orb):** a sky-blue
mesh behind the graph — about 64 points drifting in random directions, any two closer than ~70 px
joined by a line whose opacity falls with distance, so the mesh keeps re-forming.

- **Motion is tied to state, so it carries information:** full drift while TRADING, ARMED or
  ACCUMULATING; slow while READY or PREPARING; **still when stopped**; still and shifted toward red
  under a hard halt. A mesh that keeps moving while the system is stopped would be decoration that lies.
- Low opacity so circles and labels stay readable; drawn on its own canvas behind the graph.
- **Performance:** capped at `ORB_MAX_FPS` (30) and paused when the tab is hidden, so it never competes
  with the footprint chart's rendering budget (M15, M14.3). Respects the OS reduced-motion setting by
  holding the mesh still. Implementation: `web/src/agentMesh.ts`.

---

## 2. Options page [O]

**This page shows the full option chain — a deliberate, owner-requested change.** Options Desk
§10.1 forbade rendering the full chain anywhere; that rule now applies to the **Dashboard
only**. The chain lives on this separate page, so the trading screen stays uncluttered.

**Top: greek and regime boxes** [O], one row, for the **selected strike** (or ATM when flat):

`Delta · Gamma · Theta (₹/day) · Vega · IV` and, from the same desk [C]: `IV percentile ·
VRP · Expected move · PCR · Max pain · Gamma regime (UNVALIDATED until §4.4.8 resolves)`.

**Bottom: the chain table** [O] — calls left, strike centre, puts right:

`OI · ΔOI (window) · Volume · IV · Delta · Gamma · Theta · Vega · Bid · Ask · LTP ·
Spread % · Buildup` per side.

- ATM row highlighted; the selected strike outlined.
- Strikes removed by the §3 filters stay visible but **greyed, with the removal reason** on
  hover — the table shows what the desk saw, not just what it kept.
- Greeks show their source (`FEED` / `COMPUTED`) and `GREEKS_DISAGREE` where flagged.
- **Writer columns** [O] per side (Options §4.11): writer flow (`WRITING` / `COVERING` …), estimated
  writer inventory, writers' average entry premium, **stress %** (red when writers are losing,
  green when comfortable). Writer walls and the writer range are marked on the strike column.
- **IV smile panel** [O] above the table (Options §4.12): market IV per strike, the fitted smile,
  residual bars, and IV supply/demand walls labelled; `RR25`, `BF25` and `NWB` in the boxes row.
  Every value labelled *estimated*.
- Expiry selector (nearest liquid and next, §3.1).

**Update rate, stated honestly:** the chain is a polled endpoint (Options §2.4), so OI, volume
and quotes refresh every chain refresh (`CHAIN_REFRESH_SEC`: 6 s on the Fyers Standard plan, 3 s on Prime — Options §2.4); greeks are recomputed each second at live spot
(§4.4.10). A per-row "age" shows when each value last changed.

---

## 3. Trading Journal page [O]

Already specified — Memory §4.5A–4.5B, M28:

- Tabs **Live · Paper · All**, default Live; filters for mode, dates, strategy, CE/PE, session
  type, exit trigger, outcome, quadrant, late start, fill model.
- Per-mode summary cards — trades, win rate, expectancy in R with its interval, net P&L, max
  drawdown, refusals. **Never summed across modes.**
- Trade rows with mode badges; expanding a row shows its event timeline with each one-line
  reason (entry, stop moves, scale-out, exit), the ECS breakdown, and the switch position at
  entry.
- [C] A **monthly goal progress** line (Risk §6.3) at the top of the Live tab: realised P&L,
  % of target, pace, and the day-one feasibility class — live only.

---

## 4. Authentication page [O]

- **Redirect URL** registered with Fyers: `https://trade.blemai.app/fyers/callback` (PROD app);
  development uses a separate DEV app (TELEGRAM_SPEC §0.1). Fyers requires 2FA once a day, so
  this page is visited every morning; Telegram sends a reminder at 08:45 if it has not been.
- **Connect to Fyers** button [O] — starts the Fyers v3 login (redirect to Fyers, returns an
  auth code to the app, exchanged for an access token by the backend; the token never reaches
  the browser's storage).
- **Status** [O]: green tick `Connected to Fyers` · or red with a warning `Not connected —
  the app cannot trade or read market data`.
- [C] Shown with it: account id (masked), token issued at, **valid until**, and a warning from
  `AUTH_WARN_MIN` (60) before expiry. Because START step 1 requires a token valid through
  15:45 (Execution §6.2B.1.1), the page says plainly when today's token would fail START.
- [C] A disconnected state also turns the Authentication nav dot red and raises the critical
  banner on every page.

---

## 5. IT Desk page [O]

The full health picture. **The detailed Data Health panel (Orderbook §10.A) moves here from
the Dashboard**; the Dashboard keeps only the critical banner and the agent-network rings, so
the owner's "few components per screen" rule holds without hiding a fault.

| Section | Content |
|---|---|
| **Feeds** [O] | TBT depth socket · data socket · order socket · option chain poll · broker auth — 🟢 live / 🟡 slow / 🔴 down, with last message age and messages/sec |
| **Infrastructure** [O] | Backend process and uptime · Supabase connection and write latency · clock drift vs exchange · event bus drops/sec (SYSTEM_ARCHITECTURE §3.A.3) · history request budget used today · LLM calls and token spend today (`llm_call_log`) [C] |
| **Desks** [C] | One row per desk: status, last publish age, exception count, current flags — the detail behind each ring in §1.5 |
| **Data maturity** [C] | The `data_maturity` register (Indicators §7.0.2): ✖ missing first, then ⚠ immature with counts (`iv_percentile 118/252 d`) |
| **Preparation report** [C] | Today's START steps with status and duration (Execution §6.2B.1.1) |
| **Error log** [O] | Every red event with code, component, time, what the system did, and whether it cleared |

Every failure here also appears as a red terminal line and in the critical banner. This page
is where it is explained.

---

## 6. Risk & Settings page [C]

**Why a sixth page:** several owner actions in the specs have no home in the five requested
pages, and placing them on the Dashboard would crowd it.

| Section | Content | Source |
|---|---|---|
| Risk state | Daily / weekly / monthly loss used vs limit, drawdown band, active halts with type (soft/hard) and cooling period, multipliers (performance, goal, drawdown) | Risk §7 |
| Owner actions | Clear `KILL_SWITCH`; clear a hard halt (with reason, logged); set or change the monthly goal | Risk §6.1, §7.5 |
| Acknowledgements | `LIVE_TRADING_ENABLED`, `LIVE_UNCALIBRATED_ACK`, `RISK_OVERRIDE_ACK`, `AGENT_VETO_MODE` — each with a confirmation and a log entry | Execution §6.2B.7, M26 |
| Parameter proposals | Agent proposals awaiting approval; approved ones apply **next session** | FUNCTION_CATALOG §10.3 |
| Configuration | Read-only view of active constants and the config hash | Execution §6.2B.5 |
| **Telegram** [O] | Bot status (polling / `TELEGRAM_DOWN`), owner id confirmation, **Send test message**, category toggles (`TG_NOTIFY_PAPER`, `TG_NOTIFY_STOP_MOVES`), outbox backlog and last failures | TELEGRAM_SPEC §6–7 |

---

## 7. What is deliberately not in the UI

- **No order entry, stop setting or size control anywhere.** Agents and the engine trade; the
  owner controls START, STOP and the PAPER/LIVE switch (M21, M15 — no on-chart order entry).
  START and a confirmed STOP are also available on Telegram (TELEGRAM_SPEC §3); nothing else is.
- **No LLM-written live commentary.** Terminal lines and journal reasons are templates over
  logged numbers.
- **No browser `alert()` / `confirm()` dialogs.** Confirmations (LIVE switch, halt clearing)
  are in-page, so they cannot block the page while the engine runs.
- **No simulated data** in any component, including the demo feed (M11).

---

## 8. Configuration introduced

`TERM_DEDUP_SEC` (60), `TERM_INFO_MAX_PER_MIN` (6), `TERM_BIG_ADD_PCT` (0.25),
`ORB_MAX_FPS` (30), `EDGE_PULSE_MIN_SEC` (1), `AUTH_WARN_MIN` (60), and the `terminal_log`
table `(ts, session_date, mode, category, severity, message, source_ids[])`.
