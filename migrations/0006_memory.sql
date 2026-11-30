-- 0006 Memory tables (BUILD_PLAN 2.6; Memory §1.1-1.4).
--
-- The embedding dimension is the chosen embedding model's, and EMBED_MODEL is still a spec_gap
-- (config/constants.yaml): xAI offers no embedding model. So `embedding` is created without a
-- fixed dimension and WITHOUT the HNSW index. Once the model is chosen, a later migration fixes
-- the dimension (ALTER COLUMN ... TYPE extensions.vector(N)) and creates
--   CREATE INDEX ON galadriel.memory_chunks USING hnsw (embedding extensions.vector_cosine_ops);
-- Mixing two models in one index is forbidden (Memory §1.4): embedding_model is recorded per row.

CREATE TABLE galadriel.memory_docs (
  doc_id           text        PRIMARY KEY,         -- 'lesson-oi-confirms-break'
  collection       text        NOT NULL CHECK (collection IN
                     ('sessions', 'trades', 'lessons', 'mistakes', 'book_orderflow', 'research', 'strategies')),
  title            text        NOT NULL,
  body             text        NOT NULL,
  source_type      text        NOT NULL CHECK (source_type IN ('FUND_EXPERIENCE', 'BOOK', 'RESEARCH')),
  status           text        NOT NULL CHECK (status IN ('ACTIVE', 'CONTESTED', 'STALE', 'SUPERSEDED')),
  mode             galadriel.trade_mode,             -- narrative documents carry mode (Memory §4.5A)
  support_n        int         NOT NULL DEFAULT 0,
  support_n_live   int         NOT NULL DEFAULT 0,
  support_n_paper  int         NOT NULL DEFAULT 0,
  contradicted_n   int         NOT NULL DEFAULT 0,
  trade_ids        text[],                           -- resolvable back to exact rows
  session_date     date,
  regime           jsonb,
  first_seen       timestamptz,
  last_reinforced  timestamptz,
  superseded_by    text        REFERENCES galadriel.memory_docs (doc_id),
  CHECK (support_n = support_n_live + support_n_paper),
  CHECK ((status = 'SUPERSEDED') = (superseded_by IS NOT NULL))
);
CREATE INDEX ON galadriel.memory_docs (collection, status);
CREATE INDEX ON galadriel.memory_docs USING gin (regime jsonb_path_ops);

CREATE TABLE galadriel.memory_chunks (
  chunk_id         bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  doc_id           text        NOT NULL REFERENCES galadriel.memory_docs (doc_id) ON DELETE CASCADE,
  chunk_idx        int         NOT NULL,
  content          text        NOT NULL,
  embedding_model  text        NOT NULL,
  embedding        extensions.vector,
  UNIQUE (doc_id, chunk_idx)
);
