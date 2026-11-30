-- 0002 Trading tables (BUILD_PLAN 2.2; Memory §4.5-4.6; Execution §6.2B.7).
--
-- trade_log, trade_reasons and trade_events are PARTITION BY LIST (mode): one schema that cannot
-- drift, physically separate books, and a query naming one mode touches one partition (Memory
-- §4.5A). `mode` is NOT NULL and an update trigger rejects any change to it.

-- ---------------------------------------------------------------------------------------------
-- trade_log: the fund's authoritative record; every statistic is computed from it (Memory §2).
-- Written live (entry, then exit). Once a trade is closed the row is frozen; a correction is a
-- new row with corrects_trade_id (Memory §4.6).
CREATE TABLE galadriel.trade_log (
  trade_id            text        NOT NULL,
  mode                galadriel.trade_mode NOT NULL,
  fill_model          text,                         -- PAPER_V1 on paper; null on live (broker fills)
  trade_group_id      text        NOT NULL,         -- group.mode immutable per group (Execution §7.4A)
  session_date        date        NOT NULL,
  session_type        text        NOT NULL,         -- NORMAL | EXPIRY (Execution §6.2B.4)
  late_start          boolean     NOT NULL DEFAULT false,
  strategy_id         text        NOT NULL,
  strategy_version    int         NOT NULL,
  decision_id         text        NOT NULL,         -- the ENTER decision in decision_log
  -- instrument
  symbol              text        NOT NULL,
  option_type         galadriel.option_type NOT NULL,  -- action is always BUY CE / BUY PE
  strike              numeric     NOT NULL,
  expiry              date        NOT NULL,
  lots                int         NOT NULL CHECK (lots > 0),
  lot_size            int         NOT NULL CHECK (lot_size > 0),   -- from the symbol master
  quantity            int         NOT NULL CHECK (quantity = lots * lot_size),
  -- entry
  entry_ts            timestamptz NOT NULL,
  entry_price         numeric     NOT NULL CHECK (entry_price > 0),
  entry_ref_price     numeric,                      -- reference price at decision
  stop_underlying     numeric,                      -- initial underlying stop
  stop_premium        numeric,                      -- its premium equivalent
  target_t1           numeric,
  scale_out_r         numeric,
  risk_per_lot        numeric,                      -- 1R in rupees per lot, for R-multiples
  -- exit
  exit_ts             timestamptz,
  exit_price          numeric,
  exit_trigger        text,                         -- §9.2 priority
  -- result
  fees                numeric,
  slippage            numeric,
  gross_pnl           numeric,
  net_pnl             numeric,
  r_multiple          numeric,
  -- provenance
  config_hash         text        NOT NULL,
  corrects_trade_id   text,
  created_at          timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (trade_id, mode),
  CHECK ((mode = 'PAPER') = (fill_model IS NOT NULL)),
  CHECK (exit_ts IS NULL OR exit_ts >= entry_ts),
  CHECK ((exit_ts IS NULL) = (exit_price IS NULL))
) PARTITION BY LIST (mode);

CREATE TABLE galadriel.trade_log_paper PARTITION OF galadriel.trade_log FOR VALUES IN ('PAPER');
CREATE TABLE galadriel.trade_log_live  PARTITION OF galadriel.trade_log FOR VALUES IN ('LIVE');
CREATE INDEX ON galadriel.trade_log (session_date);
CREATE INDEX ON galadriel.trade_log (strategy_id, strategy_version);

CREATE TRIGGER mode_immutable BEFORE UPDATE ON galadriel.trade_log
  FOR EACH ROW EXECUTE FUNCTION galadriel.reject_mode_change();

-- A closed trade is frozen; deleting a trade is never allowed.
CREATE FUNCTION galadriel.trade_log_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'APPEND_ONLY: DELETE on trade_log is not allowed' USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.exit_ts IS NOT NULL THEN
    RAISE EXCEPTION 'TRADE_CLOSED: trade % is closed; write a correcting row (corrects_trade_id)', OLD.trade_id
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.trade_id <> OLD.trade_id OR NEW.entry_ts <> OLD.entry_ts OR NEW.entry_price <> OLD.entry_price
     OR NEW.lots <> OLD.lots OR NEW.strategy_id <> OLD.strategy_id OR NEW.decision_id <> OLD.decision_id THEN
    RAISE EXCEPTION 'TRADE_ENTRY_IMMUTABLE: entry fields of % cannot change', OLD.trade_id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END
$$;
CREATE TRIGGER trade_log_guard BEFORE UPDATE OR DELETE ON galadriel.trade_log
  FOR EACH ROW EXECUTE FUNCTION galadriel.trade_log_guard();
SELECT galadriel.guard_truncate('galadriel.trade_log');

-- ---------------------------------------------------------------------------------------------
-- trade_reasons: reasons, scores, greeks and regime labels AS RECORDED AT THE TIME (Memory §4.5).
CREATE TABLE galadriel.trade_reasons (
  trade_id         text        NOT NULL,
  mode             galadriel.trade_mode NOT NULL,
  entry_reason     text        NOT NULL,
  exit_reason      text,
  exit_trigger     text,
  scores_entry     jsonb       NOT NULL,   -- ECS breakdown, EV, p_win, families
  scores_exit      jsonb,
  greeks_entry     jsonb,
  greeks_exit      jsonb,
  regime_entry     jsonb       NOT NULL,
  regime_exit      jsonb,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (trade_id, mode),
  FOREIGN KEY (trade_id, mode) REFERENCES galadriel.trade_log (trade_id, mode)
) PARTITION BY LIST (mode);

CREATE TABLE galadriel.trade_reasons_paper PARTITION OF galadriel.trade_reasons FOR VALUES IN ('PAPER');
CREATE TABLE galadriel.trade_reasons_live  PARTITION OF galadriel.trade_reasons FOR VALUES IN ('LIVE');
CREATE TRIGGER mode_immutable BEFORE UPDATE ON galadriel.trade_reasons
  FOR EACH ROW EXECUTE FUNCTION galadriel.reject_mode_change();
SELECT galadriel.guard_truncate('galadriel.trade_reasons');

-- ---------------------------------------------------------------------------------------------
-- trade_events: one row per event with its templated short description (Memory §4.5B).
CREATE TABLE galadriel.trade_events (
  trade_id     text        NOT NULL,
  mode         galadriel.trade_mode NOT NULL,
  seq          int         NOT NULL CHECK (seq >= 1),
  event        text        NOT NULL CHECK (event IN ('ENTRY', 'STOP_SET', 'STOP_MOVE', 'SCALE_OUT', 'EXIT')),
  ts           timestamptz NOT NULL,
  price        numeric,
  lots         int,
  stop         numeric,
  target       numeric,
  description  text        NOT NULL,   -- built from a template of logged values, never by a model
  PRIMARY KEY (trade_id, mode, seq),
  FOREIGN KEY (trade_id, mode) REFERENCES galadriel.trade_log (trade_id, mode)
) PARTITION BY LIST (mode);

CREATE TABLE galadriel.trade_events_paper PARTITION OF galadriel.trade_events FOR VALUES IN ('PAPER');
CREATE TABLE galadriel.trade_events_live  PARTITION OF galadriel.trade_events FOR VALUES IN ('LIVE');
SELECT galadriel.make_append_only('galadriel.trade_events');

-- ---------------------------------------------------------------------------------------------
-- decision_log: EVERY decision including refusals (Memory §4.5, §4.6). Append-only.
CREATE TABLE galadriel.decision_log (
  decision_id          text        PRIMARY KEY,
  ts                   timestamptz NOT NULL,
  session_date         date        NOT NULL,
  action               text        NOT NULL,   -- ENTER | REFUSE | EXIT | HOLD | ...
  strategy_id          text,
  strategy_version     int,
  failing_gate         text,                   -- set on refusals
  scores               jsonb       NOT NULL,   -- the full score set
  switch_position      galadriel.trade_mode NOT NULL,
  effective_mode       galadriel.trade_mode NOT NULL,
  late_start           boolean     NOT NULL DEFAULT false,
  config_hash          text        NOT NULL,
  corrects_decision_id text        REFERENCES galadriel.decision_log (decision_id)
);
CREATE INDEX ON galadriel.decision_log (session_date, ts);
CREATE INDEX ON galadriel.decision_log (strategy_id, action);
SELECT galadriel.make_append_only('galadriel.decision_log');

-- ---------------------------------------------------------------------------------------------
-- session_log: one row per mode per session (a session can switch modes) (Memory §4.5).
CREATE TABLE galadriel.session_log (
  session_date     date        NOT NULL,
  mode             galadriel.trade_mode NOT NULL,
  session_type     text        NOT NULL,
  trades           int         NOT NULL DEFAULT 0,
  refusals         int         NOT NULL DEFAULT 0,
  realised_r       numeric,
  gross_pnl        numeric,
  costs            numeric,
  net_pnl          numeric,
  max_drawdown_r   numeric,
  halts            jsonb       NOT NULL DEFAULT '[]',
  flags            jsonb       NOT NULL DEFAULT '[]',
  process_summary  jsonb,
  config_hash      text        NOT NULL,
  computed_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (session_date, mode)
);
CREATE TRIGGER mode_immutable BEFORE UPDATE ON galadriel.session_log
  FOR EACH ROW EXECUTE FUNCTION galadriel.reject_mode_change();

-- ---------------------------------------------------------------------------------------------
-- mistake_log: mode inherited from the trade (Memory §4.5, §4.7).
CREATE TABLE galadriel.mistake_log (
  trade_id         text        NOT NULL,
  mode             galadriel.trade_mode NOT NULL,
  category         text        NOT NULL,   -- Strategies Desk taxonomy
  description      text        NOT NULL,
  cost_r           numeric,
  corrective_rule  text,
  correction_held  boolean,
  recorded_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (trade_id, category),
  FOREIGN KEY (trade_id, mode) REFERENCES galadriel.trade_log (trade_id, mode)
);
CREATE TRIGGER mode_immutable BEFORE UPDATE ON galadriel.mistake_log
  FOR EACH ROW EXECUTE FUNCTION galadriel.reject_mode_change();
SELECT galadriel.guard_truncate('galadriel.mistake_log');

-- ---------------------------------------------------------------------------------------------
-- mode_switch_log: every switch change (Execution §6.2B.7.3). Append-only.
CREATE TABLE galadriel.mode_switch_log (
  ts                     timestamptz PRIMARY KEY,
  from_mode              galadriel.trade_mode NOT NULL,
  to_mode                galadriel.trade_mode NOT NULL,
  confirmed              boolean     NOT NULL,
  by                     text        NOT NULL CHECK (by = 'OWNER'),
  open_live_groups       int         NOT NULL,
  open_paper_groups      int         NOT NULL,
  effective_by_strategy  jsonb       NOT NULL,
  CHECK (from_mode <> to_mode)
);
SELECT galadriel.make_append_only('galadriel.mode_switch_log');
