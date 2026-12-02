-- 0015 Strategy lineage enforcement (BUILD_PLAN 9.4; Strategies §4.3, §7.1, §16.D).
--
-- TEST is opened once per strategy version, ever — enforced here at the storage layer, not by
-- convention (§17): a second TEST access raises, and the attempt is kept in partition_refusals so the
-- refusal is logged (test 9). strategy_registry rows are immutable: a changed definition is a new
-- version (no silent revision), never an UPDATE.

CREATE TABLE galadriel.partition_refusals (
  id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts           timestamptz NOT NULL DEFAULT now(),
  strategy_id  text        NOT NULL,
  version      int         NOT NULL,
  partition    text        NOT NULL,
  purpose      text        NOT NULL,
  reason       text        NOT NULL
);
SELECT galadriel.make_append_only('galadriel.partition_refusals');

CREATE FUNCTION galadriel.test_partition_once() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.partition = 'TEST' THEN
    PERFORM pg_advisory_xact_lock(hashtext('galadriel.partition_access_log:' || NEW.strategy_id));
    IF EXISTS (SELECT 1 FROM galadriel.partition_access_log
               WHERE strategy_id = NEW.strategy_id AND version = NEW.version AND partition = 'TEST') THEN
      RAISE EXCEPTION 'TEST_PARTITION_SPENT: % v% has already opened TEST', NEW.strategy_id, NEW.version
        USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER test_partition_once BEFORE INSERT ON galadriel.partition_access_log
  FOR EACH ROW EXECUTE FUNCTION galadriel.test_partition_once();

CREATE FUNCTION galadriel.registry_definition_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.definition IS DISTINCT FROM OLD.definition OR NEW.source_sha256 IS DISTINCT FROM OLD.source_sha256
     OR NEW.auction_relation IS DISTINCT FROM OLD.auction_relation OR NEW.id IS DISTINCT FROM OLD.id
     OR NEW.version IS DISTINCT FROM OLD.version THEN
    RAISE EXCEPTION 'REGISTRY_NO_SILENT_REVISION: % v% definition is immutable; register a new version',
      OLD.id, OLD.version USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER registry_definition_immutable BEFORE UPDATE ON galadriel.strategy_registry
  FOR EACH ROW EXECUTE FUNCTION galadriel.registry_definition_immutable();

SELECT galadriel.apply_access();
