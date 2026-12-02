-- 0017 Engine command queue and Telegram write access (BUILD_PLAN 11.1, 11.5; TELEGRAM_SPEC §3, §5).
--
-- START / STOP from the dashboard or Telegram enter the engine through ONE queue (SYSTEM_ARCHITECTURE
-- §3.C.3: Telegram adds no new kind of input). The gateway inserts; the engine consumes and records the
-- result. Rows are never deleted. The gateway (P3) writes Telegram's outbox itself (TELEGRAM_SPEC §5:
-- the notifier runs in the gateway process).

CREATE TABLE galadriel.engine_commands (
  id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts           timestamptz NOT NULL DEFAULT now(),
  command      text        NOT NULL CHECK (command IN ('START', 'STOP')),
  source       text        NOT NULL CHECK (source IN ('DASHBOARD', 'TELEGRAM')),
  reason       text,
  consumed_ts  timestamptz,
  result       text
);
CREATE INDEX ON galadriel.engine_commands (ts) WHERE consumed_ts IS NULL;

CREATE FUNCTION galadriel.engine_commands_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'APPEND_ONLY: DELETE on engine_commands is not allowed' USING ERRCODE = 'check_violation';
  END IF;
  IF (NEW.ts, NEW.command, NEW.source, NEW.reason) IS DISTINCT FROM (OLD.ts, OLD.command, OLD.source, OLD.reason) THEN
    RAISE EXCEPTION 'COMMAND_IMMUTABLE: only consumed_ts/result of command % may change', OLD.id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER engine_commands_guard BEFORE UPDATE OR DELETE ON galadriel.engine_commands
  FOR EACH ROW EXECUTE FUNCTION galadriel.engine_commands_guard();

INSERT INTO galadriel.access_gateway_writes VALUES
  ('engine_commands', 'INSERT'),
  ('telegram_outbox', 'INSERT');

SELECT galadriel.apply_access();
