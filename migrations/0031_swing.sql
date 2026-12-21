-- 0031: the swing-trading watchlist's daily store (owner 2026-12-21 13:55; tools/swing_archive.py).
-- Each watchlist stock's candles (futures and cash: 1-minute and daily), its order flow per minute from the
-- classified ticks, its order-book day summary from the 50-level TBT replay, its option-chain snapshots and its
-- liquidity grade. Written after each session from the recording and the history API; upserts by key, so a re-run
-- changes nothing. Display and analysis only: nothing here is an order.

CREATE TABLE galadriel.swing_candles (
  underlying    text        NOT NULL,             -- 'HDFCBANK'
  kind          text        NOT NULL CHECK (kind IN ('FUT', 'EQ')),
  tf            text        NOT NULL CHECK (tf IN ('1m', '1d')),
  ts            timestamptz NOT NULL,             -- bar open (IST)
  symbol        text        NOT NULL,             -- the contract or cash line the bar came from
  open          numeric     NOT NULL,
  high          numeric     NOT NULL,
  low           numeric     NOT NULL,
  close         numeric     NOT NULL,
  volume        bigint,
  oi            bigint,
  PRIMARY KEY (underlying, kind, tf, ts)
);
CREATE INDEX ON galadriel.swing_candles (underlying, tf, ts DESC);

CREATE TABLE galadriel.swing_flow_1m (
  underlying    text        NOT NULL,
  ts            timestamptz NOT NULL,             -- minute start (IST)
  session_date  date        NOT NULL,
  symbol        text        NOT NULL,             -- the future
  volume        bigint      NOT NULL,
  buy_vol       bigint      NOT NULL,             -- bought at the ask (aggressive buyers)
  sell_vol      bigint      NOT NULL,             -- sold at the bid (aggressive sellers)
  uncl_vol      bigint      NOT NULL,
  delta         bigint      NOT NULL,
  cvd           bigint      NOT NULL,             -- the session's cumulative delta at the minute's close
  cells         jsonb       NOT NULL DEFAULT '[]'::jsonb,  -- footprint: [price, sold at bid, bought at ask, unclassified]
  PRIMARY KEY (underlying, ts)
);
CREATE INDEX ON galadriel.swing_flow_1m (underlying, session_date);

CREATE TABLE galadriel.swing_ob_daily (
  underlying    text        NOT NULL,
  session_date  date        NOT NULL,
  symbol        text        NOT NULL,
  summary       jsonb       NOT NULL,             -- imbalance I1–I50 and OFI stats, absorption, stacked imbalances,
                                                  -- icebergs, big orders, pulled / cancelled, trap zones, signals
  quality       jsonb       NOT NULL DEFAULT '{}'::jsonb,  -- TBT updates, gaps, heals, classification shares
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (underlying, session_date)
);

CREATE TABLE galadriel.swing_chain (
  underlying    text        NOT NULL,
  expiry        date        NOT NULL,             -- the three monthly expiries: current, next, the month after
  ts            timestamptz NOT NULL,             -- poll time (IST), one snapshot per CHAIN_SNAPSHOT_MIN per expiry
  session_date  date        NOT NULL,
  spot          numeric,
  summary       jsonb       NOT NULL,             -- walls, PCR, max pain, ATM IV, total OI / change
  strikes       jsonb       NOT NULL,             -- per strike: CE / PE OI, OI change, IV, LTP, volume, greeks
  PRIMARY KEY (underlying, expiry, ts)
);
CREATE INDEX ON galadriel.swing_chain (underlying, session_date);

CREATE TABLE galadriel.swing_liquidity (
  underlying    text        NOT NULL,
  session_date  date        NOT NULL,
  grade         text        NOT NULL CHECK (grade IN ('HIGH', 'MEDIUM', 'LOW')),
  metrics       jsonb       NOT NULL,             -- turnover, median spread (ticks), top-5 depth value, OI, why
  PRIMARY KEY (underlying, session_date)
);

SELECT galadriel.apply_access();
