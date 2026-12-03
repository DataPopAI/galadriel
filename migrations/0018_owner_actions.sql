-- 0018 Owner actions from Risk & Settings (UI_SPEC §6; Risk §6.1, §7.5, §7.7; Execution §6.2B.7; M26).
--
-- The page's owner actions enter the engine through the SAME queue as START / STOP (SYSTEM_ARCHITECTURE
-- §3.C.3: one input path). Each carries a payload; the engine validates again when it consumes it and
-- records the result. Rows are never deleted or edited (only consumed_ts/result).
--   CLEAR_KILL_SWITCH  {}                                   owner only (Risk §7.5)
--   CLEAR_HALT         {"kind": "...", "reason": "..."}     hard halts need a reason (Risk §7.7)
--   SET_GOAL           {"month": "YYYY-MM", "target_rupees": n, "label": "..."}  (Risk §6.1)
--   ACK                {"key": "...", "value": bool}        LIVE_TRADING_ENABLED, LIVE_UNCALIBRATED_ACK,
--                                                           RISK_OVERRIDE_ACK, AGENT_VETO_MODE (applies next START)

ALTER TABLE galadriel.engine_commands ADD COLUMN payload jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE galadriel.engine_commands DROP CONSTRAINT engine_commands_command_check;
ALTER TABLE galadriel.engine_commands ADD CONSTRAINT engine_commands_command_check
  CHECK (command IN ('START', 'STOP', 'CLEAR_KILL_SWITCH', 'CLEAR_HALT', 'SET_GOAL', 'ACK'));

CREATE OR REPLACE FUNCTION galadriel.engine_commands_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'APPEND_ONLY: DELETE on engine_commands is not allowed' USING ERRCODE = 'check_violation';
  END IF;
  IF (NEW.ts, NEW.command, NEW.source, NEW.reason, NEW.payload)
     IS DISTINCT FROM (OLD.ts, OLD.command, OLD.source, OLD.reason, OLD.payload) THEN
    RAISE EXCEPTION 'COMMAND_IMMUTABLE: only consumed_ts/result of command % may change', OLD.id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$$;
