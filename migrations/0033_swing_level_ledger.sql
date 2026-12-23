-- 0033: the swing level ledger (owner 2026-12-23 12:40: how accurate are the levels of the stocks without TBT,
-- compared with the 15 that have it?). After each session, every watchlist stock's support / resistance for the
-- next session as the engine plotted them, with its data tier; graded later against the following sessions
-- (engine/ind/swing_level_grade.py, tools/swing_level_grade.py).

CREATE TABLE galadriel.swing_level_ledger (
  underlying    text        NOT NULL,
  session_date  date        NOT NULL,             -- the session whose close the levels were computed after
  tier          text        NOT NULL CHECK (tier IN ('A', 'B')),   -- A: TBT order book; B: data socket only
  data_tier     text,                             -- the confirmation's order-book evidence: TBT or L1
  last          double precision,
  atr           double precision,
  levels        jsonb       NOT NULL,             -- [{label, role, price, low, high, score, strength, sources, ...}]
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (underlying, session_date)
);

SELECT galadriel.apply_access();
