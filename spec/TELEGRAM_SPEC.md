# Telegram channel — owner controls and trade notifications

**Owner request (2026-11-28):** "Integrate telegram api in our trading system for start stop
and other trade related updates (trade entered, exited, reasoning for both, profit and loss
update at end of trade)." This file is the single specification for that channel. It is a
second **display and control surface** beside the web app (UI_SPEC), with exactly the same
priority as the web app: **P3 display, never in the engine's path** (SYSTEM_ARCHITECTURE §3.C).

**No code now.** Built per MASTER_PROMPT_NOTES M34, with the tests in §9.

---

## 0. Hosting context this channel assumes

| Item | Value | Why |
|---|---|---|
| Domain | **`blemai.app`** (owner's) | `.app` is on the browser HSTS preload list, so every page **must** be HTTPS — which the web app needs anyway |
| App host | **`https://trade.blemai.app`** — an A-record to the Hostinger KVM VPS in **Mumbai** | One subdomain for the dashboard, the Fyers callback and nothing else; the apex `blemai.app` stays free |
| Fyers redirect URL | **`https://trade.blemai.app/fyers/callback`** | Must match the code byte for byte (path, trailing slash, scheme) |
| Fyers primary IP | **The VPS's dedicated IPv4**, read from Hostinger hPanel after purchase | SEBI/NSE rule from 1 Apr 2026: API orders only from a registered, unique static IP. A home or `127.0.0.1` address is never valid |
| Fyers secondary IP | Blank for now | Optional |
| Fyers webhook (postback) | **Not added at first.** May be added later as `https://trade.blemai.app/fyers/postback` | Execution §7.1D: order WebSocket + GET order book are authoritative; postbacks only add speed |
| Telegram | **Long polling** (`getUpdates`), outbound HTTPS only | §2 |
| Dashboard access | Login required (owner account), HTTPS only | The dashboard is on the public internet once hosted |

**Development order** (owner-agreed): buy VPS → DNS → register the Fyers app with the VPS IP
and the redirect URL above → build on localhost (market data and PAPER work from any IP; the
Fyers login on localhost uses a dev redirect, §0.1) → deploy to the VPS → PAPER on the VPS →
LIVE.

### 0.1 Two Fyers apps, so localhost development never touches the live app

Fyers allows one redirect URL per app. Register **`GALADRIEL_DEV`** (redirect
`http://127.0.0.1:5000/fyers/callback`, or the Fyers-hosted page
`https://trade.fyers.in/api-login/redirect-uri/index.html` with the code pasted manually if
the local redirect loops) for development, and **`GALADRIEL_PROD`** (VPS IP, the
`trade.blemai.app` callback) for the server. **Orders are only ever sent by PROD from the
VPS.** The DEV app needs a primary IP to be created; enter the VPS IP there as well — the
DEV app never places an order, and data calls are not IP-restricted. Config key
`FYERS_APP_PROFILE = DEV | PROD`; `send_order()` refuses to run under `DEV` regardless of
mode (a second guard beside Execution §6.2B.7).

---

## 1. What the channel is — and what it is not

| It IS | It is NOT |
|---|---|
| A way to press **START** and **STOP** from the phone | A way to switch **PAPER/LIVE**, clear the **kill switch**, clear a **hard halt**, or set any **acknowledgement** — those stay on the web app, which has the in-page confirmation dialogs (Execution §6.2B.7.3, UI_SPEC §6) |
| A push of **session events, trade entries, exits, the reason for each, and the P&L of each closed trade**, plus **errors** and an **end-of-day summary** | A way around "no trading without the dashboard open" — a Telegram START prepares the session; entries still need `dashboard_present` (Execution §6.2B.6) |
| **Templated** text from logged values (Memory §4.5B, UI_SPEC §1.4) | LLM-written commentary — never, same rule as the terminal and journal |
| Best-effort and **asynchronous** | Something the engine waits on. A Telegram outage changes no decision |

**The security reasoning.** Anyone who gained control of the owner's Telegram account could
at most (a) press STOP — which only reduces risk — or (b) press START — which prepares the
session but cannot arm entries without the dashboard heartbeat, and cannot make a trade LIVE
without the dashboard's own confirmation. **No Telegram command can increase risk.** That is
the design rule for every future command: if it can increase risk, it does not belong here.

---

## 2. Transport — long polling, not webhooks

```
TG_TRANSPORT = LONG_POLL
    getUpdates(offset, timeout = TG_POLL_TIMEOUT_SEC 30, allowed_updates = ["message", "callback_query"])
    outbound HTTPS only — no inbound port, no public endpoint, no certificate handling
```

**Why long polling.** Identical on localhost and on the VPS, so the channel is tested in
development exactly as it runs in production. It opens no inbound endpoint to the internet,
which removes a whole attack surface (forged updates, scanning). A webhook would need HTTPS
on one of the four ports Telegram allows (443, 80, 88, 8443), a certificate whose CN matches
the domain exactly, and a secret path or `secret_token` to authenticate Telegram — all
achievable on `trade.blemai.app`, none needed. The latency difference (≤ 1 s) is irrelevant
for a notification channel.

`TG_TRANSPORT = WEBHOOK` is reserved: if ever enabled, the URL is
`https://trade.blemai.app/tg/<random path>` with `secret_token` verified on every request.

**Startup:** `getMe` (token valid), `deleteWebhook` (a leftover webhook silently stops
`getUpdates`), `setMyCommands` (the §3 menu). Failure of any → `TELEGRAM_DOWN` (amber on the
IT Desk page), trading unaffected.

---

## 3. Commands — owner only

**Authorisation, checked on every update before anything else:**

```
accept only if  update.from.id == TELEGRAM_OWNER_USER_ID
           and  update.chat.id == TELEGRAM_OWNER_CHAT_ID
           and  chat.type == "private"
otherwise: no reply at all (a reply confirms the bot is live), log TG_UNAUTHORISED
           {from.id, username, text[:64]} rate-limited to 1 row/min per sender
```

Set in BotFather: **Allow Groups = off** (`/setjoingroups`), so the bot cannot be added to a
group where others could see trade data.

| Command | Does | Confirmation | Calls |
|---|---|---|---|
| `/start` | START — prepare today's session | **None** (cannot increase risk; entries still need the dashboard) | `session_control(START, source=TELEGRAM)` — the same function as the dashboard button |
| `/stop` | **Manual STOP**: no new entries, flatten every position, cancel every order, verify flat, latch `KILL_SWITCH` | **Inline button** `Confirm STOP — flatten all` valid `TG_STOP_CONFIRM_SEC` (30). Expired → nothing happens | `session_control(STOP, reason=MANUAL, source=TELEGRAM)` — handled as **P0** |
| `/status` | Readiness rung, mode (switch and effective), `arm_state` with the blocking condition named, open groups, today's realised P&L per mode | — | read-only |
| `/position` | Each open group: strike, lots, entry, current premium, open R, stop (underlying and premium), runner trail if active, time in trade | — | read-only |
| `/pnl` | Today's trades and P&L, **LIVE and PAPER separately, never summed** | — | `journal_query()` |
| `/update` | **Owner rule 2026-12-02.** Engine state, positions, today's P&L per mode (never summed), the latest trade opportunities identified, the eligible strategies and today's scheduled events | — | read-only |
| `/help` | The list above | — | — |

**Plain words work too (owner rule 2026-12-02).** `Start`, `Stop`, `Update`, `Status`, `Position`,
`PnL` and `Help` — any case, with or without the slash — route to the same handlers. `Stop` still needs
the inline confirmation button.

**`/stop` is the one command that must be reliable.** Two taps (command, then the button)
prevent a pocket-tap from flattening a winning position; 30 s keeps it fast. After the
button: reply `STOP received 10:42:07 — flattening`, then the STOP completion message from §4
(`STOP complete — flat verified` or the red `STOP_VERIFY_FAILED`). **If the bot is down, STOP
on the dashboard still works** — Telegram is an extra control, never the only one.

**What the engine reads.** SYSTEM_ARCHITECTURE §3.C.3 listed the only things the engine
reads from the UI: START, STOP, the PAPER/LIVE switch, owner acknowledgements, and the
heartbeat. **Telegram adds no new kind of input** — `/start` and `/stop` enter the engine
through the same command queue as the dashboard buttons, tagged `source: TELEGRAM`, and
appear in `session_control` logs and the terminal (`SYSTEM  START (Telegram)`).

**A Telegram START does not satisfy the dashboard rule.** The heartbeat comes only from the
web app shell (Execution §6.2B.6). So the READY message says so when true:
`READY 08:52 — open the dashboard to allow entries (not open now)`.

---

## 4. Notifications — the catalogue

**Every message starts with the mode tag**, so nothing paper can be mistaken for real:
`🟢 LIVE` or `📝 PAPER — no order placed`. Times are IST. Numbers are the same logged values
the journal holds (Memory §4.5B) — the Telegram text and the journal can never disagree.

| Category | Sent on | Default |
|---|---|---|
| **SESSION** | START received (with source) · START refused or a **blocking** prep step failed (named) · READY (with `prepare_ready_at`, immature features listed, dashboard state) · LATE_START · ARMED (`effective_arm_time`) · mode switch (made on the dashboard) · STOP complete · AUTO_STOP (15:45) | On |
| **ENTRY** | A new trade group opened — LIVE fill or PAPER entry recorded | On |
| **SCALE_OUT** | Half the lots closed at `SCALE_OUT_R` (2.0R) — it is a partial exit with realised P&L | On |
| **STOP_MOVE** | Stop halved, runner trail moved | **Off** (`TG_NOTIFY_STOP_MOVES = false`) — they are in the journal and terminal; on the phone they are noise |
| **EXIT** | Group closed — with the full P&L block (§4.2) | On |
| **ERROR** | Every red terminal event (UI_SPEC §1.4 ERROR row): feed down, auth expired, order rejected, reconciliation mismatch, desk exception, NaN halt, hard halt, `RATE_LIMIT_HIT`, `HARD_FLAT_BREACH`, `STOP_VERIFY_FAILED`, `BROKER_LOST_WITH_POSITION` | On, **never suppressed**; identical repeats within `TG_ERROR_DEDUP_SEC` (300) collapse into one with a count |
| **AUTH** | `08:45` if today's Fyers token is missing: "Fyers login needed before START — https://trade.blemai.app/auth". Fyers requires 2FA once a day, and START step 1 needs today's token | On |
| **DAILY** | End-of-day summary after AUTO_STOP (§4.3) | On |
| **OPPORTUNITY** | **Owner rule 2026-12-02** (supersedes "not sent"): each new trade opportunity the trigger layer identifies — strategy, direction, relation, level, price, why, and whether it became a trade or which gate refused it. One message per strategy and direction per `TG_OPPORTUNITY_DEDUP_MIN` (15) | On (`TG_NOTIFY_OPPORTUNITIES`) |
| **UPDATE** | **Owner rule 2026-12-02:** an unprompted session update every `TG_UPDATE_EVERY_MIN` (30) while the engine runs — same content as `/update` | On |
| **EVENT** | **Owner rule 2026-12-02:** at `TG_EVENT_ALERT_TIME` (08:40) on a day with a scheduled event in `opt.EVENT_CALENDAR` — each event's window, how it changes decisions (IV_CRUSH_RISK on holds that overlap it, blocked while IVP > 60 or unknown; jump strategy blocked within 15 min), and what the system will do (the no-entry window, normal trading after it) | On |
| **Flow / levels / individual refusals** | — | **Not sent.** They stay in the terminal and `decision_log` |

`TG_NOTIFY_PAPER` (default **true**) — while the fund runs PAPER, the owner sees exactly what
LIVE would look like. Set false later to receive LIVE only.

### 4.1 Entry message — what was taken and why

```
🟢 LIVE · ENTRY · 10:42:07
BUY 25500 CE (02-Dec) × 2 lots (130 qty) @ ₹148.05
Strategy: conf_absorption_at_naked_poc (AGAINST the auction)
Why: Absorption at naked POC 25,420 confirmed over 2 bars; auction IMBALANCE_DOWN,
     price 2.3σ below VWAP; ECS 0.76 (min 0.70), EV +0.41R.
Stop: Nifty 25,372 → premium ₹121.40 · Risk 1R = ₹26.65/unit = ₹3,464.50
Scale-out at 2R: ₹201.35 · Time stop 40 min
```

**The "Why" line is the journal's ENTRY short description, verbatim** (Memory §4.5B), plus the
strategy and its `auction_relation`. A PAPER entry adds `(paper fill, PAPER_V1)`.

### 4.2 Exit message — why it closed, and the P&L of the trade

```
🟢 LIVE · EXIT · 11:31:44 · held 49 min
SOLD 25500 CE × 1 lot @ ₹228.00
Why: Runner trail hit — 1-min close 25,566 below trail 25,570 (k 2.5 at +4R open).

Trade result (both lots)
  Lot 1  scale-out 11:06  ₹201.35   +2.0R   +₹3,464.50
  Lot 2  exit      11:31  ₹228.00   +3.0R   +₹5,196.75
  Gross                              +2.5R   +₹8,661.25
  Costs (brokerage, STT, exch., GST, stamp, SEBI)  −₹146.20
  Net                                         +₹8,515.05
  Slippage vs decision price: −₹6.50 · MFE +3.4R · MAE −0.3R
Today LIVE: 2 trades · net +₹7,904.30   (PAPER reported separately)
```

**Exit "Why"** is the journal's EXIT short description: the §9.2 trigger by name and the
values that fired it — e.g. `Reversal: stacked sell imbalance + CVD divergence, R 0.65`,
`Theta test: dP/dt −0.031/min for 3 min`, `Structural stop: Nifty closed 25,368 < 25,372`,
`Hard flat 15:23`. **R is on the group's initial risk; gross is per lot then summed; costs use
the Options §9.5 model in PAPER and the broker's contract-note figures in LIVE once
available** (marked `est.` until reconciled). MFE/MAE come from the stored premium path.

A losing trade uses the same block — the reason is the stop or exit trigger, never softened.

### 4.3 End-of-day summary

```
📊 DAILY · Sat 28-Nov · AUTO_STOP 15:45
LIVE   3 trades · 2 won · net +₹7,904.30 · +1.9R · max DD −₹1,120
PAPER  5 trades · 2 won · net +₹2,215.00 · +0.6R
Best: conf_absorption_at_naked_poc +2.5R · Worst: tf_trend_pullback −1.0R
Refused today: 14 (top gate: Context Gate — open space ×6)
Loss limit used: 0% day · 12% week · Halts: none
Journal: https://trade.blemai.app/journal?date=2026-11-28
```

**LIVE and PAPER are never added together** (Memory §4.5A).

### 4.4 Error message

```
🔴 LIVE · ERROR · 13:05:12
BROKER_LOST_WITH_POSITION — order socket down 60 s, 1 open group (25500 CE ×1).
System: reconnecting (attempt 3/5); broker backstop stop live at ₹121.40.
Action needed: check the VPS / Fyers status.
```

Component, code, what it means, what the system did — the UI_SPEC §1.4 rule. This is the
"page a human" channel that Execution §17 item 7 left open: **`BROKER_LOST_WITH_POSITION`,
`STOP_VERIFY_FAILED` and `HARD_FLAT_BREACH` are sent with notification sound on**; every other
message is sent with `disable_notification` per `TG_SILENT_CATEGORIES` (default: SESSION,
DAILY).

---

## 5. Delivery — the outbox

```
engine → bus event (trade_events, terminal_log ERROR/SYSTEM rows)
       → telegram_notifier (in the UI gateway process, P3)
       → telegram_outbox row  (Postgres, durable)  → sender loop → Bot API sendMessage
```

| Rule | Value |
|---|---|
| Process | **UI gateway**, never the engine (SYSTEM_ARCHITECTURE §3.C.2). A dead gateway costs notifications, never a decision |
| Durability | Every message is a `telegram_outbox` row before sending: `{id, category, priority, mode, text, created_ts, sent_ts, attempts, telegram_message_id}`. Sent on restart if unsent |
| Pace | One chat, so ≤ 1 message/second: `TG_MIN_INTERVAL_MS` 1100. Telegram may allow short bursts and then answers 429 |
| Priority | ERROR › EXIT › ENTRY › SCALE_OUT › OPPORTUNITY › SESSION › EVENT › AUTH › UPDATE › DAILY |
| 429 | Wait `parameters.retry_after` exactly, then resend. Never parallel retries |
| Other failures | Backoff 2, 4, 8 … max 60 s; after `TG_MAX_ATTEMPTS` (20) mark `FAILED`, raise `TELEGRAM_DOWN` (amber, IT Desk page) |
| Late messages | Sent with a header `⏱ delayed — event at 10:42:07` when sent > `TG_LATE_SEC` (60) after the event, so a late "entered" is never read as current |
| Length | Messages over 4,096 characters are split at line boundaries (only the daily summary can approach it) |
| Formatting | Plain text plus Telegram `HTML` parse mode for bold only; every value escaped. No Markdown (reserved characters in prices and symbols break it) |
| Token | `TELEGRAM_BOT_TOKEN` in the VPS secret store (env file outside the repo, mode 600). Never in Supabase, logs, the repo or the browser. If leaked: revoke in BotFather, issue a new one |

**The outbox does not drop trading messages.** ENTRY, SCALE_OUT, EXIT and ERROR are retried
until sent or `FAILED`; only identical ERROR repeats are coalesced. SESSION and DAILY may be
superseded (a newer readiness message replaces an unsent older one).

---

## 6. Owner setup (one time)

1. In Telegram, message **@BotFather** → `/newbot` → name `Galadriel` → username ending in
   `bot` (e.g. `blemai_galadriel_bot`). Copy the token into the VPS secret store.
2. BotFather `/setjoingroups` → **Disable**. `/setprivacy` → Enable.
3. Open the bot, send `/start` once. The setup screen on Risk & Settings shows the last
   unauthorised sender's `from.id` and `chat.id`; the owner confirms them as
   `TELEGRAM_OWNER_USER_ID` and `TELEGRAM_OWNER_CHAT_ID` (one click, logged). Until confirmed,
   the bot answers nothing.
4. Settings shows a **Send test message** button and the category toggles.

---

## 7. Configuration constants

`TELEGRAM_ENABLED` (true), `TELEGRAM_BOT_TOKEN` (secret), `TELEGRAM_OWNER_USER_ID`,
`TELEGRAM_OWNER_CHAT_ID`, `TG_TRANSPORT` (**LONG_POLL**), `TG_POLL_TIMEOUT_SEC` (30),
`TG_STOP_CONFIRM_SEC` (30), `TG_MIN_INTERVAL_MS` (1100), `TG_MAX_ATTEMPTS` (20), `TG_LATE_SEC`
(60), `TG_ERROR_DEDUP_SEC` (300), `TG_NOTIFY_PAPER` (true), `TG_NOTIFY_STOP_MOVES` (false),
`TG_SILENT_CATEGORIES` ([SESSION, DAILY]), `TG_AUTH_REMINDER_TIME` (08:45), `TG_EVENT_ALERT_TIME`
(08:40), `TG_NOTIFY_OPPORTUNITIES` (true), `TG_OPPORTUNITY_DEDUP_MIN` (15), `TG_UPDATE_EVERY_MIN` (30),
`TG_DAILY_SUMMARY_AFTER` (AUTO_STOP), `APP_BASE_URL` (`https://trade.blemai.app`),
`FYERS_REDIRECT_URL` (`https://trade.blemai.app/fyers/callback`), `FYERS_APP_PROFILE`
(DEV | PROD).

Tables: `telegram_outbox`, `telegram_command_log` (`{ts, from_id, command, accepted, result}`).

---

## 8. Functions (FUNCTION_CATALOG §5.10)

| Function | Computes | Tier · cadence |
|---|---|---|
| `tg_poll()` | `getUpdates` long poll; owner check first | gateway, continuous |
| `tg_authorise(update)` | user id + chat id + private chat, else silent drop and log | gateway, EVENT |
| `tg_command(cmd)` | Routes `/start`, `/stop` (with confirm), read-only commands | gateway, EVENT |
| `tg_render(event)` | Template → text, from logged values only; mode tag first | gateway, EVENT |
| `tg_outbox_send()` | Priority queue, ≤ 1/s, 429-aware, durable, delayed header | gateway, continuous |
| `tg_daily_summary()` | Per-mode totals, never summed | gateway, after AUTO_STOP |

---

## 9. Acceptance tests

1. **Stranger ignored:** a message from any other user id gets no reply and one `TG_UNAUTHORISED` row.
2. **STOP needs the button:** `/stop` alone flattens nothing; pressing the button within 30 s runs manual STOP with `source: TELEGRAM`; pressing after 31 s does nothing and says it expired.
3. **START cannot arm without the dashboard:** `/start` with the web app closed reaches READY and the READY message says entries need the dashboard; no entry occurs.
4. **No risk-increasing command exists:** there is no handler for mode switch, kill-switch clear, halt clear, acknowledgements or parameters; a test enumerates handlers and fails on any addition not in §3.
5. **Engine independence:** with Telegram unreachable for a whole session, every decision, order and journal row is identical to a run with Telegram up (replay comparison).
6. **Nothing lost:** kill the gateway after an ENTRY event is written; on restart the ENTRY is sent with the `⏱ delayed` header.
7. **Rate:** 12 events in one second produce 12 messages over ≥ 12 s, ERROR first; a forced 429 with `retry_after 5` delays the next send by 5 s.
8. **Text equals journal:** the "Why" lines of ENTRY and EXIT are byte-identical to the `trade_events` short descriptions.
9. **Modes never summed:** a day with LIVE and PAPER trades produces two totals and no combined figure.
10. **P&L arithmetic** (golden): 2 lots, entry ₹148.05, stop ₹121.40, scale-out ₹201.35, exit ₹228.00, lot 65 → +₹3,464.50 and +₹5,196.75, gross +₹8,661.25, +2.5R on the group.
11. **PAPER label:** every PAPER message starts with `📝 PAPER — no order placed`.
12. **DEV cannot trade:** with `FYERS_APP_PROFILE = DEV`, `send_order()` refuses in LIVE mode.
