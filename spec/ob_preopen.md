## 14. Pre-open session analysis (09:00 to 09:15 IST)

### 14.1 The structural fact that shapes this entire section

**The NSE pre-open call auction runs in the equity (cash) segment. The F&O segment has no call auction and opens directly at 09:15.**

So there is no pre-open order book for the Nifty futures contract itself to analyse. What exists, and what is genuinely valuable, is the call auction in the **Nifty 50 constituent stocks** — because their auction determines the index's opening level, and the futures price off that index. Pre-open constituent data is therefore a **leading indicator of where your instrument will open**, available fifteen minutes before it does.

Corroborating evidence from the Fyers quotes documentation: `imbalance`, `mkt_imbalance`, `reference_price` and `indicative_price` are documented as Call Auction Session fields that "return 0 for symbols where CAS is not applicable." Expect zeros on the futures symbol and populated values on the constituents. **Verify this empirically before building on it** (A9, A10 below).

This section is **analysis and preparation only**. Nothing here produces an order intent. No trade is possible in F&O before 09:15, and nothing in the pre-open window may produce an order, intent or proposal — no desk except Execution has an order path. This runs as START preparation step 15 (Execution §6.2B.1.1), and only when START precedes 09:12.

### 14.2 Data acquisition
- **Source:** Fyers quotes endpoint. Its documented limit is **50 symbols per request**, which matches the Nifty 50 constituent list exactly — one call per poll covers the whole index.
- **Index weights are not available from Fyers.** Free-float index weights come from NSE's published index factsheet and must be refreshed at least monthly, and always after an index reconstitution. A stale weight set silently biases every figure below. Store weights with their effective date and refuse to compute if they are older than `WEIGHTS_MAX_AGE_DAYS` (default 45).
- **Polling schedule**, matching the auction's phases:
  | Window | Phase | Poll |
  |---|---|---|
  | 09:00–09:08 | Order entry, modification, cancellation | every `PREOPEN_POLL_SEC` (default 10 s) |
  | 09:08–09:12 | Matching and confirmation; indicative price firms | every 10 s |
  | 09:12–09:15 | Buffer; values static | once at 09:12, once at 09:14 |
- Roughly 90 calls across the window. Confirm this fits the quotes endpoint's rate limit (A2) before enabling.

### 14.3 Synthesised index open
Nifty is free-float market-cap weighted, so the opening level is reconstructible from constituent indicative prices:

```
Index_est = Index_prev_close × Σ_i [ w_i × ( P_ind_i / P_prevclose_i ) ]
```
with `w_i` the free-float weights, `Σ w_i = 1`.

```
gap_pts = Index_est − Index_prev_close
gap_pct = gap_pts / Index_prev_close
```

**Expected futures open.** Futures carry a basis over spot. Assume the previous session's basis persists — it is stable over one night absent a dividend or expiry effect:
```
basis_prev = F_prev_close − S_prev_close
F_est      = Index_est + basis_prev
```
Publish `F_est` with an explicit caveat: basis can shift overnight, and it moves sharply near expiry. Label it **estimated**, never a prediction of the opening print.

### 14.4 Breadth, concentration, and imbalance

**Weighted breadth** — is the move broad or lopsided?
```
wbreadth = Σ_i w_i · sign( P_ind_i − P_prevclose_i )        ∈ [−1, +1]
```

**Concentration** — is the gap real, or three heavyweights?
```
contrib_i   = w_i × ( P_ind_i / P_prevclose_i − 1 )
total_abs   = Σ_i | contrib_i |
top3_share  = Σ (three largest |contrib_i|) / total_abs
```
`top3_share > CONC_MAX` (default **0.60**) sets `GAP_NARROW`. A narrow gap is far more likely to fade, because it reflects stock-specific news rather than a repriced market.

**Aggregate order imbalance** from the CAS fields:
```
imb_norm_i    = tanh( imbalance_i / IMB_SCALE_i )
weighted_imb  = Σ_i w_i · imb_norm_i                        ∈ [−1, +1]
```
`IMB_SCALE_i` is calibrated per symbol by the Historical Data and Training Desk from its own pre-open history. Until calibrated, publish `weighted_imb` as `null` rather than using a shared guess — imbalance magnitudes differ by an order of magnitude between a heavyweight bank and a small-weight constituent.

Compute `mkt_imb_weighted` identically from `mkt_imbalance`. Market-order imbalance is the more aggressive signal, since those orders execute at whatever the auction settles on.

**Imbalance drift.** Track `weighted_imb` across the 09:00–09:08 polls. An imbalance that **builds** toward the close of order entry is a stronger signal than one that appears early and decays. Publish `imb_drift = weighted_imb(09:07) − weighted_imb(09:02)`.

### 14.5 Quality gates
Publish nothing from this section unless all hold:
- `participation = count(constituents with a valid indicative price) / 50 ≥ MIN_PARTICIPATION` (default **0.90**).
- Index weights within `WEIGHTS_MAX_AGE_DAYS`.
- `Index_prev_close` and every `P_prevclose_i` confirmed against the previous session's official close, not against a cached intraday value.

Failing any, emit `PREOPEN_UNRELIABLE` with the reason and publish `null` for the derived figures. A synthesised open built from 38 of 50 constituents is not a worse estimate — it is a different number.

### 14.6 Gap classification and what each implies
| `|gap_pct|` | Class | Implication to publish |
|---|---|---|
| < 0.15% | `FLAT` | Normal open; prior-session levels remain valid |
| 0.15 – 0.40% | `SMALL` | Prior levels mostly valid |
| 0.40 – 1.00% | `MODERATE` | Opening volatility elevated; widen expectations |
| 1.00 – 2.00% | `LARGE` | Prior-day levels largely void; IV likely bid |
| > 2.00% | `EXTREME` | Treat the session as unanchored until a new balance forms |

### 14.7 What the pre-open analysis does and does not predict

**Honest limits, to be stated in the output rather than discovered later:**
- **Gap direction is a weak predictor of post-open direction.** Do not publish a directional bias from it. What a gap predicts reliably is **volatility and opening-range width**, not which way the day goes.
- **Indicative price is not a commitment.** It moves until 09:08 and the final matched price can differ. Values from the 09:00–09:04 polls are especially soft.
- **A narrow gap** (`GAP_NARROW`) is substantially more likely to fade than a broad one. Publish the flag; let the Training Desk supply the measured fill statistics rather than asserting a rate here.
- **Low participation** makes everything in this section unreliable, not merely noisier.

### 14.8 Outputs and consumers
Publish once at 09:12 and again at 09:14, then freeze:
```json
{"session_date": "...", "phase": "PREOPEN_FINAL",
 "index_prev_close": 0.0, "index_est": 0.0, "gap_pts": 0.0, "gap_pct": 0.0, "gap_class": "MODERATE",
 "f_est": 0.0, "basis_prev": 0.0,
 "wbreadth": 0.0, "top3_share": 0.0, "gap_narrow": false,
 "weighted_imb": null, "mkt_imb_weighted": null, "imb_drift": null,
 "participation": 0.0, "weights_asof": "...", "flags": [],
 "top_contributors": [{"symbol": "...", "weight": 0.0, "contrib_pct": 0.0}]}
```

| Consumer | Use |
|---|---|
| **This desk** | Pre-set the ladder anchor to `F_est` so the book renders correctly on the first tick rather than re-centring during the open |
| **Indicators Desk** | A `LARGE` or `EXTREME` gap means prior-session POC, VAH, VAL and VWAP are far from price; it should mark them as low-relevance rather than deleting them |
| **Options Desk** | A large gap usually means IV is bid at the open — its `IVP` and `VRP` gates will likely block early entries, which is correct. Pre-warning lets it report that as an expected state, not a fault |
| **Execution Desk** | On `LARGE` or `EXTREME`, extend the opening blackout from 20 (`OPEN_BLACKOUT_MIN`, owner rule) to `GAP_BLACKOUT_MIN` (default 30) minutes. Arming (Execution §3.A.1a) normally lands at ~09:45 anyway, so this binds only when the ER window fills early |
| **Training Desk** | Store every pre-open snapshot with the session's realised outcome, to fit gap-fill and opening-range statistics over time |

### 14.9 Two additions worth making once this works
- **Opening-range prediction.** Regress realised first-30-minute range against `|gap_pct|`, `top3_share` and prior-day ATR. This is a Training Desk fit, consumed here.
- **Constituent-level flow carry-over.** The heaviest-weighted constituents with the largest imbalances often lead the index in the first minutes. Publishing the top five contributors by `|contrib_i|` gives the Execution Desk something to watch at the open.

