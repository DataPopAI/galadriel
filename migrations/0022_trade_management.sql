-- Dynamic Trade Management Engine (owner brief 2026-12-12 09:12; engine/strat/dtme.py, agents/supervisor.py).
-- Reused, not duplicated: active_positions (0020) carries the live management state; trade_log / trade_events
-- keep the trade and its fills. New: the management event history (with the exit audit) and the configurable
-- weights / bands / mode.

ALTER TABLE galadriel.active_positions DROP CONSTRAINT active_positions_state_check;
ALTER TABLE galadriel.active_positions ADD CONSTRAINT active_positions_state_check
  CHECK (state IN ('OPEN', 'HOLDING', 'PROTECTING', 'PARTIAL_EXIT', 'RUNNER', 'EXIT_PENDING', 'CLOSED', 'ERROR'));
ALTER TABLE galadriel.active_positions
  ADD COLUMN thesis                   text,
  ADD COLUMN fill                     jsonb,      -- entry order: id, status, filled lots, average price
  ADD COLUMN targets                  jsonb,      -- T1 / T2 index levels and the premium target
  ADD COLUMN partial_exits            jsonb,      -- broker-confirmed partial fills
  ADD COLUMN continuation_score       numeric CHECK (continuation_score BETWEEN -100 AND 100),
  ADD COLUMN component_scores         jsonb,      -- the six components: score, quality, label, evidence
  ADD COLUMN score_coverage           numeric,    -- Σ weights of the components present (missing ≠ neutral)
  ADD COLUMN market_structure         text,
  ADD COLUMN management_state         text,       -- the hysteresis band
  ADD COLUMN last_management_decision jsonb,
  ADD COLUMN exit_warnings            jsonb,
  ADD COLUMN exit_audit               jsonb;

CREATE TABLE galadriel.trade_management_events (
  trade_id            text        NOT NULL,
  mode                galadriel.trade_mode NOT NULL,
  seq                 int         NOT NULL CHECK (seq >= 1),
  ts                  timestamptz NOT NULL,
  event               text        NOT NULL CHECK (event IN (
                        'CONTINUATION_CONFIRMED', 'MOMENTUM_WEAKENING', 'STRUCTURAL_INVALIDATION',
                        'TRAILING_STOP_UPDATED', 'PARTIAL_PROFIT_BOOKED', 'POSITION_HELD', 'EXIT_WARNING',
                        'FULL_EXIT_TRIGGERED', 'STOP_MODIFICATION_REJECTED', 'SHADOW_RECOMMENDATION')),
  action              text        CHECK (action IN ('HOLD', 'PROTECT', 'PARTIAL_EXIT', 'CLOSE')),
  reason              text,
  continuation_score  numeric,
  band                text,
  structure           text,
  components          jsonb,
  stop_fut            numeric,
  lots                int,
  detail              jsonb,      -- the exit audit on PARTIAL_PROFIT_BOOKED / FULL_EXIT_TRIGGERED
  decision_key        text        NOT NULL UNIQUE,   -- idempotency: a replayed WAL row never doubles
  PRIMARY KEY (trade_id, mode, seq)
);
CREATE INDEX ON galadriel.trade_management_events (ts);
SELECT galadriel.make_append_only('galadriel.trade_management_events');

CREATE TABLE galadriel.dtme_config (
  key         text        PRIMARY KEY,
  value       jsonb       NOT NULL,
  source      text        NOT NULL,
  updated_at  timestamptz NOT NULL DEFAULT now()
);
INSERT INTO galadriel.dtme_config (key, value, source) VALUES
  ('mode', '"ACTIVE"', 'owner 2026-12-12: PAPER trading mode (no real broker orders exist)'),
  ('weights', '{"structure": 0.25, "orderflow": 0.25, "delta_cvd": 0.15, "volume_profile": 0.15, "options": 0.15, "indicators": 0.05}', 'owner brief 2026-12-12 §4 (initial, experimental)'),
  ('bands', '{"strong": 60, "continuation": 25, "neutral": -24, "weakening": -59}', 'owner brief 2026-12-12 §4 (initial, experimental)'),
  ('hysteresis', '{"persist_evals": 2, "min_opposing_components": 2}', 'research default 2026-12-12'),
  ('trail_atr_k', '0.5', 'research default 2026-12-12'),
  ('partial_frac', '0.5', 'owner rule 2026-12-07 (half at T1)');

SELECT galadriel.apply_access();
