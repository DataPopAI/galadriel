-- MRTIE trend lifecycle (owner 2026-12-14 16:57; agents/mrtie_lifecycle.py): every phase transition, confirmed swing,
-- liquidity sweep, failed continuation and later validation (VALIDATED / INVALIDATED / FAKEOUT) of a transition, in
-- order. Append-only; a TRANSITION row's detail.state holds the full lifecycle state after it, so a session's lifecycle
-- is rebuilt from these rows alone. event_key = lifecycle_id:seq — a replayed WAL row or a duplicate is ignored.

CREATE TABLE galadriel.mrtie_lifecycle_events (
  event_key            text        PRIMARY KEY,
  ts                   timestamptz NOT NULL,
  session_date         date        NOT NULL,
  symbol               text        NOT NULL,
  lifecycle_id         text,
  seq                  integer,
  kind                 text        NOT NULL CHECK (kind IN ('TRANSITION', 'SWING', 'SWEEP', 'FAILED_CONTINUATION',
                                                            'CONTINUATION_LEG', 'VALIDATION')),
  prev_phase           text,
  phase                text,
  prev_direction       text,
  confirmed_direction  text,
  developing_direction text,
  strength             text,
  health               text,
  confidence           numeric,
  maturity             text,
  trigger              text,
  reason               text,
  status               text,
  data_ts              timestamptz,
  data_age_sec         numeric,
  detail               jsonb       NOT NULL
);
CREATE INDEX ON galadriel.mrtie_lifecycle_events (session_date, ts);
CREATE INDEX ON galadriel.mrtie_lifecycle_events (lifecycle_id, seq);
SELECT galadriel.make_append_only('galadriel.mrtie_lifecycle_events');
SELECT galadriel.apply_access();
