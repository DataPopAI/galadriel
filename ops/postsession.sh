#!/usr/bin/env bash
# Post-session jobs (BUILD_PLAN 4.4, 6): archive today's book through the Orderbook Desk, then copy every
# finished recording off the server. Run by galadriel-postsession.timer as user galadriel.
# A holiday (no manifest) skips the archive. A missing S3 env skips the upload with a warning instead of
# failing the archive. Local recordings are never deleted here.
set -uo pipefail
REC=${GALADRIEL_STATE_DIR:-/var/lib/galadriel}/recordings
today=$(TZ=Asia/Kolkata date +%F)
rc=0
if [[ -f "$REC/$today/manifest.json" ]]; then
  .venv/bin/python tools/ob_archive.py "$REC/$today" || rc=1
  # 5.3 calibration tables (ER by time of day, ATR, u9 moves, trend LR/hazard) from the stored candles
  .venv/bin/python tools/derive_archive.py --tables --json /tmp/derive_tables.json >/dev/null || rc=1
else
  echo "postsession: no finished recording for $today (holiday or recorder down); archive skipped"
fi
# every trading day: the daily closes and the risk-free rate (it stopped at 11 Dec: only the one-time backfill wrote
# it; owner 2026-12-18 01:32). Before the IV row below, which reads the latest rate.
.venv/bin/python tools/rfr_daily.py || rc=1
# every recorded day: any option-chain poll the archive did not store, today's IV history row (ATM and ATM ±5 from the
# 15:29 chain), and the S/R battle record (owner 2026-12-18 01:01; tools/chain_archive.py; idempotent)
if [[ -f "$REC/$today/chain.galrec" ]]; then
  .venv/bin/python tools/chain_archive.py day "$today" || rc=1
fi
# every recorded day: the swing watchlist's store (owner 2026-12-21 13:55; tools/swing_archive.py) — each stock's order
# flow and order-book summary from the recording, its option-chain snapshots, candles and liquidity grade
.venv/bin/python tools/swing_archive.py || rc=1
# every recorded day: the S/R battle learning engine (owner 2026-12-21 03:19; agents/strategy_learner.py) grades the
# last 30 days' setups, rolls back or applies one safe-bounded change for the next session, and writes the AI review
.venv/bin/python tools/strategy_learn.py || rc=1
# every trading day: reconcile the day's paper / live trades into the Trading Journal (trade_log). Idempotent by
# trade_id; the supervisor already journals live through the WAL — this catches anything the WAL could not write
# (owner 2026-12-14 05:04). Exit 2 = a day still has trades missing from the journal (logged, alerts the unit).
.venv/bin/python -m tools.journal_backfill || rc=1
# expected range of the day: refit the 8-year calibration with today's session (owner 2026-12-19; engine/ind/expected_range.py)
.venv/bin/python tools/expected_range_calib.py >/dev/null || rc=1
if [[ -n "${RECORDINGS_S3_BUCKET:-}" ]]; then
  .venv/bin/python tools/upload_recordings.py || rc=1
else
  echo "postsession: RECORDINGS_S3_* not set in /etc/galadriel/env; off-server copy skipped" >&2
fi
exit $rc
