-- 0004 Market archive (BUILD_PLAN 2.4; Indicators §8; Options §2.6; Memory §10.B).
--
-- Each archived row carries calc_version, and where the instrument has one, lot_size and
-- session_type, so a later formula or contract change never silently mixes with old rows.

-- 1-minute candles for futures, spot and VIX (and option contracts pulled for IV backfill).
CREATE TABLE galadriel.candles_1m (
  symbol        text        NOT NULL,
  ts            timestamptz NOT NULL,          -- bar open, exchange time
  instrument    text        NOT NULL CHECK (instrument IN ('FUT', 'SPOT', 'VIX', 'OPTION')),
  session_date  date        NOT NULL,
  session_type  text        NOT NULL,
  open          numeric     NOT NULL,
  high          numeric     NOT NULL,
  low           numeric     NOT NULL,
  close         numeric     NOT NULL,
  volume        bigint,
  oi            bigint,
  lot_size      int,
  source        text        NOT NULL,          -- HISTORY_API | LIVE_FEED
  calc_version  int         NOT NULL,
  PRIMARY KEY (symbol, ts),
  CHECK (low <= LEAST(open, close) AND high >= GREATEST(open, close))
);
CREATE INDEX ON galadriel.candles_1m (session_date, instrument);

-- Footprint grid per 1-minute bar at PROFILE_TICK (Orderbook §6.5.1).
CREATE TABLE galadriel.footprint_1m (
  symbol            text        NOT NULL,
  bar_ts            timestamptz NOT NULL,
  price             numeric     NOT NULL,      -- bucket floor
  buy_vol           bigint      NOT NULL DEFAULT 0,
  sell_vol          bigint      NOT NULL DEFAULT 0,
  unclassified_vol  bigint      NOT NULL DEFAULT 0,
  trades            int         NOT NULL DEFAULT 0,
  session_date      date        NOT NULL,
  session_type      text        NOT NULL,
  lot_size          int         NOT NULL,
  calc_version      int         NOT NULL,
  PRIMARY KEY (symbol, bar_ts, price)
);
CREATE INDEX ON galadriel.footprint_1m (session_date);

-- Native-tick cells at each bar's extremes, for unfinished auctions (Orderbook §6.5.3a).
CREATE TABLE galadriel.extreme_tick_cells (
  symbol        text        NOT NULL,
  bar_ts        timestamptz NOT NULL,
  side          text        NOT NULL CHECK (side IN ('HIGH', 'LOW')),
  price         numeric     NOT NULL,
  buy_vol       bigint      NOT NULL DEFAULT 0,
  sell_vol      bigint      NOT NULL DEFAULT 0,
  session_date  date        NOT NULL,
  calc_version  int         NOT NULL,
  PRIMARY KEY (symbol, bar_ts, side, price)
);

-- Option-chain snapshots, every refresh, forward from day one (Options §2.6).
CREATE TABLE galadriel.option_chain_snapshots (
  snapshot_ts     timestamptz NOT NULL,
  expiry          date        NOT NULL,
  strike          numeric     NOT NULL,
  option_type     galadriel.option_type NOT NULL,
  ltp             numeric,
  bid             numeric,
  ask             numeric,
  bid_qty         bigint,
  ask_qty         bigint,
  volume          bigint,
  oi              bigint,
  oi_change       bigint,
  iv              numeric,
  delta           numeric,
  gamma           numeric,
  theta           numeric,
  vega            numeric,
  underlying_ref  numeric,                      -- chosen per expiry (Options §2.3A)
  fp              numeric,
  spot            numeric,
  basis           numeric,
  session_date    date        NOT NULL,
  lot_size        int         NOT NULL,
  calc_version    int         NOT NULL,
  PRIMARY KEY (snapshot_ts, expiry, strike, option_type)
);
CREATE INDEX ON galadriel.option_chain_snapshots (session_date, expiry);

-- IV history: 756 days of daily ATM IV; 252 days of ATM +/-5 strikes (Options §2.6).
CREATE TABLE galadriel.iv_history_atm (
  trade_date      date        PRIMARY KEY,
  expiry          date        NOT NULL,
  atm_strike      numeric     NOT NULL,
  ce_iv           numeric,
  pe_iv           numeric,
  atm_iv          numeric     NOT NULL,         -- CE/PE averaged
  fut_close       numeric     NOT NULL,
  risk_free_rate  numeric     NOT NULL,         -- recorded, per the inversion caveats
  source          text        NOT NULL,         -- BS_INVERSION | EXPIRED_CONTRACTS_API | LIVE
  calc_version    int         NOT NULL
);

CREATE TABLE galadriel.iv_history_strikes (
  trade_date      date        NOT NULL,
  expiry          date        NOT NULL,
  strike          numeric     NOT NULL,
  option_type     galadriel.option_type NOT NULL,
  atm_offset      int         NOT NULL CHECK (atm_offset BETWEEN -5 AND 5),
  close           numeric,
  iv              numeric,
  risk_free_rate  numeric     NOT NULL,
  calc_version    int         NOT NULL,
  PRIMARY KEY (trade_date, strike, option_type)
);

-- Indicators Desk storage (Indicators §8.2).
CREATE TABLE galadriel.session_indicators (
  symbol         text        NOT NULL,
  session_date   date        NOT NULL,
  session_type   text        NOT NULL,
  vwap           numeric,
  vwap_stddev    numeric,
  band_edges     jsonb,
  poc            numeric,
  poc_strength   numeric,
  vah            numeric,
  val            numeric,
  shape          text,
  high           numeric,
  low            numeric,
  close          numeric,
  total_volume   bigint,
  tier           text,                          -- PRINTS | CANDLE | MIXED
  lot_size       int,
  calc_version   int         NOT NULL,
  input_hash     text        NOT NULL,
  computed_at    timestamptz NOT NULL,
  PRIMARY KEY (symbol, session_date)
);

CREATE TABLE galadriel.profile_buckets (   -- pruned beyond BUCKET_RETENTION_SESSIONS
  symbol        text        NOT NULL,
  session_date  date        NOT NULL,
  price_low     numeric     NOT NULL,
  buy_vol       bigint      NOT NULL DEFAULT 0,
  sell_vol      bigint      NOT NULL DEFAULT 0,
  calc_version  int         NOT NULL,
  PRIMARY KEY (symbol, session_date, price_low)
);

CREATE TABLE galadriel.naked_pocs (
  symbol          text        NOT NULL,
  origin_date     date        NOT NULL,
  price           numeric     NOT NULL,
  status          text        NOT NULL CHECK (status IN ('NAKED', 'CONSUMED')),
  consumed_date   date,
  calc_version    int         NOT NULL,
  PRIMARY KEY (symbol, origin_date),
  CHECK ((status = 'CONSUMED') = (consumed_date IS NOT NULL))
);

CREATE TABLE galadriel.vwap_anchors (
  symbol        text        NOT NULL,
  anchor_id     text        NOT NULL,
  anchor_ts     timestamptz NOT NULL,
  reason        text        NOT NULL,          -- SWING_HIGH | SWING_LOW | GAP | EVENT
  sums          jsonb       NOT NULL,          -- accumulator sums, so anchors survive restarts
  active        boolean     NOT NULL DEFAULT true,
  calc_version  int         NOT NULL,
  PRIMARY KEY (symbol, anchor_id)
);

CREATE TABLE galadriel.live_state (
  symbol        text        NOT NULL,
  session_date  date        NOT NULL,
  snapshot_ts   timestamptz NOT NULL,
  state         jsonb       NOT NULL,          -- accumulator snapshot for mid-session restart
  calc_version  int         NOT NULL,
  PRIMARY KEY (symbol, session_date)
);

-- Structure left behind (Orderbook §6.5.3a, §6.6.5; Indicators §11).
CREATE TABLE galadriel.unfinished_auctions (
  symbol        text        NOT NULL,
  origin_ts     timestamptz NOT NULL,
  side          text        NOT NULL CHECK (side IN ('HIGH', 'LOW')),
  price         numeric     NOT NULL,
  status        text        NOT NULL CHECK (status IN ('OPEN', 'CLEARED')),
  cleared_ts    timestamptz,
  session_date  date        NOT NULL,
  calc_version  int         NOT NULL,
  PRIMARY KEY (symbol, origin_ts, side),
  CHECK ((status = 'CLEARED') = (cleared_ts IS NOT NULL))
);

CREATE TABLE galadriel.cluster_zones (
  symbol            text        NOT NULL,
  zone_id           text        NOT NULL,
  lo                numeric     NOT NULL,
  hi                numeric     NOT NULL,
  side              text        NOT NULL CHECK (side IN ('buy', 'sell')),
  state             text        NOT NULL CHECK (state IN ('ACTIVE', 'TESTED', 'CLEARED', 'EXPIRED')),
  created_session   date        NOT NULL,
  last_state_ts     timestamptz NOT NULL,
  calc_version      int         NOT NULL,
  PRIMARY KEY (symbol, zone_id),
  CHECK (lo <= hi)
);

CREATE TABLE galadriel.session_close_analysis (   -- verbatim from Indicators §11.4
  session_date        date        PRIMARY KEY,
  close_cvd           bigint,
  close_delta         bigint,
  close_delta_pctile  numeric,
  close_volume        bigint,
  close_volume_pctile numeric,
  settle_window_cvd   bigint,
  settle_vwap         numeric,
  close_price         numeric,
  close_vs_vwap_pts   numeric,
  close_vs_poc_pts    numeric,
  close_in_value_area boolean,
  close_range_pctile  numeric,
  unfinished_levels   jsonb,
  naked_pocs_created  jsonb,
  cluster_zones_open  jsonb,
  profile_shape       text,
  close_oi_change     jsonb,
  max_pain_close      numeric,
  ivp_close           numeric,
  unclassified_pct    numeric,
  profile_source      text,
  calc_version        int,
  computed_at         timestamptz
);
