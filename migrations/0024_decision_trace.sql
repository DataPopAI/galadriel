-- Central event and decision trace (audit 2026-12-12, finding M4; agents/trace.py). One row per hand-off of an entry
-- cycle — CYCLE (snapshot, desks' reports, MRTIE, selection, stage timings), DECISION, RISK, ORDER, NOT_SENT — linked by
-- trace_id (= market_snapshot_id) → decision_id → approval_id → order_id. Append-only; written through the WAL, so a
-- replayed WAL row never doubles (event_key).

CREATE TABLE galadriel.decision_trace (
  event_key     text        PRIMARY KEY,
  ts            timestamptz NOT NULL,
  session_date  date        NOT NULL,
  kind          text        NOT NULL CHECK (kind IN ('CYCLE', 'DECISION', 'RISK', 'ORDER', 'NOT_SENT')),
  trace_id      text,
  decision_id   text,
  approval_id   text,
  order_id      text,
  detail        jsonb       NOT NULL
);
CREATE INDEX ON galadriel.decision_trace (session_date, ts);
CREATE INDEX ON galadriel.decision_trace (trace_id);
CREATE INDEX ON galadriel.decision_trace (decision_id);
SELECT galadriel.make_append_only('galadriel.decision_trace');
SELECT galadriel.apply_access();
