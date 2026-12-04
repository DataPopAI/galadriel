-- 0019 The dashboard's Refresh button (owner 2026-12-04): continue data fetching and fetch what was missed.
-- Logged in the same append-only command queue as START / STOP (SYSTEM_ARCHITECTURE §3.C.3); it does not
-- arm or disarm trading (read_armed reads only START / STOP).
ALTER TABLE galadriel.engine_commands DROP CONSTRAINT engine_commands_command_check;
ALTER TABLE galadriel.engine_commands ADD CONSTRAINT engine_commands_command_check
  CHECK (command IN ('START', 'STOP', 'CLEAR_KILL_SWITCH', 'CLEAR_HALT', 'SET_GOAL', 'ACK', 'REFRESH'));
