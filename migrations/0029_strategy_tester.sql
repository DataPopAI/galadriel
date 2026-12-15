-- Strategy tester (owner 2026-12-15 07:46): paper trading until 2027-04-15, then keep / eliminate per strategy.
-- * strategy_ledger_trades — the per-strategy paper ledgers (agents/strategy_ledgers.py): every signal each strategy
--   fires, paper traded independently on live bid / ask (one position per strategy at a time, never a real order).
--   OPEN rows at entry, CLOSE rows at exit; event_key makes a replayed WAL row idempotent.
-- * options_call_scores — the Options desk's directional call, one row a minute, scored against the futures move
--   15 and 30 minutes later (agents/options_score.py).
-- * edge_lab_runs — one row per strategy per nightly edge-lab run (tools/edge_lab.py): the option-cost-aware history
--   test. A research table: the lab never writes any trading table.

CREATE TABLE galadriel.strategy_ledger_trades (
  event_key         text        PRIMARY KEY,
  ts                timestamptz NOT NULL,
  session_date      date        NOT NULL,
  kind              text        NOT NULL CHECK (kind IN ('OPEN', 'CLOSE')),
  trade_id          text        NOT NULL,
  strategy          text        NOT NULL,
  side              text,
  symbol            text,
  entry_premium     numeric,
  exit_premium      numeric,
  net_pnl           numeric,
  exit_reason       text,
  options_agreed    boolean,
  gates             jsonb,                       -- the system gate(s) the strategy fired through (["ROUTER: …"])
  detail            jsonb       NOT NULL
);
CREATE INDEX ON galadriel.strategy_ledger_trades (strategy, kind, ts);
CREATE INDEX ON galadriel.strategy_ledger_trades (session_date);
SELECT galadriel.make_append_only('galadriel.strategy_ledger_trades');

CREATE TABLE galadriel.options_call_scores (
  event_key         text        PRIMARY KEY,
  ts                timestamptz NOT NULL,
  session_date      date        NOT NULL,
  call              text        NOT NULL,        -- BULLISH | BEARISH | NEUTRAL (the Options desk's direction)
  confidence        numeric,
  signed            numeric,                     -- +conf bullish / −conf bearish / 0
  fut               numeric     NOT NULL,
  fut_15            numeric,
  fut_30            numeric,
  ret_15_pts        numeric,
  ret_30_pts        numeric,
  hit_15            boolean,                     -- null for a NEUTRAL call or a missing price
  hit_30            boolean,
  features          jsonb       NOT NULL         -- the chain readings behind the call (PCR, NWB, buildup, MRTIE options)
);
CREATE INDEX ON galadriel.options_call_scores (session_date, ts);
SELECT galadriel.make_append_only('galadriel.options_call_scores');

CREATE TABLE galadriel.edge_lab_runs (
  run_key           text        PRIMARY KEY,     -- <run id>:<strategy>
  run_id            text        NOT NULL,
  ts                timestamptz NOT NULL,
  strategy          text        NOT NULL,
  data_from         date,
  data_to           date,
  status            text        NOT NULL CHECK (status IN ('OK', 'NO_TRADES', 'ERROR', 'SKIPPED')),
  n_trades          integer,
  summary           jsonb       NOT NULL,
  error             text
);
CREATE INDEX ON galadriel.edge_lab_runs (strategy, ts DESC);
SELECT galadriel.make_append_only('galadriel.edge_lab_runs');
SELECT galadriel.apply_access();
