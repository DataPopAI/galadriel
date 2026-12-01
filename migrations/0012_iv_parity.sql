-- 0012: IV history calc_version 2 (Options §2.6) — synchronized 1-minute snapshot, put-call-parity
-- forward, minute-precision time to expiry. The forward replaces the futures close as the
-- underlying, so fut_close becomes optional and every row records how its IV was measured.

ALTER TABLE galadriel.iv_history_atm ALTER COLUMN fut_close DROP NOT NULL;
ALTER TABLE galadriel.iv_history_atm
  ADD COLUMN forward     numeric,       -- F = K0 + e^(rT)(C − P) at the snapshot
  ADD COLUMN k0          numeric,       -- strike with the smallest |C − P|
  ADD COLUMN snapshot_ts timestamptz,   -- bar open of the synchronized CE/PE 1-minute bar
  ADD COLUMN dte_days    int,           -- calendar days to the expiry used (>= MIN_DTE)
  ADD COLUMN t_years     numeric;       -- minutes to the 15:30 expiry close / 525,600

ALTER TABLE galadriel.iv_history_strikes
  ADD COLUMN snapshot_ts timestamptz,
  ADD COLUMN forward     numeric;

SELECT galadriel.apply_access();
