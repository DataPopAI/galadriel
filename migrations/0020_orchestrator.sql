-- 0020 Coordinated trading system (owner brief 2026-12-12): shared snapshots, agent reports, proposals with
-- their decision and risk verdict, the live position state, trading rules / memory and agent performance.
--
-- Reused, not duplicated: trade_log / trade_reasons / trade_events / decision_log (0002) now carry the agents'
-- PAPER trades and every central decision. Rows reach this database through the agents' write-ahead log
-- (engine/plumbing/wal.py): a slow or unreachable database delays the journal, never a stop.

CREATE TABLE galadriel.market_snapshots (
  snapshot_id   text        PRIMARY KEY,
  ts            timestamptz NOT NULL,
  data_ts       timestamptz,
  price         numeric,
  age_sec       numeric,
  stale         boolean     NOT NULL,
  session_date  date        NOT NULL
);
CREATE INDEX ON galadriel.market_snapshots (session_date, ts);
SELECT galadriel.make_append_only('galadriel.market_snapshots');

CREATE TABLE galadriel.agent_analysis (
  snapshot_id   text        NOT NULL REFERENCES galadriel.market_snapshots (snapshot_id),
  agent         text        NOT NULL CHECK (agent IN ('orderbook', 'options', 'indicators', 'strategies', 'memory')),
  ts            timestamptz NOT NULL,
  direction     text        CHECK (direction IN ('LONG', 'SHORT', 'NEUTRAL')),
  confidence    numeric     CHECK (confidence BETWEEN 0 AND 100),
  data_quality  text        CHECK (data_quality IN ('HIGH', 'MEDIUM', 'LOW')),
  status        text        NOT NULL CHECK (status IN ('SUCCESS', 'FAILED', 'STALE')),
  model         text,
  report        jsonb       NOT NULL,
  PRIMARY KEY (snapshot_id, agent)
);
CREATE INDEX ON galadriel.agent_analysis (agent, ts);
SELECT galadriel.make_append_only('galadriel.agent_analysis');

-- One row per central decision that named a setup (LONG / SHORT / NO_TRADE with a plan), with the risk
-- verdict and the execution request, so a trade is traceable from snapshot to order.
CREATE TABLE galadriel.trade_proposals (
  proposal_id      text        PRIMARY KEY,
  snapshot_id      text        NOT NULL REFERENCES galadriel.market_snapshots (snapshot_id),
  ts               timestamptz NOT NULL,
  session_date     date        NOT NULL,
  strategy_id      text,
  side             galadriel.option_type,
  decision         text        NOT NULL CHECK (decision IN ('LONG', 'SHORT', 'NO_TRADE')),
  consensus_score  numeric,
  decision_body    jsonb       NOT NULL,
  setup            jsonb,
  risk_verdict     text        CHECK (risk_verdict IN ('APPROVE', 'REJECT', 'REQUEST_MODIFICATION')),
  risk_body        jsonb,
  approval_id      text        UNIQUE,
  execution        jsonb,
  trade_id         text
);
CREATE INDEX ON galadriel.trade_proposals (session_date, ts);
SELECT galadriel.make_append_only('galadriel.trade_proposals');

-- The current state of each position (one row per trade, updated in place by the supervisor).
CREATE TABLE galadriel.active_positions (
  trade_id       text        PRIMARY KEY,
  mode           galadriel.trade_mode NOT NULL,
  approval_id    text,
  snapshot_id    text,
  symbol         text        NOT NULL,
  side           galadriel.option_type NOT NULL,
  strike         numeric     NOT NULL,
  lots           int         NOT NULL CHECK (lots >= 0),
  lot_size       int         NOT NULL,
  entry_price    numeric     NOT NULL,
  entry_fut      numeric,
  stop_fut       numeric,
  stop_fut0      numeric,
  t1_fut         numeric,
  t2_fut         numeric,
  state          text        NOT NULL CHECK (state IN ('OPEN', 'HOLDING', 'PROTECTING', 'PARTIAL_EXIT',
                                                       'EXIT_PENDING', 'CLOSED', 'ERROR')),
  last_action    text,
  plan           jsonb       NOT NULL,
  opened_at      timestamptz NOT NULL,
  updated_at     timestamptz NOT NULL,
  closed_at      timestamptz,
  exit_reason    text,
  realized_pnl   numeric
);
CREATE INDEX ON galadriel.active_positions (state);

-- Permanent trading rules (the risk numbers themselves live in config/constants.yaml; these are the rules as
-- the agents read them).
CREATE TABLE galadriel.trading_rules (
  rule_id     int         GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  rule        text        NOT NULL UNIQUE,
  source      text        NOT NULL,
  active      boolean     NOT NULL DEFAULT true,
  created_at  timestamptz NOT NULL DEFAULT now()
);
INSERT INTO galadriel.trading_rules (rule, source) VALUES
  ('Buy options only (long CE / long PE); PAPER until the owner switches to LIVE', 'owner 2026-12-04'),
  ('At most 6 trades a day; no new position once the day''s loss reaches risk.DAILY_LOSS_PCT of capital', 'owner 2026-12-12'),
  ('A change in one agent''s opinion never closes a position: only the approved plan''s exits and hard risk limits do', 'owner 2026-12-12'),
  ('Stops are on the index, only tighten, move to breakeven at +1R; half at T1, the rest trails', 'owner 2026-12-07 / 2026-12-12'),
  ('Reversals only at a major anchor; traps happen at every price', 'owner 2026-12-07'),
  ('Risk approval before every entry; no limit is ever bypassed', 'owner 2026-12-12');

CREATE TABLE galadriel.trading_memory (
  memory_id    bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  created_at   timestamptz NOT NULL DEFAULT now(),
  kind         text        NOT NULL CHECK (kind IN ('LESSON', 'TRADE_OUTCOME', 'MISTAKE', 'PATTERN', 'RULE_NOTE')),
  strategy_id  text,
  text         text        NOT NULL,
  source       text        NOT NULL,
  relevance    text        NOT NULL DEFAULT 'LOW' CHECK (relevance IN ('HIGH', 'MEDIUM', 'LOW')),
  trade_id     text,
  body         jsonb,
  active       boolean     NOT NULL DEFAULT true
);
CREATE INDEX ON galadriel.trading_memory (strategy_id, created_at);

-- Each agent's call on each closed trade: accuracy, false signals, MAE / MFE are computed from these rows.
CREATE TABLE galadriel.agent_performance (
  trade_id     text        NOT NULL,
  agent        text        NOT NULL,
  ts           timestamptz NOT NULL,
  direction    text,
  confidence   numeric,
  trade_side   galadriel.option_type NOT NULL,
  agreed       boolean,
  outcome_r    numeric,
  net_pnl      numeric,
  mae_pts      numeric,
  mfe_pts      numeric,
  held_min     numeric,
  exit_reason  text,
  PRIMARY KEY (trade_id, agent)
);
SELECT galadriel.make_append_only('galadriel.agent_performance');

CREATE VIEW galadriel.agent_performance_summary AS
SELECT agent,
       count(*)                                              AS trades,
       count(*) FILTER (WHERE agreed AND outcome_r > 0)      AS agreed_and_won,
       count(*) FILTER (WHERE agreed AND outcome_r <= 0)     AS agreed_and_lost,
       count(*) FILTER (WHERE agreed = false AND outcome_r <= 0) AS dissented_and_lost,
       round(avg(outcome_r) FILTER (WHERE agreed), 3)        AS mean_r_when_agreed,
       round(avg(mae_pts), 1)                                AS mean_mae_pts,
       round(avg(mfe_pts), 1)                                AS mean_mfe_pts
FROM galadriel.agent_performance GROUP BY agent;

SELECT galadriel.apply_access();
