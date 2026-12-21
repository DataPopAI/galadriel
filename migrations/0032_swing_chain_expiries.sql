-- 0032: the swing option chains keep the three monthly expiries (owner 2026-12-21 19:42; current, next, the month
-- after): one snapshot per stock, expiry and window. The key becomes (underlying, expiry, ts); rows without an
-- expiry (none are written; the table holds at most one session's polls of the nearest expiry) are dropped.

DELETE FROM galadriel.swing_chain WHERE expiry IS NULL;
ALTER TABLE galadriel.swing_chain DROP CONSTRAINT swing_chain_pkey;
ALTER TABLE galadriel.swing_chain ALTER COLUMN expiry SET NOT NULL;
ALTER TABLE galadriel.swing_chain ADD PRIMARY KEY (underlying, expiry, ts);

SELECT galadriel.apply_access();
