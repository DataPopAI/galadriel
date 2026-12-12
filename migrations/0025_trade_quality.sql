-- Trade-quality evaluator (owner 2026-12-12 21:05): the counterfactual ledger of every candidate an entry cycle
-- considered (agents/counterfactual.py) — DECISION rows at the decision time, OUTCOME rows when the isolated 1-lot
-- paper simulation exits. Append-only; event_key makes a replayed WAL row idempotent.
-- Owner 2026-12-12 21:05 "make sure nothing is in shadow mode; all trading actions on paper": the strategy selection
-- engine runs ACTIVE (it decides which code plan goes on to the evidence, desk and risk stages).

CREATE TABLE galadriel.counterfactual_ledger (
  event_key         text        PRIMARY KEY,
  ts                timestamptz NOT NULL,
  session_date      date        NOT NULL,
  kind              text        NOT NULL CHECK (kind IN ('DECISION', 'OUTCOME')),
  opportunity_key   text        NOT NULL,
  strategy          text,
  side              text,
  regime            text,
  pipeline_verdict  text,
  vetoed_by         text,
  reason_code       text,
  net_pnl           numeric,
  detail            jsonb       NOT NULL
);
CREATE INDEX ON galadriel.counterfactual_ledger (session_date, ts);
CREATE INDEX ON galadriel.counterfactual_ledger (strategy, regime);
CREATE INDEX ON galadriel.counterfactual_ledger (reason_code);
SELECT galadriel.make_append_only('galadriel.counterfactual_ledger');
SELECT galadriel.apply_access();

UPDATE galadriel.selection_config SET value = '"ACTIVE"', source = 'owner 2026-12-12 21:05: nothing in shadow mode, paper trading', updated_at = now()
 WHERE key = 'mode';
