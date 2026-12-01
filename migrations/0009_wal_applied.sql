-- 0009 WAL ledger (BUILD_PLAN 4.7; SYSTEM_ARCHITECTURE §3.C.2 item 6).
--
-- The engine writes P2 records to a local fsync'd write-ahead file first; a separate writer
-- flushes them here. Claiming the record's wal_id and inserting its row happen in one
-- transaction, so a record lands exactly once even if the writer dies between the two.

CREATE TABLE galadriel.wal_applied (
  wal_id      text        PRIMARY KEY,         -- '<wal file stem>:<seq>'
  table_name  text        NOT NULL,
  applied_at  timestamptz NOT NULL DEFAULT now()
);
SELECT galadriel.make_append_only('galadriel.wal_applied');

SELECT galadriel.apply_access();
