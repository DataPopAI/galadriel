-- 0016 Calibration tables and retrospective test results (BUILD_PLAN 5.3, 5.5; MASTER_PROMPT_NOTES M3).
--
-- calibration_tables: one row per computed table (ER time-of-day, ATR, u9 moves, trend LR, hazard); the
-- engine loads the latest row per name at START (Execution §6.2B.1.1 step 8). Rows are never edited: a
-- recompute is a new row, so a session can always say which table it traded on.
-- retrospective_results: every M3 test run, with its measured numbers and verdict ("a test that was run
-- and not recorded will be run again").

CREATE TABLE galadriel.calibration_tables (
  name          text        NOT NULL,
  computed_at   timestamptz NOT NULL DEFAULT now(),
  calc_version  int         NOT NULL,
  window_from   date,
  window_to     date,
  sessions      int         NOT NULL,
  payload       jsonb       NOT NULL,
  PRIMARY KEY (name, computed_at)
);
SELECT galadriel.make_append_only('galadriel.calibration_tables');

CREATE TABLE galadriel.retrospective_results (
  id            bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_at        timestamptz NOT NULL DEFAULT now(),
  test_id       text        NOT NULL,   -- registry entry id
  calc_version  int         NOT NULL,
  window_from   date,
  window_to     date,
  sessions      int         NOT NULL,
  verdict       text        NOT NULL,
  result        jsonb       NOT NULL
);
SELECT galadriel.make_append_only('galadriel.retrospective_results');

SELECT galadriel.apply_access();
