-- Audit 2026-12-14 §9.5: the decision trace's kind check refused 'REPRICED' (owner 2026-12-14 10:41, a decision re-priced
-- onto the plan's current strike), so those events existed only in the JSONL file. The check now lists every kind
-- agents/trace.py writes. (Entry-gate refusals at approval are RISK rows with the gate's reason code.)

ALTER TABLE galadriel.decision_trace DROP CONSTRAINT IF EXISTS decision_trace_kind_check;
ALTER TABLE galadriel.decision_trace
  ADD CONSTRAINT decision_trace_kind_check
  CHECK (kind IN ('CYCLE', 'DECISION', 'RISK', 'ORDER', 'NOT_SENT', 'REPRICED'));
