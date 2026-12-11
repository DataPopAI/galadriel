-- 0021 Hedged option buying (owner 2026-12-12 02:49): two-leg structures (the long ATM straddle).
-- A straddle's decision is STRADDLE (no side); its position row has no single option type, its legs are two
-- trade_log rows sharing one trade_group_id.

ALTER TABLE galadriel.trade_proposals DROP CONSTRAINT trade_proposals_decision_check;
ALTER TABLE galadriel.trade_proposals ADD CONSTRAINT trade_proposals_decision_check
  CHECK (decision IN ('LONG', 'SHORT', 'STRADDLE', 'NO_TRADE'));

ALTER TABLE galadriel.active_positions ALTER COLUMN side DROP NOT NULL;
ALTER TABLE galadriel.active_positions ADD COLUMN structure text;

SELECT galadriel.apply_access();
