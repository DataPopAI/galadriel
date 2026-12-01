-- 0010 History archive, risk-free rate, assumption register, backfill runs (BUILD_PLAN 5.1-5.4).

-- Daily candles (VIX 252 d+, index and futures closes for IV inversion and the carry rate).
CREATE TABLE galadriel.candles_daily (
  symbol        text        NOT NULL,
  trade_date    date        NOT NULL,
  instrument    text        NOT NULL CHECK (instrument IN ('FUT', 'SPOT', 'VIX', 'OPTION')),
  open          numeric     NOT NULL,
  high          numeric     NOT NULL,
  low           numeric     NOT NULL,
  close         numeric     NOT NULL,
  volume        bigint,
  oi            bigint,
  expiry        date,                          -- contract expiry for FUT / OPTION rows
  source        text        NOT NULL,          -- HISTORY_API | EXPIRED_FNO_API
  calc_version  int         NOT NULL,
  PRIMARY KEY (symbol, trade_date),
  CHECK (low <= LEAST(open, close) AND high >= GREATEST(open, close))
);
CREATE INDEX ON galadriel.candles_daily (trade_date, instrument);

-- The rate used to discount Black-76, derived from data (owner decision 2026-12-02):
-- the futures-basis carry rate r = ln(F/S)/T, median over RFR_WINDOW_SESSIONS. Recorded per day.
CREATE TABLE galadriel.risk_free_rate_daily (
  trade_date     date        PRIMARY KEY,
  carry_rate     numeric,                       -- that day's ln(F/S)/T, null when excluded
  rate           numeric     NOT NULL,          -- the rate used (trailing median)
  method         text        NOT NULL,          -- FUTURES_BASIS_MEDIAN
  window_n       int         NOT NULL,
  fut_symbol     text,
  fut_close      numeric,
  spot_close     numeric,
  t_years        numeric,
  calc_version   int         NOT NULL
);

-- Options §2.5 ASSUMPTIONS_TO_VERIFY: each item's verdict and the evidence behind it.
CREATE TABLE galadriel.assumptions (
  id          text        PRIMARY KEY,          -- 'V1' .. 'V11', 'FP_IDENTITY', 'A-…'
  statement   text        NOT NULL,
  status      text        NOT NULL CHECK (status IN ('VERIFIED', 'FALSIFIED', 'OPEN', 'RESOLVED')),
  finding     text        NOT NULL,
  evidence    jsonb       NOT NULL DEFAULT '{}',
  checked_at  timestamptz NOT NULL DEFAULT now()
);

-- Every backfill run: one-time jobs are guarded, never re-triggered silently (Indicators §8.4).
CREATE TABLE galadriel.backfill_runs (
  run_id       bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  job          text        NOT NULL,
  params       jsonb       NOT NULL,
  started_at   timestamptz NOT NULL DEFAULT now(),
  finished_at  timestamptz,
  status       text        NOT NULL CHECK (status IN ('RUNNING', 'COMPLETED', 'FAILED')),
  requests     int         NOT NULL DEFAULT 0,
  rows_written int         NOT NULL DEFAULT 0,
  note         text
);
CREATE UNIQUE INDEX backfill_one_completed_per_job ON galadriel.backfill_runs (job) WHERE status = 'COMPLETED';

SELECT galadriel.apply_access();
