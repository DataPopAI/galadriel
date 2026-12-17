-- 0030: the S/R battle engine's record (owner 2026-12-17 23:46 / 2026-12-18 01:01; engine/ind/sr_battle.py).
-- Every finalised 5-minute touch verdict at a drawn level and every BUY / SELL setup with its outcome, kept across
-- sessions so the signals can be graded on live data. Written by the archive process from sr_battle_<date>.json
-- (engine/plumbing/chain_archive.py); upserts by key, so a re-run changes nothing. Display-only analysis: nothing
-- here is an order.

CREATE TABLE galadriel.sr_battle_touches (
  touch_key     text        PRIMARY KEY,          -- <level id>@<5-minute start, minutes since midnight>
  session_date  date        NOT NULL,
  level_id      text        NOT NULL,
  candle_ts     timestamptz NOT NULL,             -- the touching 5-minute candle's start (IST)
  level         numeric     NOT NULL,
  verdict       text        NOT NULL CHECK (verdict IN ('BUYERS', 'SELLERS', 'INCONCLUSIVE')),
  buyer         numeric,                          -- 0–100
  seller        numeric,                          -- 0–100
  d             numeric,                          -- buyer − seller
  coverage      numeric,                          -- share of the evidence weight that had data
  decided_live  boolean     NOT NULL,
  groups        jsonb       NOT NULL,             -- the eight evidence groups: reading, reliability, contributions
  decision      jsonb       NOT NULL,             -- setup family, gates, status
  verdict_check jsonb       NOT NULL DEFAULT '{}'::jsonb,  -- did price follow the verdict over the next 3 candles
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON galadriel.sr_battle_touches (session_date);

CREATE TABLE galadriel.sr_battle_signals (
  signal_id     text        PRIMARY KEY,          -- <family>:<level id>:<5-minute start>
  session_date  date        NOT NULL,
  family        text        NOT NULL,
  direction     text        NOT NULL CHECK (direction IN ('BUY', 'SELL')),
  level_id      text        NOT NULL,
  candle_ts     timestamptz NOT NULL,
  entry         numeric,
  invalidation  numeric,
  target        numeric,
  rr            numeric,
  score         numeric,
  state         text        NOT NULL,             -- BUY_CONFIRMED / SELL_CONFIRMED / SIGNAL_INVALIDATED / SETUP_EXPIRED
  result        text,                             -- TARGET_REACHED / CLOSED_BEYOND_INVALIDATION / TIME
  r_multiple    numeric,                          -- the outcome in units of the planned risk (futures points)
  history       jsonb       NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON galadriel.sr_battle_signals (session_date);

SELECT galadriel.apply_access();
