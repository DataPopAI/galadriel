-- Owner 2026-12-14 17:19: BOS, CHoCH / MSS, FVG and order blocks are used (engine/ind/smc.py). The trend lifecycle
-- records them as events next to its transitions and swings.

ALTER TABLE galadriel.mrtie_lifecycle_events DROP CONSTRAINT IF EXISTS mrtie_lifecycle_events_kind_check;
ALTER TABLE galadriel.mrtie_lifecycle_events
  ADD CONSTRAINT mrtie_lifecycle_events_kind_check
  CHECK (kind IN ('TRANSITION', 'SWING', 'SWEEP', 'FAILED_CONTINUATION', 'CONTINUATION_LEG', 'VALIDATION', 'BOS',
                  'CHOCH', 'FVG', 'ORDER_BLOCK'));
