-- 0013: per-session percentile samples for the Orderbook Desk (Orderbook §6.10).
-- Self-calibrating thresholds rank against TODAY's distribution and, below PCTILE_MIN_SAMPLES,
-- against the most recent eligible archived session. That prior must be the same distribution,
-- built the same way — so it is stored as written at the end of each session, never rebuilt.

CREATE TABLE galadriel.ob_session_samples (
  symbol        text        NOT NULL,
  session_date  date        NOT NULL,
  session_type  text        NOT NULL,
  name          text        NOT NULL,          -- fp_cell_vol | fp_native_side_vol | fp_cell_abs_delta
  n             int         NOT NULL CHECK (n >= 0),
  samples       real[]      NOT NULL,
  calc_version  int         NOT NULL,
  written_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (symbol, session_date, name, calc_version),
  CHECK (cardinality(samples) = n)
);
CREATE INDEX ON galadriel.ob_session_samples (session_type, session_date DESC);
SELECT galadriel.make_append_only('galadriel.ob_session_samples');

SELECT galadriel.apply_access();
