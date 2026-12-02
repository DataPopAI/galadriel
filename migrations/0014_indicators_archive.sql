-- 0014 Indicators archive completion (Indicators §8, §11; BUILD_PLAN Phase 7).
--
-- session_indicators gains what the next session needs without recomputing anything: the VWAP
-- accumulator state (weekly VWAP merges it), the contract the row was built from (rolls, A7), the
-- profile source, and the registry fields. profile_buckets keeps unclassified volume per bucket so a
-- FOOTPRINT profile equals the footprint summed over bars (§5.1, §5.8); a CANDLE row stores its whole
-- volume there, never a guessed buy/sell split.

ALTER TABLE galadriel.session_indicators
  ADD COLUMN contract          text,
  ADD COLUMN profile_source    text,
  ADD COLUMN vwap_state        jsonb,
  ADD COLUMN open              numeric,
  ADD COLUMN unclassified_pct  numeric,
  ADD COLUMN opening_type      text,
  ADD COLUMN ib_high           numeric,
  ADD COLUMN ib_low            numeric,
  ADD COLUMN r1_return         numeric,
  ADD COLUMN bucket_count      int,
  ADD COLUMN poc_weak          boolean;

ALTER TABLE galadriel.profile_buckets
  ADD COLUMN uncl_vol bigint NOT NULL DEFAULT 0;

-- §8.7: an existing session row is overwritten only with force_recompute, and every override is logged.
CREATE TABLE galadriel.ind_overwrite_log (
  id            bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts            timestamptz NOT NULL DEFAULT now(),
  symbol        text        NOT NULL,
  session_date  date        NOT NULL,
  old_hash      text,
  new_hash      text        NOT NULL,
  reason        text        NOT NULL
);
SELECT galadriel.make_append_only('galadriel.ind_overwrite_log');

SELECT galadriel.apply_access();
