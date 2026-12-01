-- 0011: cluster_zones.state uses the Orderbook §6.6.5 lifecycle vocabulary.
-- 0004 wrote ACTIVE / TESTED / CLEARED / EXPIRED; the spec's states are
-- FORMING → ACTIVE → TESTED → BROKEN → EXPIRED. No rows exist yet (Phase 6 is the first writer).

ALTER TABLE galadriel.cluster_zones DROP CONSTRAINT cluster_zones_state_check;
ALTER TABLE galadriel.cluster_zones
  ADD CONSTRAINT cluster_zones_state_check CHECK (state IN ('FORMING', 'ACTIVE', 'TESTED', 'BROKEN', 'EXPIRED'));

SELECT galadriel.apply_access();
