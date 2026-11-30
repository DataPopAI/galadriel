-- 0003 System tables (BUILD_PLAN 2.3).

-- ---------------------------------------------------------------------------------------------
-- nodes: in memory during the session; only STATE TRANSITIONS persist (SYSTEM_ARCHITECTURE §2.1,
-- §3.A.1). `nodes` holds each node's last persisted state; `node_transitions` the history.
CREATE TABLE galadriel.nodes (
  node_id        text        PRIMARY KEY,      -- 'orderbook.absorption@25420'
  kind           text        NOT NULL CHECK (kind IN ('DATUM', 'DERIVED', 'INFERENCE', 'RESEARCH', 'DECISION')),
  producer       text        NOT NULL,         -- owning desk. EXACTLY ONE
  value          jsonb,
  confidence     numeric,
  state          text        CHECK (state IN ('FIRED', 'DEVELOPING', 'CONFIRMED', 'STALE')),
  depends_on     text[]      NOT NULL DEFAULT '{}',   -- the edge set
  family         text,                         -- ECS family, or NULL. AT MOST ONE
  maturity       text        CHECK (maturity IN ('READY', 'IMMATURE', 'UNAVAILABLE', 'STALE')),
  computed_at    timestamptz NOT NULL,
  valid_until    timestamptz,
  calc_version   int
);
CREATE INDEX ON galadriel.nodes (producer, computed_at DESC);
CREATE INDEX ON galadriel.nodes USING gin (depends_on);

CREATE TABLE galadriel.node_transitions (
  id            bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  node_id       text        NOT NULL,
  ts            timestamptz NOT NULL,
  session_date  date        NOT NULL,
  from_state    text,
  to_state      text        NOT NULL,
  value         jsonb,
  confidence    numeric,
  calc_version  int
);
CREATE INDEX ON galadriel.node_transitions (session_date, ts);
CREATE INDEX ON galadriel.node_transitions (node_id, ts);
SELECT galadriel.make_append_only('galadriel.node_transitions');

-- ---------------------------------------------------------------------------------------------
-- terminal_log: templated terminal lines, keyed by session and mode (UI_SPEC §1.4, §8).
CREATE TABLE galadriel.terminal_log (
  id            bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts            timestamptz NOT NULL,
  session_date  date        NOT NULL,
  mode          galadriel.trade_mode NOT NULL,
  category      text        NOT NULL,
  severity      text        NOT NULL,
  message       text        NOT NULL,
  source_ids    text[]      NOT NULL DEFAULT '{}'
);
CREATE INDEX ON galadriel.terminal_log (session_date, mode, ts);
SELECT galadriel.make_append_only('galadriel.terminal_log');

-- ---------------------------------------------------------------------------------------------
-- llm_call_log: every model call (M1; BUILD_PLAN 12.4). No model runs inside engine/.
CREATE TABLE galadriel.llm_call_log (
  id                 bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts                 timestamptz NOT NULL,
  session_date       date,
  agent              text        NOT NULL,
  purpose            text        NOT NULL,   -- VETO | BRIEFING | REFLECTION | POST_SESSION | ...
  model              text        NOT NULL,
  batch              boolean     NOT NULL DEFAULT false,
  prompt_tokens      int         NOT NULL CHECK (prompt_tokens >= 0),
  completion_tokens  int         NOT NULL CHECK (completion_tokens >= 0),
  cached_tokens      int         NOT NULL DEFAULT 0 CHECK (cached_tokens >= 0),
  latency_ms         int,
  status             text        NOT NULL,   -- OK | ERROR | TIMEOUT
  request_id         text,
  config_hash        text
);
CREATE INDEX ON galadriel.llm_call_log (ts);
SELECT galadriel.make_append_only('galadriel.llm_call_log');

-- ---------------------------------------------------------------------------------------------
-- Telegram (TELEGRAM_SPEC §5, §7). The outbox is durable: a message is a row before it is sent,
-- and unsent rows are retried after a restart, so sent_ts/attempts are the only fields updated.
CREATE TABLE galadriel.telegram_outbox (
  id                   bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  category             text        NOT NULL,
  priority             int         NOT NULL,
  mode                 galadriel.trade_mode,
  text                 text        NOT NULL,
  created_ts           timestamptz NOT NULL DEFAULT now(),
  sent_ts              timestamptz,
  attempts             int         NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  telegram_message_id  bigint,
  last_error           text
);
CREATE INDEX ON galadriel.telegram_outbox (priority, created_ts) WHERE sent_ts IS NULL;

CREATE FUNCTION galadriel.telegram_outbox_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'APPEND_ONLY: DELETE on telegram_outbox is not allowed' USING ERRCODE = 'check_violation';
  END IF;
  IF (NEW.category, NEW.priority, NEW.mode, NEW.text, NEW.created_ts)
     IS DISTINCT FROM (OLD.category, OLD.priority, OLD.mode, OLD.text, OLD.created_ts) THEN
    RAISE EXCEPTION 'OUTBOX_IMMUTABLE: only delivery fields of outbox row % may change', OLD.id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER telegram_outbox_guard BEFORE UPDATE OR DELETE ON galadriel.telegram_outbox
  FOR EACH ROW EXECUTE FUNCTION galadriel.telegram_outbox_guard();

CREATE TABLE galadriel.telegram_command_log (
  id        bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts        timestamptz NOT NULL DEFAULT now(),
  from_id   bigint      NOT NULL,
  chat_id   bigint      NOT NULL,
  command   text        NOT NULL,
  accepted  boolean     NOT NULL,
  result    text
);
SELECT galadriel.make_append_only('galadriel.telegram_command_log');

-- ---------------------------------------------------------------------------------------------
-- api_budget_log: Fyers budget events (Options §2.4; FUNCTION_CATALOG §5.9).
CREATE TABLE galadriel.api_budget_log (
  id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts           timestamptz NOT NULL,
  api_class    text        NOT NULL,   -- DATA | ORDER | HISTORY
  window_name  text        NOT NULL CHECK (window_name IN ('SECOND', 'MINUTE', 'DAY')),
  used         int         NOT NULL,
  limit_value  int         NOT NULL,
  event        text        NOT NULL,   -- SNAPSHOT | THROTTLE | HTTP_429 | HALVED | BREACH
  detail       jsonb
);
CREATE INDEX ON galadriel.api_budget_log (ts);
SELECT galadriel.make_append_only('galadriel.api_budget_log');

-- ---------------------------------------------------------------------------------------------
-- preparation_report: each PREFLIGHT (08:45, dry run) and START preparation (Execution §6.2B.1.1).
CREATE TABLE galadriel.preparation_report (
  session_date   date        NOT NULL,
  run_ts         timestamptz NOT NULL,
  kind           text        NOT NULL CHECK (kind IN ('PREFLIGHT', 'START')),
  status         text        NOT NULL,   -- READY | READY_LATE | FAILED | INGEST_ONLY
  steps          jsonb       NOT NULL,   -- the START steps, each with status and detail
  ready_at       timestamptz,
  late_start     boolean     NOT NULL DEFAULT false,
  config_hash    text        NOT NULL,
  PRIMARY KEY (session_date, run_ts)
);
SELECT galadriel.make_append_only('galadriel.preparation_report');

-- ---------------------------------------------------------------------------------------------
-- data_maturity: every derived feature declares its history needs (Indicators §8.4).
CREATE TABLE galadriel.data_maturity (
  feature        text        PRIMARY KEY,
  min_sessions   int,
  have_sessions  int,
  source_class   text        CHECK (source_class IN ('BACKFILLABLE', 'LIVE_ONLY')),
  status         text        CHECK (status IN ('READY', 'IMMATURE', 'UNAVAILABLE', 'STALE')),
  blocks         text[]      NOT NULL DEFAULT '{}',
  last_checked   timestamptz
);

-- History requests and the watermark (Indicators §8.2-8.3).
CREATE TABLE galadriel.history_request_log (
  id          bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts          timestamptz NOT NULL DEFAULT now(),
  symbol      text        NOT NULL,
  resolution  text        NOT NULL,
  range_from  timestamptz NOT NULL,
  range_to    timestamptz NOT NULL,
  purpose     text        NOT NULL,
  row_count   int,
  http_status int
);
SELECT galadriel.make_append_only('galadriel.history_request_log');

CREATE TABLE galadriel.compute_watermark (
  symbol                       text        PRIMARY KEY,
  last_computed_session_date   date,
  last_run_at                  timestamptz,
  calc_version                 int         NOT NULL,
  backfill_completed           boolean     NOT NULL DEFAULT false
);
