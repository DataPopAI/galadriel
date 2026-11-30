-- 0007 Access (BUILD_PLAN 2.7): two roles, row-level security everywhere, nothing for anyone else.
--
-- galadriel_engine   reads and writes every table (the engine and its WAL writer).
-- galadriel_gateway  reads every table; writes only the Telegram command log and outbox delivery
--                    fields. Commands reach the engine through its queue, never by table writes.
-- The browser never holds a database key: every read goes through the gateway.
-- Supabase's API roles (anon, authenticated) get nothing; `galadriel` is not an exposed schema.
--
-- galadriel.apply_access() is idempotent. Every later migration that creates a table ends with
-- `SELECT galadriel.apply_access();` — tests/db fail if any table is left without RLS.

REVOKE ALL ON SCHEMA galadriel FROM PUBLIC;
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON SCHEMA galadriel FROM %I', r);
      EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA galadriel FROM %I', r);
    END IF;
  END LOOP;
END
$$;

GRANT USAGE ON SCHEMA galadriel  TO galadriel_engine, galadriel_gateway;
GRANT USAGE ON SCHEMA extensions TO galadriel_engine, galadriel_gateway;

-- Gateway write exceptions: (table, privilege).
CREATE TABLE galadriel.access_gateway_writes (
  table_name text NOT NULL,
  privilege  text NOT NULL CHECK (privilege IN ('INSERT', 'UPDATE')),
  PRIMARY KEY (table_name, privilege)
);
INSERT INTO galadriel.access_gateway_writes VALUES
  ('telegram_command_log', 'INSERT'),
  ('telegram_outbox', 'UPDATE');

CREATE FUNCTION galadriel.apply_access() RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  t record;
BEGIN
  FOR t IN
    SELECT c.relname, c.relkind
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'galadriel' AND c.relkind IN ('r', 'p', 'v')
  LOOP
    EXECUTE format('REVOKE ALL ON galadriel.%I FROM PUBLIC', t.relname);
    IF t.relkind = 'v' THEN
      EXECUTE format('ALTER VIEW galadriel.%I SET (security_invoker = true)', t.relname);
      EXECUTE format('GRANT SELECT ON galadriel.%I TO galadriel_engine, galadriel_gateway', t.relname);
      CONTINUE;
    END IF;

    EXECUTE format('ALTER TABLE galadriel.%I ENABLE ROW LEVEL SECURITY', t.relname);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON galadriel.%I TO galadriel_engine', t.relname);
    EXECUTE format('GRANT SELECT ON galadriel.%I TO galadriel_gateway', t.relname);

    EXECUTE format('DROP POLICY IF EXISTS engine_all ON galadriel.%I', t.relname);
    EXECUTE format('CREATE POLICY engine_all ON galadriel.%I TO galadriel_engine USING (true) WITH CHECK (true)', t.relname);
    EXECUTE format('DROP POLICY IF EXISTS gateway_read ON galadriel.%I', t.relname);
    EXECUTE format('CREATE POLICY gateway_read ON galadriel.%I FOR SELECT TO galadriel_gateway USING (true)', t.relname);
  END LOOP;

  FOR t IN SELECT table_name, privilege FROM galadriel.access_gateway_writes LOOP
    EXECUTE format('GRANT %s ON galadriel.%I TO galadriel_gateway', t.privilege, t.table_name);
    EXECUTE format('DROP POLICY IF EXISTS gateway_%s ON galadriel.%I', lower(t.privilege), t.table_name);
    IF t.privilege = 'INSERT' THEN
      EXECUTE format('CREATE POLICY gateway_insert ON galadriel.%I FOR INSERT TO galadriel_gateway WITH CHECK (true)',
                     t.table_name);
    ELSE
      EXECUTE format('CREATE POLICY gateway_update ON galadriel.%I FOR UPDATE TO galadriel_gateway USING (true) WITH CHECK (true)',
                     t.table_name);
    END IF;
  END LOOP;

  GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA galadriel TO galadriel_engine;
  GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA galadriel TO galadriel_gateway;
END
$$;
REVOKE ALL ON FUNCTION galadriel.apply_access() FROM PUBLIC;

SELECT galadriel.apply_access();
