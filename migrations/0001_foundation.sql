-- 0001 Foundation: schema, extensions, shared types, roles and guard functions (BUILD_PLAN 2.1, 2.7).
--
-- Every Galadriel table lives in schema `galadriel`, not `public`: Supabase's Data API exposes
-- `public`, and the browser never holds a database key (BUILD_PLAN 2.7). Access is granted to two
-- roles only, in 0007.

CREATE SCHEMA IF NOT EXISTS galadriel;
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;

-- PAPER and LIVE are two books that never interact (Execution §6.2B.7; Risk §2.2A).
CREATE TYPE galadriel.trade_mode AS ENUM ('PAPER', 'LIVE');
CREATE TYPE galadriel.option_type AS ENUM ('CE', 'PE');

-- Engine and gateway use separate roles (BUILD_PLAN 2.7). Created without LOGIN: a password is
-- set once by the owner on the server (ops/db/README.md), never in a migration.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'galadriel_engine') THEN
    CREATE ROLE galadriel_engine NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'galadriel_gateway') THEN
    CREATE ROLE galadriel_gateway NOLOGIN;
  END IF;
END
$$;

-- `mode` is immutable (Memory §4.5A): a paper trade can never be relabelled live after the fact.
CREATE FUNCTION galadriel.reject_mode_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.mode IS DISTINCT FROM OLD.mode THEN
    RAISE EXCEPTION 'MODE_IMMUTABLE: %.mode cannot change (% -> %)', TG_TABLE_NAME, OLD.mode, NEW.mode
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$$;

-- Append-only logs (Memory §4.6): a correction is a new row referencing the original, never an edit.
CREATE FUNCTION galadriel.reject_rewrite() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'APPEND_ONLY: % on % is not allowed; write a correcting row instead', TG_OP, TG_TABLE_NAME
    USING ERRCODE = 'check_violation';
END
$$;

-- Refuse TRUNCATE on a table and on each of its partitions (statement triggers are not cloned to
-- partitions, so each partition gets its own). Call after the partitions exist.
CREATE FUNCTION galadriel.guard_truncate(tbl regclass) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE part regclass;
BEGIN
  EXECUTE format(
    'CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON %s FOR EACH STATEMENT EXECUTE FUNCTION galadriel.reject_rewrite()',
    tbl);
  FOR part IN SELECT inhrelid::regclass FROM pg_inherits WHERE inhparent = tbl LOOP
    EXECUTE format(
      'CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON %s FOR EACH STATEMENT EXECUTE FUNCTION galadriel.reject_rewrite()',
      part);
  END LOOP;
END
$$;

-- Attach the append-only guard (UPDATE, DELETE, TRUNCATE) to a table and its partitions.
-- Row triggers on a partitioned table are cloned to every partition, present and future.
CREATE FUNCTION galadriel.make_append_only(tbl regclass) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
  EXECUTE format(
    'CREATE TRIGGER append_only_rows BEFORE UPDATE OR DELETE ON %s FOR EACH ROW EXECUTE FUNCTION galadriel.reject_rewrite()',
    tbl);
  PERFORM galadriel.guard_truncate(tbl);
END
$$;
