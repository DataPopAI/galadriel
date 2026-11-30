-- 0005 Strategy tables (BUILD_PLAN 2.5; Strategies §4-7).

-- The live strategy objects (Strategies §4.1, §5.1), loaded from spec/strategy_registry.yaml.
CREATE TABLE galadriel.strategy_registry (
  id               text        NOT NULL,
  version          int         NOT NULL CHECK (version >= 1),
  kind             text        NOT NULL,   -- STRATEGY | EXCLUSION | BASELINE | BOOK_SETUP
  state            text        NOT NULL,   -- tier/state from the registry
  auction_relation text        NOT NULL CHECK (auction_relation IN ('WITH', 'AGAINST', 'PER_TRADE', 'NOT_AN_ENTRY')),
  definition       jsonb       NOT NULL,   -- the registry entry as loaded
  source_sha256    text        NOT NULL,   -- hash of the YAML entry, so drift is detectable
  evidence         jsonb       NOT NULL DEFAULT '{}',
  registered_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id, version)
);

-- N_TRIALS: permanent and monotonic; every evaluated hypothesis increments it (Strategies §6.1).
CREATE TABLE galadriel.n_trials_ledger (
  n            int         PRIMARY KEY CHECK (n >= 1),
  ts           timestamptz NOT NULL DEFAULT now(),
  strategy_id  text,
  version      int,
  hypothesis   text        NOT NULL,
  origin       text        NOT NULL CHECK (origin IN ('REGISTRY', 'BOOK_SETUP', 'DISCOVERY', 'DISCARDED'))
);

CREATE FUNCTION galadriel.n_trials_monotonic() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE prev int;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('galadriel.n_trials_ledger'));
  SELECT max(n) INTO prev FROM galadriel.n_trials_ledger;
  IF NEW.n <> COALESCE(prev, 0) + 1 THEN
    RAISE EXCEPTION 'N_TRIALS_MONOTONIC: next trial must be %, got %', COALESCE(prev, 0) + 1, NEW.n
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER n_trials_monotonic BEFORE INSERT ON galadriel.n_trials_ledger
  FOR EACH ROW EXECUTE FUNCTION galadriel.n_trials_monotonic();
SELECT galadriel.make_append_only('galadriel.n_trials_ledger');

-- Researched catalogue, indexed for the 60-second ready-list rebuild (Strategies §5.1).
CREATE TABLE galadriel.strategy_catalogue (
  catalogue_id           text        PRIMARY KEY,
  name                   text        NOT NULL,
  source_class           text        NOT NULL,
  mechanism              text        NOT NULL,
  original_instrument    text        NOT NULL,
  long_option_translation text       NOT NULL,
  evidence_grade         text        NOT NULL,
  status                 text        NOT NULL,
  updated_at             timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE galadriel.catalogue_conditions (
  catalogue_id   text        NOT NULL REFERENCES galadriel.strategy_catalogue (catalogue_id),
  condition      text        NOT NULL,
  regime         text,
  ivp_band       text,
  session_phase  text,
  predicate      jsonb       NOT NULL,
  PRIMARY KEY (catalogue_id, condition)
);
CREATE INDEX ON galadriel.catalogue_conditions (regime, ivp_band, session_phase);

CREATE TABLE galadriel.catalogue_inputs (
  catalogue_id  text NOT NULL REFERENCES galadriel.strategy_catalogue (catalogue_id),
  desk          text NOT NULL,
  field         text NOT NULL,
  PRIMARY KEY (catalogue_id, desk, field)
);
CREATE INDEX ON galadriel.catalogue_inputs (desk, field);

CREATE TABLE galadriel.catalogue_sources (
  catalogue_id     text        NOT NULL REFERENCES galadriel.strategy_catalogue (catalogue_id),
  source_id        text        NOT NULL,
  citation         text        NOT NULL,
  retrieved_on     date        NOT NULL,
  oos_status       text        NOT NULL,
  assessed_quality text        NOT NULL,
  PRIMARY KEY (catalogue_id, source_id)
);

-- Every partition access is logged; TEST is opened once per strategy version, ever (Strategies §7.1).
CREATE TABLE galadriel.partition_access_log (
  id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts           timestamptz NOT NULL DEFAULT now(),
  strategy_id  text        NOT NULL,
  version      int         NOT NULL,
  partition    text        NOT NULL CHECK (partition IN ('TRAIN', 'VALIDATE', 'TEST')),
  purpose      text        NOT NULL
);
SELECT galadriel.make_append_only('galadriel.partition_access_log');

-- A TEST partition touched twice is burned and must be replaced by fresh sessions.
CREATE VIEW galadriel.burned_test_partitions AS
  SELECT strategy_id, version, count(*) AS test_accesses, min(ts) AS first_access, max(ts) AS last_access
  FROM galadriel.partition_access_log
  WHERE partition = 'TEST'
  GROUP BY strategy_id, version
  HAVING count(*) > 1;
