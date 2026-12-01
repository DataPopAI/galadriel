-- 0008 Memory embeddings: fix the model and dimension, add the search index (BUILD_PLAN 2.6).
--
-- EMBED_MODEL = text-embedding-3-small (owner choice 2026-12-02), 1536 dimensions
-- (config: mem.EMBED_MODEL, mem.EMBED_DIM). Two models never share one index (Memory §1.4):
-- the CHECK pins the model, so a model change must be a new migration that re-embeds the corpus.

ALTER TABLE galadriel.memory_chunks
  ALTER COLUMN embedding TYPE extensions.vector(1536),
  ALTER COLUMN embedding SET NOT NULL,
  ADD CONSTRAINT memory_chunks_one_model CHECK (embedding_model = 'text-embedding-3-small');

CREATE INDEX memory_chunks_embedding_hnsw
  ON galadriel.memory_chunks USING hnsw (embedding extensions.vector_cosine_ops);

SELECT galadriel.apply_access();
